"""Aggregate first within trials and then over cases; never pool repeats as circuits."""
import argparse
from pathlib import Path
from collections import Counter, defaultdict
import csv
from statistics import median, quantiles

from rq4.arms import ARMS
from rq3.study import table, write


def read(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def paired(rows):
    groups = defaultdict(dict)
    for r in rows:
        groups[r["model"], r["circuit"], int(r["counts"])][r["arm"]] = r
    for (model, circuit, counts), data in sorted(groups.items()):
        if set(data) != set(ARMS) or len({v["sha256"] for v in data.values()}) != 1:
            raise ValueError("Unpaired cell")
        q, qc, m, b = (float(data[a]["wall_ms"]) for a in ARMS)
        info = dict(model=model, circuit=circuit, counts=counts, wall_ratio=m/q,
                    extra_ms=m-q, mlirq_count_delta_ms=m-b, qiskit_count_delta_ms=qc-q,
                    mlirq_count_fraction=(m-b)/m)
        for arm in ARMS:
            for metric in ("wall_ms", "cpu_ms", "peak_kib"):
                info[f"{arm}_{metric}"] = float(data[arm][metric])
        yield info


def summarize(folder):
    rows = read(folder / "cases.csv")
    times = read(folder / "trials.csv")
    ns = defaultdict(list)
    positions = defaultdict(Counter)
    for t in times:
        k = tuple(t[f] for f in ("model", "circuit", "counts", "arm"))
        ns[k].append(int(t["wall_ns"]))
        positions[k][int(t["position"])] += 1
    scale = []
    for r in rows:
        k = tuple(r[f] for f in ("model", "circuit", "counts", "arm"))
        if (median(ns[k]) / 1e6 != float(r["wall_ms"]) or r["oracle"] != "ok"
                or any(positions[k][i]*4 != len(ns[k]) for i in range(4))):
            raise ValueError(f"Invalid or unbalanced cell {k}")
        if r["cohort"] == "scale":
            lo, _, hi = quantiles(ns[k], n=4, method="inclusive")
            scale.append(dict(**r, wall_q1_ms=lo / 1e6, wall_q3_ms=hi / 1e6))
    pairs = list(paired(rows))
    if len(pairs)*4 != len(rows) or len(ns) != len(rows):
        raise ValueError("Incomplete or duplicated rows")
    table(folder / "paired.csv", pairs)
    table(folder / "scale.csv", scale)
    planning = read(folder / "planning.csv")
    summary = dict(cells=len(pairs), timed_runs=len(times), memory_runs=len(rows),
                   planning_runs=len(planning), models={})
    for model in ("atom", "ion", "sc"):
        cases = [r for r in pairs if r["model"] == model and not r["circuit"].startswith("chain-")]
        med = {key: median(r[key] for r in cases) for key in cases[0]
               if key not in ("model", "circuit", "counts")}
        for arm in ARMS:
            med[f"{arm}_plan_ms"] = median(int(r["plan_ns"]) for r in planning
                                           if r["arm"] == arm and
                                           r["recipe"] == f"{model}-original-1") / 1e6
        med["n"] = len(cases)
        if len(cases) > 1:
            med["wall_ratio_quartiles"] = quantiles(
                (r["wall_ratio"] for r in cases), n=4, method="inclusive")
        summary["models"][model] = med
    write(folder / "summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Finished experiment directory")
    result = summarize(parser.parse_args().folder)
    print(result["cells"], "cells,", result["timed_runs"], "wall/CPU measurements")
