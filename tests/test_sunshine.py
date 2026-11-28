"""Tests for measured sunshine storage. No network: FMI responses are stubbed."""

from __future__ import annotations

import importlib.util
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _sunshine():
    spec = importlib.util.spec_from_file_location("terracer_sunshine", REPO / "src" / "app" / "sunshine.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _xml(stamp: str, value: str) -> str:
    return (
        f"<BsWfs:Time>{stamp}</BsWfs:Time>"
        "<BsWfs:ParameterName>SUND_1MIN</BsWfs:ParameterName>"
        f"<BsWfs:ParameterValue>{value}</BsWfs:ParameterValue>"
    )


def _cloud_xml(stamp: str, value: str) -> str:
    return _xml(stamp, value).replace("SUND_1MIN", "n_man")


def test_observations_land_on_the_helsinki_day_and_slot():
    S = _sunshine()
    # 22:15 UTC in January is already 00:15 the next day in Helsinki.
    days = S.parse_observations(_xml("2026-01-05T22:15:00Z", "60") + _xml("2026-06-10T09:00:00Z", "30"))
    assert days[date(2026, 1, 6)][0][0] == 60 and days[date(2026, 1, 6)][1][0] == 1
    assert days[date(2026, 6, 10)][0][24] == 30  # 12:00 summer time
    assert S.parse_observations(_xml("2026-06-10T09:00:00Z", "NaN")) == {}


def test_cloud_cover_is_read_in_eighths():
    S = _sunshine()
    days = S.parse_cloud(
        _cloud_xml("2026-06-10T09:00:00Z", "2.0") + _cloud_xml("2026-06-10T09:10:00Z", "9.0")
        + _cloud_xml("2026-06-10T09:20:00Z", "NaN")
    )
    totals, counts = days[date(2026, 6, 10)]
    assert totals[24] == 10 and counts[24] == 2  # fog (9) counts as fully covered


def _full(seconds_per_slot=0.0):
    return ([seconds_per_slot] * 48, [30] * 48)


def test_slot_shares_keep_the_slot_grid():
    S = _sunshine()
    seconds, minutes = _full()
    seconds[16] = 1800  # 08:00, all sun
    seconds[17] = 900  # 08:30, half
    seconds[46] = 5000  # 23:00, capped
    encoded = S.encode_shares(S.slot_shares(date(2026, 6, 10), (seconds, minutes), None))
    assert len(encoded) == S.SLOT_COUNT
    assert encoded[0] == "a" and encoded[1] == "5" and encoded[30] == "a"


def test_sun_altitude_is_about_right():
    S = _sunshine()
    from datetime import datetime

    noon = S.sun_altitude(datetime(2026, 6, 21, 13, 20, tzinfo=S.HELSINKI_TZ))
    assert 52 < noon < 54.5
    assert S.sun_altitude(datetime(2026, 6, 21, 1, 20, tzinfo=S.HELSINKI_TZ)) < 0
    assert 5 < S.sun_altitude(datetime(2026, 12, 21, 12, 20, tzinfo=S.HELSINKI_TZ)) < 8


def test_cloud_cover_fills_only_the_sensor_gaps():
    S = _sunshine()
    day = date(2026, 6, 10)
    seconds, minutes = _full(1800.0)
    for half_hour in (24, 25, 45):  # 12:00, 12:30 and 22:30 lost
        seconds[half_hour], minutes[half_hour] = 0.0, 0
    minutes[26], seconds[26] = 20, 600.0  # 13:00 partly lost: 10 sunny minutes of the 20 seen
    cloud = ([0.0] * 48, [0] * 48)
    cloud[0][24], cloud[1][24] = 6.0, 3  # 2 oktas on average
    cloud[0][20], cloud[1][20] = 24.0, 3  # overcast at 10:00, but the sensor saw sun
    shares = S.slot_shares(day, (seconds, minutes), cloud)
    assert shares[20 - 16] == 1.0  # the sensor wins where it has readings
    assert shares[24 - 16] == 0.75  # filled from cloud cover
    assert shares[25 - 16] is None  # neither source
    assert shares[26 - 16] == 0.5  # scaled to the minutes the sensor saw
    assert shares[45 - 16] == 0.0  # the sun is down at 22:30 in June's last light
    assert S.has_gap(day, (seconds, minutes)) and not S.has_gap(day, _full())


def test_unsettled_slots_are_not_gaps():
    S = _sunshine()
    from datetime import datetime

    day = date(2026, 6, 10)
    seconds, minutes = [0.0] * 48, [0] * 48
    for half_hour in range(0, 26):  # readings up to 13:00
        seconds[half_hour], minutes[half_hour] = 900.0, 30
    seconds[26], minutes[26] = 300.0, 10  # 13:00 still arriving
    now = datetime(2026, 6, 10, 13, 12, tzinfo=S.HELSINKI_TZ)
    assert not S.has_gap(day, (seconds, minutes), now)
    shares = S.slot_shares(day, (seconds, minutes), None, now)
    assert shares[25 - 16] == 0.5 and shares[26 - 16] == 300 / 1800 and shares[27 - 16] is None
    # Two hours on, 13:00 has settled and its missing readings are a gap.
    assert S.has_gap(day, (seconds, minutes), now.replace(hour=15))


def _stub(S, days, cloud=None):
    S.fetch_observations = lambda first, last: {d: v for d, v in days.items() if first <= d <= last}
    S.fetch_cloud = lambda first, last: {d: v for d, v in (cloud or {}).items() if first <= d <= last}


def test_extend_history_adds_only_finished_days(tmp_path):
    S = _sunshine()
    yesterday = S.today() - timedelta(days=1)
    path = tmp_path / "sunshine.csv"
    path.write_text(f"{yesterday - timedelta(days=2)},{'0' * 31}\n")
    _stub(S, {yesterday - timedelta(days=1): _full(), yesterday: _full(), S.today(): _full()})
    assert S.extend_history(path) == 2
    assert max(S.read_history(path)) == yesterday.isoformat()
    assert S.extend_history(path) == 0


def _outage():
    seconds, minutes = _full()
    for half_hour in range(16, 47):  # nothing from the sensor between 08:00 and 23:30
        minutes[half_hour] = 0
    return seconds, minutes


def test_extend_history_retries_when_both_sources_are_out(tmp_path):
    S = _sunshine()
    yesterday = S.today() - timedelta(days=1)
    path = tmp_path / "sunshine.csv"
    path.write_text(f"{yesterday - timedelta(days=3)},{'0' * 31}\n")
    _stub(S, {
        yesterday - timedelta(days=2): _full(),
        yesterday - timedelta(days=1): _outage(),
        yesterday: _full(),
    })
    assert S.extend_history(path) == 1
    assert max(S.read_history(path)) == (yesterday - timedelta(days=2)).isoformat()


def test_extend_history_fills_an_outage_from_cloud_cover(tmp_path):
    S = _sunshine()
    yesterday = S.today() - timedelta(days=1)
    path = tmp_path / "sunshine.csv"
    path.write_text(f"{yesterday - timedelta(days=2)},{'0' * 31}\n")
    clear_sky = ([0.0] * 48, [3] * 48)
    _stub(S, {yesterday - timedelta(days=1): _outage(), yesterday: _full()},
          cloud={yesterday - timedelta(days=1): clear_sky})
    assert S.extend_history(path) == 2
    filled = S.read_history(path)[(yesterday - timedelta(days=1)).isoformat()]
    # Clear sky wherever the sun was up; never a made-up value at night.
    assert set(filled) <= {"0", "a"} and len(filled) == S.SLOT_COUNT


def test_stored_history_is_complete():
    S = _sunshine()
    history = S.read_history()
    days = sorted(date.fromisoformat(d) for d in history)
    assert days[0] == date(2026, 1, 1)
    assert all(b - a == timedelta(days=1) for a, b in zip(days, days[1:]))
    assert all(len(v) == S.SLOT_COUNT for v in history.values())
