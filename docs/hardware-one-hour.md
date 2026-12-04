# Run the one-hour MLIRQ hardware study

This profile targets one hour of **cumulative QPU usage**, across two backends
and three separate calibration windows. Queue time and waiting for later
windows are additional elapsed time. Completion and statistical power depend
on available matching circuits and measured QPU usage.

## 1. Install and connect locally

Prefer running entirely in the browser? Use the
[GitHub-hosted hardware workflow](cloud-hardware.md) with repository Secrets;
no local Python or LLVM installation is needed.

Follow [the experiment setup](experiments.md#install-once) for LLVM/MLIR 18 and
the pinned Python dependencies. On your trusted computer/workstation:

```sh
bash scripts/setup-experiments.sh
.venv/bin/python scripts/ibm-account.py
```

Create an API key at <https://quantum.cloud.ibm.com> and copy the intended
instance CRN from **Instances**. The helper prompts for the CRN and then the
key in a **hidden terminal prompt**, saves an account named `mlirq`, and lists
accessible backends. It submits no circuits and does not overwrite accounts.
No IBM password is needed; do not put the API key in chat, Git, configurations,
or result files. Qiskit stores it in plaintext in its local credential store,
outside this repository. For an existing saved account:

```sh
.venv/bin/python scripts/ibm-account.py --check --name mlirq
```

Use that account name with `--account-name` below. Check the intended instance
has at least one hour available: the Open Plan's 10 minutes per rolling
28 days cannot cover this study in one allocation.

## 2. Check coverage without spending QPU time

To generate explicitly labeled inputs containing catalog patterns, see
[pattern benchmarks](pattern-benchmarks.md). That mechanism study uses its
own configuration and preserves constructed-input labels; it does not fill
the independent-workload quota below.

The profile samples **15 initially matching circuits and 5 no-match controls
per backend** using a fixed seed, before observing transformed outputs or
hardware outcomes. Instruction-identical inputs are deduplicated, ignoring
names/metadata. `selection.json` retains all candidate counts and decisions.
Report the two strata separately; their 15:5 ratio is not natural prevalence.

Check the generated pool without credentials or a native compiler:

```sh
.venv/bin/python -m mlirq_qiskit.experiments.hardware scan \
  --offline --backend ibm_fez --config experiments/configs/hardware-one-hour.json \
  --output hardware-runs/fez-coverage-check
```

The supplied profile was scanned with Qiskit 2.5.2 and the Runtime 0.47.0 fake
snapshots: **both Fez and Marrakesh had 0 matching circuits and 242 distinct
no-match circuits**. This is a coverage preflight, not a hardware result.
Scanning or preparation exits before creating any submittable plan. Supply held-out,
already compiled physical circuits with `--input-dir my-heldout/fez`, one per
QPY file, and a frozen backend-specific catalog with `--catalog` if needed.
Do not relabel constructed fixtures or discovery circuits as held-out inputs.
The original `--include-fixtures` workflow remains available for explicitly
labeled mechanism tests, separate from this profile.

Catalog backend names/physical qubits must match the selected device. If Fez
or Marrakesh is unavailable, use another accessible device with an applicable
catalog; changing only a catalog's backend name is not sufficient.

## 3. Prepare the first window (no QPU jobs)

```sh
.venv/bin/python -m mlirq_qiskit.experiments.hardware prepare \
  --account-name mlirq --backend ibm_fez --window w1 \
  --config experiments/configs/hardware-one-hour.json \
  --input-dir my-heldout/fez --output hardware-runs/fez-w1
```

Repeat for Marrakesh with its input directory and a new `marrakesh-w1` output.
Omit `--input-dir` only if the generated pool passed coverage on the real Target.
Use new output directories for preparation; resume existing plans with `run`.

Every input has two hardware repetitions, four methods (Qiskit, QRisk, random
legal reordering, MLIRQ), and 4,096 shots/method/repetition. Methods are prepared
once per input and grouped in one job, with randomized method and job order.
Exact small-circuit equivalence and Target legality are checked before
submission. Failed/ineligible extra baselines stay in `baseline-status.json`
and denominators; no silent substitution occurs.

Inspect `selection.json`, `plan.json`, baseline status files and the printed
usage estimate. Four eligible methods yield 40 jobs/backend/window, 240 jobs
and 3,932,160 shots across the entire study.

## 4. Initialize ONE shared budget and run a timing pilot

```sh
.venv/bin/python -m mlirq_qiskit.experiments.hardware budget \
  --output hardware-runs --budget-file hardware-runs/one-hour-budget.json

.venv/bin/python -m mlirq_qiskit.experiments.hardware submit \
  --account-name mlirq --output hardware-runs/fez-w1 \
  --budget-file hardware-runs/one-hour-budget.json --submit --max-jobs 3

.venv/bin/python -m mlirq_qiskit.experiments.hardware collect \
  --account-name mlirq --output hardware-runs/fez-w1
```

**`submit --submit` consumes QPU allocation.** Omit `--submit` for a preview.
Repeat collection after queued jobs finish. The pilot jobs are part of the
fixed main study and will not run again. Inspect usage before continuing;
do not select circuits based on favorable pilot effects.

## 5. Run/resume the remaining jobs

```sh
.venv/bin/python -m mlirq_qiskit.experiments.hardware run \
  --account-name mlirq --output hardware-runs/fez-w1 \
  --budget-file hardware-runs/one-hour-budget.json --submit
```

This collects results and submits bounded waves (10 jobs by default), polling
until finished or stopped by the budget. Rerun the same command after an
interruption. Every backend/window must use **the same ledger on one computer
or shared filesystem**. Never delete/reset it to resume. Initialization again
reports existing usage; a prepared run cannot switch its bound ledger identity.

The admission ceiling is **3,000 seconds actual plus reserved usage**, keeping
**600 seconds unused** toward the one-hour target. Pending jobs reserve their
full service `max_execution_time`; completed jobs settle to reported quantum
seconds. Failed jobs are charged when usage is available. Unknown usage and
uncertain submissions retain the full reservation. Reservations persist before
network submission. Per-job caps use current Target durations, reset and
repetition delay, with headroom. Service timeouts are approximate, so **this
is not an exact billing guarantee**. Other workloads outside the ledger are
not included. Job mode avoids idle session usage. DD and twirling are disabled.

No automatic paid retries occur. Resolve uncertain network submissions using
the tagged job and `attach` as described in [the hardware guide](experiments.md).
Failed/canceled/missing jobs remain visible in the results.
After a forced process termination, verify that no runner is still active
before removing a stale `submission.lock` or `<budget-file>.lock`. Preserve
the plan and ledger themselves, including every uncertain reservation.

## 6. Two later windows, with the same inputs

```sh
.venv/bin/python -m mlirq_qiskit.experiments.hardware prepare \
  --account-name mlirq --backend ibm_fez --window w2 \
  --config experiments/configs/hardware-one-hour.json \
  --reuse-inputs-from hardware-runs/fez-w1 --output hardware-runs/fez-w2
```

Pass the same `--catalog` if customized. This reuses original physical inputs
and identities against a fresh Target, without recompilation or re-selection.
Run with the same budget; repeat for `w3` and the second backend. Different
labels alone do not establish separate calibration windows: retain timestamps
and calibration snapshots from genuinely separate measurement periods.

```sh
.venv/bin/python -m mlirq_qiskit.experiments.hardware summarize \
  --runs hardware-runs/fez-w1 hardware-runs/fez-w2 hardware-runs/fez-w3 \
         hardware-runs/marrakesh-w1 hardware-runs/marrakesh-w2 hardware-runs/marrakesh-w3 \
  --output hardware-runs/one-hour-summary
```

Summaries retain harmful changes and missing jobs, separate methods/input
strata, average repetitions within circuits, and resample windows and circuit
IDs (shared across windows). Three windows and 20 circuits/backend support a
focused evaluation, with no guaranteed significance or broad coverage claim.
RQ1–RQ3 remain separate local experiments costing no QPU time.

Archive each whole run: `circuits/` has original and method-output QPY files;
`jobs/` has raw counts, metadata and usage; `plan.json` has ordering, IDs and
state. Preserve the shared ledger along with all runs.

## QRisk version change

The old `c51b860...` source is no longer available upstream. New runs pin
`cdd348fd54be72c27fc5aaa28b76b638fff63839`, checking SHA-256 for four unchanged
modules. The adapter calls `reduce_occurrences` once per pattern in catalog
order with `with_params=True`, a recorded seed and 500 steps/pattern, under
the existing worker timeout. This uses upstream qubit-timeline matching,
symmetric CZ and angle tolerance; final shared counts still use MLIRQ's
independent scoped checker. Unsupported disconnected/wildcard patterns or
effects fail explicitly, without extracting smaller pattern cores.

The October pilot remains tied to its older baseline. Rerun RQ2/RQ3 for new
comparisons; its measured rankings and timeout results do not transfer.

Official references: [credentials](https://quantum.cloud.ibm.com/docs/en/ibm-quantum-compute/save-credentials),
[usage](https://quantum.cloud.ibm.com/docs/en/ibm-quantum-compute/estimate-job-run-time),
[limits](https://quantum.cloud.ibm.com/docs/en/ibm-quantum-compute/max-execution-time).
