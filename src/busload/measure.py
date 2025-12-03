"""Bus load measured from recorded frames, and its comparison with the analysis.

Every recorded frame is re-encoded bit by bit (CRC-15 and stuffing included), so the
measured load uses the exact length of each frame rather than a bound. On ``vcan``
there is no physical layer: frames arrive without transmission time, and the measured
load is the time those frames would occupy on a real bus at the given bit rates.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import can

from .analysis import LoadReport, MessageLoad, analyze
from .bitstream import exact_bits
from .dbc import Message
from .frame import FrameBits, FrameSpec, Stuffing, frame_bits
from .timing import BusTiming


@dataclass(frozen=True)
class Observed:
    """One frame as seen on the bus."""

    timestamp: float
    can_id: int
    extended: bool = False
    fd: bool = False
    brs: bool = False
    esi: bool = False
    data: bytes = b""
    dlc: int | None = None  # raw DLC when it differs from len(data)
    remote: bool = False
    error: bool = False

    @property
    def key(self) -> tuple[int, bool]:
        return self.can_id, self.extended

    def bits(self) -> FrameBits:
        spec = FrameSpec(self.can_id, self.extended, self.fd, self.brs and self.fd, len(self.data))
        return exact_bits(spec, self.data, esi=int(self.esi), dlc=self.dlc, remote=self.remote)

    @classmethod
    def from_message(cls, message: can.Message) -> Observed:
        data = bytes(message.data)
        dlc = None
        if message.is_remote_frame:
            data, dlc = b"", message.dlc
        elif not message.is_fd and len(data) == 8 and message.dlc > 8:
            dlc = message.dlc  # Classical CAN DLC 9..15, still 8 data bytes
        return cls(
            timestamp=message.timestamp,
            can_id=message.arbitration_id,
            extended=message.is_extended_id,
            fd=message.is_fd,
            brs=message.bitrate_switch,
            esi=message.error_state_indicator,
            data=data,
            dlc=dlc,
            remote=message.is_remote_frame,
            error=message.is_error_frame,
        )


def read_log(path: str | Path) -> list[Observed]:
    """Frames from any log python-can reads: candump -L (.log), .asc, .blf, .trc, ..."""
    return [Observed.from_message(m) for m in can.LogReader(str(path))]


@dataclass
class IdStats:
    key: tuple[int, bool]
    count: int = 0
    first: float = math.inf
    last: float = -math.inf
    total_s: float = 0.0
    min_s: float = math.inf
    max_s: float = 0.0
    min_bits: int = 1 << 30
    max_bits: int = 0
    gaps: list[float] = field(default_factory=list)

    @property
    def mean_frame_s(self) -> float:
        return self.total_s / self.count

    @property
    def mean_period_s(self) -> float | None:
        return (self.last - self.first) / (self.count - 1) if self.count > 1 else None

    @property
    def jitter_s(self) -> float:
        """Largest deviation of a gap from the mean period."""
        period = self.mean_period_s
        return max((abs(g - period) for g in self.gaps), default=0.0) if period else 0.0


@dataclass
class Measurement:
    timing: BusTiming
    window_s: float
    start: float
    stop: float
    busy_s: float
    windows_pct: list[float]
    ids: dict[tuple[int, bool], IdStats]
    frames: int
    error_frames: int

    @property
    def span_s(self) -> float:
        return self.stop - self.start

    @property
    def load_pct(self) -> float:
        """Busy time over the observation span."""
        return 100.0 * self.busy_s / self.span_s if self.span_s > 0 else 0.0

    @property
    def rate_load_pct(self) -> float:
        """Sum of mean frame time / mean observed period; insensitive to where the capture starts."""
        total = 0.0
        for stats in self.ids.values():
            period = stats.mean_period_s
            if period:
                total += stats.mean_frame_s / period
            elif self.span_s > 0:
                total += stats.total_s / self.span_s
        return 100.0 * total

    @property
    def peak_window_pct(self) -> float:
        return max(self.windows_pct, default=0.0)


def measure(frames: Iterable[Observed], timing: BusTiming, window_ms: float = 100.0) -> Measurement:
    ordered = sorted((f for f in frames), key=lambda f: f.timestamp)
    data_frames = [f for f in ordered if not f.error]
    if not data_frames:
        raise ValueError("no data or remote frames in the capture")
    width = window_ms / 1000.0
    start = data_frames[0].timestamp
    stop = data_frames[-1].timestamp
    windows = [0.0] * (int((stop - start) / width) + 1)
    ids: dict[tuple[int, bool], IdStats] = {}
    busy = 0.0
    for frame in data_frames:
        bits = frame.bits()
        seconds = bits.seconds(timing)
        busy += seconds
        windows[min(int((frame.timestamp - start) / width), len(windows) - 1)] += seconds
        stats = ids.setdefault(frame.key, IdStats(frame.key))
        if stats.count:
            stats.gaps.append(frame.timestamp - stats.last)
        stats.count += 1
        stats.first = min(stats.first, frame.timestamp)
        stats.last = frame.timestamp
        stats.total_s += seconds
        stats.min_s = min(stats.min_s, seconds)
        stats.max_s = max(stats.max_s, seconds)
        stats.min_bits = min(stats.min_bits, bits.total)
        stats.max_bits = max(stats.max_bits, bits.total)
    full = [100.0 * w / width for w in windows[:-1]] or [100.0 * windows[0] / max(stop - start, width)]
    return Measurement(
        timing, width, start, stop, busy, full, ids, len(data_frames), len(ordered) - len(data_frames)
    )


@dataclass(frozen=True)
class ComparedMessage:
    analytic: MessageLoad
    observed: IdStats | None
    id_bound: FrameBits
    id_bound_s: float

    @property
    def message(self) -> Message:
        return self.analytic.message

    @property
    def within_bounds(self) -> bool:
        """Every observed frame lies between the unstuffed and the ID-aware worst length."""
        if self.observed is None:
            return True
        eps = 1e-12
        return self.analytic.best_s - eps <= self.observed.min_s and self.observed.max_s <= self.id_bound_s + eps

    @property
    def period_error_pct(self) -> float | None:
        if self.observed is None or self.observed.mean_period_s is None:
            return None
        expected = self.analytic.period_s
        return 100.0 * (self.observed.mean_period_s - expected) / expected

    @property
    def predicted_pct(self) -> float | None:
        """Load the observed frame lengths cause at the DBC period."""
        if self.observed is None:
            return None
        return 100.0 * self.observed.mean_frame_s / self.analytic.period_s


@dataclass
class Comparison:
    report: LoadReport
    measurement: Measurement
    rows: list[ComparedMessage]
    unknown: list[IdStats]
    missing: list[Message]
    tolerance_pct: float

    @property
    def predicted_pct(self) -> float:
        return sum(row.predicted_pct or 0.0 for row in self.rows)

    @property
    def rate_error_pct(self) -> float:
        predicted = self.predicted_pct
        return 100.0 * (self.measurement.rate_load_pct - predicted) / predicted if predicted else 0.0

    def failures(self) -> list[str]:
        out = [
            f"{row.message.name}: frame length {row.observed.min_bits}..{row.observed.max_bits} bits "
            f"outside {row.analytic.best.total}..{row.id_bound.total}"
            for row in self.rows
            if not row.within_bounds and row.observed is not None
        ]
        out += [f"{m.name}: no frames captured" for m in self.missing]
        if abs(self.rate_error_pct) > self.tolerance_pct:
            out.append(
                f"measured load {self.measurement.rate_load_pct:.2f} % deviates "
                f"{self.rate_error_pct:+.2f} % from the {self.predicted_pct:.2f} % the DBC periods predict"
            )
        measured = self.measurement.rate_load_pct
        low, high = self.report.best_pct, self.report.worst_pct
        slack = 1.0 + self.tolerance_pct / 100.0
        if not low / slack <= measured <= high * slack:
            out.append(f"measured load {measured:.2f} % outside the analytical range {low:.2f}..{high:.2f} %")
        return out

    @property
    def passed(self) -> bool:
        return not self.failures()


def compare(
    messages: Sequence[Message],
    measurement: Measurement,
    stuffing: Stuffing = Stuffing.WORST,
    tolerance_pct: float = 5.0,
) -> Comparison:
    timing = measurement.timing
    report = analyze(messages, timing, stuffing)
    seen = dict(measurement.ids)
    rows, missing = [], []
    for row in report.rows:
        spec = row.message.spec
        observed = seen.pop((spec.can_id, spec.extended), None)
        bound = frame_bits(spec, Stuffing.WORST_ID, timing)
        rows.append(ComparedMessage(row, observed, bound, bound.seconds(timing)))
        if observed is None:
            missing.append(row.message)
    unknown = sorted(seen.values(), key=lambda s: s.key)
    return Comparison(report, measurement, rows, unknown, missing, tolerance_pct)
