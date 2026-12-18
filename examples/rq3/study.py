"""Paired measurements for the frozen V5 adapters."""
from copy import deepcopy
from contextlib import nullcontext
import csv
import json

from mlirq_qiskit.pipeline import PipelineError
from rq2 import cross_mlirq, cross_qiskit, ion_load, motion, sc_timing as sc
from .audit import audit, persist
from .faults import FAULTS, STRUCTURAL, injected
from .recipes import invalid, recipe

HOSTS = {"mlirq": cross_mlirq, "qiskit": cross_qiskit}
LIMIT = {"atom": motion.MovementLimit, "ion": ion_load.LoadLimit, "sc": sc.ConflictLimit}


def write(path, data):
    path.write_text(json.dumps(data, sort_keys=True, allow_nan=False, indent=2) + "\n")


def table(path, rows):
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def configurations(model, device):
    cfg = {mode: recipe(model, device, mode) for mode in ("clean", "refresh", "zero")}
    cfg["base"] = deepcopy(cfg["zero"])
    for step in cfg["base"]["steps"]:
        if "options" in step:
            step["options"] = dict.fromkeys(step["options"], 100)
    return cfg


def preflight(model, device, configs):
    rows = []
    for name, cfg in invalid(model, device):
        configs[name] = cfg
        for host, adapter in HOSTS.items():
            try:
                adapter.configured(device, deepcopy(cfg))
            except (ValueError, PipelineError) as exc:
                if isinstance(exc, PipelineError) and exc.code != "pipeline_config":
                    raise
                status, reason = "rejected", str(exc)
            else:
                status, reason = "accepted", ""
            rows.append(dict(model=model, case=name, host=host, status=status, reason=reason))
    return rows


def run(folder, model, device, source, physical, configs, host, case):
    copied = host == "qiskit_copy"
    adapter = HOSTS["qiskit" if copied else host]
    mutation = case in FAULTS
    mode = ("zero" if case == "undercount" else "clean") if mutation else case
    row = dict(model=model, circuit=source.name, case=case, host=host, recipe=mode,
               status="", reason="", score=None, sha256="", calls=0)
    patch = injected(model, case, copied) if mutation else nullcontext([])
    with patch as calls:
        # Do not let plan errors or arbitrary Python exceptions count as detection.
        plan = adapter.configured(device, deepcopy(configs[mode]))
        try:
            result = plan.run(physical if model == "sc" else source.copy())
        except (ValueError, PipelineError) as exc:
            cause = exc.__cause__ if isinstance(exc, PipelineError) else exc
            if case in STRUCTURAL and str(cause) == STRUCTURAL[case][model]:
                row.update(status="rejected", reason=str(cause))
            elif mode == "zero" and isinstance(cause, LIMIT[model]):
                row.update(status="policy_rejected", reason=str(cause))
            else:
                raise
        else:
            value = result.value if host == "mlirq" else result
            key = persist(folder, value)
            reason, score = audit(folder, key, source, model, device, physical)
            if reason == "ok" and mode == "zero" and score > 0:
                reason = "over_budget"
            row.update(sha256=key, status="valid" if reason == "ok" else "escaped",
                       reason=reason, score=score)
        row["calls"] = len(calls)
        if mutation and len(calls) != 1:
            raise ValueError(f"Expected one completed injection: {row}")
    return row


def probe(folder, model, device, source, physical, configs):
    rows = []
    for host in HOSTS:
        results = {}
        for case in ("clean", "refresh", "base", "zero", *FAULTS):
            row = run(folder, model, device, source, physical, configs, host, case)
            rows.append(row)
            results[case] = row
        clean, base = results["clean"], results["base"]
        if (clean["status"] != "valid" or base["status"] != "valid"
                or results["refresh"]["sha256"] != clean["sha256"]):
            raise ValueError(f"Invalid unmutated controls: {model}/{source.name}/{host}")
        zero = results["zero"]
        if (base["score"] > 0 and zero["status"] != "policy_rejected"
                or base["score"] == 0 and zero["sha256"] != base["sha256"]):
            raise ValueError(f"Baseline policy disagrees with saved score: {zero}")
        under = results["undercount"]
        if under["sha256"] and under["sha256"] != base["sha256"]:
            raise ValueError("Count substitution unexpectedly changed output")
        if base["score"] == 0:
            if under["status"] != "valid":
                raise ValueError(f"False rejection for a zero score: {under}")
            under["status"] = "inactive"
        for case in ("gate", "readout"):
            if results[case]["status"] == "valid":
                raise ValueError(f"Mutation failed to change the output: {results[case]}")
        side = results["analysis_write"]
        if side["status"] == "valid" and side["sha256"] == clean["sha256"]:
            side["status"] = "isolated"
    reference = {r["case"]: r for r in rows if r["host"] == "mlirq"}
    for r in rows:
        if r["case"] in ("clean", "refresh", "zero", "base"):
            ref = reference[r["case"]]
            if (r["sha256"], r["status"]) != (ref["sha256"], ref["status"]):
                raise ValueError(f"Control mismatch: {r}")
    # One change to the Qiskit arm: copy the input of the faulty analysis.
    extra = run(folder, model, device, source, physical, configs, "qiskit_copy", "analysis_write")
    if extra["status"] == "valid" and extra["sha256"] == reference["clean"]["sha256"]:
        extra["status"] = "isolated"
    rows.append(extra)
    return rows
