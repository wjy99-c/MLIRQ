"""MLIRQ uses the production registrations and recipe planner."""
from mlirq_qiskit.pipeline import Registry, register_portable
from mlirq_qiskit.pipeline.atom import register_atom
from mlirq_qiskit.pipeline.ion import register_ion


def configured(device, recipe):
    registry = Registry()
    register_portable(registry)
    register_ion(registry)
    register_atom(registry)
    registry.register_architecture(device)
    return registry.plan(recipe)
