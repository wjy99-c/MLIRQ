"""Replay pinned RQ2 milestones, compare previous outputs, and count host changes."""
import argparse
import ast
import csv
from difflib import SequenceMatcher
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tokenize

from rq1.ledger import ROOT, ledger, measure as file_size

COMMITS = {
    "v0": "9f90da3d4ac02756a99786da5aea6bdc453ce2f9",
    "v1": "f271f96f74ff822148e8b80b2441bf2de88cfd02",
    "v2": "2f502e173af63522f392f348b053fdec5049c040",
    "v3": "649e6df967ed4a964e24d76380660f2ad437be75",
}
HASHES = {
    "v0": "c781b723e7f3baeaa75f14a1fbf741cd114fdae97070e41d2670666fc85cd818",
    "v1": "5dcef4789361e7bbbd9280af06848704823f508cc8d9c279d51f1d8f540495cd",
    "v2": "925d3c0674a451159bac294949f59acd20e56c221329a45e706668bd9fb2be92",
    "v3": "8bd20a35166eb67341e816dfea2c06d9f48c9f6ad69696c892970ab16c3b0463",
}
HOSTS = {"mlirq": "mlirq_host.py", "qiskit_recipe": "qiskit_recipe.py"}
SCRIPT = "evaluate-evolution.py"


def snapshot(version, archive):
    paths = list(HOSTS.values())
    if version != "v0":
        paths.extend(["__init__.py", "motion.py", SCRIPT])
    data = {}
    for name in sorted(paths):
        if archive:
            raw = (archive / version / name).read_bytes()
        else:
            prefix = "rq1" if version == "v0" else "rq2"
            path = f"examples/{name}" if name == SCRIPT else f"examples/{prefix}/{name}"
            raw = subprocess.check_output(["git", "show", f"{COMMITS[version]}:{path}"], cwd=ROOT)
        data[name] = raw
    blob = b"".join(k.encode() + b"\0" + v + b"\0" for k, v in data.items())
    if sha256(blob).hexdigest() != HASHES[version]:
        raise ValueError(f"{version} snapshot mismatch")
    return data


def lines_tokens(raw):
    text = raw.decode()
    skip = set()
    for node in ast.walk(ast.parse(text)):
        if (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)):
            skip.update(range(node.lineno, node.end_lineno + 1))
    lines = [s.strip() for i, s in enumerate(text.splitlines(), 1)
             if i not in skip and s.strip() and not s.lstrip().startswith("#")]
    ignored = {tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT,
               tokenize.COMMENT, tokenize.ENDMARKER}
    tokens = sum(t.type not in ignored and t.start[0] not in skip
                 for t in tokenize.generate_tokens(StringIO(text).readline))
    return lines, tokens


def measure(snapshots, base):
    for host, name in HOSTS.items():
        old, old_tokens = lines_tokens(snapshots["v0"][name])
        size, tokens = base[host]["lines"], base[host]["tokens"]
        churn = 0
        for version, files in snapshots.items():
            new, n_tokens = lines_tokens(files[name])
            match = SequenceMatcher(None, old, new, autojunk=False)
            same = sum(block.size for block in match.get_matching_blocks())
            added, removed = len(new) - same, len(old) - same
            size += added - removed
            tokens += n_tokens - old_tokens
            churn += added + removed
            shared, _ = lines_tokens(files.get("motion.py", b""))
            yield dict(version=version, host=host, added=added, removed=removed,
                       cumulative_churn=churn, integration_sloc=size, tokens=tokens,
                       shared_motion_sloc=len(shared))
            old, old_tokens = new, n_tokens


def save_csv(path, rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def run_version(version, files, target):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src = root / "examples"
        src.mkdir()
        for name in ("pipelines", "rq1"):
            shutil.copytree(ROOT / "examples" / name, src / name, ignore=shutil.ignore_patterns("__pycache__"))
        if version == "v0":
            # The original runner also computes its own module-size ledger.
            script = "evaluate-extension-effort.py"
            shutil.copy(ROOT / "examples" / script, src / script)
            shutil.copytree(ROOT / "python", root / "python", ignore=shutil.ignore_patterns("__pycache__"))
            folder = src / "rq1"
        else:
            script = SCRIPT
            folder = src / "rq2"
            folder.mkdir()
        for name, data in files.items():
            ((src if name == SCRIPT else folder) / name).write_bytes(data)
        env = dict(os.environ, PYTHONPATH=str(ROOT / "python"))
        subprocess.run([sys.executable, str(src / script), "--output", str(target)],
                       check=True, cwd=root, env=env)


def replay(output, archive):
    accounts = ledger()
    paths = set(accounts["files"]) | {"examples/rq1/ledger.py", "examples/evaluate-extension-effort.py",
                                      "python/mlirq_qiskit/experiments/portable.py"}
    fingerprint = sha256(b"".join((ROOT / p).read_bytes() for p in sorted(paths))).hexdigest()
    if fingerprint != "cf2f0eb92b6a683327a08b22f7560721a8c5e8e26d5a85b473eacbb1d73092f2":
        raise ValueError("Run the comparison from the frozen RQ2 checkout")
    snapshots = {v: snapshot(v, archive) for v in COMMITS}
    output.mkdir(parents=True, exist_ok=False)
    save_csv(output / "effort.csv", list(measure(snapshots, accounts["groups"])))
    (output / "commits.json").write_text(json.dumps(COMMITS, indent=2) + "\n")
    first, regressions = {}, []
    for version, files in snapshots.items():
        path = output / version
        run_version(version, files, path)
        current = {}
        with (path / "cases.csv").open() as stream:
            for row in csv.DictReader(stream):
                name = row.get("recipe", row.get("model"))
                case = row["circuit"]
                key = (name, case)
                current[key] = row.get("sha256", row.get("mlirq_sha256"))
                if name == "indexed":
                    for host in ("mlirq", "qiskit"):
                        index = path / name / host / f"{case}.index.json"
                        current[name + "." + host, case] = sha256(index.read_bytes()).hexdigest()
        missing = [k for k, value in first.items() if current.get(k) != value]
        old = sum("." not in k[0] for k in first)
        regressions.append(dict(version=version, old_cases=old, old_index_files=len(first)-old,
                                regressions=len(missing)))
        save_csv(output / "regressions.csv", regressions)
        if missing:
            raise ValueError(f"{version} changed or dropped: {missing}")
        first.update(current)

    # Sensitivity check: replace only the Qiskit recipe adapter at the endpoint.
    alternative = dict(snapshots["v3"])
    table = "examples/rq2/qiskit_table.py"
    alternative["qiskit_recipe.py"] = (ROOT / table).read_bytes()
    run_version("v3", alternative, output / "table")
    fixed = accounts["groups"]["qiskit_fixed"]
    extra = file_size(table)
    identical = {}
    for name in ("cases.csv", "budgets.csv"):
        identical[name] = (output / "v3" / name).read_bytes() == (output / "table" / name).read_bytes()
    comparison = dict(integration_sloc=fixed["lines"] + extra["lines"],
                      tokens=fixed["tokens"] + extra["tokens"], identical=identical)
    (output / "sensitivity.json").write_text(json.dumps(comparison, indent=2) + "\n")
    if not all(identical.values()):
        raise ValueError("Alternative Qiskit host disagrees with V3")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--snapshots", type=Path, help="Use verified archive instead of Git history")
    args = parser.parse_args()
    replay(args.output.resolve(), args.snapshots)
