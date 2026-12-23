"""Offline paper RQ3: switch a tagged profile and compose QRisk with timing."""
import json
from pathlib import Path

from qiskit import QuantumCircuit
from qiskit.circuit import Delay, Measure, Parameter
from qiskit.circuit.library import CZGate, RZGate, SXGate, XGate
from qiskit.transpiler import InstructionProperties, Target

from mlirq_qiskit.pipeline import PHYSICAL, Registry, register_qiskit, register_qrisk
from mlirq_qiskit.pipeline.crosstalk import TIMED, TimingArchitecture, register_crosstalk

HERE = Path(__file__).resolve().parent
CATALOG = json.loads((HERE.parents[1] / "patterns/qrisk-imported.json").read_text())
BLOCKS = json.loads((HERE / "blocks.json").read_text())
SIZES = (1, 2, 4, 8, 16)
# Hypotheses for a compiler experiment, not measured crosstalk.
PAIRS = {"ibm_fez": ((1, 2), (3, 4)), "ibm_marrakesh": ((1, 2), (3, 16))}


def devices():
    for record in json.loads((HERE / "timing.json").read_text()):
        s = record["model"]
        pulse, acquire = s["alignment"]
        target = Target(num_qubits=s["width"], dt=s["dt"], pulse_alignment=pulse,
                        acquire_alignment=acquire)
        durations = s["durations"]
        for gate in (SXGate(), XGate(), Measure(), RZGate(Parameter("angle")),
                     Delay(Parameter("ticks"))):
            ticks = durations[gate.name]
            dt = ticks * target.dt if ticks is not None else None
            target.add_instruction(gate, {(q,): InstructionProperties(duration=dt)
                                          for q in range(s["width"])})
        target.add_instruction(CZGate(), {
            (a, b): InstructionProperties(duration=t * target.dt)
            for a, b, t in durations["cz"]})
        name = record["name"]
        yield TimingArchitecture(name, record["revision"], target, profile="synthetic-v1",
                                 conflicts=(PAIRS[name],))


def mixed(n, block="input", *, remote=False):
    """Both catalog motifs plus two independent CZ streams on disjoint wires."""
    first = (10, 11) if remote else (1, 2)
    wires = (3, 4, 16, *first, 8, 9)
    qc = QuantumCircuit(17, len(wires), name=f"{'remote' if remote else 'mixed'}-{n}")
    for _ in range(n):
        for name, qs, params, _ in BLOCKS[block]:
            getattr(qc, name)(*params, *qs)
    qc.sx(3)
    for a, b in (first, (8, 9)):
        for _ in range(2*n):
            qc.sx(a)
            qc.cz(a, b)
            qc.sx(b)
    qc.measure(list(wires), list(range(len(wires))))
    return qc


def registry(device, compiler=None):
    reg = Registry()
    register_qiskit(reg)
    register_crosstalk(reg)
    register_qrisk(reg, CATALOG, compiler=compiler)
    reg.register_architecture(device)
    return reg


def recipe(device, policy, mitigate=False):
    return dict(version=1, architecture=device.name, input=PHYSICAL, output=TIMED,
                steps=([{"pass": "qrisk.mitigate"}] if mitigate else []) + [
                    {"pass": "target.bind"},
                    {"pass": "sc.schedule", "options": {"policy": policy}},
                    {"pass": "sc.exposure"}])


def paths(device):
    """Enumerate every undirected simple three-edge path on the snapshot slice."""
    adjacent = {q: set() for q in range(device.target.num_qubits)}
    for a, b in device.target["cz"]:
        adjacent[a].add(b)
        adjacent[b].add(a)
    for a in adjacent:
        for b in sorted(adjacent[a]):
            for c in sorted(adjacent[b] - {a}):
                for d in sorted(adjacent[c] - {a, b}):
                    if a < d:  # quotient only the reversal of the same path
                        yield a, b, c, d


def maxcut(layout, depth):
    """QAOA on the four-node path, with fixed non-optimized angles."""
    name = "maxcut-" + "-".join(map(str, layout)) + f"-p{depth}"
    q = QuantumCircuit(4, 4, name=name)
    q.h(range(4))
    for layer in range(depth):
        for i, j in ((0, 1), (2, 3), (1, 2)):
            q.rzz(-(0.42 + 0.09 * layer), i, j)
        q.rx(0.74 - 0.08 * layer, range(4))
    q.measure(range(4), range(4))
    return q
