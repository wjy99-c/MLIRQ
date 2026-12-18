# MLIRQ: an extensible compiler for heterogeneous quantum architectures

**Design and implementation contract, v1.** MLIRQ separates program
representations, hardware descriptions and passes. The research question is
whether a compiler developer can add a representation, target or optimization
without editing unrelated compiler components, and how much can be checked
when those components are combined. QRisk is one optional client. Neither the
IR nor the planner requires a pattern database.

## 1. Which decisions belong where?

The original proposal starts with a high-level quantum program and user
constraints. A hardware provider supplies the facts about one device. A host
chooses the ordered passes and the output boundary. Each pass has a declared
domain, and the compiler checks each returned representation.

```mermaid
flowchart TD
  L["L0 · Logical IR"] -->|"qiskit.map (delegated)"| A["L1 · Physical IR"]
  Q["Previously compiled Qiskit circuit"] -->|"direct entry"| A
  D["Device snapshot + resource policy"] --> A
  A -->|"optional transformation"| P["QRisk or another registered pass"]
  P -->|"verified same-layer rewrite"| A
  A -->|"target.bind"| B["L2 · Bound instructions"]
  B -->|"qiskit.package"| X["L3 · QPY package"]
  B -->|"lab.index"| E["Alternative L2 · lab.links"]
```

The loop illustrates a pass returning the same IR type. Recipes are finite
sequences, not implicit fixed-point searches. A host can stop at L1, return
the circuit to Qiskit and leave serialization to the caller.

There are two registration surfaces:

* The native MLIR dialect and C++ passes own linear SSA, gate semantics,
  topology, program rewrites, and the versioned export bridge. See
  [native contracts](architecture.md) and [the adapter](qiskit-adapter.md).
* The [pipeline registry](../python/mlirq_qiskit/pipeline/core.py) composes
  representations and passes at the host boundary. The Qiskit adapter is
  one family. This release does **not** define four new C++ dialects.
  A native pass must still be compiled and registered in the native tool.
  A host extension can use existing native passes without rebuilding it.

## 2. IR extension contract

Each IR is identified by a stable, qualified name and a layer number.
`IRSpec(name, layer, verify, preserve=None, capabilities=())` supplies
callbacks that raise on invalid data. Register the IR before its passes.
A new representation can own a typed payload, additional fields and
invariants. An incompatible payload should have a new name, e.g.
`lab.links.v2`. Do not reinterpret an existing schema silently.

| Proposal layer | Concrete representation | Required evidence at this boundary | Responsibilities outside this release |
|---|---|---|---|
| L0 / IR-L | `qiskit.logical`, unmapped QuantumCircuit | Bound, static gate circuit; no layout or reuse after measurement | High-level control flow, source languages beyond Qiskit |
| L1 / IR-A | `qiskit.physical`, mapped QuantumCircuit | Physical indices, supported operations on ordered operands, terminal measurements, reserved-wire check | Joint job placement and reuse proofs |
| L2 / IR-B | `qiskit.bound`, BoundCircuit | Exact device snapshot, circuit, ordered instruction table including binary64 parameter bytes, classical destinations, labels, duration in seconds and error when available | General native decomposition, accurate timed scheduling and pulse semantics |
| L3 / IR-X | `qiskit.qpy`, QPYPackage | Device description, serialized bytes, SHA-256, round-trip instruction and target checks | Vendor job packaging, pulse alignment and hardware execution |

The built-in L0 route delegates mapping, routing **and basis translation**
to Qiskit. L1 therefore already contains target-supported operations.
L2 binds those operations to a device snapshot; it does not lower them a
second time. L3 is a reloadable circuit artifact, not a hardware binary.
It does not submit jobs. Durations are modeled, not measured.
The existing native L0 and L1 are separate from the host's L0 and L1 payload
types: the QRisk adapter explicitly imports physical circuits into architecture
MLIR, runs the native pass and reconstructs the source interface. A host
analysis does not automatically invoke MLIR.

**IR extension example.** In [extend-compiler.py](../examples/extend-compiler.py)
a research group wants to study which physical links carry entangling gates.
It adds `LinkIR(program, edges)`, registers it at L2, and defines
`lab.index: qiskit.bound → lab.links`. The verifier rechecks the underlying
binding and reconstructs the index. A downstream pass must explicitly accept
that new type. A `lab.links` object cannot be packaged by simply relabeling it
as `qiskit.bound`.

### Invariants and composition

Validation runs at entry and after every transform. A same-representation
rewrite also runs its registered preservation callback, if any. For
`qiskit.physical` this checks the circuit interface and replays the
permutation as adjacent commuting exchanges, retaining parameters, physical
operands, labels and measurement/barrier order. It uses the same conservative
identity families as the native pass. An arbitrary permutation with identical
gate counts is insufficient. The replay can take quadratic time; it is not
included in timings of the original M1 optimizer.

There is no automatic semantic proof for arbitrary plugins. A lowering
author must establish the relation between input and output programs,
including layouts, ancilla lifetimes and measurement decoding. The output
verifier alone checks well-formedness. Use a dedicated representation for
changes that exceed the L1 reordering contract, and supply oracle tests.
Do not smuggle new gates through an existing gate name. A native operation
extension must also update the dialect, verifier, semantics, import/export
and crossing rules where relevant.

## 3. Hardware architecture interface

A provider implements the small `Architecture` protocol: exact `name`,
nonempty `revision`, a frozen set of `capabilities` and a JSON
`describe()` method. The registry snapshots it at registration. Implement a
snapshot of hardware facts, not a live service handle. Each IR and pass
declares the capabilities it consumes. Facts specific to an architecture
belong in the relevant capability, not in the generic planner.

| Information | Qiskit provider / policy |
|---|---|
| Identity and provenance | Name, supplied revision, hash of the Target instruction table, explicit reserved IDs. Never match by provider family alone. |
| Gate set and topology | `target` supplies capacity and support per gate, ordered qubit tuple and numerical parameters. A CX edge is directional. |
| Timing and errors | Gate properties are optional. A missing duration yields an unknown estimate, not zero. A real zero-duration operation stays zero. |
| Resource ownership | `check_resources(circuit)` rejects use of reserved qubits; idle wires and barrier directives do not consume them. It does not re-route a rejected job. |
| Optimization preferences | Separate data owned by an extension, e.g. the QRisk catalog. A preference cannot override device legality. |

The `qiskit.target` capability means a provider exposes `target` and
`check_resources` as above. A different provider can declare new capabilities
and register IRs and passes that consume them. For instance, neutral-atom
transport would need a geometry and move model, an IR that records changing
positions, and collision checks. A static coupling graph alone cannot establish
these properties. An MLIRQ architecture registration does not imply all
Qiskit or native passes can consume it.

**HALO integration boundary.** A frozen reservation set is a first resource
policy, not a sharing algorithm. A future placement pass should consume a
lease containing owner, helper set, interval, isolation and reset policy.
Reassigning a helper needs an end-of-lifetime proof and a supported reset or
equivalent preparation. Today's no-reuse rule stays in force.

## 4. Pass registration and execution

Registration is explicit per `Registry`; no global singleton or implicit
plugin imports. Use an application module to install a group of IRs, device
snapshots and passes, then load the user's recipe. Names are unique within
each namespace. A pass declares:

| Field | Contract |
|---|---|
| `name`, `source`, `output` | Exact registered names. `output=None` is a read-only analysis; otherwise a transform at the same or next layer. No backwards or skipped layers. |
| `requires` | Names of analyses that must already exist on this revision of the IR. Only declared inputs are provided. |
| `capabilities` | Additional device capabilities, checked together with both IR types. |
| `check_options` | Raises on invalid parameters during planning. Default rejects all options. |
| `run(value, ctx)` | Receives isolated copies of value, provider, analysis results and options. Returns a JSON object for analysis or `Change(new_value, metrics)` for transformation. |

A transform invalidates **all** prior analysis results, even when it reports
no change. Re-run an analysis to use it again. Earlier metrics remain in the
trace for audit but are not live dependencies. This conservative policy avoids
claiming preservation without a checker.

For example, register a new analysis from outside the compiler:

```python
from mlirq_qiskit.pipeline import PHYSICAL, PassSpec

def register_footprint(registry):
    def report(circuit, ctx):
        used = ctx.analyses["physical.resources"]["active"]
        return {"active_wires": len(used), "revision": ctx.architecture.revision}

    registry.register_pass(PassSpec(
        "lab.footprint", PHYSICAL, None, report,
        requires=("physical.resources",)))
```

The host can insert `{"pass":"lab.footprint"}` immediately after
`physical.resources`. Inserting it after `qrisk.mitigate` without a new
resource analysis is a configuration error. Python plugins are trusted code.
Copying isolates compiler values, not external I/O or plugin globals. Do not
perform hardware submission as an analysis or transform.

## 5. Versioned recipes and results

```json
{
  "version": 1,
  "architecture": "ibm_fez",
  "input": "qiskit.physical",
  "output": "qiskit.physical",
  "steps": [
    {"pass": "physical.resources"},
    {"pass": "qrisk.mitigate", "options": {"max_candidates": 10000}},
    {"pass": "physical.resources"}
  ]
}
```

`registry.plan(json_text_or_dict)` validates exact top-level fields, version,
nonempty step list, pass options, target capabilities, representation flow,
analysis availability and final type **before** invoking the first pass. JSON
text cannot contain duplicate fields. Names refer only to host registrations.
Config does not evaluate code, import modules, or select an executable path.

`plan.run(input_value)` snapshots the input and returns a `Result` with
`ir`, `value`, live `analyses` and a JSON-serializable `report`. The report
records the device description and ordered step names, indices, kinds,
options, input/output types and metrics. Repeated pass names have distinct
trace indices. On failure, `PipelineError.code` is `pipeline_config` or
`pipeline_execution`. The message identifies the failing step or boundary;
the original exception is chained. No partial output is returned. Input
legality, detailed native catalog validation, compiler availability and
checks that require a particular circuit occur at execution, not planning.

### Running the two examples

With the package installed from this checkout, run
`python examples/extend-compiler.py`. It loads
[portable.json](../examples/pipelines/portable.json) and selects each of
two synthetic devices. A chain and a fully connected three-wire target
implement the same logical example. Qiskit does routing; the host handles
the target switch, footprint budget, gate-property binding and result type.
The second output path uses the external `lab.links` extension.
Neither case requires the native binary, a service account or a QRisk catalog.

For the [physical QRisk recipe](../examples/pipelines/qrisk.json), build
`mlirq-opt`, install the experiments dependencies and run from the repo root:

```python
from pathlib import Path
from qiskit import QuantumCircuit
from qiskit_ibm_runtime.fake_provider import FakeFez
from mlirq_qiskit import NativeCompiler
from mlirq_qiskit.pipeline import (
    QiskitArchitecture, Registry, register_qiskit, register_qrisk,
)

registry = Registry()
register_qiskit(registry)
registry.register_architecture(QiskitArchitecture("ibm_fez", "offline-example", FakeFez().target))
register_qrisk(registry, Path("patterns/qrisk-imported.json"),
               compiler=NativeCompiler("build/bin/mlirq-opt"))
physical = QuantumCircuit(5)
physical.sx(3)
physical.cz(3, 4)
physical.rz(-3.141593, 3)
physical.sx(4)
plan = registry.plan(Path("examples/pipelines/qrisk.json").read_text())
result = plan.run(physical)
print(result.value, result.report["steps"][1]["metrics"]["after"])
```

This small fixture is already physical. The optional pass reuses
`optimize_compiled_circuit` and the native catalog validator. It does
not invoke the logical mapping step. Its counts are a compiler objective,
not a prediction of hardware fidelity.

## 6. Evidence required for extension claims

| Question | Experiment and failure condition |
|---|---|
| Can others extend the IR? | Register an external L2 view; corrupt its index and expect a verifier error. Track changes to core files separately from new extension code. |
| Can one pipeline target multiple machines? | Swap only the architecture registration/config, compare supported ordered operands, output layout and link use. Reject reversed directed links and reserved-qubit use. Chain and mesh are synthetic topology tests, not proof of portability across modalities. |
| Can independent passes compose? | Plan with a missing analysis, plan again with one invalidated by a rewrite, then recompute it. Only the last pipeline should run. Check rejection before any plugin executes. |
| Can a profile be device-specific? | Hold the physical input constant; change only the device. Measure active and inactive pattern counts, failed rewrites and equivalence. Measure hardware quality separately on matched circuits. |
| What does extension cost? | Compare core files touched, adapter code, tests, new semantics and reuse across providers. For runtime compare direct M1 against the same pipeline on identical inputs, separating snapshot, verifier, pass and serialization costs. |

See [pipeline tests](../test/python/test_pipeline.py). The extension example
and native QRisk integration run in the standard CI matrix. The design makes
future experiments reproducible; it does not claim a measured engineering
speedup, support for all execution models, or automatic correctness of
third-party passes.

## 7. Portable input and offline superconducting evaluation

Register `register_portable(registry)` for **portable.logical**, an L0
QuantumCircuit independent of the device capability set. The verifier
requires an unmapped, unscheduled, bound circuit with finite angles, H,
X, RZ, CX, CZ and optional terminal measurements (one write per measured
wire and classical bit). Unsupported gates, delays, barriers, reset, reuse
and control flow fail at entry. The manifest uses zero-based instruction
positions as **input** IDs, preserving operand order, labels, parameters,
phase and readout indices. Its hash covers these logical fields, not arbitrary
metadata or a claim of gate correspondence through Qiskit synthesis.

For [the superconducting recipe](../examples/pipelines/superconducting.json),
also register `register_qiskit` and `register_superconducting` and add a
QiskitArchitecture. The same-layer sc.bridge requires portable.manifest,
checks capacity and hands off to qiskit.logical. Only this route needs
qiskit.target; another architecture can consume portable.logical directly.
Reservations are checked on the mapped circuit, not solved by a new router.
The existing qiskit.physical entry skips the first three steps and retains
physical indices. QRisk remains optional, between mapping and binding, and
is disabled in this experiment. sc.profile records ordered two-qubit pairs,
missing durations and initial/final layouts on the bound IR. The driver
reads metrics from the trace because transformations clear prior analyses.

From the repository root in a fresh Python environment:

```sh
python -m pip install -e '.[experiments]' 'qiskit==2.5.2'
python examples/evaluate-superconducting.py --output results/sc-m1
```

Use a new directory per run. The [driver](../examples/evaluate-superconducting.py)
checks both SDK versions and [target hashes](../examples/pipelines/ibm-offline.json)
before running. It uses bundled fake providers only. The two devices use
the same recipe except for architecture. Root-level QPYs are the 24 inputs;
each device directory contains its recipe, trace JSON and QPY for each
passing case. Load a QPY with `circuit, = qiskit.qpy.load(stream)` on a
binary stream. See summary.json for all cases, including errors; failures
return a nonzero exit code. Seconds cover plan execution, excluding the
independent oracle and file writes. ASAP seconds are estimates, not QPU use.

The [oracle](../python/mlirq_qiskit/experiments/portable.py) checks the
decoded QPY, including its readout permutation. On at most ten active wires
it compares the entire logical input subspace (ancillas start in zero) up to
one global phase, including zero-amplitude expectations on ancillary output
rows. Maximum allowed absolute amplitude error is 1e-8. Wider cases fail
explicitly. Success demonstrates a device switch **within** superconducting
hardware, not fidelity gains or support for other modalities.

## 8. Offline trapped-ion model

The architecture-plan M2 plugin is a serial, all-to-all reference model.
It uses the [Forte gate conventions](https://docs.ionq.com/features/getting-started-with-native-gates)
but is neither a calibration snapshot nor an IonQ submission format. Register
`register_portable` and then `register_ion` from `mlirq_qiskit.pipeline.ion`.
Load [the device](../examples/pipelines/ion-offline.json) with
`IonArchitecture(**profile)`. Its ordered ion list excludes reservations.
The [recipe](../examples/pipelines/ion.json) needs no Qiskit Target:

1. `ion.assign` consumes the manifest and assigns each wire a distinct ion
   in order (L1). Device and source hashes protect against stale assignments.
2. `ion.lower` emits GPi, GPi2 and ZZ (L2). The first two take axis phases
   in [0,1) turns, the last an interaction angle in [0,0.25] turns. These
   are model constraints. X is GPi(0). For H, follow X by GPi2(0.75).
   For RZ(a), follow X by GPi(a/(4 pi)) modulo one turn. For CZ, apply
   ZZ(0.25), then RZ(-pi/2) on each wire and subtract pi/4 from the
   circuit phase in radians. Surround CZ with H on the target for CX.
   Serial depth counts pulses, excluding readout; it is not elapsed time.
3. `ion.emit` produces UTF-8 JSON bytes (L3). `decode_ion(payload, device,
   source)` validates the schema, device, source binding, ions, parameter
   fields, source IDs and classical destinations and returns a physical
   circuit and layout. Matrices are evaluated directly from native records.
   This is a structural check; the separate operator oracle catches valid
   parameter values that implement the wrong transformation.

Run `python examples/evaluate-ion.py --output results/ion-m2` from the
repository root after installing the adapter. Each run requires a new
directory. The driver saves 24 QPY sources, native JSON, the model, recipe,
traces and summary including failures. It reloads both files before comparing
operators. For an independent replay use the saved source via `qpy.load`,
the saved profile, and `check_equivalence(source, decoded, layout, layout)`.
Compilation seconds exclude I/O and the numerical oracle. See
[negative tests](../test/python/test_ion.py) for bad units, repeated ions,
stale bindings, changed readout and incorrect but physically valid gates.

## 9. Offline neutral-atom model

Run `python examples/evaluate-atom.py --output results/atom-m3`. The
[profile](../examples/pipelines/atom-offline.json) is synthetic: coordinates
and distances are in micrometers, time in microseconds. Storage sites come
first, followed by interaction sites. Atoms, identified by logical wire
number, can move; site IDs do not change. There are no parallel moves,
row/column coupling, pulse synthesis or claims about actual device timing.

After `register_portable`, call `register_atom` from
`mlirq_qiskit.pipeline.atom` and register `AtomArchitecture(**profile)`.
The [recipe](../examples/pipelines/atom.json) places atoms on unique home
sites, schedules serial events and exports versioned JSON. H, X and RZ
are individually addressed; CX uses H on the target around a CZ.
For each CZ the scheduler tries both move orders and ordered pairs of
interaction sites. It reverses the moves after the gate. Failure means
this strategy found no straight-line route, not that no physical solution
exists.

`replay(program, device)` starts from home occupancy, not scheduler state.
It checks source order, atom/site correspondence, timing, occupancy,
distance to the entire move segment, interaction radius, spectators, storage
readout and final occupancy. Routing and replay share geometric predicates.
`decode_atom(payload, device, source)` additionally checks source binding,
gate provenance, readout and CX expansion. The returned circuit is indexed
by atom identity; the oracle checks its full operator and classical map.
The summary includes serial move counts, path lengths and modeled finish
times, not measured latencies. See [tests](../test/python/test_atom.py)
for blocked and alternate paths and malformed events.

## 10. Three-architecture reproduction

Use a clean directory for each run. From a checkout, install the pinned
packages as in section 7 and run:

```sh
python examples/evaluate-architectures.py --output results/architecture-study
```

The experiment uses Python 3.12, Qiskit 2.5.2, Runtime 0.47.0 and only
offline models. No IBM credentials or native executable are required.
The driver checks a frozen digest of the 24 logical input manifests, then
compares each successful result's input hash against it. The primary set is
24 inputs times **three** models: FakeFez, the serial ion model and the
zoned atom model. FakeMarrakesh is a separate same-family replication, not
a fourth architecture or a previously unseen test set. Missing rows count
as failures. A failed driver or case causes a nonzero exit.

- `summary.json` and `cases.csv`: aggregate and per-input checks. Seconds
  cover plan execution (including validation and export), not plan setup,
  disk I/O or the final oracle. Timings include copying, and are not a
  ranking: fake devices and small reference models have different sizes.
- `manifest.json` and `versions.json`: frozen inputs and actual environment.
  Subdirectories include the source QPYs, serialized outputs, recipes,
  individual reports and per-model resource counts.
- `ledger.json`: implementation, driver, tests and configuration reported
  separately. Count nonblank Python lines excluding comment-only lines and
  standalone string statements; count nonblank JSON lines. Shared modules
  appear once. The core file is compared by SHA-256 to the frozen planner
  at cb7d64f39a03. The ledger is not a labor estimate.

The table below describes **the original M4 snapshot** (`c475dcc`).
For the subsequent [RQ1 comparison](rq1-qiskit.md), the same algorithms
and validators moved to `models/`. On a newer checkout, `implementation`
counts the adapter, `shared_model` counts the backend code, and `shared`
includes the portable input and the serial registration helper.

| Module | Implementation | Driver | Tests | Config | Added IRs / passes |
|---|---:|---:|---:|---:|---:|
| Superconducting | 41 | 83 | 67 | 30 | 0 / 2 |
| Trapped ion | 198 | 13 | 94 | 18 | 3 / 3 |
| Neutral atom | 272 | 13 | 87 | 22 | 3 / 3 |

The SC count excludes the pre-existing Qiskit mapper/adapter. The common
portable module (56), workloads/oracle (74), shared model driver (53)
and joint evaluation script are separate. Package exports, wheel checks,
docs and vendor SDK code are excluded. The new models reuse Qiskit and
NumPy and require no extra vendor clients. The 191-line registry is
unchanged. Developer time was not instrumented.

In the initial offline run, 72/72 primary cases and 24/24 same-family
cases passed. These results concern representability, physical constraints
under the models, and decoded ideal semantics. They do not establish
vendor executability, hardware quality, or general correctness.
