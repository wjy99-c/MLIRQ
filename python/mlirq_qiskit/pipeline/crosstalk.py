"""Optional CZ exclusion profiles and scheduling after physical optimization.

A profile describes forbidden concurrent operations. It is not inferred from
gate error rates. The model concerns instruction timing, not analog pulses.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isclose, isfinite

from .core import Change, IRSpec, PassSpec
from .qiskit import BOUND, BoundCircuit, QiskitArchitecture, verify_bound

TIMED = "sc.timed"
Edge = tuple[int, int]


@dataclass(frozen=True)
class TimingArchitecture(QiskitArchitecture):
    profile: str = ""
    conflicts: tuple[tuple[Edge, Edge], ...] = ()
    capabilities = QiskitArchitecture.capabilities | frozenset({"sc.timing"})

    def __post_init__(self):
        super().__post_init__()
        t = self.target
        if not t.dt or not isfinite(t.dt) or t.dt <= 0:
            raise ValueError("Scheduling needs a positive finite dt")
        if not isinstance(self.profile, str) or not self.profile.strip():
            raise ValueError("Name the source of the CZ exclusion profile")
        if not isinstance(self.conflicts, tuple):
            raise ValueError("Expected a tuple of CZ edge pairs")
        pairs = set()
        for a, b in self.conflicts:
            for e in (a, b):
                if (not isinstance(e, tuple) or len(e) != 2 or
                        any(type(q) is not int or not 0 <= q < t.num_qubits for q in e)
                        or not any(t.instruction_supported(operation_name="cz", qargs=qs)
                                   for qs in (e, e[::-1]))):
                    raise ValueError("Expected supported physical CZ edges")
            pair = _pair(a, b)
            if len(set(a + b)) != 4 or pair in pairs:
                raise ValueError("Expected unique pairs of disjoint CZ edges")
            pairs.add(pair)
        object.__setattr__(self, "conflicts", tuple(sorted(pairs)))

    def describe(self):
        return dict(super().describe(), profile=self.profile,
                    conflicts=[[list(a), list(b)] for a, b in self.conflicts],
                    pulse_alignment=self.target.pulse_alignment,
                    acquire_alignment=self.target.acquire_alignment)


@dataclass(frozen=True)
class Schedule:
    bound: BoundCircuit
    starts: tuple[int, ...]  # dt, indexed by instruction in bound.circuit
    policy: str


def _pair(a, b):
    return tuple(sorted((tuple(sorted(a)), tuple(sorted(b)))))


def _duration(op, target):
    if op.name == "barrier":
        return 0
    if op.duration_s is None:
        raise ValueError(f"Unknown duration for {op.name}{op.qubits}")
    ticks = op.duration_s / target.dt
    if not isclose(ticks, round(ticks), rel_tol=0, abs_tol=1e-7):
        raise ValueError("Non-integral target duration")
    if op.name == "cz" and round(ticks) == 0:
        raise ValueError("CZ requires positive duration")
    return round(ticks)


def _alignment(op, target):
    if op.name == "barrier":
        return 1
    return target.acquire_alignment if op.name == "measure" else target.pulse_alignment


def _align(time, factor):
    return ((time + factor - 1) // factor) * factor


def _options(opts):
    if set(opts) != {"policy"} or opts["policy"] not in ("asap", "avoid", "serial"):
        raise ValueError("Expected policy: asap, avoid or serial")


def _schedule(bound, ctx):
    device, policy = ctx.architecture, ctx.options["policy"]
    ready = [0] * bound.circuit.num_qubits
    starts, intervals = [], []
    for op in bound.instructions:
        ticks = _duration(op, device.target)
        alignment = _alignment(op, device.target)
        start = _align(max((ready[q] for q in op.qubits), default=0), alignment)
        if op.name == "cz":
            # Input order need not be chronological: also consider gaps
            # before an already placed CZ on an independent edge.
            for left, right, qs in sorted(intervals):
                if left >= start + ticks:
                    break
                if start < right and (policy == "serial" or
                        policy == "avoid" and _pair(qs, op.qubits) in device.conflicts):
                    start = _align(right, alignment)
            intervals.append((start, start + ticks, op.qubits))
        starts.append(start)
        for q in op.qubits:
            ready[q] = start + ticks
    return Change(Schedule(bound, tuple(starts), policy), {"makespan_dt": max(ready, default=0)})

def _replay(value, device, emit=False):
    """Recompute dependencies and check the final intervals, independent of placement."""
    if not isinstance(value, Schedule) or not isinstance(value.starts, tuple):
        raise ValueError("Expected a schedule with immutable start times")
    _options({"policy": value.policy})
    bound = value.bound
    verify_bound(bound, device)
    out = bound.circuit.copy_empty_like() if emit else None
    ready = [0] * bound.circuit.num_qubits
    measured, written = set(), set()
    overlaps = exposure = 0
    intervals = []
    for op, item, start in zip(bound.instructions, bound.circuit.data, value.starts, strict=True):
        ticks = _duration(op, device.target)
        if (type(start) is not int or start < 0 or start % _alignment(op, device.target)
                or any(ready[q] > start for q in op.qubits)):
            raise ValueError("Invalid start time or wire dependency")
        if measured.intersection(op.qubits) or written.intersection(op.clbits):
            raise ValueError("Scheduling requires single-use readout")
        if op.name == "measure":
            measured.update(op.qubits)
            written.update(op.clbits)
        end = start + ticks
        if op.name == "cz":
            for left, right, qs in intervals:
                duration = min(right, end) - max(left, start)
                if duration <= 0:
                    continue
                if value.policy == "serial":
                    raise ValueError("Simultaneous CZ gates in serial schedule")
                if _pair(qs, op.qubits) in device.conflicts:
                    overlaps += 1
                    exposure += duration
            intervals.append((start, end, op.qubits))
        for q in op.qubits:
            wait = start - ready[q]
            if wait:
                if not device.target.instruction_supported(operation_name="delay", qargs=(q,),
                                                           parameters=[wait]):
                    raise ValueError(f"Target lacks required dt delay on qubit {q}")
                if emit:
                    out.delay(wait, q, unit="dt")
            ready[q] = end
        if emit:
            out.append(item)
    if value.policy == "avoid" and overlaps:
        raise ValueError("Forbidden CZ overlap")
    return out, {"overlaps": overlaps, "exposure_dt": exposure,
                 "makespan_dt": max(ready, default=0)}


def verify_schedule(value, device):
    _replay(value, device)


def export_schedule(value, device):
    """Emit explicit idle time on original wires. No mapping or SDK transpilation."""
    return _replay(value, device, emit=True)[0]


def register_crosstalk(registry):
    """Call after register_qiskit. QRisk, if present, runs before target.bind."""
    registry.register_ir(IRSpec(TIMED, 3, verify_schedule, capabilities=("sc.timing",)))
    registry.register_pass(PassSpec("sc.schedule", BOUND, TIMED, _schedule,
                                    check_options=_options))
    registry.register_pass(PassSpec("sc.exposure", TIMED, None,
                                    lambda v, ctx: _replay(v, ctx.architecture)[1]))
