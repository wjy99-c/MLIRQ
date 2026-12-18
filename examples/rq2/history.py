"""Replay the V4 adapter snapshot and compute integration deltas from compact V3."""
from difflib import SequenceMatcher
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import subprocess

from rq1.ledger import ADAPTERS, CORE, ROOT, measure
from . import cross_mlirq, cross_qiskit, mlirq_host, qiskit_table

VERSIONS = {"v3": "da68f72693c5a7d0b33b3cbca0ac74a3b56e9dfc",
            "v4": "cb24a0ae669b7d548fc3bfb4caebf77594b38e66",
            "v5": "0e4d441f8fd611707931c1baccd397d22b82a392"}
HASHES = {
    "v3": ["166af01574ceab0675f607f4a70961445d5cf29b6c704dfd087a1347441059f9",
           "4a1e0361943d4849fc213ffb61c68175157afb113d82265914d95b77969751d8"],
    "v4": ["ef2f88706ab618ea715847e51c101dba8468460d7e60e52658003e2267ffef4b",
           "8d824cd7e2284a04048591448ef439b13fcddb4d6af0486bb5645e2e9475072a"],
    "v5": ["a77279d7aa8929c82aaa32c3ddb061138ac345ece97a67fbcd96b5bfa30f02c6",
           "7fee7481f33a248405ae897107611321b8332dba48189143e88463bcf9e5e6d6"],
}


def load(name, file):
    spec = spec_from_file_location(name, file)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def endpoints(archive, directory):
    directory.mkdir()
    hosts = {"v3": {"mlirq": mlirq_host, "qiskit": qiskit_table},
             "v4": {}, "v5": {"mlirq": cross_mlirq, "qiskit": cross_qiskit}}
    files = {}
    for release, adapters in hosts.items():
        files[release] = {}
        for i, key in enumerate(("mlirq", "qiskit")):
            if release == "v4":
                file = f"cross_{key}.py"
                if archive:
                    raw = (archive / "v4" / file).read_bytes()
                else:
                    ref = VERSIONS["v4"]
                    raw = subprocess.check_output(["git", "show", f"{ref}:examples/rq2/{file}"], cwd=ROOT)
            else:
                raw = (ROOT / adapters[key].__file__).read_bytes()
            if sha256(raw).hexdigest() != HASHES[release][i]:
                raise ValueError(f"Unexpected {release} adapter: {key}")
            files[release][key] = raw
            if release == "v4":
                path = directory / file
                path.write_bytes(raw)
                adapters[key] = load(f"rq2.v4_{key}", path)
    return hosts, files


def accounting(files):
    # Reuse V0-V3's exact stripping/tokenization rules. Count all supporting adapters.
    replay = load("rq2.replay", ROOT / "examples/replay-evolution.py")
    paths = {"mlirq": ADAPTERS["mlirq"][1:], "qiskit": ADAPTERS["qiskit_fixed"]}
    shared = ["motion", "ion_load", "sc_timing"]
    metrics = {p: measure(p) for p in [*paths["mlirq"], *paths["qiskit"], CORE,
                                       *(f"examples/rq2/{m}.py" for m in shared)]}
    expected = {"motion": "464ffdca1e0dc750741355bf6a83bec65c7aa04616b9761c562f2cb31e0cc261",
                "ion_load": "c0565af5939e865a5bc74063c2ccdf0754de5ca83e11e30850e33ae466335f13",
                "sc_timing": "2f456db361a6f35692f55ead87b4fabf5407ce4cc0426a084eaa2f4ea12287f7"}
    for name in shared:
        if metrics[f"examples/rq2/{name}.py"]["sha256"] != expected[name]:
            raise ValueError(f"Changed physical code: {name}")
    if metrics[CORE]["sha256"] != "677802b2d5946e493f99462f597b092cb82eb8fe05be5e250c2b8f70f8064617":
        raise ValueError("Core drift")
    rows = []
    for host, support in paths.items():
        previous = None
        for release, versions in files.items():
            lines, tokens = replay.lines_tokens(versions[host])
            old = previous if previous is not None else lines
            delta = SequenceMatcher(None, old, lines, autojunk=False)
            same = sum(m.size for m in delta.get_matching_blocks())
            rows.append(dict(version=release, host=host, added=len(lines)-same,
                             removed=len(old)-same, integration_sloc=len(lines) +
                             sum(metrics[p]["lines"] for p in support),
                             tokens=tokens + sum(metrics[p]["tokens"] for p in support)))
            previous = lines
    return rows, metrics
