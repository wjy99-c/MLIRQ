# Benchmarks containing the historical QRisk patterns

Generate without an account or QPU jobs:

```sh
for backend in ibm_fez ibm_marrakesh; do
  .venv/bin/python -m mlirq_qiskit.experiments.pattern_benchmarks \
    --backend "$backend" --output "hardware-runs/pattern-benchmarks/$backend"
done
```

Add `--mlirq-opt build/bin/mlirq-opt` to run the actual native optimizer on
every saved input and independently check equivalence. CI does this for all
30 constructed positive/control pairs across both backends and two Qiskit
versions. The generator itself uses IBM fake Target snapshots, not live
calibrations, and never submits jobs.

## Separate experimental groups

**Natural, catalog-conditioned search.** For each backend, the default search
enumerates 240 seeds, Grover with varying marked states/iterations, inverse
QFT with varying input preparation, and seeded Clifford+T circuits, at Qiskit
optimization levels 0–3 (2,880 candidates). Width is 3–5 and the initial layout
is the corresponding prefix of `[2,3,4,16,17]`. No native motif is inserted
in these circuits. Exact instruction-identical candidates are deduplicated.
The first 15 matching and first 5 no-match inputs in the declared traversal
are retained. All candidates and counts, including duplicates and misses,
are in `search.json`. This is exploratory selection conditioned on a known
catalog, not an untouched held-out test set or an estimate of prevalence.
It may find zero matches; that is reported, not replaced with constructed hits.

The initial Qiskit 2.5.2 / Runtime 0.47.0 full search found zero matches:
2,105 unique no-match circuits on Fez and 1,961 on Marrakesh. These are
offline structural counts, not hardware results. The constructed groups
below therefore supply the current positive inputs.

**Constructed mechanism benchmarks.** Each backend gets 15 different random
two-qubit preparation/readout contexts around its exact historical native
motif, repeated 1, 2 or 4 times. Contexts are compiled by Qiskit before native
motif insertion. These are explicitly assembled native circuits, not claimed
to arise naturally from whole-program Qiskit compilation. For each positive,
an equivalent no-match control reorders a pair of commuting motif operations.
The checker verifies phase-sensitive unitary equality, measurement behavior,
metadata preservation, supported Target instructions, positive matches, and
zero control matches. The control is a constructed reference, not an MLIRQ
result. Native results, when requested, are separate under `optimized/`.

`constructed/study/` contains 15 positives plus the first 5 equivalent controls
for the reduced 20-input/backend study. All 15 control partners are also saved
under `constructed/control/`. Pair IDs/seeds and repetition counts are recorded
in `constructed.json`; repetitions of the same motif are not independent
hardware observations. QPY preserves physical identity; QASM is included for
inspection. QPY metadata retains the constructed label through the input
adapter so these inputs cannot silently enter the independent-workload group.

## Prepare a hardware mechanism study

After local account setup, against a real backend Target:

```sh
.venv/bin/python -m mlirq_qiskit.experiments.hardware prepare \
  --account-name mlirq --backend ibm_fez --window w1 --include-fixtures \
  --input-dir hardware-runs/pattern-benchmarks/ibm_fez/constructed/study \
  --config hardware-runs/pattern-benchmarks/ibm_fez/mechanism-config.json \
  --output hardware-runs/mechanism-fez-w1
```

Preparation revalidates the physical circuits and all method outputs against
the real Target. Do not retranspile the assembled circuits before MLIRQ: that
would change the treatment and may erase the intended motifs. If the backend
no longer supports the pattern's physical gates, preparation must fail.

Use the shared ledger and explicit submit/run commands from
[the one-hour guide](hardware-one-hour.md), using these mechanism run paths.
Both backends and all later windows must share that ledger. The generated
configuration keeps four methods, 4,096 shots and two repetitions. Later
windows use `--reuse-inputs-from`, the same mechanism configuration and
`--include-fixtures`. Do not run this study *in addition to* another full
campaign under a separate ledger while claiming the same one-hour budget.

Historical pattern membership is not proof of current hardware harm. A useful
result may be positive, neutral or harmful. Report this as a constructed
mechanism study separately from naturally occurring workload evidence; it
cannot alone establish broad end-to-end benefits.
