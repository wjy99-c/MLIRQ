"""Per-case crossover protocol. Setup, run time and traced allocations are separate."""
import gc
from statistics import median
from time import perf_counter_ns, process_time_ns
import tracemalloc

from .arms import ARMS, build, instrument, output


def orders(rng, repeats):
    """Randomly relabel a balanced four-treatment design every four runs."""
    if repeats <= 0 or repeats % 4:
        raise ValueError("Use a positive multiple of four repetitions")
    for _ in range(repeats // 4):
        labels = list(ARMS)
        rng.shuffle(labels)
        rows = [[labels[(i + j) % 4] for j in (0, 1, 3, 2)] for i in range(4)]
        rng.shuffle(rows)
        yield from rows


def plan_times(model, device, cfg, rng, repeats):
    rows = []
    for arm in ARMS:
        build(arm, model, device, cfg)
    for trial, order in enumerate(orders(rng, repeats)):
        for position, arm in enumerate(order):
            start = perf_counter_ns()
            fn = build(arm, model, device, cfg)
            elapsed = perf_counter_ns() - start
            rows.append(dict(model=model, steps=len(cfg["steps"]), arm=arm, trial=trial,
                             position=position, plan_ns=elapsed))
            del fn
    return rows


def run_case(model, device, cfg, source, count, rng, repeats):
    def fresh():
        return source if isinstance(source, bytes) else source.copy()

    plans = {arm: build(arm, model, device, cfg) for arm in ARMS}
    reference = None
    for arm in ARMS:
        # Check that the pass manager actually invokes every repeated counter.
        calls = []
        with instrument(arm, model, calls):
            out = output(arm, plans[arm](fresh()))
        if len(calls) != count:
            raise ValueError(f"{arm}: expected {count} counts, got {len(calls)}")
        if reference is None:
            reference = out
        elif out != reference:
            raise ValueError(f"Warmup disagrees: {arm}")
    del out
    gc.collect()
    trials = []
    for trial, order in enumerate(orders(rng, repeats)):
        for position, arm in enumerate(order):
            value = fresh()
            fn = plans[arm]
            with instrument(arm, model):
                start_cpu = process_time_ns()
                start = perf_counter_ns()
                result = fn(value)
                elapsed = perf_counter_ns() - start
                cpu = process_time_ns() - start_cpu
            if output(arm, result) != reference:
                raise ValueError(f"Timed result disagrees: {arm}")
            del result
            trials.append(dict(arm=arm, trial=trial, position=position, wall_ns=elapsed, cpu_ns=cpu))

    # One separate traced execution per prebuilt arm. Live reference and input
    # predate tracing, as do the target, manager and its plan.
    peaks = {}
    for arm in rng.sample(ARMS, len(ARMS)):
        gc.collect()
        value = fresh()
        fn = plans[arm]
        with instrument(arm, model):
            tracemalloc.start(1)
            try:
                result = fn(value)
                peaks[arm] = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
        if output(arm, result) != reference:
            raise ValueError(f"Traced result disagrees: {arm}")
        del result
    stats = {}
    for arm in ARMS:
        samples = [t for t in trials if t["arm"] == arm]
        stats[arm] = dict(wall_ms=median(t["wall_ns"] for t in samples) / 1e6,
                          cpu_ms=median(t["cpu_ns"] for t in samples) / 1e6,
                          peak_kib=peaks[arm] / 1024)
    return trials, stats, reference
