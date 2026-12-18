from dataclasses import replace
import json
from math import pi
from pathlib import Path
import unittest

import numpy as np
from qiskit import QuantumCircuit
from qiskit.quantum_info import Operator

from mlirq_qiskit.experiments.portable import check_equivalence, workloads
from mlirq_qiskit.pipeline import PipelineError, Registry, register_portable
from mlirq_qiskit.pipeline.ion import IonArchitecture, decode_ion, register_ion

CONFIG = Path(__file__).resolve().parents[2] / "examples/pipelines"


class IonTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((CONFIG / "ion.json").read_text())
        self.device = IonArchitecture(**json.loads((CONFIG / "ion-offline.json").read_text()))
        self.registry = Registry()
        register_portable(self.registry)
        register_ion(self.registry)
        self.registry.register_architecture(self.device)
        self.plan = self.registry.plan(self.config)
        self.bell = next(workloads())

    def test_full_workload_and_serial_resources(self):
        for source in workloads():
            with self.subTest(source.name):
                result = self.plan.run(source)
                decoded, layout = decode_ion(result.value, self.device, source)
                check_equivalence(source, decoded, layout, layout)
                self.assertNotIn(1, layout)
                metrics = result.report["steps"][2]["metrics"]
                ops = source.count_ops()
                self.assertEqual(metrics["zz"], ops.get("cx", 0) + ops.get("cz", 0))
                self.assertEqual(metrics["serial_depth"], len(json.loads(result.value)["gates"]))

    def test_exact_global_phase_and_inverse(self):
        device = IonArchitecture("two", "1", 2, (0, 1))
        self.registry.register_architecture(device)
        plan = self.registry.plan(dict(self.config, architecture="two"))
        for angle in (-1e-20, -3*pi, -pi/2, 0, pi, 2*pi, 21*pi + 0.15, 1e12):
            circuit = QuantumCircuit(2, global_phase=0.77)
            circuit.h(0)
            circuit.rz(angle, 0)
            circuit.x(1)
            circuit.cx(1, 0)
            circuit.cz(0, 1)
            for source in (circuit, circuit.inverse()):
                with self.subTest(angle=angle, phase=source.global_phase):
                    restored, _ = decode_ion(plan.run(source).value, device, source)
                    np.testing.assert_allclose(Operator(restored).data, Operator(source).data,
                                               rtol=0, atol=1e-8)

    def test_capacity_reserved_and_duplicate_ions(self):
        for ions in ((0, 0), (1, 7), (True, 2), ()):
            with self.assertRaises(ValueError):
                replace(self.device, ions=ions)
        with self.assertRaisesRegex(PipelineError, "Insufficient"):
            self.plan.run(QuantumCircuit(7))
        with self.assertRaisesRegex(PipelineError, "Missing or stale"):
            self.registry.plan(dict(self.config, steps=self.config["steps"][1:]))

    def test_bad_native_records(self):
        payload = self.plan.run(self.bell).value
        for path, change in [
            ("gpi", {"gate": "h"}), ("gpi", {"ions": [1]}),
            ("gpi", {"phase_turns": -0.1}), ("gpi", {"phase_turns": 1.0}),
            ("gpi", {"phase_turns": float("nan")}), ("gpi", {"phase_turns": True}),
            ("zz", {"ions": [0, 0]}), ("zz", {"angle_turns": pi/2}),
            ("zz", {"angle_turns": -0.01}), ("zz", {"source_id": 4}),
        ]:
            with self.subTest(path=path, change=change), self.assertRaises(ValueError):
                obj = json.loads(payload)
                next(g for g in obj["gates"] if g["gate"] == path).update(change)
                decode_ion(json.dumps(obj).encode(), self.device, self.bell)
        obj = json.loads(payload)
        g = obj["gates"][0]
        g["phase_rad"] = g.pop("phase_turns")
        with self.assertRaisesRegex(ValueError, "fields"):
            decode_ion(json.dumps(obj).encode(), self.device, self.bell)

    def test_binding_readout_and_schema(self):
        data = self.plan.run(self.bell).value
        with self.assertRaisesRegex(ValueError, "device"):
            decode_ion(data, replace(self.device, revision="other"), self.bell)
        with self.assertRaisesRegex(ValueError, "source"):
            decode_ion(data, self.device, QuantumCircuit(2, 2))
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            decode_ion(b'{"schema":"wrong",' + data[1:], self.device, self.bell)
        for changes in ({"schema": "v2"}, {"layout": [0, 0]}, {"layout": [4, 1]},
                        {"readout": []}, {"gates": []}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                decode_ion(json.dumps(dict(json.loads(data), **changes)).encode(),
                           self.device, self.bell)

    def test_legal_but_incorrect_rotation_fails_oracle(self):
        obj = json.loads(self.plan.run(self.bell).value)
        next(g for g in obj["gates"] if g["gate"] == "zz")["angle_turns"] = 0.1
        decoded, layout = decode_ion(json.dumps(obj).encode(), self.device, self.bell)
        with self.assertRaisesRegex(ValueError, "Oracle mismatch"):
            check_equivalence(self.bell, decoded, layout, layout)
