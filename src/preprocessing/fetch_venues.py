#!/usr/bin/env python3
"""Add OpenStreetMap venues with a terrace to data/terraces.geojson.

The venues are bars, pubs, beer gardens, restaurants and cafes inside the
covered area (`src/core/area.py`) with evidence of a terrace, recorded in the
`basis` property:

  - `outdoor_seating`: the OSM `outdoor_seating` tag is present and not `no`;
  - `permit`: a City of Helsinki terrace permit matches the venue by name and
    distance (`permit_matching.py`), or a permit polygon for it is still in
    data/terrace_polygons.geojson. A permit is better evidence than the tag,
    so it also brings in venues tagged `outdoor_seating=no`. The permit
    service only lists permits that are currently valid; the polygon on disk
    keeps a venue in the list after its permit lapses for the season.

Run this before `pixi run fetch_polygons`, which attaches the permit polygons
to the venues written here using the same matcher. Permits that match no OSM
venue are printed for review; no venue is invented from a permit name.

Opening hours come from the OSM `opening_hours` tag, read by
`src/core/opening_hours.py`; strings it cannot read faithfully give unknown
hours rather than guessed ones. The OSM `level` tag is carried as a number
(the highest, for a list of levels) so upper-floor terraces can be ray cast
from their floor.

The hand-curated rows already in the file (`source: curated`, or no `source`)
are kept exactly as they are, and an OSM venue at the same place is dropped in
their favour. Rerunning replaces every `source: osm` row; a venue keeps its id
for as long as its OSM id is unchanged.
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import json
import pathlib
import re
import unicodedata
from dataclasses import dataclass, field

import geopandas as gpd
import httpx
import shapely
from shapely.geometry import Point

from src.core.area import CRS as AREA_CRS
from src.core.area import load_area
from src.core.overrides import DEFAULT_OVERRIDES_PATH, load_overrides
from src.core.opening_hours import ROUND_THE_CLOCK, hours_to_json, parse_opening_hours
from src.preprocessing.permit_matching import (
    load_permits,
    match_permits,
    name_similarity,
    normalize_name,
    within_area,
)

DEFAULT_TERRACES_PATH = pathlib.Path("data/terraces.geojson")
DEFAULT_POLYGONS_PATH = pathlib.Path("data/terrace_polygons.geojson")
OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
)
USER_AGENT = "osm-venue-fetch/1.0 (python-httpx)"
AMENITIES = ("bar", "pub", "biergarten", "restaurant", "cafe")

# An OSM venue this close to a curated bar with a similar name is the same place.
CURATED_MATCH_DISTANCE_M = 60.0
CURATED_MATCH_SIMILARITY = 0.55
# A node and a way for the same venue: near-identical name within this distance.
DUPLICATE_DISTANCE_M = 60.0
DUPLICATE_SIMILARITY = 0.9

PROPERTY_ORDER = (
    "id", "name", "address", "maps_url", "amenity", "hours_text", "hours_json", "source", "osm_id", "basis", "level",
)
BASIS_SEATING = "outdoor_seating"
BASIS_PERMIT = "permit"
BASIS_LISTED = "listed"  # by hand, in data/venue_overrides.json


@dataclass
class Venue:
    osm_id: str
    name: str
    amenity: str
    lon: float
    lat: float
    tags: dict
    seated: bool = False  # outdoor_seating present and not "no"
    x: float = 0.0  # EPSG:3879, for distances
    y: float = 0.0
    hours_json: str | None = None
    hours_notes: list[str] = field(default_factory=list)
    hours_reason: str | None = None
    also_osm_ids: list[str] = field(default_factory=list)  # collapsed duplicates
    basis: str | None = None
    address: str | None = None  # set by hand, in place of OSM's address tags

    @property
    def all_osm_ids(self) -> list[str]:
        return [self.osm_id, *self.also_osm_ids]


def overpass_query(
    bbox: tuple[float, float, float, float], timeout_s: int = 120, also: frozenset[str] = frozenset()
) -> str:
    """bbox is (south, west, north, east) in degrees.

    Every named venue of the right kind, whatever its `outdoor_seating` tag:
    a terrace permit can vouch for a venue nobody tagged. `also` names
    elements (`way/123`) to fetch wherever they are.
    """
    s, w, n, e = bbox
    amenity = "|".join(AMENITIES)
    extra = "".join(f"  {kind}(id:{number});\n" for kind, number in sorted(item.split("/") for item in also))
    return (
        f"[out:json][timeout:{timeout_s}];\n"
        "(\n"
        f'  nwr["amenity"~"^({amenity})$"]["name"]'
        f"({s:.6f},{w:.6f},{n:.6f},{e:.6f});\n"
        f"{extra}"
        ");\n"
        "out center tags;\n"
    )


# A mirror this far behind the newest OpenStreetMap data is passed over while
# another mirror can still answer.
FRESH_WITHIN = dt.timedelta(days=2)


def _data_time(payload: dict) -> dt.datetime | None:
    stamp = (payload.get("osm3s") or {}).get("timestamp_osm_base")
    try:
        return dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None


def fetch_overpass(query: str) -> dict:
    """The answer of the first mirror whose data is current.

    Mirrors hold different snapshots of OpenStreetMap, and one can lag by
    months: venues then vanish and old names come back without any error. So
    each answer's data time is read, a stale one is kept only as a last resort,
    and the time of the data used is printed.
    """
    errors = []
    stale: tuple[dt.datetime, str, dict] | None = None
    now = dt.datetime.now(dt.timezone.utc)
    headers = {"User-Agent": USER_AGENT}
    with httpx.Client(timeout=180.0, follow_redirects=True, headers=headers) as client:
        for endpoint in OVERPASS_ENDPOINTS:
            try:
                response = client.post(endpoint, data={"data": query})
                response.raise_for_status()
                payload = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                errors.append(f"{endpoint}: {exc}")
                print(f"Overpass endpoint failed, trying the next: {errors[-1]}")
                continue
            # Overpass reports query timeouts inside a 200 response.
            if "remark" in payload and "error" in str(payload["remark"]).lower():
                errors.append(f"{endpoint}: {payload['remark']}")
                continue
            when = _data_time(payload)
            if when is not None and now - when <= FRESH_WITHIN:
                print(f"Fetched {len(payload.get('elements', []))} elements from {endpoint}, data as of {when:%Y-%m-%d %H:%M} UTC")
                return payload
            print(f"{endpoint} answered with data as of {when:%Y-%m-%d} (stale), trying the next" if when else f"{endpoint} gave no data time, trying the next")
            if when is not None and (stale is None or when > stale[0]):
                stale = (when, endpoint, payload)
    if stale is not None:
        when, endpoint, payload = stale
        print(f"WARNING: no mirror has current data. Using {endpoint}, data as of {when:%Y-%m-%d}: anything added or changed since then is missing.")
        return payload
    raise RuntimeError("Every Overpass endpoint failed:\n  " + "\n  ".join(errors))


def elements_to_venues(elements: list[dict], area, included: frozenset[str] = frozenset()) -> list[Venue]:
    """OSM elements -> named venues of the right kinds inside `area` (EPSG:3879),
    plus the hand-listed `included` ones wherever they are and whatever their
    kind (a bar with a terrace that OSM calls a nightclub).

    All of them, seated or not; `select_venues` decides which have a terrace."""
    venues = []
    for element in elements:
        tags = element.get("tags") or {}
        name = (tags.get("name") or "").strip()
        seating = (tags.get("outdoor_seating") or "").strip().lower()
        osm_id = f"{element['type']}/{element['id']}"
        if not name or (tags.get("amenity") not in AMENITIES and osm_id not in included):
            continue
        if "lat" in element:
            lat, lon = element["lat"], element["lon"]
        elif "center" in element:
            lat, lon = element["center"]["lat"], element["center"]["lon"]
        else:
            continue
        venues.append(
            Venue(
                osm_id=osm_id,
                name=name,
                amenity=tags.get("amenity"),
                lon=float(lon),
                lat=float(lat),
                tags=tags,
                seated=seating not in ("", "no"),
            )
        )
    if not venues:
        return venues
    points = gpd.GeoSeries([Point(v.lon, v.lat) for v in venues], crs="EPSG:4326").to_crs(AREA_CRS)
    inside = points.within(area).values
    kept = []
    for venue, point, keep in zip(venues, points, inside):
        if keep or venue.osm_id in included:
            venue.x, venue.y = float(point.x), float(point.y)
            kept.append(venue)
    return kept


def _distance(a: Venue, x: float, y: float) -> float:
    return float(((a.x - x) ** 2 + (a.y - y) ** 2) ** 0.5)


def _rank(venue: Venue) -> tuple:
    # Prefer the element tagged with outdoor seating, so a venue's evidence
    # (and the element it was listed under before untagged venues were fetched)
    # survives a merge with an untagged twin. Then the element with usable
    # hours, then a node: mappers put nodes at the entrance, while a way's
    # centre can sit in the middle of a building.
    return (
        not venue.seated,
        venue.hours_json is None,
        not venue.tags.get("opening_hours"),
        not venue.osm_id.startswith("node/"),
        venue.osm_id,
    )


def collapse_duplicates(venues: list[Venue]) -> tuple[list[Venue], list[tuple[Venue, Venue, float]]]:
    """Merge OSM elements that describe the same venue (a node and a way)."""
    ordered = sorted(venues, key=_rank)
    kept: list[Venue] = []
    collapsed = []
    for venue in ordered:
        twin = None
        for other in kept:
            distance = _distance(venue, other.x, other.y)
            if distance <= DUPLICATE_DISTANCE_M and _same_name(venue.name, other.name):
                twin = other
                break
        if twin is None:
            kept.append(venue)
        else:
            twin.also_osm_ids.append(venue.osm_id)
            collapsed.append((twin, venue, _distance(venue, twin.x, twin.y)))
    return kept, collapsed


def _same_name(a: str, b: str) -> bool:
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return a.strip().lower() == b.strip().lower()
    # Plain ratio, not name_similarity: its substring rule would fold
    # "Robert's Coffee" into "Robert's Coffee Kamppi".
    return na == nb or difflib.SequenceMatcher(None, na, nb).ratio() >= DUPLICATE_SIMILARITY


@dataclass
class CuratedBar:
    id: str
    name: str
    x: float
    y: float


def curated_bars(features: list[dict]) -> list[CuratedBar]:
    if not features:
        return []
    points = gpd.GeoSeries(
        [shapely.geometry.shape(f["geometry"]) for f in features], crs="EPSG:4326"
    ).to_crs(AREA_CRS)
    return [
        CuratedBar(f["properties"]["id"], f["properties"]["name"], float(p.x), float(p.y))
        for f, p in zip(features, points)
    ]


def drop_curated_matches(venues: list[Venue], curated: list[CuratedBar]):
    """Drop OSM venues that are a curated bar. Returns (kept, merged, near_misses)."""
    kept, merged, near = [], [], []
    for venue in venues:
        best = None
        for bar in curated:
            distance = _distance(venue, bar.x, bar.y)
            if distance > 200.0:
                continue
            similarity = name_similarity(venue.name, bar.name)
            if distance <= CURATED_MATCH_DISTANCE_M and similarity >= CURATED_MATCH_SIMILARITY:
                if best is None or (similarity, -distance) > (best[1], -best[2]):
                    best = (bar, similarity, distance)
            elif similarity >= CURATED_MATCH_SIMILARITY or (distance <= 15.0 and similarity >= 0.3):
                near.append((venue, bar, similarity, distance))
        if best is None:
            kept.append(venue)
        else:
            merged.append((venue, *best))
    return kept, merged, near


def slugify(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    ascii_text = re.sub(r"['’`´]", "", ascii_text)
    return re.sub(r"[^a-z0-9]+", "_", ascii_text).strip("_")


def assign_ids(
    venues: list[Venue], previous: dict[str, str], taken: set[str], renamed: frozenset[str] | set[str] = frozenset()
) -> dict[str, str]:
    """osm_id -> id. A venue keeps the id it had last run (looked up by any of
    its OSM ids); new venues get a name slug, disambiguated by street, then
    house number, then OSM id, so the choice never depends on run order.

    A venue renamed by hand (`renamed`, OSM ids) is a new place: it keeps its
    old id only if that id was already made from the new name."""
    ids: dict[str, str] = {}
    used = set(taken)
    fresh = []
    for venue in sorted(venues, key=lambda v: v.osm_id):
        old = previous_id(venue, previous)
        if old and venue.osm_id in renamed and not old.startswith(slugify(venue.name) or "venue"):
            old = None
        if old and old not in used:
            ids[venue.osm_id] = old
            used.add(old)
        else:
            fresh.append(venue)

    name_counts: dict[str, int] = {}
    for venue in venues:
        base = slugify(venue.name) or "venue"
        name_counts[base] = name_counts.get(base, 0) + 1

    for venue in fresh:
        base = slugify(venue.name) or "venue"
        street = slugify(venue.tags.get("addr:street", ""))
        number = slugify(venue.tags.get("addr:housenumber", ""))
        candidates = [] if name_counts[base] > 1 else [base]
        if street:
            candidates.append(f"{base}_{street}")
            if number:
                candidates.append(f"{base}_{street}_{number}")
        candidates.append(f"{base}_{venue.osm_id.replace('/', '_')}")
        chosen = next(c for c in candidates if c not in used)
        ids[venue.osm_id] = chosen
        used.add(chosen)
    return ids


def previous_id(venue: Venue, previous: dict[str, str]) -> str | None:
    """The id this venue had last run, looked up by any of its OSM ids."""
    return next((previous[o] for o in venue.all_osm_ids if o in previous), None)


def parse_level(text: str | None) -> int | float | None:
    """The OSM `level` tag as a number: `1`, `-1`, `2.5`; the highest for a
    list (`0;1`) or a range (`-1-1`) of levels, so a venue spanning a street
    floor and a roof terrace is not cast from the street; None for anything
    else (`G`, `roof`)."""
    if text is None:
        return None
    values = []
    for part in str(text).split(";"):
        part = part.strip()
        match = re.fullmatch(r"(-?\d+(?:\.\d+)?)(?:\s*-\s*(-?\d+(?:\.\d+)?))?", part)
        if not match:
            return None
        values.extend(float(v) for v in match.groups() if v is not None)
    if not values:
        return None
    top = max(values)
    return int(top) if top.is_integer() else top


def format_address(tags: dict) -> str | None:
    street = (tags.get("addr:street") or "").strip()
    if not street:
        return None
    number = (tags.get("addr:housenumber") or "").strip()
    first = f"{street} {number}".strip()
    locality = " ".join(p for p in ((tags.get("addr:postcode") or "").strip(), (tags.get("addr:city") or "").strip()) if p)
    return ", ".join(p for p in (first, locality) if p)


def maps_url(lat: float, lon: float) -> str:
    return f"https://www.google.com/maps/search/?api=1&query={round(lat, 7)},{round(lon, 7)}"


def venue_feature(venue: Venue, venue_id: str) -> dict:
    lon, lat = round(venue.lon, 7), round(venue.lat, 7)
    props = {
        "id": venue_id,
        "name": venue.name,
        "address": venue.address or format_address(venue.tags),
        "maps_url": maps_url(lat, lon),
        "amenity": venue.amenity,
        "hours_text": venue.tags.get("opening_hours"),
        "hours_json": venue.hours_json,
        "source": "osm",
        "osm_id": venue.osm_id,
        "basis": venue.basis,
        "level": parse_level(venue.tags.get("level")),
    }
    return {"type": "Feature", "properties": props, "geometry": {"type": "Point", "coordinates": [lon, lat]}}


def curated_feature(feature: dict) -> dict:
    props = dict(feature["properties"])
    props.setdefault("source", "curated")
    for key in ("osm_id", "basis", "level"):
        props.setdefault(key, None)
    ordered = {k: props[k] for k in PROPERTY_ORDER if k in props}
    ordered.update({k: v for k, v in props.items() if k not in ordered})
    return {**feature, "properties": ordered}


def rename_by_hand(venues: list[Venue], names: dict[str, str]) -> dict[str, str]:
    """Give venues that changed hands the name from the overrides file.
    Returns the name OSM had, by OSM id, for the ones renamed."""
    was = {}
    for venue in venues:
        name = names.get(venue.osm_id)
        if name and name != venue.name:
            was[venue.osm_id] = venue.name
            venue.name = name
            venue.tags = {**venue.tags, "name": name}
    return was


def set_hours_by_hand(venues: list[Venue], hours: dict[str, str]) -> None:
    """Put the hand-checked hours from the overrides file in place of the OSM tag."""
    for venue in venues:
        if venue.osm_id in hours:
            venue.tags = {**venue.tags, "opening_hours": hours[venue.osm_id]}


def set_addresses_by_hand(venues: list[Venue], addresses: dict[str, str]) -> None:
    """Put the hand-checked addresses from the overrides file in place of OSM's."""
    for venue in venues:
        if venue.osm_id in addresses:
            venue.address = addresses[venue.osm_id]


def read_hours(venues: list[Venue]) -> None:
    for venue in venues:
        parsed = parse_opening_hours(venue.tags.get("opening_hours"))
        venue.hours_json = hours_to_json(parsed.hours)
        venue.hours_notes = parsed.notes
        venue.hours_reason = parsed.reason


@dataclass
class PermitEvidence:
    permit_id: str
    permit_name: str
    permit_kind: str
    address: str | None
    similarity: float
    distance_m: float


def _pool_frame(curated: list[dict], venues: list[Venue]) -> gpd.GeoDataFrame:
    # Coordinates rounded as they are written to the file, so
    # fetch_terrace_polygons measures the same distances from the same points.
    geoms = [shapely.geometry.shape(f["geometry"]) for f in curated]
    geoms += [Point(round(v.lon, 7), round(v.lat, 7)) for v in venues]
    names = [f["properties"]["name"] for f in curated] + [v.name for v in venues]
    return gpd.GeoDataFrame({"name": names}, geometry=geoms, crs="EPSG:4326")


def match_venue_permits(
    permits: gpd.GeoDataFrame | None,
    curated: list[dict],
    venues: list[Venue],
    listed: set[str],
) -> tuple[dict[str, list[PermitEvidence]], list[int]]:
    """Permits matched against every candidate venue, curated bars included.

    Each permit goes to the one venue it fits best among all of them, by the
    rule fetch_terrace_polygons applies to the final list. On an exact tie a
    venue already in the list (curated, seated, or kept by a polygon on disk)
    wins: the permit then adds nothing here, and goes to a listed venue there
    too. Returns ({osm_id: evidence}, positions of permits that match nothing).
    """
    if permits is None or permits.empty:
        return {}, []
    pool = _pool_frame(curated, venues)
    keys = [(0, f["properties"]["id"]) for f in curated]
    keys += [(0 if v.osm_id in listed else 1, v.osm_id) for v in venues]
    evidence: dict[str, list[PermitEvidence]] = {}
    matched = set()
    for match in match_permits(permits, pool, tie_break=keys):
        matched.add(match.permit)
        if match.venue < len(curated):
            continue
        permit = permits.iloc[match.permit]
        evidence.setdefault(venues[match.venue - len(curated)].osm_id, []).append(
            PermitEvidence(
                str(permit["permit_id"]), str(permit["permit_name"]), str(permit["permit_kind"]),
                permit.get("address"), match.similarity, match.distance_m,
            )
        )
    return evidence, [i for i in range(len(permits)) if i not in matched]


def select_venues(
    venues: list[Venue],
    evidence: dict[str, list[PermitEvidence]],
    on_disk: set[str],
    included: frozenset[str] = frozenset(),
) -> list[Venue]:
    """Venues with a terrace, each with the `basis` it was listed on. The tag
    wins when both apply: it is what listed the venue before permits did."""
    selected = []
    for venue in venues:
        if venue.seated:
            venue.basis = BASIS_SEATING
        elif venue.osm_id in evidence or venue.osm_id in on_disk:
            venue.basis = BASIS_PERMIT
        elif venue.osm_id in included:
            venue.basis = BASIS_LISTED
        else:
            continue
        selected.append(venue)
    return selected


def build(
    collection: dict,
    payload: dict,
    area,
    permits: gpd.GeoDataFrame | None = None,
    polygon_ids: set[str] | frozenset[str] = frozenset(),
    included: frozenset[str] = frozenset(),
    hours: dict[str, str] | None = None,
    names: dict[str, str] | None = None,
    addresses: dict[str, str] | None = None,
) -> tuple[dict, dict]:
    """(new FeatureCollection, report) from the current file, an Overpass
    payload, the live terrace permits and the venue ids that have a permit
    polygon on disk. `hours` are opening hours set by hand, `names` the names
    of venues that changed hands and `addresses` street addresses set by hand,
    all by OSM id."""
    features = collection.get("features", [])
    curated = [f for f in features if f["properties"].get("source", "curated") == "curated"]
    previous_osm = {
        f["properties"]["osm_id"]: f["properties"]["id"]
        for f in features
        if f["properties"].get("source") == "osm" and f["properties"].get("osm_id")
    }

    candidates = elements_to_venues(payload.get("elements", []), area, included)
    renamed = rename_by_hand(candidates, names or {})
    set_hours_by_hand(candidates, hours or {})
    set_addresses_by_hand(candidates, addresses or {})
    read_hours(candidates)
    candidates, collapsed = collapse_duplicates(candidates)
    candidates, merged, near = drop_curated_matches(candidates, curated_bars(curated))

    on_disk = {v.osm_id for v in candidates if previous_id(v, previous_osm) in polygon_ids}
    listed = {v.osm_id for v in candidates if v.seated} | on_disk | (included & {v.osm_id for v in candidates})
    evidence, unmatched = match_venue_permits(permits, curated, candidates, listed)
    venues = select_venues(candidates, evidence, on_disk, included)
    ids = assign_ids(venues, previous_osm, {f["properties"]["id"] for f in curated}, set(names or {}))

    osm_features = sorted((venue_feature(v, ids[v.osm_id]) for v in venues), key=lambda f: f["properties"]["id"])
    out = {**collection, "features": [curated_feature(f) for f in curated] + osm_features}

    kept = {v.osm_id for v in venues}
    report = {
        "venues": venues,
        "ids": ids,
        "candidates": len(candidates),
        "collapsed": [c for c in collapsed if c[0].osm_id in kept],
        "merged": merged,
        "near": [n for n in near if n[0].osm_id in kept],
        "curated": curated,
        "evidence": evidence,
        "on_disk": on_disk,
        "permits": permits,
        "unmatched_permits": unmatched,
        "hours_by_hand": hours or {},
        "names_by_hand": names or {},
        "renamed": renamed,
    }
    return out, report


def polygon_terrace_ids(path: pathlib.Path) -> set[str]:
    if not path.exists():
        return set()
    features = json.loads(path.read_text(encoding="utf-8")).get("features", [])
    return {str(f["properties"]["terrace_id"]) for f in features}


def write_collection(collection: dict, path: pathlib.Path) -> None:
    # Same layout as the hand-written file (2-space indent, UTF-8, no final newline),
    # so the curated rows diff only by their added properties.
    path.write_text(json.dumps(collection, indent=2, ensure_ascii=False), encoding="utf-8")


def print_report(report: dict) -> None:
    venues: list[Venue] = report["venues"]
    ids: dict[str, str] = report["ids"]
    print(f"\nCurated rows kept: {len(report['curated'])}")
    print(f"OSM candidates in the area after merging duplicates: {report['candidates']}")
    print(f"OSM venues written: {len(venues)}")
    by_amenity: dict[str, list[int]] = {}
    for v in venues:
        counts = by_amenity.setdefault(v.amenity, [0, 0])
        counts[0 if v.hours_json is not None else 1] += 1
    for amenity, (known, unknown) in sorted(by_amenity.items()):
        print(f"  {amenity:11s} {known + unknown:4d}  ({known} with hours, {unknown} without)")
    by_basis: dict[str, int] = {}
    for v in venues:
        by_basis[v.basis] = by_basis.get(v.basis, 0) + 1
    print("  by basis: " + ", ".join(f"{k} {n}" for k, n in sorted(by_basis.items())))

    permits = report["permits"]
    evidence: dict[str, list[PermitEvidence]] = report["evidence"]
    if permits is not None:
        print(f"\nTerrace permits in the area: {len(permits)}, "
              f"{len(permits) - len(report['unmatched_permits'])} matched to a venue")
    by_permit = [v for v in venues if v.basis == BASIS_PERMIT]
    print(f"\nListed through a terrace permit ({len(by_permit)}):")
    for v in sorted(by_permit, key=lambda v: ids[v.osm_id]):
        seating = v.tags.get("outdoor_seating")
        print(f"  {ids[v.osm_id]:32s} {v.name!r} [{v.osm_id}, outdoor_seating={seating}]")
        # A permit for several sides of a building comes as several polygons.
        by_permit_id: dict[str, list[PermitEvidence]] = {}
        for e in evidence.get(v.osm_id, []):
            by_permit_id.setdefault(e.permit_id, []).append(e)
        for permit_id, parts in by_permit_id.items():
            e = min(parts, key=lambda part: part.distance_m)
            count = f", {len(parts)} polygons" if len(parts) > 1 else ""
            print(f"      <- {permit_id} {e.permit_name!r} [{e.permit_kind}{count}] "
                  f"({e.distance_m:.0f} m, sim {e.similarity:.2f})")
        if v.osm_id not in evidence:
            print("      <- permit polygon on disk (permit no longer listed)")
    if report["unmatched_permits"]:
        print(f"\nPermits matching no venue, left unmatched ({len(report['unmatched_permits'])}; review these):")
        for i in report["unmatched_permits"]:
            row = permits.iloc[i]
            print(f"  {row['permit_id']} {row['permit_name']!r} [{row['permit_kind']}] {row['address']}")

    levelled = [v for v in venues if parse_level(v.tags.get("level")) is not None]
    print(f"\nVenues with a level ({len(levelled)}):")
    for v in sorted(levelled, key=lambda v: (-parse_level(v.tags["level"]), ids[v.osm_id])):
        print(f"  {parse_level(v.tags['level']):>5}  {v.name} [{v.osm_id}] level={v.tags['level']!r}")
    unread = [v for v in venues if v.tags.get("level") is not None and parse_level(v.tags["level"]) is None]
    if unread:
        print(f"\nLevel tags not read as a number ({len(unread)}):")
        for v in unread:
            print(f"  {v.name} [{v.osm_id}] level={v.tags['level']!r}")

    round_clock = [v for v in venues if v.hours_reason == ROUND_THE_CLOCK]
    print(f"\nRound-the-clock hours read as unknown ({len(round_clock)}):")
    for v in round_clock:
        print(f"  {v.name} [{v.osm_id}]: {v.tags['opening_hours']!r}")

    print(f"\nCollapsed same-place OSM duplicates ({len(report['collapsed'])}):")
    for kept, dropped, distance in report["collapsed"]:
        print(f"  {kept.osm_id} {kept.name!r} <- {dropped.osm_id} {dropped.name!r} ({distance:.0f} m)")

    print(f"\nMerged into curated bars ({len(report['merged'])}):")
    for venue, bar, similarity, distance in report["merged"]:
        print(f"  {bar.id:24s} <- {venue.osm_id} {venue.name!r} ({distance:.0f} m, sim {similarity:.2f})")
    print(f"\nNear misses, kept as separate venues ({len(report['near'])}):")
    for venue, bar, similarity, distance in report["near"]:
        print(f"  {bar.id:24s} ?  {venue.osm_id} {venue.name!r} ({distance:.0f} m, sim {similarity:.2f})")

    listed = {v.osm_id: v for v in venues}
    names: dict[str, str] = report.get("names_by_hand", {})
    if names:
        renamed = report.get("renamed", {})
        print(f"\nRenamed by hand ({len(names)}):")
        for osm_id, name in names.items():
            if osm_id not in listed:
                note = "NOT IN THE LIST, remove it from the overrides"
            elif osm_id in renamed:
                note = f"OSM has {renamed[osm_id]!r}"
            else:
                note = "OSM has this name now, remove it from the overrides"
            print(f"  {name} [{osm_id}]: {note}")
    by_hand: dict[str, str] = report.get("hours_by_hand", {})
    if by_hand:
        print(f"\nOpening hours set by hand ({len(by_hand)}):")
        for osm_id, text in by_hand.items():
            name = listed[osm_id].name if osm_id in listed else "NOT IN THE LIST, remove it from the overrides"
            print(f"  {name} [{osm_id}]: {text!r}")
    approximated = [v for v in venues if v.hours_json is not None and v.hours_notes]
    print(f"\nOpening hours approximated ({len(approximated)}):")
    for v in approximated:
        print(f"  {v.name} [{v.osm_id}]: {v.tags['opening_hours']!r}\n      " + "; ".join(v.hours_notes))
    unknown = [
        v for v in venues
        if v.hours_json is None and v.tags.get("opening_hours") and v.hours_reason != ROUND_THE_CLOCK
    ]
    print(f"\nOpening hours not read, left unknown ({len(unknown)}):")
    for v in unknown:
        print(f"  {v.name} [{v.osm_id}]: {v.tags['opening_hours']!r}\n      {v.hours_reason}")
    closed = [v for v in venues if v.hours_json and all(d is None for d in json.loads(v.hours_json).values())]
    if closed:
        print(f"\nClosed every day per OSM ({len(closed)}):")
        for v in closed:
            print(f"  {v.name} [{v.osm_id}]: {v.tags['opening_hours']!r}")
    missing = sum(1 for v in venues if not v.tags.get("opening_hours"))
    print(f"\nNo opening_hours tag: {missing} venues")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--terraces", default=str(DEFAULT_TERRACES_PATH))
    parser.add_argument("--polygons", default=str(DEFAULT_POLYGONS_PATH),
                        help="Permit polygons on disk; their venues stay listed.")
    parser.add_argument("--overrides", default=str(DEFAULT_OVERRIDES_PATH),
                        help="Hand-made corrections; its `exclude` list is left out.")
    parser.add_argument("--input", help="Read a saved Overpass JSON response instead of querying.")
    parser.add_argument("--save-raw", help="Also save the Overpass response to this path.")
    parser.add_argument("--permits-input", help="Read a saved WFS permit response instead of querying.")
    parser.add_argument("--save-permits", help="Also save the WFS permit response to this path.")
    args = parser.parse_args()

    path = pathlib.Path(args.terraces)
    collection = json.loads(path.read_text(encoding="utf-8"))
    area = load_area()

    overrides = load_overrides(args.overrides)
    if args.input:
        payload = json.loads(pathlib.Path(args.input).read_text(encoding="utf-8"))
    else:
        west, south, east, north = gpd.GeoSeries([area], crs=AREA_CRS).to_crs("EPSG:4326").total_bounds
        payload = fetch_overpass(overpass_query((south, west, north, east), also=overrides.included_osm_ids))
        if args.save_raw:
            pathlib.Path(args.save_raw).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    excluded = overrides.excluded_osm_ids
    dropped = [e for e in payload["elements"] if f"{e['type']}/{e['id']}" in excluded]
    payload["elements"] = [e for e in payload["elements"] if f"{e['type']}/{e['id']}" not in excluded]
    if dropped:
        print("Left out by " + args.overrides + ": "
              + ", ".join(sorted(e.get("tags", {}).get("name", f"{e['type']}/{e['id']}") for e in dropped)))

    permits = within_area(load_permits(args.permits_input, args.save_permits), area)
    out, report = build(
        collection, payload, area, permits, polygon_terrace_ids(pathlib.Path(args.polygons)), overrides.included_osm_ids,
        overrides.hours, overrides.names, overrides.addresses,
    )
    write_collection(out, path)
    print_report(report)
    print(f"\nWrote {path}: {len(out['features'])} venues")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
