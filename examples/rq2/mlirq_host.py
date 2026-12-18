"""MLIRQ uses the production registrations and recipe planner."""
from mlirq_qiskit.models import atom
from mlirq_qiskit.pipeline import Change, IRSpec, PassSpec, Registry, register_portable
from mlirq_qiskit.pipeline.atom import register_atom
from mlirq_qiskit.pipeline.ion import register_ion

from . import motion


def configured(device, recipe):
    registry = Registry()
    register_portable(registry)
    register_ion(registry)
    register_atom(registry)
    registry.register_ir(IRSpec("atom.motion", 2, motion.verify,
                                capabilities=tuple(atom.AtomArchitecture.capabilities)))
    registry.register_pass(PassSpec("atom.track", "atom.schedule", "atom.motion",
                                    lambda x, ctx: Change(*motion.track(x, ctx.architecture))))
    registry.register_pass(PassSpec("atom.restore", "atom.motion", "atom.schedule",
                                    lambda x, ctx: Change(*motion.restore(x, ctx.architecture))))
    registry.register_pass(PassSpec("atom.reuse", "atom.motion", "atom.motion",
                                    lambda x, ctx: Change(*motion.reuse(x, ctx.architecture))))
    registry.register_pass(PassSpec("atom.count", "atom.motion", None,
                                    lambda x, ctx: motion.counts(x)))
    registry.register_pass(PassSpec(
        "atom.limit", "atom.motion", None,
        lambda x, ctx: motion.enforce(ctx.analyses["atom.count"], ctx.options),
        requires=("atom.count",), check_options=motion.validate_options))
    registry.register_architecture(device)
    return registry.plan(recipe)
