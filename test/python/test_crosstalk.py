"""Scheduling boundaries and compatibility with the real native QRisk pass."""
from dataclasses import replace
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from qiskit import QuantumCircuit
from qiskit.transpiler import PassManager
from qiskit.transpiler.passes import ASAPScheduleAnalysis

from mlirq_qiskit.pipeline import PipelineError
from mlirq_qiskit.pipeline.crosstalk import export_schedule, verify_schedule

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "examples"))
from specialization import PAIRS, SIZES, devices, mixed, recipe, registry  # noqa: E402
from specialization.audit import audit, ideal  # noqa: E402


class TestCrosstalk(unittest.TestCase):
    def setUp(self):
        self.dev = next(devices())
        self.reg = registry(self.dev)

    def test_only_disjoint_named_edges_wait_and_delay_reaches_sdk(self):
        q = QuantumCircuit(17)
        q.cz(4, 3)
        q.cz(1, 2)
        q.cz(8, 9)
        plan = self.reg.plan(recipe(self.dev, "avoid"))
        value = plan.run(q).value
        self.assertEqual(value.starts, (0, 17, 0))
        out = export_schedule(value, self.dev)
        actual = PassManager(ASAPScheduleAnalysis(target=self.dev.target)).run(out)
        times = {tuple(actual.find_bit(q).index for q in item.qubits): t
                 for item, t in zip(actual.data, actual.op_start_times)
                 if item.operation.name == "cz"}
        self.assertEqual(times, {(4, 3): 0, (1, 2): 17, (8, 9): 0})
        self.assertNotIn("delay", q.count_ops())
        with self.assertRaisesRegex(ValueError, "overlap"):
            verify_schedule(replace(value, starts=(0, 16, 0)), self.dev)
        with self.assertRaisesRegex(ValueError, "binding"):
            export_schedule(value, replace(self.dev, conflicts=()))

    def test_hole_before_reserved_interval_and_readout_fence(self):
        q = QuantumCircuit(17, 1)
        for _ in range(3):
            q.sx(3)
        q.cz(3, 4)
        q.cz(1, 2)
        q.cz(1, 2)
        q.barrier(1, 3)
        q.measure(3, 0)
        v = self.reg.plan(recipe(self.dev, "avoid")).run(q).value
        self.assertEqual(v.starts, (0, 6, 12, 18, 0, 35, 52, 52))
        with self.assertRaisesRegex(ValueError, "dependency"):
            verify_schedule(replace(v, starts=v.starts[:-1] + (51,)), self.dev)
        q.measure(2, 0)
        with self.assertRaisesRegex(PipelineError, "single-use"):
            self.reg.plan(recipe(self.dev, "avoid")).run(q)

    def test_reject_reverse_pipeline_and_malformed_profiles(self):
        cfg = recipe(self.dev, "avoid")
        cfg["steps"].append({"pass": "qrisk.mitigate"})
        with self.assertRaisesRegex(PipelineError, "Expected qiskit.physical, found sc.timed"):
            self.reg.plan(cfg)
        for pairs in [(((1, 2), (2, 3)),), (((1, 2), (3, 4)), ((4, 3), (2, 1))),
                      (((1, 2), (3, 6)),)]:
            with self.assertRaises(ValueError):
                replace(self.dev, conflicts=pairs)

    def test_swapped_constraint_does_not_change_the_evaluation_pair(self):
        q = QuantumCircuit(17)
        q.cz(1, 2)
        q.cz(3, 4)
        dev = replace(self.dev, profile="swapped", conflicts=(PAIRS["ibm_marrakesh"],))
        result = registry(dev).plan(recipe(dev, "avoid")).run(q)
        assigned = result.analyses["sc.exposure"]
        self.assertEqual(assigned["overlaps"], 0)
        with TemporaryDirectory() as tmp:
            emitted = export_schedule(result.value, dev)
            err, count, ticks = audit(Path(tmp) / "out.qpy", emitted, ideal(q),
                                      result.value, dev, assigned, self.dev.conflicts)
            self.assertEqual((err, count, ticks), (0, 1, 17))

    @unittest.skipUnless(os.environ.get("MLIRQ_OPT"), "Requires native MLIRQ")
    def test_archived_blocks_match_fresh_native_pass_with_concurrent_lanes(self):
        for dev in devices():
            plan = registry(dev).plan(recipe(dev, "avoid", mitigate=True))
            for remote in (False, True):
                for n in SIZES:
                    with self.subTest(target=dev.revision, remote=remote, n=n):
                        result = plan.run(mixed(n, remote=remote))
                        report = result.report["steps"][0]["metrics"]
                        self.assertTrue(report["final_rescan_agrees"])
                        self.assertEqual(sum(report["before"].values()), n)
                        self.assertEqual(sum(report["after"].values()), 0)
                        expected = mixed(n, dev.name, remote=remote)
                        self.assertEqual(list(result.value.bound.circuit.data), list(expected.data))
                        self.assertEqual(result.analyses["sc.exposure"]["overlaps"], 0)
