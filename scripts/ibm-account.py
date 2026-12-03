#!/usr/bin/env python3
"""Save credentials on the user's own trusted computer; submit no circuits."""
import argparse
from getpass import getpass
import warnings
from qiskit_ibm_runtime import QiskitRuntimeService


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", default="mlirq")
    parser.add_argument("--check", action="store_true", help="Use an already saved account")
    args = parser.parse_args()
    if not args.check:
        instance = input("IBM Quantum instance CRN (from the Instances page): ").strip()
        if not instance:
            raise SystemExit("An explicit instance is required to select the intended allocation")
        # Fail rather than silently falling back to an echoed password prompt.
        with warnings.catch_warnings():
            warnings.simplefilter("error", __import__("getpass").GetPassWarning)
            token = getpass("IBM Quantum API key (hidden; not your password): ").strip()
        if not token:
            raise SystemExit("API key is empty")
        QiskitRuntimeService.save_account(channel="ibm_quantum_platform", token=token,
                                         instance=instance, name=args.name, overwrite=False)
        del token
    service = QiskitRuntimeService(name=args.name)
    print("Connected. Accessible backends (no circuits submitted):")
    for backend in service.backends():
        status = backend.status()
        print(f"  {backend.name}: {backend.num_qubits} qubits, operational={status.operational}")
    print("Use --account-name " + args.name + " with the hardware commands.")


if __name__ == "__main__":
    main()
