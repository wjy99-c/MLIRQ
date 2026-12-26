"""Optional preflight for the two version-1 recipes and their L1/L2 prefixes."""
from qiskit.passmanager import MultiStagePassManager

from .qiskit_host import stages


def configured(device, recipe):
    if (set(recipe) != {"version", "architecture", "input", "steps", "output"}
            or type(recipe["version"]) is not int or recipe["version"] != 1
            or recipe["architecture"] != device.name or recipe["input"] != "portable.logical"):
        raise ValueError("Wrong version, device or input")
    available = stages(device)
    outputs = (("ion.mapped", "ion.native", "ion.json") if "assign" in available
               else ("atom.placed", "atom.schedule", "atom.json"))
    length = outputs.index(recipe["output"]) + 2
    selected = dict(list(available.items())[:length])
    expected = ["portable.manifest", *(task.key for name, task in selected.items()
                                       if name != "manifest")]
    if recipe["steps"] != [{"pass": name} for name in expected]:
        raise ValueError("Missing or incompatible stage")
    return MultiStagePassManager(**selected)
