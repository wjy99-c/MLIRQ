"""Reproduce the three-architecture comparison and the separate IBM holdout."""
import argparse
import ast
import csv
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys

from mlirq_qiskit.experiments.portable import workloads
from mlirq_qiskit.pipeline.portable import digest, source_record

ROOT = Path(__file__).resolve().parents[1]
CORE = "677802b2d5946e493f99462f597b092cb82eb8fe05be5e250c2b8f70f8064617"
MANIFEST = "9502dcca03139a335fe23262ecd72721474fd38bb56a8987a40c69c692aa30b8"
SUITES = {"superconducting": ("ibm_fez", "ibm_marrakesh"),
          "ion": ("forte_model",), "atom": ("zoned_model",)}
HOLDOUT = "ibm_marrakesh"


def write(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


def size(path):
    source = (ROOT / path).read_text()
    skip = set()
    if path.endswith(".py"):
        for node in ast.walk(ast.parse(source)):
            if (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)):
                skip.update(range(node.lineno, node.end_lineno + 1))
    return sum(1 for i, line in enumerate(source.splitlines(), 1)
               if i not in skip and line.strip() and not line.lstrip().startswith("#"))


def ledger():
    """Measure modules on disk, separating existing dependencies from extensions."""
    core = "python/mlirq_qiskit/pipeline/core.py"
    rows = {"core_baseline": "cb7d64f39a03",
            "core_sha256": sha256((ROOT / core).read_bytes()).hexdigest(),
            "core_sloc": size(core),
            "shared": {p: size(p) for p in (
                "python/mlirq_qiskit/pipeline/portable.py",
                "python/mlirq_qiskit/models/portable.py",
                "python/mlirq_qiskit/pipeline/serial.py",
                "python/mlirq_qiskit/experiments/portable.py",
                "examples/evaluate_model.py", "examples/evaluate-architectures.py")}}
    for model in SUITES:
        profile = "ibm" if model == "superconducting" else model
        rows[model] = {
            "implementation": size(f"python/mlirq_qiskit/pipeline/{model}.py"),
            "shared_model": (0 if model == "superconducting" else
                             size(f"python/mlirq_qiskit/models/{model}.py")),
            "driver": size(f"examples/evaluate-{model}.py"),
            "tests": size(f"test/python/test_{model}.py"),
            "config": size(f"examples/pipelines/{model}.json")
                      + size(f"examples/pipelines/{profile}-offline.json"),
        }
    rows["core_unchanged"] = rows["core_sha256"] == CORE
    return rows


def summarize(rows):
    ok = [r for r in rows if r["passed"]]
    return dict(passed=len(ok), total=len(rows),
                max_error=max((r["max_error"] for r in ok), default=None),
                median_compile_ms=median(r["seconds"]*1000 for r in ok) if ok else None)


def evaluate(output):
    manifest = {c.name: digest(source_record(c)) for c in workloads()}
    if len(manifest) != 24 or digest(manifest) != MANIFEST:
        raise ValueError("Portable suite changed relative to the frozen M1 inputs")
    output.mkdir(parents=True, exist_ok=False)
    write(output / "manifest.json", manifest)
    write(output / "ledger.json", ledger())
    env = {k: version(k) for k in ("qiskit", "qiskit-ibm-runtime", "numpy")}
    write(output / "versions.json", dict(env, python=platform.python_version()))
    cases, groups, failed = [], {}, []
    for model, devices in SUITES.items():
        folder = output / model
        driver = ROOT / f"examples/evaluate-{model}.py"
        run = subprocess.run([sys.executable, str(driver), "--output", str(folder)])
        path = folder / "summary.json"
        records = json.loads(path.read_text())["cases"] if path.exists() else []
        results = {(r["device"], r["input"]): r for r in records}
        expected = {(d, name) for d in devices for name in manifest}
        if run.returncode or set(results) != expected or len(records) != len(expected):
            failed.append(model)
        for device in devices:
            batch = []
            for name, key in manifest.items():
                row = results.get((device, name), dict(input=name, device=device,
                                  passed=False, error="Missing driver result"))
                if row["passed"] and (row["source_sha256"] != key
                                      or not 0 <= row["max_error"] <= 1e-8):
                    row.update(passed=False, error="Source hash or oracle mismatch")
                row.update(model=model, split="holdout" if device == HOLDOUT else "primary")
                batch.append(row)
            groups[device] = summarize(batch)
            cases.extend(batch)
    primary = [r for r in cases if r["split"] == "primary"]
    report = dict(primary=summarize(primary), holdout=groups[HOLDOUT],
                  devices=groups, driver_failures=failed)
    write(output / "summary.json", report)
    with (output / "cases.csv").open("w", newline="") as stream:
        fields = ["split", "model", "device", "input", "passed", "max_error",
                  "seconds", "source_sha256", "error"]
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(cases)
    print(json.dumps(report, indent=2))
    return not failed and all(r["passed"] for r in cases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    raise SystemExit(0 if evaluate(parser.parse_args().output) else 1)
