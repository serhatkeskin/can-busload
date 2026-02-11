"""busload: CAN / CAN FD bus load from a DBC, by analysis, simulation and live traffic."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from . import analysis, live, measure, report, simulate
from .dbc import Network, NetworkError, load_dbc, parse_overrides
from .frame import Stuffing
from .timing import STANDARD_NOMINAL_RATES, BusTiming, format_bitrate, parse_bitrate

FAIL_LEVELS = {"never": None, "warn": analysis.Status.WARN, "overload": analysis.Status.OVERLOAD}


def _rates(text: str) -> list[int]:
    return [parse_bitrate(part) for part in text.split(",") if part.strip()]


def _network(args: argparse.Namespace) -> Network:
    return load_dbc(args.dbc, parse_overrides(args.period or ()))


def _timing(args: argparse.Namespace, network: Network) -> BusTiming:
    nominal = args.bitrate or network.nominal_bitrate or 500_000
    data = args.data_bitrate
    if data is None and network.has_fd:
        data = network.data_bitrate
    return BusTiming.parse(nominal, data)


def _common(parser: argparse.ArgumentParser, bitrate: bool = True) -> None:
    parser.add_argument("dbc", type=Path, help="DBC file of one bus")
    if bitrate:
        parser.add_argument("-b", "--bitrate", help="nominal bit rate, e.g. 500k (default: DBC Baudrate or 500k)")
        parser.add_argument(
            "-d", "--data-bitrate", help="CAN FD data-phase bit rate, e.g. 2M (default: DBC BaudRateCANFD)"
        )
    parser.add_argument(
        "--stuffing",
        choices=[s.value for s in Stuffing],
        default=Stuffing.WORST.value,
        help="worst-case model: worst (ID-agnostic, default), worst-id (per ID and DLC), none",
    )
    parser.add_argument(
        "--warn",
        type=float,
        default=analysis.DEFAULT_WARN_PCT,
        metavar="PCT",
        help="warning threshold in %% of bus capacity (default 70)",
    )
    parser.add_argument(
        "--period",
        action="append",
        metavar="MSG=MS",
        help="override or set a period, by name or 0x-prefixed ID (repeatable)",
    )


def _fail(reports: Sequence[analysis.LoadReport], level: str) -> int:
    threshold = FAIL_LEVELS[level]
    if threshold is None:
        return 0
    order = [analysis.Status.OK, analysis.Status.WARN, analysis.Status.OVERLOAD]
    return int(any(order.index(r.status) >= order.index(threshold) for r in reports))


def cmd_analyze(args: argparse.Namespace) -> int:
    network = _network(args)
    result = analysis.analyze(network.messages, _timing(args, network), Stuffing(args.stuffing), args.warn)
    if args.json:
        print(json.dumps(report.report_json(network, [result]), indent=2))
    else:
        print(report.load_report(network, result, by_sender=args.by_sender))
    return _fail([result], args.fail_on)


def cmd_sweep(args: argparse.Namespace) -> int:
    network = _network(args)
    nominal = _rates(args.bitrates)
    data: list[int | None] = [None]
    if args.data_bitrates:
        data = list(_rates(args.data_bitrates))
    elif network.has_fd and network.data_bitrate:
        data = [network.data_bitrate]
    results = analysis.sweep(network.messages, nominal, data, Stuffing(args.stuffing), args.warn)
    if not results:
        raise ValueError("no valid bit rate combinations: data rate must be at least the nominal rate")
    if args.json:
        print(json.dumps(report.report_json(network, results), indent=2))
    else:
        print(report.sweep_report(network, results))
        slowest = analysis.slowest_passing(results)
        print(f"\nslowest bit rate below {args.warn:g} %: {slowest.timing.label if slowest else 'none'}")
    if args.plot:
        from .plots import plot_sweep

        plot_sweep(network, results, args.plot)
    return _fail(results, args.fail_on)


def cmd_simulate(args: argparse.Namespace) -> int:
    network = _network(args)
    timing = _timing(args, network)
    config = simulate.SimConfig(
        duration_s=args.duration,
        window_ms=args.window,
        payload=simulate.Payload(args.payload),
        offsets=simulate.Offsets(args.offsets),
        jitter_ms=args.jitter,
        seed=args.seed,
    )
    result = simulate.simulate(network.messages, timing, config)
    analytic = analysis.analyze(network.messages, timing, Stuffing(args.stuffing), args.warn)
    print(report.simulation_report(result, analytic))
    if args.plot:
        from .plots import plot_windows

        others = [
            simulate.simulate(network.messages, timing, simulate.SimConfig(**{**config.__dict__, "offsets": o}))
            for o in simulate.Offsets
            if o is not config.offsets
        ]
        plot_windows(network, [result, *others], args.warn, args.plot)
    return 1 if result.overwritten or result.backlog else 0


def cmd_live(args: argparse.Namespace) -> int:
    network = _network(args)
    timing = _timing(args, network)
    frames = live.run(
        network.messages,
        timing,
        interface=args.interface,
        channel=args.channel,
        duration_s=args.duration,
        payload=simulate.Payload(args.payload),
        seed=args.seed,
        log=args.log,
    )
    return _compare(network, frames, timing, args, f"{args.interface}:{args.channel}")


def cmd_measure(args: argparse.Namespace) -> int:
    network = _network(args)
    timing = _timing(args, network)
    return _compare(network, measure.read_log(args.log), timing, args, str(args.log))


def _compare(
    network: Network, frames: list[measure.Observed], timing: BusTiming, args: argparse.Namespace, source: str
) -> int:
    measured = measure.measure(frames, timing, args.window)
    comparison = measure.compare(network.messages, measured, Stuffing(args.stuffing), args.tolerance)
    print(report.comparison_report(comparison, source))
    return 0 if comparison.passed else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="busload", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("analyze", help="worst-case load of a DBC at one bit rate")
    _common(p)
    p.add_argument("--by-sender", action="store_true", help="add the load each transmitting ECU causes")
    p.add_argument("--json", action="store_true")
    p.add_argument("--fail-on", choices=list(FAIL_LEVELS), default="never", help="exit 1 at this status or above")
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("sweep", help="load across bit rates")
    _common(p, bitrate=False)
    p.add_argument(
        "--bitrates",
        default=",".join(format_bitrate(r) for r in STANDARD_NOMINAL_RATES),
        help="nominal bit rates (default 125k,250k,500k,1M)",
    )
    p.add_argument("--data-bitrates", help="CAN FD data bit rates, e.g. 2M,5M (default: DBC BaudRateCANFD)")
    p.add_argument("--plot", type=Path, help="write a bar chart (PNG/SVG)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--fail-on", choices=list(FAIL_LEVELS), default="never")
    p.set_defaults(func=cmd_sweep)

    p = sub.add_parser("simulate", help="discrete-event simulation with arbitration and windowed load")
    _common(p)
    p.add_argument("--duration", type=float, default=10.0, help="simulated seconds (default 10)")
    p.add_argument("--window", type=float, default=10.0, help="load window in ms (default 10)")
    p.add_argument("--payload", choices=[m.value for m in simulate.Payload], default="random")
    p.add_argument("--offsets", choices=[o.value for o in simulate.Offsets], default="zero")
    p.add_argument("--jitter", type=float, default=0.0, help="uniform release jitter in ms")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--plot", type=Path, help="windowed load for all offset strategies (PNG/SVG)")
    p.set_defaults(func=cmd_simulate)

    p = sub.add_parser("live", help="send the DBC's traffic with python-can and compare with the analysis")
    _common(p)
    p.add_argument("--interface", default="virtual", help="python-can interface: virtual or socketcan")
    p.add_argument("--channel", default="busload", help="channel, e.g. vcan0")
    p.add_argument("--duration", type=float, default=5.0)
    p.add_argument("--payload", choices=[m.value for m in simulate.Payload if m.concrete], default="random")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--window", type=float, default=100.0, help="measurement window in ms")
    p.add_argument("--tolerance", type=float, default=5.0, help="allowed deviation in %% (default 5)")
    p.add_argument("--log", type=Path, help="also write the capture as a candump -L log")
    p.set_defaults(func=cmd_live)

    p = sub.add_parser("measure", help="measured load of a capture (candump -L, ASC, BLF) against the DBC")
    _common(p)
    p.add_argument("log", type=Path, help="capture file")
    p.add_argument("--window", type=float, default=100.0, help="measurement window in ms")
    p.add_argument("--tolerance", type=float, default=5.0, help="allowed deviation in %% (default 5)")
    p.set_defaults(func=cmd_measure)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except (NetworkError, ValueError, OSError) as error:
        print(f"busload: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
