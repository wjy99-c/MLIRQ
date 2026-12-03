"""Resumable GitHub-hosted hardware campaign; credentials never enter state files."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from types import SimpleNamespace
import uuid
import zipfile

from . import hardware
from .budget import Ledger
from .common import ROOT, read_json, write_json
from .ibm_access import connect, readiness, safe_error
from .pattern_benchmarks import generate


class CloudError(RuntimeError):
    """Messages are authored locally and contain no SDK response/secret values."""


class GitState:
    def __init__(self, root, branch="mlirq-hardware-state", secrets=()):
        self.root = Path(root).resolve()
        self.branch = branch
        self.secrets = [s.encode() for s in secrets if s]
        self.expected = self.git("rev-parse", "HEAD")

    def git(self, *args):
        result = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True)
        if result.returncode:
            raise CloudError("State synchronization failed; no new job may be submitted. Resume after fixing repository access.")
        return result.stdout.strip()

    def files(self):
        files = []
        for path in (self.root / "campaign").rglob("*"):
            if path.is_symlink():
                raise CloudError("Symlinks are not allowed in campaign state")
            if path.is_file() and path.suffix not in {".lock", ".tmp"}:
                data = path.read_bytes()
                if any(value in data for value in self.secrets):
                    raise CloudError("Sensitive content detected in an output; state publication stopped")
                files.append(path)
        return files

    def checkpoint(self):
        self.files()  # Verify every artifact before publishing, including binary QPY.
        self.git("fetch", "--quiet", "origin", self.branch)
        if self.git("rev-parse", "FETCH_HEAD") != self.expected:
            raise CloudError("Remote campaign changed concurrently; refusing to overwrite its budget")
        self.git("add", "-A", "--", "campaign")
        if not self.git("diff", "--cached", "--name-only"):
            return
        self.git("-c", "user.name=MLIRQ experiment runner", "-c", "user.email=mlirq-runner@users.noreply.github.com",
                 "commit", "--quiet", "-m", "Checkpoint hardware plans, reservations and results")
        self.git("push", "--quiet", "origin", f"HEAD:refs/heads/{self.branch}")
        self.expected = self.git("rev-parse", "HEAD")

    def archive(self, destination):
        files = self.files()
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in files:
                archive.write(path, path.relative_to(self.root))


def verify_campaign(store, config):
    folder = store.root / "campaign"
    campaign = read_json(folder / "campaign.json")
    ledger = Ledger(folder / "budget.json")  # Never create/reset a missing cloud ledger.
    if (campaign["campaign_id"] != config["campaign_id"]
            or campaign["budget_id"] != ledger.data["budget_id"]
            or ledger.data["budget_id"] != config["budget_id"]
            or campaign["backends"] != config["backends"]
            or ledger.data["limit_seconds"] != config["limit_seconds"]
            or ledger.data["reserve_seconds"] != config["reserve_seconds"]):
        raise CloudError("Campaign identity or budget changed; refusing to reset or replace the study")
    return campaign


def recover(args, connection):
    """Find an uncertain job by exact tags. Never infer that zero matches means no charge."""
    plan = read_json(Path(args.output) / "plan.json")
    for batch in plan["batches"]:
        if batch["state"] != "submission_started":
            continue
        tags = [plan["run_id"], f"batch-{batch['batch']}"]
        jobs = connection.jobs(limit=2, backend_name=plan["backend"], job_tags=tags)
        matched = [j for j in jobs if set(tags) <= set(j.tags) and j.backend().name == plan["backend"]]
        if len(matched) != 1:
            raise CloudError("Uncertain submission could not be uniquely recovered; reservation retained, no automatic retry")
        hardware.attach(SimpleNamespace(**{**vars(args), "batch": batch["batch"], "job_id": matched[0].job_id()}))
        args.checkpoint()


def new_window_allowed(campaign, folder, window, now):
    if window in campaign["windows"] or window == "w1":
        return
    previous = f"w{int(window[1:])-1}"
    record = campaign["windows"].get(previous)
    if not record or record.get("status") != "complete":
        raise CloudError("Complete the preceding window before preparing a later window")
    last_window = record.get("completed_utc", record["prepared_utc"])
    if (now - datetime.fromisoformat(last_window)).total_seconds() < 86400:
        raise CloudError("Wait at least 24 hours before the next measurement window; labels alone are not independent windows")


def execute(args, store, connection, config):
    folder = store.root / "campaign"
    campaign = verify_campaign(store, config)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if campaign["code_revision"] not in (None, revision):
        raise CloudError("Run from the campaign's pinned source revision")
    campaign["code_revision"] = revision
    now = datetime.now(timezone.utc)
    if args.mode != "collect":
        new_window_allowed(campaign, folder, args.window, now)
    report = readiness(connection)
    write_json(folder / "latest-readiness.json", report)
    if args.mode != "collect":
        usable = {r["backend"] for r in report["backends"]
                  if r.get("operational") and r.get("catalog_target_supported")}
        if not set(config["backends"]) <= usable:
            raise CloudError("The configured Fez/Marrakesh backends are unavailable or no longer support the catalog. See readiness.json; no substitute backend is selected.")
    if args.window not in campaign["windows"]:
        if args.mode == "collect":
            raise CloudError("This window has not been prepared")
        campaign["windows"][args.window] = {"status": "preparing", "prepared_utc": now.isoformat()}
    write_json(folder / "campaign.json", campaign)
    store.checkpoint()
    runs = []
    for backend in config["backends"]:
        output = folder / "runs" / f"{args.window}-{backend}"
        benchmark = folder / "benchmarks" / backend
        run = SimpleNamespace(output=str(output), backend=backend, account_name=None,
                              runtime_service=connection, checkpoint=store.checkpoint,
                              budget_file=str(folder / "budget.json"), submit=True, max_jobs=3,
                              offline=False, include_fixtures=True, window=args.window,
                              catalog=str(ROOT / "patterns/qrisk-imported.json"),
                              mlirq_opt=str(ROOT / "build/bin/mlirq-opt"),
                              config=str(benchmark / "mechanism-config.json"),
                              input_dir=str(benchmark / "constructed/study"), reuse_inputs_from=None)
        if not (output / "plan.json").exists():
            if args.mode == "collect":
                raise CloudError("Incomplete preparation: no plan exists for this backend")
            # A pre-submission preparation can safely be archived and rebuilt;
            # any reservation for its run ID makes this ineligible for rebuilding.
            if output.exists():
                manifest = read_json(output / "manifest.json") if (output / "manifest.json").exists() else {}
                if any(j["run_id"] == manifest.get("run_id") for j in Ledger(folder / "budget.json").data["jobs"].values()):
                    raise CloudError("A plan is missing for a reserved run; refusing to rebuild")
                archived = folder / "incomplete" / uuid.uuid4().hex
                archived.parent.mkdir(exist_ok=True)
                shutil.move(str(output), str(archived))
            if not (benchmark / "manifest.json").exists():
                if benchmark.exists():
                    archived = folder / "incomplete" / uuid.uuid4().hex
                    archived.parent.mkdir(exist_ok=True)
                    shutil.move(str(benchmark), str(archived))
                generate(SimpleNamespace(backend=backend, output=str(benchmark), catalog=run.catalog,
                                         search_seeds=0, constructed_pairs=15, mlirq_opt=None))
            if args.window != "w1":
                run.input_dir = None
                run.reuse_inputs_from = str(folder / "runs" / f"w1-{backend}")
            hardware.prepare(run)
        plan = read_json(output / "plan.json")
        if len(plan["circuits"]) != 20 or len(plan["batches"]) != 40:
            raise CloudError("Prepared plan differs from the fixed 20-input, two-repeat profile")
        if any(set(b["order"]) != {"qiskit", "qrisk", "random", "mlirq"} for b in plan["batches"]):
            raise CloudError("Not all four methods passed preparation; inspect baseline status before spending hardware time")
        runs.append(run)
    campaign["windows"][args.window]["status"] = "prepared"
    write_json(folder / "campaign.json", campaign)
    store.checkpoint()  # BOTH backend plans and all inputs exist remotely before any paid job.

    stop_at = time.monotonic() + args.wall_minutes * 60
    while True:
        plans = []
        for run in runs:
            recover(run, connection)
            hardware.collect(run)
            plans.append(read_json(Path(run.output) / "plan.json"))
        store.checkpoint()
        if args.mode == "collect":
            print("Collected available results without submitting jobs.")
            return
        store.checkpoint()
        ledger = Ledger(folder / "budget.json")
        write_json(folder / "usage-summary.json", ledger.summary())
        if args.mode == "collect":
            store.checkpoint()
            return
        if any(b["state"] == "failed" for p in plans for b in p["batches"]):
            raise CloudError("A hardware job failed; saved results and charges are retained. No automatic paid retry.")
        if all(b["state"] == "collected" for p in plans for b in p["batches"]):
            campaign["windows"][args.window]["status"] = "complete"
            campaign["windows"][args.window].setdefault("completed_utc", datetime.now(timezone.utc).isoformat())
            write_json(folder / "campaign.json", campaign)
            store.checkpoint()
            return
        if any(b["state"] == "failed" for p in plans for b in p["batches"]):
            raise CloudError("A hardware job failed or was cancelled; results and charges retained. Inspect it before further submissions; no paid retry is automatic.")
        if time.monotonic() >= stop_at:
            print("Paused at the wall-time limit. Run the same window again to resume; pending jobs stay reserved.")
            return
        # First three jobs/backend are the timing pilot; subsequent waves wait
        # for BOTH backends to settle. Rerunning pilot does not buy another pilot.
        active = any(b["state"] == "submitted" for p in plans for b in p["batches"])
        counts = [sum(b["state"] != "prepared" for b in p["batches"]) for p in plans]
        if args.mode == "pilot" and min(counts) >= 3 and not active:
            print("Timing pilot complete: three jobs per backend, included in the study. Choose run to continue this window.")
            return
        if not active:
            submitted = 0
            for run, plan, count in zip(runs, plans, counts):
                run.max_jobs = max(0, 3-count) if count < 3 or args.mode == "pilot" else 10
                if run.max_jobs and any(b["state"] == "prepared" for b in plan["batches"]):
                    submitted += hardware.submit(run)
            if not submitted:
                raise CloudError("The shared QPU budget prevents the next job. Completed and pending results are preserved.")
        time.sleep(args.poll_seconds)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True)
    parser.add_argument("--mode", choices=["pilot", "run", "collect"], default="run")
    parser.add_argument("--window", choices=["w1", "w2", "w3"], default="w1")
    parser.add_argument("--wall-minutes", type=int, default=240)
    parser.add_argument("--poll-seconds", type=int, default=30)
    parser.add_argument("--archive", default=str(ROOT / "results/cloud-results.zip"))
    args = parser.parse_args()
    if not 1 <= args.wall_minutes <= 270 or args.poll_seconds < 10:
        parser.error("Invalid wall-time or polling limit")
    config = read_json(ROOT / "experiments/configs/cloud-campaign.json")
    secrets = [os.environ.get(k, "").strip() for k in ("IBM_QUANTUM_API_KEY", "IBM_QUANTUM_CRN")]
    store = GitState(args.state, config["state_branch"], secrets)
    error_report = None
    try:
        execute(args, store, connect(), config)
    except Exception as error:
        error_report = {"error_chain": safe_error(error)}
        if isinstance(error, CloudError):
            error_report["reason"] = str(error)
        print(json.dumps(error_report))
    finally:
        # This is supplementary: pre-submission checkpoints already protect jobs
        # even if the runner is abruptly killed and this block never executes.
        store.checkpoint()
        store.archive(args.archive)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            ledger = Ledger(store.root / "campaign/budget.json")
            report = {"window": args.window, "mode": args.mode, "budget": ledger.summary(), "error": error_report}
            with open(summary, "a") as stream:
                stream.write("## MLIRQ hardware campaign\n\n```json\n" + json.dumps(report, indent=2) + "\n```\n")
    if error_report:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
