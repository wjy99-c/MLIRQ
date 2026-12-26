# MLIRQ

**MLIRQ: An Extensible Compiler Infrastructure for Quantum Computing**

MLIRQ separates **IR definitions, hardware providers and compiler passes**.
The host registers extensions and selects an ordered pipeline in JSON. Start
with the [compiler design and API](docs/extensible-compiler.md), the
[extension example](examples/extend-compiler.py), or the
[implementation roadmap](docs/roadmap.md).

```sh
python -m pip install -e .
python examples/extend-compiler.py
```

The example compiles one logical circuit for a chain and a mesh and returns
either a reloadable QPY package or an external link-index IR. It runs offline
without native tools. The optional QRisk pass below requires `mlirq-opt`.

For the [portable input and superconducting experiment](docs/extensible-compiler.md#7-portable-input-and-offline-superconducting-evaluation),
run 24 circuits on both pinned IBM fake targets. No account or QPU is used.

```sh
python -m pip install -e '.[experiments]' 'qiskit==2.5.2'
python examples/evaluate-superconducting.py --output results/sc-m1
```

The [trapped-ion example](docs/extensible-compiler.md#8-offline-trapped-ion-model)
uses the same inputs and oracle, with a different physical IR and native gates.
It needs only the base adapter and runs without a vendor SDK:

```sh
python examples/evaluate-ion.py --output results/ion-m2
```

The [neutral-atom example](docs/extensible-compiler.md#9-offline-neutral-atom-model)
replays time-stamped moves and CZ events on a synthetic two-zone model:

```sh
python examples/evaluate-atom.py --output results/atom-m3
```

Reproduce the [three-architecture evaluation](docs/extensible-compiler.md#10-three-architecture-reproduction)
with Qiskit 2.5.2 and the experiments extra above:

```sh
python examples/evaluate-architectures.py --output results/architecture-study
```

For the [RQ1 Qiskit comparison](docs/rq1-qiskit.md), use Qiskit 2.5.2.
Run the same ion and atom models through Qiskit's MultiStagePassManager
and MLIRQ and check the serialized results against the M4 snapshot:

```sh
python examples/evaluate-extension-effort.py --output results/rq1-qiskit
```

The [RQ2 evolution study](docs/rq2-evolution.md) adds an indexed atom
trajectory IR, a transport optimization and per-atom movement budgets to
the two configurable hosts. Replay the four pinned revisions from a full
checkout using the same Qiskit 2.5.2 environment:

```sh
python examples/replay-evolution.py --output results/evolution
```

The [RQ2 cross-architecture follow-up](docs/rq2-cross-architecture.md)
compares the compact V3 hosts after extending them with ion placement
and post-Qiskit CZ scheduling. Use the experiments extra, Qiskit 2.5.2,
and a full checkout including the V4 commit:

```sh
python examples/evaluate-cross-architecture.py --output results/cross
```

[RQ3: extension faults and isolation](docs/rq3-extension-safety.md)
runs the same invalid recipes and faulty callbacks on both V5 hosts.
It saves accepted outputs and checks them outside both pass managers.
Use the same offline environment as the cross-architecture study:

```sh
python examples/evaluate-extension-safety.py --output results/rq3-safety
```

[RQ4: host overhead and scaling](docs/rq4-overhead.md) measures the
same three pipelines with paired analysis-copy controls. The paper
combines this cost study with RQ3 under one safety-and-cost question.
Use the RQ3 environment, on Linux, with the thread settings in the guide:

```sh
python examples/evaluate-compiler-overhead.py --pin --output results/rq4-overhead
python examples/summarize-overhead.py results/rq4-overhead
```

## Paper RQ3: device specialization and timing

[Compose QRisk with CZ scheduling](docs/rq3-specialization.md) using recorded
IBM gate durations and synthetic, device-specific exclusion pairs. Export
QPY with explicit delays and audit it with Qiskit. The study includes swapped
profiles, serial CZ, MaxCut placement sweeps and unmodified workloads.
This is an offline timing experiment, not a measurement of physical crosstalk.
The paper groups the earlier fault/overhead studies under RQ2; their original
script and dataset names are unchanged.

```sh
python examples/evaluate-specialization.py --replay --output results/schedule-replay
```

[Characterize CZ overlap](docs/rq3-cz-probes.md) on Fez and Kingston
using equal-duration mirrors, a distant control and a separate confirmation
stage. **IBM CZ overlap probes** defaults to a no-job preflight on both
devices. The offline Aer run checks the selection procedure;
only replicated hardware evidence can populate the scheduling profile.

```sh
python -m mlirq_qiskit.experiments.cz_cloud simulate --output results/rq3-cz-probes
```

## M1 case study: device-specific optimization

MLIRQ's first milestone is a **post-Qiskit compilation pass**: take a circuit
that Qiskit has already compiled for a backend, apply equivalent transformations
to reduce occurrences of that backend's [QRisk](https://github.com/qzydustin/qrisk)
patterns, and return an optimized Qiskit circuit with a before/after report.

| Boundary | M1 contract |
| --- | --- |
| Input | A backend-compiled Qiskit `QuantumCircuit`, its exact backend identity and target, and a QRisk pattern catalog |
| Processing | Match backend/physical-qubit patterns and apply semantics-preserving commuting reorders |
| Output | A Qiskit `QuantumCircuit` for the same target, preserving physical placement, measurement mapping, and ideal semantics, plus pattern counts and unresolved matches |

The first supported input subset will be static circuits with bound parameters,
after Qiskit's layout, routing, gate translation, and optimization, before timing
scheduling. The caller performs Qiskit compilation before invoking MLIRQ.
MLIRQ does not rerun those stages in this workflow.

**Current status: M1 is implemented for the supported circuit subset.**
`optimize_compiled_circuit()` connects import, native mitigation, checked export,
output Target validation, and an independent final rescan. It returns a new
Qiskit circuit and structured report. Experiment runners for RQ1–RQ4 and an
explicit hardware prepare/submit/collect workflow are in
[docs/experiments.md](docs/experiments.md). A reduced count is not a
guarantee of lower hardware error.

## Implemented

- `!mlirq.qubit` represents a live quantum-state wire. Every value has exactly
  one consuming use; unused wires must be explicitly discarded.
- `mlirq.circuit` contains a closed, single-block circuit. Supported operations
  are `alloc`, `h`, `x`, `z`, `sx`, `rz`, `cx`, `cz`, terminal `measure`, architecture
  `barrier`, `discard`, and `output`.
- `--mlirq-logical-opt` removes adjacent H/H, X/X, Z/Z, and CX/CX inverse
  pairs. It preserves opaque operation annotations by leaving annotated pairs
  unchanged.
- `--mlirq-map-identity` assigns physical indices in allocation order and
  validates the entire module before committing. It rejects circuits that
  need routing or exceed target capacity. It is a minimal placement utility,
  not a routing algorithm.
- `--mlirq-verify-target` verifies physical placement, uniqueness, connectivity,
  and CX direction. These checks also run automatically when parsing an
  architecture-stage circuit.
- `--mlirq-qrisk-scan` matches a local catalog against the exact backend and
  physical qubits. `--mlirq-qrisk-mitigate` breaks occurrences through verified
  commuting reorders, preserving ideal semantics and reporting unresolved hits.
- `tools/import_qrisk.py` imports QRisk DDMin reports or pattern memories. The
  supplied catalog contains three historical observations from the actual
  upstream repository, with source revisions, timestamps, and file hashes.
- `export_qiskit_circuit()` reconstructs a new Qiskit circuit from native output,
  preserving layout, phase, registers, measurement destinations, labels, and
  barriers. `--mlirq-export-qiskit` supplies verified structured interchange.
- CTest regression tests invoke the native compiler. A Python standard-library
  oracle compares complex amplitudes for optimized random circuits on every
  three-qubit basis input.

## Build on Ubuntu 24.04

The initial API compatibility target is **LLVM/MLIR 18.x**. Keep LLVM and MLIR
on the same major version. Later releases need a deliberate compatibility
update; the build rejects them instead of assuming API compatibility.

```sh
sudo apt-get update
sudo apt-get install -y cmake ninja-build g++ python3 \
  libmlir-18-dev mlir-18-tools llvm-18-dev

cmake -S . -B build -G Ninja \
  -DMLIR_DIR=/usr/lib/llvm-18/lib/cmake/mlir \
  -DLLVM_DIR=/usr/lib/llvm-18/lib/cmake/llvm \
  -DCMAKE_BUILD_TYPE=Release
cmake --build build --parallel 2
ctest --test-dir build --output-on-failure
```

Alternatively, build and test in the supplied container:

```sh
docker build -t mlirq .
docker run --rm -i mlirq --mlirq-logical-opt < examples/optimize.mlir
```

The GitHub Actions workflow uses the same Ubuntu/MLIR combination and runs
the native regression and import suites on pushes and pull requests.

## Try the compiler

```sh
# Parse and verify a Bell circuit.
build/bin/mlirq-opt examples/bell.mlir

# Six redundant gates disappear; allocation and measurement remain.
build/bin/mlirq-opt examples/optimize.mlir --mlirq-logical-opt

# Move logical IR to the initial architecture-aware representation.
build/bin/mlirq-opt examples/bell-target.mlir \
  --mlirq-logical-opt --mlirq-map-identity --mlirq-verify-target

# Disrupt two occurrences of an actual QRisk Fez observation.
# This example is already physically mapped; do not run identity mapping again.
build/bin/mlirq-opt examples/qrisk-fez.mlir \
  --mlirq-qrisk-mitigate="patterns-file=patterns/qrisk-imported.json" \
  --mlirq-verify-target

# Inspect generic MLIR and the registered passes.
build/bin/mlirq-opt examples/bell.mlir --mlir-print-op-generic
build/bin/mlirq-opt --help
```

`examples/bell-target.mlir` uses a synthetic three-qubit line. It makes no
claim about a vendor device or its current calibration.

The QRisk example reports `before_total = 2`, `after_total = 0`, and
`status = "eliminated"`. Its repeated pattern is a test harness built from a
published observation, not the original discovery workload. No hardware
fidelity improvement is claimed. See [docs/qrisk.md](docs/qrisk.md) for the
catalog, import commands, matching rules, and remaining limits. Toy patterns
remain only in the regression fixtures.

## M1: post-Qiskit pattern mitigation

- [x] Import backend-specific QRisk pattern data and observation provenance.
- [x] Match patterns by backend, physical qubits, gate order, and parameters.
- [x] Apply equivalent commuting rewrites and report reduced/unresolved occurrences.
- [x] Verify the native IR with toy and imported-pattern regression tests.
- [x] Accept a compiled Qiskit circuit and its backend/target without remapping it.
- [x] Preserve circuit width, layouts, phase, classical-bit mapping, and barriers during conversion.
- [x] Export the optimized native order as a new Qiskit circuit without recompiling.
- [x] Return an optimized Qiskit circuit and a structured report; validate native instructions before and after.
- [x] Run Qiskit round-trip/equivalence tests in CI.
- [x] Complete integration coverage and the full optimization/report example.

Checked items describe the supported, implemented Qiskit-to-Qiskit workflow. The ordered task list, supported input scope, and
completion criteria are in [docs/roadmap.md](docs/roadmap.md). M1 is complete when
a caller can pass in Qiskit's compiled circuit and receive the verified optimized
circuit plus report. Blocked patterns remain visible; zero occurrences are not
guaranteed for every circuit. Hardware fidelity evaluation follows this milestone.

The custom router remains removed. Logical optimization and identity mapping
are foundation utilities, outside the M1 post-compilation path. See
[docs/architecture.md](docs/architecture.md) for the internal IR contract.

Local build and test evidence is recorded in [docs/validation.md](docs/validation.md).

## Python circuit conversion and optimization (T1–T8)

After building the native compiler, install the Python package and run the
offline round-trip example:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/python examples/import-qiskit.py --mlirq-opt build/bin/mlirq-opt
```

`import_compiled_circuit()` accepts an already-compiled Qiskit circuit, exact
backend name, target, and pattern catalog. It preserves physical indices and
the full circuit width in native IR, with isolated snapshots of the input
context. `NativeCompiler.run()` verifies, scans, or mitigates that IR and
returns a native result. `export_qiskit_circuit(result, compiler=compiler)`
exports that result as a new Qiskit circuit. See
[docs/qiskit-adapter.md](docs/qiskit-adapter.md) for the API, supported input
subset, errors, and tests.

## Run the experiments

```sh
bash scripts/setup-experiments.sh
scripts/run-rq1.sh --output results/rq1
scripts/run-rq2.sh --output results/rq2
scripts/run-rq3.sh --output results/rq3
scripts/run-rq4.sh --output results/rq4-simulator
```

The default is a small offline smoke study using IBM FakeFez and Qiskit Aer.
Each command saves raw circuits, JSONL/CSV results, calibration/catalog
snapshots, seeds and version hashes. Larger configurations, held-out QPY
inputs, baseline definitions and the user-operated hardware commands are in
[the experiment guide](docs/experiments.md). Simulator results do not establish
hardware improvement, and constructed fixtures are reported separately.

For the reduced four-method hardware study, follow the
[one-hour workflow](docs/hardware-one-hour.md). It includes local IBM account
setup, an input-coverage check, one shared QPU budget and resumable execution.
Coverage must pass before the runner prepares a submittable hardware plan.

```python
from mlirq_qiskit import NativeCompiler, optimize_compiled_circuit

# compiled was already transpiled with this backend's Target.
result = optimize_compiled_circuit(
    compiled, backend_name="ibm_fez", target=backend.target,
    patterns="patterns/qrisk-imported.json",
    compiler=NativeCompiler("build/bin/mlirq-opt"),
)
optimized = result.circuit
print(result.report["before"], result.report["after"])
```
