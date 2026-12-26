"""RQ1 E2/E3: pair two Qiskit hosts with MLIRQ using the frozen M4 suite."""
import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path
import platform

import numpy
import qiskit
from qiskit import qpy
from qiskit.passmanager import PropertySet

from mlirq_qiskit.experiments.portable import check_equivalence, workloads
from mlirq_qiskit.models import atom, ion
from mlirq_qiskit.models.portable import digest, source_record
from rq1 import mlirq_host, qiskit_host, qiskit_recipe
from rq1.ledger import ADAPTERS, CONFIG, PROFILES, ROOT, ledger

# Hash of {source_name: hash} with sorted keys (see models.portable.digest).
# M4 output hashes are over the exact bytes, including JSON whitespace.
INPUTS = "9502dcca03139a335fe23262ecd72721474fd38bb56a8987a40c69c692aa30b8"
REFERENCE = {
    "ion": "9866485ef70a5ea33b3135d6611ec979a7d82a647dd9194c93c3a66f5e5dff38",
    "atom": "4ade7c5d2360b5ce95b5f5b275885070b2de61d1086cdf93cbe442880bfe6dad",
}


def write(path, obj):
    path.write_text(json.dumps(obj, indent=2, allow_nan=False) + "\n")


def compile_one(host, plan, circuit):
    if host == "mlirq":
        result = plan.run(circuit)
        return result.value, {s["pass"]: s["metrics"] for s in result.report["steps"]}
    properties = PropertySet()
    payload = plan.run(circuit, property_set=properties)
    return payload, dict(properties)


def validate(model, device, payload, source, metrics):
    if metrics[model + ".emit"]["program_sha256"] != digest(json.loads(payload)):
        raise ValueError("Payload does not match the emission record")
    if model == "ion":
        decoded, layout = ion.decode_ion(payload, device, source)
    else:
        decoded, _ = atom.decode_atom(payload, device, source)
        layout = list(range(source.num_qubits))
    return check_equivalence(source, decoded, layout, layout)


def compare(output, model, device, recipe, manifest):
    directory = output / model
    directory.mkdir()
    plans = {
        "qiskit_fixed": qiskit_host.fixed(device),
        "qiskit_recipe": qiskit_recipe.configured(device, recipe),
        "mlirq": mlirq_host.configured(device, recipe),
    }
    for host in plans:
        (directory / host).mkdir()
    hashes = {host: {} for host in plans}
    rows = []
    for name, source_hash in manifest.items():
        row = dict(model=model, circuit=name, source_sha256=source_hash)
        traces, errors = {}, []
        for host, plan in plans.items():
            path = directory / host / f"{name}.json"
            try:
                with (output / "inputs" / f"{name}.qpy").open("rb") as stream:
                    source, = qpy.load(stream)
                if digest(source_record(source)) != source_hash:
                    raise ValueError("QPY source mismatch")
                payload, metrics = compile_one(host, plan, source.copy())
                path.write_bytes(payload)
                restored = path.read_bytes()
                traces[host] = metrics
                if metrics["portable.manifest"]["source_sha256"] != source_hash:
                    raise ValueError("Host used a different input")
                oracle = validate(model, device, restored, source, metrics)
                row[host + "_max_error"] = oracle["max_error"]
                hashes[host][name] = row[host + "_sha256"] = sha256(restored).hexdigest()
            except Exception as exc:
                errors.append(f"{host}: {type(exc).__name__}: {exc}")
        write(directory / f"{name}.trace.json", traces)
        row["identical_output"] = (not errors and
                                   len({hashes[h][name] for h in plans}) == 1)
        row["identical_metrics"] = (not errors and
                                    len({digest(traces[h]) for h in plans}) == 1)
        row["passed"] = row["identical_output"] and row["identical_metrics"]
        row["errors"] = "; ".join(errors)
        rows.append(row)
    per_host = {h: digest(hashes[h]) for h in plans}
    report = dict(total=len(rows), passed=sum(r["passed"] for r in rows),
                  max_error=max((r[h + "_max_error"] for r in rows
                                 for h in plans if h + "_max_error" in r), default=None),
                  m4_expected=REFERENCE[model], output_digests=per_host,
                  m4_match=all(v == REFERENCE[model] for v in per_host.values()))
    return rows, report


def evaluate(output):
    if qiskit.__version__ != "2.5.2":
        raise ValueError("Use Qiskit 2.5.2 for the frozen RQ1 comparison")
    circuits = list(workloads())
    manifest = {c.name: digest(source_record(c)) for c in circuits}
    if len(manifest) != 24 or digest(manifest) != INPUTS:
        raise ValueError("The frozen M4 inputs changed")
    output.mkdir(parents=True, exist_ok=False)
    (output / "inputs").mkdir()
    for circuit in circuits:
        with (output / "inputs" / f"{circuit.name}.qpy").open("wb") as stream:
            qpy.dump(circuit, stream)
    write(output / "manifest.json", manifest)
    write(output / "versions.json", dict(python=platform.python_version(),
                                         qiskit=qiskit.__version__, numpy=numpy.__version__))
    counts = ledger()
    write(output / "ledger.json", counts)
    for path in CONFIG + PROFILES:
        (output / Path(path).name).write_bytes((ROOT / path).read_bytes())
    rows, results = [], {}
    for model, constructor in (("ion", ion.IonArchitecture), ("atom", atom.AtomArchitecture)):
        profile = json.loads((output / f"{model}-offline.json").read_text())
        recipe = json.loads((output / f"{model}.json").read_text())
        batch, result = compare(output, model, constructor(**profile), recipe, manifest)
        rows.extend(batch)
        results[model] = result
        print(model, result["passed"], "/", result["total"], "M4 match:", result["m4_match"])
    with (output / "cases.csv").open("w", newline="") as f:
        fields = list(dict.fromkeys(k for row in rows for k in row))
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    ok = all(r["passed"] for r in rows) and all(r["m4_match"] for r in results.values())
    write(output / "summary.json", dict(success=ok, models=results, hosts=list(ADAPTERS)))
    return ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    raise SystemExit(0 if evaluate(parser.parse_args().output) else 1)
