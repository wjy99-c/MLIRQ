"""A host application extending MLIRQ without editing the compiler."""
from dataclasses import dataclass
import json
from pathlib import Path

from qiskit import QuantumCircuit
from qiskit.circuit import Measure
from qiskit.circuit.library import HGate, CXGate
from qiskit.transpiler import Target, InstructionProperties

from mlirq_qiskit.pipeline import (
    BOUND, PHYSICAL, BoundCircuit, Change, IRSpec, PassSpec,
    QiskitArchitecture, Registry, register_qiskit, verify_bound,
)


def architecture(name, links):
    """Illustrative devices; durations are synthetic seconds."""
    target = Target(num_qubits=3)
    for op, ns in ((HGate(), 25), (Measure(), 800)):
        target.add_instruction(op, {(i,): InstructionProperties(duration=ns * 1e-9)
                                    for i in range(3)})
    target.add_instruction(CXGate(), {edge: InstructionProperties(duration=200e-9)
                                      for edge in links})
    return QiskitArchitecture(name, "example-1", target)


def check_budget(options):
    if set(options) != {"limit"} or type(options["limit"]) is not int or options["limit"] < 1:
        raise ValueError("Specify a positive integer limit")


def capacity(circuit, ctx):
    active = ctx.analyses["physical.resources"]["active"]
    if len(active) > ctx.options["limit"]:
        raise ValueError("Physical footprint exceeds the job's allocation")
    return {"used": len(active), "limit": ctx.options["limit"]}


@dataclass(frozen=True)
class LinkIR:
    """An alternative L2 view that indexes entangling operations by edge."""
    program: BoundCircuit
    edges: tuple


def edge_index(program):
    return tuple((i, op.qubits) for i, op in enumerate(program.instructions) if op.name == "cx")


def verify_links(value, device):
    if not isinstance(value, LinkIR):
        raise ValueError("Invalid link view")
    verify_bound(value.program, device)
    if value.edges != edge_index(value.program):
        raise ValueError("Stale entangling-gate index")


def register_lab(registry):
    chain = [(0, 1), (1, 0), (1, 2), (2, 1)]
    registry.register_architecture(architecture("lab.chain", chain))
    registry.register_architecture(architecture("lab.mesh", chain + [(0, 2), (2, 0)]))
    registry.register_pass(PassSpec("lab.capacity", PHYSICAL, None, capacity,
                                    requires=("physical.resources",), check_options=check_budget))
    registry.register_ir(IRSpec("lab.links", 2, verify_links, capabilities=("qiskit.target",)))
    registry.register_pass(PassSpec("lab.index", BOUND, "lab.links",
                                    lambda program, ctx: Change(LinkIR(program, edge_index(program)))))


if __name__ == "__main__":
    registry = Registry()
    register_qiskit(registry)
    register_lab(registry)
    config = json.loads((Path(__file__).parent / "pipelines/portable.json").read_text())
    program = QuantumCircuit(3, 3)
    program.h(0)
    program.cx(0, 1)
    program.cx(1, 2)
    program.measure(range(3), range(3))
    for device in ("lab.chain", "lab.mesh"):
        config["architecture"] = device
        result = registry.plan(config).run(program)
        # Choose a different output by changing only the recipe.
        links = registry.plan({**config, "output": "lab.links",
                               "steps": config["steps"][:-2] + [{"pass": "lab.index"}]}).run(program)
        print(device, result.value.circuit().count_ops(), links.value.edges)

