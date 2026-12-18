"""Preflight and stage selection for the evolving set of workflows."""
from qiskit.passmanager import GenericPass, MultiStagePassManager

from mlirq_qiskit.models import atom
from rq1.qiskit_host import Transform, stages

from . import motion


class Count(GenericPass):
    key = "atom.count"

    def run(self, value):
        self.property_set[self.key] = motion.counts(value)
        return value


class Limit(GenericPass):
    key = "atom.limit"

    def __init__(self, options):
        super().__init__()
        motion.validate_options(options)
        self.options = dict(options)

    def run(self, value):
        self.property_set[self.key] = motion.enforce(self.property_set["atom.count"], self.options)
        return value


def configured(device, recipe):
    if (set(recipe) != {"version", "architecture", "input", "steps", "output"}
            or type(recipe["version"]) is not int or recipe["version"] != 1
            or recipe["architecture"] != device.name or recipe["input"] != "portable.logical"):
        raise ValueError("Wrong version, device or input")
    available = stages(device)
    outputs = (("ion.mapped", "ion.native", "ion.json") if "assign" in available
               else ("atom.placed", "atom.schedule", "atom.json"))
    if "place" in available and len(recipe["steps"]) >= 4:
        if recipe["steps"][3] == {"pass": "atom.track"}:
            emit = available.pop("emit")
            available["track"] = Transform(device, "atom.track", motion.track, motion.verify)
            outputs = (*outputs[:2], "atom.motion")
            fresh = False
            for i, step in enumerate(recipe["steps"][4:]):
                if step == {"pass": "atom.reuse"}:
                    task = Transform(device, "atom.reuse", motion.reuse, motion.verify)
                    fresh = False
                elif step == {"pass": "atom.count"}:
                    task = Count()
                    fresh = True
                elif step.get("pass") == "atom.limit" and fresh:
                    task = Limit(step.get("options", {}))
                else:
                    break
                available[f"motion_{i}"] = task
                outputs += ("atom.motion",)
            available["restore"] = Transform(device, "atom.restore", motion.restore, atom.replay)
            available["emit"] = emit
            outputs += ("atom.schedule", "atom.json")
    length = len(recipe["steps"])
    if not 2 <= length <= len(available) or outputs[length - 2] != recipe["output"]:
        raise ValueError("Incompatible output")
    selected = dict(list(available.items())[:length])
    expected = [{"pass": "portable.manifest"}]
    for task in list(selected.values())[1:]:
        step = {"pass": task.key}
        if isinstance(task, Limit):
            step["options"] = task.options
        expected.append(step)
    if recipe["steps"] != expected:
        raise ValueError("Missing or incompatible stage")
    return MultiStagePassManager(**selected)
