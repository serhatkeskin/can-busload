"""Message set of one bus from a DBC file, with the period each message is analysed at.

Period rules, in Vector attribute terms:

* ``GenMsgCycleTime`` > 0 makes a message cyclic.
* Send types containing ``IfActive`` add ``GenMsgCycleTimeFast`` (the rate while active).
* Send types containing ``Spontan``/``Event``/``OnChange`` add ``GenMsgDelayTime``, the
  minimum gap between two event-driven sends, as a sporadic minimum inter-arrival time.
* The shortest of these is the worst-case period. A message with none of them (diagnostic
  requests, NM wake-ups without a cycle) has no bounded rate and is reported, not counted.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import cantools
from cantools.database.can import Database as CanDatabase
from cantools.database.can import Message as CanMessage
from cantools.database.errors import ParseError, UnsupportedDatabaseFormatError

from .frame import CLASSICAL_MAX_LENGTH, FrameSpec, fd_length

INDEPENDENT_SIGNALS_ID = 0xC000_0000  # Vector's VECTOR__INDEPENDENT_SIG_MSG pseudo message
EVENT_KEYWORDS = ("spontan", "event", "onchange", "onwrite")
DATA_BITRATE_ATTRIBUTES = ("BaudRateCANFD", "BaudrateCANFD", "DataBaudrate")


class NetworkError(ValueError):
    pass


@dataclass(frozen=True)
class Message:
    name: str
    spec: FrameSpec
    period_ms: float | None
    period_source: str
    senders: tuple[str, ...] = ()
    send_type: str | None = None
    declared_length: int | None = None

    @property
    def id_label(self) -> str:
        return f"0x{self.spec.can_id:08X}x" if self.spec.extended else f"0x{self.spec.can_id:03X}"

    @property
    def sender(self) -> str:
        return ",".join(self.senders) or "-"

    @property
    def arbitration_key(self) -> tuple[int, int, int]:
        """Sort key in arbitration order: lower wins.

        A base frame beats an extended frame with the same 11 most significant ID bits,
        because its RTR/RRS bit is dominant where the extended frame sends SRR recessive.
        """
        spec = self.spec
        if spec.extended:
            return spec.can_id >> 18, 1, spec.can_id & 0x3FFFF
        return spec.can_id, 0, 0


@dataclass
class Network:
    name: str
    messages: list[Message]
    unbounded: list[Message] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    nominal_bitrate: int | None = None
    data_bitrate: int | None = None

    @property
    def has_fd(self) -> bool:
        return any(m.spec.fd for m in self.messages)


def _attribute(message: CanMessage, database: CanDatabase, name: str) -> Any:
    """Attribute value with the DBC default applied and enum indices resolved."""
    definitions = database.dbc.attribute_definitions if database.dbc else {}
    definition = definitions.get(name)
    attributes = message.dbc.attributes if message.dbc else {}
    value: Any
    if name in attributes:
        value = attributes[name].value
    elif definition is not None:
        value = definition.default_value
    else:
        return None
    choices = getattr(definition, "choices", None)
    if choices and isinstance(value, int) and 0 <= value < len(choices):
        return choices[value]
    return value


def _positive(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def resolve_period(
    cycle_ms: float | None, send_type: str | None, fast_ms: float | None, delay_ms: float | None
) -> tuple[float | None, str, str | None]:
    """(worst-case period, where it came from, note) for one message."""
    kind = (send_type or "").replace(" ", "").replace("_", "").lower()
    event = any(word in kind for word in EVENT_KEYWORDS)
    candidates: list[tuple[float, str]] = []
    if cycle_ms:
        candidates.append((cycle_ms, "GenMsgCycleTime"))
    if "ifactive" in kind and fast_ms:
        candidates.append((fast_ms, "GenMsgCycleTimeFast"))
    if event and delay_ms:
        candidates.append((delay_ms, "GenMsgDelayTime"))
    note = None
    if event and not delay_ms and candidates:
        note = "event-driven sends have no GenMsgDelayTime; only the cyclic part is counted"
    if not candidates:
        return None, "no cycle time or minimum send gap", None
    period, source = min(candidates)
    return period, source, note


def _resolve_overrides(
    messages: Iterable[Message], overrides: Mapping[str | int, float]
) -> tuple[list[Message], list[str]]:
    pending = dict(overrides)
    out: list[Message] = []
    for message in messages:
        for key in (message.name, message.spec.can_id):
            if key in pending:
                message = replace(message, period_ms=pending.pop(key), period_source="override")
                break
        out.append(message)
    return out, sorted(f"0x{k:X}" if isinstance(k, int) else k for k in pending)


def load_dbc(path: str | Path, overrides: Mapping[str | int, float] | None = None) -> Network:
    path = Path(path)
    try:
        database = cantools.database.load_file(str(path), database_format="dbc", strict=False)
    except (OSError, UnsupportedDatabaseFormatError, ParseError) as error:
        raise NetworkError(f"{path}: {error}") from error
    assert isinstance(database, CanDatabase)
    notes: list[str] = []
    messages: list[Message] = []
    for raw in sorted(database.messages, key=lambda m: m.frame_id):
        if raw.frame_id == INDEPENDENT_SIGNALS_ID or raw.name == "VECTOR__INDEPENDENT_SIG_MSG":
            continue
        length = raw.length
        if raw.is_fd:
            length = fd_length(raw.length)
            if length != raw.length:
                notes.append(f"{raw.name}: {raw.length} bytes padded to {length}, the next CAN FD length")
        elif raw.length > CLASSICAL_MAX_LENGTH:
            raise NetworkError(
                f"{raw.name}: {raw.length} bytes in a Classical CAN frame; mark it as CAN FD "
                "(VFrameFormat) or fix the length"
            )
        brs_value = _attribute(raw, database, "CANFD_BRS")
        brs = raw.is_fd and str(brs_value if brs_value is not None else "1") == "1"
        spec = FrameSpec(raw.frame_id, raw.is_extended_frame, raw.is_fd, brs, length)
        period, source, note = resolve_period(
            _positive(raw.cycle_time),
            raw.send_type,
            _positive(_attribute(raw, database, "GenMsgCycleTimeFast")),
            _positive(_attribute(raw, database, "GenMsgDelayTime")),
        )
        if note:
            notes.append(f"{raw.name}: {note}")
        if period is not None and source != "GenMsgCycleTime":
            notes.append(f"{raw.name}: analysed at {period:g} ms from {source} (send type {raw.send_type})")
        messages.append(Message(raw.name, spec, period, source, tuple(raw.senders or ()), raw.send_type, raw.length))
    if overrides:
        messages, unknown = _resolve_overrides(messages, overrides)
        if unknown:
            raise NetworkError(f"period override for unknown message(s): {', '.join(unknown)}")
    by_id: dict[tuple[int, bool], list[str]] = defaultdict(list)
    for message in messages:
        by_id[(message.spec.can_id, message.spec.extended)].append(message.name)
    for (can_id, extended), names in sorted(by_id.items()):
        if len(names) > 1:
            label = f"0x{can_id:08X}x" if extended else f"0x{can_id:03X}"
            notes.append(f"duplicate ID {label} ({', '.join(names)}): arbitration collision on a shared bus")
    bounded = [m for m in messages if m.period_ms is not None]
    unbounded = [m for m in messages if m.period_ms is None]
    for message in unbounded:
        notes.append(f"{message.name}: not counted, {message.period_source}")
    bus = database.dbc.attributes if database.dbc else {}
    nominal = _positive(bus["Baudrate"].value) if "Baudrate" in bus else None
    data = next((_positive(bus[a].value) for a in DATA_BITRATE_ATTRIBUTES if a in bus), None)
    return Network(
        name=path.stem,
        messages=bounded,
        unbounded=unbounded,
        notes=notes,
        nominal_bitrate=int(nominal) if nominal else None,
        data_bitrate=int(data) if data else None,
    )


def parse_overrides(items: Iterable[str]) -> dict[str | int, float]:
    """``NAME=ms`` or ``0x123=ms`` pairs from the command line."""
    out: dict[str | int, float] = {}
    for item in items:
        key, sep, value = (part.strip() for part in item.partition("="))
        period = _positive(value)
        if not sep or not key or period is None:
            raise NetworkError(f"period override must look like NAME=20 or 0x123=20, got {item!r}")
        try:
            out[int(key, 16) if key.lower().startswith("0x") else key] = period
        except ValueError:
            raise NetworkError(f"not a hexadecimal ID: {key!r}") from None
    return out
