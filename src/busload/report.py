"""Plain-text and JSON rendering of reports."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .analysis import LoadReport
from .dbc import Network
from .frame import Stuffing
from .measure import Comparison
from .simulate import SimResult

STUFFING_LABEL = {
    Stuffing.NONE: "none (shortest frames)",
    Stuffing.WORST: "worst case, ID-agnostic bound",
    Stuffing.WORST_ID: "worst case for each ID and DLC",
}


def table(header: Sequence[str], rows: Sequence[Sequence[Any]], align: str) -> list[str]:
    """``align`` holds one ``<`` or ``>`` per column."""
    cells = [[str(c) for c in header]] + [[str(c) for c in row] for row in rows]
    widths = [max(len(row[i]) for row in cells) for i in range(len(header))]

    def line(row: Sequence[str]) -> str:
        parts = [c.ljust(w) if a == "<" else c.rjust(w) for c, w, a in zip(row, widths, align, strict=True)]
        return "  ".join(parts).rstrip()

    rule = "  ".join("-" * w for w in widths)
    return [line(cells[0]), rule] + [line(row) for row in cells[1:]]


def _ms(value: float | None) -> str:
    return "-" if value is None else f"{value:g} ms"


def load_report(network: Network, report: LoadReport, by_sender: bool = False) -> str:
    out = [
        f"{network.name}: {len(report.rows)} messages at {report.timing.label} bit/s, "
        f"stuffing {STUFFING_LABEL[report.stuffing]}",
        "",
    ]
    rows = []
    for row in report.rows:
        m = row.message
        rows.append(
            [
                m.id_label,
                m.name,
                m.sender,
                m.spec.label,
                m.spec.length,
                _ms(m.period_ms),
                row.best.total,
                row.worst.total,
                f"{row.worst_s * 1e6:.1f}",
                f"{row.worst_pct:.2f}",
            ]
        )
    out += table(
        ["ID", "Message", "Sender", "Type", "Bytes", "Period", "Min bits", "Max bits", "Max us", "Load %"],
        rows,
        "<<<<>>>>>>",
    )
    out += [
        "",
        f"frames/s {report.frames_per_s:.0f}   load {report.best_pct:.2f} % (no stuffing) .. "
        f"{report.worst_pct:.2f} % (worst case)   status {report.status.value.upper()} "
        f"(warning at {report.warn_pct:g} %, headroom {report.headroom_pct:+.2f} %)",
    ]
    if by_sender:
        out += [
            "",
            *table(
                ["Sender", "Messages", "Load %"],
                [[name, count, f"{load:.2f}"] for name, load, count in report.by_sender()],
                "<>>",
            ),
        ]
    out += notes(network)
    return "\n".join(out)


def notes(network: Network) -> list[str]:
    return ["", *(f"note: {n}" for n in network.notes)] if network.notes else []


def sweep_report(network: Network, reports: Sequence[LoadReport]) -> str:
    rows = [
        [r.timing.label, f"{r.best_pct:.2f}", f"{r.worst_pct:.2f}", f"{r.headroom_pct:+.2f}", r.status.value.upper()]
        for r in reports
    ]
    warn = reports[0].warn_pct if reports else 0
    head = [
        f"{network.name}: {len(reports[0].rows) if reports else 0} messages, "
        f"{reports[0].frames_per_s:.0f} frames/s, warning at {warn:g} %",
        "",
    ]
    lines = table(["Bit rate", "Min load %", "Max load %", "Headroom %", "Status"], rows, "<>>><")
    return "\n".join(head + lines + notes(network))


def simulation_report(result: SimResult, report: LoadReport, top: int = 5) -> str:
    c = result.config
    out = [
        f"simulated {c.duration_s:g} s at {result.timing.label} bit/s: payload {c.payload.value}, "
        f"offsets {c.offsets.value}, release jitter {c.jitter_ms:g} ms, seed {c.seed}",
        f"average load {result.load_pct:.2f} % (analytical {report.best_pct:.2f} .. {report.worst_pct:.2f} %)",
        f"peak load in any {c.window_ms:g} ms window {result.peak_window_pct:.2f} %",
        f"overwritten frames {result.overwritten}, still queued at the end {result.backlog}",
        "",
    ]
    worst = sorted(result.stats, key=lambda s: -s.max_latency_s)[:top]
    out += table(
        ["Message", "ID", "Period", "Offset", "Sent", "Lost", "Max latency us"],
        [
            [
                s.message.name,
                s.message.id_label,
                _ms(s.message.period_ms),
                f"{s.offset_s * 1e3:g} ms",
                s.sent,
                s.overwritten,
                f"{s.max_latency_s * 1e6:.0f}",
            ]
            for s in worst
        ],
        "<<>>>>>",
    )
    return "\n".join(out)


def comparison_report(comparison: Comparison, source: str) -> str:
    m = comparison.measurement
    out = [
        f"{source}: {m.frames} frames in {m.span_s:.3f} s, {m.error_frames} error frames, "
        f"exact lengths at {m.timing.label} bit/s",
        "",
    ]
    rows = []
    for row in comparison.rows:
        o = row.observed
        period = o.mean_period_s if o else None
        rows.append(
            [
                row.message.name,
                row.message.id_label,
                _ms(row.message.period_ms),
                "-" if period is None else f"{period * 1e3:.3f} ms",
                "-" if o is None else f"{o.jitter_s * 1e3:.3f}",
                0 if o is None else o.count,
                "-" if o is None else f"{o.min_bits}..{o.max_bits}",
                f"{row.analytic.best.total}..{row.id_bound.total}",
                "ok" if row.within_bounds and o is not None else "FAIL",
            ]
        )
    out += table(
        ["Message", "ID", "DBC period", "Observed", "Jitter ms", "Frames", "Bits seen", "Bits bound", ""],
        rows,
        "<<>>>>>><",
    )
    report = comparison.report
    out += [
        "",
        f"analytical  {report.best_pct:6.2f} % no stuffing .. {report.worst_pct:6.2f} % worst case",
        f"predicted   {comparison.predicted_pct:6.2f} % (observed frame lengths at DBC periods)",
        f"measured    {m.rate_load_pct:6.2f} % from observed periods ({comparison.rate_error_pct:+.2f} %), "
        f"{m.load_pct:.2f} % busy over the capture, peak {m.window_s * 1e3:g} ms window {m.peak_window_pct:.2f} %",
    ]
    if comparison.unknown:
        ids = ", ".join(f"0x{s.key[0]:X}{'x' if s.key[1] else ''}" for s in comparison.unknown)
        out.append(f"not in the DBC: {ids}")
    failures = comparison.failures()
    out += ["", "PASS" if not failures else "FAIL", *(f"  {f}" for f in failures)]
    return "\n".join(out)


def report_json(network: Network, reports: Sequence[LoadReport]) -> dict[str, Any]:
    return {
        "network": network.name,
        "notes": network.notes,
        "not_counted": [m.name for m in network.unbounded],
        "reports": [
            {
                "bitrate": r.timing.nominal,
                "data_bitrate": r.timing.data,
                "stuffing": r.stuffing.value,
                "warn_pct": r.warn_pct,
                "status": r.status.value,
                "frames_per_s": round(r.frames_per_s, 3),
                "load_pct": {"min": round(r.best_pct, 4), "max": round(r.worst_pct, 4)},
                "messages": [
                    {
                        "name": row.message.name,
                        "id": row.message.spec.can_id,
                        "extended": row.message.spec.extended,
                        "type": row.message.spec.label,
                        "length": row.message.spec.length,
                        "period_ms": row.message.period_ms,
                        "period_source": row.message.period_source,
                        "bits": {"min": row.best.total, "max": row.worst.total},
                        "max_us": round(row.worst_s * 1e6, 3),
                        "load_pct": {"min": round(row.best_pct, 4), "max": round(row.worst_pct, 4)},
                    }
                    for row in r.rows
                ],
            }
            for r in reports
        ],
    }
