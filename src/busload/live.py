"""Generate a DBC's cyclic traffic on a python-can bus and record it from a second handle.

A single monotonic clock drives both backends. Scheduling each release from the
original epoch keeps late wakeups from shifting all subsequent releases. The
receiving handle timestamps frames independently of the transmission schedule.
"""

from __future__ import annotations

import heapq
import math
import random
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import can

from .dbc import Message
from .measure import Observed
from .simulate import Payload, payloads
from .timing import BusTiming


def open_bus(interface: str, channel: str, fd: bool) -> can.BusABC:
    options: dict[str, Any] = {"interface": interface, "channel": channel}
    if interface == "virtual":
        options["protocol"] = can.CanProtocol.CAN_FD if fd else can.CanProtocol.CAN_20
    elif interface == "socketcan":
        options["fd"] = fd
    return can.Bus(**options)


def frame_for(message: Message, data: bytes, esi: int) -> can.Message:
    spec = message.spec
    return can.Message(
        arbitration_id=spec.can_id,
        is_extended_id=spec.extended,
        is_fd=spec.fd,
        bitrate_switch=spec.brs,
        error_state_indicator=bool(esi) and spec.fd,
        data=data,
    )


def _transmit(tx: can.BusABC, frames: Sequence[tuple[int, can.Message]], duration_s: float) -> None:
    """Replay periodic frames against absolute deadlines, with a bounded catch-up queue."""
    start = time.monotonic_ns()
    end = start + round(duration_s * 1e9)
    queue = [(start, index) for index in range(len(frames))]
    while queue:
        due, index = heapq.heappop(queue)
        now = time.monotonic_ns()
        if now < due:
            time.sleep((due - now) / 1e9)
            now = time.monotonic_ns()
        if now >= end:
            break
        period, frame = frames[index]
        tx.send(frame)
        # Preserve brief scheduling delays in the capture. After a long stall,
        # retain at most four further releases per ID within a 50 ms horizon.
        missed = (now - due) // period
        retained = min(missed, 4, 50_000_000 // period)
        next_due = due + (1 + missed - retained) * period
        if next_due < end:
            heapq.heappush(queue, (next_due, index))


def run(
    messages: Sequence[Message],
    timing: BusTiming,
    *,
    interface: str = "virtual",
    channel: str = "busload",
    duration_s: float = 5.0,
    payload: Payload = Payload.RANDOM,
    seed: int = 1,
    log: str | Path | None = None,
) -> list[Observed]:
    """Send every bounded message at its period for ``duration_s`` and return what was received."""
    if not payload.concrete:
        raise ValueError("live traffic needs concrete payloads (random, zeros or adversarial)")
    if not math.isfinite(duration_s) or duration_s <= 0:
        raise ValueError("duration must be finite and positive")
    rng = random.Random(seed)
    frames = []
    for message in messages:
        if message.period_ms is None:
            continue
        period_ns = round(message.period_ms * 1e6)
        if period_ns < 1:
            raise ValueError(f"{message.name}: period must be at least one nanosecond")
        data, esi = payloads(message, payload, rng, timing)[0]
        frames.append((period_ns, frame_for(message, data, esi)))
    if not frames:
        raise ValueError("no messages with a bounded period")
    fd = any(frame.is_fd for _, frame in frames)
    received: list[can.Message] = []
    stop = threading.Event()
    with open_bus(interface, channel, fd) as rx, open_bus(interface, channel, fd) as tx:

        def record() -> None:
            while not stop.is_set():
                frame = rx.recv(timeout=0.05)
                if frame is not None:
                    received.append(frame)

        reader = threading.Thread(target=record, name="busload-recorder", daemon=True)
        reader.start()
        try:
            _transmit(tx, frames, duration_s)
        finally:
            time.sleep(0.1)
            stop.set()
            reader.join(timeout=2.0)
    if log is not None:
        write_log(received, log, channel)
    return [Observed.from_message(m) for m in received]


def write_log(frames: Sequence[can.Message], path: str | Path, channel: str) -> None:
    """candump -L format, readable by can-utils, python-can and busload-monitor."""
    with can.CanutilsLogWriter(str(path), channel=channel) as writer:
        for frame in frames:
            writer.on_message_received(frame)
