"""Bus bit rates: nominal (arbitration) phase and optional CAN FD data phase."""

from __future__ import annotations

import re
from dataclasses import dataclass

STANDARD_NOMINAL_RATES = (125_000, 250_000, 500_000, 1_000_000)

_RATE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kKmM]?)(?:bit/s|bps|b)?\s*$")


def parse_bitrate(text: str | int) -> int:
    """Parse ``500000``, ``500k``, ``2M`` or ``2.5M`` into bit/s."""
    if isinstance(text, int):
        value = text
    else:
        match = _RATE.match(text)
        if not match:
            raise ValueError(f"not a bit rate: {text!r} (examples: 500k, 2M, 500000)")
        number, unit = match.groups()
        factor = {"": 1, "k": 1_000, "m": 1_000_000}[unit.lower()]
        value = round(float(number) * factor)
    if value <= 0:
        raise ValueError(f"bit rate must be positive, got {text!r}")
    return value


def format_bitrate(bps: int) -> str:
    for factor, unit in ((1_000_000, "M"), (1_000, "k")):
        if bps % factor == 0 or (bps >= factor and bps * 10 % factor == 0):
            return f"{bps / factor:g}{unit}"
    return str(bps)


@dataclass(frozen=True)
class BusTiming:
    """Nominal bit rate plus the data-phase bit rate used by CAN FD frames with BRS set.

    ``data=None`` describes a bus without bit rate switching: every bit of every frame,
    including FD frames that request BRS, is sent at the nominal rate.
    """

    nominal: int
    data: int | None = None

    def __post_init__(self) -> None:
        if self.nominal <= 0:
            raise ValueError("nominal bit rate must be positive")
        if self.data is not None and self.data < self.nominal:
            raise ValueError(
                f"data bit rate {format_bitrate(self.data)} is below the nominal "
                f"bit rate {format_bitrate(self.nominal)}"
            )

    @classmethod
    def parse(cls, nominal: str | int, data: str | int | None = None) -> BusTiming:
        return cls(parse_bitrate(nominal), None if data in (None, "") else parse_bitrate(data))

    @property
    def switches(self) -> bool:
        return self.data is not None and self.data != self.nominal

    @property
    def data_rate(self) -> int:
        return self.data if self.data is not None else self.nominal

    def seconds(self, nominal_bits: int, data_bits: int) -> float:
        return nominal_bits / self.nominal + data_bits / self.data_rate

    @property
    def label(self) -> str:
        if self.switches:
            assert self.data is not None
            return f"{format_bitrate(self.nominal)}/{format_bitrate(self.data)}"
        return format_bitrate(self.nominal)
