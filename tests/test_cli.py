"""Command line behaviour: output, exit codes and errors."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from busload import live
from busload.cli import main
from busload.dbc import load_dbc
from busload.timing import BusTiming

from .conftest import EXAMPLES

PT = str(EXAMPLES / "powertrain.dbc")
FD = str(EXAMPLES / "adas_fd.dbc")


def test_analyze_text(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["analyze", PT, "--by-sender"]) == 0
    out = capsys.readouterr().out
    assert "32 messages at 500k bit/s" in out
    assert "status OK" in out
    assert "DIAG_FunctionalRequest: not counted" in out
    assert "GW_KeyEvent: analysed at 50 ms from GenMsgDelayTime" in out


def test_analyze_exit_codes() -> None:
    assert main(["analyze", PT, "-b", "250k", "--fail-on", "warn"]) == 1
    assert main(["analyze", PT, "-b", "250k", "--fail-on", "overload"]) == 0
    assert main(["analyze", PT, "-b", "125k", "--fail-on", "overload"]) == 1


def test_analyze_json(capsys: pytest.CaptureFixture[str]) -> None:
    main(["analyze", FD, "--json", "--stuffing", "worst-id"])
    data = json.loads(capsys.readouterr().out)
    report = data["reports"][0]
    assert (report["bitrate"], report["data_bitrate"], report["stuffing"]) == (500_000, 2_000_000, "worst-id")
    signs = next(m for m in report["messages"] if m["name"] == "FCAM_TrafficSigns")
    assert signs["length"] == 20
    assert data["not_counted"] == ["DIAG_FunctionalRequest"]


def test_sweep(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    pytest.importorskip("matplotlib")
    plot = tmp_path / "sweep.png"
    assert main(["sweep", PT, "--plot", str(plot), "--fail-on", "overload"]) == 1
    out = capsys.readouterr().out
    assert "125k" in out and "OVERLOAD" in out
    assert "slowest bit rate below 70 %: 500k" in out
    assert plot.stat().st_size > 10_000


def test_simulate(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    pytest.importorskip("matplotlib")
    plot = tmp_path / "windows.svg"
    assert main(["simulate", FD, "--duration", "1", "--offsets", "spread", "--plot", str(plot)]) == 0
    assert "peak load in any 10 ms window" in capsys.readouterr().out
    assert plot.read_text().startswith("<?xml")
    assert main(["simulate", PT, "-b", "125k", "--duration", "1"]) == 1


def test_measure_command(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    network = load_dbc(PT)
    log = tmp_path / "capture.log"
    live.run(network.messages, BusTiming(500_000), channel="cli-measure", duration_s=1.0, log=log)
    capsys.readouterr()
    assert main(["measure", PT, str(log), "--tolerance", "10"]) == 0
    assert "PASS" in capsys.readouterr().out


def test_errors_exit_with_2(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    assert main(["analyze", PT, "-b", "fast"]) == 2
    assert "not a bit rate" in capsys.readouterr().err
    assert main(["analyze", str(tmp_path / "missing.dbc")]) == 2
    assert main(["analyze", FD, "-b", "1M", "-d", "500k"]) == 2


def test_live_command_on_virtual_bus(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    log = tmp_path / "live.log"
    code = main(["live", PT, "--duration", "1", "--channel", "cli-live", "--tolerance", "10", "--log", str(log)])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "virtual:cli-live" in out and "PASS" in out
    assert log.read_text().count("\n") > 1000


def test_readme_figures_script(tmp_path: Path) -> None:
    pytest.importorskip("matplotlib")
    import runpy
    import sys

    argv = sys.argv
    sys.argv = ["figures.py", "--out", str(tmp_path)]
    try:
        runpy.run_path(str(EXAMPLES.parent / "scripts" / "figures.py"), run_name="__main__")
    finally:
        sys.argv = argv
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "stuffing.png",
        "sweep_adas_fd.png",
        "sweep_powertrain.png",
        "windows_adas_fd.png",
    ]


@pytest.mark.parametrize(
    "arguments",
    [
        ["sweep", FD, "--bitrates", "1M", "--data-bitrates", "500k"],
        ["analyze", FD, "--period", "ADAS_MapData=inf"],
        ["simulate", PT, "--jitter", "-1"],
        ["simulate", PT, "--duration", "inf"],
    ],
)
def test_invalid_timing_arguments(arguments: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert main(arguments) == 2
    assert "busload:" in capsys.readouterr().err
