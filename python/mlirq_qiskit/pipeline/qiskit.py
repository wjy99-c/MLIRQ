"""Qiskit representation family and a concrete hardware provider."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import io
import math
from struct import pack

from qiskit import QuantumCircuit, qpy, transpile
from qiskit.circuit import Barrier, Gate, Measure
from qiskit.transpiler import Target

from ..validation import target_fingerprint, validate_target_instructions
from .core import Change, IRSpec, PassSpec, Registry

LOGICAL = "qiskit.logical"
PHYSICAL = "qiskit.physical"
BOUND = "qiskit.bound"
PACKAGE = "qiskit.qpy"


@dataclass(frozen=True)
class QiskitArchitecture:
    """Device identity is explicit, never inferred from the instruction set."""
    name: str
    revision: str
    target: Target
    reserved: frozenset[int] = frozenset()
    capabilities = frozenset({"qiskit.target"})

    def __post_init__(self):
        if (not isinstance(self.target, Target) or type(self.target.num_qubits) is not int
                or self.target.num_qubits <= 0):
            raise ValueError("A finite Qiskit Target is required")
        if not isinstance(self.reserved, frozenset) or any(
                type(q) is not int or not 0 <= q < self.target.num_qubits for q in self.reserved):
            raise ValueError("Invalid reserved physical qubits")

    def describe(self):
        return {"name": self.name, "revision": self.revision,
                "target_sha256": target_fingerprint(self.target),
                "qubits": self.target.num_qubits, "reserved": sorted(self.reserved),
                "operations": sorted(self.target.operation_names)}

    def check_resources(self, circuit):
        for item in circuit.data:
            if item.operation.name != "barrier" and any(
                    circuit.find_bit(q).index in self.reserved for q in item.qubits):
                raise ValueError("Circuit uses a reserved qubit")


@dataclass(frozen=True)
class NativeInstruction:
    name: str
    qubits: tuple[int, ...]
    clbits: tuple[int, ...]
    parameter_bits: tuple[bytes, ...]
    label: str | None
    duration_s: float | None
    error: float | None


@dataclass(frozen=True)
class BoundCircuit:
    circuit: QuantumCircuit
    device: dict
    instructions: tuple[NativeInstruction, ...]


@dataclass(frozen=True)
class QPYPackage:
    device: dict
    payload: bytes
    sha256: str

    def circuit(self):
        if sha256(self.payload).hexdigest() != self.sha256:
            raise ValueError("QPY digest mismatch")
        circuit, = qpy.load(io.BytesIO(self.payload))
        return circuit


def _logical(circuit, device):
    if (not isinstance(circuit, QuantumCircuit) or circuit.parameters or circuit.layout is not None
            or circuit.num_vars or circuit.num_stretches):
        raise ValueError("Expected a bound, unmapped logical circuit")
    retired = set()
    for item in circuit.data:
        op = item.operation
        if isinstance(op, Barrier):
            continue
        if (not isinstance(op, (Gate, Measure)) or retired.intersection(item.qubits)
                or getattr(op, "condition", None) is not None):
            raise ValueError("Expected a static circuit without reset, timing, reuse or control flow")
        if isinstance(op, Measure):
            retired.update(item.qubits)


def _physical(circuit, device):
    validate_target_instructions(circuit, device.target)
    device.check_resources(circuit)


def _instructions(circuit, target=None):
    for item in circuit.data:
        op = item.operation
        qs = tuple(circuit.find_bit(q).index for q in item.qubits)
        cs = tuple(circuit.find_bit(c).index for c in item.clbits)
        props = None
        if target is not None and op.name != "barrier":
            props = target[op.name].get(qs, target[op.name].get(None))
        duration = getattr(props, "duration", None)
        error = getattr(props, "error", None)
        if duration is not None and (not math.isfinite(duration) or duration < 0):
            raise ValueError("Invalid target duration")
        if error is not None and not 0 <= error <= 1:
            raise ValueError("Invalid target error")
        yield NativeInstruction(op.name, qs, cs, tuple(pack(">d", p) for p in op.params),
                                op.label, duration, error)


def _commutes(a, b):
    # Mirror the native crossing rules on the closed, validated M1 vocabulary.
    if {a.name, b.name} & {"barrier", "measure"}:
        return False
    if set(a.qubits).isdisjoint(b.qubits):
        return True
    diagonal, xs = {"z", "rz", "cz"}, {"x", "sx"}
    if {a.name, b.name} <= diagonal or {a.name, b.name} <= xs:
        return True
    if a.name == b.name == "cx":
        return a.qubits[0] != b.qubits[1] and b.qubits[0] != a.qubits[1]
    if b.name == "cx":
        a, b = b, a
    if a.name == "cx":
        return len(b.qubits) == 1 and (
            b.name in diagonal and b.qubits[0] == a.qubits[0]
            or b.name in xs and b.qubits[0] == a.qubits[1])
    return a.name == b.name


def _preserve(before, after):
    for prop in ("name", "global_phase", "layout", "metadata", "qubits", "clbits", "qregs", "cregs"):
        if getattr(before, prop) != getattr(after, prop):
            raise ValueError(f"Physical transformation changed {prop}")
    # Replay the proposed permutation as adjacent, exact commuting exchanges.
    working = list(_instructions(before))
    if len(working) != len(after.data):
        raise ValueError("Physical transformation changed instruction count")
    for index, item in enumerate(_instructions(after)):
        position = working.index(item, index)
        if any(not _commutes(item, other) for other in working[index:position]):
            raise ValueError(f"Illegal crossing at instruction {index}")
        if position != index:
            working.insert(index, working.pop(position))


def verify_bound(value, device):
    if not isinstance(value, BoundCircuit) or value.device != device.describe():
        raise ValueError("Stale native binding or wrong architecture")
    _physical(value.circuit, device)
    if value.instructions != tuple(_instructions(value.circuit, device.target)):
        raise ValueError("Native instruction table does not match circuit and target")


def _package(value, device):
    if not isinstance(value, QPYPackage) or value.device != device.describe():
        raise ValueError("Package is for another device or revision")
    _physical(value.circuit(), device)


def _map_options(options):
    if set(options) - {"optimization_level", "seed_transpiler", "initial_layout"}:
        raise ValueError("Unknown Qiskit mapping option")
    level, seed = options.get("optimization_level", 1), options.get("seed_transpiler", 17)
    if type(level) is not int or not 0 <= level <= 3 or type(seed) is not int or seed < 0:
        raise ValueError("Expected integer optimization_level 0..3 and nonnegative seed")
    if "initial_layout" in options:
        layout = options["initial_layout"]
        if (not isinstance(layout, list) or not layout
                or any(type(q) is not int or q < 0 for q in layout) or len(set(layout)) != len(layout)):
            raise ValueError("Expected distinct physical indices")


def _map(circuit, ctx):
    options = {"optimization_level": 1, "seed_transpiler": 17, **ctx.options}
    mapped = transpile(circuit, target=ctx.architecture.target, **options)
    return Change(mapped, {"effective_options": options})


def _resources(circuit, ctx):
    active = {circuit.find_bit(q).index for i in circuit.data if i.operation.name != "barrier"
              for q in i.qubits}
    return {"active": sorted(active), "depth": circuit.depth(), "operations": dict(circuit.count_ops())}


def _bind(circuit, ctx):
    device = ctx.architecture
    table = tuple(_instructions(circuit, device.target))
    return Change(BoundCircuit(circuit, device.describe(), table), {"instructions": len(table)})


def _estimate(bound, ctx):
    # Only a model. Preserve unknown durations; do not pretend they cost zero.
    ready = [0.0] * bound.circuit.num_qubits
    for index, op in enumerate(bound.instructions):
        if op.name != "barrier" and op.duration_s is None:
            return {"asap_seconds": None, "missing_duration_at": index}
        start = max((ready[q] for q in op.qubits), default=0.0)
        for q in op.qubits:
            ready[q] = start + (op.duration_s or 0.0)
    return {"asap_seconds": max(ready, default=0.0)}


def _emit(bound, ctx):
    buffer = io.BytesIO()
    qpy.dump(bound.circuit, buffer)
    payload = buffer.getvalue()
    package = QPYPackage(bound.device, payload, sha256(payload).hexdigest())
    restored = package.circuit()
    if tuple(_instructions(restored)) != tuple(_instructions(bound.circuit)):
        raise ValueError("QPY changed the instruction stream")
    _preserve(bound.circuit, restored)
    return Change(package, {"sha256": package.sha256, "format": "qpy"})


def register_qiskit(registry: Registry):
    """Register only the Qiskit adapter. No dependency on a QRisk catalog."""
    for level, (name, verifier) in enumerate((
            (LOGICAL, _logical), (PHYSICAL, _physical), (BOUND, verify_bound), (PACKAGE, _package))):
        registry.register_ir(IRSpec(name, level, verifier, _preserve if name == PHYSICAL else None,
                                    capabilities=("qiskit.target",)))
    registry.register_pass(PassSpec("qiskit.map", LOGICAL, PHYSICAL, _map, check_options=_map_options))
    registry.register_pass(PassSpec("physical.resources", PHYSICAL, None, _resources))
    registry.register_pass(PassSpec("target.bind", PHYSICAL, BOUND, _bind))
    registry.register_pass(PassSpec("target.estimate", BOUND, None, _estimate))
    registry.register_pass(PassSpec("qiskit.package", BOUND, PACKAGE, _emit))

