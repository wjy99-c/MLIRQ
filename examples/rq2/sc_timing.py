"""Post-map schedules on a six-wire FakeFez slice. No backend submission."""
from dataclasses import dataclass
from hashlib import sha256
import io
import math

from qiskit import qpy
from qiskit.transpiler import Target

from mlirq_qiskit.validation import target_fingerprint, validate_target_instructions


@dataclass(frozen=True)
class Slice:
    name: str
    revision: str
    target: Target
    conflicts: tuple
    capabilities = frozenset({"sc.timing"})

    def describe(self):
        return dict(name=self.name, revision=self.revision,
                    target_sha256=target_fingerprint(self.target),
                    conflicts=[[list(a), list(b)] for a, b in self.conflicts], dt=self.target.dt)


def fez_slice(expected):
    from qiskit_ibm_runtime.fake_provider import FakeFez

    full = FakeFez().target
    if target_fingerprint(full) != expected:
        raise ValueError("Unexpected FakeFez snapshot")
    part = Target(num_qubits=6, dt=full.dt)
    for gate in ("rz", "sx", "x", "cz", "measure"):
        props = {qs: p for qs, p in full[gate].items() if max(qs) < 6}
        part.add_instruction(full.operation_from_name(gate), props)
    # Synthetic: disjoint CZ edges separated by one link on the line.
    pairs = tuple(((q, q + 1), (q + 2, q + 3)) for q in range(3))
    return Slice("fez_slice", expected, part, pairs)


def read(payload, device):
    if not isinstance(payload, bytes):
        raise ValueError("Expected physical QPY")
    circuit, = qpy.load(io.BytesIO(payload))
    validate_target_instructions(circuit, device.target)
    if circuit.layout is None or circuit.count_ops().get("barrier", 0):
        raise ValueError("Require mapped, barrier-free input")
    if any(sum(c in op.clbits for op in circuit.data) > 1 for c in circuit.clbits):
        raise ValueError("Repeated classical write")
    return circuit


def instructions(payload, device):
    circuit = read(payload, device)
    for i, op in enumerate(circuit.data):
        qs = tuple(circuit.find_bit(q).index for q in op.qubits)
        name = op.operation.name
        duration = device.target[name][qs].duration / device.target.dt
        if not math.isclose(duration, round(duration), abs_tol=1e-9):
            raise ValueError("Non-integral duration in target ticks")
        yield i, name, qs, round(duration)


@dataclass(frozen=True)
class Timed:
    payload: bytes
    record: dict


def verify(value, device):
    if not isinstance(value, Timed):
        raise ValueError("Expected timing record")
    data = value.record
    if (data["input_sha256"] != sha256(value.payload).hexdigest()
            or data["target"] != device.describe()):
        raise ValueError("Wrong schedule binding")
    ready = [0] * device.target.num_qubits
    for inst, row in zip(instructions(value.payload, device), data["events"], strict=True):
        i, name, qs, ticks = inst
        start, end = row["start"], row["end"]
        if (type(start) is not int or type(end) is not int
                or start < max(ready[q] for q in qs) or end - start != ticks
                or (row["id"], row["gate"], tuple(row["qubits"])) != (i, name, qs)):
            raise ValueError("Illegal timing or changed instruction")
        for q in qs:
            ready[q] = end


def rivals(qs, device):
    edge = tuple(sorted(qs))
    for left, right in device.conflicts:
        if edge == left:
            yield right
        if edge == right:
            yield left


def schedule(payload, device, avoid=False):
    ready = [0] * device.target.num_qubits
    events = []
    for i, name, qs, ticks in instructions(payload, device):
        start = max(ready[q] for q in qs)
        if avoid and name == "cz":
            blocked = set(rivals(qs, device))
            windows = sorted((r["start"], r["end"]) for r in events
                             if r["gate"] == "cz" and tuple(sorted(r["qubits"])) in blocked)
            for a, b in windows:
                if start < b and a < start + ticks:
                    start = b
        events.append(dict(id=i, gate=name, qubits=list(qs), start=start, end=start + ticks))
        for q in qs:
            ready[q] = start + ticks
    record = dict(input_sha256=sha256(payload).hexdigest(), target=device.describe(), events=events)
    return Timed(payload, record), {"finish_dt": max(ready)}


def separate(value, device):
    return schedule(value.payload, device, avoid=True)


def counts(value, device):
    gates = [r for r in value.record["events"] if r["gate"] == "cz"]
    n = 0
    for i, a in enumerate(gates):
        blocked = set(rivals(a["qubits"], device))
        n += sum(tuple(sorted(b["qubits"])) in blocked and
                 a["start"] < b["end"] and b["start"] < a["end"]
                 for b in gates[:i])
    return {"overlaps": n}


class ConflictLimit(ValueError):
    """Excess simultaneous CZ events on a named edge pair."""


def validate_options(options):
    if (set(options) != {"max_overlaps"} or type(options["max_overlaps"]) is not int
            or options["max_overlaps"] < 0):
        raise ValueError("Expected a nonnegative integer max_overlaps")


def enforce(stats, options):
    if stats["overlaps"] > options["max_overlaps"]:
        raise ConflictLimit("CZ overlap limit exceeded")
    return stats
