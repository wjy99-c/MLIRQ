# Native design contract

See [extensible compiler design](extensible-compiler.md) for host IR
registration, architecture providers, pass composition, recipes and examples.
The table below distinguishes the native implementation from host adapters.

## Connection to the proposal

The recovered MLIRQ design has four layers: L0 logical (IR-L), L1
architecture-aware (IR-A), L2 backend lowering (IR-B), and L3 executable
(IR-X). HALO supplies resource-sharing information. The July diagram called
the learned backend-pattern component QRisk; the later proposal summary calls
that component QLearn. This repository does not assume those research
components have already been implemented in full. The QRisk integration
described below implements the initial pattern-guided compilation path.

| Layer | Long-term responsibility | Current implementation |
| --- | --- | --- |
| L0 / IR-L | Logical semantics and architecture-independent optimization | Typed, closed, straight-line circuit; ownership verifier; adjacent inverse cancellation |
| L1 / IR-A | Placement, routing, resource constraints, coarse scheduling | Identity placement, topology verification, backend-specific QRisk matching and commuting rewrites |
| L2 / IR-B | Native-gate decomposition, direction correction, fine scheduling | Host adapter binds native instructions to a target snapshot; Qiskit handles decomposition. No native L2 dialect. |
| L3 / IR-X | Backend output, timing/pulse validation, submission artifacts | Host adapter verifies a portable QPY package. No native pulse dialect or submission pass. |

The first two stages share a small dialect, with a checked `mlirq.stage`
attribute distinguishing contracts. This is an incremental starting point;
four nominal dialects with identical semantics would add complexity without
providing the promised layer boundaries. Split representations as their
operation sets and invariants actually diverge.

## Backend compilation boundary

M1 accepts a Qiskit `QuantumCircuit` that the caller has already compiled for
a specific backend, together with the exact backend identity, its target, and
a QRisk catalog. It returns a Qiskit circuit with equivalent ideal behavior
and fewer matched occurrences where a supported rewrite is available, plus a
structured report. The first input subset is static, parameter-bound circuits
after gate optimization and before timing scheduling. The detailed task list
and acceptance criteria are in [roadmap.md](roadmap.md).

The T1–T4 adapter imports this circuit directly into physically mapped
`mlirq.stage = "architecture"` IR and can invoke the native QRisk passes.
It exports native order back to Qiskit while retaining input metadata.
This path does not invoke logical optimization, identity mapping,
routing, gate lowering, or Qiskit's transpiler. The custom router remains
removed. The four-layer proposal above is the longer-term design; M1 reuses
the current physical IR without requiring new L2/L3 dialects first.

Conversion must preserve physical indices, circuit width and idle/auxiliary
wires, Qiskit's existing layout metadata, classical registers and measurement
destinations, global phase, and barriers. Existing layout permutations are
provenance to preserve, not instructions to remap the compiled circuit again.
Gate instruction legality must be checked against the supplied Qiskit target
before and after optimization, separately from the current topology verifier.
Unsupported operations or timing semantics must be rejected explicitly.

The native matcher, commuting rewrites, and Qiskit import/export bridge are
implemented. The importer retains independent input/target snapshots, full
circuit width, physical indices, phase records, and measurement destinations.
The combined optimizer validates exported instructions against the Target,
rescans exported pattern counts, and returns a structured report.
Opaque IR annotations act as rewrite fences. Qiskit barriers are physical
directives and conservatively block all gate motion across them.
The bundle and structured export contracts are in
[qiskit-adapter.md](qiskit-adapter.md).
Any later gate rewrite requires another pattern scan on the final sequence.
MLIRQ owns the pattern transformations and verification at this boundary;
hardware execution and measured fidelity evaluation are later work.

## Quantum-state ownership

`!mlirq.qubit` names a wire in the joint quantum state. It does not imply
that the qubit has an independent statevector; entanglement is allowed.

Each quantum operation consumes its input SSA values and returns successor
wire values. Each quantum SSA result must have exactly one use. MLIR checks
definition-before-use and block dominance; the circuit verifier checks
linear use and circuit confinement. Every quantum wire ends in measurement
or explicit discard.

| Operation | Contract |
| --- | --- |
| `alloc` | Allocate a fresh wire in state zero; no qubit reuse in M0 |
| `h`, `x`, `z` | Consume one wire, produce its successor |
| `sx` | Positive square root of X: ((1+i) I + (1-i) X) / 2, including its global phase |
| `rz` | Apply diag(exp(-i angle/2), exp(i angle/2)); angle is a finite f64 in radians |
| `cx` | Consume distinct control and target wires; results retain that wire order |
| `cz` | Apply diag(1,1,1,-1) to distinct wires; results retain operand order |
| `measure` | Z-basis measurement returning i1 and consuming the wire |
| `barrier` | Architecture directive with distinct, ordered physical qubits; no state consumption; may reference measured wires |
| `discard` | Trace out a wire; this is not an assertion that the state is zero |
| `output` | Terminate the circuit, returning ordered classical bits |

Measurement is terminal for its wire. Mid-circuit measurement with quantum
continuation, feed-forward, reset/reuse, calls, block arguments, and control
flow need explicit future semantics and are rejected by the current operation
set or structural verifier. A barrier may name previously measured wires
because it is a directive, not quantum continuation.

For Qiskit conversion, leading allocations declare all existing input wires
and trailing discards close unmeasured wires in the internal representation.
Export validates those boundaries and omits this bookkeeping; it leaves
unmeasured output wires available to the caller and inserts no hardware
initialization, reset, or discard instruction. Export accepts only the current
reorder-only contract and rejects missing wires or altered instructions.

Quantum operations deliberately lack `Pure` and speculative-execution
traits. Unknown effects conservatively prevent generic DCE/CSE from treating
allocations or state transitions as ordinary reusable classical expressions.
The test suite exercises generic CSE/canonicalization on two allocations.

## Target contract

An optional circuit attribute describes a static topology:

```mlir
mlirq.target = {
  name = "synthetic-line-3",
  num_qubits = 3 : i64,
  coupling = array<i64: 0, 1, 1, 2>,
  directed = false
}
```

The flattened coupling array contains pairs. With `directed = true`, a
pair permits CX only in the listed control-to-target direction. With
`directed = false`, both directions are permitted. There are no implicit
all-to-all edges. Self-edges, invalid indices, incomplete pairs, unknown
fields, and malformed attribute types are errors.

CZ requires a listed coupling edge in either orientation because it is
symmetric. These are topology checks; accepting `sx` or `cz` does not assert
that every named backend natively supports the dialect's full gate set.

Identity placement assigns indices 0, 1, ... in allocation order separately
for each circuit. It checks capacity and every CX/CZ before applying any
placement to the module. Successfully mapped circuits receive
`mlirq.stage = "architecture"`, and each allocation receives `physical`.
Architecture-stage IR always revalidates target legality on parsing.
This utility cannot repair non-neighbor interactions; it remains useful for
small examples and tests. M1 imports existing placement and does not run it.

Physical qubit reuse is deliberately unsupported, even after discard or
measurement. This avoids silently assuming reset, isolation, or an ancilla
lifetime policy that HALO has not yet supplied.

## Pass contracts

| Pass | Preconditions | Result / preserved invariants |
| --- | --- | --- |
| `mlirq-logical-opt` | Verified L0 circuits, stage absent or `logical` | Identical ideal behavior; valid linear SSA; removes adjacent unannotated inverse pairs |
| `mlirq-map-identity` | Verified L0 circuits and complete topology | L1 placements satisfying capacity/connectivity/direction; wire order unchanged |
| `mlirq-verify-target` | L1 circuit | Read-only legality check |
| `mlirq-qrisk-scan` | L1 circuit and local pattern catalog | Report exact-backend, physical-wire occurrences; no gate changes |
| `mlirq-qrisk-mitigate` | L1 circuit and local pattern catalog | Exact commuting reorders; lower total occurrences without increasing any active pattern; unresolved hits reported |
| `mlirq-export-qiskit` | One verified architecture circuit with version 2 import metadata and source instruction IDs | Writes physical instructions and exact binary64 parameters to JSON; does not change IR |

The inverse-pair rewrite checks result/operand order and unique use for both
CX wires. It does not commute operations, fuse rotations, cross intervening
operations, or remove opaque annotations. Source locations remain attached
to the surviving operations. Future metadata-sensitive rewrites must define
how calibration, provenance, and learned-pattern annotations are preserved.

The QRisk pass runs on physically mapped IR, tracks physical wire identity
through SSA, and rebuilds the quantum operands after a reorder. Allocations,
measurements, explicit barriers, discards, and opaque gate annotations are
rewrite fences. The validated `mlirq.qiskit.source_index` attribute carries
instruction identity only and does not prevent movement. Labels remain in
the source snapshot and follow their instruction IDs through export. The pass verifies
the transformed module before committing any changes. Its matcher is a
scoped, ordered gate trace rather than a noise model or scheduler. See
[qrisk.md](qrisk.md) for the schema, upstream differences, and exact identities.

## Native extension boundaries

- The host Qiskit provider handles instruction support, calibration properties
  in seconds, snapshot identity and reservations. The current native
  `TargetModel` remains a topology contract, not a full resource model.
- HALO requires allocation/lifetime/reset and isolation contracts before
  physical reuse becomes legal.
- QRisk now has a versioned import schema with backend, physical qubits,
  parameters, and observation provenance. Schedule-aware identity, calibration
  freshness/invalidation, and hardware improvement evaluation remain open.
- Scheduling and pulse output must distinguish model estimates from measured
  hardware behavior. M0 reports no fidelity or hardware-performance claims.

## Upstream references

- [MLIR dialect organization and CMake](https://mlir.llvm.org/docs/Tutorials/CreatingADialect/)
- [MLIR operation definition specification](https://mlir.llvm.org/docs/DefiningDialects/Operations/)
- [MLIR pass infrastructure](https://mlir.llvm.org/docs/PassManagement/)
- [LLVM standalone example](https://github.com/llvm/llvm-project/tree/llvmorg-18.1.3/mlir/examples/standalone)
- [Qiskit transpiler stages](https://quantum.cloud.ibm.com/docs/en/guides/transpiler-stages)
