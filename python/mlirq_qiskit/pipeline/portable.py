"""Shared L0 with no provider capabilities. Circuit indices are source IDs."""
from __future__ import annotations

from hashlib import sha256
import json
import math

import qiskit
from qiskit import QuantumCircuit

from ..importer import _TYPES
from .core import IRSpec, PassSpec

PORTABLE = "portable.logical"
_GATES = {"h", "x", "rz", "cx", "cz", "measure"}


def digest(value):
    data = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return sha256(data.encode()).hexdigest()


def source_record(circuit):
    """Serialize the logical semantics, not Qiskit internals or user metadata."""
    if (not isinstance(circuit, QuantumCircuit) or circuit.layout is not None
            or circuit.parameters or circuit.num_vars or circuit.num_stretches
            or not math.isfinite(float(circuit.global_phase))):
        raise ValueError("Expected an unmapped, bound, static logical circuit")
    try:
        circuit.op_start_times
    except AttributeError:
        pass
    else:
        raise ValueError("Scheduled circuits cannot enter portable.logical")
    measured, written, rows = set(), set(), []
    for index, item in enumerate(circuit.data):
        op = item.operation
        if (op.name not in _GATES or type(op) not in _TYPES[op.name]
                or getattr(op, "condition", None) is not None):
            raise ValueError(f"Source {index}: unsupported operation {op.name}")
        qs = [circuit.find_bit(q).index for q in item.qubits]
        cs = [circuit.find_bit(c).index for c in item.clbits]
        params = [float(p) for p in op.params]
        if (len(params) != int(op.name == "rz") or not all(map(math.isfinite, params))
                or len(qs) != op.num_qubits or len(set(qs)) != len(qs)
                or len(cs) != op.num_clbits):
            raise ValueError(f"Source {index}: invalid parameters or operands")
        if op.name == "measure":
            if qs[0] in measured or cs[0] in written:
                raise ValueError(f"Source {index}: repeated measurement or classical write")
            measured.add(qs[0])
            written.add(cs[0])
        elif measured:
            raise ValueError(f"Source {index}: only terminal measurements are portable")
        rows.append(dict(id=index, gate=op.name, qubits=qs, clbits=cs,
                         params=params, label=op.label))
    return dict(schema_version=1, qubits=circuit.num_qubits, clbits=circuit.num_clbits,
                global_phase=float(circuit.global_phase), instructions=rows)


def _verify(circuit, device):
    source_record(circuit)


def _manifest(circuit, ctx):
    source = source_record(circuit)
    return {"source": source, "source_sha256": digest(source), "qiskit": qiskit.__version__}


def register_portable(registry):
    registry.register_ir(IRSpec(PORTABLE, 0, _verify))
    registry.register_pass(PassSpec("portable.manifest", PORTABLE, None, _manifest))
