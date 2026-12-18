"""Shared physical algorithms. No dependency on either pass manager."""
from dataclasses import dataclass

from mlirq_qiskit.models import atom


@dataclass(frozen=True)
class Motion:
    """Each entry indexes one atom's moves in schedule order."""
    program: dict
    legs: tuple[tuple[int, ...], ...]


def index(program):
    legs = [[] for _ in program["home"]]
    for i, event in enumerate(program["events"]):
        if event["gate"] == "move":
            legs[event["atoms"][0]].append(i)
    return tuple(tuple(path) for path in legs)


def verify(value, device):
    if not isinstance(value, Motion):
        raise ValueError("Expected indexed atom motion")
    atom.replay(value.program, device)
    if value.legs != index(value.program):
        raise ValueError("Stale motion index")


def track(program, device):
    legs = index(program)
    return Motion(program, legs), {"moves": sum(map(len, legs))}


def restore(value, device):
    return value.program, {}


def reuse(value, device):
    """Keep an atom on the same interaction site across consecutive gates."""
    events = value.program["events"]
    drop = set()
    for q, path in enumerate(value.legs):
        for i, j in zip(path, path[1:]):
            if j != i + 1 or i in drop:
                continue
            back, out = events[i], events[j]
            if (back["to"] == value.program["home"][q] == out["sites"][0]
                    and back["sites"][0] == out["to"]
                    and back["end_us"] == out["start_us"]):
                drop.update((i, j))
    kept, offset = [], 0.0
    for i, event in enumerate(events):
        if i in drop:
            offset += event["end_us"] - event["start_us"]
        else:
            # Retain the original event duration and any preceding idle time.
            start = event["start_us"] - offset
            if kept:
                start = max(start, kept[-1]["end_us"])
            kept.append(dict(event, start_us=start, end_us=event["end_us"] - offset))
    program = dict(value.program, events=kept)
    return Motion(program, index(program)), {"moves_removed": len(drop)}


class MovementLimit(ValueError):
    """The trajectory is legal, but exceeds the requested resource policy."""


def counts(value):
    return {"per_atom": [len(path) for path in value.legs]}


def validate_options(options):
    if (set(options) != {"max_moves"} or type(options["max_moves"]) is not int
            or options["max_moves"] < 0):
        raise ValueError("Expected a nonnegative integer max_moves")


def enforce(stats, options):
    peak = max(stats["per_atom"], default=0)
    if peak > options["max_moves"]:
        raise MovementLimit(f"Peak moves {peak} exceeds limit {options['max_moves']}")
    return {"peak_moves": peak}
