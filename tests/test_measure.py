"""Measured load from captures and its comparison with the analysis."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import Mock

import can
import pytest

from busload import live
from busload.dbc import Message, Network
from busload.frame import FrameSpec
from busload.measure import Observed, compare, measure, parse_candump, read_log
from busload.simulate import Payload
from busload.timing import BusTiming

PT = BusTiming(500_000)


def periodic(message: Message, count: int, period_s: float | None = None, data: bytes | None = None) -> list[Observed]:
    period = period_s if period_s is not None else (message.period_ms or 0) / 1000.0
    payload = data if data is not None else bytes(message.spec.length)
    spec = message.spec
    return [Observed(k * period, spec.can_id, spec.extended, spec.fd, spec.brs, False, payload) for k in range(count)]


def test_measure_matches_hand_computation() -> None:
    message = Message("A", FrameSpec(0x100), 10.0, "GenMsgCycleTime")
    frames = periodic(message, 101)
    result = measure(frames, PT, window_ms=100)
    bits = frames[0].bits().total
    assert result.span_s == pytest.approx(1.0)
    assert result.rate_load_pct == pytest.approx(100 * bits * 2e-6 / 0.010)
    assert len(result.windows_pct) == 10
    assert result.ids[(0x100, False)].jitter_s == pytest.approx(0, abs=1e-12)


def test_compare_flags_wrong_periods_missing_and_unknown_frames(powertrain: Network) -> None:
    messages = powertrain.messages[:3]
    frames = periodic(messages[0], 50) + periodic(messages[1], 50, period_s=0.012)
    frames.append(Observed(0.1, 0x7AB, data=b"\x00"))
    comparison = compare(messages, measure(frames, PT))
    failures = "\n".join(comparison.failures())
    assert f"{messages[2].name}: no frames captured" in failures
    assert "deviates" in failures
    assert [s.key for s in comparison.unknown] == [(0x7AB, False)]
    assert not comparison.passed


def test_compare_passes_for_exact_periods(powertrain: Network) -> None:
    frames = [f for m in powertrain.messages for f in periodic(m, int(2000 / (m.period_ms or 1)) + 1)]
    comparison = compare(powertrain.messages, measure(frames, PT), tolerance_pct=1.0)
    assert comparison.passed, comparison.failures()
    assert comparison.rate_error_pct == pytest.approx(0, abs=1e-6)


def test_error_frames_are_counted_not_loaded() -> None:
    frames = [
        Observed(0.0, 0x100, data=bytes(8)),
        Observed(0.001, 0x4, error=True),
        Observed(0.01, 0x100, data=bytes(8)),
    ]
    result = measure(frames, PT)
    assert (result.frames, result.error_frames) == (2, 1)


def test_log_round_trip(tmp_path: Path) -> None:
    sent = [
        can.Message(timestamp=1.0, arbitration_id=0x123, is_extended_id=False, data=b"\x01\x02"),
        can.Message(timestamp=1.01, arbitration_id=0x18DAF110, is_extended_id=True, data=bytes(8)),
        can.Message(
            timestamp=1.02,
            arbitration_id=0x200,
            is_extended_id=False,
            is_fd=True,
            bitrate_switch=True,
            data=bytes(range(12)),
        ),
        can.Message(timestamp=1.03, arbitration_id=0x300, is_extended_id=False, is_remote_frame=True, dlc=4),
    ]
    path = tmp_path / "capture.log"
    live.write_log(sent, path, "vcan0")
    frames = read_log(path)
    assert [(f.can_id, f.extended, f.fd, f.brs, f.remote, len(f.data)) for f in frames] == [
        (0x123, False, False, False, False, 2),
        (0x18DAF110, True, False, False, False, 8),
        (0x200, False, True, True, False, 12),
        (0x300, False, False, False, True, 0),
    ]
    # python-can's writer drops the requested length of a remote frame ("300#R")
    assert frames[3].dlc in (0, 4)


@pytest.mark.parametrize("payload", [Payload.RANDOM, Payload.ADVERSARIAL])
def test_live_virtual_bus(powertrain: Network, payload: Payload) -> None:
    fast = [m for m in powertrain.messages if (m.period_ms or 0) <= 20]
    frames = live.run(fast, PT, interface="virtual", channel=f"test-{payload.value}", duration_s=1.0, payload=payload)
    comparison = compare(fast, measure(frames, PT), tolerance_pct=10.0)
    assert not comparison.missing
    assert all(row.within_bounds for row in comparison.rows)
    if payload is Payload.ADVERSARIAL:
        # Classical CAN: the CRC is not chosen, so the frame can stay a few bits short of the bound.
        for row in comparison.rows:
            assert row.observed is not None and row.id_bound.total - row.observed.max_bits <= 4


def test_transmit_keeps_phase_after_late_wakeups(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Mock()
    now = 0
    late_by = iter([2, 14, 0, 10])

    def sleep(seconds: float) -> None:
        nonlocal now
        now += round(seconds * 1e9) + next(late_by) * 1_000_000

    clock.sleep = sleep
    clock.monotonic_ns = lambda: now
    monkeypatch.setattr(live, "time", clock)
    sent = []
    tx = Mock()
    tx.send.side_effect = lambda frame: sent.append(now // 1_000_000)
    live._transmit(tx, [(10_000_000, can.Message())], 0.06)
    # The 30 ms release arrives late. The 40 ms release retains its phase.
    # A wakeup at the end of the observation interval sends nothing.
    assert sent == [0, 12, 34, 34, 40]

    now = 0
    sent.clear()
    late_by = iter([80, 0])
    live._transmit(tx, [(10_000_000, can.Message())], 0.11)
    assert sent == [0, 90, 90, 90, 90, 90, 100]


@pytest.mark.parametrize("duration", [0.0, -1.0, float("inf"), float("nan")])
def test_invalid_live_duration(duration: float) -> None:
    with pytest.raises(ValueError, match="duration"):
        live.run([], PT, duration_s=duration)


@pytest.mark.vcan
def test_live_socketcan(adas: Network, tmp_path: Path) -> None:
    channel = os.environ.get("BUSLOAD_VCAN")
    if not channel:
        pytest.skip("set BUSLOAD_VCAN=vcan0 on a Linux host with a vcan interface (mtu 72)")
    timing = BusTiming(500_000, 2_000_000)
    frames = live.run(
        adas.messages, timing, interface="socketcan", channel=channel, duration_s=3.0, log=tmp_path / "vcan.log"
    )
    comparison = compare(adas.messages, measure(frames, timing), tolerance_pct=2.0)
    assert comparison.passed, comparison.failures()
    assert read_log(tmp_path / "vcan.log")


def test_candump_parser() -> None:
    fd = parse_candump("(1.5) can0 18DAF110##3" + "00" * 12 + " R")
    assert fd is not None and (fd.can_id, fd.extended, fd.fd, fd.brs, fd.esi, len(fd.data)) == (
        0x18DAF110,
        True,
        True,
        True,
        True,
        12,
    )
    long_dlc = parse_candump("(1.6) can0 123#0011223344556677_C")
    assert long_dlc is not None and long_dlc.dlc == 12 and len(long_dlc.data) == 8
    remote = parse_candump("(1.7) can0 7DF#R3")
    assert remote is not None and remote.remote and remote.dlc == 3
    error = parse_candump("(1.8) can0 20000004#0004000000000000")
    assert error is not None and error.error
    assert parse_candump("   ") is None
    for bad in (
        "1.0 can0 123#00",
        "(1.0) can0 123#0",
        "(1.0) can0 123##1" + "00" * 10,
        "(1.0) can0 123#00_9",
        "(1.0) can0 123#" + "00" * 9,
        "(x) can0 123#00",
        "(1.0) can0 123##",
    ):
        with pytest.raises(ValueError, match="not a candump -L line"):
            parse_candump(bad)


def test_invalid_measurement_parameters() -> None:
    with pytest.raises(ValueError, match="window"):
        measure([], PT, window_ms=0)
    with pytest.raises(ValueError, match="tolerance"):
        compare([], measure([Observed(0.0, 0x100)], PT), tolerance_pct=float("nan"))
