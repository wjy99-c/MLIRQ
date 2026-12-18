"""Offline constrained placement in the all-to-all ion model."""
from dataclasses import dataclass, replace

from mlirq_qiskit.models.ion import IonArchitecture


@dataclass(frozen=True)
class LoadProfile(IonArchitecture):
    sensitive: tuple[int, ...]

    def __post_init__(self):
        super().__post_init__()
        object.__setattr__(self, "sensitive", tuple(self.sensitive))
        if (not self.sensitive or len(set(self.sensitive)) != len(self.sensitive)
                or any(type(q) is not int or q not in self.ions for q in self.sensitive)):
            raise ValueError("Expected distinct available physical ion IDs")

    def describe(self):
        return dict(super().describe(), sensitive=list(self.sensitive))


def loads(mapped):
    # Each portable CX or CZ emits exactly one ZZ in ion.lower.
    degree = [0] * len(mapped.layout)
    for op in mapped.circuit.data:
        if op.operation.name in ("cx", "cz"):
            for q in op.qubits:
                degree[mapped.circuit.find_bit(q).index] += 1
    return degree


def peak(layout, degree, device):
    return max((n for q, n in zip(layout, degree) if q in device.sensitive), default=0)


def counts(mapped, device):
    return {"peak": peak(mapped.layout, loads(mapped), device)}


def balance(mapped, device):
    """Assign highest degree first to unrestricted ions. Keep ties unchanged."""
    degree = loads(mapped)
    order = sorted(range(len(degree)), key=degree.__getitem__, reverse=True)
    available = sorted(device.ions, key=lambda q: q in device.sensitive)
    layout = list(mapped.layout)
    for i, q in zip(order, available):
        layout[i] = q
    before = peak(mapped.layout, degree, device)
    after = peak(layout, degree, device)
    if after < before:
        mapped = replace(mapped, layout=tuple(layout))
    return mapped, {"before": before, "after": min(before, after)}


class LoadLimit(ValueError):
    """Admission failed for the proposed layout."""


def validate_options(options):
    if (set(options) != {"max_zz"} or type(options["max_zz"]) is not int
            or options["max_zz"] < 0):
        raise ValueError("Expected a nonnegative integer max_zz")


def enforce(stats, options):
    if stats["peak"] > options["max_zz"]:
        raise LoadLimit("ZZ load exceeds per-ion limit")
    return stats
