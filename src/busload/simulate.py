"""Discrete-event simulation of one CAN bus.

Each message has one transmit mailbox. A release while the previous instance is still
waiting overwrites it (counted as ``overwritten``), as a CAN controller with a single
buffer per message does. Whenever the bus is idle the pending frame with the lowest
arbitration key wins and is sent without preemption; its duration includes the
3-bit intermission, so the next arbitration starts right after it.

The analytical load is an average. The simulation adds what an average hides: the
load inside short windows, which depends on release offsets, and what happens to low
priority traffic once the bus saturates.
"""

from __future__ import annotations

import heapq
import math
import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum

from .bitstream import exact_bits
from .dbc import Message
from .frame import Stuffing, frame_bits, worst_payload
from .timing import BusTiming

PAYLOAD_POOL = 64
BINS_PER_WINDOW = 10  # the sliding window moves in steps of a tenth of its width


class Payload(Enum):
    RANDOM = "random"  # uniform random bytes per instance
    ZEROS = "zeros"
    ADVERSARIAL = "adversarial"  # payload (and ESI) that maximises stuffing for the ID
    BOUND = "bound"  # no payload: every frame lasts the ID-agnostic worst case

    @property
    def concrete(self) -> bool:
        return self is not Payload.BOUND


class Offsets(Enum):
    ZERO = "zero"  # synchronous release, the critical instant
    RANDOM = "random"  # independent ECUs that start at arbitrary times
    SPREAD = "spread"  # greedy least-loaded-slot assignment


def payloads(message: Message, model: Payload, rng: random.Random, timing: BusTiming) -> list[tuple[bytes, int]]:
    """(payload, ESI) candidates a sender cycles through under ``model``."""
    length = message.spec.length
    if model is Payload.RANDOM:
        return [(rng.randbytes(length), 0) for _ in range(PAYLOAD_POOL)]
    if model is Payload.ZEROS:
        return [(bytes(length), 0)]
    if model is Payload.ADVERSARIAL:
        return [worst_payload(message.spec, timing)]
    raise ValueError(f"{model.value} has no concrete payload")


def frame_durations(message: Message, model: Payload, rng: random.Random, timing: BusTiming) -> list[float]:
    if model is Payload.BOUND:
        return [frame_bits(message.spec, Stuffing.WORST).seconds(timing)]
    return [
        exact_bits(message.spec, data, esi=esi).seconds(timing) for data, esi in payloads(message, model, rng, timing)
    ]


def spread_offsets(
    periods_s: Sequence[float],
    durations_s: Sequence[float],
    window_s: float = 0.010,
    grid_s: float = 0.0005,
    horizon_s: float = 10.0,
) -> list[float]:
    """Greedy release offsets that keep the busiest window low.

    Messages are placed shortest period first. Each takes the offset whose releases see
    the least load in the surrounding ``window_s`` over the hyperperiod (capped at
    ``horizon_s``); ties go to the emptier slot. This follows the idea of the
    least-loaded heuristic in Grenier, Havet and Navet, "Pushing the limits of CAN"
    (ERTS 2008).
    """
    slots_per = [max(1, round(p / grid_s)) for p in periods_s]
    horizon = 1
    for slots in slots_per:
        horizon = math.lcm(horizon, slots)
        if horizon * grid_s > horizon_s:
            horizon = round(horizon_s / grid_s)
            break
    half = max(0, round(window_s / grid_s) // 2)
    load = [0.0] * horizon
    offsets = [0.0] * len(periods_s)
    order = sorted(range(len(periods_s)), key=lambda i: (periods_s[i], -durations_s[i]))
    for i in order:
        # load in the window centred on every slot, circular over the horizon
        span = min(2 * half + 1, horizon)
        around: list[float] = [sum(load[(j - half) % horizon] for j in range(span))]
        for s in range(1, horizon):
            around.append(around[-1] - load[(s - half - 1) % horizon] + load[(s - half + span - 1) % horizon])
        period = slots_per[i]
        hits = range(0, horizon, period)
        best = min(
            range(period),
            key=lambda o: (
                max(around[(o + k) % horizon] for k in hits),
                max(load[(o + k) % horizon] for k in hits),
            ),
        )
        for k in hits:
            load[(best + k) % horizon] += durations_s[i]
        offsets[i] = best * grid_s
    return offsets


@dataclass
class MessageStats:
    message: Message
    offset_s: float
    released: int = 0
    sent: int = 0
    overwritten: int = 0
    max_latency_s: float = 0.0
    total_latency_s: float = 0.0

    @property
    def mean_latency_s(self) -> float:
        return self.total_latency_s / self.sent if self.sent else 0.0


@dataclass(frozen=True)
class SimConfig:
    duration_s: float = 10.0
    window_ms: float = 10.0
    payload: Payload = Payload.RANDOM
    offsets: Offsets = Offsets.ZERO
    jitter_ms: float = 0.0
    seed: int = 1


@dataclass
class SimResult:
    timing: BusTiming
    config: SimConfig
    busy_s: float
    bins_s: list[float]  # busy time per window/10 bin
    stats: list[MessageStats] = field(default_factory=list)
    backlog: int = 0

    @property
    def load_pct(self) -> float:
        return 100.0 * self.busy_s / self.config.duration_s

    @property
    def window_s(self) -> float:
        return self.config.window_ms / 1000.0

    def sliding_pct(self) -> list[float]:
        """Load of every full window, advanced in steps of a tenth of the window."""
        n = BINS_PER_WINDOW
        if len(self.bins_s) < n:
            return [100.0 * sum(self.bins_s) / self.config.duration_s]
        total = sum(self.bins_s[:n])
        out = [total]
        for i in range(n, len(self.bins_s)):
            total += self.bins_s[i] - self.bins_s[i - n]
            out.append(total)
        return [100.0 * value / self.window_s for value in out]

    def tumbling_pct(self) -> list[float]:
        n = BINS_PER_WINDOW
        return [100.0 * sum(self.bins_s[i : i + n]) / self.window_s for i in range(0, len(self.bins_s) - n + 1, n)]

    @property
    def peak_window_pct(self) -> float:
        return max(self.sliding_pct(), default=0.0)

    @property
    def overwritten(self) -> int:
        return sum(s.overwritten for s in self.stats)


def simulate(messages: Sequence[Message], timing: BusTiming, config: SimConfig = SimConfig()) -> SimResult:
    bounded = [m for m in messages if m.period_ms]
    if not all(math.isfinite(v) and v > 0 for v in (config.duration_s, config.window_ms)):
        raise ValueError("duration and window must be positive")
    jitter = config.jitter_ms / 1000.0
    if not math.isfinite(jitter) or jitter < 0:
        raise ValueError("release jitter must be finite and nonnegative")
    if bounded and jitter >= min(m.period_ms or 0.0 for m in bounded) / 1000.0:
        raise ValueError("release jitter must stay below the shortest period")
    rng = random.Random(config.seed)
    periods = [(m.period_ms or 0.0) / 1000.0 for m in bounded]
    durations = [frame_durations(m, config.payload, rng, timing) for m in bounded]
    if config.offsets is Offsets.SPREAD:
        offsets = spread_offsets(periods, [max(d) for d in durations], config.window_ms / 1000.0)
    elif config.offsets is Offsets.RANDOM:
        offsets = [rng.uniform(0.0, p) for p in periods]
    else:
        offsets = [0.0] * len(bounded)
    stats = [MessageStats(m, o) for m, o in zip(bounded, offsets, strict=True)]
    keys = [m.arbitration_key for m in bounded]
    intermission = 3 / timing.nominal

    end = config.duration_s
    width = config.window_ms / 1000.0 / BINS_PER_WINDOW
    windows = [0.0] * max(1, math.ceil(end / width - 1e-9))
    busy = 0.0

    def occupy(start: float, stop: float) -> None:
        nonlocal busy
        stop = min(stop, end)
        busy += max(0.0, stop - start)
        index = int(start / width)
        while start < stop and index < len(windows):
            edge = min(stop, (index + 1) * width)
            windows[index] += edge - start
            start, index = edge, index + 1

    releases: list[tuple[float, int, int]] = []
    for i, offset in enumerate(offsets):
        heapq.heappush(releases, (offset + rng.uniform(0.0, jitter), 0, i))
    pending: dict[int, float] = {}
    now = 0.0
    while True:
        # Count releases during the last transmission, even when it crosses the horizon.
        while releases and releases[0][0] <= now and releases[0][0] < end:
            released_at, k, i = heapq.heappop(releases)
            stats[i].released += 1
            if i in pending:
                stats[i].overwritten += 1
            pending[i] = released_at
            nxt = offsets[i] + (k + 1) * periods[i] + rng.uniform(0.0, jitter)
            if nxt < end:
                heapq.heappush(releases, (nxt, k + 1, i))
        if now >= end:
            break
        if not pending:
            if not releases:
                break
            now = releases[0][0]
            continue
        winner = min(pending, key=keys.__getitem__)
        released_at = pending.pop(winner)
        choices = durations[winner]
        duration = choices[0] if len(choices) == 1 else rng.choice(choices)
        occupy(now, now + duration)
        latency = now + duration - intermission - released_at
        record = stats[winner]
        record.sent += 1
        record.total_latency_s += latency
        record.max_latency_s = max(record.max_latency_s, latency)
        now += duration
    return SimResult(timing, config, busy, windows, stats, backlog=len(pending))
