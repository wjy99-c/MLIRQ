"""MLIRQ registration and existing public imports for the ion model."""
from ..models import ion
from ..models.ion import Assignment, IonArchitecture, decode_ion, verify_native
from .serial import register_serial

MAPPED, NATIVE, PACKAGE = "ion.mapped", "ion.native", "ion.json"


def register_ion(registry):
    register_serial(registry, IonArchitecture.capabilities, (
        ("ion.assign", MAPPED, ion.assign, ion.verify_assignment),
        ("ion.lower", NATIVE, ion.lower, verify_native),
        ("ion.emit", PACKAGE, ion.emit, ion.parse),
    ))
