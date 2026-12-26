"""Render a paper-size vector figure from an existing cost study (Matplotlib)."""
import argparse
import csv
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import NullLocator

STYLE = {
    "mlirq": ("MLIRQ", "#085c67", "o", "-"),
    "mlirq_borrow": ("MLIRQ, count borrows", "#085c67", "v", "--"),
    "qiskit": ("Qiskit adapter", "#ba5228", "s", "-"),
    "qiskit_copy": ("Qiskit, count copies", "#ba5228", "^", "--"),
}


def plot(folder, output):
    with (folder / "scale.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    plt.rcParams.update({"font.size": 8, "font.family": "DejaVu Sans", "pdf.fonttype": 42,
                         "axes.spines.top": False, "axes.spines.right": False,
                         "axes.spines.left": False, "axes.edgecolor": "#acb5be",
                         "axes.labelcolor": "#263948", "text.color": "#182e41"})
    fig, axes = plt.subplots(2, 3, figsize=(6.7, 4.03), sharey="row")
    for col, (model, label) in enumerate([("ion", "Trapped ion"), ("atom", "Neutral atom"),
                                            ("sc", "Superconducting")]):
        for row in range(2):
            ax = axes[row, col]
            if not row:
                ax.set_title(label, fontweight="bold", fontsize=9, pad=6)
            ax.set_yscale("log")
            ticks = [1, 3, 10, 30, 100, 300] if not row else [2, 5, 10, 20, 50, 100]
            ax.set_yticks(ticks, [str(t) for t in ticks])
            ax.set_ylim((0.67, 550) if not row else (1.9, 115))
            ax.yaxis.set_minor_locator(NullLocator())
            ax.grid(axis="y", color="#dbe2e5", linewidth=.6)
            ax.set_axisbelow(True)
            ax.tick_params(length=0, pad=3, colors="#364958", labelsize=7.5)
            ax.set_xlim(-.12, 3.12)
            if not col:
                ax.set_ylabel("Wall time (ms)")
            xs = [17, 68, 272, 1088] if not row else [1, 4, 16, 64]
            ax.set_xticks(range(4), [str(x) for x in xs])
            if col == 1:
                ax.set_xlabel("Logical gates" if not row else "Count pass invocations", labelpad=3)
            for arm, (_, color, marker, style) in STYLE.items():
                if not row and style != "-":
                    continue
                selected = [r for r in rows if r["model"] == model and r["arm"] == arm and
                            (r["counts"] == "1" if not row else r["logical_gates"] == "68")]
                selected.sort(key=lambda r: int(r["logical_gates" if not row else "counts"]))
                x = list(range(len(selected)))
                if len(x) != 4:
                    raise ValueError("The plot needs the full sweep")
                y = [float(r["wall_ms"]) for r in selected]
                if not row:
                    ax.fill_between(x, [float(r["wall_q1_ms"]) for r in selected],
                                    [float(r["wall_q3_ms"]) for r in selected],
                                    color=color, alpha=.15, linewidth=0)
                ax.plot(x, y, color=color, marker=marker, linestyle=style, markersize=4,
                        markerfacecolor=color if style == "-" else "white", linewidth=1.25)
    handles = [Line2D([], [], color=c, marker=m, linestyle=s, label=name, markersize=4,
                      markerfacecolor=c if s == "-" else "white", linewidth=1.25)
               for name, c, m, s in STYLE.values()]
    fig.legend(handles=handles, ncol=4, frameon=False, loc="lower center",
               bbox_to_anchor=(.51, .00), handletextpad=.4, columnspacing=1.15, fontsize=7.5)
    fig.subplots_adjust(left=.093, right=.978, top=.926, bottom=.185, hspace=.49, wspace=.16)
    fig.savefig(output, bbox_inches="tight", pad_inches=.05)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    plot(args.folder, args.output)
