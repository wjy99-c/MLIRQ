"""Run a controlled target switch on a single Qiskit physical input. No IBM service."""
import argparse
import csv
from pathlib import Path
from collections import Counter
from qiskit import QuantumCircuit, transpile
from qiskit_ibm_runtime.fake_provider import FakeFez, FakeMarrakesh
from mlirq_qiskit import NativeCompiler, optimize_compiled_circuit, validate_target_instructions
from mlirq_qiskit.experiments.common import ROOT, digest, equivalence, save_circuit, read_json, write_json
from mlirq_qiskit.matching import count_patterns

DEVICES = ('ibm_fez', 'ibm_marrakesh')
CASES = ('fez_only', 'marrakesh_only', 'both', 'relocated', 'detuned', 'unfenced')
SIZES = (1, 2, 4, 8, 16)


def program(case, n):
    # Independent of the catalog reader. Use decimal angles from the two reports.
    q = QuantumCircuit(3, 3, name=f'{case}_{n}')
    shift = 0.01 if case == 'detuned' else 0
    for _ in range(n):
        if case != 'marrakesh_only':
            q.sx(0)
            q.cz(0, 1)
            q.rz(-3.141593 + shift, 0)
            q.sx(1)
            if case != 'unfenced':
                q.barrier()
        if case != 'fez_only':
            q.sx(0)
            q.rz(0.392699 + shift, 0)
            q.rz(3.141593, 2)
            q.cz(0, 2)
            if case != 'unfenced':
                q.barrier()
    q.sx(0)
    q.measure(range(3), range(3))
    return q


def trace(circuit):
    return [(i.operation.name, tuple(circuit.find_bit(q).index for q in i.qubits),
             tuple(map(float, i.operation.params)), tuple(circuit.find_bit(b).index for b in i.clbits))
            for i in circuit.data]


def counts(circuit, catalog):
    return tuple(sum(count_patterns(circuit, catalog, b).values()) for b in DEVICES)


def main(args):
    devices = (FakeFez(), FakeMarrakesh())
    cat = read_json(ROOT / 'patterns/qrisk-imported.json')
    compiler = NativeCompiler(args.mlirq_opt) if not args.inputs_only else None
    rows = []
    for case in CASES:
        for n in SIZES:
            layout = [3, 16, 4] if case == 'relocated' else [3, 4, 16]
            logical = program(case, n)
            inputs = [transpile(logical, backend=b, initial_layout=layout, optimization_level=3,
                                seed_transpiler=17) for b in devices]
            source = inputs[0]
            orig = trace(source)
            # Freeze ONE shared Qiskit output. Check its support against both devices.
            same_trace = orig == trace(inputs[1])
            for device in devices:
                validate_target_instructions(source, device.target)
            directory = args.output / f'{case}-{n}'
            before = counts(source, cat)
            if case != 'unfenced':
                assert before == (n if case in ('fez_only','both') else 0,
                                  n if case in ('marrakesh_only','both') else 0), (case,n,before)
            if args.inputs_only:
                print(case, n, before, same_trace)
                continue
            src_hash = save_circuit(directory / 'input.qpy', source)
            for idx, (name, device) in enumerate(zip(DEVICES, devices)):
                result = optimize_compiled_circuit(source, backend_name=name,
                    target=device.target, patterns=cat, compiler=compiler)
                out = result.circuit
                report = result.report
                sig = trace(out)
                after = counts(out, cat)
                check = equivalence(source, out)
                assert trace(source) == orig and Counter(sig) == Counter(orig)
                assert check['status'] == 'passed' and report['output_validation']['valid']
                assert report['final_rescan_agrees']
                assert sum(report['before'].values()) == before[idx]
                assert sum(report['after'].values()) == after[idx]
                if before[idx] == 0:
                    assert orig == sig
                output_hash = save_circuit(directory / f'{name}.qpy', out)
                write_json(directory / f'{name}.json', dict(report=report, oracle=check,
                           source_trace=orig, output_trace=sig))
                rows.append(dict(case=case, copies=n, backend=name, layout=':'.join(map(str, layout)),
                    same_transpiled_trace=same_trace, source_sha256=src_hash, output_sha256=output_hash,
                    source_trace=digest(orig), output_trace=digest(sig), changed=orig != sig,
                    fez_before=before[0], marrakesh_before=before[1], fez_after=after[0], marrakesh_after=after[1],
                    active_before=before[idx], active_after=after[idx],
                    inactive_delta=after[1-idx]-before[1-idx], status=report['status'],
                    rewrites=report['native']['circuits'][0]['rewrites'],
                    oracle=check['status'], seconds=report['timings_seconds']['total']))
    if rows:
        with (args.output / 'target_switch.csv').open('w', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        print(len(rows), 'native compilations. No hardware submissions.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('results/target-switch'))
    parser.add_argument('--mlirq-opt', default='build/bin/mlirq-opt')
    parser.add_argument('--inputs-only', action='store_true')
    main(parser.parse_args())
