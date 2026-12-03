"""Quota protection, multi-arm collection, and offline preparation regressions."""
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import shutil

from qiskit import QuantumCircuit
from qiskit_ibm_runtime.fake_provider import FakeFez
from mlirq_qiskit.experiments import hardware
from mlirq_qiskit.experiments.baselines import load_qrisk, qrisk_transform, QRISK_REVISION
from mlirq_qiskit.experiments.budget import Ledger, locked, estimate_job
from mlirq_qiskit.experiments.common import ROOT, digest, equivalence, read_json, save_circuit, write_json
from mlirq_qiskit.experiments.workloads import Case
from test_adapter import catalog


class BudgetTests(unittest.TestCase):
    def test_reservations_survive_restart_and_share_backends(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "budget.json"
            ledger = Ledger.create(path, 60, 10)
            self.assertTrue(ledger.reserve("a", 30, backend="fez", run_id="first"))
            ledger = Ledger.create(path, 60, 10)
            self.assertFalse(ledger.reserve("b", 30, backend="marrakesh", run_id="second"))
            self.assertEqual(ledger.summary()["pending_reserved_seconds"], 30)
            with self.assertRaises(ValueError):
                Ledger.create(path, 600, 10)
            with self.assertRaises(ValueError):
                ledger.reserve("a", 30, backend="fez", run_id="first")
            with locked(path):
                with self.assertRaises(FileExistsError):
                    with locked(path):
                        pass

    def test_unknown_usage_stays_reserved_and_failed_usage_is_charged(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Ledger.create(Path(directory)/"budget.json", 100, 10)
            ledger.reserve("a", 20, backend="fez", run_id="a")
            ledger.attach("a", "job-a")
            connection = MagicMock()
            job = connection.job.return_value
            job.status.return_value = "ERROR"
            job.metrics.return_value = {}
            ledger.refresh(connection)
            self.assertEqual(ledger.summary()["pending_reserved_seconds"], 20)
            job.metrics.return_value = {"usage": {"quantum_seconds": 23.5}}
            ledger.refresh(connection)
            self.assertEqual(ledger.summary()["actual_seconds"], 23.5)
            self.assertEqual(ledger.summary()["available_seconds"], 66.5)
            self.assertEqual(ledger.summary()["pending_reserved_seconds"], 0)

    def test_running_job_not_settled_and_bad_usage_not_released(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Ledger.create(Path(directory)/"budget.json", 100, 10)
            ledger.reserve("a", 20, backend="fez", run_id="a")
            ledger.attach("a", "a")
            connection = MagicMock()
            job = connection.job.return_value
            job.status.return_value = "RUNNING"
            job.metrics.return_value = {"usage": {"quantum_seconds": 1}}
            ledger.refresh(connection)
            self.assertEqual(ledger.summary()["pending_reserved_seconds"], 20)
            job.status.return_value = "DONE"
            for value in [-1, float("nan"), float("inf"), "0", True]:
                job.metrics.return_value = {"usage": {"quantum_seconds": value}}
                with self.assertRaises(ValueError):
                    ledger.refresh(connection)
                self.assertEqual(ledger.summary()["pending_reserved_seconds"], 20)

    def test_duration_estimate_uses_target_and_keeps_circuit_unchanged(self):
        backend = FakeFez()
        c = QuantumCircuit(backend.num_qubits, 1)
        c.sx(0); c.measure(0, 0)
        original = c.copy()
        result = estimate_job([c], backend, 4096)
        self.assertGreater(result, 2 + 4096*backend.default_rep_delay)
        self.assertEqual(c, original)
        c.h(0)  # Not a native gate with a duration in this Target.
        with self.assertRaises((ValueError, KeyError)):
            estimate_job([c], backend, 4096)


class HardwareCampaignTests(unittest.TestCase):
    def plan(self, output, n=3):
        backend = FakeFez()
        c = QuantumCircuit(backend.num_qubits, 1)
        c.x(0); c.measure(0, 0)
        item = {"path": "input.qpy", "sha256": save_circuit(output / "input.qpy", c)}
        write_json(output / "ideal.json", {"1": 1.0})
        methods = ["qiskit", "qrisk", "random", "mlirq"]
        plan = {"run_id": "test-run", "backend": "ibm_fez", "offline_prepare": False,
                "require_budget": True, "shots_per_pub": 4096, "window_label": "w1", "methods": methods,
                "circuits": [{"case": "a", "group": "test", "pattern_stratum": "matching",
                              "files": {m: item for m in methods}, "ideal": "ideal.json",
                              "ideal_sha256": digest((output / "ideal.json").read_bytes())}],
                "batches": [{"case": "a", "batch": i, "repeat": i,
                             "order": ["random", "mlirq", "qiskit", "qrisk"],
                             "state": "prepared", "job_id": None} for i in range(n)]}
        write_json(output / "plan.json", plan)
        write_json(output / "manifest.json", {"hardware_submitted": False})
        return backend

    def test_submit_reserves_before_network_and_stops_at_shared_ceiling(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            backend = self.plan(output)
            path = output / "budget.json"
            Ledger.create(path, 50, 10)  # Two 20-second reservations, then stop.
            args = SimpleNamespace(output=directory, submit=True, max_jobs=10, budget_file=str(path))
            def submit_job(*a, **kw):
                plan = read_json(output / "plan.json")
                self.assertTrue(any(b["state"] == "submission_started" for b in plan["batches"]))
                self.assertGreater(Ledger(path).summary()["pending_reserved_seconds"], 0)
                index = sum(b["job_id"] is not None for b in plan["batches"])
                return SimpleNamespace(job_id=lambda: f"job-{index}")
            with patch.object(hardware, "service") as connection, patch("qiskit_ibm_runtime.SamplerV2") as sampler:
                connection.return_value.backend.return_value = backend
                sampler.return_value.run.side_effect = submit_job
                self.assertEqual(hardware.submit(args), 2)
                self.assertEqual(sampler.call_args.kwargs["options"]["max_execution_time"], 20)
                self.assertEqual(sampler.return_value.run.call_count, 2)
            self.assertEqual(Ledger(path).summary()["pending_reserved_seconds"], 40)
            self.assertEqual(read_json(output / "plan.json")["batches"][2]["state"], "prepared")

    def test_missing_or_swapped_budget_and_offline_run_do_not_connect(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            self.plan(output)
            args = SimpleNamespace(output=directory, submit=True, max_jobs=1, budget_file=None,
                                   poll_seconds=5)
            with patch.object(hardware, "service") as connection:
                with self.assertRaises(ValueError):
                    hardware.submit(args)
                plan = read_json(output/"plan.json")
                plan["offline_prepare"] = True
                write_json(output/"plan.json", plan)
                with self.assertRaises(ValueError):
                    hardware.run(args)
                connection.assert_not_called()
            with self.assertRaises(ValueError):
                hardware.budget_path(SimpleNamespace(budget_file="new.json"), {"budget_file": "old.json"})

    def test_uncertain_submission_keeps_full_reservation(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            backend = self.plan(output, n=1)
            path = output / "budget.json"
            Ledger.create(path, 50, 10)
            args = SimpleNamespace(output=directory, submit=True, max_jobs=1, budget_file=str(path))
            with patch.object(hardware, "service") as connection, patch("qiskit_ibm_runtime.SamplerV2") as sampler:
                connection.return_value.backend.return_value = backend
                sampler.return_value.run.side_effect = TimeoutError("response lost")
                with self.assertRaises(TimeoutError):
                    hardware.submit(args)
                hardware.submit(args)
                self.assertEqual(sampler.return_value.run.call_count, 1)
            self.assertEqual(Ledger(path).summary()["pending_reserved_seconds"], 20)

    def test_four_arm_collection_retains_order_harm_and_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            self.plan(output, n=2)
            plan = read_json(output/"plan.json")
            for i, b in enumerate(plan["batches"]):
                b.update(state="submitted", job_id=f"j{i}")
            write_json(output/"plan.json", plan)
            class Result(list):
                metadata = {"test_only": True}
            # Saved order: random, mlirq, qiskit, qrisk.
            values = [{"1": 2, "0": 8}, {"1": 10}, {"1": 5, "0": 5}, {"1": 7, "0": 3}]
            pubs = Result([SimpleNamespace(join_data=lambda v=v: SimpleNamespace(get_counts=lambda: v), metadata={}) for v in values])
            good = SimpleNamespace(status=lambda: "DONE", result=lambda: pubs, metrics=lambda: {})
            bad = SimpleNamespace(status=lambda: "ERROR", metrics=lambda: {"usage": {"quantum_seconds": 3}})
            with patch.object(hardware, "service") as connection:
                connection.return_value.job.side_effect = lambda name: good if name == "j0" else bad
                hardware.collect(SimpleNamespace(output=directory))
            record = read_json(output/"jobs/batch-0.json")
            self.assertAlmostEqual(record["improvement_vs_qiskit"]["random"], -.3)
            self.assertAlmostEqual(record["improvement_vs_qiskit"]["qrisk"], .2)
            self.assertEqual(record["improvement_vs_qiskit"]["mlirq"], .5)
            summary = read_json(output/"hardware-summary.json")
            self.assertEqual(summary["planned_pairs"], 2)
            self.assertEqual(summary["states"]["failed"], 1)

    def test_selection_deduplicates_and_fails_without_matches(self):
        a = QuantumCircuit(1, 1); a.z(0); a.rz(.3, 0); a.measure(0, 0)
        b = QuantumCircuit(1, 1); b.x(0); b.measure(0, 0)
        pool = [Case("a", "test", a, 17, catalog()), Case("duplicate", "test", a.copy(), 29, catalog()),
                Case("b", "test", b, 17, catalog())]
        config = {"seeds": [17], "hardware_selection": {"matching": 1, "no_match": 1}}
        args = SimpleNamespace(backend="test_backend", input_dir=None, include_fixtures=False)
        with tempfile.TemporaryDirectory() as directory, patch.object(hardware, "cases", return_value=pool):
            selected = hardware.selected_cases(args, config, catalog(), None, Path(directory))
            self.assertEqual([c.name for c in selected], ["a", "b"])
            config["hardware_selection"]["matching"] = 2
            with self.assertRaisesRegex(ValueError, "Not enough independent"):
                hardware.selected_cases(args, config, catalog(), None, Path(directory))
            self.assertFalse((Path(directory)/"plan.json").exists())

    @unittest.skipUnless((ROOT / ".cache/qrisk-current/patterns.py").exists(), "fetch pinned QRisk first")
    def test_current_qrisk_adapter_preserves_phase_and_measurements(self):
        a = QuantumCircuit(1, 1, global_phase=.137)
        a.z(0); a.rz(.3, 0); a.measure(0, 0)
        b, report = qrisk_transform(a, catalog(), "test_backend", seed=17)
        self.assertEqual(equivalence(a, b)["status"], "passed")
        self.assertEqual(report["upstream_revision"], QRISK_REVISION)
        self.assertEqual(report["native_before"], [1])
        self.assertEqual(report["native_after"], [0])

    @unittest.skipUnless((ROOT / ".cache/qrisk-current/patterns.py").exists(), "fetch pinned QRisk first")
    def test_offline_four_arm_prepare_and_frozen_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = read_json(ROOT / "experiments/configs/smoke.json")
            config.update(families=["ghz"], widths=[2], depths=[1], seeds=[17], fixture_repetitions=[],
                          hardware_methods=["qiskit", "qrisk", "random", "mlirq"], repeats=1, shots=16)
            write_json(root/"config.json", config)
            args = SimpleNamespace(config=str(root/"config.json"), backend="ibm_fez", offline=True,
                                   catalog=str(ROOT/"patterns/qrisk-imported.json"), mlirq_opt=shutil.which("true"),
                                   output=str(root/"first"), window="w1", input_dir=None, include_fixtures=False,
                                   reuse_inputs_from=None)
            # Only the unchanged native compiler is mocked; actual SDKs, upstream
            # QRisk, random worker, QPY, Target checks and independent oracle run.
            def optimize(circuit, **kwargs):
                return SimpleNamespace(circuit=circuit.copy(), report={"before": {}, "after": {}})
            with patch.object(hardware, "optimize_compiled_circuit", side_effect=optimize):
                hardware.prepare(args)
                plan = read_json(root/"first/plan.json")
                self.assertEqual(set(plan["batches"][0]["order"]), {"qiskit", "qrisk", "random", "mlirq"})
                args.reuse_inputs_from = args.output
                args.output = str(root/"second"); args.window = "w2"
                hardware.prepare(args)
            second = read_json(root/"second/plan.json")
            self.assertEqual(plan["circuits"][0]["case"], second["circuits"][0]["case"])
            self.assertEqual(plan["circuits"][0]["files"]["qiskit"]["sha256"],
                             second["circuits"][0]["files"]["qiskit"]["sha256"])


if __name__ == "__main__":
    unittest.main()
