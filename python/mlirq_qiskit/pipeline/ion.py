"""Offline all-to-all trapped-ion plugin. No cloud SDK or pulse scheduling."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math

import numpy as np
from qiskit import QuantumCircuit

from .core import Change, IRSpec, PassSpec
from .portable import PORTABLE, digest, source_record

MAPPED, NATIVE, PACKAGE = "ion.mapped", "ion.native", "ion.json"
_CAP = ("ion.forte.serial",)


def _index(value):
    return type(value) is int and value >= 0


@dataclass(frozen=True)
class IonArchitecture:
    """Ordered list of usable physical ions. Exclude reservations from it."""
    name: str
    revision: str
    capacity: int
    ions: tuple[int, ...]
    capabilities = frozenset(_CAP)

    def __post_init__(self):
        object.__setattr__(self, "ions", tuple(self.ions))
        if (not _index(self.capacity) or not self.ions
                or any(not _index(q) or q >= self.capacity for q in self.ions)
                or len(set(self.ions)) != len(self.ions)):
            raise ValueError("Invalid capacity or physical ion list")

    def describe(self):
        return dict(name=self.name, revision=self.revision, capacity=self.capacity,
                    ions=list(self.ions), model=_CAP[0], connectivity="all-to-all")


@dataclass(frozen=True)
class Assignment:
    circuit: QuantumCircuit
    layout: tuple[int, ...]
    source_sha256: str
    device_sha256: str


def _assign(circuit, ctx):
    device = ctx.architecture
    if circuit.num_qubits > len(device.ions):
        raise ValueError("Insufficient available ions")
    layout = device.ions[:circuit.num_qubits]
    value = Assignment(circuit, layout, ctx.analyses["portable.manifest"]["source_sha256"],
                       digest(device.describe()))
    return Change(value, {"layout": list(layout), "device_sha256": value.device_sha256})


def _verify_assignment(value, device):
    if (not isinstance(value, Assignment) or value.device_sha256 != digest(device.describe())
            or value.source_sha256 != digest(source_record(value.circuit))):
        raise ValueError("Stale ion assignment")
    _layout(list(value.layout), device, value.circuit.num_qubits)


def _layout(layout, device, width):
    if (not isinstance(layout, list) or len(layout) != width
            or any(not _index(q) or q not in device.ions for q in layout)
            or len(set(layout)) != width):
        raise ValueError("Invalid ion layout")


def _lower(mapped, ctx):
    source = source_record(mapped.circuit)
    layout = list(mapped.layout)
    gates, readout = [], []
    phase = source["global_phase"]

    def pulse(name, ion, turns):
        # A tiny negative angle may round to 1.0 on the first modulo.
        gates.append(dict(source_id=index, gate=name, ions=[ion], phase_turns=(turns % 1.0) % 1.0))

    def h(q):
        # In execution order: X followed by Ry(-pi/2).
        pulse("gpi", q, 0.0)
        pulse("gpi2", q, 0.75)

    def rz(q, angle):
        # GPi(b) GPi(0) = diag(exp(-2 pi i b), exp(2 pi i b)).
        # Reduce the half-angle before converting to turns, also for large inputs.
        half = angle / 2
        pulse("gpi", q, 0.0)
        pulse("gpi", q, math.atan2(math.sin(half), math.cos(half)) / math.tau)

    for row in source["instructions"]:
        index, op = row["id"], row["gate"]
        qs = [layout[q] for q in row["qubits"]]
        if op == "measure":
            readout.append(dict(source_id=index, ion=qs[0], clbit=row["clbits"][0]))
        elif op == "h":
            h(qs[0])
        elif op == "x":
            pulse("gpi", qs[0], 0.0)
        elif op == "rz":
            rz(qs[0], row["params"][0])
        elif op in ("cx", "cz"):
            if op == "cx":
                h(qs[1])
            gates.append(dict(source_id=index, gate="zz", ions=qs, angle_turns=0.25))
            for q in qs:
                rz(q, -math.pi / 2)
            phase -= math.pi / 4
            if op == "cx":
                h(qs[1])
        else:
            raise ValueError(f"Unsupported source gate: {op}")
    program = dict(schema="mlirq.ion.v1", device=ctx.architecture.describe(),
                   source_sha256=mapped.source_sha256, layout=layout, clbits=source["clbits"],
                   global_phase_rad=phase % math.tau, gates=gates, readout=readout)
    zz = sum(item["gate"] == "zz" for item in gates)
    return Change(program, dict(zz=zz, single_qubit=len(gates)-zz, serial_depth=len(gates)))


def _fields(row, *expected):
    if not isinstance(row, dict) or set(row) != set(expected):
        raise ValueError(f"Expected fields: {expected}")


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def verify_native(program, device):
    """Check physical legality without using the decomposition or mapper."""
    _fields(program, "schema", "device", "source_sha256", "layout", "clbits",
            "global_phase_rad", "gates", "readout")
    if (program["schema"] != "mlirq.ion.v1"
            or digest(program["device"]) != digest(device.describe())):
        raise ValueError("Ion schema or device mismatch")
    key = program["source_sha256"]
    if not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
        raise ValueError("Invalid source digest")
    if (not _index(program["clbits"]) or not _number(program["global_phase_rad"])
            or not isinstance(program["gates"], list) or not isinstance(program["readout"], list)):
        raise ValueError("Invalid phase, width or instruction arrays")
    layout = program["layout"]
    if not isinstance(layout, list):
        raise ValueError("Invalid ion layout")
    _layout(layout, device, len(layout))
    previous = -1
    for row in program["gates"]:
        if not isinstance(row, dict) or row.get("gate") not in ("gpi", "gpi2", "zz"):
            raise ValueError("Non-native ion gate")
        pair = row["gate"] == "zz"
        field = "angle_turns" if pair else "phase_turns"
        _fields(row, "gate", "source_id", "ions", field)
        sid, qs, turns = row["source_id"], row["ions"], row[field]
        if not _index(sid) or sid not in (previous, previous + 1):
            raise ValueError("Invalid source order")
        previous = sid
        if (not isinstance(qs, list) or len(qs) != (2 if pair else 1)
                or any(not _index(q) or q not in layout for q in qs)
                or len(set(qs)) != len(qs)):
            raise ValueError("Illegal ion operands")
        if not _number(turns) or not (0 <= turns <= 0.25 if pair else 0 <= turns < 1):
            raise ValueError(f"Invalid {field}")
    used, written = set(), set()
    for row in program["readout"]:
        _fields(row, "source_id", "ion", "clbit")
        sid, q, c = row["source_id"], row["ion"], row["clbit"]
        if (not _index(sid) or sid != previous + 1
                or not _index(q) or q not in layout or q in used
                or not _index(c) or c >= program["clbits"] or c in written):
            raise ValueError("Invalid readout")
        previous = sid
        used.add(q)
        written.add(c)


def _strict_object(entries):
    obj = dict(entries)
    if len(obj) != len(entries):
        raise ValueError("Duplicate JSON key")
    return obj


def _parse(payload, device):
    if not isinstance(payload, bytes):
        raise ValueError("Expected an ion JSON byte stream")
    program = json.loads(payload.decode("utf-8"), object_pairs_hook=_strict_object)
    verify_native(program, device)
    return program


def _emit(program, ctx):
    payload = json.dumps(program, sort_keys=True, allow_nan=False).encode()
    if _parse(payload, ctx.architecture) != program:
        raise ValueError("Lossy ion JSON round trip")
    return Change(payload, {"program_sha256": digest(program)})


def _native_matrix(row):
    """Published native matrices, independent of the synthesis identities."""
    if row["gate"] == "zz":
        z = np.exp(-1j * np.pi * row["angle_turns"])
        return np.diag([z, z.conjugate(), z.conjugate(), z])
    z = np.exp(2j * np.pi * row["phase_turns"])
    axis = np.array([[0, z.conjugate()], [z, 0]])
    return axis if row["gate"] == "gpi" else (np.eye(2) - 1j * axis) / np.sqrt(2)


def decode_ion(payload, device, source):
    """Read back physical gates on their original ions. Independently check provenance."""
    program = _parse(payload, device)
    record = source_record(source)
    layout = program["layout"]
    _layout(layout, device, record["qubits"])
    if program["source_sha256"] != digest(record) or program["clbits"] != record["clbits"]:
        raise ValueError("Ion source mismatch")
    instructions = record["instructions"]
    expected = [dict(ion=layout[r["qubits"][0]], source_id=r["id"], clbit=r["clbits"][0])
                for r in instructions if r["gate"] == "measure"]
    if program["readout"] != expected:
        raise ValueError("Ion readout mismatch")
    width = len(instructions) - len(expected)
    if {r["source_id"] for r in program["gates"]} != set(range(width)):
        raise ValueError("Missing or unexpected source gate")
    circuit = QuantumCircuit(device.capacity, record["clbits"],
                             global_phase=program["global_phase_rad"])
    for row in program["gates"]:
        original = instructions[row["source_id"]]
        if not set(row["ions"]) <= {layout[q] for q in original["qubits"]}:
            raise ValueError("Ion operand does not belong to source")
        circuit.unitary(_native_matrix(row), row["ions"])
    for row in program["readout"]:
        circuit.measure(row["ion"], row["clbit"])
    return circuit, layout


def register_ion(registry):
    """Add the three ion IRs and passes after register_portable()."""
    for name, level, verify in ((MAPPED, 1, _verify_assignment), (NATIVE, 2, verify_native),
                                (PACKAGE, 3, _parse)):
        registry.register_ir(IRSpec(name, level, verify, capabilities=_CAP))
    registry.register_pass(PassSpec("ion.assign", PORTABLE, MAPPED, _assign,
                                    requires=("portable.manifest",)))
    registry.register_pass(PassSpec("ion.lower", MAPPED, NATIVE, _lower))
    registry.register_pass(PassSpec("ion.emit", NATIVE, PACKAGE, _emit))
