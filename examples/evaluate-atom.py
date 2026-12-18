"""Compile and replay the portable suite on the offline neutral-atom model."""
import argparse
from pathlib import Path

from evaluate_model import evaluate as run_suite
from mlirq_qiskit.pipeline.atom import AtomArchitecture, decode_atom, register_atom


def decode(payload, device, source, metrics):
    circuit, resources = decode_atom(payload, device, source)
    # Qubit identity follows the moving atom, not a fixed site.
    return circuit, list(range(source.num_qubits)), resources


def evaluate(output):
    return run_suite(output, "atom", AtomArchitecture, register_atom, decode)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New output directory")
    raise SystemExit(0 if evaluate(parser.parse_args().output) else 1)
