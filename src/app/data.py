"""Pure, importable data layer for Terracer.

Zero Shiny imports so every function here is unit-testable without launching a
server. All data paths resolve relative to this file (robust to the cwd).

The app is one client-side page: everything it needs is bundled once by
`payload_json` and all interaction then happens in the browser.
"""

from __future__ import annotations

import json
import os
import sys
import warnings
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import geopandas as gpd
import pandas as pd
import shapely
from pysolar.solar import get_altitude, get_azimuth

# Import the sibling module whether loaded as a script, a module or by file path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import sunshine  # noqa: E402

# TERRACER_DATA_DIR points the app at another data set (for example a test fixture).
DATA_DIR = Path(os.environ.get("TERRACER_DATA_DIR") or Path(__file__).resolve().parents[2] / "data")
HELSINKI_TZ = ZoneInfo("Europe/Helsinki")

# Sampling grid: half-hourly, 08:00..23:00 inclusive (minutes from midnight).
SLOT_START_MIN = 8 * 60
SLOT_END_MIN = 23 * 60
SLOT_STEP_MIN = 30
SLOT_MINUTES = tuple(range(SLOT_START_MIN, SLOT_END_MIN + 1, SLOT_STEP_MIN))  # 31 slots

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")  # index = Mon=0..Sun=6

# Cluster centroid (verified): lon 24.9515 / lat 60.1836.
CENTER_LON = 24.9515
CENTER_LAT = 60.1836

# The projected CRS the map geometry is expressed in (GK25FIN).
MAP_CRS = "EPSG:3879"

# Search window for the day's highest sun, in minutes from midnight.
_PEAK_SEARCH = range(10 * 60, 16 * 60, 10)

# Sun fractions are sent as one base-11 digit per slot (tenths, rounded down).
_FRACTION_DIGITS = "0123456789a"


def load_terraces() -> gpd.GeoDataFrame:
    """All terraces (EPSG:4326) with `week_hours` parsed from `hours_json`:
    {weekday Mon=0..Sun=6: (open_min, close_min) or None}, and `hours_known`,
    False when `hours_json` is missing or empty."""
    gdf = gpd.read_file(DATA_DIR / "terraces.geojson")
    gdf = gdf.set_crs("EPSG:4326") if gdf.crs is None else gdf.to_crs("EPSG:4326")
    gdf["id"] = gdf["id"].astype(str)
    raw = gdf["hours_json"] if "hours_json" in gdf else pd.Series([None] * len(gdf), index=gdf.index)
    raw = raw.astype(object).where(raw.notna(), "")
    gdf["week_hours"] = raw.apply(_parse_week_hours)
    gdf["hours_known"] = raw.apply(_hours_known)
    return gdf


def load_shadows() -> pd.DataFrame:
    """Shadow table with a tz-aware Europe/Helsinki datetime column."""
    df = pd.read_parquet(DATA_DIR / "shadows" / "terrace_shadows.parquet")
    df["datetime"] = pd.to_datetime(df["datetime"])
    if df["datetime"].dt.tz is None:
        df["datetime"] = df["datetime"].dt.tz_localize(HELSINKI_TZ)
    else:
        df["datetime"] = df["datetime"].dt.tz_convert(HELSINKI_TZ)
    df["terrace_id"] = df["terrace_id"].astype(str)
    df["sun_fraction"] = df["sun_fraction"].astype(float)
    return df


def load_blocks() -> gpd.GeoDataFrame:
    """Building footprints with mesh-measured heights (see build_city_blocks)."""
    return gpd.read_parquet(DATA_DIR / "processed" / "city_blocks.parquet").to_crs(MAP_CRS)


def load_roads() -> gpd.GeoDataFrame:
    """Street centrelines with a drawn width in metres (see fetch_map_base)."""
    return gpd.read_parquet(DATA_DIR / "processed" / "map_roads.parquet").to_crs(MAP_CRS)


def load_water() -> gpd.GeoDataFrame:
    """Sea and inland water polygons (see fetch_map_base)."""
    return gpd.read_parquet(DATA_DIR / "processed" / "map_water.parquet").to_crs(MAP_CRS)


def load_rails() -> gpd.GeoDataFrame:
    """Railway and above-ground metro tracks, one line each (see fetch_map_base)."""
    return gpd.read_parquet(DATA_DIR / "processed" / "map_rails.parquet").to_crs(MAP_CRS)


def load_trees() -> pd.DataFrame:
    """Tree positions (EPSG:3879) and crown radii in metres (see fetch_trees).
    Empty when the file is missing: the map then draws no trees."""
    path = DATA_DIR / "processed" / "map_trees.parquet"
    if not path.exists():
        return pd.DataFrame({"x": [], "y": [], "r": []})
    return pd.read_parquet(path)


def load_terrace_centres() -> pd.DataFrame:
    """Mean position (EPSG:3879) of the points each terrace was ray cast from.
    These sit on the terrace itself, while the bar's own point is often on the roof."""
    points = pd.read_parquet(DATA_DIR / "shadows" / "terrace_points.parquet")
    projected = gpd.GeoSeries(gpd.points_from_xy(points["lon"], points["lat"]), crs="EPSG:4326").to_crs(MAP_CRS)
    points = points.assign(x=projected.x, y=projected.y, terrace_id=points["terrace_id"].astype(str))
    return points.groupby("terrace_id")[["x", "y"]].mean()


def _parse_week_hours(value) -> dict:
    """JSON string {"Mon": [open_min, close_min] or null, ...} ->
    {weekday_idx: (open_min, close_min) or None}. Missing/invalid -> all None."""
    out = {i: None for i in range(7)}
    if not value or not isinstance(value, str):
        return out
    try:
        data = json.loads(value)
    except (ValueError, TypeError):
        return out
    for i, day in enumerate(_WEEKDAYS):
        v = data.get(day)
        if isinstance(v, (list, tuple)) and len(v) == 2 and v[0] is not None:
            close = int(v[1]) if v[1] is not None else None
            out[i] = (int(v[0]), close)
    return out


def _hours_known(value) -> bool:
    """False when a venue's hours are missing or empty. That differs from a
    week of nulls, which means closed all week."""
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        data = json.loads(value)
    except (ValueError, TypeError):
        return False
    return isinstance(data, dict) and any(day in data for day in _WEEKDAYS)


def _effective_close(opens_min: int, closes_min: int | None) -> int:
    """Closing minute clamped into a same-day frame for our 08:00–23:00 window.

    A close that is <= open means it crosses midnight (e.g. opens 16:00, closes
    02:00) -> treat as open through end of day. Unknown close -> end of day.
    """
    if closes_min is None or closes_min < 0 or closes_min <= opens_min:
        return 24 * 60
    return closes_min


def sun_az_alt(dt: datetime) -> tuple[float, float]:
    """(azimuth, altitude) of the sun over the terrace cluster at `dt`, in
    degrees. Azimuth is clockwise from north, altitude is negative when the sun
    is down: the same convention used to compute the shadow data."""
    with warnings.catch_warnings():
        # pysolar warns about leap seconds after 2023; irrelevant here.
        warnings.simplefilter("ignore")
        az = float(get_azimuth(CENTER_LAT, CENTER_LON, dt))
        alt = float(get_altitude(CENTER_LAT, CENTER_LON, dt))
    return az % 360.0, alt


def _at(day: date, minutes: int) -> datetime:
    return datetime(day.year, day.month, day.day, minutes // 60, minutes % 60, tzinfo=HELSINKI_TZ)


def peak_sun(day: date) -> tuple[float, int]:
    """(altitude, minutes from midnight) of the day's highest sun. The app's
    colours are scaled to this, so every season gets its full range."""
    altitude, minutes = max((sun_az_alt(_at(day, m))[1], m) for m in _PEAK_SEARCH)
    return round(altitude, 2), minutes


def _encode_fractions(values) -> str:
    return "".join(_FRACTION_DIGITS[int(float(v) * 10 + 1e-6)] for v in values)


def _local(x: float, y: float, origin: tuple[float, float]) -> list[int]:
    return [round(x - origin[0]), round(y - origin[1])]


def _deltas(points, cursor: list[int]) -> list[int]:
    """Points as steps from the previous point. The cursor carries across
    features, so a layer decodes with one running position."""
    out = []
    for x, y in points:
        out += [x - cursor[0], y - cursor[1]]
        cursor[0], cursor[1] = x, y
    return out


def decode_layer(flat: list[int], head: int, rings_per_feature: bool = False) -> list:
    """Inverse of the map encoding, for tests and tools: [(header values, [ring, ...])].
    Each feature is `head` header values, then (with `rings_per_feature`) a ring
    count, then per ring a point count and that many delta-coded points."""
    out, k, x, y = [], 0, 0, 0
    while k < len(flat):
        values = flat[k : k + head]
        k += head
        count = 1
        if rings_per_feature:
            count, k = flat[k], k + 1
        rings = []
        for _ in range(count):
            n, k = flat[k], k + 1
            ring = []
            for _ in range(n):
                x, y = x + flat[k], y + flat[k + 1]
                k += 2
                ring.append((x, y))
            rings.append(ring)
        out.append((values, rings))
    return out


@lru_cache(maxsize=1)
def _origin() -> tuple[float, float]:
    """South-west corner of every listed venue in EPSG:3879; all map metres count from here."""
    x0, y0 = load_terraces().to_crs(MAP_CRS).total_bounds[:2]
    return float(x0), float(y0)


def _projected(lon: float, lat: float) -> tuple[float, float]:
    point = gpd.GeoSeries(gpd.points_from_xy([lon], [lat]), crs="EPSG:4326").to_crs(MAP_CRS).iloc[0]
    return point.x, point.y


def _warn(message: str) -> None:
    print(f"Warning: {message}", file=sys.stderr)


def _sun_tables(shadows: pd.DataFrame) -> dict:
    """{day: DataFrame terrace_id x SLOT_MINUTES of sun fractions, NaN where missing}."""
    tables = {}
    for day, group in shadows.groupby("day"):
        table = group.pivot_table(index="terrace_id", columns="minutes", values="sun_fraction", aggfunc="first")
        tables[day] = table.reindex(columns=list(SLOT_MINUTES))
    return tables


@lru_cache(maxsize=1)
def build_payload() -> dict:
    """What the page needs to show the table at once, in metres from `origin`.
    The map geometry is separate (`build_map`) so it can load after first paint."""
    terraces = load_terraces().to_crs(MAP_CRS)
    origin = _origin()
    shadows = load_shadows()
    shadows["day"] = shadows["datetime"].dt.date
    shadows["minutes"] = shadows["datetime"].dt.hour * 60 + shadows["datetime"].dt.minute
    tables = _sun_tables(shadows)
    complete = set.intersection(*(set(t.index[t.notna().all(axis=1)]) for t in tables.values()))

    centres = load_terrace_centres()
    bars = []
    for _, row in terraces.iterrows():
        # A venue list that runs ahead of the shadow tables must not take the page down.
        if row["id"] not in centres.index or row["id"] not in complete:
            _warn(f"skipping {row['name']} ({row['id']}): no complete rows in the shadow tables")
            continue
        centre = centres.loc[row["id"]]
        x, y = _local(centre["x"], centre["y"], origin)
        bar = {"id": row["id"], "n": row["name"], "x": x, "y": y}
        if row["hours_known"]:
            hours = []
            for weekday in range(7):
                span = row["week_hours"][weekday]
                hours.append(None if span is None else [span[0], _effective_close(*span)])
            bar["h"] = hours
        else:
            # Unknown hours count as open all day, so the sun still shows.
            bar["h"] = [[0, 24 * 60]] * 7
            bar["u"] = 1
        bars.append(bar)

    dates = []
    for day, table in tables.items():
        altitude, minutes = peak_sun(day)
        dates.append(
            {
                "doy": day.timetuple().tm_yday,
                "utc": int(_at(day, 12 * 60).utcoffset().total_seconds() / 3600),
                "noon": altitude,
                "noonT": minutes,
                "sun": [[round(v, 1) for v in sun_az_alt(_at(day, m))] for m in SLOT_MINUTES],
                # One string per bar, in the order of `bars`.
                "s": [_encode_fractions(table.loc[b["id"]].values) for b in bars],
            }
        )

    x0, y0, x1, y1 = build_map()["bounds"]
    xs = [b["x"] for b in bars] + [x0, x1]
    ys = [b["y"] for b in bars] + [y0, y1]
    return {
        "origin": [round(origin[0]), round(origin[1])],
        "centre": _local(*_projected(CENTER_LON, CENTER_LAT), origin),
        "slots": list(SLOT_MINUTES),
        "bounds": [min(xs), min(ys), max(xs), max(ys)],
        "bars": bars,
        "dates": dates,
        "sunshine": sunshine.read_history(),
    }


def _spatial_order(features, first_point):
    """Nearby features next to each other, so the deltas between them stay short."""
    return sorted(features, key=lambda f: (first_point(f)[1] // 250, first_point(f)[0]))


def _land_along_north_edge(water: list, bounds: list[int], shortest: int = 20) -> list[list[int]]:
    """[west, east] stretches of the map's north edge that are land, not water.
    The city carries on to the north, so the page draws land beyond them."""
    x0, _, x1, y1 = bounds
    edge = shapely.LineString([(x0, y1 - 2), (x1, y1 - 2)])  # just inside the edge
    # Rounded to whole metres a ring can cross itself, so each is repaired first.
    wet = shapely.union_all([shapely.make_valid(shapely.Polygon(rings[0], rings[1:])) for rings in water if rings])
    dry = edge.difference(wet)
    parts = [part for part in getattr(dry, "geoms", [dry]) if part.geom_type == "LineString" and part.length >= shortest]
    return sorted([round(part.coords[0][0]), round(part.coords[-1][0])] for part in parts)


@lru_cache(maxsize=1)
def build_map() -> dict:
    """Map geometry as flat integer arrays of delta-coded metres from `origin`:
    blocks [height, n, points...], roads [width, n, points...],
    rails [n, points...], water [ring count, then per ring n, points...].
    `north` lists the land stretches of the north edge as [west, east]."""
    origin = _origin()

    footprints = load_blocks()
    blocks = []
    for height, geometry in zip(footprints["height"], footprints.geometry):
        for part in getattr(geometry, "geoms", [geometry]):
            ring = [tuple(_local(x, y, origin)) for x, y in part.exterior.coords[:-1]]
            if len(ring) >= 3:
                blocks.append((round(float(height)), ring))
    blocks = _spatial_order(blocks, lambda f: f[1][0])

    roads_gdf = load_roads()
    roads = [
        (int(width), [tuple(_local(x, y, origin)) for x, y in line.coords])
        for width, line in zip(roads_gdf["width"], roads_gdf.geometry)
    ]
    roads = _spatial_order([r for r in roads if len(r[1]) >= 2], lambda f: f[1][0])

    rails = [[tuple(_local(x, y, origin)) for x, y in line.coords] for line in load_rails().geometry]
    rails = _spatial_order([line for line in rails if len(line) >= 2], lambda line: line[0])

    water = []
    for polygon in load_water().geometry:
        for part in getattr(polygon, "geoms", [polygon]):
            rings = [[tuple(_local(x, y, origin)) for x, y in ring.coords[:-1]] for ring in [part.exterior, *part.interiors]]
            water.append([ring for ring in rings if len(ring) >= 3])

    cursor = [0, 0]
    flat_blocks = []
    for height, ring in blocks:
        flat_blocks += [height, len(ring), *_deltas(ring, cursor)]
    cursor = [0, 0]
    flat_roads = []
    for width, line in roads:
        flat_roads += [width, len(line), *_deltas(line, cursor)]
    cursor = [0, 0]
    flat_rails = []
    for line in rails:
        flat_rails += [len(line), *_deltas(line, cursor)]
    cursor = [0, 0]
    flat_water = []
    for rings in water:
        flat_water.append(len(rings))
        for ring in rings:
            flat_water += [len(ring), *_deltas(ring, cursor)]

    # Streets and water are clipped to the map's box, so their extent is that
    # box: it reaches the sea at the edges instead of stopping at the last
    # building, and ignores the few footprints that straddle the edge.
    drawn = [line for _, line in roads] + [ring for rings in water for ring in rings] or [ring for _, ring in blocks]
    xs = [p[0] for ring in drawn for p in ring]
    ys = [p[1] for ring in drawn for p in ring]
    bounds = [min(xs), min(ys), max(xs), max(ys)]
    return {
        "bounds": bounds,
        "north": _land_along_north_edge(water, bounds),
        "blocks": flat_blocks,
        "roads": flat_roads,
        "rails": flat_rails,
        "water": flat_water,
    }


# Trees are sent three characters each: column and row inside a 64 m cell,
# then the crown radius in tenths of a metre above 2 m.
TREE_CELL_M = 64
TREE_MIN_RADIUS_M = 2.0
_SIXTY_FOUR = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


@lru_cache(maxsize=1)
def build_trees() -> dict:
    """Trees as `{cell, x0, y0, cols, counts, trees}` in metres from `origin`:
    `counts` holds two characters per cell (row by row from the south-west),
    `trees` three characters per tree in the same cell order."""
    trees = load_trees()
    if trees.empty:
        return {"cell": TREE_CELL_M, "x0": 0, "y0": 0, "cols": 0, "counts": "", "trees": ""}
    origin = _origin()
    x = (trees["x"] - round(origin[0])).round().astype(int)
    y = (trees["y"] - round(origin[1])).round().astype(int)
    x0 = int(x.min() // TREE_CELL_M * TREE_CELL_M)
    y0 = int(y.min() // TREE_CELL_M * TREE_CELL_M)
    col, row = (x - x0) // TREE_CELL_M, (y - y0) // TREE_CELL_M
    cols, rows = int(col.max()) + 1, int(row.max()) + 1
    radius = ((trees["r"] - TREE_MIN_RADIUS_M) * 10).round().clip(0, 63).astype(int)
    frame = pd.DataFrame({"cell": row * cols + col, "u": (x - x0) % TREE_CELL_M, "v": (y - y0) % TREE_CELL_M, "r": radius})
    counts = [0] * (cols * rows)
    chars = []
    for cell, group in frame.groupby("cell", sort=True):
        group = group.iloc[: 64 * 64 - 1]  # two characters hold the count
        counts[cell] = len(group)
        chars += [_SIXTY_FOUR[u] + _SIXTY_FOUR[v] + _SIXTY_FOUR[r] for u, v, r in zip(group["u"], group["v"], group["r"])]
    return {
        "cell": TREE_CELL_M,
        "x0": x0,
        "y0": y0,
        "cols": cols,
        "counts": "".join(_SIXTY_FOUR[n // 64] + _SIXTY_FOUR[n % 64] for n in counts),
        "trees": "".join(chars),
    }


def decode_trees(packed: dict) -> list[tuple[int, int, float]]:
    """Inverse of `build_trees`, for tests and tools: (x, y, radius) per tree."""
    value = {c: i for i, c in enumerate(_SIXTY_FOUR)}
    out, k = [], 0
    for cell in range(len(packed["counts"]) // 2):
        n = value[packed["counts"][2 * cell]] * 64 + value[packed["counts"][2 * cell + 1]]
        cx = packed["x0"] + (cell % packed["cols"]) * packed["cell"]
        cy = packed["y0"] + (cell // packed["cols"]) * packed["cell"]
        for _ in range(n):
            u, v, r = (value[c] for c in packed["trees"][k : k + 3])
            out.append((cx + u, cy + v, TREE_MIN_RADIUS_M + r / 10))
            k += 3
    return out


def _json(value) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def payload_json() -> str:
    """The payload as JSON that is safe to place inside a <script> tag."""
    return _json(build_payload()).replace("</", "<\\/")


def map_json() -> str:
    """The map geometry as JSON, served as a static file next to the page."""
    return _json({k: v for k, v in build_map().items() if k != "bounds"})


def trees_json() -> str:
    """The trees as JSON, for the static file the page fetches after the map."""
    return _json(build_trees())
