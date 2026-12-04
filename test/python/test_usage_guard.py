import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from mlirq_qiskit.experiments import usage_guard as guard


def ledger():
    return {"jobs": {"study:1": {"run_id": "study", "backend": "ibm_fez",
                               "job_id": "job-1", "reserved_seconds": 20,
                               "actual_seconds": None}}}


def job(job_id="job-1", tags=None, backend="ibm_fez", status="RUNNING"):
    result = MagicMock()
    result.job_id.return_value = job_id
    result.tags = tags or ["study", "batch-1"]
    result.backend.return_value = SimpleNamespace(name=backend)
    result.status.return_value = status
    return result


class UsageGuardTests(unittest.TestCase):
    def test_quota_boundary_and_unsettled_reservations(self):
        self.assertFalse(guard.quota_decision({"usage_remaining_seconds": 6000}, ledger())["must_stop"])
        decision = guard.quota_decision({"usage_remaining_seconds": 3540}, ledger())
        self.assertTrue(decision["must_stop"])
        self.assertEqual(decision["stop_threshold_seconds"], 3540)
        self.assertTrue(guard.quota_decision({"usage_remaining_seconds": 3000}, ledger())["must_stop"])
        for invalid in (None, True, float("nan"), -1, "6000"):
            with self.assertRaises(ValueError):
                guard.quota_decision({"usage_remaining_seconds": invalid}, ledger())

    def test_discovery_filters_other_jobs_and_recovers_unknown_id(self):
        connection = MagicMock()
        own = job()
        connection.jobs.return_value = [own, job("other", ["other-study", "batch-1"]),
                                        job("other-backend", backend="ibm_marrakesh"),
                                        job("other-batch", ["study", "batch-9"])]
        state = ledger()
        state["jobs"]["study:1"]["job_id"] = None
        self.assertEqual(list(guard.scoped_jobs(connection, state)), ["job-1"])
        connection.job.assert_not_called()

    def test_cancel_is_requested_but_not_assumed_complete(self):
        active, done = job(), job("done", status="DONE")
        active.status.side_effect = ["RUNNING", "RUNNING"]
        rows = guard.cancel_jobs({"job-1": active, "done": done})
        active.cancel.assert_called_once()
        done.cancel.assert_not_called()
        self.assertEqual(rows["job-1"]["status"], "RUNNING")
        self.assertTrue(rows["job-1"]["cancel_requested"])

    def test_guard_stops_producer_and_ibm_then_confirms_terminal(self):
        gh, connection = MagicMock(), MagicMock()
        gh.file.return_value = ledger()
        gh.run.return_value = {"status": "completed", "conclusion": "cancelled"}
        connection.usage.return_value = {"usage_remaining_seconds": 3000}
        own = job()
        own.cancel.side_effect = lambda: setattr(own.status, "return_value", "CANCELLED")
        own.metrics.return_value = {"usage": {"quantum_seconds": 3}}
        connection.jobs.return_value = [own]
        with tempfile.TemporaryDirectory() as directory, patch.object(guard, "connect", return_value=connection), patch.object(guard.time, "sleep"):
            report = guard.monitor(gh, 123, Path(directory))
            self.assertTrue(report["settled"])
            self.assertEqual(report["stop_reason"], "remaining_quota_guard")
            gh.cancel.assert_called()
            own.cancel.assert_called_once()
            self.assertEqual(json.loads((Path(directory)/"jobs/job-1.json").read_text())["status"], "CANCELLED")

    def test_usage_failure_latches_stop_even_after_recovery(self):
        gh, connection = MagicMock(), MagicMock()
        gh.file.return_value = {"jobs": {}}
        gh.run.return_value = {"status": "completed", "conclusion": "cancelled"}
        connection.usage.side_effect = [RuntimeError("do not log this message"),
                                       {"usage_remaining_seconds": 6000},
                                       {"usage_remaining_seconds": 6000}]
        with tempfile.TemporaryDirectory() as directory, patch.object(guard, "connect", return_value=connection), patch.object(guard.time, "sleep"):
            report = guard.monitor(gh, 123, Path(directory))
            self.assertEqual(report["stop_reason"], "quota_check_failed")
            self.assertEqual(gh.cancel.call_count, 3)

    def test_refuses_sensitive_artifact(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {"IBM_QUANTUM_API_KEY": "test-key-123"}):
            path = Path(directory)/"report.json"
            with self.assertRaises(ValueError):
                guard.safe_save(path, {"x": "test-key-123"})
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
