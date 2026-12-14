"""Explicit, per-session extension registry. Configuration is data, never Python."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import json
import re
from typing import Any, Callable, Protocol

from ..errors import MLIRQError


class PipelineError(MLIRQError):
    """Invalid composition or a failed pass. Original exception is chained."""


class Architecture(Protocol):
    """Providers must be snapshot-safe; identify a specific device and revision."""
    name: str
    revision: str
    capabilities: frozenset[str]

    def describe(self) -> dict: ...


@dataclass(frozen=True)
class IRSpec:
    """A representation at a proposal layer, with an executable verifier."""
    name: str
    layer: int
    verify: Callable[[Any, Architecture], None]
    # Called for same-representation rewrites, in addition to ordinary validation.
    preserve: Callable[[Any, Any], None] | None = None
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True)
class Context:
    architecture: Architecture
    analyses: dict
    options: dict


@dataclass(frozen=True)
class Change:
    value: Any
    metrics: dict = field(default_factory=dict)


def no_options(options):
    if options:
        raise ValueError(f"Unexpected options: {sorted(options)}")


@dataclass(frozen=True)
class PassSpec:
    """An analysis returns a JSON object. A transform returns Change."""
    name: str
    source: str
    output: str | None
    run: Callable[[Any, Context], dict | Change]
    requires: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()
    check_options: Callable[[dict], None] = no_options


@dataclass(frozen=True)
class Result:
    ir: str
    value: Any
    analyses: dict
    report: dict


def _object(value):
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise ValueError("Expected a string-keyed JSON object")
    return json.loads(json.dumps(value, allow_nan=False))


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON field {key}")
        result[key] = value
    return result


@dataclass(frozen=True)
class _Step:
    spec: PassSpec
    output: IRSpec
    options: dict


@dataclass(frozen=True)
class Plan:
    """A validated sequence. Run-specific data never lives on the registry."""
    _device: Architecture
    _entry: IRSpec
    _steps: tuple[_Step, ...]

    def run(self, value) -> Result:
        current = self._entry
        analyses, trace = {}, []
        where = f"input {current.name}"
        try:
            device = deepcopy(self._device)
            state = deepcopy(value)
            description = _object(device.describe())
            current.verify(deepcopy(state), deepcopy(device))
            for index, step in enumerate(self._steps):
                spec = step.spec
                where = f"step {index} ({spec.name})"
                inputs = {k: deepcopy(analyses[k]) for k in spec.requires}
                ctx = Context(deepcopy(device), inputs, deepcopy(step.options))
                result = spec.run(deepcopy(state), ctx)
                if spec.output is None:
                    metrics = _object(result)
                    analyses[spec.name] = metrics
                else:
                    if not isinstance(result, Change):
                        raise TypeError("Transform must return Change")
                    candidate = deepcopy(result.value)
                    step.output.verify(deepcopy(candidate), deepcopy(device))
                    if current.name == step.output.name and current.preserve:
                        current.preserve(deepcopy(state), deepcopy(candidate))
                    metrics = _object(result.metrics)
                    state = candidate
                    analyses.clear()
                trace.append({"index": index, "pass": spec.name, "input": current.name,
                              "output": step.output.name, "options": deepcopy(step.options),
                              "kind": "analysis" if spec.output is None else "transform",
                              "metrics": metrics})
                current = step.output
        except Exception as exc:
            raise PipelineError("pipeline_execution", f"{where}: {exc}") from exc
        return Result(current.name, state, deepcopy(analyses), {
            "schema_version": 1, "architecture": description, "steps": trace,
            "input": self._entry.name, "output": current.name,
        })


class Registry:
    def __init__(self):
        self._irs = {}
        self._passes = {}
        self._devices = {}

    @staticmethod
    def _add(table, entry):
        if not isinstance(entry.name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", entry.name):
            raise ValueError("Invalid registration name")
        if entry.name in table:
            raise ValueError(f"Duplicate registration: {entry.name}")
        table[entry.name] = entry

    def register_ir(self, ir: IRSpec):
        if (type(ir.layer) is not int or not 0 <= ir.layer <= 3 or not callable(ir.verify)
                or ir.preserve is not None and not callable(ir.preserve)
                or not isinstance(ir.capabilities, tuple)
                or not all(isinstance(k, str) and k for k in ir.capabilities)):
            raise ValueError("An IR needs a layer 0..3 and valid verifier callbacks")
        self._add(self._irs, ir)

    def register_architecture(self, device: Architecture):
        if (not isinstance(device.revision, str) or not device.revision.strip()
                or not isinstance(device.capabilities, frozenset)
                or not all(isinstance(k, str) and k for k in device.capabilities)
                or not callable(device.describe)):
            raise ValueError("Expected a revision, capability set and describe()")
        self._add(self._devices, deepcopy(device))

    def register_pass(self, spec: PassSpec):
        if not callable(spec.run) or not callable(spec.check_options):
            raise ValueError("Pass requires runnable callbacks")
        if spec.source not in self._irs or spec.output is not None and spec.output not in self._irs:
            raise ValueError("Register pass representations first")
        if spec.output is not None:
            delta = self._irs[spec.output].layer - self._irs[spec.source].layer
            if delta not in (0, 1):
                raise ValueError("Pass cannot skip or reverse layers")
        for names in (spec.requires, spec.capabilities):
            if not isinstance(names, tuple) or not all(isinstance(s, str) and s for s in names):
                raise ValueError("Pass dependencies and capabilities must be tuples of names")
        self._add(self._passes, spec)

    def plan(self, config: str | dict) -> Plan:
        """Validate the entire pipeline before touching an input circuit."""
        where = "pipeline"
        try:
            if isinstance(config, str):
                config = json.loads(config, object_pairs_hook=_unique)
            cfg = _object(config)
            if (set(cfg) != {"version", "architecture", "input", "output", "steps"}
                    or type(cfg["version"]) is not int or cfg["version"] != 1):
                raise ValueError("Expected version 1, architecture, input, output, steps")
            if not isinstance(cfg["steps"], list) or not cfg["steps"]:
                raise ValueError("Expected a nonempty list of steps")
            device = self._devices[cfg["architecture"]]
            entry = current = self._irs[cfg["input"]]
            steps, available = [], set()
            for index, raw in enumerate(cfg["steps"]):
                where = f"step {index}"
                step = _object(raw)
                if set(step) - {"pass", "options"}:
                    raise ValueError("Unknown step field")
                spec = self._passes[step["pass"]]
                where += f" ({spec.name})"
                if spec.source != current.name:
                    raise ValueError(f"Expected {spec.source}, found {current.name}")
                output = current if spec.output is None else self._irs[spec.output]
                required = set(current.capabilities + output.capabilities + spec.capabilities)
                missing = required - device.capabilities
                if missing:
                    raise ValueError(f"Missing device capabilities: {sorted(missing)}")
                stale = set(spec.requires) - available
                if stale:
                    raise ValueError(f"Missing or stale analyses: {sorted(stale)}")
                opts = _object(step.get("options", {}))
                spec.check_options(deepcopy(opts))
                if spec.output is None:
                    available.add(spec.name)
                else:
                    available.clear()
                    current = self._irs[spec.output]
                steps.append(_Step(spec, current, opts))
            where = "pipeline output"
            if current.name != cfg["output"]:
                raise ValueError(f"Expected {cfg['output']}, found {current.name}")
            return Plan(deepcopy(device), entry, tuple(steps))
        except Exception as exc:
            raise PipelineError("pipeline_config", f"{where}: {exc}") from exc
