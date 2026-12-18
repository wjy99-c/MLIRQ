"""RQ2. Compare evolving Qiskit and MLIRQ hosts with one frozen workload."""
import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path

import qiskit
from qiskit import qpy

from mlirq_qiskit.experiments.portable import check_equivalence, workloads
from mlirq_qiskit.models import atom, ion
from mlirq_qiskit.models.portable import digest, source_record
from rq2 import mlirq_host, motion, qiskit_recipe

VERSION = 3
CONFIG = Path(__file__).resolve().parent / "pipelines"
MANIFEST = "9502dcca03139a335fe23262ecd72721474fd38bb56a8987a40c69c692aa30b8"
M4 = {"ion": "9866485ef70a5ea33b3135d6611ec979a7d82a647dd9194c93c3a66f5e5dff38",
      "atom": "4ade7c5d2360b5ce95b5f5b275885070b2de61d1086cdf93cbe442880bfe6dad"}


def write(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


def recipes():
    original = {m: json.loads((CONFIG / f"{m}.json").read_text()) for m in M4}

    def extended(*passes, stop=False):
        cfg = original["atom"]
        steps = cfg["steps"][:-1] + [{"pass": "atom.track"}]
        steps.extend({"pass": "atom." + p} if isinstance(p, str) else p for p in passes)
        if not stop:
            steps += [{"pass": "atom.restore"}, {"pass": "atom.emit"}]
        return dict(cfg, steps=steps, output="atom.motion" if stop else cfg["output"])

    return dict(original, indexed=extended(stop=True), restored=extended(),
                reused=extended("reuse"))


def check(payload, source, device):
    if isinstance(device, ion.IonArchitecture):
        circuit, layout = ion.decode_ion(payload, device, source)
        stats = {}
    else:
        circuit, stats = atom.decode_atom(payload, device, source)
        layout = list(range(source.num_qubits))
        moves = [0] * source.num_qubits
        for event in json.loads(payload)["events"]:
            if event["gate"] == "move":
                moves[event["atoms"][0]] += 1
        stats["peak_moves"] = max(moves, default=0)
    return dict(check_equivalence(source, circuit, layout, layout), **stats)


def one(plan, host, source, device, path):
    result = plan.run(source.copy())
    value = result.value if host == "mlirq" else result
    if isinstance(value, motion.Motion):
        motion.verify(value, device)
        write(path.with_suffix(".index.json"), value.legs)
        value, _ = atom.emit(value.program, device)
    path.write_bytes(value)
    payload = path.read_bytes()
    return dict(check(payload, source, device), sha256=sha256(payload).hexdigest())


def budget_checks(output, cases, inputs):
    """Use serialized move counts, not the pass's analysis, as the policy oracle."""
    device = atom.AtomArchitecture(**json.loads((CONFIG / "atom-offline.json").read_text()))
    baseline = {(r["recipe"], r["circuit"]): r for r in cases if r["passed"]}
    hosts = {"mlirq": mlirq_host, "qiskit": qiskit_recipe}
    rows = []
    configs = {}
    for variant in ("restored", "reused"):
        recipe = recipes()[variant]
        for cap in range(0, 11, 2):
            suffix = [{"pass": "atom.count"},
                      {"pass": "atom.limit", "options": {"max_moves": cap}}]
            steps = recipe["steps"]
            cfg = dict(recipe, steps=steps[:-2] + suffix + steps[-2:])
            configs[f"{variant}-{cap}"] = cfg
            plans = {k: host.configured(device, cfg) for k, host in hosts.items()}
            for source in inputs:
                reference = baseline.get((variant, source.name))
                row = dict(variant=variant, cap=cap, circuit=source.name)
                row["expected"] = ("missing" if reference is None else
                                   "accept" if reference["peak_moves"] <= cap else "reject")
                for name, plan in plans.items():
                    try:
                        result = plan.run(source.copy())
                        data = result.value if name == "mlirq" else result
                        row[name] = ("accept" if reference and
                                     sha256(data).hexdigest() == reference["sha256"]
                                     else "changed")
                    except Exception as exc:
                        if isinstance(exc, motion.MovementLimit) or isinstance(
                                exc.__cause__, motion.MovementLimit):
                            row[name] = "reject"
                        else:
                            row[name] = f"{type(exc).__name__}: {exc}"
                row["passed"] = row["expected"] == row["mlirq"] == row["qiskit"]
                rows.append(row)
    write(output / "policies.json", configs)
    with (output / "budgets.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    return dict(total=len(rows), passed=sum(r["passed"] for r in rows),
                accepted={variant: [sum(r["variant"] == variant and r["cap"] == cap
                                        and r["passed"] and r["expected"] == "accept" for r in rows)
                                    for cap in range(0, 11, 2)]
                          for variant in ("restored", "reused")})


def evaluate(output):
    if qiskit.__version__ != "2.5.2":
        raise ValueError("RQ2 requires Qiskit 2.5.2")
    inputs = list(workloads())
    manifest = {c.name: digest(source_record(c)) for c in inputs}
    if len(manifest) != 24 or digest(manifest) != MANIFEST:
        raise ValueError("Workload drift")
    output.mkdir(parents=True, exist_ok=False)
    write(output / "manifest.json", manifest)
    for source in inputs:
        with (output / f"{source.name}.qpy").open("wb") as f:
            qpy.dump(source, f)

    cases, results = [], {}
    for name, cfg in recipes().items():
        model = "ion" if name == "ion" else "atom"
        cls = ion.IonArchitecture if model == "ion" else atom.AtomArchitecture
        device = cls(**json.loads((CONFIG / f"{model}-offline.json").read_text()))
        folder = output / name
        folder.mkdir()
        write(folder / "recipe.json", cfg)
        plans = {"mlirq": mlirq_host.configured(device, cfg),
                 "qiskit": qiskit_recipe.configured(device, cfg)}
        for host in plans:
            (folder / host).mkdir()
        batch = {}
        for source in inputs:
            row = dict(recipe=name, circuit=source.name, passed=False)
            cases.append(row)
            actual = {}
            for host, plan in plans.items():
                try:
                    path = folder / host / f"{source.name}.json"
                    actual[host] = one(plan, host, source, device, path)
                except Exception as exc:
                    row[host + "_error"] = str(exc)
            if len(actual) != 2 or actual["mlirq"] != actual["qiskit"]:
                continue
            row.update(actual["mlirq"], passed=True)
            batch[source.name] = row["sha256"]
        key = digest(batch)
        reference = "cfd5241ea9edbc24a2da1754965918f065fe2f03bff732522f42e7d68718117d" if name == "reused" else M4[model]
        results[name] = dict(total=len(inputs), passed=len(batch), digest=key,
                             reference_version="V2" if name == "reused" else "M4",
                             reference_match=key == reference)
    with (output / "cases.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(dict.fromkeys(k for r in cases for k in r)))
        writer.writeheader()
        writer.writerows(cases)
    ok = all(r["passed"] for r in cases) and all(
        r["reference_match"] for r in results.values())
    old = {r["circuit"]: r for r in cases if r["recipe"] == "atom" and r["passed"]}
    optimized = [r for r in cases if r["recipe"] == "reused" and r["passed"]]
    deltas = []
    for row in optimized:
        if row["circuit"] in old:
            before = old[row["circuit"]]
            deltas.append({k: before[k] - row[k] for k in ("moves", "distance_um", "finish_us")})
    saved = {k: sum(d[k] for d in deltas) for k in ("moves", "distance_um", "finish_us")}
    saved["changed"] = sum(d["moves"] > 0 for d in deltas)
    ok = ok and saved["moves"] > 0 and all(min(d.values()) >= -1e-9 for d in deltas)
    budgets = budget_checks(output, cases, inputs)
    ok = ok and budgets["total"] == budgets["passed"]
    write(output / "summary.json", dict(version=VERSION, success=ok, recipes=results,
                                        saved=saved, budgets=budgets))
    print("V", VERSION, {k: v["passed"] for k, v in results.items()}, "success:", ok)
    return ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    raise SystemExit(0 if evaluate(parser.parse_args().output) else 1)
