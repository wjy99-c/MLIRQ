import unittest
from dataclasses import dataclass
from math import pi

from qiskit import QuantumCircuit
from qiskit.circuit import Gate, Parameter

from mlirq_qiskit.experiments.portable import check_equivalence, workloads
from mlirq_qiskit.pipeline import (
    PORTABLE, Change, PassSpec, PipelineError, Registry, register_portable, source_record,
)


@dataclass(frozen=True)
class Device:
    name: str
    capabilities: frozenset
    revision: str = "1"

    def describe(self):
        return {"name": self.name, "revision": self.revision}


class PortableTests(unittest.TestCase):
    def setUp(self):
        self.registry = Registry()
        register_portable(self.registry)
        self.cfg = dict(version=1, input=PORTABLE, output=PORTABLE, architecture="a",
                        steps=[{"pass": "portable.manifest"}])
        for name in ("a", "b"):
            self.registry.register_architecture(Device(name, frozenset({name})))

    def test_manifest_is_shared_without_a_target(self):
        inputs = list(workloads())
        self.assertEqual(len(inputs), 24)
        seen = set()
        for circuit in inputs:
            results = [self.registry.plan(dict(self.cfg, architecture=name)).run(circuit)
                       for name in ("a", "b")]
            a, b = [result.analyses["portable.manifest"] for result in results]
            self.assertEqual(a, b)
            seen.add(a["source_sha256"])
            rows = a["source"]["instructions"]
            self.assertEqual([row["id"] for row in rows], list(range(len(circuit.data))))
            self.assertEqual(rows[-1]["clbits"], [0])
        self.assertEqual(len(seen), 24)
        qc = inputs[0]
        before = source_record(qc)
        qc.global_phase = pi / 3
        self.assertNotEqual(before, source_record(qc))

    def test_nonportable(self):
        def fake(q):
            q.append(Gate("h", 1, []), [0])

        cases = [fake, lambda q: q.rz(Parameter("x"), 0), lambda q: q.rz(float("nan"), 0),
                 lambda q: q.delay(1, 0), lambda q: q.reset(0), lambda q: q.barrier(),
                 lambda q: (q.measure(0, 0), q.h(1)),
                 lambda q: (q.measure(0, 0), q.measure(1, 0)),
                 lambda q: (q.measure(0, 0), q.measure(0, 1))]
        for inject in cases:
            q = QuantumCircuit(2, 2)
            inject(q)
            with self.subTest(q=q.name), self.assertRaises(PipelineError):
                self.registry.plan(self.cfg).run(q)

    def test_dependencies_are_invalidated_and_capabilities_are_checked(self):
        self.registry.register_pass(PassSpec("copy", PORTABLE, PORTABLE,
                                              lambda q, ctx: Change(q)))
        self.registry.register_pass(PassSpec("analyze", PORTABLE, None, lambda q, ctx: {},
                                              requires=("portable.manifest",), capabilities=("b",)))
        self.cfg["steps"].append({"pass": "analyze"})
        with self.assertRaisesRegex(PipelineError, "capabilities"):
            self.registry.plan(self.cfg)
        self.cfg["architecture"] = "b"
        self.registry.plan(self.cfg)
        self.cfg["steps"].insert(1, {"pass": "copy"})
        with self.assertRaisesRegex(PipelineError, "stale"):
            self.registry.plan(self.cfg)

    def test_oracle_catches_phase_readout_and_leakage(self):
        q = QuantumCircuit(1, 1)
        q.h(0)
        q.measure(0, 0)
        physical = QuantumCircuit(3, 1, global_phase=pi / 2)
        physical.h(2)
        physical.swap(2, 0)
        passed = physical.copy()
        passed.measure(0, 0)
        self.assertLess(check_equivalence(q, passed, [2], [0])["max_error"], 1e-8)
        for op, pos in (("z", 0), ("x", 1), ("x", 2)):
            bad = physical.copy()
            getattr(bad, op)(pos)
            bad.measure(0, 0)
            with self.assertRaisesRegex(ValueError, "mismatch"):
                check_equivalence(q, bad, [2], [0])
        physical.measure(1, 0)
        with self.assertRaisesRegex(ValueError, "Readout"):
            check_equivalence(q, physical, [2], [0])
