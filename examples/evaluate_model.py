"""Compile and replay the portable suite on a serial offline model."""
import json
from pathlib import Path
from time import perf_counter

from qiskit import qpy

from mlirq_qiskit.experiments.portable import check_equivalence, workloads
from mlirq_qiskit.pipeline import Registry, register_portable
from mlirq_qiskit.pipeline.portable import digest

CONFIG = Path(__file__).parent / "pipelines"


def write(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def evaluate(output, model, architecture, register, decode):
    profile = json.loads((CONFIG / f"{model}-offline.json").read_text())
    recipe = json.loads((CONFIG / f"{model}.json").read_text())
    device = architecture(**profile)
    registry = Registry()
    register_portable(registry)
    register(registry)
    registry.register_architecture(device)
    plan = registry.plan(recipe)
    output.mkdir(parents=True, exist_ok=False)
    write(output / "profile.json", profile)
    write(output / "recipe.json", recipe)
    rows = []
    for source in workloads():
        row = dict(input=source.name, device=device.name, passed=False)
        rows.append(row)
        try:
            with (output / f"{source.name}.qpy").open("wb") as stream:
                qpy.dump(source, stream)
            start = perf_counter()
            result = plan.run(source)
            row["seconds"] = perf_counter() - start
            path = output / f"{source.name}.{model}.json"
            path.write_bytes(result.value)
            metrics = {s["pass"]: s["metrics"] for s in result.report["steps"]}
            with (output / f"{source.name}.qpy").open("rb") as stream:
                restored, = qpy.load(stream)
            payload = path.read_bytes()
            decoded, layout, resources = decode(payload, device, restored, metrics)
            if digest(json.loads(payload)) != metrics[f"{model}.emit"]["program_sha256"]:
                raise ValueError("Package changed after emission")
            check = check_equivalence(restored, decoded, layout, layout)
            write(output / f"{source.name}.trace.json",
                  dict(result.report, recipe_sha256=digest(recipe), oracle=check))
            row.update(passed=True, source_sha256=metrics["portable.manifest"]["source_sha256"],
                       **resources, **check)
        except Exception as exc:
            row["error"] = str(exc)
            print(source.name, exc)
    passed = sum(r["passed"] for r in rows)
    write(output / "summary.json", dict(passed=passed, total=len(rows), cases=rows))
    print(device.name, passed, "/", len(rows))
    return passed == len(rows)
