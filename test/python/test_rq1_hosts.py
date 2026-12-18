"""Parity checks for the RQ1 common subset; run from the repository root."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import qiskit
from qiskit import QuantumCircuit

from mlirq_qiskit.experiments.portable import workloads
from mlirq_qiskit.models import atom, ion
from mlirq_qiskit.pipeline import PipelineError

ROOT = Path(__file__).resolve().parents[2]
PINNED = qiskit.__version__ == "2.5.2"

if PINNED:
    from examples.rq1 import mlirq_host, qiskit_host, qiskit_recipe


def models():
    configs = ROOT / "examples/pipelines"
    for name, model, cls in (("ion", ion, ion.IonArchitecture),
                             ("atom", atom, atom.AtomArchitecture)):
        device = cls(**json.loads((configs / f"{name}-offline.json").read_text()))
        recipe = json.loads((configs / f"{name}.json").read_text())
        yield name, model, device, recipe


@unittest.skipUnless(PINNED, "RQ1 freezes the Qiskit 2.5.2 API and artifacts")
class ComparisonTests(unittest.TestCase):
    def test_qiskit_can_run_without_loading_mlirq_planner(self):
        code = """
import json, sys
from pathlib import Path
from examples.rq1 import qiskit_recipe
from mlirq_qiskit.models import ion
from mlirq_qiskit.experiments.portable import workloads
conf = Path("examples/pipelines")
device = ion.IonArchitecture(**json.loads((conf / "ion-offline.json").read_text()))
recipe = json.loads((conf / "ion.json").read_text())
assert qiskit_recipe.configured(device, recipe).run(next(workloads()))
assert 'mlirq_qiskit.pipeline.core' not in sys.modules
"""
        subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True)

    def test_saved_outputs_match_frozen_m4_and_oracle(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "study"
            subprocess.run([sys.executable, "examples/evaluate-extension-effort.py",
                            "--output", str(path)], cwd=ROOT, check=True)
            report = json.loads((path / "summary.json").read_text())
            for name in ("ion", "atom"):
                self.assertEqual(report["models"][name]["passed"], 24)
                self.assertTrue(report["models"][name]["m4_match"])

    def test_valid_stop_points(self):
        for name, model, device, recipe in models():
            circuit = next(workloads())
            first, second = (("ion.mapped", "ion.native") if name == "ion"
                             else ("atom.placed", "atom.schedule"))
            for level, ir in enumerate((first, second, recipe["output"]), 2):
                with self.subTest(ir=ir):
                    cfg = dict(recipe, output=ir, steps=recipe["steps"][:level])
                    a = qiskit_recipe.configured(device, cfg).run(circuit)
                    b = mlirq_host.configured(device, cfg).run(circuit).value
                    self.assertEqual(a, b)

    def test_reject_bad_compositions_before_execution(self):
        for name, model, device, recipe in models():
            steps = recipe["steps"]
            other = "atom" if name == "ion" else "ion"
            bad = [
                dict(architecture="wrong"),
                dict(version=True),
                dict(output=other + ".json"),
                dict(steps=steps[1:]),
                dict(steps=[steps[0], steps[2], steps[1], steps[3]]),
                dict(steps=steps[:-1] + [{"pass": other + ".emit"}]),
                dict(steps=steps[:-1] + [dict(steps[-1], options={"bogus": 1})]),
            ]
            for host in (mlirq_host, qiskit_recipe):
                for change in bad:
                    with self.subTest(name=name, host=host, change=change):
                        with self.assertRaises((PipelineError, ValueError)):
                            host.configured(device, dict(recipe, **change))

    def test_reject_invalid_inputs_and_corrupted_physical_results(self):
        invalid = QuantumCircuit(1)
        invalid.reset(0)
        for name, model, device, recipe in models():
            def plans():
                return (qiskit_host.fixed(device), qiskit_recipe.configured(device, recipe),
                        mlirq_host.configured(device, recipe))

            for plan in plans():
                for circuit in (invalid, QuantumCircuit(7)):
                    with self.assertRaises((PipelineError, ValueError)):
                        plan.run(circuit)

            stage = "lower" if name == "ion" else "schedule"
            original = getattr(model, stage)

            def corrupt(value, target):
                program, metrics = original(value, target)
                if name == "ion":
                    program["gates"][0]["phase_turns"] = 1.1
                else:
                    program["events"][1]["start_us"] = 0
                return program, metrics

            with patch.object(model, stage, corrupt), patch.object(model, "emit") as emit:
                for plan in plans():
                    with self.assertRaisesRegex((PipelineError, ValueError),
                                                "phase_turns|overlap"):
                        plan.run(next(workloads()))
                emit.assert_not_called()
