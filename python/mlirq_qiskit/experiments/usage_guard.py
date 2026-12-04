"""Independent quota watchdog; never submits QPU work or changes the study ledger."""
import argparse
import base64
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .ibm_access import connect

TERMINAL = {"DONE", "ERROR", "CANCELLED"}
FLOOR = 3000  # User requested keeping 50 minutes on this IBM instance.
MARGIN = 120  # Polling/cancellation delay; not a provider billing guarantee.
NEXT_WAVE = 400  # Current campaign: at most 20 jobs with 20-second caps.


def number(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("Missing or invalid numeric usage")
    return float(value)


def quota_decision(usage, ledger):
    remaining = number(usage.get("usage_remaining_seconds"))
    pending = sum(number(row["reserved_seconds"]) for row in ledger["jobs"].values()
                  if row.get("actual_seconds") is None)
    # Subtract full outstanding reservations even if IBM may already count them.
    # Keep a whole next wave as well, since the old producer cannot be hot patched.
    largest_cap = max([20] + [number(row["reserved_seconds"]) for row in ledger["jobs"].values()])
    threshold = FLOOR + MARGIN + pending + max(NEXT_WAVE, 20 * largest_cap)
    return {"remaining_seconds": remaining, "floor_seconds": FLOOR,
            "pending_reserved_seconds": pending, "stop_threshold_seconds": threshold,
            "must_stop": remaining <= threshold}


class GitHub:
    def __init__(self, repository, token):
        if repository != "wjy99-c/MLIRQ":
            raise ValueError("Unexpected repository")
        self.base = "https://api.github.com/repos/" + repository
        self.token = token

    def request(self, path, method="GET", data=None):
        raw = None if data is None else json.dumps(data).encode()
        request = Request(self.base + path, data=raw, method=method, headers={
            "Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json",
            "Content-Type": "application/json", "X-GitHub-Api-Version": "2022-11-28"})
        with urlopen(request, timeout=30) as response:
            body = response.read()
            return json.loads(body) if body else {}

    def file(self, path, branch):
        blob = self.request(f"/contents/{path}?ref={branch}")
        return json.loads(base64.b64decode(blob["content"]))

    def run(self, run_id):
        run = self.request(f"/actions/runs/{run_id}")
        if run["path"] != ".github/workflows/ibm-hardware.yml" or run["head_branch"] != "main":
            raise ValueError("Target is not the main hardware workflow")
        return run

    def cancel(self, run_id, force=False):
        self.run(run_id)  # Validate scope again before every mutation.
        try:
            return self.request(f"/actions/runs/{run_id}/{'force-cancel' if force else 'cancel'}", "POST")
        except HTTPError as error:
            if error.code != 409:  # Already terminal / cancellation in progress.
                raise

    def publish(self, run_id, report):
        path = f"/contents/runs/{run_id}.json"
        body = {"message": "Record IBM quota guard status", "branch": "mlirq-usage-guard",
                "content": base64.b64encode(json.dumps(report, indent=2).encode()).decode()}
        try:
            body["sha"] = self.request(path + "?ref=mlirq-usage-guard")["sha"]
        except HTTPError as error:
            if error.code != 404:
                raise
        self.request(path, "PUT", body)


def scoped_jobs(connection, ledger):
    """Exact campaign tags also recover accepted jobs whose ID was not checkpointed."""
    jobs = {}
    groups = {(row["run_id"], row["backend"]) for row in ledger["jobs"].values()}
    for run_id, backend in groups:
        batches = {f"batch-{key.rsplit(':', 1)[1]}" for key, row in ledger["jobs"].items()
                   if row["run_id"] == run_id and row["backend"] == backend}
        found = connection.jobs(limit=1000, backend_name=backend, job_tags=[run_id])
        if len(found) >= 1000:
            raise ValueError("Truncated campaign job discovery")
        for job in found:
            tags = set(job.tags)
            if run_id in tags and tags.intersection(batches) and job.backend().name == backend:
                jobs[job.job_id()] = job
    # A saved ID missing from the list must not be silently assumed terminal.
    for key, row in ledger["jobs"].items():
        job_id = row.get("job_id")
        if job_id and job_id not in jobs:
            job = connection.job(job_id)
            required = {row["run_id"], f"batch-{key.rsplit(':', 1)[1]}"}
            if not required <= set(job.tags) or job.backend().name != row["backend"]:
                raise ValueError("Job identity mismatch")
            jobs[job_id] = job
    return jobs


def cancel_jobs(jobs):
    rows = {}
    for job_id, job in jobs.items():
        row = {}
        try:
            row["status"] = str(job.status())
            if row["status"] not in TERMINAL:
                try:
                    job.cancel()
                    row["cancel_requested"] = True
                except Exception as error:
                    row["cancel_error_type"] = type(error).__name__
                row["status"] = str(job.status())  # A request is not confirmation.
        except Exception as error:
            row["check_error_type"] = type(error).__name__
        rows[job_id] = row
    return rows


def safe_save(path, data):
    text = json.dumps(data, indent=2, allow_nan=False, default=str)
    for name in ("IBM_QUANTUM_API_KEY", "IBM_QUANTUM_CRN", "GH_TOKEN"):
        secret = os.environ.get(name, "").strip()
        if secret and secret in text:
            raise ValueError("Sensitive output blocked")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n")


def backup_results(jobs, output):
    """Save finished results that may not have reached the interrupted collector."""
    errors = {}
    for job_id, job in jobs.items():
        path = output / "jobs" / f"{job_id}.json"
        if path.exists():
            continue
        try:
            status = str(job.status())
            if status not in TERMINAL:
                continue
            record = {"job_id": job_id, "status": status, "job_metrics": job.metrics()}
            if status == "DONE":
                result = job.result()
                record.update(counts_in_pub_order=[pub.join_data().get_counts() for pub in result],
                              pub_metadata=[pub.metadata for pub in result], job_metadata=result.metadata)
            safe_save(path, record)
        except Exception as error:
            errors[job_id] = type(error).__name__
    return errors


def monitor(gh, run_id, output, *, poll_seconds=30, max_seconds=19200):
    gh.run(run_id)  # Invalid targets must never receive cancellation requests.
    connection = None
    stop_reason = None
    stop_started = None
    start = time.monotonic()
    quiet = 0
    ledger = {"jobs": {}}
    report = {}
    while True:
        report = {"checked_utc": datetime.now(timezone.utc).isoformat(), "target_run_id": run_id,
                  "floor_seconds": FLOOR, "poll_seconds": poll_seconds}
        try:
            if connection is None:
                connection = connect()
            ledger = gh.file("campaign/budget.json", "mlirq-hardware-state")
            report.update(quota_decision(connection.usage(), ledger))
            if report["must_stop"]:
                stop_reason = stop_reason or "remaining_quota_guard"
        except Exception as error:
            report["check_error_type"] = type(error).__name__
            stop_reason = stop_reason or "quota_check_failed"
        if time.monotonic() - start >= max_seconds:
            stop_reason = stop_reason or "guard_time_limit"
        if stop_reason:
            stop_started = stop_started or time.monotonic()
            # Stop the producer first, then also cancel IBM jobs, including races.
            try:
                gh.cancel(run_id, force=time.monotonic()-stop_started >= 60)
            except Exception as error:
                report["producer_cancel_error_type"] = type(error).__name__
        try:
            run = gh.run(run_id)
            report["workflow_status"] = run["status"]
            report["workflow_conclusion"] = run.get("conclusion")
            jobs = scoped_jobs(connection, ledger) if connection else {}
            report["jobs"] = cancel_jobs(jobs) if stop_reason else {
                job_id: {"status": str(job.status())} for job_id, job in jobs.items()}
            unresolved = [key for key, row in ledger["jobs"].items() if not row.get("job_id")
                          and not any({row["run_id"], f"batch-{key.rsplit(':', 1)[1]}"} <= set(j.tags)
                                      and j.backend().name == row["backend"] for j in jobs.values())]
            report["unresolved_reservations"] = unresolved
            all_terminal = not unresolved and all(row.get("status") in TERMINAL for row in report["jobs"].values())
            # Allow IBM's tag index to catch up after the producer exits.
            quiet = quiet+1 if connection and run["status"] == "completed" and all_terminal else 0
            if stop_reason:
                report["backup_errors"] = backup_results(jobs, output)
            report["stop_reason"] = stop_reason
            report["settled"] = quiet >= 3 and "check_error_type" not in report
            safe_save(output / "status.json", report)
            gh.publish(run_id, report)  # Separate branch: never races with the budget ledger.
            print(json.dumps({k: v for k, v in report.items() if k != "jobs"}), flush=True)
            if report["settled"]:
                return report
        except Exception as error:
            stop_reason = stop_reason or "guard_state_check_failed"
            report["monitor_error_type"] = type(error).__name__
            safe_save(output / "status.json", report)
            print(json.dumps(report), flush=True)
        if time.monotonic() - start > max_seconds + 600:
            raise RuntimeError("Guard could not confirm every job stopped; manual intervention required")
        time.sleep(poll_seconds)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--output", default="usage-guard-output")
    args = parser.parse_args()
    github = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GH_TOKEN"])
    report = monitor(github, args.run_id, Path(args.output))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
            stream.write("## IBM quota guard\n\n```json\n" + json.dumps(report, indent=2) + "\n```\n")


if __name__ == "__main__":
    main()
