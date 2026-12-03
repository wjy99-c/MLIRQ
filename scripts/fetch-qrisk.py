#!/usr/bin/env python3
"""Download four unchanged, hash-checked modules; never execute downloaded code."""
import hashlib
from pathlib import Path
import urllib.request
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
from mlirq_qiskit.experiments.baselines import QRISK_REVISION, QRISK_FILES

destination = ROOT / ".cache/qrisk-current"
downloaded = {}
for name, expected in QRISK_FILES.items():
    existing = destination / name
    if existing.exists() and hashlib.sha256(existing.read_bytes()).hexdigest() == expected:
        downloaded[name] = existing.read_bytes()
        continue
    url = f"https://raw.githubusercontent.com/qzydustin/qrisk/{QRISK_REVISION}/qrisk/{name}"
    data = urllib.request.urlopen(url, timeout=60).read()
    if hashlib.sha256(data).hexdigest() != expected:
        raise SystemExit(f"Upstream source hash mismatch: {name}; baseline not installed")
    downloaded[name] = data
destination.mkdir(parents=True, exist_ok=True)
for name, data in downloaded.items():
    (destination / name).write_bytes(data)
print(f"Verified QRisk {QRISK_REVISION} at {destination}")
