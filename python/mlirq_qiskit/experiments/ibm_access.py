"""Secret-backed IBM connection checks. No credential files and no QPU jobs."""
import argparse
import json
import logging
import os
import re
from pathlib import Path
from urllib.parse import urlparse
from qiskit import QuantumCircuit
from qiskit_ibm_runtime import QiskitRuntimeService
from mlirq_qiskit import validate_target_instructions
from .common import ROOT, read_json, write_json


def connect():
    values = {name: os.environ.get(name, "").strip()
              for name in ("IBM_QUANTUM_API_KEY", "IBM_QUANTUM_CRN")}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ValueError("Missing GitHub Actions Secrets: " + ", ".join(missing))
    if not values["IBM_QUANTUM_CRN"].startswith("crn:"):
        raise ValueError("IBM_QUANTUM_CRN must be an IBM instance CRN beginning with crn:")
    # Do not save_account(): secrets stay in this process environment, never in artifacts.
    logging.getLogger("qiskit_ibm_runtime").setLevel(logging.CRITICAL)
    return QiskitRuntimeService(channel="ibm_quantum_platform",
                               token=values["IBM_QUANTUM_API_KEY"], instance=values["IBM_QUANTUM_CRN"])


def readiness(connection):
    catalog = read_json(ROOT / "patterns/qrisk-imported.json")
    rows = []
    for backend in connection.backends():
        row = {"backend": backend.name, "qubits": backend.num_qubits}
        try:
            row["operational"] = bool(backend.status().operational)
            patterns = [p for p in catalog["patterns"] if p["backend"] == backend.name]
            row["catalog_patterns"] = len(patterns)
            row["catalog_target_supported"] = False
            if patterns:
                circuit = QuantumCircuit(backend.num_qubits)
                for pattern in patterns:
                    for gate in pattern["gates"]:
                        getattr(circuit, gate["gate"])(*(([gate["angle"]] if "angle" in gate else []) + gate["qubits"]))
                validate_target_instructions(circuit, backend.target)
                row["catalog_target_supported"] = True
        except Exception as error:
            row["check_error_type"] = type(error).__name__
        rows.append(row)
    usage = {}
    try:
        raw = connection.usage()
        for key in ("usage_limit_seconds", "usage_allocation_seconds", "usage_consumed_seconds", "usage_remaining_seconds"):
            value = raw.get(key)
            if type(value) in (int, float):
                usage[key] = value
    except Exception as error:
        usage["check_error_type"] = type(error).__name__
    return {"connected": True, "hardware_submitted": False, "backends": rows, "usage": usage}


def safe_error(error):
    """Keep exception types/status codes, never server messages or credential values."""
    chain, seen = [], set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        row = {"type": type(current).__name__}
        code = getattr(current, "status_code", None)
        if code is None:
            code = getattr(current, "code", None)
        if type(code) is int and 100 <= code <= 599:
            row["http_status"] = code
        message = str(getattr(current, "message", "") or str(current))
        if "does not have access" in message.lower() and "instance" in message.lower():
            row["category"] = "instance_not_accessible_to_api_key"
        known_code = re.search(r"\bBXNIM\d{4}E\b", message)
        if known_code:
            row["ibm_error_code"] = known_code.group(0)
        if ("api key" in message.lower() or "apikey" in message.lower()) and any(
                word in message.lower() for word in ("not found", "could not be found", "invalid", "not valid")):
            row["category"] = "api_key_rejected"
        response = getattr(current, "http_response", None)
        host = urlparse(getattr(response, "url", "") or "").hostname
        if host == "iam.cloud.ibm.com":
            row["stage"] = "IBM_IAM_authentication"
        chain.append(row)
        current = current.__cause__ or current.__context__
    return chain


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="ibm-readiness")
    args = parser.parse_args()
    output = Path(args.output)
    try:
        report = readiness(connect())
    except Exception as error:
        # SDK exceptions may include account identifiers; print only their type.
        report = {"connected": False, "hardware_submitted": False, "error_type": type(error).__name__,
                  "error_chain": safe_error(error)}
        if isinstance(error, ValueError) and str(error).startswith(("Missing GitHub", "IBM_QUANTUM_CRN must")):
            report["configuration_error"] = str(error)
    write_json(output / "readiness.json", report)
    print(json.dumps(report, indent=2))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as stream:
            stream.write("## IBM connection check — no hardware jobs\n\n```json\n" + json.dumps(report, indent=2) + "\n```\n")
    if not report["connected"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
