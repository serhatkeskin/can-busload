"""Regenerate the README figures from the example networks (deterministic seeds)."""

from __future__ import annotations

import argparse
import random
from pathlib import Path

from busload import analysis, plots, simulate
from busload.bitstream import exact_bits
from busload.dbc import load_dbc
from busload.frame import FrameSpec, Stuffing, frame_bits
from busload.timing import BusTiming

ROOT = Path(__file__).resolve().parents[1]


def stuffing_panel(title: str, spec: FrameSpec, timing: BusTiming, samples: int, seed: int):
    rng = random.Random(seed)
    lengths = [exact_bits(spec, rng.randbytes(spec.length)).total for _ in range(samples)]
    marks = {
        "no stuffing": frame_bits(spec, Stuffing.NONE).total,
        "max for this ID": frame_bits(spec, Stuffing.WORST_ID, timing).total,
        "generic max": frame_bits(spec, Stuffing.WORST).total,
    }
    return title, lengths, marks


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "docs")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    powertrain = load_dbc(ROOT / "examples" / "powertrain.dbc")
    adas = load_dbc(ROOT / "examples" / "adas_fd.dbc")
    plots.plot_sweep(powertrain, analysis.sweep(powertrain.messages), args.out / "sweep_powertrain.png")
    plots.plot_sweep(
        adas,
        analysis.sweep(adas.messages, (125_000, 250_000, 500_000), (2_000_000, 5_000_000)),
        args.out / "sweep_adas_fd.png",
    )

    timing = BusTiming(500_000, 2_000_000)
    results = [
        simulate.simulate(adas.messages, timing, simulate.SimConfig(duration_s=1.0, offsets=offsets))
        for offsets in simulate.Offsets
    ]
    plots.plot_windows(adas, results, analysis.DEFAULT_WARN_PCT, args.out / "windows_adas_fd.png")

    plots.plot_stuffing(
        [
            stuffing_panel("Classical CAN, ID 0x0C4, 8 bytes", FrameSpec(0x0C4), BusTiming(500_000), 20_000, 1),
            stuffing_panel(
                "CAN FD, ID 0x131, 64 bytes", FrameSpec(0x131, fd=True, brs=True, length=64), timing, 20_000, 2
            ),
        ],
        args.out / "stuffing.png",
    )
    print(f"figures written to {args.out}")


if __name__ == "__main__":
    main()
