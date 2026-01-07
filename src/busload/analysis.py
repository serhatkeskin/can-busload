"""Analytical bus load: sum of frame time / period over all bounded messages."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import Enum

from .dbc import Message
from .frame import FrameBits, Stuffing, frame_bits
from .timing import STANDARD_NOMINAL_RATES, BusTiming

DEFAULT_WARN_PCT = 70.0


class Status(Enum):
    OK = "ok"
    WARN = "warn"
    OVERLOAD = "overload"

    @classmethod
    def of(cls, load_pct: float, warn_pct: float) -> Status:
        if load_pct >= 100.0:
            return cls.OVERLOAD
        return cls.WARN if load_pct >= warn_pct else cls.OK


@dataclass(frozen=True)
class MessageLoad:
    message: Message
    best: FrameBits
    worst: FrameBits
    best_s: float
    worst_s: float

    @property
    def period_s(self) -> float:
        assert self.message.period_ms is not None
        return self.message.period_ms / 1000.0

    @property
    def best_pct(self) -> float:
        return 100.0 * self.best_s / self.period_s

    @property
    def worst_pct(self) -> float:
        return 100.0 * self.worst_s / self.period_s


@dataclass(frozen=True)
class LoadReport:
    timing: BusTiming
    stuffing: Stuffing
    warn_pct: float
    rows: tuple[MessageLoad, ...]

    @property
    def best_pct(self) -> float:
        return sum(row.best_pct for row in self.rows)

    @property
    def worst_pct(self) -> float:
        return sum(row.worst_pct for row in self.rows)

    @property
    def frames_per_s(self) -> float:
        return sum(1.0 / row.period_s for row in self.rows)

    @property
    def bits_per_s(self) -> float:
        return sum(row.worst.total / row.period_s for row in self.rows)

    @property
    def status(self) -> Status:
        return Status.of(self.worst_pct, self.warn_pct)

    @property
    def headroom_pct(self) -> float:
        """Load that can still be added before the warning threshold."""
        return self.warn_pct - self.worst_pct

    def by_sender(self) -> list[tuple[str, float, int]]:
        load: dict[str, float] = defaultdict(float)
        count: dict[str, int] = defaultdict(int)
        for row in self.rows:
            load[row.message.sender] += row.worst_pct
            count[row.message.sender] += 1
        return sorted(((s, load[s], count[s]) for s in load), key=lambda item: -item[1])


def analyze(
    messages: Iterable[Message],
    timing: BusTiming,
    stuffing: Stuffing = Stuffing.WORST,
    warn_pct: float = DEFAULT_WARN_PCT,
) -> LoadReport:
    rows = []
    for message in messages:
        if message.period_ms is None:
            continue
        best = frame_bits(message.spec, Stuffing.NONE)
        worst = frame_bits(message.spec, stuffing, timing)
        rows.append(MessageLoad(message, best, worst, best.seconds(timing), worst.seconds(timing)))
    rows.sort(key=lambda row: row.message.arbitration_key)
    return LoadReport(timing, stuffing, warn_pct, tuple(rows))


def sweep(
    messages: Sequence[Message],
    nominal_rates: Sequence[int] = STANDARD_NOMINAL_RATES,
    data_rates: Sequence[int | None] = (None,),
    stuffing: Stuffing = Stuffing.WORST,
    warn_pct: float = DEFAULT_WARN_PCT,
) -> list[LoadReport]:
    """One report per nominal x data bit rate; data rates below the nominal are skipped."""
    reports = []
    for nominal in nominal_rates:
        for data in data_rates:
            if data is not None and data < nominal:
                continue
            reports.append(analyze(messages, BusTiming(nominal, data), stuffing, warn_pct))
    return reports


def slowest_passing(reports: Sequence[LoadReport]) -> LoadReport | None:
    """Lowest bit rate that keeps the worst-case load under the warning threshold."""
    passing = [r for r in reports if r.status is Status.OK]
    return min(passing, key=lambda r: (r.timing.nominal, r.timing.data_rate), default=None)
