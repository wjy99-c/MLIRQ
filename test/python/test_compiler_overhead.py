"""Ensure the isolated cost control actually changes the RQ3 protection."""
from pathlib import Path
import random
import sys
import unittest

import qiskit

ROOT = Path(__file__).resolve().parents[2]
PINNED = qiskit.__version__ == "2.5.2"
if PINNED:
    sys.path.insert(0, str(ROOT / "examples"))
    try:
        from rq2.history import load
        from rq3.faults import injected
        from rq4.arms import ARMS, build, config, instrument, output
        from rq4.measure import run_case
        from mlirq_qiskit.experiments.portable import workloads
        safety = load("rq3.driver", ROOT / "examples/evaluate-extension-safety.py")
    finally:
        sys.path.pop(0)


@unittest.skipUnless(PINNED, "Pinned V5 comparison")
class CostStudyTests(unittest.TestCase):
    def test_analysis_write_changes_only_the_two_borrowing_arms(self):
        device = safety.devices()["ion"]
        cfg = config("ion", device, 1)
        source = next(workloads())
        clean = build("mlirq", "ion", device, cfg)(source.copy()).value
        for arm in ARMS:
            with injected("ion", "analysis_write") as calls, instrument(arm, "ion"):
                value = output(arm, build(arm, "ion", device, cfg)(source.copy()))
            self.assertEqual(len(calls), 1)
            self.assertEqual(value == clean, arm in ("mlirq", "qiskit_copy"), arm)
        self.assertEqual(build("mlirq", "ion", device, cfg)(source).value, clean)

    def test_repeated_analysis_preserves_the_output(self):
        device = safety.devices()["atom"]
        source = next(c for c in workloads() if c.name == "star-5")
        clean = build("qiskit", "atom", device, config("atom", device, 1))(source.copy())
        rows, stats, result = run_case("atom", device, config("atom", device, 4),
                                       source, 4, random.Random(1), 4)
        self.assertEqual(result, clean)
        for arm in ARMS:
            self.assertEqual({t["position"] for t in rows if t["arm"] == arm}, set(range(4)))
            self.assertGreater(stats[arm]["peak_kib"], 0)
