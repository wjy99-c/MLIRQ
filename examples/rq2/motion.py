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
