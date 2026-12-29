"""Tests for the cleanup of the FIT file, the results are read back with the Garmin FIT SDK.

The source files are synthetic, but have the structure and the gaps of the files written by MyWhoosh.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import pytest
from fit_tool.fit_file_builder import FitFileBuilder
from fit_tool.profile.messages.activity_message import ActivityMessage
from fit_tool.profile.messages.device_info_message import DeviceInfoMessage
from fit_tool.profile.messages.file_creator_message import FileCreatorMessage
from fit_tool.profile.messages.file_id_message import FileIdMessage
from fit_tool.profile.messages.lap_message import LapMessage
from fit_tool.profile.messages.record_message import RecordMessage
from fit_tool.profile.messages.session_message import SessionMessage
from fit_tool.profile.profile_type import FileType
from garmin_fit_sdk import Decoder, Stream

import myWhoosh2Garmin

if TYPE_CHECKING:
    from pathlib import Path

START = datetime(2026, 5, 10, 13, 0, 0, tzinfo=UTC)
DURATION = 60
END = START + timedelta(seconds=DURATION)
FIT_EPOCH = datetime(1989, 12, 31, tzinfo=UTC)
SERIAL_NUMBER = 123456789
AVERAGES = ("avg_heart_rate", "avg_cadence", "avg_power")


def to_ms(time: datetime) -> int:
    """Convert to the unit used by fit_tool."""
    return round(time.timestamp() * 1000)


def to_fit_seconds(time: datetime) -> int:
    """Convert to the raw FIT unit."""
    return round((time - FIT_EPOCH).total_seconds())


def write_ride(
    path: Path,
    *,
    lap_count: int = 1,
    local_timestamp: int = 1410,
    device_info: bool = False,
    manufacturer: int | None = 331,
    product: int | None = 3570,
    averages: tuple[int | None, int | None, int | None] = (140, 80, 129),
    avg_speed: float | None = 0.0,
    timer_time: int = DURATION,
    sensors: bool = True,
) -> None:
    """Write a ride of one minute: 5 m/s, power rising by 1 W per second, constant heart rate and cadence."""
    builder = FitFileBuilder()

    file_id = FileIdMessage()
    file_id.type = FileType.ACTIVITY
    if manufacturer is not None:
        file_id.manufacturer = manufacturer
    if product is not None:
        file_id.product = product
    file_id.serial_number = SERIAL_NUMBER
    file_id.time_created = to_ms(START)
    builder.add(file_id)

    file_creator = FileCreatorMessage()
    file_creator.software_version = 29
    builder.add(file_creator)

    if device_info:
        message = DeviceInfoMessage()
        message.timestamp = to_ms(START)
        message.serial_number = 42
        builder.add(message)

    for second in range(DURATION):
        record = RecordMessage()
        record.timestamp = to_ms(START + timedelta(seconds=second))
        if sensors:
            record.heart_rate = 140
            record.cadence = 80
            record.power = 100 + second
        record.speed = 5.0
        record.distance = 5.0 * (second + 1)
        record.temperature = 20
        builder.add(record)

    lap_duration = DURATION // lap_count
    for index in range(lap_count):
        lap_start = START + timedelta(seconds=index * lap_duration)
        lap = LapMessage()
        lap.start_time = to_ms(lap_start)
        lap.timestamp = to_ms(lap_start + timedelta(seconds=lap_duration))
        lap.total_elapsed_time = lap_duration
        lap.total_timer_time = lap_duration
        builder.add(lap)

    session = SessionMessage()
    session.start_time = to_ms(START)
    session.timestamp = to_ms(START)
    session.total_elapsed_time = DURATION
    session.total_timer_time = timer_time
    session.total_distance = 5.0 * DURATION
    session.total_calories = 12
    session.total_ascent = 3
    if avg_speed is not None:
        session.avg_speed = avg_speed
    for field_name, value in zip(AVERAGES, averages, strict=True):
        if value is not None:
            setattr(session, field_name, value)
    builder.add(session)

    activity = ActivityMessage()
    activity.timestamp = to_ms(START)
    activity.local_timestamp = local_timestamp
    activity.num_sessions = 1
    builder.add(activity)

    builder.build().to_file(str(path))


def cleanup(tmp_path: Path, source: Path) -> dict:
    """Clean up a file and read the result with the Garmin FIT SDK."""
    target = tmp_path / f"{source.stem}_clean.fit"
    myWhoosh2Garmin.cleanup_fit_file(source, target)
    assert Decoder(Stream.from_file(str(target))).check_integrity()
    messages, errors = Decoder(Stream.from_file(str(target))).read()
    assert not errors
    return messages


@pytest.fixture(autouse=True)
def _time_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(myWhoosh2Garmin, "get_localzone", lambda: ZoneInfo("Europe/Berlin"))


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """Path of the source file."""
    return tmp_path / "ride.fit"


@pytest.mark.parametrize(
    ("manufacturer", "product"),
    [(331, 3570), (331, None), (None, 3570), (None, None)],
    ids=["complete", "missing-product", "missing-manufacturer", "missing-both"],
)
def test_device_info_matches_file_id(
    tmp_path: Path, source: Path, manufacturer: int | None, product: int | None
) -> None:
    """The missing device info describes the same device as the file id."""
    write_ride(source, manufacturer=manufacturer, product=product)
    messages = cleanup(tmp_path, source)
    file_id = messages["file_id_mesgs"][0]
    assert len(messages["device_info_mesgs"]) == 1
    device_info = messages["device_info_mesgs"][0]
    assert device_info["device_index"] == "creator"
    assert device_info["source_type"] == "local"
    assert device_info["timestamp"] == START
    assert device_info["manufacturer"] == file_id["manufacturer"] == "garmin"
    assert device_info["garmin_product"] == file_id["garmin_product"] == "edge_1050"
    assert device_info["serial_number"] == file_id["serial_number"] == SERIAL_NUMBER
    assert device_info["software_version"] == pytest.approx(0.29)


def test_existing_device_info_is_kept(tmp_path: Path, source: Path) -> None:
    """No second device info is added."""
    write_ride(source, device_info=True)
    device_infos = cleanup(tmp_path, source)["device_info_mesgs"]
    assert [device_info["serial_number"] for device_info in device_infos] == [42]


def test_end_times(tmp_path: Path, source: Path) -> None:
    """Session and activity end after the duration of the ride, the start is unchanged."""
    write_ride(source)
    messages = cleanup(tmp_path, source)
    assert messages["session_mesgs"][0]["start_time"] == START
    assert messages["session_mesgs"][0]["timestamp"] == END
    assert messages["activity_mesgs"][0]["timestamp"] == END


@pytest.mark.parametrize(
    "local_timestamp",
    [
        pytest.param(1410, id="duration"),
        pytest.param(round(END.timestamp()), id="unix-epoch"),
        pytest.param(to_fit_seconds(END) + 2 * 3600, id="already-correct"),
    ],
)
def test_local_time(tmp_path: Path, source: Path, local_timestamp: int) -> None:
    """The local time is the end time in the local time zone (CEST)."""
    write_ride(source, local_timestamp=local_timestamp)
    activity = cleanup(tmp_path, source)["activity_mesgs"][0]
    assert activity["local_timestamp"] == to_fit_seconds(END) + 2 * 3600


def test_plausible_local_time_is_kept(tmp_path: Path, source: Path) -> None:
    """A valid local time of another time zone is not replaced."""
    local_timestamp = to_fit_seconds(END) - 5 * 3600
    write_ride(source, local_timestamp=local_timestamp)
    assert cleanup(tmp_path, source)["activity_mesgs"][0]["local_timestamp"] == local_timestamp


@pytest.mark.parametrize(
    ("averages", "expected"),
    [
        ((0, 0, 0), (140, 80, 129)),
        ((None, None, None), (140, 80, 129)),
        ((150, 90, 200), (150, 90, 200)),
        ((150, 0, 0), (150, 80, 129)),
    ],
    ids=["zero", "missing", "existing-are-kept", "partly-zero"],
)
def test_session_averages(
    tmp_path: Path, source: Path, averages: tuple[int | None, ...], expected: tuple[int, ...]
) -> None:
    """Averages missing in the session are calculated from the records, the power is rounded down."""
    write_ride(source, averages=averages)
    session = cleanup(tmp_path, source)["session_mesgs"][0]
    assert tuple(session.get(name) for name in AVERAGES) == expected


def test_session_averages_without_sensors(tmp_path: Path, source: Path) -> None:
    """A ride without sensor values does not fail."""
    write_ride(source, averages=(0, 0, 0), sensors=False)
    session = cleanup(tmp_path, source)["session_mesgs"][0]
    assert tuple(session.get(name) for name in AVERAGES) == (0, 0, 0)


@pytest.mark.parametrize(
    ("avg_speed", "timer_time", "expected"),
    [(0.0, DURATION, 5.0), (None, DURATION, 5.0), (7.0, DURATION, 7.0), (0.0, 0, 0.0)],
    ids=["zero", "missing", "existing-is-kept", "no-timer-time"],
)
def test_session_average_speed(
    tmp_path: Path, source: Path, avg_speed: float | None, timer_time: int, expected: float
) -> None:
    """MyWhoosh writes 0, the speed is calculated from distance and time."""
    write_ride(source, avg_speed=avg_speed, timer_time=timer_time)
    assert cleanup(tmp_path, source)["session_mesgs"][0]["avg_speed"] == expected


def test_single_lap_is_filled(tmp_path: Path, source: Path) -> None:
    """The only lap gets the values of the records and the calories and ascent of the session."""
    write_ride(source)
    lap = cleanup(tmp_path, source)["lap_mesgs"][0]
    expected = {
        "avg_heart_rate": 140,
        "max_heart_rate": 140,
        "avg_cadence": 80,
        "max_cadence": 80,
        "avg_power": 129,
        "max_power": 159,
        "avg_speed": 5.0,
        "max_speed": 5.0,
        "total_distance": 300.0,
        "total_calories": 12,
        "total_ascent": 3,
    }
    assert {name: lap.get(name) for name in expected} == expected


def test_laps_only_use_their_own_records(tmp_path: Path, source: Path) -> None:
    """Every lap is calculated from its own records, calories are not made up."""
    write_ride(source, lap_count=2)
    laps = cleanup(tmp_path, source)["lap_mesgs"]
    assert [lap["max_power"] for lap in laps] == [129, 159]
    assert [lap["avg_power"] for lap in laps] == [114, 144]
    assert [lap["total_distance"] for lap in laps] == [150.0, 150.0]
    assert all("total_calories" not in lap for lap in laps)


def test_second_cleanup_changes_nothing(tmp_path: Path, source: Path) -> None:
    """An already cleaned file stays the same, existing lap values included."""
    write_ride(source)
    first = cleanup(tmp_path, source)
    assert cleanup(tmp_path, tmp_path / "ride_clean.fit") == first


def test_temperature_is_removed(tmp_path: Path, source: Path) -> None:
    """The records are complete, but without temperature."""
    write_ride(source)
    records = cleanup(tmp_path, source)["record_mesgs"]
    assert len(records) == DURATION
    assert all("temperature" not in record for record in records)
