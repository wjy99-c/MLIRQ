"""Optional adapter; no QRisk knowledge in the pipeline planner."""
import json

from ..importer import _catalog_json
from ..optimizer import optimize_compiled_circuit
from ..options import MitigationOptions
from .core import Change, PassSpec
from .qiskit import PHYSICAL


def register_qrisk(registry, patterns, *, compiler=None):
    """Bind a host-supplied catalog and optional native compiler, never config paths."""
    catalog = _catalog_json(patterns)

    def check(options):
        MitigationOptions(**options)

    def mitigate(circuit, ctx):
        device = ctx.architecture
        result = optimize_compiled_circuit(
            circuit, backend_name=device.name, target=device.target,
            patterns=json.loads(catalog), options=MitigationOptions(**ctx.options),
            compiler=compiler)
        return Change(result.circuit, result.report)

    registry.register_pass(PassSpec("qrisk.mitigate", PHYSICAL, PHYSICAL,
                                    mitigate, check_options=check))
