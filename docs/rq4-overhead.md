# RQ4 experiment: what does extension isolation cost?

The paper combines five work packages into three questions. Extension size
and evolution go together (RQ1), extension safety and these measurements
go together (RQ2), and the device-specific reordering and hardware study
form RQ3. The names of historical scripts and datasets stay stable.

This study exercises the Python hosts of [the fault study](rq3-extension-safety.md)
at `467a9fde9a60f622e7038d93e1ee1de3215657fb`. The measurement driver is
`63fe8160b4927059eb3817412e843832eecb3423`. The baseline is our configurable
Qiskit adapter, not the Qiskit compiler alone. No native MLIR executable,
QPU or service credentials are used.

## Run

On Linux with Python 3.12 (tested with 3.12.16), use a fresh directory
per run. Use the archive README instead if using the standalone subset.

```sh
python -m pip install -e . 'qiskit==2.5.2' 'qiskit-ibm-runtime==0.47.0' 'numpy==2.5.5'
export PYTHONHASHSEED=0 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
export RAYON_NUM_THREADS=1 QISKIT_PARALLEL=FALSE
python examples/evaluate-compiler-overhead.py --pin --output results/rq4-overhead
python examples/summarize-overhead.py results/rq4-overhead
python examples/evaluate-overhead-sensitivity.py --pin --output results/rq4-gc-off
python examples/summarize-overhead.py results/rq4-gc-off
python -m unittest discover -s test/python -p test_compiler_overhead.py -v
```

Omit `--pin` if CPU affinity is unavailable. Add `--quick --repeats 4`
for an installation check only. For the optional plot, install Matplotlib
and run `python examples/plot-compiler-overhead.py results/rq4-overhead scaling.pdf`.

## Protocol

- Use the original 24 circuits on each of three V5 models. The ion profile
  names ions 4 and 0; the superconducting input is a pre-mapped QPY on the
  six-site FakeFez slice; the atom model uses the zoned schedule. Include
  the corresponding rewrite, one resource count and the limit check.
- Hold width at six and repeat a 17-gate block (6 H, 6 RZ and 5 adjacent
  CZ) 1, 4, 16 and 64 times, before six measurements. Vary the number of
  count passes (1, 4, 16, 64) separately on the four-block circuit. Keep
  the limit nonbinding. One point is shared, giving 7 extra cells per model.
  Counts are idempotent stress probes, not independent optimizations.
- Four arms: MLIRQ, the Qiskit adapter, MLIRQ borrowing the input for
  the named counter only, and Qiskit copying it only for that callback.
  The [private diagnostic variant](../examples/rq4/arms.py) checks the
  installed planner digest before compiling the one altered call site.
  It does not modify the production planner or remove other snapshots.
  Do not deploy the borrowing control: the RQ3 analysis write propagates.
- One warmup per arm verifies the actual callback count. Randomize cell order
  with seed 20261218 and relabel a balanced four-arm crossover every four
  trials. Measure 12 executions per arm with a prebuilt plan. Plan construction
  is timed separately per configuration. Exclude input preparation, initial
  superconducting transpilation, archival and external validation. Include
  the invoked host's own checks, reports and output materialization.
- Check every returned value against the same reference. Persist one per
  cell and use the RQ3 operator, layout/readout and timing checks. Changing
  the number of counts must not change the serialized result. Different
  processes may serialize QPY registers in a different order.
- One additional invocation per cell and arm measures peak traced allocations
  via tracemalloc, outside timing. This excludes pre-existing inputs/plans
  and untracked native allocations; it is not process RSS. The sensitivity
  run disables automatic cyclic garbage collection, retaining explicit
  collections outside the timed regions. Neither worker runs concurrently
  with the other. Both used CPU 0 on a Linux AMD EPYC 9V74 environment.

## Results

Each run has 93 cells, 4,464 timed invocations, 720 separate plan timings and
372 traced invocations. All cell outputs passed the checks in both runs.
Medians first collapse trials per circuit and then circuits per model.
Ratios and deltas are paired within each circuit before aggregation.

| Model | Qiskit ms | MLIRQ ms | MLIRQ / Qiskit (IQR) | Peak KiB Q / M | Count copy delta ms |
|---|---:|---:|---:|---:|---:|
| Ion | 0.73 | 1.89 | 2.59 (2.51-2.74) | 52.6 / 107.0 | 0.024 |
| Atom | 1.77 | 5.09 | 2.87 (2.76-3.04) | 70.4 / 106.7 | 0.167 |
| Superconducting | 1.78 | 8.55 | 4.61 (4.03-5.19) | 69.0 / 163.2 | 0.162 |

With automatic cyclic collection off, the time ratios were 2.50, 2.68
and 4.72. Individual deltas can be negative; do not attribute the whole
gap to the one copy. At 1,088 gates, MLIRQ took 122.7, 338.9 and 115.7 ms;
disabling automatic cyclic collection gave 66.5, 255.1 and 114.2 ms.
These are one-host measurements and fixed-width probes, not a scaling law.

At 68 gates and 64 count calls, borrowing saved 2.7, 39.9 and 18.0 ms in
MLIRQ. Adding that copy to Qiskit cost 2.6, 39.1 and 18.4 ms. This probe
measures repeated copying of an existing IR, not a prediction about arbitrary
pass sequences. Plan setup on the original configurations (Qiskit / MLIRQ)
was 0.017 / 0.133, 0.022 / 0.149 and 0.017 / 1.226 ms respectively.

## Files

Inspect `summary.json`, `paired.csv`, `scale.csv` and `cases.csv` first.
`trials.csv` contains wall and process CPU nanoseconds plus trial order;
`planning.csv` holds setup observations. The manifest, device and recipe
JSON files record the run conditions. Logical and mapped circuits are under
`inputs/`. An output digest in `cases.csv` identifies the JSON file under
`outputs/`; a timing record links to the corresponding physical QPY there.
