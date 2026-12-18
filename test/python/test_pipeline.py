import json
import os
from dataclasses import replace
from pathlib import Path
import unittest
from unittest.mock import patch

from qiskit import QuantumCircuit
from qiskit.circuit import Measure
from qiskit.circuit.library import XGate, HGate, SXGate, RZGate, CZGate, CXGate
from qiskit.circuit import Parameter
from qiskit.transpiler import Target, InstructionProperties

from mlirq_qiskit.pipeline import (
    BOUND, PACKAGE, PHYSICAL, Change, IRSpec, PassSpec, PipelineError, QiskitArchitecture,
    Registry, register_qiskit, register_qrisk,
)

ROOT = Path(__file__).resolve().parents[2]


def device(reserved=frozenset()):
    target = Target(num_qubits=2)
    for op in (XGate(), HGate(), Measure()):
        target.add_instruction(op, {(i,): InstructionProperties(duration=1e-7) for i in range(2)})
    target.add_instruction(CXGate(), {(0, 1): InstructionProperties(duration=4e-7)})
    return QiskitArchitecture("test", "snapshot-1", target, reserved)


def recipe(*steps, source=PHYSICAL, out=PHYSICAL):
    return {"version": 1, "architecture": "test", "input": source, "output": out,
            "steps": [{"pass": p} if isinstance(p, str) else p for p in steps]}


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.registry = Registry()
        register_qiskit(self.registry)
        self.registry.register_architecture(device())
        self.qc = QuantumCircuit(2, 2)
        self.qc.h(0)
        self.qc.cx(0, 1)
        self.qc.measure(range(2), range(2))

    def test_preflight_is_strict_and_never_runs_prefix(self):
        calls = []
        self.registry.register_pass(PassSpec("custom", PHYSICAL, None, lambda q, ctx: calls.append(q)))
        self.registry.register_pass(PassSpec("pulse", PHYSICAL, None, lambda q, ctx: {},
                                             capabilities=("timing.pulse",)))
        for bad in ["missing", "pulse", "target.estimate", "qiskit.map",
                    {"pass": "target.bind", "options": {"unexpected": True}}]:
            with self.subTest(bad=bad), self.assertRaises(PipelineError):
                self.registry.plan(recipe("custom", bad))
        with self.assertRaisesRegex(PipelineError, "Duplicate"):
            self.registry.plan('{"version":1,"version":2}')
        with self.assertRaises(PipelineError):
            self.registry.plan(recipe("custom", out=BOUND))
        self.assertEqual(calls, [])

    def test_custom_ir_and_missing_or_stale_analysis(self):
        def check(data, arch):
            if not isinstance(data, tuple) or max(data) >= arch.target.num_qubits:
                raise ValueError("Incorrect resource set")

        reg = self.registry
        reg.register_ir(IRSpec("demo.wires", 1, check))
        reg.register_pass(PassSpec("demo.take", PHYSICAL, "demo.wires",
                                   lambda q, ctx: Change(tuple(ctx.analyses["physical.resources"]["active"])),
                                   requires=("physical.resources",)))
        reg.register_pass(PassSpec("demo.copy", PHYSICAL, PHYSICAL, lambda q, ctx: Change(q)))
        analysis = "physical.resources"
        for steps in [("demo.take",), (analysis, "demo.copy", "demo.take")]:
            with self.assertRaisesRegex(PipelineError, "stale"):
                reg.plan(recipe(*steps, out="demo.wires"))
        result = reg.plan(recipe(analysis, "demo.copy", analysis, "demo.take",
                                 out="demo.wires")).run(self.qc)
        self.assertEqual(result.value, (0, 1))
        self.assertEqual(result.analyses, {})
        with self.assertRaises(ValueError):
            reg.register_ir(IRSpec("demo.wires", 1, check))
        with self.assertRaises(ValueError):
            reg.register_pass(PassSpec("skip", PHYSICAL, PACKAGE, lambda q, ctx: Change(q)))
        reg.register_pass(PassSpec("broken", PHYSICAL, "demo.wires", lambda q, ctx: Change((3,))))
        with self.assertRaisesRegex(PipelineError, "Incorrect resource set"):
            reg.plan(recipe("broken", out="demo.wires")).run(self.qc)

    def test_analysis_isolation_and_rollback(self):
        def meddle(q, ctx):
            q.x(0)
            return {"seen": len(q.data)}

        def illegal(q, ctx):
            q.data[0], q.data[1] = q.data[1], q.data[0]
            return Change(q)

        self.registry.register_pass(PassSpec("observe", PHYSICAL, None, meddle))
        self.registry.register_pass(PassSpec("swap", PHYSICAL, PHYSICAL, illegal))
        self.assertEqual(self.registry.plan(recipe("observe")).run(self.qc).value, self.qc)
        with self.assertRaisesRegex(PipelineError, "Illegal crossing"):
            self.registry.plan(recipe("observe", "swap")).run(self.qc)
        self.assertEqual(self.qc.data[0].operation.name, "h")

    def test_device_direction_and_reservations(self):
        q = QuantumCircuit(2)
        q.cx(1, 0)
        with self.assertRaisesRegex(PipelineError, "Target rejects"):
            self.registry.plan(recipe("physical.resources")).run(q)
        reg = Registry()
        register_qiskit(reg)
        reg.register_architecture(device(frozenset({1})))
        plan = reg.plan(recipe("physical.resources"))
        with self.assertRaisesRegex(PipelineError, "reserved"):
            plan.run(self.qc)
        idle = QuantumCircuit(2)
        idle.x(0)
        self.assertEqual(plan.run(idle).analyses["physical.resources"]["active"], [0])


    def test_physical_entry_skips_mapping_and_packages_checked_output(self):
        config = recipe("target.bind", "target.estimate", "qiskit.package", out=PACKAGE)
        with patch("mlirq_qiskit.pipeline.qiskit.transpile", side_effect=AssertionError):
            result = self.registry.plan(json.dumps(config)).run(self.qc)
        self.assertEqual(result.value.circuit(), self.qc)
        self.assertAlmostEqual(result.report["steps"][1]["metrics"]["asap_seconds"], 6e-7, places=13)
        json.dumps(result.report, allow_nan=False)
        with self.assertRaisesRegex(ValueError, "digest"):
            replace(result.value, payload=b"broken").circuit()

    @unittest.skipUnless(os.environ.get("MLIRQ_OPT"), "Set MLIRQ_OPT for the native pass")
    def test_qrisk_extension_uses_real_backend_and_physical_qubits(self):
        target = Target(num_qubits=5)
        for gate in (SXGate(), RZGate(Parameter("theta"))):
            target.add_instruction(gate)
        target.add_instruction(CZGate(), {(3, 4): None})
        self.registry.register_architecture(QiskitArchitecture("ibm_fez", "test", target))
        register_qrisk(self.registry, ROOT / "patterns/qrisk-imported.json")
        plan = self.registry.plan((ROOT / "examples/pipelines/qrisk.json").read_text())
        q = QuantumCircuit(5)
        q.sx(3)
        q.cz(3, 4)
        q.rz(-3.141593, 3)
        q.sx(4)
        result = plan.run(q)
        report = result.report["steps"][1]["metrics"]
        self.assertEqual(sum(report["before"].values()), 1)
        self.assertEqual(sum(report["after"].values()), 0)
        self.assertEqual(q.data[1].operation.name, "cz")
        self.assertEqual(result.value.data[1].operation.name, "rz")

