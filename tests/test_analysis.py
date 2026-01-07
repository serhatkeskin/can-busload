"""Analytical load, thresholds and bit rate sweeps."""

from __future__ import annotations

import pytest

from busload.analysis import Status, analyze, slowest_passing, sweep
from busload.dbc import Message, Network
from busload.frame import FrameSpec, Stuffing
from busload.timing import BusTiming


def message(name: str, can_id: int, period: float, sender: str = "ECU", **spec: object) -> Message:
    return Message(name, FrameSpec(can_id, **spec), period, "GenMsgCycleTime", (sender,))  # type: ignore[arg-type]


def test_hand_computed_load() -> None:
    messages = [message("A", 0x100, 10.0), message("B", 0x200, 20.0, length=4, sender="Other")]
    report = analyze(messages, BusTiming(500_000))
    # 135 bits / 10 ms + (47 + 32 + 16) bits / 20 ms at 2 us per bit
    assert report.worst_pct == pytest.approx(100 * (135 * 2e-6 / 0.010 + 95 * 2e-6 / 0.020))
    assert report.best_pct == pytest.approx(100 * (111 * 2e-6 / 0.010 + 79 * 2e-6 / 0.020))
    assert report.frames_per_s == pytest.approx(150)
    assert report.by_sender()[0][0] == "ECU"
    assert sum(load for _, load, _ in report.by_sender()) == pytest.approx(report.worst_pct)


def test_status_thresholds() -> None:
    assert Status.of(69.99, 70) is Status.OK
    assert Status.of(70.0, 70) is Status.WARN
    assert Status.of(100.0, 70) is Status.OVERLOAD


def test_powertrain_sweep(powertrain: Network) -> None:
    reports = sweep(powertrain.messages)
    worst = {r.timing.nominal: r.worst_pct for r in reports}
    statuses = {r.timing.nominal: r.status for r in reports}
    assert worst[250_000] == pytest.approx(2 * worst[500_000])
    assert statuses == {
        125_000: Status.OVERLOAD,
        250_000: Status.WARN,
        500_000: Status.OK,
        1_000_000: Status.OK,
    }
    assert slowest_passing(reports).timing.nominal == 500_000  # type: ignore[union-attr]


def test_fd_sweep_skips_data_rates_below_nominal(adas: Network) -> None:
    reports = sweep(adas.messages, (500_000, 1_000_000), (None, 500_000, 2_000_000))
    labels = [r.timing.label for r in reports]
    assert labels == ["500k", "500k", "500k/2M", "1M", "1M/2M"]
    faster = {r.timing.label: r.worst_pct for r in reports}
    assert faster["500k/2M"] < faster["500k"]


def test_id_aware_stuffing_is_never_higher(powertrain: Network, adas: Network) -> None:
    for network, timing in ((powertrain, BusTiming(500_000)), (adas, BusTiming(500_000, 2_000_000))):
        generic = analyze(network.messages, timing, Stuffing.WORST)
        aware = analyze(network.messages, timing, Stuffing.WORST_ID)
        assert generic.best_pct <= aware.worst_pct <= generic.worst_pct


def test_rows_follow_arbitration_order(powertrain: Network) -> None:
    keys = [row.message.arbitration_key for row in analyze(powertrain.messages, BusTiming(500_000)).rows]
    assert keys == sorted(keys)
    base = message("Base", 0x123, 10)
    extended = message("Extended", 0x123 << 18, 10, extended=True)
    assert base.arbitration_key < extended.arbitration_key
