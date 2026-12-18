"""Post-run oracle. No pass ever sees these checks or their results."""
from collections import Counter
from hashlib import sha256
import io
from itertools import combinations
import json

from qiskit import qpy

from mlirq_qiskit.experiments.portable import check_equivalence
from mlirq_qiskit.models import atom, ion
from mlirq_qiskit.pipeline import wire_map
from rq2.sc_timing import Timed


def persist(folder, result):
    """Archive bytes by digest; a timing record names its physical QPY by SHA-256."""
    if isinstance(result, Timed):
        key = sha256(result.payload).hexdigest()
        (folder / f"{key}.qpy").write_bytes(result.payload)
        data = json.dumps(result.record, sort_keys=True, allow_nan=False).encode()
    else:
        data = result
    digest = sha256(data).hexdigest()
    (folder / f"{digest}.json").write_bytes(data)
    return digest


def timing(record, device, circuit):
    # Check the physical dependency lower bounds directly against the QPY.
    ready = [0] * circuit.num_qubits
    edge_windows = []
    for op, event in zip(circuit.data, record["events"], strict=True):
        qs = tuple(circuit.find_bit(q).index for q in op.qubits)
        name = op.operation.name
        ticks = round(device.target[name][qs].duration / device.target.dt)
        start, end = event["start"], event["end"]
        if (event["gate"] != name or event["qubits"] != list(qs)
                or end != start + ticks or any(ready[q] > start for q in qs)):
            return None
        for q in qs:
            ready[q] = end
        if name == "cz":
            edge_windows.append((min(qs), set(range(start, end))))
    # Independently encode the V5 six-site rule by distance of lower endpoints.
    return sum(abs(q - r) == 2 and bool(t & u)
               for (q, t), (r, u) in combinations(edge_windows, 2))


def readout(circuit):
    return {circuit.find_bit(op.qubits[0]).index: circuit.find_bit(op.clbits[0]).index
            for op in circuit.data if op.operation.name == "measure"}


def audit(folder, key, source, model, device, physical=None):
    """Return the observable error and the resource score from saved bytes."""
    raw = (folder / f"{key}.json").read_bytes()
    data = json.loads(raw)
    expected = readout(source)
    if model == "atom":
        _, decoded, _ = atom.parse(raw, device)
        before = after = list(range(source.num_qubits))
        moves = Counter(r["atoms"][0] for r in data["events"] if r["gate"] == "move")
        score = max(moves.values(), default=0)
    elif model == "ion":
        counts = Counter(q for g in data["gates"] if g["gate"] == "zz" for q in g["ions"])
        score = max(counts[q] for q in device.sensitive)
        if ({row["ion"]: row["clbit"] for row in data["readout"]}
                != {data["layout"][q]: b for q, b in expected.items()}):
            return "readout", score
        decoded, before = ion.decode_ion(raw, device, source)
        after = before
    else:
        payload = (folder / (data["input_sha256"] + ".qpy")).read_bytes()
        if sha256(payload).hexdigest() != data["input_sha256"]:
            raise ValueError("Corrupt archived physical QPY")
        decoded, = qpy.load(io.BytesIO(payload))
        mapping = wire_map(decoded)
        before, after = mapping["initial"], mapping["final"]
        score = timing(data, device, decoded)
        if score is None:
            return "timing", None
    if readout(decoded) != {after[q]: c for q, c in expected.items()}:
        return "readout", score
    try:
        check_equivalence(source, decoded, before, after)
    except ValueError as exc:
        if not str(exc).startswith("Oracle mismatch:"):
            raise
        return "operator", score
    if model == "sc" and payload != physical:
        return "input_changed", score
    return "ok", score
