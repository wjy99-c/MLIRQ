"""Compile and replay the portable suite on the offline trapped-ion model."""
import argparse
from pathlib import Path

from evaluate_model import evaluate as run_suite
from mlirq_qiskit.pipeline.ion import IonArchitecture, decode_ion, register_ion


def decode(payload, device, source, metrics):
    circuit, layout = decode_ion(payload, device, source)
    return circuit, layout, metrics["ion.lower"]


def evaluate(output):
    return run_suite(output, "ion", IonArchitecture, register_ion, decode)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New output directory")
    raise SystemExit(0 if evaluate(parser.parse_args().output) else 1)
