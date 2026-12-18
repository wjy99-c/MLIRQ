"""Acceptance cases for fault attribution and the independent RQ3 oracle."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import qiskit

from mlirq_qiskit.experiments.portable import workloads

ROOT = Path(__file__).resolve().parents[2]
PINNED = qiskit.__version__ == "2.5.2"
if PINNED:
    sys.path.insert(0, str(ROOT / "examples"))
    try:
        from rq2 import ion_load
        from rq2.history import load
        from rq3 import study
        from rq3.faults import injected
        runner = load("rq3.driver", ROOT / "examples/evaluate-extension-safety.py")
        v5 = load("rq2.reference", ROOT / "examples/evaluate-cross-architecture.py")
    finally:
        sys.path.pop(0)


@unittest.skipUnless(PINNED, "This study uses the pinned Qiskit 2.5.2 hosts")
class SafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.devices = runner.devices()
        cls.source = next(c for c in workloads() if c.name == "random-5")

    def test_campaign_and_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            physical = v5.map_input(self.source, self.devices["sc"], folder / "in.qpy")
            for model, device in self.devices.items():
                with self.subTest(model=model):
                    configs = study.configurations(model, device)
                    plans = study.preflight(model, device, configs)
                    self.assertEqual(len(plans), 14)
                    self.assertTrue(all(r["status"] == "rejected" for r in plans))
                    rows = study.probe(folder, model, device, self.source, physical, configs)
                    results = {(r["host"], r["case"]): r for r in rows}
                    for host in study.HOSTS:
                        self.assertEqual(results[host, "binding"]["status"], "rejected")
                        self.assertEqual(results[host, "physical"]["status"], "rejected")
                        self.assertEqual(results[host, "gate"]["reason"], "operator")
                        self.assertEqual(results[host, "readout"]["reason"], "readout")
                        self.assertEqual(results[host, "undercount"]["reason"], "over_budget")
                    self.assertEqual(results["mlirq", "analysis_write"]["status"], "isolated")
                    self.assertEqual(results["qiskit", "analysis_write"]["status"], "escaped")
                    self.assertEqual(results["qiskit_copy", "analysis_write"]["status"], "isolated")

    def test_no_op_not_counted_as_false_admission(self):
        with tempfile.TemporaryDirectory() as tmp:
            device = self.devices["sc"]
            c = next(workloads())
            folder = Path(tmp)
            data = v5.map_input(c, device, folder / "clean.qpy")
            rows = study.probe(folder, "sc", device, c, data, study.configurations("sc", device))
            under = [r for r in rows if r["case"] == "undercount"]
            self.assertEqual([r["status"] for r in under], ["inactive", "inactive"])

    def test_unrelated_failure_is_not_a_detection(self):
        device = self.devices["ion"]
        original = ion_load.counts
        with self.assertRaisesRegex(RuntimeError, "unexpected"):
            with injected("ion", "analysis_write"):
                raise RuntimeError("unexpected")
        self.assertIs(original, ion_load.counts)
        with tempfile.TemporaryDirectory() as tmp, patch.object(
                ion_load, "balance", side_effect=ValueError("unexpected")):
            for host in study.HOSTS:
                with self.assertRaisesRegex((ValueError, study.PipelineError), "unexpected"):
                    study.run(Path(tmp), "ion", device, self.source, None,
                              study.configurations("ion", device), host, "physical")
