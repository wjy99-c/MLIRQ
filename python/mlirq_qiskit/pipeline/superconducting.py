"""Opt-in bridge to the existing Qiskit physical backend. No cloud client."""
from __future__ import annotations

from .core import Change, PassSpec
from .portable import PORTABLE, digest
from .qiskit import BOUND, LOGICAL


def wire_map(circuit):
    """Physical positions indexed by original logical bit, excluding idle ancillas."""
    layout = circuit.layout
    if layout is None:
        initial = final = list(range(circuit.num_qubits))
    else:
        initial = layout.initial_index_layout(filter_ancillas=True)
        final = layout.final_index_layout(filter_ancillas=True)
    for positions in (initial, final):
        if (len(set(positions)) != len(positions)
                or any(q < 0 or q >= circuit.num_qubits for q in positions)):
            raise ValueError("Invalid physical layout")
    if len(initial) != len(final):
        raise ValueError("Layout width changed")
    return {
        "initial": initial, "final": final, "clbits": circuit.num_clbits,
        "global_phase": float(circuit.global_phase),
        "measurements": [[circuit.find_bit(item.qubits[0]).index,
                          circuit.find_bit(item.clbits[0]).index]
                         for item in circuit.data if item.operation.name == "measure"],
    }


def _bridge(circuit, ctx):
    device = ctx.architecture
    if circuit.num_qubits > device.target.num_qubits - len(device.reserved):
        raise ValueError("Insufficient unreserved physical qubits")
    return Change(circuit, {"device_sha256": digest(device.describe()),
                            "source_sha256": ctx.analyses["portable.manifest"]["source_sha256"]})


def _profile(bound, ctx):
    two = [op for op in bound.instructions if len(op.qubits) == 2 and op.name != "barrier"]
    return {"two_qubit_gates": len(two),
            "ordered_pairs": sorted({op.qubits for op in two}),
            "missing_durations": [i for i, op in enumerate(bound.instructions)
                                  if op.name != "barrier" and op.duration_s is None],
            "wire_map": wire_map(bound.circuit)}


def register_superconducting(registry):
    """Call after register_portable and register_qiskit; physical entry stays optional."""
    registry.register_pass(PassSpec("sc.bridge", PORTABLE, LOGICAL, _bridge,
                                    requires=("portable.manifest",)))
    registry.register_pass(PassSpec("sc.profile", BOUND, None, _profile))
