"""MLIRQ registration and existing public imports for the atom model."""
from ..models import atom
from ..models.atom import AtomArchitecture, Placement, decode_atom, replay
from .serial import register_serial

PLACED, SCHEDULE, PACKAGE = "atom.placed", "atom.schedule", "atom.json"


def register_atom(registry):
    register_serial(registry, AtomArchitecture.capabilities, (
        ("atom.place", PLACED, atom.place, atom.verify_placement),
        ("atom.schedule", SCHEDULE, atom.schedule, replay),
        ("atom.emit", PACKAGE, atom.emit, atom.parse),
    ))
