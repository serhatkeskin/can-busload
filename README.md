# CAN bus load calculator and simulator

A CAN FD network can average **31.81%** load and still occupy **100%** of a 10 ms window. In the example below, spreading periodic releases reduces the peak to **43.30%** at the same bit rates. The slowest frame's maximum latency falls from 12.20 ms to 2.12 ms.

![Simulated ADAS bus load for synchronous, random and spread release offsets](docs/windows_adas_fd.png)

The Python CLI reads a DBC, estimates capacity for Classical CAN (11-bit and 29-bit IDs) and CAN FD, simulates arbitration, and compares the estimate with captured traffic. A standalone C++17 monitor measures traces or listens on Linux SocketCAN without a DBC. Both example networks are synthetic.

## Reproduce the result

Use Python 3.10 or later and `uv`. The C++ monitor also needs CMake 3.16 or later and a C++17 compiler. Run from the repository root.

```sh
uv sync --frozen
uv run busload simulate examples/adas_fd.dbc --duration 1 --offsets zero
uv run busload simulate examples/adas_fd.dbc --duration 1 --offsets spread --plot windows.svg
```

The example uses 500 kbit/s arbitration, 2 Mbit/s data, seed 1 and random payloads. Each message has one transmit mailbox. When the bus becomes idle, the highest-priority pending frame wins. A new release replaces an older pending instance of the same message. The report counts replacements and remaining backlog separately. Sliding windows advance by one tenth of their width.

## Choose a bit rate

```sh
uv run busload sweep examples/powertrain.dbc
uv run busload analyze examples/powertrain.dbc -b 500k --by-sender --stuffing worst-id
uv run busload sweep examples/adas_fd.dbc --data-bitrates 2M,5M --plot sweep.png
```

The powertrain DBC has 32 bounded messages and 1,415 releases per second. At the default 70% warning threshold, 500 kbit/s is the first passing rate.

| Nominal rate | Without dynamic stuffing | Worst case | Status |
| --- | ---: | ---: | --- |
| 125 kbit/s | 120.14% | 145.92% | OVERLOAD |
| 250 kbit/s | 60.07% | 72.96% | WARN |
| 500 kbit/s | 30.03% | 36.48% | OK |
| 1 Mbit/s | 15.02% | 18.24% | OK |

Use `--warn 60 --fail-on warn` to enforce a tighter budget in CI. Both `analyze` and `sweep` accept `--json`. A warning starts at the threshold, overload at 100%. A value above 100% quantifies demand that the bus cannot serve.

[Powertrain sweep](docs/sweep_powertrain.png) · [CAN FD rate combinations](docs/sweep_adas_fd.png)

### DBC assumptions

- The period comes from `GenMsgCycleTime`. For active or event-driven traffic, the shortest applicable cycle, fast cycle or minimum send gap wins. The model uses one periodic stream per message. Independent event bursts can add traffic.
- Messages without a bounded rate appear in the report and contribute zero until assigned a period, for example `--period DIAG_FunctionalRequest=1000` (milliseconds). An override can also use a hexadecimal ID.
- CAN FD lengths round up to the next valid DLC. For instance, the 18-byte traffic sign message occupies 20 bytes. The default nominal rate is the DBC value or 500 kbit/s. Set `-d 2M` when the DBC omits the data rate. Without a data rate both phases use the nominal rate.

### Frame timing

For each message, divide frame time by period and sum across the network. Frame time is nominal bits divided by nominal rate plus data bits divided by data rate. The model includes three intermission bits and charges both switch-boundary bits at the nominal rate. This gives a conservative duration for CAN FD with BRS.

| Stuffing model | Use |
| --- | --- |
| `worst` | ID-independent upper bound. An 8-byte base Classical CAN frame needs at most 135 bits including intermission. |
| `worst-id` | Dynamic programming fixes the ID and DLC, then maximizes duration over the remaining bits. Classical CRC bits are free variables in this bound. For FD, a maximizing payload may require ESI set. |
| `none` | Lower bound with dynamic stuffing removed. Fixed CAN FD stuff bits remain. |

Recorded frames use actual payload bits and Classical CRC-15. FD CRC values do not change the length of the fixed-stuffing region. Error frames are counted separately. The capacity model excludes retransmissions and error recovery.

![Frame lengths for 20,000 random payloads compared with stuffing bounds](docs/stuffing.png)

## Compare against a capture

Run a self-contained experiment on any supported OS with python-can's in-process virtual bus.

```sh
uv run busload live examples/adas_fd.dbc --duration 3 --log adas.log
uv run busload measure examples/adas_fd.dbc adas.log
```

On Linux, use the following commands on a dedicated virtual interface. The setup script uses sudo to load the vcan module and create the interface. **The live command transmits synthetic frames. Keep it on an isolated virtual bus.**

```sh
scripts/vcan-up.sh vcan0
uv run busload live examples/adas_fd.dbc --interface socketcan --channel vcan0 \
  --duration 3 --tolerance 2 --log adas.log
```

Each ID repeats one seeded payload. A monotonic schedule preserves phase across late wakeups and replays up to four additional missed releases per ID within 50 ms. Longer pauses can drop releases. Check jitter as well as mean load. A second bus handle records receive timestamps. Virtual CAN has no wire time or physical arbitration. The measured percentage estimates the time captured traffic would occupy at the selected rates.

One 3-second Linux vcan0 run captured 3,517 frames. Scheduling jitter varies by host.

| Quantity | ADAS at 500k/2M |
| --- | ---: |
| Analytical range | 30.78–37.16% |
| Observed frame lengths at DBC periods | 31.70% |
| Observed frame lengths at measured periods | 31.68% |
| Relative deviation from prediction | −0.04% |
| Total frame time divided by capture span | 31.79% |
| Peak full 100 ms capture window | 34.19% |

The comparison checks missing IDs, frame durations, aggregate rate deviation and the analytical range with tolerance. The capture-span estimate includes both endpoint frames. Use captures spanning several cycles of the slowest message. For existing captures, `measure` reads single-bus candump -L logs, ASC and BLF files.

### C++ monitor

```sh
make setup
./build/busload-monitor -b 500k -d 2M -w 100 adas.log
./build/busload-monitor -b 500k -d 2M -i vcan0 -t 5  # Linux, while another process sends
```

The monitor emits CSV windows and a summary. Live mode includes idle time across the entire observation interval. Log mode measures from the first frame to the last. Use `--frames` to inspect nominal, data and dynamic stuff bit counts per frame. Use `-W` to set the window warning threshold.

## Verification

- `make check` runs Ruff, strict mypy, CMake/CTest, ASan and UBSan, differential tests and pytest with a 90% line and branch coverage gate.
- `make test SCOPE=vcan` exercises SocketCAN on Linux. Set `BUSLOAD_VCAN=vcan0` for the full check with an existing interface. GitHub Actions creates this interface before running the suite.
- The differential suite compares Python and C++ on 5,000 seeded frames. Classical CAN lengths also run against a pinned [can-utils reference](third_party/repo-can-utils/README.md).
- `make figures` regenerates the charts from the example DBCs.
