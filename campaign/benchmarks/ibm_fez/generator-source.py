"""Reproducible catalog-conditioned search and explicitly constructed benchmarks.

This generator never submits jobs. Matching a historical catalog does not
establish that its patterns are harmful on today's hardware.
"""
import argparse
import importlib.metadata
import math
from pathlib import Path
import random
import subprocess
import sys

from qiskit import QuantumCircuit, transpile, qasm3
from qiskit.quantum_info import Operator
import numpy as np
from mlirq_qiskit import NativeCompiler, optimize_compiled_circuit, validate_target_instructions
from mlirq_qiskit.matching import count_patterns
from .common import ROOT, digest, equivalence, save_circuit, snapshot_backend, read_json, write_json


def logical(family, seed):
    width = 3 + seed % 3
    qc = QuantumCircuit(width, width, name=f"{family}-s{seed}")
    rng = random.Random(seed)
    if family == "grover":
        qc.h(range(width))
        for _ in range(1 + seed % 3):
            zeros = [q for q in range(width) if not (seed >> q) & 1]
            for q in zeros:
                qc.x(q)
            qc.h(width-1); qc.mcx(list(range(width-1)), width-1); qc.h(width-1)
            for q in zeros:
                qc.x(q)
            qc.h(range(width)); qc.x(range(width))
            qc.h(width-1); qc.mcx(list(range(width-1)), width-1); qc.h(width-1)
            qc.x(range(width)); qc.h(range(width))
    elif family == "iqft":
        for q in range(width):
            qc.ry(rng.random(), q)
        for q in reversed(range(width)):
            for j in reversed(range(q+1, width)):
                qc.cp(-math.pi / 2**(j-q), j, q)
            qc.h(q)
    elif family == "clifford_t":
        for _ in range(8*width):
            q, gate = rng.randrange(width), rng.randrange(7)
            if gate < 4:
                getattr(qc, ("h", "s", "t", "tdg")[gate])(q)
            elif gate == 4:
                qc.rz(rng.choice([-math.pi, -math.pi/2, math.pi/8]), q)
            else:
                qc.cx(q, (q+1) % width)
    else:
        raise ValueError(family)
    qc.measure(range(width), range(width))
    return qc


def fingerprint(circuit):
    return digest([circuit.num_qubits, circuit.num_clbits, str(circuit.global_phase), [
        [i.operation.name, [str(p) for p in i.operation.params],
         [circuit.find_bit(q).index for q in i.qubits],
         [circuit.find_bit(c).index for c in i.clbits]] for i in circuit.data]])


def block(seed, width):
    rng = random.Random(seed)
    qc = QuantumCircuit(width, width)
    for q in range(width):
        qc.ry(rng.uniform(-math.pi, math.pi), q)
        qc.rz(rng.uniform(-math.pi, math.pi), q)
    for q in range(width-1):
        qc.cz(q, q+1)
    return qc


def constructed(backend, pattern, seed, repetitions, *, control=False):
    """Native pattern between Qiskit-compiled contexts; NOT natural transpiler output."""
    scope = sorted({q for g in pattern["gates"] for q in g["qubits"]})
    prefix = transpile(block(seed, len(scope)), backend=backend, initial_layout=scope,
                       optimization_level=3, seed_transpiler=seed)
    suffix = transpile(block(seed+10000, len(scope)), backend=backend, initial_layout=scope,
                       optimization_level=3, seed_transpiler=seed)
    circuit = prefix.copy()
    circuit.name = f"constructed-s{seed}-r{repetitions}"
    gates = list(pattern["gates"])
    if control:
        # Find a phase-sensitive, equivalent adjacent reorder of the motif.
        for k in range(len(gates)-1):
            first, second = gates[k:k+2]
            wires = sorted(set(first["qubits"] + second["qubits"]))
            pair, reverse = QuantumCircuit(len(wires)), QuantumCircuit(len(wires))
            for target, order in ((pair, (first, second)), (reverse, (second, first))):
                for g in order:
                    getattr(target, g["gate"])(*(([g["angle"]] if "angle" in g else []) +
                                                 [wires.index(q) for q in g["qubits"]]))
            if np.max(np.abs(Operator(pair).data - Operator(reverse).data)) < 1e-12:
                proposed = gates.copy()
                proposed[k:k+2] = [second, first]
                if proposed != gates:
                    gates = proposed
                    break
        else:
            raise ValueError("No equivalent control reorder for this pattern")
    for _ in range(repetitions):
        for g in gates:
            getattr(circuit, g["gate"])(*(([g["angle"]] if "angle" in g else []) + g["qubits"]))
    circuit.compose(suffix, inplace=True)
    circuit.measure(scope, range(len(scope)))
    circuit.metadata = {"mlirq_benchmark": {"group": "constructed_fixture", "seed": seed,
                        "pattern_id": pattern["id"], "repetitions": repetitions,
                        "construction": "Compiled contexts surrounding an explicitly inserted native motif"}}
    return circuit


def generate(args):
    from qiskit_ibm_runtime.fake_provider import FakeFez, FakeMarrakesh
    backend = {"ibm_fez": FakeFez, "ibm_marrakesh": FakeMarrakesh}[args.backend]()
    catalog = read_json(args.catalog)
    patterns = [p for p in catalog["patterns"] if p["backend"] == args.backend]
    if len(patterns) != 1:
        raise ValueError("This profile requires exactly one frozen pattern for the backend")
    if args.search_seeds < 0 or args.constructed_pairs < 1:
        raise ValueError("Invalid sample counts")
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    compiler = NativeCompiler(args.mlirq_opt) if args.mlirq_opt else None
    rows, seen = [], set()
    available = {"matching": 0, "no_match": 0}
    selected = {"matching": 0, "no_match": 0}
    write_json(output / "catalog.json", catalog)
    write_json(output / "backend-snapshot.json", snapshot_backend(backend))

    def save(circuit, relative, row):
        validate_target_instructions(circuit, backend.target)
        row.update(path=str(relative)+".qpy", sha256=save_circuit(output / (str(relative)+".qpy"), circuit),
                   counts=count_patterns(circuit, catalog, args.backend))
        (output / (str(relative)+".qasm")).write_text(qasm3.dumps(circuit))
        if compiler:
            result = optimize_compiled_circuit(circuit, backend_name=args.backend, target=backend.target,
                                              patterns=catalog, compiler=compiler)
            proof = equivalence(circuit, result.circuit)
            if proof["status"] != "passed":
                raise ValueError(proof)
            row["mlirq"] = {"equivalence": proof, "counts": count_patterns(result.circuit, catalog, args.backend),
                            "report": result.report,
                            "output_sha256": save_circuit(output / "optimized" / (str(relative)+".qpy"), result.circuit)}
        return row

    for seed in range(args.search_seeds):
        for family in ("grover", "iqft", "clifford_t"):
            source = logical(family, seed)
            for level in (0, 1, 2, 3):
                circuit = transpile(source, backend=backend, initial_layout=[2,3,4,16,17][:source.num_qubits],
                                    optimization_level=level, seed_transpiler=seed)
                counts = count_patterns(circuit, catalog, args.backend)
                row = {"family": family, "seed": seed, "optimization_level": level,
                       "width": source.num_qubits, "counts": counts, "injected": False}
                key = fingerprint(circuit)
                row["duplicate"] = key in seen
                rows.append(row)
                if key in seen:
                    continue
                seen.add(key)
                stratum = "matching" if sum(counts.values()) else "no_match"
                available[stratum] += 1
                if selected[stratum] < (15 if stratum == "matching" else 5):
                    # Selection uses INPUT counts only, never mitigation/hardware outcomes.
                    circuit.metadata = {"mlirq_benchmark": {"group": "catalog_conditioned_search",
                                         "family": family, "seed": seed, "optimization_level": level}}
                    save(circuit, Path("natural")/stratum/f"{family}-s{seed}-o{level}", row)
                    selected[stratum] += 1
        if seed % 24 == 23:
            print({"backend": args.backend, "seeds_done": seed+1, "available": available}, flush=True)
    write_json(output / "search.json", {"candidates": rows, "available_unique": available, "selected": selected,
               "selection": "First unique inputs per stratum in fixed seed/family/level order",
               "interpretation": "Catalog-conditioned exploratory search, not a blind held-out or prevalence study"})
    pairs = []
    for index in range(args.constructed_pairs):
        seed, repetitions = 1000+index, (1, 2, 4)[index % 3]
        positive = constructed(backend, patterns[0], seed, repetitions)
        control = constructed(backend, patterns[0], seed, repetitions, control=True)
        proof = equivalence(positive, control)
        if proof["status"] != "passed":
            raise ValueError(proof)
        if sum(count_patterns(positive, catalog, args.backend).values()) < repetitions:
            raise ValueError("Constructed positive lost its intended matches")
        if sum(count_patterns(control, catalog, args.backend).values()) != 0:
            raise ValueError("Control still matches")
        pair = {"seed": seed, "repetitions": repetitions, "equivalence": proof}
        pair["positive"] = save(positive, Path("constructed/positive")/f"case-{index:03d}", {})
        pair["control"] = save(control, Path("constructed/control")/f"case-{index:03d}", {})
        if compiler and sum(pair["positive"]["mlirq"]["counts"].values()) != 0:
            raise ValueError("Native optimizer did not eliminate the constructed motif")
        study = output / "constructed/study"
        study.mkdir(parents=True, exist_ok=True)
        for kind in ("positive", "control"):
            if kind == "positive" or index < 5:
                (study / f"{kind}-{index:03d}.qpy").write_bytes((output / pair[kind]["path"]).read_bytes())
        pairs.append(pair)
    write_json(output / "constructed.json", {"group": "constructed_fixture", "pairs": pairs,
               "interpretation": "Explicit pattern insertion; equivalent controls; not natural benchmark prevalence"})
    config = read_json(ROOT / "experiments/configs/hardware-one-hour.json")
    config.pop("hardware_selection")
    config["fixture_repetitions"] = []
    write_json(output / "mechanism-config.json", config)
    write_json(output / "manifest.json", {"backend": args.backend, "offline": True,
               "generator_revision": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
               "generator_sha256": digest(Path(__file__).read_bytes()), "catalog_sha256": digest(catalog),
               "git_dirty": bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip()),
               "python": sys.version,
               "native_binary_sha256": digest(Path(compiler.executable).read_bytes()) if compiler else None,
               "search_seeds": args.search_seeds, "constructed_pairs": args.constructed_pairs,
               "packages": {p: importlib.metadata.version(p) for p in ("qiskit", "qiskit-ibm-runtime")},
               "natural_selected": selected, "natural_available": available,
               "native_checked": compiler is not None, "hardware_submitted": False})
    (output / "generator-source.py").write_bytes(Path(__file__).read_bytes())
    print({"output": str(output), "natural": available, "constructed_pairs": len(pairs)}, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=["ibm_fez", "ibm_marrakesh"], required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--catalog", default=str(ROOT / "patterns/qrisk-imported.json"))
    parser.add_argument("--search-seeds", type=int, default=240)
    parser.add_argument("--constructed-pairs", type=int, default=15)
    parser.add_argument("--mlirq-opt", help="Also run and independently verify the real native optimizer")
    generate(parser.parse_args())


if __name__ == "__main__":
    main()
