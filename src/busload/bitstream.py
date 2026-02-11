"""Exact bit stuffing for a concrete frame, CRC-15 included.

The CRC-17/21 of CAN FD frames is not computed: the FD CRC field uses fixed stuff bits,
so its value cannot change the frame length.
"""

from __future__ import annotations

from dataclasses import dataclass

from .frame import FrameBits, FrameSpec, bytes_to_bits, compose, header

CRC15_POLY = 0x4599


def crc15(bits: list[int]) -> int:
    """CRC-15/CAN over a destuffed bit sequence (polynomial 0x4599, initial value 0)."""
    crc = 0
    for bit in bits:
        feedback = bit ^ (crc >> 14)
        crc = (crc << 1) & 0x7FFF
        if feedback:
            crc ^= CRC15_POLY
    return crc


def stuff(bits: list[int], stuff_after_last: bool = True) -> tuple[list[int], list[int]]:
    """Insert a complementary bit after every run of five equal bits.

    Returns the stuffed sequence and, for each stuff bit, the index of the destuffed bit
    it follows. Stuff bits start a new run themselves.
    """
    out: list[int] = []
    positions: list[int] = []
    last, run = -1, 0
    for index, bit in enumerate(bits):
        out.append(bit)
        run = run + 1 if bit == last else 1
        last = bit
        if run == 5 and (index + 1 < len(bits) or stuff_after_last):
            out.append(1 - bit)
            positions.append(index)
            last, run = 1 - bit, 1
    return out, positions


def destuff(bits: list[int]) -> list[int]:
    """Inverse of :func:`stuff`; raises on a stuff error (six equal bits)."""
    out: list[int] = []
    last, run, skip = -1, 0, False
    for bit in bits:
        if skip:
            if bit == last:
                raise ValueError("stuff error: six consecutive equal bits")
            last, run, skip = bit, 1, False
            continue
        out.append(bit)
        run = run + 1 if bit == last else 1
        last = bit
        skip = run == 5
    return out


@dataclass(frozen=True)
class EncodedFrame:
    spec: FrameSpec
    destuffed: list[int]
    stuffed: list[int]
    stuff_positions: list[int]
    bits: FrameBits


def encode(
    spec: FrameSpec, payload: bytes, *, esi: int = 0, dlc: int | None = None, remote: bool = False
) -> EncodedFrame:
    """Stuff the dynamic region of a frame and count every bit on the wire.

    ``dlc`` overrides the DLC field of a Classical CAN frame: 9..15 still carry 8 bytes,
    and a remote frame (``remote=True``, ``spec.length == 0``) requests ``dlc`` bytes.
    """
    if len(payload) != spec.length:
        raise ValueError(f"payload has {len(payload)} bytes, frame expects {spec.length}")
    if remote and (spec.fd or spec.length):
        raise ValueError("a remote frame is a Classical CAN frame without data field")
    if dlc is not None:
        valid = dlc == spec.length or (spec.length == 8 and 8 <= dlc <= 15) or (remote and 0 <= dlc <= 15)
        if spec.fd or not valid:
            raise ValueError(f"DLC {dlc} does not describe a {spec.length}-byte {spec.label} frame")
    head = [int(bit or 0) for bit in header(spec, esi=esi, dlc=dlc, remote=remote)]
    bits = head + bytes_to_bits(payload)
    if spec.fd:
        stuffed, positions = stuff(bits, stuff_after_last=False)
    else:
        checksum = crc15(bits)
        bits += [(checksum >> shift) & 1 for shift in range(14, -1, -1)]
        stuffed, positions = stuff(bits, stuff_after_last=True)
    if spec.brs:
        switch = len(head) - 5  # ESI is the first data-phase bit
        # A stuff bit is sent at the rate of the bit after it.
        nominal_stuff = sum(1 for at in positions if at + 1 < switch)
    else:
        nominal_stuff = len(positions)
    counted = compose(spec, nominal_stuff, len(positions) - nominal_stuff)
    return EncodedFrame(spec, bits, stuffed, positions, counted)


def exact_bits(
    spec: FrameSpec, payload: bytes, *, esi: int = 0, dlc: int | None = None, remote: bool = False
) -> FrameBits:
    return encode(spec, payload, esi=esi, dlc=dlc, remote=remote).bits
