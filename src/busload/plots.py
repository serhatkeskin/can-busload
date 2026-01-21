"""Static charts (matplotlib) for reports and the README."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from .analysis import LoadReport
from .dbc import Network
from .simulate import SimResult

SURFACE = "#ffffff"
TEXT = "#191919"
MUTED = "#666666"
GRID = "#e6e6e6"
SERIES = ("#257de0", "#f47230", "#00b894")  # first three slots of the validated categorical order
BLUE_LIGHT = "#9dc8f7"  # sequential blue, step 200


def _axes(width: float = 8.0, height: float = 4.2) -> tuple[Any, Any]:
    fig, ax = plt.subplots(figsize=(width, height), dpi=150)
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=MUTED, labelsize=9)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    return fig, ax


def _reference(ax: Any, value: float, label: str, x: float | None = None) -> None:
    """Dashed reference line; the label sits at the right edge, or at data ``x`` if given."""
    ax.axhline(value, color=MUTED, linewidth=1, linestyle=(0, (4, 3)), zorder=1)
    box = {"facecolor": SURFACE, "edgecolor": "none", "pad": 1.0}
    if x is None:
        ax.text(
            0.995,
            value,
            label,
            color=MUTED,
            fontsize=8,
            ha="right",
            va="center",
            bbox=box,
            transform=ax.get_yaxis_transform(),
        )
    else:
        ax.text(x, value, label, color=MUTED, fontsize=8, ha="left", va="center", bbox=box)


def _header(ax: Any, title: str, ncols: int) -> None:
    """Title on top, legend in its own row under it, both left-aligned above the plot."""
    ax.set_title(title, color=TEXT, fontsize=11, loc="left", pad=24)
    ax.legend(
        frameon=False,
        fontsize=8,
        labelcolor=TEXT,
        ncols=ncols,
        loc="lower left",
        bbox_to_anchor=(0.0, 1.0),
        borderaxespad=0.2,
        handlelength=1.6,
    )


def _save(fig: Any, path: str | Path) -> None:
    fig.tight_layout()
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)


def plot_sweep(network: Network, reports: Sequence[LoadReport], path: str | Path) -> None:
    """Load per bit rate: unstuffed load plus the worst-case stuffing margin."""
    fig, ax = _axes()
    labels = [r.timing.label for r in reports]
    best = [r.best_pct for r in reports]
    margin = [r.worst_pct - r.best_pct for r in reports]
    x = range(len(reports))
    ax.bar(
        x, best, width=0.55, color=SERIES[0], edgecolor=SURFACE, linewidth=2, label="load without stuffing", zorder=2
    )
    ax.bar(
        x,
        margin,
        bottom=best,
        width=0.55,
        color=BLUE_LIGHT,
        edgecolor=SURFACE,
        linewidth=2,
        label="worst-case stuff bits",
        zorder=2,
    )
    top = max(r.worst_pct for r in reports)
    for i, report in enumerate(reports):
        ax.text(
            i,
            report.worst_pct + top * 0.015,
            f"{report.worst_pct:.1f} %\n{report.status.value.upper()}",
            ha="center",
            va="bottom",
            fontsize=8,
            color=TEXT,
            bbox={"facecolor": SURFACE, "edgecolor": "none", "pad": 0.5},
        )
    warn = reports[0].warn_pct
    _reference(ax, warn, f"warning {warn:g} %")
    _reference(ax, 100, "saturated")
    ax.set_xticks(list(x), labels)
    ax.set_xlim(-0.6, len(reports) - 0.4 + 0.5)
    ax.set_ylim(0, max(112, top * 1.16))
    ax.set_ylabel("bus load %", color=MUTED, fontsize=9)
    ax.set_xlabel("bit rate (nominal / data phase)", color=MUTED, fontsize=9)
    _header(ax, f"{network.name}: {len(reports[0].rows)} messages, {reports[0].frames_per_s:.0f} frames/s", 2)
    _save(fig, path)


def plot_windows(
    network: Network, results: Sequence[SimResult], warn_pct: float, path: str | Path, seconds: float = 0.5
) -> None:
    """Sliding-window load over time, one line per release-offset strategy."""
    fig, ax = _axes(8.0, 3.9)
    end = seconds * 1000
    for color, result in zip(SERIES, results, strict=False):
        sliding = result.sliding_pct()
        step = result.window_s / 10
        count = min(len(sliding), round((seconds - result.window_s) / step) + 1)
        times = [(k * step + result.window_s) * 1000 for k in range(count)]
        ax.plot(
            times,
            sliding[:count],
            color=color,
            linewidth=1.3,
            zorder=3,
            label=f"offsets {result.config.offsets.value}: peak {result.peak_window_pct:.0f} %",
        )
    average = results[0].load_pct
    _reference(ax, warn_pct, f"warning {warn_pct:g} %", end * 1.02)
    ax.axhline(average, color=TEXT, linewidth=1, zorder=2)
    ax.text(end * 1.02, average, f"average {average:.1f} %", color=TEXT, fontsize=8, ha="left", va="center")
    window = results[0].config.window_ms
    ax.set_ylim(0, 105)
    ax.set_xlim(window, end * 1.17)
    ax.set_xticks([t for t in range(0, int(end) + 1, 100) if t >= window])
    ax.set_ylabel(f"load in the last {window:g} ms (%)", color=MUTED, fontsize=9)
    ax.set_xlabel("simulated time (ms)", color=MUTED, fontsize=9)
    _header(ax, f"{network.name} at {results[0].timing.label} bit/s: same average load, different peaks", 3)
    _save(fig, path)


def plot_stuffing(panels: Sequence[tuple[str, list[int], dict[str, int]]], path: str | Path) -> None:
    """Histogram of exact frame lengths with the analytical bounds marked."""
    fig, axes = plt.subplots(1, len(panels), figsize=(8.0, 3.4), dpi=150)
    fig.patch.set_facecolor(SURFACE)
    for ax, (title, lengths, marks) in zip(axes, panels, strict=True):
        ax.set_facecolor(SURFACE)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            ax.spines[side].set_color(GRID)
        ax.tick_params(colors=MUTED, labelsize=8)
        low, high = min([*lengths, *marks.values()]), max([*lengths, *marks.values()])
        counts = [lengths.count(n) for n in range(low, high + 1)]
        ax.bar(range(low, high + 1), counts, width=0.8, color=SERIES[0], edgecolor=SURFACE, linewidth=0.5)
        top = max(counts)
        span = high - low
        for index, (name, value) in enumerate(marks.items()):
            ax.axvline(value, color=MUTED, linewidth=1, linestyle=(0, (4, 3)))
            right = index == len(marks) - 1  # the last bound is labelled on its right side
            ax.text(
                value + (1 if right else -1) * span * 0.012,
                top * 1.12,
                f"{name}: {value}",
                color=TEXT,
                fontsize=7,
                rotation=90,
                ha="left" if right else "right",
                va="top",
            )
        ax.set_ylim(0, top * 1.15)
        ax.set_xlim(low - span * 0.06, high + span * 0.08)
        ax.set_title(title, color=TEXT, fontsize=9, loc="left")
        ax.set_xlabel("bits on the wire", color=MUTED, fontsize=8)
    axes[0].set_ylabel("frames", color=MUTED, fontsize=8)
    count = len(panels[0][1])
    fig.suptitle(f"Exact length of {count:,} frames with random payloads", color=TEXT, fontsize=10, x=0.01, ha="left")
    _save(fig, path)
