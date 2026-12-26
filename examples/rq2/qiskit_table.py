"""Alternative V3 implementation: local transitions instead of a prefix template."""
from copy import copy
from qiskit.passmanager import GenericPass, MultiStagePassManager
from mlirq_qiskit.models import atom
from rq1.qiskit_host import Transform, stages
from . import motion


class Analysis(GenericPass):
    def __init__(self, options=None):
        super().__init__()
        self.options = options

    def run(self, value):
        if self.options is None:
            self.property_set["atom.count"] = motion.counts(value)
        else:
            stats = self.property_set["atom.count"]
            self.property_set["atom.limit"] = motion.enforce(stats, self.options)
        return value


def configured(device, recipe):
    if (set(recipe) != {"version", "architecture", "input", "steps", "output"}
            or type(recipe["version"]) is not int or recipe["version"] != 1
            or recipe["architecture"] != device.name or recipe["input"] != "portable.logical"):
        raise ValueError("Invalid pipeline")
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
    steps = recipe["steps"]
    if len(steps) < 2 or steps[0] != {"pass": "portable.manifest"}:
        raise ValueError("Missing manifest")
    tasks = {"manifest": base["manifest"]}
    current, fresh = recipe["input"], False
    for i, step in enumerate(steps[1:]):
        name = step["pass"]
        if current == "atom.motion" and step == {"pass": "atom.count"}:
            task, fresh = Analysis(), True
        elif fresh and name == "atom.limit" and set(step) == {"pass", "options"}:
            motion.validate_options(step["options"])
            task = Analysis(dict(step["options"]))
        elif name in edges and set(step) == {"pass"} and edges[name][0] == current:
            _, current, task = edges[name]
            fresh = False
            # Make a fresh pass instance for repeated transforms.
            task = copy(task)
        else:
            raise ValueError("Incompatible step")
        tasks[f"stage_{i}"] = task
    if current != recipe["output"]:
        raise ValueError("Wrong output")
    return MultiStagePassManager(**tasks)
