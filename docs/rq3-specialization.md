# Paper RQ3: composing QRisk with device-specific CZ scheduling

This is an **offline schedule experiment**. It uses recorded device durations
and explicitly hypothetical exclusion pairs. A prohibited overlap means two CZ
intervals on a named pair of physical edges have positive intersection. This
does not measure simultaneous-gate error, pulse concurrency or output fidelity.

### Run

From the repository root, with Python 3.12 and a fresh output directory:

```sh
python -m pip install -e . qiskit==2.5.2 numpy==2.5.5
export RAYON_NUM_THREADS=1 QISKIT_PARALLEL=FALSE PYTHONHASHSEED=0
python examples/evaluate-specialization.py --replay --output results/schedule-replay
```

For fresh QRisk compilation, [build the native executable](../README.md) and use:

```sh
export MLIRQ_OPT=build/bin/mlirq-opt
python -m unittest discover -s test/python -p test_crosstalk.py -v
python examples/evaluate-specialization.py --mlirq-opt "$MLIRQ_OPT" --output results/schedule-native
```

These commands do not contact IBM. The driver records every input and scheduled
output as QPY, plus per-arm reports, in `<snapshot>/<case>/`. Compare
`cases.csv` and `summary.json` first. Timings are in dt (4 ns for these models);
makespan includes readout. Exposure sums overlapping ticks **per forbidden pair**,
not the union of busy times. Summary values sum over cases without normalization.
Keep snapshot, cohort and policy separate.

### Integration

After registering Qiskit and a TimingArchitecture, call register_crosstalk.
A recipe can run `qrisk.mitigate` at the physical stage, then `target.bind`,
`sc.schedule` and `sc.exposure`. The L3 schedule records one start per bound
instruction. The verifier checks device/profile binding, alignment, dependencies,
durations, single-use readout, delay support and policy-specific exclusion rules.
The exporter materializes idle gaps as Qiskit Delay instructions in dt. Never
re-transpile the output and assume the timing is preserved. The native rewriter
consumes un-timed physical circuits, so C followed by P is rejected during
planning. It is not an alternative experimental treatment.

The scheduler visits instructions in input order. For each CZ it scans already
reserved intervals in chronological order and selects the first aligned gap
on the relevant edges. No new qubits, gate substitutions or remapping.
It is greedy, not a minimum-makespan solver. Barriers synchronize only their
specified wires. The model omits frame changes, controller scheduling, pulse
shapes, multiplexed measurement constraints and analog noise.

### Inputs and controls

- `examples/specialization/timing.json` projects twenty saved submission
  snapshots from December 4 and 14, 2026 (UTC) onto qubits 0 through 16.
  Each device/window entry lists five input SHA-256 digests. These copies
  agree on the retained durations, CZ connectivity and alignment. No error
  estimates enter the projection. The compiler sees this reduced target,
  not the full processor. Repeated snapshots are not independent samples.
- The synthetic Fez profile excludes CZ(1,2) with CZ(3,4); the synthetic
  Marrakesh profile excludes CZ(1,2) with CZ(3,16). These assumptions are
  chosen to exercise the QRisk wires. Do not cite them as IBM measurements.
- Mixed: combine 1, 2, 4, 8 or 16 copies of the three-wire target-switch
  block with independent CZ streams on (1,2) and (8,9). Remote controls
  move the first stream to (10,11). Both are constructed physical circuits.
  `blocks.json` records the common ten-instruction input and the two native
  output blocks from the [target-switch study](https://github.com/wjy99-c/MLIRQ/tree/49c77f68d80dda9366eb86abb8ebd96b2cfd254a).
  Replay uses those blocks in the two P arms. The native integration test
  checks the full resulting instruction lists with both additional streams,
  all five sizes, both controls and all four snapshots.
- Ordinary: the prior 24 inputs (GHZ, line, star, random) without forced
  placement. MaxCut: QAOA on a four-vertex path at depths 1, 2 and 4,
  fixed angles, all 15 simple length-three paths up to reversal in the
  reduced topology. Use Qiskit O3 and seed 17 for both cohorts. Neither
  contains an injected QRisk fragment. The driver checks for zero matches
  before using an identity reference. No cases are dropped.

### Six arms on each input

| Arm | Physical sequence | Scheduling policy |
|---|---|---|
| asap | Input | Earliest legal time, no exclusion |
| P | QRisk | Same as asap |
| C | Input | Avoid the device's declared pair |
| P+C | QRisk | Avoid the same pair |
| serial | Input | No two CZ gates overlap anywhere |
| swapped | Input | Avoid the other device's pair, keep local gate times |

For swapped, the inner pass report scores its own constraint. The CSV and
the separate evaluated fields in each JSON always score the intended pair.
An independent check reloads QPY, compares instructions, ideal operators on
active wires and classical destinations, then runs Qiskit's ASAPScheduleAnalysis
and recounts intersections. Delay is identity only for the ideal operator check.
QRisk counts describe the non-delay sequence before timing insertion.

### Interpreting the controls

The ordinary and remote cohorts measure how often the profile applies.
For MaxCut, compare the entire placement sweep as well as just the cases
with an original overlap. In the latter group, avoiding one forbidden pair
can cost as much time as serializing all CZs: a four-wire path has only
one pair of disjoint edges. Do not infer a speedup on exposed paths from
an aggregate reduction that comes from leaving the other paths alone.

In the mixed cohort, compare P with asap, and P+C with C. Even if both
objectives can be satisfied, the two optimizations need not interact.
The swapped rule is a test of physical specificity, not a noise model.
The 24 ordinary inputs and the layout sweeps are not estimates of the
frequency of crosstalk on an arbitrary workload.

Before considering an execution benefit, characterize simultaneous versus
separated CZs on specific edge pairs, include a duration-matched control,
freeze the profile and evaluate on separate circuits and dates. Measure
output distributions there, not just the statistic used for scheduling.

### Reference replay (Python 3.12.16, Qiskit 2.5.2)

Both dates yield the same case-level metrics. Report one date, not their
sum. Each entry under overlaps sums pairs over all cases. Costs sum the
estimated makespan over each cohort including readout, in dt.

| Cohort / model | Exposed | Overlaps asap / swapped / C | Makespan asap / C / serial |
|---|---:|---:|---:|
| Mixed, Fez | 5/5 | 39 / 31 / 0 | 3717 / 4370 / 6509 |
| Mixed, Marrakesh | 5/5 | 33 / 31 / 0 | 5384 / 5469 / 7712 |
| MaxCut, Fez | 3/45 | 14 / 14 / 0 | 30765 / 31063 / 35235 |
| MaxCut, Marrakesh | 3/45 | 14 / 14 / 0 | 45192 / 45275 / 47489 |

All five remote controls and all 24 ordinary cases per device had zero
initial exposure. On the five mixed inputs, P removes 31 active QRisk
matches per device and leaves the overlap count unchanged. C removes
overlaps while retaining all 31 matches. P+C removes both at the same
estimated cost as C. Across 79 cases, six arms and four device/window
snapshots all 1,896 outputs passed the QPY, ideal and timing checks.
These are offline checks, not 1,896 independent observations of hardware.
