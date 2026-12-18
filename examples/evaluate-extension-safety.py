"""RQ3: offline, paired extension faults on frozen V5 compiler hosts."""
import argparse
from collections import Counter
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
import sys

from qiskit import qpy

from mlirq_qiskit.experiments.portable import workloads
from mlirq_qiskit.models import atom
from mlirq_qiskit.models.portable import digest, source_record
from rq1.ledger import ROOT
from rq2 import ion_load, sc_timing
from rq2.history import HASHES, load
from rq3.study import configurations, preflight, probe, table, write

V5 = "eb907a68502c3af401768129f2e6f6cdcd5ce9de"
CONFIG = ROOT / "examples/pipelines"
CORPUS = "9502dcca03139a335fe23262ecd72721474fd38bb56a8987a40c69c692aa30b8"


def devices():
    def profile(name):
        return json.loads((CONFIG / f"{name}-offline.json").read_text())

    target = profile("ibm")["devices"]["ibm_fez"]["target_sha256"]
    return {"atom": atom.AtomArchitecture(**profile("atom")),
            "ion": ion_load.LoadProfile(**profile("ion"), sensitive=(4, 0)),
            "sc": sc_timing.fez_slice(target)}


def snapshot(circuits):
    packages = {k: version(k) for k in ("qiskit", "qiskit-ibm-runtime", "numpy")}
    if packages["qiskit"] != "2.5.2" or packages["qiskit-ibm-runtime"] != "0.47.0":
        raise ValueError("Use Qiskit 2.5.2 with qiskit-ibm-runtime 0.47.0")
    manifest = {c.name: digest(source_record(c)) for c in circuits}
    if len(circuits) != 24 or digest(manifest) != CORPUS:
        raise ValueError("Original workload changed")
    adapters = [f"examples/rq2/cross_{h}.py" for h in ("mlirq", "qiskit")]
    files = [*adapters, "python/mlirq_qiskit/pipeline/core.py", "examples/rq1/qiskit_host.py",
             "examples/evaluate-cross-architecture.py", "python/mlirq_qiskit/experiments/portable.py"]
    for pattern in ("python/mlirq_qiskit/models/*.py", "examples/rq3/*.py",
                    "examples/rq2/*.py", "python/mlirq_qiskit/pipeline/*.py"):
        files.extend(str(p.relative_to(ROOT)) for p in ROOT.glob(pattern))
    files.append("examples/evaluate-extension-safety.py")
    hashes = {p: sha256((ROOT/p).read_bytes()).hexdigest() for p in sorted(set(files))}
    if [hashes[p] for p in adapters] != HASHES["v5"]:
        raise ValueError("V5 adapter drift")
    return dict(baseline=V5, python=sys.version.split()[0], packages=packages,
                circuits=manifest, files=hashes)


def summarize(rows):
    groups = {}
    for r in rows:
        for group in ("all", r["model"]):
            arm = groups.setdefault(group, {}).setdefault(r["host"], {})
            arm.setdefault(r["case"], Counter())[r["status"]] += 1
    return groups


def evaluate(output):
    circuits = list(workloads())
    metadata = snapshot(circuits)
    profiles = devices()
    v5 = load("rq2.reference", ROOT / "examples/evaluate-cross-architecture.py")
    output.mkdir(parents=True, exist_ok=False)
    inputs, objects = output / "inputs", output / "objects"
    inputs.mkdir()
    objects.mkdir()
    write(output / "manifest.json", metadata)
    mapped = {}
    for c in circuits:
        with (inputs / f"{c.name}.qpy").open("wb") as f:
            qpy.dump(c, f)
        mapped[c.name] = v5.map_input(c, profiles["sc"], inputs / f"{c.name}.physical.qpy")
    plans, execution = [], []
    for model, device in profiles.items():
        configs = configurations(model, device)
        plans.extend(preflight(model, device, configs))
        write(output / f"{model}.json", dict(device=device.describe(), recipes=configs))
        for c in circuits:
            execution.extend(probe(objects, model, device, c, mapped[c.name], configs))
        print(model, "completed", len(circuits), "inputs", flush=True)
    table(output / "planning.csv", plans)
    table(output / "execution.csv", execution)
    # Compare outcomes separately from raw QPY identifiers, which can vary
    # with the serialized order of ancillary registers between processes.
    table(output / "outcomes.csv", [{k: v for k, v in row.items() if k != "sha256"}
                                    for row in execution])
    summary = {"planning": summarize(plans), "runtime": summarize(execution)}
    write(output / "summary.json", summary)
    print(json.dumps(summary["runtime"]["all"], sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New directory, never overwritten")
    evaluate(parser.parse_args().output)
