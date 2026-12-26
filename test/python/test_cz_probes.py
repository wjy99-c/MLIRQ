"""No IBM connection. A mocked job goes through the real disk and scheduling path."""
from datetime import timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from qiskit import QuantumCircuit
from qiskit_ibm_runtime.fake_provider import FakeFez, FakeKingston, FakeMarrakesh

from mlirq_qiskit.experiments import cz_cloud as cloud
from mlirq_qiskit.experiments.budget import Ledger
from mlirq_qiskit.experiments.common import ROOT, read_json, write_json
from mlirq_qiskit.experiments.cz_probes import ARMS, SHOTS, mirror, verify
from mlirq_qiskit.experiments.cz_profiles import choose, contrasts, measured_architecture
from mlirq_qiskit.pipeline import PHYSICAL, Registry, register_qiskit
from mlirq_qiskit.pipeline.crosstalk import TIMED, register_crosstalk


class TestProbes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.device = FakeKingston()
        cls.name = "ibm_kingston"
        cls.target = cls.device.target

    def test_unequal_durations_and_incorrect_arm(self):
        target = FakeMarrakesh().target
        checks = []
        for arm in ARMS:
            q, expected = mirror(target, "path", 2026, arm)
            checks.append(verify(q, target, "path", arm, expected))
        self.assertEqual([r["overlap_dt"] for r in checks], [136, 136, 0, 0])
        self.assertEqual(len({(r["finish_dt"], r["trace"]) for r in checks}), 1)
        with self.assertRaisesRegex(ValueError, "exposure"):
            verify(q, target, "path", "EE", expected)

    @patch.dict(os.environ, IBM_QUANTUM_CRN="mock-instance")
    @patch.object(cloud, "SamplerV2")
    @patch.object(cloud, "connect")
    @patch("mlirq_qiskit.experiments.cloud.GitState")
    def test_preflight_both_devices_keeps_existing_ledger_read_only(self, state, connect, sampler):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = state.return_value.root = Path(tmp.name)
        campaign = root / "campaign"
        config = read_json(ROOT / "experiments/configs/cloud-campaign.json")
        ledger = Ledger.create(campaign / "budget.json")
        manifest = dict(budget_id=config["budget_id"], campaign_id=config["campaign_id"],
                        backends=["ibm_fez", "ibm_marrakesh"])
        ledger.data["budget_id"] = manifest["budget_id"]
        ledger.save()
        write_json(campaign / "campaign.json", manifest)
        before = ledger.path.read_bytes()
        service = connect.return_value
        service.active_instance.return_value = "mock-instance"
        service.usage.return_value = {"usage_remaining_seconds": 5000}
        devices = {}
        for name, fake in (("ibm_fez", FakeFez()), ("ibm_kingston", self.device)):
            b = devices[name] = Mock()
            b.name, b.target = name, fake.target
            b.configuration.return_value = fake.configuration()
        service.backend.side_effect = devices.__getitem__
        cli = ["cz_cloud", "preflight", "--state", str(root)]
        report = root / "summary"
        with patch("sys.argv", cli), patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(report)), \
                patch("builtins.print") as printer:
            cloud.main()
        reports = [json.loads(row.args[0]) for row in printer.call_args_list]
        self.assertEqual([r["backend"] for r in reports], list(devices))
        for r in reports:
            self.assertFalse(r["hardware_submitted"])
            self.assertEqual(r["circuits"], 144)
            self.assertIn(r["backend"], report.read_text())
            self.assertEqual(len(r["errors"]["cz"]), 4)
        self.assertEqual(ledger.path.read_bytes(), before)
        self.assertFalse((campaign / cloud.DIRECTORY).exists())
        with self.assertRaises(cloud.Halt):
            cloud.new_job(service, state.return_value, ledger, root,
                          "ibm_marrakesh", "screen", submit=True)
        # The four individual edges may all still exist even if the
        # formerly distant control has become adjacent.
        altered = Mock()
        altered.build_coupling_map.return_value.distance.return_value = 1
        devices["ibm_kingston"].target = altered
        with self.assertRaisesRegex(cloud.Halt, "topology"):
            cloud.new_job(service, state.return_value, ledger, root,
                          "ibm_kingston", "screen", submit=True)
        state.return_value.checkpoint.assert_not_called()
        sampler.assert_not_called()

    def test_control_and_replication_veto(self):
        def stage(path, branch, far):
            return {k: {"passes": v} for k, v in
                    zip(("path", "branch", "distant"), (path, branch, far))}
        first = stage(True, False, False)
        self.assertFalse(choose(first, stage(False, True, False))[0])
        self.assertFalse(choose(first, stage(True, True, True))[0])

    @patch.dict(os.environ, IBM_QUANTUM_CRN="mock-instance")
    def test_guard_cancels_on_unknown_or_low_balance(self):
        service, job = Mock(), Mock()
        job.status.return_value = "RUNNING"
        service.active_instance.return_value = "mock-instance"
        for balance in (None, 3180, float("nan")):
            service.usage.return_value = {"usage_remaining_seconds": balance}
            with self.assertRaises((ValueError, cloud.Halt)):
                cloud.monitor(service, job)
        self.assertEqual(job.cancel.call_count, 3)

    @patch.dict(os.environ, IBM_QUANTUM_CRN="mock-instance")
    @patch.object(cloud, "SamplerV2")
    def test_durable_job_recovery_and_profile_use(self, sampler):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        ledger = Ledger.create(root / "budget.json")
        store, service = Mock(), Mock()
        service.active_instance.return_value = "mock-instance"
        service.usage.return_value = {"usage_remaining_seconds": 5000}
        backend = service.backend.return_value
        backend.name, backend.target = self.name, self.target
        backend.configuration.return_value = self.device.configuration()
        jobs = {}
        service.job.side_effect = jobs.__getitem__

        def submit(circuits, shots):
            # Verify durable reservation before imitating an accepted job.
            fresh = Ledger(ledger.path)
            self.assertEqual(fresh.summary()["pending_reserved_seconds"], 60)
            store.checkpoint.assert_called()
            job = Mock()
            job.tags = sampler.call_args.kwargs["options"]["environment"]["job_tags"]
            self.assertIn(job.tags[0] + ":0", fresh.data["jobs"])
            job.backend.return_value = backend
            job.job_id.return_value = str(len(jobs) + 1)
            jobs[job.job_id()] = job
            job.status.return_value = "DONE"
            job.metrics.return_value = {"usage": {"quantum_seconds": 18}}
            stage = "screen" if len(jobs) == 1 else "confirm"
            plan = read_json(root / self.name / stage / "plan.json")
            pubs = []
            for row in plan["rows"]:
                bad = row["pair"] == "path" and row["arm"] in ("EE", "LL")
                exp = row["expected"]
                pub = Mock()
                pub.join_data.return_value.get_counts.return_value = {
                    exp: shots - (24 if bad else 0), f"{int(exp, 2)^1:04b}": 24 if bad else 0}
                pubs.append(pub)
            job.result.return_value = pubs
            if stage == "screen":
                service.jobs.return_value = [job]
                raise TimeoutError("accepted but disconnected")
            return job

        sampler.return_value.run.side_effect = submit
        args = service, store, ledger, root, self.name
        with self.assertRaises(TimeoutError):
            cloud.new_job(*args, "screen", submit=True)
        with self.assertRaises(cloud.Halt):
            cloud.new_job(*args, "screen", submit=True)
        with patch("builtins.print"):
            cloud.collect(*args, "screen")
        self.assertEqual(ledger.summary()["actual_seconds"], 18)
        with self.assertRaisesRegex(cloud.Halt, "24 hours"):
            cloud.new_job(*args, "confirm", submit=True)
        with self.assertRaisesRegex(ValueError, "No confirmed"):
            measured_architecture(root, self.name, self.target)
        later = cloud.now() + timedelta(hours=25)
        with patch.object(cloud, "now", return_value=later), patch("builtins.print"):
            cloud.new_job(*args, "confirm", submit=True)
        self.assertEqual(sampler.return_value.run.call_count, 2)
        dev = measured_architecture(root, self.name, self.target)
        self.assertEqual(dev.conflicts, (((1, 2), (3, 4)),))
        reg = Registry()
        register_qiskit(reg)
        register_crosstalk(reg)
        reg.register_architecture(dev)
        recipe = dict(version=1, architecture=self.name, input=PHYSICAL, output=TIMED,
                      steps=[{"pass": "target.bind"},
                             {"pass": "sc.schedule", "options": {"policy": "avoid"}}])
        circuit = QuantumCircuit(self.target.num_qubits)
        circuit.cz(1, 2)
        circuit.cz(3, 4)
        circuit.cz(8, 9)
        self.assertEqual(reg.plan(recipe).run(circuit).value.starts, (0, 17, 0))
        folder = root / self.name / "confirm"
        data = read_json(folder / "counts.json")
        data["counts"][0] = {"0000": SHOTS - 1}
        with self.assertRaisesRegex(ValueError, "shot total"):
            contrasts(read_json(folder / "plan.json"), data)
        path = next((folder / "circuits").glob("*.qpy"))
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "digest"):
            measured_architecture(root, self.name, self.target)


if __name__ == "__main__":
    unittest.main()
