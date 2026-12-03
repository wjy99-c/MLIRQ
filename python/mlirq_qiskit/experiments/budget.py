"""Persistent QPU reservations shared by every backend/window in a campaign.

Service timeouts are approximate. Keep a reserve; this is not a billing SLA.
Unknown submissions/usage retain their full reservation, including after restart.
"""
from contextlib import contextmanager
import math
import os
from pathlib import Path
import uuid
from .common import read_json, write_json


def seconds(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("QPU seconds must be numeric")
    if not math.isfinite(value) or value < 0:
        raise ValueError("QPU seconds must be finite and nonnegative")
    return float(value)


@contextmanager
def locked(path):
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(path.name + ".lock")
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        yield path
    finally:
        lock.unlink()


class Ledger:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.data = read_json(self.path)
        if self.data.get("schema_version") != 1:
            raise ValueError("Unsupported budget ledger")
        total = seconds(self.data["limit_seconds"])
        reserve = seconds(self.data["reserve_seconds"])
        if total <= reserve:
            raise ValueError("Budget must exceed its reserve")

    @classmethod
    def create(cls, path, limit=3600, reserve=600):
        limit, reserve = seconds(limit), seconds(reserve)
        if limit <= reserve:
            raise ValueError("Budget must exceed its reserve")
        with locked(path) as path:
            if path.exists():
                ledger = cls(path)
                if (ledger.data["limit_seconds"], ledger.data["reserve_seconds"]) != (limit, reserve):
                    raise ValueError("Existing budget differs; it will not be reset")
                return ledger
            write_json(path, {"schema_version": 1, "budget_id": uuid.uuid4().hex,
                              "limit_seconds": limit, "reserve_seconds": reserve, "jobs": {}})
            return cls(path)

    def save(self):
        write_json(self.path, self.data)

    def summary(self):
        actual = sum(seconds(j["actual_seconds"]) for j in self.data["jobs"].values()
                     if j.get("actual_seconds") is not None)
        pending = sum(seconds(j["reserved_seconds"]) for j in self.data["jobs"].values()
                      if j.get("actual_seconds") is None)
        ceiling = self.data["limit_seconds"] - self.data["reserve_seconds"]
        return {"budget_id": self.data["budget_id"], "limit_seconds": self.data["limit_seconds"],
                "reserve_seconds": self.data["reserve_seconds"], "actual_seconds": actual,
                "pending_reserved_seconds": pending, "available_seconds": max(0, ceiling-actual-pending)}

    def reserve(self, key, cap, *, backend, run_id):
        if key in self.data["jobs"]:
            raise ValueError("Existing reservation: resolve the uncertain submission; never resubmit it")
        cap = math.ceil(seconds(cap))
        if cap <= 0 or cap > 10800:
            raise ValueError("Invalid per-job execution cap")
        if cap > self.summary()["available_seconds"]:
            return False
        self.data["jobs"][key] = {"backend": backend, "run_id": run_id,
                                  "reserved_seconds": cap, "job_id": None, "actual_seconds": None}
        self.save()  # Reservation is durable BEFORE the paid submission.
        return True

    def attach(self, key, job_id):
        row = self.data["jobs"][key]
        if row["job_id"] not in (None, job_id):
            raise ValueError("Reservation already belongs to a different job")
        row["job_id"] = job_id
        self.save()

    def refresh(self, connection):
        for row in self.data["jobs"].values():
            if not row["job_id"] or row["actual_seconds"] is not None:
                continue
            job = connection.job(row["job_id"])
            if str(job.status()) not in {"DONE", "ERROR", "CANCELLED"}:
                continue
            usage = job.metrics().get("usage", {}).get("quantum_seconds")
            if usage is None:
                continue  # Unknown usage is never treated as zero.
            row["actual_seconds"] = seconds(usage)
            self.save()


def estimate_job(circuits, backend, shots):
    """Serial instruction-duration sum + reset + rep_delay, excluding unknown overhead.

    This deliberately does not schedule or change the circuits sent to hardware.
    A service-enforced timeout bounds each reservation; actual usage settles it.
    """
    delay = getattr(backend, "default_rep_delay", None)
    if delay is None:
        delay = getattr(backend.configuration(), "default_rep_delay", None)
    if delay is None:
        raise ValueError("Backend does not expose its default repetition delay")
    delay = seconds(delay)
    reset = []
    if "reset" in backend.target.operation_names:
        for prop in backend.target["reset"].values():
            if prop is not None and prop.duration is not None:
                reset.append(seconds(prop.duration))
    if not reset:
        raise ValueError("Backend does not expose reset duration for usage estimation")
    total = 2.0
    for circuit in circuits:
        duration = delay + max(reset)
        for item in circuit.data:
            if item.operation.name == "barrier":
                continue
            qargs = tuple(circuit.find_bit(q).index for q in item.qubits)
            prop = backend.target[item.operation.name].get(qargs)
            if prop is None or prop.duration is None:
                raise ValueError(f"Missing duration for {item.operation.name}{qargs}")
            duration += seconds(prop.duration)
        total += duration * shots
    return total


def reservation_seconds(estimate):
    # These are reserved maxima, not predicted charges. Unused time is released
    # only when the service reports a terminal job's actual usage.
    return min(10800, max(20, math.ceil(seconds(estimate) * 2 + 5)))
