# RQ3: Which extension faults reach the output?

We inject one fault at a time into the [V5 study](rq2-cross-architecture.md)
at revision `eb907a68502c3af401768129f2e6f6cdcd5ce9de`. The comparison
uses the MLIRQ Python registry and the configurable adapter we wrote for
Qiskit's MultiStagePassManager. Both use the same domain algorithms and
IR validators. We do not test the C++/MLIR optimizer or make claims about
all Qiskit passes. No hardware, account, or network service is involved.

## Reproduce

Use a clean Python 3.12 environment (tested on 3.12.16) from this checkout:

```sh
python -m pip install -e . 'qiskit==2.5.2' 'qiskit-ibm-runtime==0.47.0' 'numpy==2.5.5'
python examples/evaluate-extension-safety.py --output results/rq3-safety
python -m unittest discover -s test/python -p test_extension_safety.py -v
```

Choose a fresh output directory. The runner checks the V5 adapter hashes and
the 24-input manifest, then maps each input once for the six-site FakeFez
model. The ion model flags ions 4 and 0. We retain the zoned atom model.
We exclude the six RQ2 stress inputs. Run in one process: the injection
context temporarily replaces a shared Python function during planning and
execution, then restores it even on failure. Do not use concurrent threads.

## Measurement

[Planning](../examples/rq3/recipes.py) does not depend on circuit data. For
each model we remove the required count, move it ahead of a rewrite, run
it on the wrong IR, use a foreign rewrite, set a negative cap, declare an
incorrect output, or name a different device. Count each once per host.
The control recomputes the analysis after the rewrite.

[Runtime substitutions](../examples/rq3/faults.py) run once per model and
circuit. Each completed callback is counted; a missing injection aborts the
run. The two arms receive fresh inputs. For structural failures only the
intended device or resource validation error counts. An unexpected exception
fails the experiment. The [external audit](../examples/rq3/audit.py)
uses saved bytes after the host returns; it is not counted as host detection.

| Probe | Neutral atom | Trapped ion | Superconducting |
|---|---|---|---|
| Stale binding | Alter device revision | Alter device revision | Alter target revision |
| Illegal resource | Move to occupied origin | Repeat one ZZ operand | Add one tick to first event |
| Valid but wrong gate | First H becomes X | First ZZ angle halved | First SX becomes X |
| Readout | Swap first two classical destinations | Same | Same |
| Analysis side effect | Swap two readout entries | Swap two measured destinations | Extend one measurement by one tick |
| False analysis | Zero the move counts | Zero reported peak ZZ load | Zero reported overlap count |

Gate and readout mutations act on the schedule or lowering result. For
superconducting gates we rebuild a valid timing record for the altered QPY,
as a stale digest alone would only test the binding check. The oracle
checks logical operators up to global phase, destinations under the layout,
and instruction timing. The side-effect probe returns the correct count
but also mutates its argument. A third arm runs the same Qiskit adapter
with a deep copy at the faulty analysis boundary only.

For the undercount, omit the rewrite and use a cap of zero. Compare each
case against the saved high-cap output, recounting moves, incident ZZ
gates, or overlaps by occupied tick sets. The unmodified zero-cap pipeline
rejects 24 atom, 24 ion and one superconducting case. The other 23 have
score zero, so replacing the count with zero does not change their decision.
We do not count these as detections or false admissions.

## Results per host

| Probe | MLIRQ | Qiskit adapter |
|---|---:|---:|
| Invalid recipes | 21/21 rejected | 21/21 rejected |
| Binding and resource faults | 144/144 rejected | 144/144 rejected |
| Wrong gate | 72/72 escaped | 72/72 escaped |
| Changed readout | 72/72 escaped | 72/72 escaped |
| Incorrect zero count when over budget | 49/49 admitted | 49/49 admitted |
| Analysis write | 72/72 isolated | 72/72 escaped |

The copy control restored the original bytes in all 72 side-effect cases.
For example, with ion input `ghz-0`, ions 3 and 2 should write bits 1 and
0. The Qiskit adapter returned writes to bits 0 and 1 after the faulty
analysis. Both MLIRQ and the copy control retained the expected mapping.
MLIRQ passed the analysis a snapshot and did not diagnose the write.
Copying a callback argument protects against this mutation pattern, not
against wrong return values or arbitrary external effects.

## Results directory

- `manifest.json` records versions, hashes and circuit identities. Per-model
  JSON files contain device and recipe configurations.
- `planning.csv` contains 42 adapter observations. `execution.csv` contains
  1,512 observations: 72 model/input pairs times two hosts times ten runs
  (four controls, six mutations), plus 72 copy controls. These are not
  independent samples. `summary.json` groups outcomes by host and model.
- `inputs/` holds logical and mapped QPY. Use the SHA-256 in an accepted
  row to find `objects/<sha256>.json`. For a timing record, its
  `input_sha256` points to the associated QPY in the same directory.
  There is no output for a rejected run. Identical bytes share a file.
- Compare `outcomes.csv` and `planning.csv` across repeats. Serialized
  register ordering can change QPY hashes, so compare file hashes within
  each run. For this hand-selected suite, report fault classes separately
  rather than estimating the frequency of compiler defects.
