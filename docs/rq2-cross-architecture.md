# RQ2: extending both hosts to ion placement and superconducting timing

Can a host that already handles the [atom experiment](rq2-evolution.md)
absorb two more requirements without modifying its core? Both hosts
retain the earlier inputs and use the same physical algorithms.

## Reproduce

From a full checkout containing the V4 commit, use Python 3.12 (tested
with 3.12.16) and a fresh output directory. No account, device execution
or native build is needed.

```sh
python -m pip install -e . 'qiskit==2.5.2' 'qiskit-ibm-runtime==0.47.0' 'numpy==2.5.5'
python examples/evaluate-cross-architecture.py --output results/cross
python -m unittest discover -s test/python -p test_cross_architecture.py -v
```

For offline archive replay use the included snapshots with
`--snapshots versions` instead of Git history. The runner verifies the
V3, V4 and V5 adapter digests. The common ion code is identical at V4
and V5. The V3 label below denotes the smaller, table-driven endpoint
in the RQ2 pilot, not the original 103-line implementation.

| Stage | Revision | MLIRQ lines (+/-) | Qiskit lines (+/-) | MLIRQ/Qiskit tokens |
|---|---|---:|---:|---:|
| V3: atom policy | da68f72693c5 | 73 | 97 | 711 / 935 |
| V4: ion assignment and ZZ budget | cb24a0ae669b | 82 (+10/-1) | 106 (+24/-15) | 832 / 1086 |
| V5: physical QPY and CZ timing | 0e4d441f8fd6 | 95 (+14/-1) | 121 (+26/-11) | 1032 / 1237 |

The [ledger](../examples/rq2/history.py) replaces each entry module with
its successor and retains its supporting adapters. Old files remain in
the repository to keep past runs reproducible. The metrics use the
pilot's nonblank source lines (excluding comment-only lines and standalone
strings), Python tokens and SequenceMatcher over stripped lines. This is
not Git churn. Additions plus removals were 26 vs 76, including refactoring
the table-driven host to generalize analyses and select two input types.
Net additions were 22 vs 24 lines and 321 vs 302 tokens. The 24-line gap
at V3 accounts for most of the 26-line gap at V5. The two new requirements
alone do not establish a consistent size advantage or programmer effort.

We exclude common physical algorithms (45 ion and 113 timing lines in
addition to the earlier models), the unchanged 191-line MLIRQ planner,
SDKs, drivers, tests and data. Shared code includes target validation,
schedule checks and native ion lowering. See `files.json` and `effort.csv`.
These are adapters in the examples directory, not changes to the
production registry defaults or evidence of a hardware speedup.

## V4: two hypothetical ion profiles

The same 24 inputs and physical ion order [4, 0, 3, 2, 6, 5] are used
twice. Flag either the first two or last two physical ions as sensitive.
The policy limits the maximum number of ZZ gates incident on any flagged
ion. Each logical CX or CZ produces one ZZ. The assignment pass gives the
highest-degree wires to unrestricted ions first and keeps the baseline
layout on a tie. After decoding the native JSON, the oracle recounts
physical ZZ operands and enumerates every injective placement to check
the minimum attainable peak. The decoder checks the physical readout
mapping and the operator up to global phase.

| Sensitive IDs | Sum of per-circuit peaks | Improved | Admitted at cap 1 |
|---|---:|---:|---:|
| 4, 0 | 54 to 9 | 24/24 | 4 to 24 |
| 5, 6 | 16 to 9 | 6/24 | 19 to 24 |

This moves work away from named ions; it does not reduce the total ZZ count.
A prefix assignment disproportionately hits the first pair. Neither
profile is a vendor calibration.

## V5: post-Qiskit timing

The [timing model](../examples/rq2/sc_timing.py) extracts sites 0 through 5,
the directed CZ edges, RZ/SX/X, measurement and durations from the
fingerprinted offline FakeFez target. Qiskit maps once with optimization
level 1, identity initial layout, basic routing and seed 17. Both hosts
consume the same physical QPY. The extra IR associates integer start and
end ticks with those instruction indices. It leaves QPY bytes unchanged.
This separate timing record is not a submitted pulse schedule.

We posit that (0,1)/(2,3), (1,2)/(3,4) and (2,3)/(4,5) must not execute
CZ simultaneously, ignoring edge orientation. The rule is synthetic,
not measured IBM crosstalk or a QRisk catalog. The baseline issues each
operation as soon as its wires are ready. The pass instead finds the
first open interval around previously placed conflicting CZs and
propagates delays. The serialized record is checked against the device,
instruction identities, dependencies and durations. The independent
policy oracle intersects occupied tick sets on the line. Touching
half-open intervals do not overlap.

| Cohort | Affected | Overlaps | Sum of completion times, including readout (4 ns ticks) |
|---|---:|---:|---:|
| Original 24 | 1/24 | 1 to 0 | 13812 to 13839 |
| Constructed 6 | 4/6 | 12 to 0 | 2664 to 2856 |

Only random-5 changed in the original suite (1005 to 1032 ticks). The
six controls use one or three rounds of neighboring, distant, or chained
disjoint CZs. The two distant controls did not change. Keep these rows
separate; they cannot estimate prevalence in application workloads.

## Reading the output

- `inputs/` has 30 logical and 30 physical QPY files.
- `v5/{legacy,ion_4_0,ion_5_6,sc}/` contains per-host results, cases
  and decisions. The new policies use caps 0 through 5; legacy atom caps
  are 0, 2, 4, 6, 8, 10. Each expected rejection must have the policy's
  exception type. Admitted outputs must preserve the uncapped bytes.
- V5 has 120 legacy + 96 ion + 60 timing comparisons, and 288 + 576 + 360
  policy decisions. These count paired host runs, not independent inputs.
  Earlier replay rows overlap and are not additional samples.
- The legacy driver checks the original references on each revision;
  V4/V5 legacy CSVs must match V3. Both ion result and decision CSVs
  must match across V4 and V5. Tests reject missing or stale analyses,
  invalid options, wrong hardware passes and corrupted timing records.
- All effects above are common to both adapters. There is no estimate
  of development time, device fidelity or real execution time.
