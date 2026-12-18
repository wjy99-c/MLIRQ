"""RQ2 V4/V5. Execute both hosts, retain circuits and independently check outputs."""
import argparse
from collections import Counter
import csv
from hashlib import sha256
from importlib.metadata import version
from itertools import combinations, permutations
import json
from pathlib import Path
import sys

from qiskit import QuantumCircuit, qpy, transpile

from mlirq_qiskit.experiments.portable import check_equivalence, workloads
from mlirq_qiskit.models import ion
from mlirq_qiskit.pipeline import wire_map
from rq1.ledger import ROOT
from rq2 import ion_load, sc_timing as sc
from rq2.history import VERSIONS, accounting, endpoints, load

CONFIG = ROOT / "examples/pipelines"
CAPS = range(6)


def write(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n")


def save(path, rows):
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def stress():
    """Six additional controls. The distant edges are a negative control."""
    for kind, edges in [("near", [(0, 1), (2, 3)]),
                        ("far", [(0, 1), (4, 5)]),
                        ("chain", [(0, 1), (2, 3), (4, 5)])]:
        for rounds in (1, 3):
            circuit = QuantumCircuit(6, 6, name=f"{kind}-{rounds}")
            for _ in range(rounds):
                circuit.h(range(6))
                for edge in edges:
                    circuit.cz(*edge)
            circuit.measure(range(6), list(reversed(range(6))))
            yield circuit


def map_input(circuit, device, path):
    physical = transpile(circuit, target=device.target, optimization_level=1,
                         seed_transpiler=17, routing_method="basic",
                         initial_layout=list(range(circuit.num_qubits)))
    with path.open("wb") as f:
        qpy.dump(physical, f)
    return path.read_bytes()


def recipes(device, optimized, cap=None):
    if isinstance(device, ion_load.LoadProfile):
        cfg = json.loads((CONFIG / "ion.json").read_text())
        first, last = cfg["steps"][:2], cfg["steps"][2:]
        transform, count, limit, key = "ion.balance", "ion.load", "ion.limit", "max_zz"
    else:
        cfg = dict(version=1, architecture=device.name, input="sc.native", output="sc.timed")
        first, last = [{"pass": "sc.schedule"}], []
        transform, count, limit, key = "sc.separate", "sc.conflicts", "sc.limit", "max_overlaps"
    if optimized:
        first.append({"pass": transform})
    if cap is not None:
        first.extend([{"pass": count}, {"pass": limit, "options": {key: cap}}])
    return dict(cfg, steps=first + last)


def check_ion(path, device, source, optimized):
    """Recount physical ZZ gates, then enumerate all injections as an independent bound."""
    raw = path.read_bytes()
    decoded, layout = ion.decode_ion(raw, device, source)
    error = check_equivalence(source, decoded, layout, layout)["max_error"]
    gates = [g["ions"] for g in json.loads(raw)["gates"] if g["gate"] == "zz"]
    counts = Counter(q for pair in gates for q in pair)
    score = max(counts[q] for q in device.sensitive)
    loads = [counts[q] for q in layout]
    optimum = min(max((v for v, q in zip(loads, perm) if q in device.sensitive), default=0)
                  for perm in permutations(device.ions, len(layout)))
    if optimized and score != optimum:
        raise ValueError("Layout did not attain the minimum peak load")
    return score, None, error


def check_sc(path, device, source, payload):
    """Replay the on-disk record and count intersections independently, by occupied ticks."""
    data = json.loads(path.read_text())
    sc.verify(sc.Timed(payload, data), device)
    decoded = sc.read(payload, device)
    layout = wire_map(decoded)
    error = check_equivalence(source, decoded, layout["initial"], layout["final"])["max_error"]
    active = []
    for row in data["events"]:
        if row["gate"] == "cz":
            active.append((min(row["qubits"]), set(range(row["start"], row["end"]))))
    # On the six-site line, neighboring disjoint edges have lower endpoints two apart.
    score = sum(abs(i - j) == 2 and not a.isdisjoint(b)
                for (i, a), (j, b) in combinations(active, 2))
    return score, max(r["end"] for r in data["events"]), error


def execute(name, plan, value):
    result = plan.run(value if isinstance(value, bytes) else value.copy())
    data = result.value if name == "mlirq" else result
    if isinstance(data, sc.Timed):
        if data.payload != value:
            raise ValueError("Unexpected change to physical QPY")
        return json.dumps(data.record, sort_keys=True, allow_nan=False).encode()
    return data


def compare(folder, device, inputs, hosts):
    folder.mkdir()
    physical = isinstance(device, sc.Slice)
    rejected = sc.ConflictLimit if physical else ion_load.LoadLimit
    write(folder / "device.json", device.describe())
    cases, policies, configs = [], [], {}
    for optimized, mode in enumerate(("base", "optimized")):
        out = folder / mode
        out.mkdir()
        for host in hosts:
            (out / host).mkdir()
        for cap in (None, *CAPS):
            cfg = recipes(device, optimized, cap)
            configs[f"{mode}-{cap}"] = cfg
            plans = {k: host.configured(device, cfg) for k, host in hosts.items()}
            for cohort, source, value in inputs:
                key = dict(cohort=cohort, circuit=source.name, mode=mode)
                if cap is None:
                    actual = {}
                    for name, plan in plans.items():
                        path = out / name / f"{source.name}.json"
                        path.write_bytes(execute(name, plan, value))
                        stats = (check_sc(path, device, source, value) if physical
                                 else check_ion(path, device, source, optimized))
                        actual[name] = (*stats, sha256(path.read_bytes()).hexdigest())
                    if actual["mlirq"] != actual["qiskit"]:
                        raise ValueError(f"Host mismatch: {key}")
                    score, end, error, digest = actual["mlirq"]
                    cases.append(dict(**key, score=score, finish_dt=end, max_error=error, sha256=digest))
                    continue
                ref = refs[source.name]
                row = dict(**key, cap=cap, expected="accept" if ref["score"] <= cap else "reject")
                for name, plan in plans.items():
                    try:
                        data = execute(name, plan, value)
                        row[name] = "accept" if sha256(data).hexdigest() == ref["sha256"] else "changed"
                    except Exception as exc:
                        if not isinstance(exc, rejected) and not isinstance(exc.__cause__, rejected):
                            raise
                        row[name] = "reject"
                    if row[name] != row["expected"]:
                        raise ValueError(f"Unexpected admission: {row}")
                policies.append(row)
            if cap is None:
                refs = {r["circuit"]: r for r in cases if r["mode"] == mode}
    save(folder / "cases.csv", cases)
    save(folder / "budgets.csv", policies)
    write(folder / "recipes.json", configs)
    return summarize(cases, physical)



def summarize(cases, physical):
    stats = {}
    for cohort in sorted({r["cohort"] for r in cases}):
        groups = [[r for r in cases if r["cohort"] == cohort and r["mode"] == m]
                  for m in ("base", "optimized")]
        before, after = groups
        pairs = list(zip(before, after, strict=True))
        if any(a["circuit"] != b["circuit"] or b["score"] > a["score"] for a, b in pairs):
            raise ValueError("Unmatched cases or higher burden")
        info = dict(inputs=len(before), decisions=2 * len(CAPS) * len(before),
                    score=[sum(r["score"] for r in rows) for rows in groups],
                    improved=sum(a["score"] > b["score"] for a, b in pairs),
                    admitted=[[sum(r["score"] <= cap for r in rows) for cap in CAPS]
                              for rows in groups])
        if physical:
            if info["score"][1]:
                raise ValueError("Unresolved overlaps")
            info["finish_dt"] = [sum(r["finish_dt"] for r in rows) for rows in groups]
            info["extra_dt"] = {a["circuit"]: b["finish_dt"] - a["finish_dt"]
                                for a, b in pairs if a["finish_dt"] != b["finish_dt"]}
        stats[cohort] = info
    return stats


def unchanged(base, trial):
    for file in ("cases.csv", "budgets.csv"):
        if (base / file).read_bytes() != (trial / file).read_bytes():
            raise ValueError(f"Regression: {trial / file}")


def evaluate(output, archive):
    versions = {k: version(k) for k in ("qiskit", "qiskit-ibm-runtime", "numpy")}
    profile = json.loads((CONFIG / "ibm-offline.json").read_text())
    if versions["qiskit"] != profile["qiskit"] or versions["qiskit-ibm-runtime"] != profile["runtime"]:
        raise ValueError("Use Qiskit 2.5.2 and qiskit-ibm-runtime 0.47.0")
    output.mkdir(parents=True, exist_ok=False)
    hosts, files = endpoints(archive, output / "snapshot")
    rows, metrics = accounting(files)
    save(output / "effort.csv", rows)
    write(output / "files.json", metrics)
    summary = dict(versions=versions, python=sys.version.split()[0], commits=VERSIONS, caps=list(CAPS))
    ion_cfg = json.loads((CONFIG / "ion-offline.json").read_text())
    fez = sc.fez_slice(profile["devices"]["ibm_fez"]["target_sha256"])
    primary = list(workloads())
    inputs = [("original", c, c) for c in primary]
    mapped = []
    folder = output / "inputs"
    folder.mkdir()
    for cohort, circuits in (("original", primary), ("stress", list(stress()))):
        for c in circuits:
            with (folder / f"{c.name}.qpy").open("wb") as stream:
                qpy.dump(c, stream)
            mapped.append((cohort, c, map_input(c, fez, folder / f"{c.name}.physical.qpy")))
    for release, adapters in hosts.items():
        folder = output / release
        folder.mkdir()
        # Run the unchanged V3 driver with the two adapters of this revision.
        driver = load("rq2.v3_checks", ROOT / "examples/evaluate-evolution.py")
        driver.mlirq_host, driver.qiskit_recipe = adapters["mlirq"], adapters["qiskit"]
        if not driver.evaluate(folder / "legacy"):
            raise ValueError(f"Legacy workload failed: {release}")
        stats = summary[release] = {}
        if release == "v3":
            continue
        unchanged(output / "v3/legacy", folder / "legacy")
        for sensitive in ((4, 0), (5, 6)):
            device = ion_load.LoadProfile(**ion_cfg, sensitive=sensitive)
            key = "ion_" + "_".join(map(str, sensitive))
            stats[key] = compare(folder / key, device, inputs, adapters)
            if release == "v5":
                unchanged(output / "v4" / key, folder / key)
        if release == "v5":
            stats["sc"] = compare(folder / "sc", fez, mapped, adapters)
        print(release, stats, flush=True)
    write(output / "summary.json", summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--snapshots", type=Path, help="Verified archive instead of local Git history")
    args = parser.parse_args()
    evaluate(args.output, args.snapshots)
