"""Table-driven adapter, extended from the compact V3 endpoint."""
from copy import copy
from qiskit.passmanager import GenericPass, MultiStagePassManager
from mlirq_qiskit.models import atom, ion
from rq1.qiskit_host import Transform, stages
from . import ion_load, motion, sc_timing as sc


class Analysis(GenericPass):
    def __init__(self, key, compute):
        super().__init__()
        self.key, self.compute = key, compute

    def run(self, value):
        self.property_set[self.key] = self.compute(value, self.property_set)
        return value


def limit(key, module, options):
    module.validate_options(options)
    snapshot = dict(options)
    return Analysis(key.split(".")[0] + ".limit",
                    lambda _, props: module.enforce(props[key], snapshot))


def portable_edges(device, steps):
    base = stages(device)
    labels = (("atom.placed", "atom.schedule", "atom.json") if "place" in base
              else ("ion.mapped", "ion.native", "ion.json"))
    inputs = ("portable.logical", *labels[:2])
    edges = {task.key: (src, dst, task) for task, src, dst in
             zip(list(base.values())[1:], inputs, labels)}
    for name, src, dst, run, verify in (
        ("atom.track", "atom.schedule", "atom.motion", motion.track, motion.verify),
        ("atom.reuse", "atom.motion", "atom.motion", motion.reuse, motion.verify),
        ("atom.restore", "atom.motion", "atom.schedule", motion.restore, atom.replay),
    ):
        edges[name] = (src, dst, Transform(device, name, run, verify))
    if isinstance(device, ion_load.LoadProfile):
        task = Transform(device, "ion.balance", ion_load.balance, ion.verify_assignment)
        edges[task.key] = ("ion.mapped", "ion.mapped", task)
    if len(steps) < 2 or steps[0] != {"pass": "portable.manifest"}:
        raise ValueError("Missing manifest")
    return edges, {"manifest": base["manifest"]}, steps[1:]


def configured(device, recipe):
    physical = isinstance(device, sc.Slice)
    entry = "sc.native" if physical else "portable.logical"
    if (set(recipe) != {"version", "architecture", "input", "steps", "output"}
            or type(recipe["version"]) is not int or recipe["version"] != 1
            or recipe["architecture"] != device.name or recipe["input"] != entry):
        raise ValueError("Invalid pipeline")
    steps = recipe["steps"]
    if physical:
        if not steps:
            raise ValueError("Empty pipeline")
        edges = {key: (src, "sc.timed", Transform(device, key, run, sc.verify))
                 for key, src, run in (("sc.schedule", "sc.native", sc.schedule),
                                       ("sc.separate", "sc.timed", sc.separate))}
        tasks = {}
    else:
        edges, tasks, steps = portable_edges(device, steps)
    current, fresh = entry, None
    for i, step in enumerate(steps):
        name = step["pass"]
        if current == "atom.motion" and step == {"pass": "atom.count"}:
            fresh = name
            task = Analysis(name, lambda x, _: motion.counts(x))
        elif (current == "ion.mapped" and isinstance(device, ion_load.LoadProfile)
              and step == {"pass": "ion.load"}):
            fresh = name
            task = Analysis(name, lambda x, _: ion_load.counts(x, device))
        elif current == "sc.timed" and step == {"pass": "sc.conflicts"}:
            fresh = name
            task = Analysis(name, lambda x, _: sc.counts(x, device))
        elif fresh and set(step) == {"pass", "options"} and name == fresh.split(".")[0] + ".limit":
            module = {"atom.count": motion, "ion.load": ion_load, "sc.conflicts": sc}[fresh]
            task = limit(fresh, module, step["options"])
        elif name in edges and set(step) == {"pass"} and edges[name][0] == current:
            _, current, task = edges[name]
            fresh = None
            # Make a fresh pass instance for repeated transforms.
            task = copy(task)
        else:
            raise ValueError("Incompatible step")
        tasks[f"stage_{i}"] = task
    if current != recipe["output"]:
        raise ValueError("Wrong output")
    return MultiStagePassManager(**tasks)
