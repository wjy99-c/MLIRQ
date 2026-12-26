"""Paired survival contrasts for equal-time CZ mirror probes."""
from __future__ import annotations

import csv
from datetime import datetime
from statistics import mean, median

from .common import digest, read_json, write_json
from .cz_probes import (BACKENDS, PAIRS, SEEDS, SHOTS, STAGES, VERSION, blocks,
                        load_plan, setting)
from ..pipeline.crosstalk import TimingArchitecture

MARGIN = 0.005
MIN_WINS = 11


def contrasts(plan, record):
    """Fail closed rather than silently drop incomplete or misordered quartet data."""
    stage = plan["stage"]
    if (plan["version"] != VERSION or plan["backend"] not in BACKENDS
            or plan["shots"] != SHOTS or digest(plan) != record["plan_sha256"]):
        raise ValueError("Unexpected protocol or counts for a different plan")
    order = [(pair, seed, arm) for pair, seed, arms in blocks(stage) for arm in arms]
    pairs = {}
    for key, row, counts in zip(order, plan["rows"], record["counts"], strict=True):
        if (key != (row["pair"], row["seed"], row["arm"])
                or not isinstance(counts, dict) or sum(counts.values()) != SHOTS
                or any(len(b) != 4 or set(b) - set("01") or type(n) is not int or n < 0
                       for b, n in counts.items())):
            raise ValueError("Bad block, outcome or shot total")
        pair, seed, arm = key
        pairs.setdefault((pair, seed), {})[arm] = counts.get(row["expected"], 0) / SHOTS
    rows = []
    for (pair, seed), rates in pairs.items():
        simultaneous = (rates["EE"] + rates["LL"]) / 2
        separated = (rates["EL"] + rates["LE"]) / 2
        rows.append(dict(backend=plan["backend"], stage=stage, pair=pair, seed=seed, **rates,
                         simultaneous=simultaneous, separated=separated,
                         gain=separated - simultaneous))
    return rows


def summarize(rows):
    result = {}
    for name in PAIRS:
        gains = [r["gain"] for r in rows if r["pair"] == name]
        if len(gains) != SEEDS:
            raise ValueError("Incomplete seed set")
        wins = sum(g > MARGIN for g in gains)
        result[name] = dict(mean_gain=mean(gains), median_gain=median(gains),
                            above_margin=wins, passes=wins >= MIN_WINS)
    return result


def choose(screen, confirm):
    # A distant signal is diagnostic, not a candidate. Withhold automatic
    # selection when a broad timing effect may explain both local contrasts.
    if any(stage["distant"]["passes"] for stage in (screen, confirm)):
        return [], "distant-control-flagged"
    selected = [name for name in ("path", "branch")
                if screen[name]["passes"] and confirm[name]["passes"]]
    return selected, "confirmed" if selected else "no-replicated-signal"


def analyze(root, backend):
    if backend not in BACKENDS:
        raise ValueError("Wrong backend")
    rows, stages, receipts = [], {}, []
    for stage in STAGES:
        folder = root / backend / stage
        if not (folder / "counts.json").exists():
            if stage == "screen":
                raise ValueError("Missing screen")
            break
        plan = load_plan(folder)
        data = read_json(folder / "counts.json")
        if plan["backend"] != backend or plan["stage"] != stage:
            raise ValueError("Mismatched device or stage")
        if (plan["live"], data["source"]) not in (
                (True, "ibm-runtime"), (False, "aer-negative-control")):
            raise ValueError("Invalid evidence source")
        if receipts and data["source"] != receipts[0]["source"]:
            raise ValueError("Cannot mix simulator and hardware evidence")
        if plan["live"]:
            ticket = read_json(folder / "ticket.json")
            if (ticket["status"] != "DONE" or not data["job_id"]
                    or any(ticket[k] != data[k] for k in ("job_id", "submitted", "plan_sha256"))
                    or datetime.fromisoformat(data["collected"]) <
                    datetime.fromisoformat(data["submitted"])):
                raise ValueError("Result and hardware ticket disagree")
        block = contrasts(plan, data)
        rows.extend(block)
        stages[stage] = summarize(block)
        receipts.append(data)
    report = dict(source=receipts[0]["source"], backend=backend, stages=stages,
                  min_wins=MIN_WINS, margin=MARGIN, protocol=VERSION, status="screen-only")
    if len(receipts) == 2:
        selected, reason = choose(stages["screen"], stages["confirm"])
        if plan["live"]:
            first, last = receipts
            if (first["job_id"] == last["job_id"] or
                    (datetime.fromisoformat(last["submitted"]) -
                     datetime.fromisoformat(first["collected"])).total_seconds() < 86400):
                raise ValueError("Confirmation is not independent in time")
            report.update(status=reason, job_ids=[x["job_id"] for x in receipts],
                          evidence_sha256=[digest(x) for x in receipts],
                          conflicts=[PAIRS[name] for name in selected])
        else:
            report.update(status="simulation-only", diagnostic=reason)
    with (root / backend / "contrasts.csv").open("w", newline="") as f:
        table = csv.DictWriter(f, fieldnames=list(rows[0]))
        table.writeheader()
        table.writerows(rows)
    write_json(root / backend / "summary.json", report)
    return report


def measured_architecture(root, name, target):
    """Recompute the profile from both count records; do not trust a hand-edited summary."""
    report = analyze(root, name)
    if report["source"] != "ibm-runtime" or report["status"] != "confirmed":
        raise ValueError("No confirmed hardware profile")
    confirmation = load_plan(root / name / "confirm")
    if setting(target) != confirmation["timing"]:
        raise ValueError("Target timings changed since confirmation")
    return TimingArchitecture(name, digest(report), target, profile=VERSION,
                              conflicts=tuple(tuple(map(tuple, p)) for p in report["conflicts"]))
