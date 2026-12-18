"""MLIRQ uses the production registrations and recipe planner."""
from mlirq_qiskit.models import atom
from mlirq_qiskit.pipeline import Change, IRSpec, PassSpec, Registry, register_portable
from mlirq_qiskit.pipeline.atom import register_atom
from mlirq_qiskit.pipeline.ion import register_ion

from . import ion_load, motion, sc_timing as sc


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
    if isinstance(device, ion_load.LoadProfile):
        registry.register_pass(PassSpec("ion.balance", "ion.mapped", "ion.mapped",
                                        lambda x, ctx: Change(*ion_load.balance(x, ctx.architecture))))
        registry.register_pass(PassSpec("ion.load", "ion.mapped", None,
                                        lambda x, ctx: ion_load.counts(x, ctx.architecture)))
        registry.register_pass(PassSpec(
            "ion.limit", "ion.mapped", None,
            lambda x, ctx: ion_load.enforce(ctx.analyses["ion.load"], ctx.options),
            requires=("ion.load",), check_options=ion_load.validate_options))
    if isinstance(device, sc.Slice):
        registry.register_ir(IRSpec("sc.native", 1, sc.read, capabilities=("sc.timing",)))
        registry.register_ir(IRSpec("sc.timed", 2, sc.verify, capabilities=("sc.timing",)))
        registry.register_pass(PassSpec("sc.schedule", "sc.native", "sc.timed",
                                        lambda x, ctx: Change(*sc.schedule(x, ctx.architecture))))
        registry.register_pass(PassSpec("sc.separate", "sc.timed", "sc.timed",
                                        lambda x, ctx: Change(*sc.separate(x, ctx.architecture))))
        registry.register_pass(PassSpec("sc.conflicts", "sc.timed", None,
                                        lambda x, ctx: sc.counts(x, ctx.architecture)))
        registry.register_pass(PassSpec(
            "sc.limit", "sc.timed", None,
            lambda x, ctx: sc.enforce(ctx.analyses["sc.conflicts"], ctx.options),
            requires=("sc.conflicts",), check_options=sc.validate_options))
    registry.register_architecture(device)
    return registry.plan(recipe)
