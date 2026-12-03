import os
from pathlib import Path
import tempfile
import unittest
from qiskit_ibm_runtime.fake_provider import FakeFez, FakeMarrakesh
from mlirq_qiskit import NativeCompiler, optimize_compiled_circuit, validate_target_instructions
from mlirq_qiskit.matching import count_patterns
from mlirq_qiskit.experiments.common import ROOT, equivalence, read_json, save_circuit
from mlirq_qiskit.experiments.pattern_benchmarks import constructed, logical, fingerprint
from mlirq_qiskit.experiments.workloads import cases


class PatternBenchmarkTests(unittest.TestCase):
    def test_positive_control_equivalence_and_import_labels(self):
        catalog = read_json(ROOT / "patterns/qrisk-imported.json")
        compiler_path = os.environ.get("MLIRQ_OPT", str(ROOT / "build/bin/mlirq-opt"))
        compiler = NativeCompiler(compiler_path) if Path(compiler_path).is_file() else None
        fingerprints = set()
        for name, backend in (("ibm_fez", FakeFez()), ("ibm_marrakesh", FakeMarrakesh())):
            pattern = next(p for p in catalog["patterns"] if p["backend"] == name)
            for repetitions in (1, 2, 4):
                positive = constructed(backend, pattern, 1000+repetitions, repetitions)
                control = constructed(backend, pattern, 1000+repetitions, repetitions, control=True)
                self.assertEqual(equivalence(positive, control)["status"], "passed")
                self.assertGreaterEqual(sum(count_patterns(positive, catalog, name).values()), repetitions)
                self.assertEqual(sum(count_patterns(control, catalog, name).values()), 0)
                validate_target_instructions(positive, backend.target)
                validate_target_instructions(control, backend.target)
                fingerprints.add(fingerprint(positive))
                if compiler:
                    result = optimize_compiled_circuit(positive, backend_name=name, target=backend.target,
                                                      patterns=catalog, compiler=compiler)
                    self.assertEqual(equivalence(positive, result.circuit)["status"], "passed")
                    self.assertEqual(sum(count_patterns(result.circuit, catalog, name).values()), 0)
                with tempfile.TemporaryDirectory() as folder:
                    save_circuit(Path(folder)/"input.qpy", positive)
                    imported = list(cases({"seeds": [17], "fixture_repetitions": []}, catalog,
                                          backend, input_dir=folder))
                    self.assertEqual(imported[0].group, "constructed_fixture")
        self.assertEqual(len(fingerprints), 6)

    def test_logical_generation_is_reproducible(self):
        for family in ("grover", "iqft", "clifford_t"):
            for seed in (7, 63):
                self.assertEqual(logical(family, seed), logical(family, seed))


if __name__ == "__main__":
    unittest.main()
