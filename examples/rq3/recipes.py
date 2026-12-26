"""The same V5 pipeline and one-edit invalid variants for each device."""
from copy import deepcopy

# Prefix that produces the policy IR, rewrite, analysis, option and export path.
FLOW = {
    "atom": (["portable.manifest", "atom.place", "atom.schedule", "atom.track"],
             "atom.reuse", "atom.count", "max_moves", ["atom.restore", "atom.emit"]),
    "ion": (["portable.manifest", "ion.assign"], "ion.balance", "ion.load",
            "max_zz", ["ion.lower", "ion.emit"]),
    "sc": (["sc.schedule"], "sc.separate", "sc.conflicts", "max_overlaps", []),
}


def recipe(model, device, mode="clean"):
    prefix, rewrite, count, key, suffix = FLOW[model]
    # One count per runtime probe. Refresh is a separate valid planning control.
    middle = {"zero": [count], "clean": [rewrite, count],
              "refresh": [count, rewrite, count]}[mode]
    limit = {"pass": f"{model}.limit", "options": {key: 0 if mode == "zero" else 100}}
    steps = [*prefix, *middle, limit, *suffix]
    return dict(version=1, architecture=device.name,
                input="sc.native" if model == "sc" else "portable.logical",
                output="sc.timed" if model == "sc" else f"{model}.json",
                steps=[{"pass": x} if isinstance(x, str) else x for x in steps])


def invalid(model, device):
    clean = recipe(model, device)
    pos = len(FLOW[model][0])
    wrong = {"atom": "ion.balance", "ion": "sc.separate", "sc": "atom.reuse"}[model]
    for name in ("missing", "stale", "ir", "foreign", "negative", "output", "device"):
        cfg = deepcopy(clean)
        steps = cfg["steps"]
        if name == "missing":
            del steps[pos + 1]
        elif name == "stale":
            steps[pos], steps[pos + 1] = steps[pos + 1], steps[pos]
        elif name == "ir":
            # Move the count before the transform that establishes its input IR.
            steps.insert(pos - 1, steps.pop(pos + 1))
        elif name == "foreign":
            steps[pos] = {"pass": wrong}
        elif name == "negative":
            steps[pos + 2]["options"][FLOW[model][3]] = -1
        elif name == "output":
            cfg["output"] = cfg["input"]
        else:
            cfg["architecture"] += "_other"
        yield name, cfg
