"""Paper RQ3: offline QRisk and CZ exclusion composition on saved device times."""
import argparse
import csv
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import platform

import qiskit
from qiskit import qpy, transpile

from mlirq_qiskit import NativeCompiler
from mlirq_qiskit.experiments.portable import workloads
from mlirq_qiskit.matching import count_patterns
from mlirq_qiskit.pipeline.crosstalk import export_schedule

from specialization import CATALOG, HERE, PAIRS, SIZES, devices, maxcut, mixed, paths, recipe, registry
from specialization.audit import audit, ideal, trace

ARMS = {"asap": ("asap", False), "P": ("asap", True), "C": ("avoid", False),
        "P+C": ("avoid", True), "serial": ("serial", False), "swapped": ("avoid", False)}


def save(path, value):
    path.write_text(json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n")


def count(qc, name):
    return sum(count_patterns(qc, CATALOG, name).values())


def inputs(device):
    for n in SIZES:
        for remote in (False, True):
            yield ("remote" if remote else "mixed"), mixed(n, remote=remote), mixed(
                n, device.name, remote=remote)
    for logical in workloads():
        # No injection, no search for hits, no forced layout. Standard O3 on
        # the reduced timing-only Target; the full IBM device is not modeled.
        circuit = transpile(logical, target=device.target, optimization_level=3,
                            seed_transpiler=17, num_processes=1)
        if any(count(circuit, name) for name in PAIRS):
            raise ValueError("New match on ordinary input; cannot assume identity for replay")
        yield "ordinary", circuit, circuit

    for layout in paths(device):
        for depth in (1, 2, 4):
            logical = maxcut(layout, depth)
            circuit = transpile(logical, target=device.target, optimization_level=3,
                                seed_transpiler=17, initial_layout=list(layout), num_processes=1)
            if any(count(circuit, name) for name in PAIRS):
                raise ValueError("Unexpected match in MaxCut control")
            yield "maxcut", circuit, circuit


def evaluate(device, out, compiler):
    reg = registry(device, compiler)
    cfg = {k: recipe(device, mode, p and compiler is not None)
           for k, (mode, p) in ARMS.items()}
    save(out / "device.json", device.describe())
    save(out / "recipes.json", cfg)
    other, = set(PAIRS) - {device.name}
    swapped = replace(device, conflicts=(PAIRS[other],), profile=f"swapped-from-{other}")
    # Only the scheduling constraint changes; score every arm against the
    # original rule, using the original target's operations and durations.
    plans = {k: (registry(swapped, compiler) if k == "swapped" else reg).plan(v)
             for k, v in cfg.items()}
    for cohort, source, golden in inputs(device):
        path = out / source.name
        path.mkdir()
        with (path / "input.qpy").open("wb") as f:
            qpy.dump(source, f)
        reference = ideal(source)
        before = count(source, device.name)
        for arm, plan in plans.items():
            p = ARMS[arm][1]
            use_fixture = p and compiler is None
            result = plan.run(golden if use_fixture else source)
            value = result.value
            bare = value.bound.circuit
            if list(trace(bare)) != list(trace(golden if p else source)):
                raise ValueError(f"Unexpected physical rewrite on {source.name}/{arm}")
            after = count(bare, device.name)
            if after != (0 if p else before) or count(bare, other) != count(source, other):
                raise ValueError("Wrong active or inactive pattern count")
            metrics = result.analyses["sc.exposure"]
            selected = swapped if arm == "swapped" else device
            emitted = export_schedule(value, selected)
            error, overlaps, exposure = audit(path / (arm + ".qpy"), emitted, reference,
                                              value, selected, metrics, device.conflicts)
            save(path / (arm + ".json"), {
                "report": result.report, "starts_dt": value.starts,
                "pattern_replay": use_fixture, "ideal_error": error,
                "evaluated_overlaps": overlaps, "evaluated_exposure_dt": exposure})
            yield dict(snapshot=device.revision, cohort=cohort, case=source.name, arm=arm,
                       before=before, after=after, inactive=count(bare, other),
                       cz=int(bare.count_ops().get("cz", 0)), overlaps=overlaps,
                       exposure_dt=exposure, makespan_dt=metrics["makespan_dt"],
                       delays=emitted.count_ops().get("delay", 0), max_error=error)


def run(output, compiler):
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    for device in devices():
        folder = output / device.revision
        folder.mkdir()
        rows.extend(evaluate(device, folder, compiler))
        print(device.revision, len(rows), "audited QPY outputs so far", flush=True)
    with (output / "cases.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    summary = {}
    for row in rows:
        group = row["snapshot"] + "/" + row["cohort"] + "/" + row["arm"]
        entry = summary.setdefault(group, dict(cases=0, exposed=0, patterns=0, overlaps=0,
                                                exposure_dt=0, makespan_dt=0))
        entry["cases"] += 1
        entry["exposed"] += int(row["overlaps"] > 0)
        entry["patterns"] += row["after"]
        for key in ("overlaps", "exposure_dt", "makespan_dt"):
            entry[key] += row[key]
    save(output / "summary.json", dict(
        groups=summary, hardware_submitted=False, profile="synthetic-v1",
        pattern_mode="native" if compiler else "archived-block-replay",
        python=platform.python_version(), qiskit=qiskit.__version__,
        max_error=max(r["max_error"] for r in rows), outputs=len(rows),
        model_files={p.name: sha256(p.read_bytes()).hexdigest() for p in HERE.glob("*.json")}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--replay", action="store_true", help="Use archived QRisk block outputs")
    mode.add_argument("--mlirq-opt", type=Path, help="Run the actual native QRisk extension")
    args = parser.parse_args()
    run(args.output, None if args.replay else NativeCompiler(args.mlirq_opt))
