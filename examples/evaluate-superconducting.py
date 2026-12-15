"""Offline M1 evaluation; never constructs a Runtime service or submits a job."""
import argparse
from importlib.metadata import version
import json
from pathlib import Path
from time import perf_counter

from qiskit import qpy
from qiskit_ibm_runtime.fake_provider import FakeFez, FakeMarrakesh

from mlirq_qiskit.experiments.portable import check_equivalence, workloads
from mlirq_qiskit.pipeline import (
    QiskitArchitecture, Registry, register_portable, register_qiskit,
    register_superconducting, wire_map,
)
from mlirq_qiskit.pipeline.portable import digest

CONFIG = Path(__file__).parent / "pipelines"
PROVIDERS = {"FakeFez": FakeFez, "FakeMarrakesh": FakeMarrakesh}


def write(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


def prepare():
    profiles = json.loads((CONFIG / "ibm-offline.json").read_text())
    recipe = json.loads((CONFIG / "superconducting.json").read_text())
    for package, key in (("qiskit", "qiskit"), ("qiskit-ibm-runtime", "runtime")):
        if version(package) != profiles[key]:
            raise ValueError(f"Snapshot requires {package}=={profiles[key]}")
    registry = Registry()
    register_portable(registry)
    register_qiskit(registry)
    register_superconducting(registry)
    for name, profile in profiles["devices"].items():
        fake = PROVIDERS[profile["provider"]]()
        device = QiskitArchitecture(name, f"{fake.name}@{profiles['runtime']}", fake.target)
        if (fake.name != name.replace("ibm_", "fake_", 1)
                or device.describe()["target_sha256"] != profile["target_sha256"]):
            raise ValueError(f"Snapshot mismatch for {name}")
        registry.register_architecture(device)
    return registry, profiles, recipe


def evaluate(output):
    registry, profiles, recipe = prepare()
    output.mkdir(parents=True, exist_ok=False)
    write(output / "profiles.json", profiles)
    circuits = list(workloads())
    for source in circuits:
        with (output / f"{source.name}.qpy").open("wb") as stream:
            qpy.dump(source, stream)

    rows = []
    for name in profiles["devices"]:
        cfg = dict(recipe, architecture=name)
        plan = registry.plan(cfg)
        directory = output / name
        directory.mkdir()
        write(directory / "recipe.json", cfg)
        for source in circuits:
            row = {"device": name, "input": source.name, "passed": False}
            rows.append(row)
            try:
                start = perf_counter()
                result = plan.run(source)
                elapsed = perf_counter() - start
                restored = result.value.circuit()
                layout = wire_map(restored)
                check = check_equivalence(source, restored, layout["initial"], layout["final"])
                metrics = {s["pass"]: s["metrics"] for s in result.report["steps"]}
                if layout != metrics["sc.profile"]["wire_map"]:
                    raise ValueError("QPY changed layout, phase or readout mapping")
                trace = dict(result.report, recipe_sha256=digest(cfg), oracle=check)
                row.update(seconds=elapsed, source_sha256=metrics["portable.manifest"]["source_sha256"],
                           two_qubit_gates=metrics["sc.profile"]["two_qubit_gates"],
                           asap_seconds=metrics["target.estimate"]["asap_seconds"], **check)
            except Exception as error:
                row["error"] = str(error)
                print(name, source.name, error, flush=True)
                continue
            write(directory / f"{source.name}.json", trace)
            (directory / f"{source.name}.qpy").write_bytes(result.value.payload)
            row["passed"] = True
        print(name, sum(r["passed"] for r in rows if r["device"] == name),
              "/", len(circuits), flush=True)
    passed = sum(r["passed"] for r in rows)
    write(output / "summary.json", {"passed": passed, "total": len(rows), "cases": rows})
    return passed == len(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New directory for QPY and traces")
    raise SystemExit(0 if evaluate(parser.parse_args().output) else 1)
