"""Cross-checks against independent implementations: busload-monitor (C++) and can-utils."""

from __future__ import annotations

import os
import random
import subprocess
from pathlib import Path

import pytest

from busload.measure import Observed, measure, read_log
from busload.timing import BusTiming

from .conftest import binary

FD_LENGTHS = (0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64)


def random_frames(count: int, seed: int) -> list[Observed]:
    rng = random.Random(seed)
    frames, t = [], 1_700_000_000.0
    for _ in range(count):
        t += rng.uniform(5e-5, 2e-3)
        fd = rng.random() < 0.4
        extended = rng.random() < 0.3
        can_id = rng.randrange(0x2000_0000 if extended else 0x800)
        if not fd and rng.random() < 0.05:
            frames.append(Observed(t, can_id, extended, remote=True, dlc=rng.randrange(9)))
            continue
        length = rng.choice(FD_LENGTHS if fd else range(9))
        fill = rng.choice([None, 0x00, 0xFF, 0x55])
        data = rng.randbytes(length) if fill is None else bytes([fill]) * length
        dlc = rng.randrange(9, 16) if not fd and length == 8 and rng.random() < 0.1 else None
        brs, esi = (rng.random() < 0.8, rng.random() < 0.1) if fd else (False, False)
        frames.append(Observed(t, can_id, extended, fd, brs, esi, data, dlc))
    return frames


def candump_line(frame: Observed) -> str:
    ident = f"{frame.can_id:08X}" if frame.extended else f"{frame.can_id:03X}"
    if frame.remote:
        body = f"{ident}#R{frame.dlc or ''}"
    elif frame.fd:
        body = f"{ident}##{int(frame.brs) | int(frame.esi) << 1:X}{frame.data.hex().upper()}"
    else:
        body = f"{ident}#{frame.data.hex().upper()}" + (f"_{frame.dlc:X}" if frame.dlc else "")
    return f"({frame.timestamp:.6f}) vcan0 {body}"


@pytest.fixture(scope="module")
def capture(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[Observed]]:
    frames = random_frames(5000, seed=11)
    path = tmp_path_factory.mktemp("native") / "random.log"
    path.write_text("\n".join(candump_line(f) for f in frames) + "\n")
    return path, frames


def test_monitor_frame_lengths_match_python(capture: tuple[Path, list[Observed]]) -> None:
    path, frames = capture
    out = subprocess.run(
        [binary("busload-monitor"), "-b", "500k", "--frames", path], capture_output=True, text=True, check=True
    ).stdout.split("\n")
    rows = [line.split() for line in out if line]
    assert len(rows) == len(frames)
    for frame, (_, ident, nominal, data, stuff) in zip(frames, rows, strict=True):
        bits = frame.bits()
        assert int(ident, 16) == frame.can_id
        assert (int(nominal), int(data), int(stuff)) == (bits.nominal, bits.data, bits.stuff), frame


def test_monitor_windows_match_python(capture: tuple[Path, list[Observed]]) -> None:
    path, _ = capture
    frames = read_log(path)  # timestamps as printed, the same text the monitor parses
    timing = BusTiming(500_000, 2_000_000)
    out = subprocess.run(
        [binary("busload-monitor"), "-b", "500k", "-d", "2M", "-w", "50", "-W", "100", path],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    windows = [line.split(",") for line in out.splitlines()[1:] if not line.startswith("#")]
    expected = measure(frames, timing, window_ms=50)
    assert len(windows) == len(expected.windows_pct)
    for row, pct in zip(windows, expected.windows_pct, strict=True):
        assert float(row[3]) == pytest.approx(pct, abs=0.006)
    summary = out.splitlines()[-1]
    assert f"mean load {expected.load_pct:.2f} %" in summary


def test_monitor_rejects_malformed_input(tmp_path: Path) -> None:
    bad = tmp_path / "bad.log"
    bad.write_text("(1.0) vcan0 123#ABC\n")
    result = subprocess.run([binary("busload-monitor"), "-b", "500k", bad], capture_output=True, text=True)
    assert result.returncode == 2
    assert "line 1" in result.stderr


def test_monitor_exit_status_reports_threshold(tmp_path: Path) -> None:
    log = tmp_path / "busy.log"
    log.write_text("".join(f"({k * 0.0003:.6f}) vcan0 123#0000000000000000\n" for k in range(2000)))
    result = subprocess.run([binary("busload-monitor"), "-b", "500k", "-w", "100", log], capture_output=True, text=True)
    assert result.returncode == 1  # ~125 bits every 300 us at 500k is ~83 %


def test_classical_lengths_match_can_utils(capture: tuple[Path, list[Observed]]) -> None:
    """can-utils' canframelen.c (exact mode) as an independent reference for Classical CAN."""
    _, frames = capture
    classical = [f for f in frames if not f.fd and not f.remote and f.dlc is None]
    lines = "".join(f"{f.can_id:X} {int(f.extended)} {f.data.hex() or '-'}\n" for f in classical)
    out = subprocess.run(
        [binary("can_utils_reference")], input=lines, capture_output=True, text=True, check=True
    ).stdout.split()
    assert len(out) == len(classical) > 1000
    for frame, reference in zip(classical, out, strict=True):
        assert frame.bits().total == int(reference), frame


@pytest.mark.vcan
def test_live_monitor_includes_idle_time() -> None:
    channel = os.environ.get("BUSLOAD_VCAN")
    if not channel:
        pytest.skip("set BUSLOAD_VCAN to a Linux vcan interface")
    result = subprocess.run(
        [binary("busload-monitor"), "-b", "500k", "-d", "2M", "-i", channel, "-t", "0.5"],
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )
    assert "span 0.500000 s" in result.stdout
    assert "of 5 windows" in result.stdout
