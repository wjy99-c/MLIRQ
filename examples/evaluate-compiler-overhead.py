"""Offline RQ4: compilation cost, count snapshots, and controlled scaling."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import platform
import random

from qiskit import QuantumCircuit, qpy

from mlirq_qiskit.experiments.portable import workloads
from rq1.ledger import ROOT
from rq2.history import load
from rq3.audit import audit, persist
from rq3.study import table, write
from rq4.arms import ARMS, config
from rq4.measure import plan_times, run_case

PREVIOUS = "467a9fde9a60f622e7038d93e1ee1de3215657fb"
THREADS = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
           "RAYON_NUM_THREADS", "QISKIT_PARALLEL", "PYTHONHASHSEED")


def chain(blocks):
    """Fixed width. Each block contains 6 H, 6 RZ and 5 nearest-neighbor CZ."""
    source = QuantumCircuit(6, 6, name=f"chain-{blocks}")
    for _ in range(blocks):
        source.h(range(6))
        for q in range(6):
            source.rz((q + 1) * 0.13, q)
        for q in range(5):
            source.cz(q, q + 1)
    source.measure(range(6), range(5, -1, -1))
    return source


def system_info():
    cpu = platform.processor()
    if Path("/proc/cpuinfo").exists():
        lines = Path("/proc/cpuinfo").read_text().splitlines()
        cpu = next((s.partition(":")[2].strip() for s in lines if s.startswith("model name")), cpu)
    return dict(cpu=cpu, platform=platform.platform(),
                affinity=sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None,
                environment={key: os.environ.get(key) for key in THREADS})


def evaluate(output, seed, repeats, quick, pin):
    if repeats < 4 or repeats % 4:
        raise ValueError("Repetitions must be a positive multiple of four")
    if pin:
        os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
    safety = load("rq3.driver", ROOT / "examples/evaluate-extension-safety.py")
    mapping = load("rq2.reference", ROOT / "examples/evaluate-cross-architecture.py")
    primary = list(workloads())
    meta = safety.snapshot(primary)
    for p in [Path(__file__).resolve(), *sorted((ROOT / "examples/rq4").glob("*.py"))]:
        meta["files"][str(p.relative_to(ROOT))] = sha256(p.read_bytes()).hexdigest()
    profiles = safety.devices()
    output.mkdir(parents=True, exist_ok=False)
    inputs, objects = output / "inputs", output / "outputs"
    inputs.mkdir()
    objects.mkdir()
    meta.update(rq3_revision=PREVIOUS, system=system_info(), seed=seed,
                repeats=repeats, quick=quick, warmups=1, traced_runs=1)
    write(output / "manifest.json", meta)
    write(output / "devices.json", {k: v.describe() for k, v in profiles.items()})
    sizes = (1, 4) if quick else (1, 4, 16, 64)
    stress = [chain(n) for n in sizes]
    inputs_by_name = {}
    for source in (primary[:1] if quick else primary) + stress:
        with (inputs / f"{source.name}.qpy").open("wb") as f:
            qpy.dump(source, f)
        payload = mapping.map_input(source, profiles["sc"], inputs / f"{source.name}.physical.qpy")
        inputs_by_name[source.name] = (source, payload)

    rng = random.Random(seed)
    # The four-block / one-count cell belongs to both sweeps but runs once.
    jobs = [(model, name, counts) for model in profiles for name in inputs_by_name
            for counts in (sizes if name == "chain-4" else (1,))]
    rng.shuffle(jobs)
    plans, cases, measurements, recipes, references = [], [], [], {}, {}
    for index, (model, name, counts) in enumerate(jobs, 1):
        source, payload = inputs_by_name[name]
        device = profiles[model]
        large = name.startswith("chain-")
        tag = f"{model}-{'scale' if large else 'original'}-{counts}"
        if tag not in recipes:
            recipes[tag] = config(model, device, counts, large)
            plans.extend(dict(recipe=tag, **r) for r in
                         plan_times(model, device, recipes[tag], rng, repeats))
        cfg = recipes[tag]
        value = payload if model == "sc" else source
        trials, stats, reference = run_case(model, device, cfg, value, counts, rng, repeats)
        key = persist(objects, reference)
        if references.setdefault((model, name), key) != key:
            raise ValueError("Repeating a read-only pass changed the output")
        reason, score = audit(objects, key, source, model, device, payload)
        if reason != "ok":
            raise ValueError(f"Output oracle: {model} {name} {reason}")
        row = dict(model=model, circuit=name, cohort="scale" if large else "original",
                   counts=counts, steps=len(cfg["steps"]), recipe=tag,
                   logical_gates=source.size() - source.num_clbits,
                   input_ops=(len(reference.record["events"]) if model == "sc" else source.size()),
                   sha256=key, score=score, oracle=reason)
        for arm in ARMS:
            cases.append(dict(**row, arm=arm, **stats[arm]))
        measurements.extend(dict(model=model, circuit=name, counts=counts, **t) for t in trials)
        if index % 10 == 0 or large:
            print(f"{index}/{len(jobs)} {model} {name} x{counts}", flush=True)
        if index % 10 == 0 or index == len(jobs):
            table(output / "cases.csv", cases)
            table(output / "trials.csv", measurements)
            table(output / "planning.csv", plans)
            write(output / "recipes.json", recipes)
    print("Verified", len(jobs), "cells;", len(measurements), "timed runs", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Fresh results directory")
    parser.add_argument("--seed", type=int, default=20261218)
    parser.add_argument("--repeats", type=int, default=12)
    parser.add_argument("--quick", action="store_true", help="Reduced grid for reproduction checks")
    parser.add_argument("--pin", action="store_true", help="Linux: pin worker to first permitted CPU")
    args = parser.parse_args()
    evaluate(args.output, args.seed, args.repeats, args.quick, args.pin)
