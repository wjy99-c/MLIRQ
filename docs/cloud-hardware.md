# Run IBM experiments from the GitHub website

No Mac/Python installation is needed. Add repository Actions Secrets named
`IBM_QUANTUM_API_KEY` and `IBM_QUANTUM_CRN`, containing only the API key value
and the IBM instance CRN. Never paste them into issues, workflow inputs or code.
The connection-check workflow makes read-only requests and reports accessible
backends, catalog compatibility and available allocation. It submits no jobs.

Open **Actions → IBM hardware experiment → Run workflow**, keep branch `main`,
mode `run`, window `w1`, and start. This explicitly authorizes QPU submissions
for the first measurement window. The runner prepares both backends, checks
all four methods, starts with three timing-pilot jobs per backend and continues
in bounded waves. `pilot` stops after those same three jobs/backend; rerunning
pilot does not submit another pilot. `collect` retrieves existing jobs only.

This executes the [constructed mechanism benchmark](pattern-benchmarks.md),
with 15 positives and five equivalent controls/backend, four methods, two
repetitions and 4,096 shots. It does not establish efficacy on naturally
occurring workload patterns. Fez and Marrakesh must both be accessible and
support the frozen catalog; the runner never silently renames a backend or
uses another machine's patterns. A failed job pauses further submissions.

## Budget and interruption handling

All backends/windows use the single ledger on branch `mlirq-hardware-state`.
It is initialized once: 3,600 seconds total, with 600 seconds reserved. The
runner admits jobs only within 3,000 actual-plus-reserved seconds and gives
each job an execution-time cap. IBM timeout enforcement is approximate;
this is a one-hour target, not an exact billing guarantee. Unrelated jobs are
not included. The account must have sufficient IBM allocation.

Before **each** paid request, the reservation, circuits and `submission_started`
state must be committed and successfully pushed to the state branch. Returned
job IDs are checkpointed immediately. If the runner disappears between sending
a request and saving its ID, recovery looks up the exact run/batch tags. Zero
or multiple matching jobs pause the campaign, retaining the reservation; they
never cause an automatic paid retry. Pending/unknown/failed usage remains
reserved until IBM reports actual usage. A git/network failure stops admissions.

GitHub serializes this workflow without canceling the active run. Source code
is pinned on first execution and reused for later runs. State branches contain
no executable workflows. Do not delete/reset the state branch or ledger, run
another paid workflow outside it, or manually force-push state. Existing state
identity and budget are checked on every invocation.

The workflow pauses after four hours of wall time if queues have not cleared.
Choose the same mode/window again to resume; it does not regenerate completed
plans or resubmit recorded jobs. Canceling an Actions run does not necessarily
cancel jobs already accepted by IBM. Use `collect` to retrieve them.

## Later windows and results

After w1 completes, choose w2 on a later day, then w3 on another day. A minimum
24-hour separation is enforced; inspect the retained calibration snapshots
before claiming independent calibration conditions. Later windows reuse the
exact original physical inputs. All three windows share the same hour budget.

Each Actions attempt offers a `mlirq-hardware-<window>-<run>-<attempt>` ZIP. Durable data also lives
on the state branch under `campaign/`: the budget, full plans, QPY circuits,
native reports, backend snapshots and collected raw counts/metrics. Collect
all windows and use the existing `hardware summarize` command for analysis.
Artifacts and state follow the repository's visibility. Credentials are kept
only in process environment variables; no account file is saved. Before
publishing state or the ZIP, the runner rejects any file containing either
configured secret value. SDK errors are reported only as sanitized types,
status codes and recognized error categories, never raw account responses.

If connection checking reports `api_key_rejected`, update the API key Secret
with the actual key value from IBM Quantum Platform (not its name or key ID),
then rerun the connection check. It is safe to repeat: it never submits jobs.
