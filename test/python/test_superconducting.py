from dataclasses import replace
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from qiskit import QuantumCircuit
from qiskit.circuit import Measure
from qiskit.circuit.library import HGate, CXGate
from qiskit.transpiler import Target

from mlirq_qiskit.experiments.portable import check_equivalence
from mlirq_qiskit.pipeline import (
    PACKAGE, PHYSICAL, PipelineError, QiskitArchitecture, Registry, register_portable,
    register_qiskit, register_superconducting, verify_bound, wire_map,
)


class SuperconductingTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[2] / "examples/pipelines/superconducting.json"
        self.config = json.loads(path.read_text())
        self.config["architecture"] = "test"
        self.registry = Registry()
        register_portable(self.registry)
        register_qiskit(self.registry)
        register_superconducting(self.registry)
        target = Target(num_qubits=3)
        target.add_instruction(HGate())
        target.add_instruction(Measure())
        target.add_instruction(CXGate(), {(2, 0): None})
        self.device = QiskitArchitecture("test", "a", target)
        self.registry.register_architecture(self.device)
        self.source = QuantumCircuit(2, 2)
        self.source.h(0)
        self.source.cx(0, 1)
        self.source.measure([0, 1], [1, 0])

    def test_nonidentity_layout_and_unknown_durations(self):
        self.config["steps"][2]["options"]["initial_layout"] = [2, 0]
        result = self.registry.plan(self.config).run(self.source)
        metrics = {s["pass"]: s["metrics"] for s in result.report["steps"]}
        profile = metrics["sc.profile"]
        self.assertEqual(profile["ordered_pairs"], [[2, 0]])
        self.assertEqual(profile["two_qubit_gates"], 1)
        self.assertTrue(profile["missing_durations"])
        self.assertIsNone(metrics["target.estimate"]["asap_seconds"])
        restored = result.value.circuit()
        layout = wire_map(restored)
        self.assertEqual(layout, profile["wire_map"])
        self.assertEqual(layout["initial"], [2, 0])
        check_equivalence(self.source, restored, layout["initial"], layout["final"])
        with self.assertRaisesRegex(PipelineError, "unmapped"):
            self.registry.plan(self.config).run(restored)

    def test_physical_entry_and_snapshot_mismatch(self):
        cfg = dict(self.config, input=PHYSICAL, output=PACKAGE, steps=self.config["steps"][3:])
        physical = QuantumCircuit(3)
        physical.cx(2, 0)
        with patch("mlirq_qiskit.pipeline.qiskit.transpile", side_effect=AssertionError):
            result = self.registry.plan(cfg).run(physical)
            self.assertEqual(result.value.circuit(), physical)
        bound = self.registry.plan(dict(cfg, output="qiskit.bound", steps=cfg["steps"][:2])).run(physical)
        with self.assertRaisesRegex(ValueError, "Stale"):
            verify_bound(bound.value, replace(self.device, revision="b"))
        physical.cx(0, 2)
        with self.assertRaisesRegex(PipelineError, "rejects"):
            self.registry.plan(cfg).run(physical)

    def test_reserved_capacity_is_checked_before_mapping(self):
        device = replace(self.device, name="small", reserved=frozenset({0, 1}))
        self.registry.register_architecture(device)
        with self.assertRaisesRegex(PipelineError, "Insufficient"):
            self.registry.plan(dict(self.config, architecture="small")).run(self.source)
