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


def _reference(ax: Any, value: float, label: str, x: float) -> None:
    ax.axhline(value, color=MUTED, linewidth=1, linestyle=(0, (4, 3)))
    ax.text(x, value + 1.5, label, color=MUTED, fontsize=8, va="bottom")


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
    ax.bar(x, best, width=0.55, color=SERIES[0], edgecolor=SURFACE, linewidth=2, label="no stuffing")
    ax.bar(
        x,
        margin,
        bottom=best,
        width=0.55,
        color=BLUE_LIGHT,
        edgecolor=SURFACE,
        linewidth=2,
        label="worst-case stuffing",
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
        )
    warn = reports[0].warn_pct
    _reference(ax, warn, f"warning {warn:g} %", len(reports) - 0.6)
    _reference(ax, 100, "bus saturated", len(reports) - 0.6)
    ax.set_xticks(list(x), labels)
    ax.set_xlim(-0.6, len(reports) - 0.4 + 0.6)
    ax.set_ylim(0, max(115, top * 1.18))
    ax.set_ylabel("bus load %", color=MUTED, fontsize=9)
    ax.set_xlabel("bit rate (nominal / data phase)", color=MUTED, fontsize=9)
    ax.set_title(
        f"{network.name}: {len(reports[0].rows)} messages, {reports[0].frames_per_s:.0f} frames/s",
        color=TEXT,
        fontsize=11,
        loc="left",
    )
    ax.legend(frameon=False, fontsize=8, loc="upper right", labelcolor=TEXT)
    _save(fig, path)


def plot_windows(
    network: Network, results: Sequence[SimResult], warn_pct: float, path: str | Path, seconds: float = 1.0
) -> None:
    """Sliding-window load over time, one line per release-offset strategy."""
    fig, ax = _axes(8.0, 3.8)
    for color, result in zip(SERIES, results, strict=False):
        sliding = result.sliding_pct()
        step = result.window_s / 10
        count = min(len(sliding), int(seconds / step) + 1)
        times = [(k * step + result.window_s) * 1000 for k in range(count)]
        ax.plot(
            times,
            sliding[:count],
            color=color,
            linewidth=1.6,
            label=f"offsets {result.config.offsets.value}: peak {result.peak_window_pct:.0f} %",
        )
    average = results[0].load_pct
    ax.axhline(average, color=TEXT, linewidth=1)
    ax.text(seconds * 1000, average + 1.5, f"average {average:.1f} %", color=TEXT, fontsize=8, ha="right")
    _reference(ax, warn_pct, f"warning {warn_pct:g} %", 15)
    window = results[0].config.window_ms
    ax.set_ylim(0, 108)
    ax.set_xlim(window, seconds * 1000)
    ax.set_ylabel(f"load in the last {window:g} ms (%)", color=MUTED, fontsize=9)
    ax.set_xlabel("simulated time (ms)", color=MUTED, fontsize=9)
    ax.set_title(
        f"{network.name} at {results[0].timing.label}: same average, different peaks",
        color=TEXT,
        fontsize=11,
        loc="left",
    )
    ax.legend(frameon=False, fontsize=8, loc="upper right", labelcolor=TEXT, ncols=3)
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
        for i, (name, value) in enumerate(marks.items()):
            ax.axvline(value, color=MUTED, linewidth=1, linestyle=(0, (4, 3)))
            ax.text(
                value,
                top * (1.02 + 0.11 * (i % 2)),
                f"{name}\n{value}",
                color=TEXT,
                fontsize=7,
                ha="center",
                va="bottom",
            )
        ax.set_ylim(0, top * 1.42)
        ax.set_title(title, color=TEXT, fontsize=9, loc="left")
        ax.set_xlabel("bits on the wire", color=MUTED, fontsize=8)
    axes[0].set_ylabel("frames", color=MUTED, fontsize=8)
    _save(fig, path)
