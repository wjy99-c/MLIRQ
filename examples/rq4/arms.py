"""Paired controls for the RQ3 count callback. Never change the installed planner."""
from contextlib import nullcontext
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
import inspect
from pathlib import Path
from textwrap import dedent
from types import MethodType
from unittest.mock import patch

from mlirq_qiskit.pipeline import Plan
from rq2 import cross_mlirq, cross_qiskit
from rq3.faults import ANALYSES
from rq3.recipes import FLOW, recipe

ARMS = ("qiskit", "qiskit_copy", "mlirq", "mlirq_borrow")
CORE = "677802b2d5946e493f99462f597b092cb82eb8fe05be5e250c2b8f70f8064617"


def config(model, device, count, large=False):
    cfg = recipe(model, device)
    steps = cfg["steps"]
    key = FLOW[model][2]
    pos = next(i for i, s in enumerate(steps) if s["pass"] == key)
    steps[pos:pos + 1] = [{"pass": key} for _ in range(count)]
    if large:
        # Keep the cap nonbinding as gate count grows.
        steps[pos + count]["options"] = {FLOW[model][3]: 1000000}
    return cfg


@lru_cache(maxsize=3)
def borrowed_run(model):
    """Experiment only: skip the IR copy for the named count, not other analyses."""
    path = Path(inspect.getfile(Plan))
    if sha256(path.read_bytes()).hexdigest() != CORE:
        raise ValueError("Unexpected MLIRQ core; the ablation is revision-specific")
    original = dedent(inspect.getsource(Plan.run))
    needle = "result = spec.run(deepcopy(state), ctx)"
    if original.count(needle) != 1:
        raise ValueError("Cannot isolate the count snapshot")
    key = FLOW[model][2]
    change = f"result = spec.run(state if spec.name == {key!r} else deepcopy(state), ctx)"
    # Compile the pinned local method in a private namespace. Do not monkeypatch Plan.
    namespace = dict(Plan.run.__globals__)
    exec(compile(original.replace(needle, change), "<RQ4 count ablation>", "exec"), namespace)
    return namespace["run"]


def build(arm, model, device, cfg):
    if arm not in ARMS:
        raise ValueError(arm)
    adapter = cross_mlirq if arm.startswith("mlirq") else cross_qiskit
    plan = adapter.configured(device, cfg)
    return MethodType(borrowed_run(model), plan) if arm == "mlirq_borrow" else plan.run


def instrument(arm, model, calls=None):
    """Like the RQ3 copy control, wrap just the count function, outside the timer."""
    if arm != "qiskit_copy" and calls is None:
        return nullcontext()
    module = ANALYSES[model]
    original = module.counts

    def count(value, *args):
        if calls is not None:
            calls.append(1)
        if arm == "qiskit_copy":
            value = deepcopy(value)
        return original(value, *args)

    return patch.object(module, "counts", count)


def output(arm, result):
    return result.value if arm.startswith("mlirq") else result
