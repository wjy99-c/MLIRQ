"""Fixed, verified Qiskit stages. No MLIRQ planner, passes, or context."""
from qiskit.passmanager import GenericPass, MultiStagePassManager

from mlirq_qiskit.models import atom, ion
from mlirq_qiskit.models.portable import manifest


class Manifest(GenericPass):
    def run(self, circuit):
        self.property_set["portable.manifest"] = manifest(circuit)
        return circuit


class Transform(GenericPass):
    def __init__(self, device, name, apply, verify, needs_source=False):
        super().__init__()
        self.device = device
        self.key = name
        self.apply = apply
        self.verify = verify
        self.needs_source = needs_source

    def run(self, value):
        if self.needs_source:
            key = self.property_set["portable.manifest"]["source_sha256"]
            result, metrics = self.apply(value, self.device, key)
        else:
            result, metrics = self.apply(value, self.device)
        self.verify(result, self.device)
        self.property_set[self.key] = metrics
        return result


def ion_stages(device):
    return dict(manifest=Manifest(),
                assign=Transform(device, "ion.assign", ion.assign, ion.verify_assignment, True),
                lower=Transform(device, "ion.lower", ion.lower, ion.verify_native),
                emit=Transform(device, "ion.emit", ion.emit, ion.parse))


def atom_stages(device):
    return dict(manifest=Manifest(),
                place=Transform(device, "atom.place", atom.place, atom.verify_placement, True),
                schedule=Transform(device, "atom.schedule", atom.schedule, atom.replay),
                emit=Transform(device, "atom.emit", atom.emit, atom.parse))


def stages(device):
    if isinstance(device, ion.IonArchitecture):
        return ion_stages(device)
    if isinstance(device, atom.AtomArchitecture):
        return atom_stages(device)
    raise ValueError("Unsupported model")


def fixed(device):
    return MultiStagePassManager(**stages(device))
