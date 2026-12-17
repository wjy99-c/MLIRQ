from dataclasses import replace
import json
from pathlib import Path
import unittest

from qiskit import QuantumCircuit

from mlirq_qiskit.experiments.portable import check_equivalence, workloads
from mlirq_qiskit.pipeline import Registry, PipelineError, register_portable
from mlirq_qiskit.pipeline.atom import AtomArchitecture, decode_atom, register_atom, replay

CONFIG = Path(__file__).resolve().parents[2] / "examples/pipelines"


class AtomTests(unittest.TestCase):
    def setUp(self):
        self.cfg = json.loads((CONFIG / "atom.json").read_text())
        self.device = AtomArchitecture(**json.loads((CONFIG / "atom-offline.json").read_text()))
        self.plan = self.prepare(self.device)
        self.source = QuantumCircuit(3, 3)
        self.source.cz(0, 1)
        self.source.measure([0, 1, 2], [2, 1, 0])
        self.program = json.loads(self.plan.run(self.source).value)

    def prepare(self, device):
        registry = Registry()
        register_portable(registry)
        register_atom(registry)
        registry.register_architecture(device)
        return registry.plan(self.cfg)

    def test_suite_and_motion(self):
        for source in workloads():
            with self.subTest(source.name):
                result = self.plan.run(source)
                decoded, metrics = decode_atom(result.value, self.device, source)
                ids = list(range(source.num_qubits))
                check_equivalence(source, decoded, ids, ids)
                self.assertEqual(metrics["final_sites"], ids)
                gates = source.count_ops()
                self.assertEqual(metrics["moves"], 4 * (gates.get("cx", 0) + gates.get("cz", 0)))
                self.assertGreater(metrics["distance_um"], 0)
                self.assertGreater(metrics["finish_us"], metrics["distance_um"]/self.device.speed_um_us)

    def test_invalid_device_and_capacity(self):
        for kwargs in (dict(speed_um_us=0), dict(radius_um=float("inf")),
                       dict(storage=[[1, 1], [1, 1]]), dict(min_spacing_um=-1)):
            with self.assertRaises(ValueError):
                replace(self.device, **kwargs)
        with self.assertRaisesRegex(PipelineError, "Insufficient storage"):
            self.plan.run(QuantumCircuit(7))
        with self.assertRaisesRegex(ValueError, "device mismatch"):
            replay(self.program, replace(self.device, revision="next"))

    def test_collision_between_endpoints(self):
        # The destination is empty, but a spectator is in the middle of the segment.
        dev = replace(self.device, storage=[[0, 0], [0, 4], [5, 0]],
                      interaction=[[10, 0], [12, 0]])
        program = dict(self.program, device=dev.describe())
        program["events"][0].update(to=3, end_us=20)
        with self.assertRaisesRegex(ValueError, "path collision"):
            replay(program, dev)
        with self.assertRaisesRegex(PipelineError, "No safe serial"):
            self.prepare(dev).run(self.source)

    def test_search_skips_infeasible_pair(self):
        dev = replace(self.device, interaction=[[-15, 15], [15, 15], [-1, 20], [1, 20]])
        result = self.prepare(dev).run(self.source)
        cz = next(e for e in json.loads(result.value)["events"] if e["gate"] == "cz")
        self.assertEqual(set(cz["sites"]), {8, 9})

    def test_bad_events(self):
        for i, changes, reason in [
            (0, {"to": 1}, "Occupied"), (0, {"to": -1}, "Occupied"),
            (0, {"to": 999}, "Occupied"), (0, {"atoms": [True]}, "identity"),
            (1, {"start_us": 0}, "overlap"), (0, {"end_us": 0.1}, "duration"),
            (2, {"atoms": [0, 0]}, "identity"), (2, {"sites": [0, 1]}, "site"),
            (3, {"end_us": float("inf")}, "time"), (4, {"source_id": 99}, "source"),
            (6, {"clbit": 2}, "readout"), (7, {"gate": "cx"}, "Unknown"),
        ]:
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, reason):
                obj = json.loads(json.dumps(self.program))
                obj["events"][i].update(changes)
                replay(obj, self.device)

    def test_final_occupancy_and_readout(self):
        with self.assertRaisesRegex(ValueError, "returned"):
            replay(dict(self.program, events=self.program["events"][:3]), self.device)
        rows = self.program["events"]
        rows[-1]["clbit"], rows[-2]["clbit"] = rows[-2]["clbit"], rows[-1]["clbit"]
        with self.assertRaisesRegex(ValueError, "mapping"):
            decode_atom(json.dumps(self.program).encode(), self.device, self.source)

    def test_range_spectators_and_zone(self):
        for radius in (1.5, 18.0):
            dev = replace(self.device, radius_um=radius)
            with self.assertRaisesRegex(ValueError, "spectator"):
                replay(dict(self.program, device=dev.describe()), dev)
        cz = dict(self.program["events"][2], start_us=0, end_us=2, sites=[0, 1])
        with self.assertRaisesRegex(ValueError, "zone"):
            replay(dict(self.program, events=[cz]), self.device)
