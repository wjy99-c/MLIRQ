"""File-level accounting, excluding algorithms, data, and the independent oracle."""
import ast
from hashlib import sha256
from io import StringIO
from pathlib import Path
import tokenize

ROOT = Path(__file__).resolve().parents[2]
PKG = "python/mlirq_qiskit"
CORE = f"{PKG}/pipeline/core.py"

# Count the full integration footprint for BOTH models together. Include
# porting adapters on both sides, but separate the pre-existing MLIRQ core.
FIXED = ["examples/rq1/qiskit_host.py"]
ADAPTERS = {
    "qiskit_fixed": FIXED,
    "qiskit_recipe": FIXED + ["examples/rq1/qiskit_recipe.py"],
    "mlirq": ["examples/rq1/mlirq_host.py"] + [
        f"{PKG}/pipeline/{name}.py" for name in ("portable", "serial", "ion", "atom")
    ],
}
SHARED = [f"{PKG}/models/{name}.py" for name in ("portable", "ion", "atom")]
CONFIG = [f"examples/pipelines/{model}.json" for model in ("ion", "atom")]
PROFILES = [f"examples/pipelines/{model}-offline.json" for model in ("ion", "atom")]


def measure(relative):
    data = (ROOT / relative).read_bytes()
    source = data.decode()
    ignored = set()
    metrics = {"sha256": sha256(data).hexdigest()}
    if relative.endswith(".py"):
        for node in ast.walk(ast.parse(source)):
            if (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)):
                ignored.update(range(node.lineno, node.end_lineno + 1))
        trivia = {tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT,
                  tokenize.COMMENT, tokenize.ENDMARKER}
        tokens = tokenize.generate_tokens(StringIO(source).readline)
        metrics["tokens"] = sum(t.type not in trivia and t.start[0] not in ignored
                                for t in tokens)
    metrics["lines"] = sum(i not in ignored and bool(s.strip())
                           and not s.lstrip().startswith("#")
                           for i, s in enumerate(source.splitlines(), 1))
    return metrics


def ledger():
    groups = dict(ADAPTERS, shared_models=SHARED, mlirq_existing_core=[CORE],
                  recipes=CONFIG, device_profiles=PROFILES)
    files = {p: measure(p) for p in sorted({p for paths in groups.values() for p in paths})}
    totals = {}
    for name, paths in groups.items():
        totals[name] = dict(files=paths, lines=sum(files[p]["lines"] for p in paths))
        if all("tokens" in files[p] for p in paths):
            totals[name]["tokens"] = sum(files[p]["tokens"] for p in paths)
    return {"groups": totals, "files": files}
