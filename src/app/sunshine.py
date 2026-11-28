"""Measured sunshine from the Finnish Meteorological Institute (FMI).

Kept free of the rest of the app's imports so the nightly job only needs httpx.
Each day is stored as one base-11 digit per half-hour slot, 08:00 to 23:00: the
share of that slot with sun, in tenths.

The sunshine sensor is at Kumpula, 4 km from the centre. When it has a gap, the
slot is filled from the cloud cover observed at Kaisaniemi, in the centre: a
coarser reading, used only where the sensor has none.
"""

from __future__ import annotations

import math
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

HISTORY_PATH = Path(__file__).resolve().parents[2] / "data" / "weather" / "sunshine.csv"
HELSINKI_TZ = ZoneInfo("Europe/Helsinki")

WFS_URL = "https://opendata.fmi.fi/wfs"
STORED_QUERY = "fmi::observations::radiation::simple"
KUMPULA_STATION = 101004
CLOUD_QUERY = "fmi::observations::weather::simple"
KAISANIEMI_STATION = 100971
CHUNK_DAYS = 6  # FMI allows 168 hours per request; a Helsinki day spills into the UTC day before

SLOT_COUNT = 31
FIRST_SLOT = 16  # index of 08:00 among the day's 48 half hours
SLOT_SECONDS = 1800
DIGITS = "0123456789a"
# A half hour with fewer sensor minutes than this is a gap, filled from cloud cover.
MIN_SENSOR_MINUTES = 20
# The newest slots are still arriving from FMI, so they are not treated as gaps yet.
SETTLE_MINUTES = 60
# Below this the sensor reads no sunshine even under a clear sky.
MIN_SUN_ALTITUDE_DEG = 3.0
CENTRE_LAT, CENTRE_LON = 60.17, 24.94
OKTAS = 8.0  # cloud cover comes in eighths; 9 means the sky is hidden by fog

# One half hour's observations: (sunny seconds or summed oktas, how many readings).
HalfHours = tuple[list[float], list[int]]


def _pattern(parameter: str) -> re.Pattern:
    return re.compile(
        r"<BsWfs:Time>([^<]*)</BsWfs:Time>\s*"
        rf"<BsWfs:ParameterName>{parameter}</BsWfs:ParameterName>\s*"
        r"<BsWfs:ParameterValue>([^<]*)<"
    )


_OBSERVATION = _pattern("SUND_1MIN")
_CLOUD = _pattern("n_man")


def today() -> date:
    return datetime.now(HELSINKI_TZ).date()


def _by_half_hour(readings: list[tuple[str, str]], cap: float | None = None) -> dict[date, HalfHours]:
    days: dict[date, HalfHours] = {}
    for stamp, value in readings:
        if value == "NaN":
            continue
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(HELSINKI_TZ)
        totals, counts = days.setdefault(moment.date(), ([0.0] * 48, [0] * 48))
        half_hour = moment.hour * 2 + (moment.minute >= 30)
        totals[half_hour] += float(value) if cap is None else min(float(value), cap)
        counts[half_hour] += 1
    return days


def parse_observations(xml: str) -> dict[date, HalfHours]:
    """Per Helsinki day: sunny seconds in each of 48 half hours, and minutes seen in each."""
    return _by_half_hour(_OBSERVATION.findall(xml))


def parse_cloud(xml: str) -> dict[date, HalfHours]:
    """Per Helsinki day: summed cloud cover (oktas) in each of 48 half hours, and readings in each."""
    return _by_half_hour(_CLOUD.findall(xml), cap=OKTAS)


def sun_altitude(moment: datetime) -> float:
    """Height of the sun over Helsinki in degrees, good to about half a degree."""
    utc = moment.astimezone(timezone.utc)
    day = utc.timetuple().tm_yday
    declination = math.radians(23.44) * math.sin(2 * math.pi * (284 + day) / 365)
    b = 2 * math.pi * (day - 81) / 364
    equation_of_time = 9.87 * math.sin(2 * b) - 7.53 * math.cos(b) - 1.5 * math.sin(b)  # minutes
    solar_hours = utc.hour + utc.minute / 60 + CENTRE_LON / 15 + equation_of_time / 60
    hour_angle = math.radians(15 * (solar_hours - 12))
    latitude = math.radians(CENTRE_LAT)
    return math.degrees(math.asin(
        math.sin(latitude) * math.sin(declination)
        + math.cos(latitude) * math.cos(declination) * math.cos(hour_angle)
    ))


def _settled_slots(day: date, now: datetime | None) -> int:
    """How many of the day's stored slots ended long enough ago to be final."""
    if now is None:
        return SLOT_COUNT
    first = datetime(day.year, day.month, day.day, FIRST_SLOT // 2, tzinfo=HELSINKI_TZ)
    done = (now - timedelta(minutes=SETTLE_MINUTES) - first).total_seconds() // SLOT_SECONDS
    return int(max(0, min(SLOT_COUNT, done)))


def slot_shares(
    day: date, sensor: HalfHours | None, cloud: HalfHours | None, now: datetime | None = None
) -> list[float | None]:
    """Share of each stored slot with sun; None where nothing is known.

    The sunshine sensor decides wherever it covered the slot. A gap is filled
    from cloud cover, or with zero when the sun was too low to register anyway.
    Slots that have not settled by `now` keep whatever the sensor has so far.
    """
    settled = _settled_slots(day, now)
    shares: list[float | None] = []
    for slot in range(SLOT_COUNT):
        half_hour = FIRST_SLOT + slot
        start = datetime(day.year, day.month, day.day, half_hour // 2, 30 * (half_hour % 2), tzinfo=HELSINKI_TZ)
        seconds, minutes = (sensor[0][half_hour], sensor[1][half_hour]) if sensor else (0.0, 0)
        if minutes >= MIN_SENSOR_MINUTES:
            shares.append(min(seconds / (minutes * 60), 1.0))
        elif slot >= settled:
            shares.append(min(seconds / SLOT_SECONDS, 1.0) if minutes else None)
        elif sun_altitude(start + timedelta(seconds=SLOT_SECONDS / 2)) < MIN_SUN_ALTITUDE_DEG:
            shares.append(0.0)
        elif cloud and cloud[1][half_hour]:
            shares.append(1.0 - cloud[0][half_hour] / cloud[1][half_hour] / OKTAS)
        else:
            shares.append(None)
    return shares


def has_gap(day: date, sensor: HalfHours | None, now: datetime | None = None) -> bool:
    """Whether a settled, sunlit slot of the day lacks sensor readings."""
    return any(share is None for share in slot_shares(day, sensor, None, now)[: _settled_slots(day, now)])


def encode_shares(shares: list[float | None]) -> str:
    return "".join(DIGITS[round((share or 0.0) * 10)] for share in shares)


def _fetch(query: str, station: int, parameter: str, parse, first: date, last: date) -> dict[date, HalfHours]:
    found: dict[date, HalfHours] = {}
    with httpx.Client(timeout=240.0, follow_redirects=True) as client:
        start = first
        while start <= last:
            end = min(start + timedelta(days=CHUNK_DAYS - 1), last)
            response = client.get(
                WFS_URL,
                params={
                    "service": "WFS",
                    "version": "2.0.0",
                    "request": "getFeature",
                    "storedquery_id": query,
                    "fmisid": station,
                    "parameters": parameter,
                    # A Helsinki day begins on the previous UTC date.
                    "starttime": f"{start - timedelta(days=1)}T21:00:00Z",
                    "endtime": f"{end}T23:59:00Z",
                },
            )
            response.raise_for_status()
            for day, observed in parse(response.text).items():
                if start <= day <= end:  # the request's edges hold slivers of other days
                    found[day] = observed
            start = end + timedelta(days=1)
    return found


def fetch_observations(first: date, last: date) -> dict[date, HalfHours]:
    """Sunshine sensor readings for the Helsinki days first..last, inclusive."""
    return _fetch(STORED_QUERY, KUMPULA_STATION, "SUND_1MIN", parse_observations, first, last)


def fetch_cloud(first: date, last: date) -> dict[date, HalfHours]:
    """Cloud cover readings for the Helsinki days first..last, inclusive."""
    return _fetch(CLOUD_QUERY, KAISANIEMI_STATION, "n_man", parse_cloud, first, last)


def observed_shares(first: date, last: date, now: datetime | None = None) -> dict[date, list[float | None]]:
    """Sun share per stored slot for each day first..last, from the sensor and,
    for the days where it has gaps, from cloud cover."""
    sensor = fetch_observations(first, last)
    days = [first + timedelta(days=k) for k in range((last - first).days + 1)]
    gaps = [day for day in days if has_gap(day, sensor.get(day), now)]
    cloud: dict[date, HalfHours] = {}
    if gaps:
        try:
            cloud = fetch_cloud(min(gaps), max(gaps))
        except httpx.HTTPError as error:  # the sensor's readings still stand
            print(f"Could not fetch cloud cover for the sunshine gaps: {error}", file=sys.stderr)
    return {day: slot_shares(day, sensor.get(day), cloud.get(day), now) for day in days}


def read_history(path: Path = HISTORY_PATH) -> dict[str, str]:
    """{ISO date: slot digits} for every stored day."""
    if not path.exists():
        return {}
    return dict(line.split(",") for line in path.read_text().split())


def first_missing_day(history: dict[str, str]) -> date:
    if history:
        return date.fromisoformat(max(history)) + timedelta(days=1)
    return date(today().year, 1, 1)


def recent_days(history: dict[str, str]) -> dict[str, str]:
    """Every day after the stored history, including today so far."""
    first = first_missing_day(history)
    if first > today():
        return {}
    shares = observed_shares(first, today(), now=datetime.now(HELSINKI_TZ))
    return {
        day.isoformat(): encode_shares(slots)
        for day, slots in shares.items()
        if any(share is not None for share in slots)
    }


def extend_history(path: Path = HISTORY_PATH) -> int:
    """Append finished days to the history and return how many were added.

    Stops at the first day with a slot that neither the sensor nor the cloud
    cover accounts for, so an outage of both is retried on the next run instead
    of being stored as a day without sun.
    """
    history = read_history(path)
    first = first_missing_day(history)
    last = today() - timedelta(days=1)
    if first > last:
        return 0
    shares = observed_shares(first, last)
    added = 0
    day = first
    while day <= last and all(share is not None for share in shares[day]):
        history[day.isoformat()] = encode_shares(shares[day])
        added += 1
        day += timedelta(days=1)
    if added:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(f"{k},{history[k]}\n" for k in sorted(history)))
    return added
