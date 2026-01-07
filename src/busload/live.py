"""Generate a DBC's cyclic traffic on a python-can bus and record it from a second handle.

With ``interface="socketcan"`` the periodic frames come from the kernel broadcast
manager (CAN_BCM), the same mechanism a Linux ECU or test bench uses, and the
recording socket sees them with kernel receive timestamps. ``interface="virtual"``
runs in-process on any OS with python-can's thread-based cyclic tasks.
"""

from __future__ import annotations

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
    bounded = [m for m in messages if m.period_ms]
    fd = any(m.spec.fd for m in bounded)
    rng = random.Random(seed)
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
        tasks = []
        try:
            for message in bounded:
                data, esi = payloads(message, payload, rng, timing)[0]
                assert message.period_ms is not None
                tasks.append(tx.send_periodic(frame_for(message, data, esi), message.period_ms / 1000.0))
            time.sleep(duration_s)
        finally:
            for task in tasks:
                task.stop()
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
