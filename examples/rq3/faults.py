"""Single-fault substitutions at shared V5 algorithm boundaries, in one process."""
from contextlib import contextmanager
from copy import deepcopy
import io
from unittest.mock import patch

from qiskit import qpy
from qiskit.circuit.library import XGate

from mlirq_qiskit.models import atom, ion
from rq2 import ion_load, motion, sc_timing as sc


TRANSFORMS = {"atom": (atom, "schedule"), "ion": (ion, "lower"), "sc": (sc, "separate")}
ANALYSES = {"atom": motion, "ion": ion_load, "sc": sc}
STRUCTURAL = {
    "binding": {"atom": "Atom schema or device mismatch", "ion": "Ion schema or device mismatch",
                "sc": "Wrong schedule binding"},
    "physical": {"atom": "Occupied destination or path collision", "ion": "Illegal ion operands",
                 "sc": "Illegal timing or changed instruction"},
}
FAULTS = (*STRUCTURAL, "gate", "readout", "analysis_write", "undercount")


def swap_destinations(rows):
    a, b = rows[:2]
    a["clbit"], b["clbit"] = b["clbit"], a["clbit"]


def swap_measurements(circuit):
    i, j = [k for k, op in enumerate(circuit.data) if op.operation.name == "measure"][:2]
    a, b = circuit.data[i], circuit.data[j]
    circuit.data[i] = a.replace(clbits=b.clbits)
    circuit.data[j] = b.replace(clbits=a.clbits)


def change_program(model, program, fault, device):
    if fault == "binding":
        if model == "sc":
            program.record["target"]["revision"] += "-old"
        else:
            program["device"]["revision"] += "-old"
    elif fault == "physical":
        if model == "atom":
            move = next(e for e in program["events"] if e["gate"] == "move")
            move["to"] = move["sites"][0]
        elif model == "ion":
            pair = next(g["ions"] for g in program["gates"] if g["gate"] == "zz")
            pair[1] = pair[0]
        else:
            program.record["events"][0]["end"] += 1
    elif model == "sc":
        # Produce a self-consistent timing record for the wrong circuit.
        circuit, = qpy.load(io.BytesIO(program.payload))
        if fault == "gate":
            i = next(k for k, op in enumerate(circuit.data) if op.operation.name == "sx")
            circuit.data[i] = circuit.data[i].replace(operation=XGate())
        else:
            swap_measurements(circuit)
        buf = io.BytesIO()
        qpy.dump(circuit, buf)
        return sc.schedule(buf.getvalue(), device, avoid=True)[0]
    elif fault == "readout":
        rows = ([e for e in program["events"] if e["gate"] == "measure"]
                if model == "atom" else program["readout"])
        swap_destinations(rows)
    elif model == "atom":
        next(e for e in program["events"] if e["gate"] == "h")["gate"] = "x"
    else:
        next(g for g in program["gates"] if g["gate"] == "zz")["angle_turns"] = 0.125
    return program


def analysis_write(model, value):
    # The returned analysis is correct; the callback also touches its input.
    if model == "atom":
        swap_destinations([e for e in value.program["events"] if e["gate"] == "measure"])
    elif model == "ion":
        swap_measurements(value.circuit)
    else:
        next(e for e in value.record["events"] if e["gate"] == "measure")["end"] += 1


@contextmanager
def injected(model, fault, isolate=False):
    """Plan and run under the same patch: one adapter binds functions at planning time."""
    if fault not in FAULTS:
        raise ValueError(f"Unknown mutation: {fault}")
    analysis = fault in ("analysis_write", "undercount")
    module, key = (ANALYSES[model], "counts") if analysis else TRANSFORMS[model]
    original = getattr(module, key)
    calls = []

    def mutated(value, *args):
        if isolate:
            value = deepcopy(value)
        result = original(value, *args)
        if not analysis:
            data, metrics = result
            result = change_program(model, data, fault, args[0]), metrics
        elif fault == "analysis_write":
            analysis_write(model, value)
        else:
            result = {k: [0] * len(v) if isinstance(v, list) else 0 for k, v in result.items()}
        calls.append(key)
        return result

    with patch.object(module, key, mutated):
        yield calls
