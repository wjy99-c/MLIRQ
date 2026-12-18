"""RQ2 parity and mutation checks; the host APIs are pinned to Qiskit 2.5.2."""
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import qiskit

from mlirq_qiskit.experiments.portable import workloads
from mlirq_qiskit.models import atom
from mlirq_qiskit.pipeline import PipelineError

ROOT = Path(__file__).resolve().parents[2]
PINNED = qiskit.__version__ == "2.5.2"
if PINNED:
    sys.path.insert(0, str(ROOT / "examples"))
    try:
        from rq2 import mlirq_host, motion, qiskit_recipe, qiskit_table
    finally:
        sys.path.pop(0)


@unittest.skipUnless(PINNED, "RQ2 fixes Qiskit at 2.5.2")
class EvolutionTests(unittest.TestCase):
    def setUp(self):
        config = ROOT / "examples/pipelines"
        self.device = atom.AtomArchitecture(**json.loads((config / "atom-offline.json").read_text()))
        self.base = json.loads((config / "atom.json").read_text())
        self.hosts = (mlirq_host, qiskit_recipe, qiskit_table)
        self.star = next(c for c in workloads() if c.name == "star-5")

    def recipe(self, *ops):
        steps = self.base["steps"][:-1] + [{"pass": "atom.track"}]
        steps += [{"pass": "atom." + name} if isinstance(name, str) else name for name in ops]
        return dict(self.base, steps=steps, output="atom.motion")

    def test_stale_or_missing_count(self):
        limit = {"pass": "atom.limit", "options": {"max_moves": 2}}
        for host in self.hosts:
            for stages in ((limit,), ("count", "reuse", limit),
                           ("count", dict(limit, options={"max_moves": True}))):
                with self.subTest(host=host, stages=stages):
                    with self.assertRaises((ValueError, PipelineError)):
                        host.configured(self.device, self.recipe(*stages))
            cfg = self.recipe("count", "reuse", "count", limit)
            result = host.configured(self.device, cfg).run(self.star)
            view = result.value if host is mlirq_host else result
            self.assertEqual(max(map(len, view.legs)), 2)
            with self.assertRaisesRegex(ValueError, "Stale"):
                motion.verify(replace(view, legs=()), self.device)

    def test_reuse_is_idempotent_and_does_not_cross_gates(self):
        for host in self.hosts:
            for c in (self.star, next(c for c in workloads() if c.name == "ghz-4")):
                views = []
                for n in range(3):
                    cfg = self.recipe(*(["reuse"] * n))
                    result = host.configured(self.device, cfg).run(c)
                    views.append(result.value if host is mlirq_host else result)
                self.assertEqual(views[1], views[2])
                if c.name == "ghz-4":
                    self.assertEqual(views[0], views[1])
                else:
                    self.assertNotEqual(views[0], views[1])

    def test_v3_offline_acceptance(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "out"
            subprocess.run([sys.executable, "examples/evaluate-evolution.py", "--output",
                            str(folder)], cwd=ROOT, check=True)
            summary = json.loads((folder / "summary.json").read_text())
            self.assertEqual(summary["budgets"]["passed"], 288)
            self.assertEqual(summary["saved"]["moves"], 28)
