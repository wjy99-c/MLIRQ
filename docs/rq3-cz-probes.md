# RQ3: from hypothetical CZ conflicts to a device profile

The [scheduling study](rq3-specialization.md) asked whether the compiler can
enforce a rule. This follow-up asks which **specific physical edge pairs**, if
any, should supply that rule. A subsequent workload study must test whether
using the rule helps a program. Screening mirrors are not test workloads.

## Current hardware pair: Fez and Kingston

The December 25 connection check listed `ibm_fez` and `ibm_kingston`.
This prospective CZ study uses those names explicitly. The original QRisk
campaign still names Fez and Marrakesh; its snapshots and the December 23
control below remain historical evidence. No Marrakesh data is relabeled.

FakeKingston's April 15, 2026 snapshot has 156 qubits and dt = 4 ns. CZ
on (1,2), (3,4), (3,16) and (8,9) takes 17 ticks (68 ns) each; SX and X
take 8 ticks and readout takes 570 ticks on the probe sites. These values
are for offline checks only. The workflow reconstructs each probe on the
current Target and checks the minimum endpoint distances on the CZ graph
(1 hop for path and branch, 6 for distant), duration and delay constraints.
It stops if the layout assumptions fail. It never substitutes devices.

## Reproduce the negative control

Use Python 3.12 in a fresh environment in the repository root:

```sh
python -m pip install -r experiments/requirements.txt numpy==2.5.5 -e .
python -m mlirq_qiskit.experiments.cz_cloud simulate --output results/new-probes
python -m mlirq_qiskit.experiments.cz_cloud analyze --output results/new-probes
```

Use **analyze** alone with an existing results directory. A new simulation
requires an unused directory. Neither command connects to IBM. The Aer
stabilizer simulation defaults to FakeFez and FakeKingston gate and readout
errors with thermal relaxation disabled. There is no additional joint-gate
noise, so this checks for false selection, not physical crosstalk. The tests
also inject a known contrast through a mock job, exercise recovery and
check that the existing scheduler delays only the implicated CZ.

To run or analyze just one device, add `--backend ibm_kingston` (or
`ibm_fez`). To reproduce archived Marrakesh controls, use
`--backend ibm_marrakesh` with a separate directory. The original two-device
analysis is also supported. Kingston uses Aer seeds 20261243 and 20261244;
the original simulation seeds are unchanged.

## Frozen probe design: cz-mirror-v1

Test **both** hypotheses on **both** devices. In particular, do not assign
the earlier synthetic Fez and Marrakesh rules to real hardware by default.

| Identifier | First CZ | Second CZ | Role |
|---|---|---|---|
| path | (1,2) | (3,4) | candidate |
| branch | (1,2) | (3,16) | candidate |
| distant | (1,2) | (8,9) | diagnostic only |

Each block is a randomized four-qubit Clifford sequence with four forward
layers, their inverse and a random X mask giving a known output bit string.
Each edge has eight CZs. A slot lasts as long as the slower CZ. Within each
two-slot interval, each edge executes early (E) or late (L); barriers and
explicit dt delays equalize total time. EE and LL overlap, EL and LE are
separated. Holding one edge early throughout would confound separation with
its position. All four orders here have identical non-delay instructions,
readout and modeled duration. Requested submission order is shuffled by
block, balancing each arm across the four positions per pair. Actual
provider ordering and pulse start times are not observed.

Before submission the code reloads every QPY file, checks Runtime ISA,
the ideal operator and measurement bits, and replays the schedule with
Qiskit ASAP. A change to the required edges, unsupported alignment, missing
timing, or a failed check stops preparation. Each device and stage has
3 pairs × 12 seeds × 4 schedules = 144 circuits, 512 shots each. The two
stages use disjoint seeds (1000–1011 and 2000–2011). The full design has
576 circuits and 294,912 shots.

For each seed compute the fraction of shots equal to its expected mask in
each arm, then the contrast

```text
gain = (p_EL + p_LE - p_EE - p_LL) / 2
```

A positive contrast favors separation. Use one contrast per random circuit,
not one independent observation per shot. A pair passes a stage if at least
11 of 12 contrasts strictly exceed 0.005 (0.5 percentage points). Both
stages must pass for that pair on that device. A passing distant control in
either stage vetoes **all** automatic selections there. This conservative
screen is a decision rule, not a statistical significance test. Retain null
and vetoed outcomes. A contrast can reflect timing or drift, not necessarily
a specific physical mechanism.

## Hardware: manual dispatch only

Open **Actions → IBM CZ overlap probes → Run workflow** on main. Use the
existing repository
secrets `IBM_QUANTUM_API_KEY` and `IBM_QUANTUM_CRN`. Do not run the separate
older QRisk hardware workflow for this study.

1. Keep **preflight** and **both** to check both devices without a QPU job.
   Inspect the run summary for the live CZ timings, error estimates, graph
   distances, estimated usage, ledger headroom and current IBM balance.
   You can also preflight a single device.
2. Select **one** physical backend and **screen** to request one paid job.
   The workflow rejects **both** outside preflight. Repeat for the other
   device after settlement. Each submission includes all three pairs.
3. At least 24 hours after each screen was collected, run **confirm** on
   that device, including when the screen was negative. A time gap alone
   does not prove a calibration change. Retain per-stage timing and error
   snapshots. The two stages must use the same version of the protocol.
4. **collect-screen** or **collect-confirm** retrieves the recorded job
   without resubmitting. Use this after interruption or delayed metrics.
   If a receipt is missing, the runner searches by unique tags and requires
   exactly one matching job. Never delete a reservation to force a retry.

Only the two submission actions can start jobs. They reuse the existing
campaign ledger and concurrency group. Each job reserves 60 s (four jobs
at most, 240 s reserved in total before settlement). Admission requires a
conservative estimate within that cap, no unsettled reservations, sufficient
study funds and a live instance balance **above 3,180 s** (3,000 floor +
120 buffer + 60 cap). The runner checks approximately every 30 s while
polling and requests cancellation of this job if quota becomes unavailable,
the threshold is reached or 75 minutes elapse. Polling, queueing, outages,
external account use and provider enforcement make this a guard, not an
exact billing guarantee. Cancelling Actions can interrupt the guard. Verify
the job in IBM if the runner dies.

## Artifacts and compiler interface

State branch: `mlirq-hardware-state`, directory `campaign/cz-probes-v1/`.
Each backend holds `summary.json` and `contrasts.csv`. In each stage,
`plan.json` binds ordered QPY files to hashes, expected bit strings, timing
and exposure. `counts.json` preserves the corresponding raw histograms.
Hardware adds a ticket with the source revision, versions, options, error
snapshot, job identity and status. The shared ledger contains settled
usage. Successful collection also uploads a workflow artifact.

From a trusted checkout of those IBM results:

```python
from pathlib import Path
from mlirq_qiskit.experiments.cz_profiles import measured_architecture
from mlirq_qiskit.pipeline import Registry, register_qiskit
from mlirq_qiskit.pipeline.crosstalk import register_crosstalk

root = Path("../cloud-state/campaign/cz-probes-v1")
device = measured_architecture(root, backend.name, backend.target)
reg = Registry()
register_qiskit(reg)
register_crosstalk(reg)
reg.register_architecture(device)
```

The loader recomputes the contrasts from the records. It refuses simulator
results, incomplete or unconfirmed evidence, mismatched receipts and changed
confirmation timing. Use the resulting architecture with the same
`target.bind` and `sc.schedule` (policy `avoid`) passes as the offline study.
If no rule qualifies, report that result and retain the original schedule.

For a downstream accuracy claim, freeze the profile **before** executing
held-out workloads. Compare the same physical Qiskit O3 outputs under
ordinary scheduling, selective avoidance and full CZ serialization.
Include unexposed placements, record duration and success against the
ideal distribution, and report the full placement sweep separately from
the exposed subset. Do not tune thresholds or choose workloads on the basis
of the observed accuracy gains.

### Historical offline control: Fez and Marrakesh (December 23, 2026)

Python 3.12.16, Qiskit 2.5.2, Runtime 0.47.0, Aer 0.17.2, NumPy 2.5.5.
Each cell reports mean gain in percentage points and the number of seeds
above 0.5 points. Simulation seeds were 20261223/24 (Fez) and 20261233/34
(Marrakesh). All 576 saved circuits passed QPY replay. No IBM job ran.

| Aer noise snapshot | Pair | Screen | Confirmation |
|---|---|---:|---:|
| FakeFez | path | +0.041 (5/12) | +0.708 (7/12) |
| FakeFez | branch | −0.049 (4/12) | −0.301 (2/12) |
| FakeFez | distant | +0.212 (5/12) | +0.456 (6/12) |
| FakeMarrakesh | path | +0.114 (5/12) | +0.244 (3/12) |
| FakeMarrakesh | branch | −0.382 (2/12) | −0.203 (1/12) |
| FakeMarrakesh | distant | +0.236 (3/12) | +0.203 (3/12) |

Neither model selected a pair. The single largest mean contrast, +0.708
points, was not consistent across seeds or rounds. This is one negative
control run, not a false-positive rate estimate. Preflight estimates from
the fake devices sum to 83.50 s of QPU time for four jobs, excluding queues;
live admission uses the actual backend's durations and current quota.
