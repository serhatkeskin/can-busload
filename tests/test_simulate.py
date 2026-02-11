"""Discrete-event simulation against the analytical model."""

from __future__ import annotations

import pytest

from busload.analysis import analyze
from busload.dbc import Message, Network
from busload.frame import FrameSpec, Stuffing, frame_bits
from busload.simulate import Offsets, Payload, SimConfig, simulate, spread_offsets
from busload.timing import BusTiming

PT = BusTiming(500_000)


def test_bound_payload_reproduces_the_analytical_worst_case(powertrain: Network) -> None:
    # 1 s is a whole number of hyperperiods (10 .. 1000 ms periods)
    result = simulate(powertrain.messages, PT, SimConfig(duration_s=1.0, payload=Payload.BOUND))
    analytic = analyze(powertrain.messages, PT, Stuffing.WORST)
    assert result.load_pct == pytest.approx(analytic.worst_pct, abs=1e-9)
    assert sum(result.bins_s) == pytest.approx(result.busy_s)


def test_random_payloads_land_between_the_bounds(powertrain: Network, adas: Network) -> None:
    for network, timing in ((powertrain, PT), (adas, BusTiming(500_000, 2_000_000))):
        analytic = analyze(network.messages, timing)
        result = simulate(network.messages, timing, SimConfig(duration_s=2.0))
        assert analytic.best_pct < result.load_pct < analytic.worst_pct
        assert result.overwritten == 0 and result.backlog == 0


def test_offsets_change_the_peak_but_not_the_average(adas: Network) -> None:
    timing = BusTiming(500_000, 2_000_000)
    results = {o: simulate(adas.messages, timing, SimConfig(duration_s=3.3, offsets=o)) for o in Offsets}
    averages = [r.load_pct for r in results.values()]
    assert max(averages) - min(averages) < 0.5
    assert results[Offsets.ZERO].peak_window_pct > results[Offsets.RANDOM].peak_window_pct
    assert results[Offsets.RANDOM].peak_window_pct > results[Offsets.SPREAD].peak_window_pct


def test_overload_starves_the_lowest_priorities(powertrain: Network) -> None:
    result = simulate(powertrain.messages, BusTiming(125_000), SimConfig(duration_s=2.0))
    assert result.load_pct == pytest.approx(100.0, abs=0.5)
    by_id = sorted(result.stats, key=lambda s: s.message.arbitration_key)
    assert by_id[0].overwritten == 0
    assert by_id[-1].overwritten > 0
    ratio = [s.overwritten / s.released for s in by_id]
    half = len(ratio) // 2
    assert sum(ratio[:half]) / half < sum(ratio[half:]) / (len(ratio) - half)


def test_highest_priority_latency_is_bounded_by_one_blocking_frame() -> None:
    messages = [
        Message("High", FrameSpec(0x010), 10.0, "GenMsgCycleTime"),
        Message("Low", FrameSpec(0x700), 10.0, "GenMsgCycleTime"),
    ]
    longest = frame_bits(FrameSpec(0x700)).seconds(PT)
    own = frame_bits(FrameSpec(0x010)).seconds(PT)
    result = simulate(messages, PT, SimConfig(duration_s=1.0, offsets=Offsets.RANDOM, jitter_ms=3.0))
    high = next(s for s in result.stats if s.message.name == "High")
    assert high.sent == 100
    assert high.max_latency_s <= longest + own


def test_simulation_is_deterministic(powertrain: Network) -> None:
    config = SimConfig(duration_s=1.0, offsets=Offsets.RANDOM, jitter_ms=1.0, seed=3)
    first, second = simulate(powertrain.messages, PT, config), simulate(powertrain.messages, PT, config)
    assert first.bins_s == second.bins_s
    assert first.stats[0].max_latency_s == second.stats[0].max_latency_s


def test_invalid_configurations() -> None:
    messages = [Message("A", FrameSpec(0x10), 5.0, "GenMsgCycleTime")]
    with pytest.raises(ValueError, match="jitter"):
        simulate(messages, PT, SimConfig(jitter_ms=5.0))
    with pytest.raises(ValueError):
        simulate(messages, PT, SimConfig(duration_s=0))


def test_spread_offsets_separate_equal_periods() -> None:
    offsets = spread_offsets([0.010] * 4, [0.0003] * 4, window_s=0.002)
    assert len(set(offsets)) == 4
    assert all(0 <= o < 0.010 for o in offsets)


def test_releases_during_last_transmission_count_toward_backlog() -> None:
    message = Message("Fast", FrameSpec(0x100), 0.1, "override")
    # At 500k a 135-bit frame lasts 270 us. Releases at 100 and 200 us
    # occupy the same mailbox before the 250 us observation ends.
    result = simulate([message], PT, SimConfig(duration_s=0.00025, payload=Payload.BOUND))
    assert result.load_pct == pytest.approx(100.0)
    assert (result.stats[0].released, result.stats[0].sent, result.overwritten, result.backlog) == (3, 1, 1, 1)
