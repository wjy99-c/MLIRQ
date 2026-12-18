"""MLIRQ entry for the shared circuit vocabulary."""
from ..models.portable import digest, manifest, source_record
from .core import IRSpec, PassSpec

PORTABLE = "portable.logical"


def _verify(circuit, device):
    source_record(circuit)


def _manifest(circuit, ctx):
    return manifest(circuit)


def register_portable(registry):
    registry.register_ir(IRSpec(PORTABLE, 0, _verify))
    registry.register_pass(PassSpec("portable.manifest", PORTABLE, None, _manifest))
