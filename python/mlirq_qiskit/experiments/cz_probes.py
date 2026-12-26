"""Duration-matched CZ overlap screen. This module cannot submit hardware jobs."""
from __future__ import annotations

import math
import random
from pathlib import Path

import numpy as np
from qiskit import QuantumCircuit
from qiskit.quantum_info import Operator
from qiskit.transpiler import PassManager
from qiskit.transpiler.passes import ASAPScheduleAnalysis
from qiskit_ibm_runtime.utils.validations import validate_isa_circuits

from .common import digest, load_circuit, read_json, save_circuit, write_json

# The prospective pair is independent of the original QRisk campaign.
PROBE_BACKENDS = ("ibm_fez", "ibm_kingston")
BACKENDS = (*PROBE_BACKENDS, "ibm_marrakesh")  # Also read/reproduce archived controls.
PAIRS = {"path": ((1, 2), (3, 4)), "branch": ((1, 2), (3, 16)),
         "distant": ((1, 2), (8, 9))}
STAGES = ("screen", "confirm")
ARMS = ("EE", "LL", "EL", "LE")
DEPTH, SEEDS, SHOTS = 4, 12, 512
VERSION = "cz-mirror-v1"


def ticks(target, name, qs):
    prop = target[name][tuple(qs)]
    if not prop or prop.duration is None:
        raise ValueError(f"Unknown duration: {name} {qs}")
    t = prop.duration / target.dt
    if t < 0 or abs(t - round(t)) > 1e-7 or (name == "cz" and round(t) == 0):
        raise ValueError("Expected integral durations and positive CZ time")
    return round(t)


def setting(target):
    """Only physical information needed to reproduce these probe timings."""
    if not target.dt or not math.isfinite(target.dt) or target.dt < 0:
        raise ValueError("Missing device clock")
    if target.pulse_alignment != 1 or target.acquire_alignment != 1:
        raise ValueError("This probe protocol requires unit alignment")
    edges = sorted({edge for pair in PAIRS.values() for edge in pair})
    wires = sorted({q for edge in edges for q in edge})
    return dict(dt=target.dt, width=target.num_qubits,
                cz=[[a, b, ticks(target, "cz", (a, b))] for a, b in edges],
                local={g: [[q, ticks(target, g, (q,))] for q in wires]
                       for g in ("rz", "sx", "x", "measure")})


def blocks(stage):
    """Randomize block order and balance each arm across the four positions."""
    rng = random.Random(20261223 + STAGES.index(stage))
    groups = []
    for pair in PAIRS:
        for n in range(SEEDS):
            if n % 4 == 0:
                order = list(ARMS)
                rng.shuffle(order)
            k = n % 4
            groups.append((pair, 1000 * (1 + STAGES.index(stage)) + n,
                           order[k:] + order[:k]))
    rng.shuffle(groups)
    return groups


def mirror(target, pair, seed, arm):
    """Two disjoint random Clifford mirrors, each using the same two-slot clock."""
    if arm not in ARMS:
        raise ValueError("Unknown treatment")
    edges = PAIRS[pair]
    wires = edges[0] + edges[1]
    lengths = [ticks(target, "cz", e) for e in edges]
    slot = max(lengths)
    qc = QuantumCircuit(target.num_qubits, 4, name=f"{pair}-{seed}-{arm}")
    rng = random.Random(seed)
    layers = [[rng.randrange(4) * math.pi / 2 for _ in wires] for _ in range(DEPTH)]
    expected = rng.randrange(16)

    def entangle():
        qc.barrier(*wires)
        for choice, edge, length in zip(arm, edges, lengths, strict=True):
            pre = slot if choice == "L" else 0
            post = 2 * slot - pre - length
            if pre:
                for q in edge:
                    qc.delay(pre, q, "dt")
            qc.cz(*edge)
            if post:
                for q in edge:
                    qc.delay(post, q, "dt")
        qc.barrier(*wires)

    for layer in layers:
        for q, angle in zip(wires, layer):
            qc.sx(q)
            qc.rz(angle, q)
        entangle()
    for layer in reversed(layers):
        entangle()
        for q, angle in zip(wires, layer):
            # Rz(pi) SX Rz(-pi) is inverse SX up to global phase.
            qc.rz(-angle - math.pi, q)
            qc.sx(q)
            qc.rz(math.pi, q)
    for i, q in enumerate(wires):
        if expected >> i & 1:
            qc.x(q)
    qc.barrier(*wires)
    qc.measure(list(wires), range(4))
    return qc, f"{expected:04b}"


def verify(qc, target, pair, arm, expected):
    """Independently replay the emitted QPY; compact only the ideal operator."""
    validate_isa_circuits([qc], target)
    edges = PAIRS[pair]
    wires = edges[0] + edges[1]
    compact = QuantumCircuit(4, global_phase=qc.global_phase)
    readout, trace = [], []
    for item in qc.data:
        op = item.operation
        qs = tuple(qc.find_bit(q).index for q in item.qubits)
        if op.name == "delay":
            if (op.unit != "dt" or op.duration < max(1, target.min_length)
                    or op.duration % target.granularity):
                raise ValueError("Invalid wait")
            continue
        trace.append((op.name, qs, list(op.params)))
        if op.name == "measure":
            readout.append((qs[0], qc.find_bit(item.clbits[0]).index))
        elif op.name != "barrier":
            compact.append(op, [wires.index(q) for q in qs])
    mask = int(expected, 2)
    ideal = np.eye(16)[np.arange(16) ^ mask]
    if readout != list(zip(wires, range(4))) or not Operator(compact).equiv(Operator(ideal)):
        raise ValueError("Mirror or readout changed")

    replay = PassManager(ASAPScheduleAnalysis(target=target)).run(qc)
    events = {e: [] for e in edges}
    finish = 0
    for item, start in zip(replay.data, replay.op_start_times, strict=True):
        qs = tuple(replay.find_bit(q).index for q in item.qubits)
        name = item.operation.name
        if name in ("cz", "measure"):
            stop = start + ticks(target, name, qs)
            if name == "cz":
                events[qs].append((start, stop))
            finish = max(finish, stop)
    left, right = (events[e] for e in edges)
    overlap = sum(max(0, min(b, d) - max(a, c)) for a, b in left for c, d in right)
    lengths = [ticks(target, "cz", e) for e in edges]
    expected_overlap = 2 * DEPTH * min(lengths) if arm[0] == arm[1] else 0
    delta = max(lengths) * ((arm[0] == "L") - (arm[1] == "L"))
    if (len(left) != 2 * DEPTH or len(right) != 2 * DEPTH or overlap != expected_overlap
            or any(a - c != delta for (a, _), (c, _) in zip(left, right))):
        raise ValueError("Wrong CZ exposure under SDK replay")
    return dict(overlap_dt=overlap, finish_dt=finish, trace=digest(trace),
                starts=[[a for a, _ in events[e]] for e in edges])


def prepare(folder, backend, stage, *, live=False):
    """Persist exactly the byte streams that were checked, in submission order."""
    name = backend.name if live else backend.name.replace("fake_", "ibm_")
    if name not in BACKENDS:
        raise ValueError("Unknown backend")
    folder = Path(folder)
    (folder / "circuits").mkdir(parents=True, exist_ok=False)
    target = backend.target
    timing = setting(target)
    rows, circuits = [], []
    for pair, seed, order in blocks(stage):
        checks = []
        slot = max(ticks(target, "cz", edge) for edge in PAIRS[pair])
        for arm in order:
            qc, expected = mirror(target, pair, seed, arm)
            file = f"circuits/{qc.name}.qpy"
            sha = save_circuit(folder / file, qc)
            saved = load_circuit(folder / file)
            result = verify(saved, target, pair, arm, expected)
            normalized = tuple(tuple(t - (slot if a == "L" else 0) for t in starts)
                               for a, starts in zip(arm, result["starts"], strict=True))
            checks.append((expected, result["finish_dt"], result["trace"], normalized))
            rows.append(dict(pair=pair, seed=seed, arm=arm, file=file, sha256=sha,
                             expected=expected, **result))
            circuits.append(saved)
        if len(set(checks)) != 1:
            raise ValueError("Unmatched duration, output or gate trace")
    # Wall-clock queues excluded. A planning estimate, not a usage guarantee.
    reset = max(p.duration for p in target["reset"].values() if p and p.duration)
    delay = backend.configuration().default_rep_delay
    estimate = 2 + SHOTS * sum(delay + reset + r["finish_dt"] * target.dt for r in rows)
    plan = dict(version=VERSION, backend=name, stage=stage, shots=SHOTS, rows=rows,
                timing=timing, live=live, estimate_seconds=estimate)
    write_json(folder / "plan.json", plan)
    return plan, circuits


def load_plan(folder):
    folder = Path(folder)
    plan = read_json(folder / "plan.json")
    for row in plan["rows"]:
        if (row["pair"] not in PAIRS or row["arm"] not in ARMS
                or type(row["seed"]) is not int):
            raise ValueError("Unknown probe identity")
        rel = f"circuits/{row['pair']}-{row['seed']}-{row['arm']}.qpy"
        if row["file"] != rel or digest((folder / rel).read_bytes()) != row["sha256"]:
            raise ValueError("Probe digest changed")
    return plan


def simulate(output, names=PROBE_BACKENDS):
    """Negative control: gate and readout noise, no model of simultaneous gates."""
    from qiskit_aer import AerSimulator
    from qiskit_aer.noise import NoiseModel
    from qiskit_ibm_runtime.fake_provider import FakeFez, FakeKingston, FakeMarrakesh

    # Explicit seeds keep old results reproducible regardless of selection/order.
    models = {"ibm_fez": (FakeFez, 20261223),
              "ibm_marrakesh": (FakeMarrakesh, 20261233),
              "ibm_kingston": (FakeKingston, 20261243)}
    for name in names:
        provider, base_seed = models[name]
        backend = provider()
        if backend.name.replace("fake_", "ibm_") != name:
            raise ValueError("Wrong simulator snapshot")
        noise = NoiseModel.from_backend(backend, thermal_relaxation=False)
        sim = AerSimulator(noise_model=noise, method="stabilizer", max_parallel_threads=1)
        for j, stage in enumerate(STAGES):
            folder = output / name / stage
            plan, circuits = prepare(folder, backend, stage)
            seed = base_seed + j
            result = sim.run(circuits, shots=SHOTS, seed_simulator=seed).result()
            if not result.success:
                raise ValueError("Aer failed")
            write_json(folder / "counts.json", dict(
                source="aer-negative-control", seed=seed, plan_sha256=digest(plan),
                counts=result.get_counts()))
            print(plan["backend"], stage, len(circuits), "verified probes,",
                  round(plan["estimate_seconds"], 2), "modeled QPU seconds", flush=True)
