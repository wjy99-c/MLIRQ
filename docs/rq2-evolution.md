# RQ2 pilot: how do the hosts change as requirements evolve?

Starting from the configurable hosts of [RQ1](rq1-qiskit.md), evolve one
neutral-atom workflow. The ion workload remains a regression control.
This is one constructed history, not a new architecture per release or
an experiment with human developers.

## Reproduce

Use a full checkout of this PR, Python 3.12, Qiskit 2.5.2 and NumPy 2.5.5.
No account, native executable or hardware is required.

```sh
python -m pip install -e . 'qiskit==2.5.2' 'numpy==2.5.5'
python examples/replay-evolution.py --output results/evolution
python -m unittest discover -s test/python -p test_evolution.py -v
```

The [replayer](../examples/replay-evolution.py) uses local Git objects for
each revision, verifies their hashes, and runs each driver in a separate
process. A shallow or squashed checkout without those commits needs the
study archive's `--snapshots versions` option. The snapshots are checked
against the same digests. For the final stage alone use
`python examples/evaluate-evolution.py --output results/latest`.
Every output directory must be new.

## Development sequence

| Version | Commit | New requirement |
|---|---|---|
| V0 | 9f90da3d4ac0 | Frozen RQ1 configurable pipelines |
| V1 | f271f96f74ff | Stop at a motion IR; restore the original event stream |
| V2 | 2f502e173af6 | Eliminate redundant return trips and rebuild the motion index |
| V3 | 649e6df967ed | Require a current move-count analysis before checking a per-atom bound |

Both paths call [the same physical functions](../examples/rq2/motion.py).
The V1 index maps atom IDs to event positions. V2 removes an immediate
return to storage and departure to the identical site only if the two
moves are consecutive, inverse, and contiguous in time. No gate, other
move or idle interval may intervene. It retimes the suffix and replays
the physical model. V3 bounds the maximum number of moves **per atom**,
not total traffic. A rewrite invalidates previous counts. Both planners
reject stale or missing analyses before execution; recomputing allows a
valid plan. See [tests](../test/python/test_evolution.py).

## Integration results

| Version | MLIRQ lines (+ / -) | Qiskit lines (+ / -) | MLIRQ / Qiskit tokens | Shared motion lines |
|---|---:|---:|---:|---:|
| V0 | 57 | 59 | 498 / 569 | 0 |
| V1 | 65 (+9 / -1) | 70 (+13 / -2) | 606 / 704 | 23 |
| V2 | 67 (+2 / -0) | 74 (+5 / -1) | 639 / 751 | 46 |
| V3 | 73 (+6 / -0) | 103 (+35 / -6) | 711 / 946 | 58 |

We follow the RQ1 line and token rules. At each step replace the previous
host entry file with its successor, retaining the unmodified supporting
adapters. The RQ1 files stay on disk for reproduction and are not double
counted. Added/removed are source-line differences using SequenceMatcher
on stripped lines after removing blanks, comments and standalone strings.
A replacement counts as one removal plus one addition. This is a comparison
between implementations, not raw Git churn. One adapter file changes per
host per milestone. The existing MLIRQ planner (191 lines), Qiskit SDK,
498 shared model lines, new common motion logic, data, tests and experiment
drivers are excluded. The old core file is fingerprinted and unchanged.

The 16 versus 44 net added lines are concentrated in V3. MLIRQ already
had analysis invalidation and option validation. Qiskit uses GenericPass,
PropertySet, explicit freshness tracking and preflight in this particular
adapter. A second [table-driven Qiskit endpoint](../examples/rq2/qiskit_table.py)
takes 97 lines (935 tokens including the original fixed host) and reproduces
the same case and budget CSVs. It is an alternative endpoint, not a second
history. These are neither minimum code sizes nor evidence about developer
time. Including the entire MLIRQ core would give 264 lines at V3; this
pilot does not establish that its initial cost has been recovered.

## Behavioral results

All 24 inputs on each of the two original models retain the M4 output
digests. V1, V2 and V3 respectively rerun 48, 96 and 120 earlier cases
with no payload changes. Previously produced motion indices are also
checked. Counts across releases overlap. In V3 the five paths are original
ion, original atom, motion view, restored schedule and optimized schedule.
The V3 driver checks restored physical outputs, logical operators up to
global phase and measurement destinations. The reused output has its own
V2 reference; it is expected to differ from M4.

Across the 24 original atom inputs the pass reduced 312 moves to 284.
Five star inputs changed. Both hosts use the same optimization, so the
saving is not a performance difference between them.

| Per-atom cap | 0 | 2 | 4 | 6 | 8 | 10 |
|---|---:|---:|---:|---:|---:|---:|
| Original schedules admitted / 24 | 0 | 3 | 19 | 21 | 22 | 24 |
| Reused schedules admitted / 24 | 0 | 8 | 23 | 24 | 24 | 24 |

The sweep is exploratory. These are synthetic policy settings, not
device specifications. The budget oracle counts moves directly from
serialized events instead of the trajectory index. A qualifying result
must preserve the expected bytes; an over-budget case must fail with the
specific policy error. All 288 decisions matched on both hosts.

See `effort.csv`, `regressions.csv`, `sensitivity.json`, and per-version
outputs. `v3/budgets.csv` lists each policy decision; `v3/cases.csv`
has per-circuit error and resource data. The three new behaviors exercise
one serial model and one order of changes. No vendor or QPU claim follows.
