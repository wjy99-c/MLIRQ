"""Cross-architecture study: test dependency failures, readout and schedule boundaries."""
from copy import deepcopy
from dataclasses import replace
import io
import json
from pathlib import Path
import sys
import unittest

from qiskit import QuantumCircuit, qpy, transpile, __version__

from mlirq_qiskit.experiments.portable import check_equivalence, workloads
from mlirq_qiskit.models import ion
from mlirq_qiskit.pipeline import PipelineError

CONFIG = Path(__file__).resolve().parents[2] / "examples/pipelines"
PINNED = __version__ == "2.5.2"
if PINNED:
    sys.path.insert(0, str(CONFIG.parent))
    try:
        from rq2 import cross_mlirq, cross_qiskit, ion_load, sc_timing as sc
    finally:
        sys.path.pop(0)


@unittest.skipUnless(PINNED, "RQ2 fixes Qiskit at 2.5.2")
class CrossArchitectureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = json.loads((CONFIG / "ion-offline.json").read_text())
        cls.ions = ion_load.LoadProfile(**cfg, sensitive=(4, 0))
        profile = json.loads((CONFIG / "ibm-offline.json").read_text())
        cls.slice = sc.fez_slice(profile["devices"]["ibm_fez"]["target_sha256"])
        cls.hosts = (cross_mlirq, cross_qiskit)

    def recipe(self, device, ops):
        physical = device is self.slice
        entry = "sc.native" if physical else "portable.logical"
        prefix = ["sc.schedule"] if physical else ["portable.manifest", "ion.assign"]
        suffix = [] if physical else ["ion.lower", "ion.emit"]
        steps = [{"pass": op} if isinstance(op, str) else op for op in prefix + ops + suffix]
        return dict(version=1, architecture=device.name, input=entry, steps=steps,
                    output="sc.timed" if physical else "ion.json")

    def test_preflight(self):
        for device, read, rewrite, key, label in (
                (self.ions, "ion.load", "ion.balance", "max_zz", "ion.limit"),
                (self.slice, "sc.conflicts", "sc.separate", "max_overlaps", "sc.limit")):
            limit = {"pass": label, "options": {key: 1}}
            for host in self.hosts:
                for steps in ([limit], [read, rewrite, limit],
                              [read, dict(limit, options={key: True})],
                              [read, dict(limit, options={key: -1})],
                              ["sc.separate" if device is self.ions else "ion.balance"]):
                    with self.subTest(host=host, steps=steps):
                        with self.assertRaises((PipelineError, ValueError)):
                            host.configured(device, self.recipe(device, steps))

    def run_host(self, host, dev, ops, source):
        result = host.configured(dev, self.recipe(dev, ops)).run(source)
        return result.value if host is cross_mlirq else result

    def test_ion_refresh_and_readout(self):
        source = next(c for c in workloads() if c.name == "star-5")
        limit = {"pass": "ion.limit", "options": {"max_zz": 1}}
        for host in self.hosts:
            with self.assertRaises((PipelineError, ion_load.LoadLimit)):
                self.run_host(host, self.ions, ["ion.load", limit], source)
            steps = ["ion.load", "ion.balance", "ion.load", limit]
            raw = self.run_host(host, self.ions, steps, source)
            decoded, layout = ion.decode_ion(raw, self.ions, source)
            self.assertNotIn(layout[0], self.ions.sensitive)
            check_equivalence(source, decoded, layout, layout)

    def test_timing_boundaries_and_mutations(self):
        source = QuantumCircuit(6, 6)
        source.h(range(6))
        source.cz(0, 1)
        source.cz(2, 3)
        source.measure(range(6), range(6))
        mapped = transpile(source, target=self.slice.target, initial_layout=list(range(6)),
                           optimization_level=1, seed_transpiler=17)
        buf = io.BytesIO()
        qpy.dump(mapped, buf)
        raw = buf.getvalue()
        limit = {"pass": "sc.limit", "options": {"max_overlaps": 0}}
        for host in self.hosts:
            with self.assertRaises((PipelineError, sc.ConflictLimit)):
                self.run_host(host, self.slice, ["sc.conflicts", limit], raw)
            steps = ["sc.conflicts", "sc.separate", "sc.conflicts", limit]
            result = self.run_host(host, self.slice, steps, raw)
            self.assertEqual(result.payload, raw)
            self.assertEqual(self.run_host(host, self.slice, steps + ["sc.separate"], raw), result)
            a, b = [e for e in result.record["events"] if e["gate"] == "cz"]
            self.assertEqual(a["end"], b["start"])
            bad = deepcopy(result.record)
            bad["events"][a["id"]]["start"] = 0
            with self.assertRaises(ValueError):
                sc.verify(replace(result, record=bad), self.slice)
            with self.assertRaises(ValueError):
                sc.verify(result, replace(self.slice, conflicts=()))
