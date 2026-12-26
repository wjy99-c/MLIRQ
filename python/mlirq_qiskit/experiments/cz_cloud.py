"""RQ3 probe CLI: offline control, read-only preflight or one guarded IBM job."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from importlib.metadata import version
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import uuid

from qiskit_ibm_runtime import SamplerV2

from .budget import Ledger, reservation_seconds, seconds
from .common import ROOT, digest, read_json, write_json
from .cz_probes import (BACKENDS, PAIRS, PROBE_BACKENDS, SHOTS, STAGES, load_plan,
                        prepare, simulate)
from .cz_profiles import analyze, contrasts
from .ibm_access import connect, safe_error
from .usage_guard import FLOOR, MARGIN, TERMINAL

CAP = 60
DIRECTORY = "cz-probes-v1"


class Halt(RuntimeError):
    """Only literal, locally authored messages are safe to display."""


def now():
    return datetime.now(timezone.utc)


def check_quota(service):
    crn = os.environ.get("IBM_QUANTUM_CRN", "").strip()
    if not crn or service.active_instance() != crn:
        raise Halt("IBM instance mismatch.")
    remaining = seconds(service.usage().get("usage_remaining_seconds"))
    if remaining <= FLOOR + MARGIN + CAP:
        raise Halt("Not enough time above the 50-minute floor and safety buffer.")
    return remaining


def probe_distances(target):
    """Nearest endpoint distance on the actual CZ graph, not the SDK model's name."""
    graph = target.build_coupling_map(two_q_gate="cz")
    distances = {name: min(graph.distance(i, j) for i in a for j in b)
                 for name, (a, b) in PAIRS.items()}
    if distances != {"path": 1, "branch": 1, "distant": 6}:
        raise Halt("CZ topology differs from the planned probe design.")
    return distances


def calibration(target, timing):
    """Keep single-instruction errors separate from observed parallel contrasts."""
    def error(gate, qubits):
        value = target[gate][tuple(qubits)].error
        return float(value) if value is not None else None

    return dict(cz=[[a, b, error("cz", (a, b))] for a, b, _ in timing["cz"]],
                local={g: [[q, error(g, (q,))] for q, _ in gates]
                       for g, gates in timing["local"].items()})


def check_confirm(root, name):
    first = root / name / "screen"
    data = read_json(first / "counts.json")
    plan = load_plan(first)
    if (not plan["live"] or plan["backend"] != name or plan["stage"] != "screen"
            or data["source"] != "ibm-runtime" or not data["job_id"]):
        raise Halt("A completed hardware screen on this device is required.")
    contrasts(plan, data)
    screen = read_json(first / "ticket.json")
    if (screen["job_id"] != data["job_id"] or screen["status"] != "DONE"
            or screen["plan_sha256"] != data["plan_sha256"]):
        raise Halt("Invalid screen ticket.")
    if now() < datetime.fromisoformat(data["collected"]) + timedelta(days=1):
        raise Halt("Wait at least 24 hours after screen collection before confirmation.")


def new_job(service, store, ledger, root, name, stage, *, submit):
    if name not in PROBE_BACKENDS or stage not in STAGES:
        raise Halt("Not an active probe device or stage.")
    summary = ledger.summary()
    if summary["pending_reserved_seconds"] or summary["available_seconds"] < CAP:
        raise Halt("Pending reservations or insufficient project budget.")
    backend = service.backend(name)
    if backend.name != name or not backend.status().operational:
        raise Halt("Requested device unavailable; no fallback.")
    check_quota(service)
    distances = probe_distances(backend.target)
    if stage == "confirm":
        check_confirm(root, name)
    folder = root / name / stage
    prefix = f"mlirq-cz-v1-{name}-{stage}-"
    if submit and (folder.exists() or any(k.startswith(prefix) for k in ledger.data["jobs"])):
        raise Halt("Stage already reserved. Use collect; never resubmit.")
    with TemporaryDirectory() as tmp:
        plan, circuits = prepare(folder if submit else Path(tmp), backend, stage, live=True)
        if reservation_seconds(plan["estimate_seconds"]) > CAP:
            raise Halt("Conservative job estimate exceeds cap.")
        check = dict(backend=name, stage=stage, circuits=len(circuits), distances=distances,
                     estimate_seconds=plan["estimate_seconds"], cap=CAP,
                     remaining_seconds=check_quota(service),
                     available_seconds=summary["available_seconds"])
        if not submit:
            check.update(timing=plan["timing"], errors=calibration(backend.target, plan["timing"]),
                         hardware_submitted=False)
        print(json.dumps(check), flush=True)
        if not submit:
            return check
    tag = prefix + uuid.uuid4().hex
    key = tag + ":0"
    options = dict(max_execution_time=CAP, dynamical_decoupling={"enable": False},
                   twirling={"enable_gates": False, "enable_measure": False},
                   environment={"job_tags": [tag, "batch-0"]})
    sampler = SamplerV2(mode=backend, options=options)
    if not ledger.reserve(key, CAP, backend=name, run_id=tag):
        raise Halt("Insufficient project budget.")
    ticket = dict(tag=tag, submitted=now().isoformat(), plan_sha256=digest(plan),
                  distances=distances,
                  revision=os.environ.get("GITHUB_SHA"), options=options,
                  errors=calibration(backend.target, plan["timing"]),
                  versions={p: version(p) for p in ("qiskit", "qiskit-ibm-runtime", "numpy")})
    write_json(folder / "ticket.json", ticket)
    store.checkpoint()  # Persist the reservation AND unique recovery tag before spending.
    check_quota(service)
    job = sampler.run(circuits, shots=SHOTS)
    ledger.attach(key, job.job_id())
    store.checkpoint()
    collect(service, store, ledger, root, name, stage)


def recover(service, ledger, store, ticket, name, stage):
    tag = ticket["tag"]
    key = tag + ":0"
    row = ledger.data["jobs"][key]
    if (not tag.startswith(f"mlirq-cz-v1-{name}-{stage}-") or row["run_id"] != tag
            or row["backend"] != name or row["reserved_seconds"] != CAP):
        raise Halt("Reservation mismatch.")
    if row["job_id"]:
        job = service.job(row["job_id"])
    else:
        found = service.jobs(limit=2, backend_name=name, job_tags=[tag, "batch-0"])
        if len(found) != 1:
            raise Halt("Ambiguous submission. Keep reservation; inspect IBM job history.")
        job = found[0]
    if not {tag, "batch-0"}.issubset(job.tags) or job.backend().name != name:
        raise Halt("Job identity mismatch.")
    if not row["job_id"]:
        ledger.attach(key, job.job_id())
        store.checkpoint()
    elif row["job_id"] != job.job_id():
        raise Halt("Job identifier mismatch.")
    return job


def monitor(service, job):
    deadline = time.monotonic() + 75 * 60
    while True:
        try:
            status = str(job.status())
            if status in TERMINAL:
                return status
            check_quota(service)
            if time.monotonic() >= deadline:
                raise Halt("Polling deadline reached.")
            time.sleep(30)
        except (Exception, KeyboardInterrupt):
            # Only the job with the exact verified reservation can be cancelled.
            job.cancel()
            raise


def collect(service, store, ledger, root, name, stage):
    folder = root / name / stage
    plan, ticket = load_plan(folder), read_json(folder / "ticket.json")
    if (not plan["live"] or plan["backend"] != name or plan["stage"] != stage
            or digest(plan) != ticket["plan_sha256"]):
        raise Halt("Stored plan mismatch.")
    job = recover(service, ledger, store, ticket, name, stage)
    status = monitor(service, job)
    ticket.update(status=status, job_id=job.job_id())
    write_json(folder / "ticket.json", ticket)
    store.checkpoint()
    path = folder / "counts.json"
    if status == "DONE" and not path.exists():
        result = job.result()
        record = dict(source="ibm-runtime", job_id=job.job_id(), submitted=ticket["submitted"],
                      collected=now().isoformat(), plan_sha256=digest(plan),
                      counts=[pub.join_data().get_counts() for pub in result])
        write_json(path, record)
        store.checkpoint()  # Keep raw data even if accounting or validation fails.
    ledger.refresh(service)
    store.checkpoint()
    if status != "DONE":
        raise Halt("Job did not complete. Check ticket and reservation; do not resubmit.")
    record = read_json(path)
    if record["job_id"] != job.job_id() or record["submitted"] != ticket["submitted"]:
        raise Halt("Result identity mismatch.")
    report = analyze(root, name)
    store.checkpoint()
    print(json.dumps(report, indent=2))
    if ledger.summary()["pending_reserved_seconds"]:
        raise Halt("Usage has not settled. Use collect again later.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = ("simulate", "analyze", "preflight", "screen", "confirm",
               "collect-screen", "collect-confirm")
    parser.add_argument("action", choices=actions)
    parser.add_argument("--output", type=Path, default=Path("results/rq3-cz-probes"))
    parser.add_argument("--backend", choices=BACKENDS)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--submit", action="store_true")
    args = parser.parse_args()
    if args.submit != (args.action in STAGES):
        parser.error("Only screen and confirm require and accept --submit")
    if args.action in ("simulate", "analyze"):
        names = (args.backend,) if args.backend else PROBE_BACKENDS
        if args.action == "simulate":
            simulate(args.output, names)
        elif not args.backend and (args.output / "ibm_marrakesh").is_dir():
            # Reproduce the previous two-device kit without relabeling any files.
            if (args.output / "ibm_kingston").is_dir():
                parser.error("Multiple cohorts present; specify --backend")
            names = ("ibm_fez", "ibm_marrakesh")
        for name in names:
            report = analyze(args.output, name)
            print(name, report["status"], report.get("diagnostic", ""))
        return
    if not args.state or (not args.backend and args.action != "preflight"):
        parser.error("Cloud actions need --state and, except for preflight, a single --backend")
    from .cloud import GitState, verify_campaign
    try:
        config = read_json(ROOT / "experiments/configs/cloud-campaign.json")
        secrets = [os.getenv(k, "").strip() for k in ("IBM_QUANTUM_API_KEY", "IBM_QUANTUM_CRN")]
        store = GitState(args.state, config["state_branch"], secrets)
        # Keep the old QRisk device list and identity checks intact. Only the
        # CZ experiment has its own device list; it shares the original ledger.
        verify_campaign(store, config)
        if tuple(config["cz_probe_backends"]) != PROBE_BACKENDS:
            raise Halt("Unexpected CZ probe configuration.")
        if args.backend and args.backend not in PROBE_BACKENDS:
            raise Halt("Backend not enabled for this CZ study.")
        ledger = Ledger(store.root / "campaign/budget.json")
        root = store.root / "campaign" / DIRECTORY
        service = connect()
        if args.action == "preflight":
            for name in ((args.backend,) if args.backend else PROBE_BACKENDS):
                check = new_job(service, store, ledger, root, name, "screen", submit=False)
                summary = os.environ.get("GITHUB_STEP_SUMMARY")
                if summary:
                    with open(summary, "a") as f:
                        f.write(f"## {name}: preflight only (no QPU job)\n\n"
                                + "```json\n" + json.dumps(check, indent=2) + "\n```\n")
        elif args.action.startswith("collect-"):
            collect(service, store, ledger, root, args.backend, args.action.split("-")[1])
        else:
            new_job(service, store, ledger, root, args.backend, args.action, submit=args.submit)
    except Halt as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        raise SystemExit(json.dumps(safe_error(exc))) from None


if __name__ == "__main__":
    main()
