"""Deterministic, small offline workloads and an independent output oracle."""
from math import pi
from random import Random

import numpy as np
from qiskit import QuantumCircuit
from qiskit.quantum_info import Operator

from ..pipeline.portable import source_record


def workloads():
    """24 inputs, with a nonidentity readout permutation, shared by all targets."""
    for family in ("ghz", "line", "star", "random"):
        for trial, n in enumerate((2, 3, 4, 5, 6, 6)):
            rng = Random(17 + trial + (100 if family == "star" else 0))
            circuit = QuantumCircuit(n, n, name=f"{family}-{trial}")
            if family == "ghz":
                if trial == 5:
                    circuit.x(0)
                circuit.h(0)
                for q in range(1, n):
                    circuit.cx(q - 1, q)
            elif family in ("line", "star"):
                for q in range(n):
                    circuit.h(q)
                    circuit.rz(rng.uniform(-pi, pi), q)
                for q in range(1, n):
                    circuit.cz(q - 1 if family == "line" else 0, q)
            else:
                for _ in range(3):
                    a, b = rng.sample(range(n), 2)
                    circuit.h(a)
                    circuit.rz(rng.uniform(-pi, pi), b)
                    circuit.cx(a, b)
            circuit.measure(range(n), list(reversed(range(n))))
            yield circuit


def _unitary(circuit, wires):
    """Strip terminal readout, compact idle wires, retain the actual global phase."""
    compact = QuantumCircuit(len(wires), global_phase=circuit.global_phase)
    readout = {}
    for item in circuit.data:
        qs = [circuit.find_bit(q).index for q in item.qubits]
        if item.operation.name == "barrier":
            continue
        if readout.keys() & set(qs):
            raise ValueError("Reuse of measured wire")
        if item.operation.name == "measure":
            readout[qs[0]] = circuit.find_bit(item.clbits[0]).index
        else:
            compact.append(item.operation, [wires.index(q) for q in qs])
    return Operator(compact).data, readout


def _indices(wires, layout):
    # Qiskit indexes the lowest-numbered wire by the least significant bit.
    return [sum(((x >> i) & 1) << wires.index(q) for i, q in enumerate(layout))
            for x in range(1 << len(layout))]


def check_equivalence(source, decoded, initial, final):
    """Small-circuit isometry check, including leakage from zero-initialized ancillas."""
    source_record(source)
    n = source.num_qubits
    for layout in (initial, final):
        if (len(layout) != n or len(set(layout)) != n
                or any(q < 0 or q >= decoded.num_qubits for q in layout)):
            raise ValueError("Invalid logical wire mapping")
    active = sorted(set(initial) | set(final) | {
        decoded.find_bit(q).index for item in decoded.data
        if item.operation.name != "barrier" for q in item.qubits})
    if len(active) > 10:
        raise ValueError("Oracle limited to ten active wires")
    expected, readout = _unitary(source, list(range(n)))
    actual, decoded_readout = _unitary(decoded, active)
    if (source.num_clbits != decoded.num_clbits or
            {final[q]: c for q, c in readout.items()} != decoded_readout):
        raise ValueError("Readout mapping changed")
    # Keep ALL output rows: extra amplitude on an auxiliary wire must fail.
    actual = actual[:, _indices(active, initial)]
    reference = np.zeros_like(actual)
    reference[_indices(active, final), :] = expected
    overlap = np.vdot(reference, actual)
    phase = overlap / abs(overlap) if overlap else 1
    error = float(np.max(np.abs(actual - phase * reference)))
    if not np.isfinite(error) or error > 1e-8:
        raise ValueError(f"Oracle mismatch: max amplitude error {error}")
    return {"max_error": error, "active_wires": len(active)}
