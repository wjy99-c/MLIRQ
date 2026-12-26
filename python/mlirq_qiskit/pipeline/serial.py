"""Shared registration for linear, three-stage offline models."""
from .core import Change, IRSpec, PassSpec
from .portable import PORTABLE


def _transform(apply, first):
    def run(value, ctx):
        if first:
            key = ctx.analyses["portable.manifest"]["source_sha256"]
            return Change(*apply(value, ctx.architecture, key))
        return Change(*apply(value, ctx.architecture))

    return run


def register_serial(registry, capabilities, stages):
    """Each stage supplies its pass name, output IR, algorithm and validator."""
    source = PORTABLE
    for level, (name, output, apply, verify) in enumerate(stages, 1):
        registry.register_ir(IRSpec(output, level, verify, capabilities=tuple(capabilities)))
        requires = ("portable.manifest",) if level == 1 else ()
        registry.register_pass(PassSpec(name, source, output, _transform(apply, level == 1),
                                        requires=requires))
        source = output
