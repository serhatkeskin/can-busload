"""Exact encoding of concrete frames and the worst-case search that bounds it."""

from __future__ import annotations

import random

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from busload.bitstream import crc15, destuff, encode, exact_bits, stuff
from busload.frame import (
    FD_LENGTHS,
    FrameSpec,
    Stuffing,
    bytes_to_bits,
    frame_bits,
    header,
    max_stuffing,
    stuff_region,
    worst_payload,
)
from busload.timing import BusTiming

TIMING = BusTiming(500_000, 2_000_000)


@st.composite
def frames(draw: st.DrawFn) -> tuple[FrameSpec, bytes, int]:
    fd = draw(st.booleans())
    extended = draw(st.booleans())
    length = draw(st.sampled_from(FD_LENGTHS if fd else range(9)))
    can_id = draw(st.integers(0, 0x1FFF_FFFF if extended else 0x7FF))
    brs = fd and draw(st.booleans())
    # Biased bytes: runs of equal bits are what stuffing reacts to.
    byte = st.one_of(st.sampled_from([0x00, 0xFF, 0x0F, 0xF0, 0x1F, 0xE0, 0x55]), st.integers(0, 255))
    payload = bytes(draw(st.lists(byte, min_size=length, max_size=length)))
    esi = draw(st.integers(0, 1)) if fd else 0
    return FrameSpec(can_id, extended, fd, brs, length), payload, esi


def test_crc15_check_value() -> None:
    assert crc15(bytes_to_bits(b"123456789")) == 0x059E


@given(frames())
@settings(max_examples=400, deadline=None)
def test_exact_length_lies_between_the_bounds(frame: tuple[FrameSpec, bytes, int]) -> None:
    spec, payload, esi = frame
    exact = exact_bits(spec, payload, esi=esi)
    assert frame_bits(spec, Stuffing.NONE).total <= exact.total
    assert exact.seconds(TIMING) <= frame_bits(spec, Stuffing.WORST_ID, TIMING).seconds(TIMING) + 1e-15
    assert exact.total <= frame_bits(spec, Stuffing.WORST).total


@given(frames())
@settings(max_examples=300, deadline=None)
def test_stuffed_stream_never_holds_six_equal_bits(frame: tuple[FrameSpec, bytes, int]) -> None:
    spec, payload, esi = frame
    encoded = encode(spec, payload, esi=esi)
    run, last = 0, -1
    for bit in encoded.stuffed:
        run = run + 1 if bit == last else 1
        last = bit
        assert run <= 5
    if not spec.fd:  # Classical CAN: the receiver's destuffing restores the frame
        assert destuff(encoded.stuffed) == encoded.destuffed


def test_destuff_reports_stuff_errors() -> None:
    with pytest.raises(ValueError, match="stuff error"):
        destuff([0, 0, 0, 0, 0, 0])


def test_stuff_bits_start_a_new_run() -> None:
    stuffed, positions = stuff([0, 0, 0, 0, 0, 1, 1, 1, 1, 0])
    # 00000 -> stuff 1; that 1 plus 1111 is a run of five -> stuff 0.
    assert stuffed == [0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 0, 0]
    assert positions == [4, 8]


def test_fd_has_no_dynamic_stuff_bit_after_the_last_data_bit() -> None:
    ends_in_five_ones = FrameSpec(0x2AA, fd=True, brs=True, length=1)
    assert exact_bits(ends_in_five_ones, b"\x1f").stuff == 0
    assert exact_bits(ends_in_five_ones, b"\x3e").stuff == 1
    classical = FrameSpec(0x2AA, length=1)
    assert len(encode(classical, b"\x1f").stuff_positions) >= 1


def test_remote_and_long_dlc_frames() -> None:
    remote = encode(FrameSpec(0x123, length=0), b"", dlc=5, remote=True)
    assert remote.destuffed[12] == 1  # RTR recessive
    assert remote.destuffed[15:19] == [0, 1, 0, 1]  # requested length in the DLC, no data field
    assert 47 <= remote.bits.total <= 47 + (34 - 1) // 4
    long_dlc = encode(FrameSpec(0x123), bytes(8), dlc=0xC)
    assert long_dlc.destuffed[15:19] == [1, 1, 0, 0]  # the DLC field carries 12
    with pytest.raises(ValueError):
        encode(FrameSpec(0x123, length=4), bytes(4), dlc=9)
    with pytest.raises(ValueError):
        encode(FrameSpec(0x123, length=2), bytes(2), remote=True)


@pytest.mark.parametrize("extended", [False, True])
@pytest.mark.parametrize("brs", [False, True])
@pytest.mark.parametrize("length", FD_LENGTHS)
def test_fd_worst_payload_reaches_the_id_aware_bound(extended: bool, brs: bool, length: int) -> None:
    spec = FrameSpec(0x18DAF110 if extended else 0x123, extended, fd=True, brs=brs, length=length)
    payload, esi = worst_payload(spec, TIMING)
    assert exact_bits(spec, payload, esi=esi) == frame_bits(spec, Stuffing.WORST_ID, TIMING)


def test_id_aware_bound_is_the_true_maximum_for_short_fd_frames() -> None:
    """Exhaustive over payload and ESI for random identifiers: nothing is longer, the bound is hit."""
    rng = random.Random(7)
    for _ in range(24):
        spec = FrameSpec(rng.randrange(0x800), fd=True, brs=True, length=1)
        longest = max(
            exact_bits(spec, bytes([value]), esi=esi).seconds(TIMING) for value in range(256) for esi in (0, 1)
        )
        assert longest == pytest.approx(frame_bits(spec, Stuffing.WORST_ID, TIMING).seconds(TIMING))


def test_max_stuffing_respects_fixed_bits() -> None:
    spec = FrameSpec(0x7FF, length=1)
    region = stuff_region(spec)
    _, _, assignment = max_stuffing(region)
    fixed = header(spec)
    assert assignment[: len(fixed)] == fixed
