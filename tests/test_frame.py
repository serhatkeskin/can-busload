"""Frame layout and the three stuffing models."""

from __future__ import annotations

import pytest

from busload.frame import (
    FD_LENGTHS,
    FrameSpec,
    Stuffing,
    dlc_for,
    fd_length,
    frame_bits,
    length_for_dlc,
    stuff_region,
)
from busload.timing import BusTiming, format_bitrate, parse_bitrate


@pytest.mark.parametrize("length", range(9))
def test_classical_lengths_match_davis_2007(length: int) -> None:
    base = FrameSpec(0x123, length=length)
    ext = FrameSpec(0x123, extended=True, length=length)
    assert frame_bits(base, Stuffing.NONE).total == 47 + 8 * length
    assert frame_bits(ext, Stuffing.NONE).total == 67 + 8 * length
    assert frame_bits(base).total == 47 + 8 * length + (34 + 8 * length - 1) // 4
    assert frame_bits(ext).total == 67 + 8 * length + (54 + 8 * length - 1) // 4


def test_textbook_eight_byte_frames() -> None:
    assert frame_bits(FrameSpec(0x100)).total == 135
    assert frame_bits(FrameSpec(0x100, extended=True)).total == 160
    assert frame_bits(FrameSpec(0x100)).seconds(BusTiming(500_000)) == pytest.approx(270e-6)


def test_fd_unstuffed_layout() -> None:
    spec = FrameSpec(0x123, fd=True, brs=True, length=64)
    bits = frame_bits(spec, Stuffing.NONE)
    assert bits.nominal == 17 + 13  # SOF..BRS, CRC delimiter..intermission
    assert bits.data == 1 + 4 + 512 + 4 + 21 + 7  # ESI, DLC, data, stuff count, CRC-21, fixed stuff bits
    assert bits.seconds(BusTiming(500_000, 2_000_000)) == pytest.approx(30 * 2e-6 + 549 * 0.5e-6)


@pytest.mark.parametrize(("length", "crc"), [(0, 17), (16, 17), (20, 21), (64, 21)])
def test_fd_crc_width_switches_above_16_bytes(length: int, crc: int) -> None:
    assert FrameSpec(0x10, fd=True, length=length).crc_bits == crc


def test_fd_without_brs_runs_at_nominal_rate() -> None:
    switching = frame_bits(FrameSpec(0x55, fd=True, brs=True, length=12))
    plain = frame_bits(FrameSpec(0x55, fd=True, brs=False, length=12))
    assert plain.data == 0
    assert plain.total == switching.total
    timing = BusTiming(500_000, 2_000_000)
    assert plain.seconds(timing) > switching.seconds(timing)


def test_fd_worst_case_counts_no_stuff_bit_after_the_data_field() -> None:
    # ISO 11898-1:2015 replaces that stuff bit with the fixed stuff bit before the stuff
    # count, so the bound is floor((n - 2) / 4) instead of the Classical floor((n - 1) / 4).
    for extended in (False, True):
        for length in FD_LENGTHS:
            spec = FrameSpec(0x123, extended, fd=True, brs=False, length=length)
            n = len(stuff_region(spec).bits)
            assert frame_bits(spec).stuff == (n - 2) // 4


def test_fd_worst_case_splits_stuff_bits_by_phase() -> None:
    spec = FrameSpec(0x123, fd=True, brs=True, length=64)
    bits = frame_bits(spec)
    # 17 arbitration bits hold stuff bits after bits 5, 9 and 13; the one after bit 17
    # (BRS) is already sent at the data rate.
    assert bits.nominal == 17 + 3 + 13
    assert bits.stuff == (22 + 512 - 2) // 4


@pytest.mark.parametrize("fd", [False, True])
@pytest.mark.parametrize("extended", [False, True])
def test_id_aware_bound_never_exceeds_the_generic_one(fd: bool, extended: bool) -> None:
    timing = BusTiming(500_000, 2_000_000)
    for can_id in (0x000, 0x0F0, 0x123, 0x3FF, 0x7FF):
        for length in FD_LENGTHS if fd else range(9):
            spec = FrameSpec(can_id << 18 if extended else can_id, extended, fd, fd, length)
            assert frame_bits(spec, Stuffing.WORST_ID, timing).seconds(timing) <= frame_bits(spec).seconds(timing)


def test_id_aware_bound_depends_on_the_identifier() -> None:
    # 0x000 starts with SOF + eleven dominant bits: two stuff bits are forced. 0x2AA
    # alternates and leaves the stuffing to the payload.
    zeros = frame_bits(FrameSpec(0x000), Stuffing.WORST_ID).stuff
    alternating = frame_bits(FrameSpec(0x2AA), Stuffing.WORST_ID).stuff
    assert zeros != alternating
    assert max(zeros, alternating) <= frame_bits(FrameSpec(0x000)).stuff


def test_dlc_tables() -> None:
    assert [dlc_for(n, fd=True) for n in FD_LENGTHS] == list(range(16))
    assert [length_for_dlc(d, fd=False) for d in range(16)] == [*range(9), *[8] * 7]
    assert fd_length(9) == 12
    assert fd_length(17) == 20
    assert fd_length(64) == 64
    with pytest.raises(ValueError):
        fd_length(65)
    with pytest.raises(ValueError):
        dlc_for(10, fd=True)
    with pytest.raises(ValueError):
        dlc_for(9, fd=False)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"can_id": 0x800},
        {"can_id": 0x2000_0000, "extended": True},
        {"can_id": 0x10, "brs": True},
        {"can_id": 0x10, "length": 9},
        {"can_id": 0x10, "fd": True, "length": 10},
    ],
)
def test_invalid_frames_are_rejected(kwargs: dict[str, int | bool]) -> None:
    with pytest.raises(ValueError):
        FrameSpec(**kwargs)  # type: ignore[arg-type]


def test_bitrate_parsing() -> None:
    assert parse_bitrate("500k") == 500_000
    assert parse_bitrate("2M") == 2_000_000
    assert parse_bitrate("2.5M") == 2_500_000
    assert parse_bitrate("125000") == 125_000
    assert format_bitrate(500_000) == "500k"
    assert format_bitrate(2_500_000) == "2.5M"
    assert BusTiming.parse("500k", "2M").label == "500k/2M"
    assert BusTiming.parse("500k", "500k").label == "500k"
    for bad in ("fast", "-1", "0", "1G"):
        with pytest.raises(ValueError):
            parse_bitrate(bad)
    with pytest.raises(ValueError):
        BusTiming(1_000_000, 500_000)
