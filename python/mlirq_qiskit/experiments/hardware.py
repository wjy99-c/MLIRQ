"""Explicit, resumable IBM hardware workflow. No cloud jobs in local RQ runs."""
import argparse
from collections import defaultdict
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import time
import uuid
import numpy as np
from qiskit import qpy
from mlirq_qiskit import NativeCompiler, MitigationOptions, optimize_compiled_circuit, validate_target_instructions
from mlirq_qiskit.matching import count_patterns
from .common import (ROOT, derived_seed, digest, equivalence, ideal_distribution, load_circuit,
                     manifest, paired_bootstrap, probabilities, read_json, save_circuit,
                     snapshot_backend, tvd, write_json)
from .workloads import Case, cases
from .runner import run_worker, restrictions
from .budget import Ledger, locked, estimate_job, reservation_seconds


@contextmanager
def plan_lock(output):
    lock = output / "submission.lock"
    descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    try:
        yield
    finally:
        lock.unlink()


def service(args):
    connection = getattr(args, "runtime_service", None)
    if connection is not None:
        return connection
    from qiskit_ibm_runtime import QiskitRuntimeService
    # Uses the user's saved account. Never reads or prints its token.
    return QiskitRuntimeService(name=args.account_name) if args.account_name else QiskitRuntimeService()


def selected_cases(args, config, catalog, backend, output):
    reuse = getattr(args, "reuse_inputs_from", None)
    if reuse and args.input_dir:
        raise ValueError("Choose either --input-dir or --reuse-inputs-from")
    if reuse:
        source = Path(reuse).resolve()
        old, provenance = read_json(source / "plan.json"), read_json(source / "manifest.json")
        if old["backend"] != args.backend or provenance["catalog_sha256"] != digest(catalog):
            raise ValueError("Reused inputs must have the same backend and frozen catalog")
        if config.get("hardware_selection") != provenance["config"].get("hardware_selection"):
            raise ValueError("Reused inputs must have the same declared selection")
        result = [Case(c["case"], c["group"], checked_circuit(source, c["files"]["qiskit"]),
                       c.get("seed", config["seeds"][0]), catalog) for c in old["circuits"]]
        write_json(output / "selection.json", {"reused_run_id": old["run_id"],
                                               "selected": [c.name for c in result]})
        return result
    selection = config.get("hardware_selection")
    if selection and args.include_fixtures:
        raise ValueError("Constructed fixtures cannot fill the independent-workload selection")
    candidates = [c for c in cases(config, catalog, backend, input_dir=args.input_dir)
                  if c.group != "constructed_fixture" or args.include_fixtures]
    if not selection:
        return candidates
    strata = {"matching": [], "no_match": []}
    rows = []
    fingerprints = {}
    for case in candidates:
        counts = count_patterns(case.circuit, case.catalog, args.backend)
        group = "matching" if sum(counts.values()) else "no_match"
        fingerprint = digest([case.circuit.num_qubits, case.circuit.num_clbits, str(case.circuit.global_phase), [
            [item.operation.name, [str(p) for p in item.operation.params],
             [case.circuit.find_bit(q).index for q in item.qubits],
             [case.circuit.find_bit(c).index for c in item.clbits]] for item in case.circuit.data]])
        if fingerprint in fingerprints:
            rows.append({"case": case.name, "duplicate_of": fingerprints[fingerprint],
                         "stratum": group, "counts": counts})
            continue
        fingerprints[fingerprint] = case.name
        strata[group].append(case)
        rows.append({"case": case.name, "group": case.group, "stratum": group, "counts": counts})
    chosen = []
    for group, pool in strata.items():
        random.Random(derived_seed(config["seeds"][0], group, 0, "hardware-selection")).shuffle(pool)
        chosen.extend(pool[:selection[group]])
    report = {"rule": "Seeded sampling by INPUT pattern presence; no output or hardware outcome used",
              "requested": selection, "available": {k: len(v) for k, v in strata.items()},
              "selected": [c.name for c in chosen], "candidates": rows}
    write_json(output / "selection.json", report)
    if any(len(strata[g]) < selection[g] for g in strata):
        raise ValueError("Not enough independent matching circuits/controls. See selection.json; "
                         "supply held-out compiled QPY with --input-dir and a backend-specific catalog. "
                         "No hardware plan was created and no QPU time was consumed.")
    return chosen


def scan(args):
    """Check the candidate pool without native compilation or QPU jobs."""
    config, catalog = read_json(args.config), read_json(args.catalog)
    config["backend_name"] = args.backend
    if args.offline:
        from qiskit_ibm_runtime import fake_provider
        mapping = {"ibm_fez": "FakeFez", "ibm_marrakesh": "FakeMarrakesh", "ibm_kingston": "FakeKingston"}
        backend = getattr(fake_provider, mapping[args.backend])()
    else:
        backend = service(args).backend(args.backend, use_fractional_gates=False)
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    chosen = selected_cases(args, config, catalog, backend, output)
    print(json.dumps({"selected": len(chosen), "hardware_submitted": False}))


def prepare(args):
    config = read_json(args.config)
    config["backend_name"] = args.backend
    if args.offline:
        from qiskit_ibm_runtime import fake_provider
        mapping = {"ibm_fez": "FakeFez", "ibm_marrakesh": "FakeMarrakesh", "ibm_kingston": "FakeKingston"}
        backend = getattr(fake_provider, mapping[args.backend])()
    else:
        backend = service(args).backend(args.backend, use_fractional_gates=False)
    catalog = read_json(args.catalog)
    methods = config.get("hardware_methods", ["qiskit", "mlirq"])
    if (len(set(methods)) != len(methods) or not {"qiskit", "mlirq"} <= set(methods)
            or set(methods) - {"qiskit", "mlirq", "qrisk", "random"}):
        raise ValueError("hardware_methods must include qiskit/mlirq and only supported unique methods")
    selection = config.get("hardware_selection")
    if selection and (set(selection) != {"matching", "no_match"}
                      or any(type(v) is not int or v < 1 for v in selection.values())):
        raise ValueError("hardware_selection requires positive matching and no_match counts")
    if type(config["shots"]) is not int or config["shots"] < 1 or type(config["repeats"]) is not int or config["repeats"] < 1:
        raise ValueError("shots and repeats must be positive integers")
    compiler = NativeCompiler(args.mlirq_opt, timeout=config["timeout_seconds"])
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    run_id = f"mlirq-{uuid.uuid4().hex[:16]}"
    record = manifest(config, catalog, backend, compiler, "rq4-hardware")
    record.update(offline_prepare=args.offline, run_id=run_id, window_label=args.window,
                  primary_metric="paired TVD to exact ideal distribution; improvement = baseline - MLIRQ",
                  service_transforms="Runtime dynamical decoupling and gate/measurement twirling disabled; server artifacts may be unavailable")
    write_json(output / "manifest.json", record)
    write_json(output / "backend-snapshot.json", snapshot_backend(backend))
    write_json(output / "catalog.json", catalog)
    write_json(output / "config.json", config)
    freeze = subprocess.run([sys.executable, "-m", "pip", "freeze"], capture_output=True, text=True, check=True)
    (output / "requirements.lock.txt").write_text(freeze.stdout)
    batches = []
    circuit_index = []
    reused_files = {}
    if getattr(args, "reuse_inputs_from", None):
        source = Path(args.reuse_inputs_from).resolve()
        reused_files = {c["case"]: c["files"]["qiskit"]
                        for c in read_json(source / "plan.json")["circuits"]}
    for index, case in enumerate(selected_cases(args, config, catalog, backend, output)):
        folder = output / "circuits" / f"{index:04d}-{case.name}"
        folder.mkdir(parents=True)
        if reused_files:
            original = reused_files[case.name]
            data = (source / original["path"]).read_bytes()
            if digest(data) != original["sha256"]:
                raise ValueError("Reused input was modified")
            # QPY round-trips need not be byte-stable. Preserve the original
            # serialized artifact so its identity is identical across windows.
            (folder / "input.qpy").write_bytes(data)
        else:
            save_circuit(folder / "input.qpy", case.circuit)
        write_json(folder / "catalog.json", case.catalog)
        result = optimize_compiled_circuit(case.circuit, backend_name=args.backend, target=backend.target,
                                          patterns=case.catalog, compiler=compiler,
                                          options=MitigationOptions(max_candidates=config["max_candidates"]))
        checked = equivalence(case.circuit, result.circuit, config["max_oracle_qubits"])
        if checked["status"] != "passed":
            raise ValueError(f"Exact small-circuit oracle required before preparing {case.name}: {checked}")
        files = {}
        candidates = {"qiskit": case.circuit, "mlirq": result.circuit}
        baseline_status = {"qiskit": {"status": "ok"}, "mlirq": {"status": "ok"}}
        for method in methods:
            if method in candidates:
                continue
            reason = restrictions(case.circuit) if method == "qrisk" else None
            if reason:
                baseline_status[method] = {"status": "ineligible", "reason": reason}
                continue
            candidate, detail = run_worker(case, method, 0, config, compiler, folder / method)
            baseline_status[method] = detail
            if candidate is not None:
                validate_target_instructions(candidate, backend.target)
                proof = equivalence(case.circuit, candidate, config["max_oracle_qubits"])
                baseline_status[method]["equivalence"] = proof
                if proof["status"] == "passed":
                    candidates[method] = candidate
                else:
                    baseline_status[method]["status"] = "failed_equivalence"
        for name, circuit in candidates.items():
            path = folder / f"{name}.qpy"
            if name == "qiskit":
                data = (folder / "input.qpy").read_bytes()
                path.write_bytes(data)
                sha = digest(data)
            else:
                sha = save_circuit(path, circuit)
            files[name] = {"path": str(path.relative_to(output)), "sha256": sha}
            baseline_status[name]["common_counts"] = count_patterns(circuit, case.catalog, args.backend)
        write_json(folder / "baseline-status.json", baseline_status)
        ideal_path = folder / "ideal.json"
        write_json(ideal_path, ideal_distribution(case.circuit))
        write_json(folder / "optimization.json", result.report)
        before_counts = count_patterns(case.circuit, case.catalog, args.backend)
        item = {"case": case.name, "group": case.group, "files": files, "seed": case.seed,
                "baseline_status": baseline_status,
                "pattern_stratum": "matching" if sum(before_counts.values()) else "no_match",
                "ideal": str(ideal_path.relative_to(output)), "ideal_sha256": digest(ideal_path.read_bytes()),
                "before": result.report["before"], "after": result.report["after"]}
        circuit_index.append(item)
        for repeat in range(config["repeats"]):
            order = [method for method in methods if method in candidates]
            order_seed = derived_seed(case.seed, case.name, repeat, "pub-order")
            random.Random(order_seed).shuffle(order)
            estimated = estimate_job([candidates[m] for m in order], backend, config["shots"])
            batches.append({"batch": len(batches), "case": case.name, "repeat": repeat,
                            "estimated_qpu_seconds": estimated,
                            "order": order, "order_seed": order_seed, "state": "prepared", "job_id": None})
    if not batches:
        raise ValueError("No eligible hardware pairs were prepared")
    # Randomize order across circuits/repeats, with paired arms in each job.
    random.Random(config["seeds"][0]).shuffle(batches)
    plan = {"schema_version": 2, "run_id": run_id, "backend": args.backend,
            "methods": methods, "require_budget": bool(config.get("hardware_require_budget")),
            "offline_prepare": args.offline, "window_label": args.window,
            "shots_per_pub": config["shots"], "circuits": circuit_index, "batches": batches}
    write_json(output / "plan.json", plan)
    pubs = sum(len(b["order"]) for b in batches)
    print(json.dumps({"prepared": str(output), "jobs": len(batches), "pubs": pubs,
                      "total_shots": pubs*config["shots"],
                      "estimated_qpu_seconds": sum(b["estimated_qpu_seconds"] for b in batches),
                      "hardware_submitted": False}))


def checked_circuit(output, item):
    path = output / item["path"]
    if digest(path.read_bytes()) != item["sha256"]:
        raise ValueError(f"Prepared circuit was modified: {path}")
    return load_circuit(path)


def budget_path(args, plan):
    requested = getattr(args, "budget_file", None)
    bound = plan.get("budget_file")
    if requested and bound and Path(requested).resolve() != Path(bound).resolve():
        raise ValueError("This run is already bound to a different campaign budget")
    path = requested or bound
    if plan.get("require_budget") and not path:
        raise ValueError("This profile requires --budget-file shared by all backends/windows")
    return Path(path).resolve() if path else None


def submit(args):
    output = Path(args.output).resolve()
    plan = read_json(output / "plan.json")
    if not args.submit:
        print(json.dumps({"dry_run": True, "backend": plan["backend"],
                          "pending_jobs": sum(b["state"] == "prepared" for b in plan["batches"]),
                          "max_jobs_this_call": args.max_jobs,
                          "shots_per_pub": plan["shots_per_pub"],
                          "methods": plan.get("methods", ["qiskit", "mlirq"]),
                          "estimated_pending_qpu_seconds": sum(b.get("estimated_qpu_seconds", 0)
                              for b in plan["batches"] if b["state"] == "prepared")}))
        return 0
    if plan["offline_prepare"]:
        raise ValueError("Offline plans cannot be submitted; prepare again against the real backend Target")
    if args.max_jobs <= 0:
        raise ValueError("max-jobs must be positive")
    with plan_lock(output), ExitStack() as stack:
        # Reload under the lock so two invocations cannot submit a stale plan.
        plan = read_json(output / "plan.json")
        from qiskit_ibm_runtime import SamplerV2
        path = budget_path(args, plan)
        ledger = None
        if path:
            stack.enter_context(locked(path))
            ledger = Ledger(path)  # Must already exist: never implicitly reset a campaign.
            if plan.get("budget_id", ledger.data["budget_id"]) != ledger.data["budget_id"]:
                raise ValueError("Budget identity changed; refusing to reset usage")
            plan.update(budget_file=str(path), budget_id=ledger.data["budget_id"])
            write_json(output / "plan.json", plan)
        connection = service(args)
        if ledger:
            ledger.refresh(connection)
        backend = connection.backend(plan["backend"], use_fractional_gates=False)
        backend.properties(refresh=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        write_json(output / f"backend-at-submit-{stamp}.json", snapshot_backend(backend))
        index = {c["case"]: c for c in plan["circuits"]}
        submitted = 0
        for batch in plan["batches"]:
            if submitted >= args.max_jobs:
                break
            if batch["state"] != "prepared":
                continue
            item = index[batch["case"]]
            circuits = [checked_circuit(output, item["files"][name]) for name in batch["order"]]
            for circuit in circuits:
                validate_target_instructions(circuit, backend.target)
            tag = f"batch-{batch['batch']}"
            options = {
                "dynamical_decoupling": {"enable": False},
                "twirling": {"enable_gates": False, "enable_measure": False},
                "environment": {"job_tags": [plan["run_id"], tag]},
            }
            if ledger:
                estimate = estimate_job(circuits, backend, plan["shots_per_pub"])
                cap = reservation_seconds(estimate)
                key = f"{plan['run_id']}:{batch['batch']}"
                if not ledger.reserve(key, cap, backend=plan["backend"], run_id=plan["run_id"]):
                    print(json.dumps({"budget_stop": True, **ledger.summary()}), flush=True)
                    break
                options["max_execution_time"] = cap
                batch.update(budget_key=key, max_execution_time=cap, estimated_qpu_seconds=estimate)
            sampler = SamplerV2(mode=backend, options=options)
            # Persist BEFORE the network call. Interrupted/uncertain submissions
            # are never retried automatically (which could duplicate paid jobs).
            batch.update(state="submission_started", started_utc=datetime.now(timezone.utc).isoformat())
            write_json(output / "plan.json", plan)
            checkpoint = getattr(args, "checkpoint", None)
            if checkpoint:
                checkpoint()  # Cloud runs must durably save reservations BEFORE paid I/O.
            job = sampler.run(circuits, shots=plan["shots_per_pub"])
            batch.update(state="submitted", job_id=job.job_id())
            write_json(output / "plan.json", plan)
            if ledger:
                ledger.attach(batch["budget_key"], batch["job_id"])
            record = read_json(output / "manifest.json")
            record["hardware_submitted"] = True
            write_json(output / "manifest.json", record)
            if checkpoint:
                checkpoint()
            submitted += 1
            print(json.dumps({"batch": batch["batch"], "job_id": batch["job_id"]}), flush=True)
        return submitted


def _attach(args):
    """Recover an uncertain submission using an explicitly supplied job ID."""
    output = Path(args.output).resolve()
    plan = read_json(output / "plan.json")
    batch = next(b for b in plan["batches"] if b["batch"] == args.batch)
    if batch["state"] != "submission_started" or batch["job_id"] is not None:
        raise ValueError("Only an uncertain submission can be attached")
    job = service(args).job(args.job_id)
    if not {plan["run_id"], f"batch-{batch['batch']}"} <= set(job.tags):
        raise ValueError("Job tags do not match this prepared batch")
    if job.backend().name != plan["backend"]:
        raise ValueError("Job backend differs from the prepared backend")
    batch.update(state="submitted", job_id=args.job_id)
    write_json(output / "plan.json", plan)
    if plan.get("budget_file"):
        with locked(plan["budget_file"]):
            ledger = Ledger(plan["budget_file"])
            ledger.attach(batch["budget_key"], args.job_id)


def _collect(args):
    output = Path(args.output).resolve()
    plan = read_json(output / "plan.json")
    connection = service(args)
    index = {c["case"]: c for c in plan["circuits"]}
    for batch in plan["batches"]:
        if not batch["job_id"] or batch["state"] in {"collected", "failed"}:
            continue
        job = connection.job(batch["job_id"])
        status = str(job.status())
        batch["remote_status"] = status
        if status in {"ERROR", "CANCELLED"}:
            batch["state"] = "failed"
            write_json(output / "failures" / f"batch-{batch['batch']}.json",
                       {**batch, "job_metrics": job.metrics()})
            write_json(output / "plan.json", plan)
            continue
        if status != "DONE":
            write_json(output / "plan.json", plan)
            continue  # Rerun collect later; no resubmission.
        result = job.result()
        if len(result) != len(batch["order"]):
            raise ValueError("PUB result count differs from saved method order")
        item = index[batch["case"]]
        ideal_path = output / item["ideal"]
        if digest(ideal_path.read_bytes()) != item["ideal_sha256"]:
            raise ValueError("Prepared ideal distribution was modified")
        ideal = read_json(ideal_path)
        counts = {name: pub.join_data().get_counts() for name, pub in zip(batch["order"], result)}
        tvds = {name: tvd(probabilities(value), ideal) for name, value in counts.items()}
        before, after = tvds["qiskit"], tvds["mlirq"]
        record = {**batch, "group": item["group"], "window_label": plan["window_label"],
                  "pattern_stratum": item.get("pattern_stratum", "unspecified"),
                  "tvd_by_method": tvds,
                  "improvement_vs_qiskit": {name: before-value for name, value in tvds.items() if name != "qiskit"},
                  "counts": counts, "tvd_before": before, "tvd_after": after,
                  "tvd_improvement": before-after, "pub_metadata": [p.metadata for p in result],
                  "job_metadata": result.metadata, "job_metrics": job.metrics()}
        write_json(output / "jobs" / f"batch-{batch['batch']}.json", record)
        batch["state"] = "collected"
        write_json(output / "plan.json", plan)
    records = [read_json(path) for path in sorted((output / "jobs").glob("*.json"))]
    grouped = defaultdict(list)
    for row in records:
        grouped[(row["group"], row["case"])].append(row["tvd_improvement"])
    groups = defaultdict(list)
    for (group, _), values in grouped.items():
        groups[group].append(float(np.mean(values)))
    by_method_case = defaultdict(list)
    for row in records:
        for method, effect in row.get("improvement_vs_qiskit", {"mlirq": row["tvd_improvement"]}).items():
            by_method_case[(row["group"], row.get("pattern_stratum", "unspecified"), method, row["case"])].append(effect)
    by_method = defaultdict(list)
    for (group, stratum, method, _), values in by_method_case.items():
        by_method[f"{group}|{stratum}|{method}"].append(float(np.mean(values)))
    write_json(output / "hardware-summary.json", {
        "window_label": plan["window_label"], "collected_pairs": len(records),
        "planned_pairs": len(plan["batches"]),
        "states": {state: sum(b["state"] == state for b in plan["batches"])
                   for state in {b["state"] for b in plan["batches"]}},
        "paired_tvd_improvement": {group: paired_bootstrap(values) for group, values in groups.items()},
        "by_method_and_input_stratum": {group: paired_bootstrap(values) for group, values in by_method.items()},
        "baseline_status": {c["case"]: c.get("baseline_status", {}) for c in plan["circuits"]},
        "uncertainty_unit": "circuits within this window; analyze multiple windows separately",
        "primary_metric": "TVD to ideal; positive paired difference favors MLIRQ"})
    print(json.dumps({"collected_pairs": len(records), "planned_pairs": len(plan["batches"])}))


def attach(args):
    with plan_lock(Path(args.output).resolve()):
        _attach(args)


def collect(args):
    with plan_lock(Path(args.output).resolve()):
        _collect(args)
        plan = read_json(Path(args.output) / "plan.json")
        if plan.get("budget_file"):
            with locked(plan["budget_file"]):
                ledger = Ledger(plan["budget_file"])
                connection = service(args)
                for batch in plan["batches"]:
                    if batch.get("job_id") and batch.get("budget_key"):
                        ledger.attach(batch["budget_key"], batch["job_id"])
                ledger.refresh(connection)
                print(json.dumps({"campaign_usage": ledger.summary()}))


def budget(args):
    if not args.budget_file:
        raise ValueError("Specify --budget-file for the shared campaign ledger")
    ledger = Ledger.create(args.budget_file, args.budget_seconds, args.reserve_seconds)
    print(json.dumps(ledger.summary()))


def run(args):
    """Resume a prepared window, polling bounded waves; never repeat uncertain jobs."""
    if not args.submit:
        return submit(args)
    initial = read_json(Path(args.output) / "plan.json")
    if initial["offline_prepare"]:
        raise ValueError("Offline plans cannot be submitted; prepare against the real backend Target")
    path = budget_path(args, initial)
    if path:
        Ledger(path)  # Refuse before connecting if the required ledger is absent.
    if args.poll_seconds < 5 or args.max_jobs < 1:
        raise ValueError("Use poll-seconds >= 5 and max-jobs >= 1")
    while True:
        collect(args)
        plan = read_json(Path(args.output) / "plan.json")
        if any(b["state"] == "submission_started" for b in plan["batches"]):
            raise RuntimeError("Uncertain submission: recover its tagged job with attach before resuming")
        active = sum(b["state"] == "submitted" for b in plan["batches"])
        pending = any(b["state"] == "prepared" for b in plan["batches"])
        if not active and not pending:
            if any(b["state"] == "failed" for b in plan["batches"]):
                raise RuntimeError("Window finished with failed jobs; retained in the denominator, no automatic retries")
            return
        # Wait for a wave to settle before reserving the next. Both backend runs
        # may share a ledger, but never launch unbounded queued reservations.
        if not active and pending and submit(args) == 0:
            raise RuntimeError("Budget prevents the next job; incomplete results have been preserved")
        time.sleep(args.poll_seconds)


def summarize(args):
    """Crossed bootstrap over windows and circuit identities shared across them."""
    if not args.runs:
        raise ValueError("Supply --runs with the collected calibration-window directories")
    windows = defaultdict(dict)
    method_windows = defaultdict(dict)
    denominators = []
    seen = set()
    for folder in map(Path, args.runs):
        plan = read_json(folder / "plan.json")
        provenance = read_json(folder / "manifest.json")
        if plan["run_id"] in seen:
            raise ValueError("Duplicate run directory")
        seen.add(plan["run_id"])
        values = defaultdict(list)
        records = [read_json(p) for p in (folder / "jobs").glob("*.json")]
        for row in records:
            values[(row["group"], row["case"])].append(row["tvd_improvement"])
            for method, effect in row.get("improvement_vs_qiskit", {"mlirq": row["tvd_improvement"]}).items():
                stratum = f"{plan['backend']}|{provenance['catalog_sha256']}|{row['group']}|{row.get('pattern_stratum', 'unspecified')}|{method}"
                method_windows[stratum].setdefault(plan["window_label"], {}).setdefault(row["case"], []).append(effect)
        # Same label deliberately merges runs belonging to one calibration window.
        for (group, case), samples in values.items():
            stratum = f"{plan['backend']}|{provenance['catalog_sha256']}|{group}"
            windows[stratum].setdefault(plan["window_label"], {}).setdefault(case, []).extend(samples)
        denominators.append({"run_id": plan["run_id"], "window": plan["window_label"],
                             "planned_pairs": len(plan["batches"]), "collected_pairs": len(records)})
    result = window_intervals(windows)
    destination = Path(args.output)
    destination.mkdir(parents=True, exist_ok=False)
    write_json(destination / "summary.json", {"paired_tvd_improvement": result, "denominators": denominators,
                                              "by_method_and_input_stratum": window_intervals(method_windows),
                                              "uncertainty_unit": "windows and circuit IDs shared across windows; equal weight per window",
                                              "missing_results": "Excluded and counted, never imputed as improvements"})


def window_intervals(groups):
    """Crossed bootstrap: share resampled circuit IDs across selected windows."""
    rng = np.random.default_rng(17)
    result = {}
    for group, windows in groups.items():
        means = [{case: float(np.mean(v)) for case, v in rows.items()} for rows in windows.values()]
        names = sorted({case for rows in means for case in rows})
        draws = []
        if len(means) >= 2:
            for _ in range(2000):
                selected_cases = rng.choice(names, len(names), replace=True)
                selected_windows = rng.integers(0, len(means), len(means))
                estimates = []
                for w in selected_windows:
                    present = [means[w][c] for c in selected_cases if c in means[w]]
                    if present:
                        estimates.append(np.mean(present))
                if estimates:
                    draws.append(np.mean(estimates))
        result[group] = {"windows": len(means), "circuits": len(names),
                         "mean": float(np.mean([np.mean(list(r.values())) for r in means])),
                         "ci95": np.quantile(draws, [.025, .975]).tolist() if draws else None,
                         "uncertainty_unit": "windows and circuit IDs; shared IDs across windows; repetitions averaged"}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "submit", "collect", "attach", "summarize", "budget", "run", "scan"])
    parser.add_argument("--output", required=True)
    parser.add_argument("--account-name")
    parser.add_argument("--backend", default="ibm_fez")
    parser.add_argument("--config", default=str(ROOT / "experiments/configs/smoke.json"))
    parser.add_argument("--catalog", default=str(ROOT / "patterns/qrisk-imported.json"))
    parser.add_argument("--mlirq-opt", default=str(ROOT / "build/bin/mlirq-opt"))
    parser.add_argument("--input-dir")
    parser.add_argument("--reuse-inputs-from", help="Reuse the frozen selected physical inputs from an earlier window")
    parser.add_argument("--window", default=datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    parser.add_argument("--offline", action="store_true", help="Prepare with FakeBackend, without an account; cannot submit")
    parser.add_argument("--include-fixtures", action="store_true")
    parser.add_argument("--submit", action="store_true", help="Actually submit hardware jobs; otherwise show the plan")
    parser.add_argument("--max-jobs", type=int, default=10)
    parser.add_argument("--batch", type=int)
    parser.add_argument("--job-id")
    parser.add_argument("--runs", nargs="+")
    parser.add_argument("--budget-file", help="ONE shared JSON ledger across all backends and windows")
    parser.add_argument("--budget-seconds", type=float, default=3600)
    parser.add_argument("--reserve-seconds", type=float, default=600)
    parser.add_argument("--poll-seconds", type=float, default=30)
    args = parser.parse_args()
    {"prepare": prepare, "submit": submit, "collect": collect, "attach": attach,
     "summarize": summarize, "budget": budget, "run": run, "scan": scan}[args.action](args)


if __name__ == "__main__":
    main()
