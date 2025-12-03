r"""Bit layout and length of Classical CAN and CAN FD data frames (ISO 11898-1:2015).

A frame is split into the part that is subject to dynamic bit stuffing and a fixed-form
tail. Each bit is assigned to the phase whose bit rate it is sent at:

    Classical CAN   SOF ID RTR IDE r0 DLC DATA CRC15 | CRCdel ACK ACKdel EOF IFS
                    \------------- stuffed --------/   \------ 13 bits -------/

    CAN FD          SOF ID RRS IDE FDF res BRS | ESI DLC DATA | SBC CRC FSB | CRCdel ... IFS
                    \-- nominal ------------/   \-- data phase (BRS = 1) ------/  \-- nominal -/
                    \------------ dynamically stuffed -------/  fixed stuffing

Simplifications, both conservative: the bit rate switches at the sample point inside BRS
and inside the CRC delimiter; both bits are counted at the (slower) nominal rate. The
3-bit intermission is part of every frame because no other frame can start during it.

Three stuffing models are offered:

* ``NONE``      no stuff bits: shortest possible frame for the given ID and length.
* ``WORST``     ID-agnostic bound. Classical CAN uses Davis et al. (2007),
                floor((n - 1) / 4) for n stuffed bits. In CAN FD the dynamic stuff bit
                that would follow the last data bit is replaced by the fixed stuff bit
                in front of the stuff count, so the bound is floor((n - 2) / 4).
* ``WORST_ID``  Maximum over every payload for the actual ID, DLC and fixed control bits,
                found by dynamic programming. It is never above ``WORST``. For CAN FD it
                is attained by a real payload; for Classical CAN the 15 CRC bits are
                treated as free, so it stays an upper bound.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

from .timing import BusTiming

CLASSICAL_MAX_LENGTH = 8
FD_LENGTHS = (0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64)
TAIL_BITS = 13  # CRC delimiter, ACK slot, ACK delimiter, 7 EOF, 3 intermission
STANDARD_ID_MAX = 0x7FF
EXTENDED_ID_MAX = 0x1FFF_FFFF


class Stuffing(Enum):
    NONE = "none"
    WORST = "worst"
    WORST_ID = "worst-id"


def fd_length(declared: int) -> int:
    """Smallest valid CAN FD payload length that holds ``declared`` bytes."""
    for length in FD_LENGTHS:
        if length >= declared:
            return length
    raise ValueError(f"{declared} bytes exceed the 64-byte CAN FD maximum")


def dlc_for(length: int, fd: bool) -> int:
    if not fd:
        if not 0 <= length <= CLASSICAL_MAX_LENGTH:
            raise ValueError(f"Classical CAN carries 0..8 bytes, not {length}")
        return length
    try:
        return FD_LENGTHS.index(length)
    except ValueError:
        raise ValueError(f"{length} is not a CAN FD length {FD_LENGTHS}") from None


def length_for_dlc(dlc: int, fd: bool) -> int:
    if not 0 <= dlc <= 15:
        raise ValueError(f"DLC must be 0..15, got {dlc}")
    return FD_LENGTHS[dlc] if fd else min(dlc, CLASSICAL_MAX_LENGTH)


@dataclass(frozen=True)
class FrameSpec:
    """Everything that fixes a data frame's length except the payload content."""

    can_id: int
    extended: bool = False
    fd: bool = False
    brs: bool = False
    length: int = 8

    def __post_init__(self) -> None:
        limit = EXTENDED_ID_MAX if self.extended else STANDARD_ID_MAX
        if not 0 <= self.can_id <= limit:
            kind = "29-bit" if self.extended else "11-bit"
            raise ValueError(f"ID 0x{self.can_id:X} does not fit a {kind} identifier")
        if self.brs and not self.fd:
            raise ValueError("BRS exists only in CAN FD frames")
        dlc_for(self.length, self.fd)

    @property
    def dlc(self) -> int:
        return dlc_for(self.length, self.fd)

    @property
    def crc_bits(self) -> int:
        if not self.fd:
            return 15
        return 17 if self.length <= 16 else 21

    @property
    def label(self) -> str:
        if not self.fd:
            return "CAN"
        return "FD" if self.brs else "FD-noBRS"


@dataclass(frozen=True)
class FrameBits:
    """Bits on the wire, split by the bit rate they are sent at."""

    nominal: int
    data: int
    stuff: int

    @property
    def total(self) -> int:
        return self.nominal + self.data

    def seconds(self, timing: BusTiming) -> float:
        return timing.seconds(self.nominal, self.data)


@dataclass(frozen=True)
class StuffRegion:
    """The dynamically stuffed part of a frame.

    ``bits`` holds fixed values (0 dominant, 1 recessive) or ``None`` where the value is
    not known in advance (payload, CRC, ESI). Bits with index below ``switch`` are sent
    at the nominal rate, the rest at the data rate.
    """

    bits: tuple[int | None, ...]
    switch: int
    stuff_after_last: bool


def _field(value: int, width: int) -> list[int | None]:
    return [(value >> shift) & 1 for shift in range(width - 1, -1, -1)]


def header(
    spec: FrameSpec, esi: int | None = None, dlc: int | None = None, remote: bool = False
) -> list[int | None]:
    """SOF up to and including the DLC field, in transmission order."""
    code = spec.dlc if dlc is None else dlc
    bits: list[int | None] = [0]  # SOF
    if spec.extended:
        bits += [*_field(spec.can_id >> 18, 11), 1, 1]  # base ID, SRR, IDE
        bits += _field(spec.can_id & 0x3FFFF, 18)
    else:
        bits += _field(spec.can_id, 11)
    if spec.fd:
        bits += [0] if spec.extended else [0, 0]  # RRS (+ IDE for base format)
        bits += [1, 0, int(spec.brs), esi]  # FDF, res, BRS, ESI
    else:
        bits += [int(remote), 0, 0]  # RTR, IDE, r0 (base) or RTR, r1, r0 (extended)
    return bits + _field(code, 4)


def stuff_region(spec: FrameSpec) -> StuffRegion:
    head = header(spec)
    payload: list[int | None] = [None] * (8 * spec.length)
    if spec.fd:
        switch = len(head) - 5 if spec.brs else len(head) + len(payload)  # ESI starts the data phase
        return StuffRegion(tuple(head + payload), switch, stuff_after_last=False)
    crc: list[int | None] = [None] * 15
    bits = head + payload + crc
    return StuffRegion(tuple(bits), len(bits), stuff_after_last=True)


def fixed_tail(spec: FrameSpec) -> tuple[int, int]:
    """(nominal, data) bits after the stuffed region, fixed stuff bits included."""
    if not spec.fd:
        return TAIL_BITS, 0
    fixed_stuff = 6 if spec.crc_bits == 17 else 7
    crc_field = 4 + spec.crc_bits + fixed_stuff  # stuff count, CRC, fixed stuff bits
    return (TAIL_BITS, crc_field) if spec.brs else (TAIL_BITS + crc_field, 0)


def compose(spec: FrameSpec, nominal_stuff: int, data_stuff: int) -> FrameBits:
    region = stuff_region(spec)
    tail_nominal, tail_data = fixed_tail(spec)
    nominal = region.switch + nominal_stuff + tail_nominal
    data = len(region.bits) - region.switch + data_stuff + tail_data
    return FrameBits(nominal, data, nominal_stuff + data_stuff)


def _formula_stuff(region: StuffRegion) -> tuple[int, int]:
    # Densest pattern: a stuff bit after bit 5, then after every 4th bit. A stuff bit is
    # sent at the rate of the bit that follows it.
    n = len(region.bits)
    total = (n - 1) // 4 if region.stuff_after_last else (n - 2) // 4
    if region.switch >= n:
        return total, 0
    nominal = max(0, (region.switch - 2) // 4)
    return nominal, total - nominal


def max_stuffing(
    region: StuffRegion, nominal_weight: int = 1, data_weight: int = 1
) -> tuple[int, int, list[int]]:
    """Payload-maximised stuff bits for a partly fixed bit sequence.

    Maximises ``nominal_weight * nominal_stuff + data_weight * data_stuff``; with weights
    proportional to bit times that is the longest frame in seconds. Returns the
    nominal and data-phase stuff counts and one bit assignment that reaches them.
    """
    bits = region.bits
    n = len(bits)
    # state (last bit, run length) -> (score, nominal stuff, data stuff)
    states: dict[tuple[int, int], tuple[int, int, int]] = {(-1, 0): (0, 0, 0)}
    trace: list[dict[tuple[int, int], tuple[tuple[int, int], int]]] = []
    for index, fixed in enumerate(bits):
        nxt: dict[tuple[int, int], tuple[int, int, int]] = {}
        back: dict[tuple[int, int], tuple[tuple[int, int], int]] = {}
        stuffed_phase_nominal = index + 1 < region.switch or region.switch >= n
        may_stuff = index + 1 < n or region.stuff_after_last
        for (last, run), (score, nom, dat) in states.items():
            for bit in (0, 1) if fixed is None else (fixed,):
                count = run + 1 if bit == last else 1
                state, gained = (bit, count), (score, nom, dat)
                if count == 5 and may_stuff:
                    state = (1 - bit, 1)
                    if stuffed_phase_nominal:
                        gained = (score + nominal_weight, nom + 1, dat)
                    else:
                        gained = (score + data_weight, nom, dat + 1)
                elif count == 5:
                    state = (1 - bit, 1)  # fixed stuff bit follows; length unchanged
                best = nxt.get(state)
                if best is None or gained > best:
                    nxt[state] = gained
                    back[state] = ((last, run), bit)
        states = nxt
        trace.append(back)
    end = max(states, key=lambda s: states[s])
    _, nominal, data = states[end]
    assignment: list[int] = []
    for back in reversed(trace):
        end, bit = back[end]
        assignment.append(bit)
    assignment.reverse()
    return nominal, data, assignment


def frame_bits(
    spec: FrameSpec, stuffing: Stuffing = Stuffing.WORST, timing: BusTiming | None = None
) -> FrameBits:
    """Bits a data frame occupies on the bus under the chosen stuffing model.

    ``timing`` is only used by ``WORST_ID`` on FD frames with BRS, to maximise the
    frame's duration rather than its bit count.
    """
    if stuffing is Stuffing.NONE:
        return compose(spec, 0, 0)
    region = stuff_region(spec)
    if stuffing is Stuffing.WORST:
        return compose(spec, *_formula_stuff(region))
    nominal_weight, data_weight = 1, 1
    if timing is not None and spec.brs and timing.switches:
        nominal_weight, data_weight = timing.data_rate, timing.nominal
    nominal, data, _ = max_stuffing(region, nominal_weight, data_weight)
    return compose(spec, nominal, data)


def worst_payload(spec: FrameSpec, timing: BusTiming | None = None) -> tuple[bytes, int]:
    """Payload and ESI value whose frame reaches the ``WORST_ID`` stuffing.

    Exact for CAN FD. The worst case may need ESI = 1, i.e. an error-passive sender.
    """
    region = stuff_region(spec)
    nominal_weight, data_weight = 1, 1
    if timing is not None and spec.brs and timing.switches:
        nominal_weight, data_weight = timing.data_rate, timing.nominal
    _, _, assignment = max_stuffing(region, nominal_weight, data_weight)
    head = len(header(spec))
    esi = assignment[head - 5] if spec.fd else 0
    return bits_to_bytes(assignment[head : head + 8 * spec.length]), esi


def bits_to_bytes(bits: Sequence[int]) -> bytes:
    out = bytearray()
    for at in range(0, len(bits), 8):
        value = 0
        for bit in bits[at : at + 8]:
            value = value << 1 | bit
        out.append(value)
    return bytes(out)


def bytes_to_bits(data: bytes) -> list[int]:
    return [(byte >> shift) & 1 for byte in data for shift in range(7, -1, -1)]
