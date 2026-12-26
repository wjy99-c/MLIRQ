"""Audit emitted QPY via the SDK, not via MLIRQ's own overlap counter."""
from collections import Counter
from itertools import combinations

import numpy as np
from qiskit import QuantumCircuit, qpy
from qiskit.quantum_info import Operator
from qiskit.transpiler import PassManager
from qiskit.transpiler.passes import ASAPScheduleAnalysis


def trace(qc):
    for item in qc.data:
        yield (item.operation, tuple(qc.find_bit(q).index for q in item.qubits),
               tuple(qc.find_bit(c).index for c in item.clbits))


def ideal(qc):
    wires = sorted({q for op, qs, _ in trace(qc)
                    if op.name not in ("barrier", "delay") for q in qs})
    if len(wires) > 8:
        raise ValueError("Audit limited to eight active wires")
    unitary = QuantumCircuit(len(wires), global_phase=qc.global_phase)
    readout = []
    for op, qs, cs in trace(qc):
        if op.name == "measure":
            readout.append((qs, cs))
        elif op.name not in ("barrier", "delay"):
            unitary.append(op, [wires.index(q) for q in qs])
    return (wires, readout), Operator(unitary).data


def audit(path, emitted, reference, timed, device, metrics, evaluation_pairs):
    with path.open("wb") as out:
        qpy.dump(emitted, out)
    with path.open("rb") as data:
        saved, = qpy.load(data)
    if (list(trace(saved)) != list(trace(emitted))
            or saved.metadata != emitted.metadata or saved.name != emitted.name
            or saved.global_phase != emitted.global_phase):
        raise ValueError("QPY changed an instruction or circuit context")
    bare = timed.bound.circuit
    if [t for t in trace(saved) if t[0].name != "delay"] != list(trace(bare)):
        raise ValueError("Scheduling changed a non-delay instruction")
    mapping, matrix = ideal(saved)
    err = float(np.max(np.abs(reference[1] - matrix)))
    if mapping != reference[0] or not np.isfinite(err) or err > 1e-10:
        raise ValueError("Physical unitary or measurement changed")

    # The SDK DAG may topologically sort independent operations differently.
    # Compare start times including multiplicities, not serialization order.
    replay = PassManager(ASAPScheduleAnalysis(target=device.target)).run(saved)
    expected = Counter((op.name, qs, start)
                       for (op, qs, _), start in zip(trace(bare), timed.starts, strict=True))
    actual, gates, end = Counter(), [], 0
    for (op, qs, _), start in zip(trace(replay), replay.op_start_times, strict=True):
        if op.name == "delay":
            continue
        actual[op.name, qs, start] += 1
        ticks = 0 if op.name == "barrier" else round(
            device.target[op.name][qs].duration / device.target.dt)
        end = max(end, start + ticks)
        if op.name == "cz":
            gates.append((frozenset(qs), start, start + ticks))
    if actual != expected or end != metrics["makespan_dt"]:
        raise ValueError("Qiskit ASAP replay disagrees with schedule")
    blocked = [{frozenset(x), frozenset(y)} for x, y in device.conflicts]
    evaluated = [{frozenset(x), frozenset(y)} for x, y in evaluation_pairs]
    overlaps, scored = [], []
    for (a, s, t), (b, u, v) in combinations(gates, 2):
        duration = min(t, v) - max(s, u)
        if duration > 0:
            if timed.policy == "serial":
                raise ValueError("Non-serial output")
            if {a, b} in blocked:
                overlaps.append(duration)
            if {a, b} in evaluated:
                scored.append(duration)
    if (len(overlaps), sum(overlaps)) != (metrics["overlaps"], metrics["exposure_dt"]):
        raise ValueError("Exposure mismatch after QPY round trip")
    return err, len(scored), sum(scored)
