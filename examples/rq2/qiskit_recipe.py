"""Preflight and stage selection for the evolving set of workflows."""
from qiskit.passmanager import MultiStagePassManager

from mlirq_qiskit.models import atom
from rq1.qiskit_host import Transform, stages

from . import motion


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
            if recipe["steps"][4:5] == [{"pass": "atom.reuse"}]:
                available["reuse"] = Transform(device, "atom.reuse", motion.reuse, motion.verify)
                outputs += ("atom.motion",)
            available["restore"] = Transform(device, "atom.restore", motion.restore, atom.replay)
            available["emit"] = emit
            outputs += ("atom.schedule", "atom.json")
    length = len(recipe["steps"])
    if not 2 <= length <= len(available) or outputs[length - 2] != recipe["output"]:
        raise ValueError("Incompatible output")
    selected = dict(list(available.items())[:length])
    expected = ["portable.manifest", *(task.key for name, task in selected.items()
                                       if name != "manifest")]
    if recipe["steps"] != [{"pass": name} for name in expected]:
        raise ValueError("Missing or incompatible stage")
    return MultiStagePassManager(**selected)
