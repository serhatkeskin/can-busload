"""DBC loading: frame formats, worst-case periods and the defects a real DBC carries."""

from __future__ import annotations

from pathlib import Path

import pytest

from busload.dbc import Network, NetworkError, load_dbc, parse_overrides, resolve_period

HEAD = """VERSION ""

NS_ :
    BA_DEF_
    BA_
    BA_DEF_DEF_

BS_:

BU_: A B

"""

DEFS = """BA_DEF_ BO_ "GenMsgCycleTime" INT 0 65535;
BA_DEF_ BO_ "GenMsgSendType" ENUM "Cyclic","Spontaneous","NoMsgSendType";
BA_DEF_ BO_ "GenMsgDelayTime" INT 0 65535;
BA_DEF_ BO_ "VFrameFormat" ENUM "StandardCAN","ExtendedCAN","reserved","reserved","reserved","reserved","reserved","reserved","reserved","reserved","reserved","reserved","reserved","reserved","StandardCAN_FD","ExtendedCAN_FD";
BA_DEF_DEF_ "GenMsgCycleTime" 0;
BA_DEF_DEF_ "GenMsgSendType" "Cyclic";
BA_DEF_DEF_ "GenMsgDelayTime" 0;
BA_DEF_DEF_ "VFrameFormat" "StandardCAN";
"""


def write(tmp_path: Path, messages: str, attributes: str = "") -> Path:
    path = tmp_path / "bus.dbc"
    path.write_text(HEAD + messages + "\n" + DEFS + attributes)
    return path


def by_name(network: Network) -> dict[str, object]:
    return {m.name: m for m in network.messages + network.unbounded}


def test_powertrain_example(powertrain: Network) -> None:
    names = by_name(powertrain)
    assert len(powertrain.messages) == 32
    assert {m.name for m in powertrain.unbounded} == {"DIAG_FunctionalRequest", "DIAG_EMS_Request", "DIAG_EMS_Response"}
    assert "VECTOR__INDEPENDENT_SIG_MSG" not in names
    bms = next(m for m in powertrain.messages if m.name == "BMS48_PackStatus")
    assert bms.spec.extended and bms.spec.can_id == 0x10FF0120
    assert powertrain.nominal_bitrate == 500_000
    assert not powertrain.has_fd


@pytest.mark.parametrize(
    ("name", "period", "source"),
    [
        ("ESC_WheelSpeeds", 10, "GenMsgCycleTime"),
        ("GW_KeyEvent", 50, "GenMsgDelayTime"),  # spontaneous, minimum gap 50 ms
        ("EMS_CruiseControl", 20, "GenMsgDelayTime"),  # cyclic 100 ms plus events every >= 20 ms
        ("ESC_ParkingBrake", 50, "GenMsgCycleTimeFast"),  # 500 ms, 50 ms while active
    ],
)
def test_worst_case_period_from_send_type(powertrain: Network, name: str, period: float, source: str) -> None:
    message = next(m for m in powertrain.messages if m.name == name)
    assert (message.period_ms, message.period_source) == (period, source)


def test_adas_fd_example(adas: Network) -> None:
    names = {m.name: m for m in adas.messages}
    assert adas.has_fd
    assert (adas.nominal_bitrate, adas.data_bitrate) == (500_000, 2_000_000)
    signs = names["FCAM_TrafficSigns"]
    assert (signs.declared_length, signs.spec.length) == (18, 20)
    assert any("FCAM_TrafficSigns: 18 bytes padded to 20" in note for note in adas.notes)
    assert names["ADAS_HmiStatus"].spec.fd and not names["ADAS_HmiStatus"].spec.brs
    assert names["ADAS_MapData"].spec.extended and names["ADAS_MapData"].spec.brs
    assert not names["ESC_WheelSpeeds"].spec.fd


def test_resolve_period_rules() -> None:
    assert resolve_period(10, "Cyclic", None, None)[:2] == (10, "GenMsgCycleTime")
    assert resolve_period(None, "Spontaneous", None, None)[0] is None
    period, _, note = resolve_period(100, "CyclicAndSpontaneous", None, None)
    assert period == 100 and note is not None and "only the cyclic part" in note
    assert resolve_period(None, "OnChange", None, 15)[:2] == (15, "GenMsgDelayTime")
    assert resolve_period(1000, "cyclic_if_active", 100, None)[:2] == (100, "GenMsgCycleTimeFast")
    assert resolve_period(None, "NoMsgSendType", None, None)[0] is None


def test_duplicate_ids_are_reported(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        'BO_ 256 First: 8 A\n SG_ X : 0|8@1+ (1,0) [0|255] "" B\n\n'
        'BO_ 256 Second: 8 B\n SG_ Y : 0|8@1+ (1,0) [0|255] "" A\n\n'
        'BO_ 2147483904 Extended: 8 B\n SG_ Z : 0|8@1+ (1,0) [0|255] "" A\n',
        'BA_ "GenMsgCycleTime" BO_ 256 10;\nBA_ "GenMsgCycleTime" BO_ 2147483904 10;\nBA_ "VFrameFormat" BO_ 2147483904 1;\n',
    )
    network = load_dbc(path)
    assert any("duplicate ID 0x100 (First, Second)" in note for note in network.notes)
    # 0x100 standard and 0x100 extended are different identifiers on the bus
    assert not any("0x00000100x" in note for note in network.notes)


def test_classical_frame_longer_than_eight_bytes_is_an_error(tmp_path: Path) -> None:
    path = write(tmp_path, 'BO_ 256 TooLong: 12 A\n SG_ X : 0|8@1+ (1,0) [0|255] "" B\n')
    with pytest.raises(NetworkError, match="12 bytes in a Classical CAN frame"):
        load_dbc(path)


def test_period_overrides(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        'BO_ 256 Cyclic: 8 A\n SG_ X : 0|8@1+ (1,0) [0|255] "" B\n\n'
        'BO_ 512 Event: 2 A\n SG_ Y : 0|8@1+ (1,0) [0|255] "" B\n',
        'BA_ "GenMsgCycleTime" BO_ 256 10;\nBA_ "GenMsgSendType" BO_ 512 1;\n',
    )
    plain = load_dbc(path)
    assert [m.name for m in plain.unbounded] == ["Event"]
    network = load_dbc(path, parse_overrides(["Event=25", "0x100=5"]))
    periods = {m.name: (m.period_ms, m.period_source) for m in network.messages}
    assert periods == {"Cyclic": (5, "override"), "Event": (25, "override")}
    with pytest.raises(NetworkError, match="unknown message"):
        load_dbc(path, parse_overrides(["Missing=10"]))
    for bad in ("Event", "Event=", "Event=-3", "0xZZ=10"):
        with pytest.raises(NetworkError):
            parse_overrides([bad])


def test_unreadable_files_raise_network_error(tmp_path: Path) -> None:
    broken = tmp_path / "broken.dbc"
    broken.write_text("BO_ this is not a dbc")
    with pytest.raises(NetworkError):
        load_dbc(broken)
    with pytest.raises(NetworkError):
        load_dbc(tmp_path / "missing.dbc")
