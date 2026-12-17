"""Compile and replay the portable suite on the offline trapped-ion model."""
import argparse
import json
from pathlib import Path
from time import perf_counter

from qiskit import qpy

from mlirq_qiskit.experiments.portable import check_equivalence, workloads
from mlirq_qiskit.pipeline import Registry, register_portable
from mlirq_qiskit.pipeline.ion import IonArchitecture, decode_ion, register_ion
from mlirq_qiskit.pipeline.portable import digest

CONFIG = Path(__file__).parent / "pipelines"


def write(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def evaluate(output):
    profile = json.loads((CONFIG / "ion-offline.json").read_text())
    recipe = json.loads((CONFIG / "ion.json").read_text())
    device = IonArchitecture(**profile)
    registry = Registry()
    register_portable(registry)
    register_ion(registry)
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
            path = output / f"{source.name}.ion.json"
            path.write_bytes(result.value)
            metrics = {s["pass"]: s["metrics"] for s in result.report["steps"]}
            with (output / f"{source.name}.qpy").open("rb") as stream:
                restored, = qpy.load(stream)
            payload = path.read_bytes()
            decoded, layout = decode_ion(payload, device, restored)
            if digest(json.loads(payload)) != metrics["ion.emit"]["program_sha256"]:
                raise ValueError("Package changed after emission")
            check = check_equivalence(restored, decoded, layout, layout)
            write(output / f"{source.name}.trace.json",
                  dict(result.report, recipe_sha256=digest(recipe), oracle=check))
            row.update(passed=True, source_sha256=metrics["portable.manifest"]["source_sha256"],
                       **metrics["ion.lower"], **check)
        except Exception as exc:
            row["error"] = str(exc)
            print(source.name, exc)
    passed = sum(r["passed"] for r in rows)
    write(output / "summary.json", dict(passed=passed, total=len(rows), cases=rows))
    print(device.name, passed, "/", len(rows))
    return passed == len(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New output directory")
    raise SystemExit(0 if evaluate(parser.parse_args().output) else 1)
