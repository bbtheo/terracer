"""City of Helsinki terrace permits and how they are matched to venues.

Two scripts match permits to venues and must agree on every match:
`fetch_venues` uses a permit as proof of a terrace and brings its venue into
the terrace list, and `fetch_terrace_polygons` then attaches the permit's
polygon to that venue. Both call `match_permits` here, so a permit that drew a
venue in is also the permit whose polygon that venue gets.

The City publishes short-term land rental permits as WFS polygons, among them
summer terraces ("Kesäterassi", April to October) and winter terraces
("Talviterassi", November to March). Each permit carries the establishment
name ("Terassialue: <name>"), which is matched to venue names by similarity
within a distance limit.
"""
from __future__ import annotations

import difflib
import json
import pathlib
import re
import unicodedata
from dataclasses import dataclass
from typing import Hashable, Sequence

import geopandas as gpd
import httpx
import numpy as np
import shapely
from shapely.geometry import shape

from src.core.area import CRS as LOCAL_CRS
from src.core.area import load_area

WFS_URL = "https://kartta.hel.fi/ws/geoserver/avoindata/wfs"
LAYER = "avoindata:Lyhyt_maanvuokraus_alue"

SUMMER = "Kesäterassi"
WINTER = "Talviterassi"
KIND_PRIORITY = {SUMMER: 0, WINTER: 1}

MAX_MATCH_DISTANCE_M = 60.0
MIN_NAME_SIMILARITY = 0.55
# A runner-up this close in similarity to the chosen venue is worth a look.
CLOSE_CALL_SIMILARITY = 0.1

_GENERIC_WORDS = (
    "terassialue", "terassialueet", "talviterassi", "kesaterassi", "ravintola", "restaurant",
    "bar", "baari", "pub", "cafe", "kahvila", "helsinki", "oy", "ab",
)

# Street names and house numbers inside a name ("Deliberi Keskuskatu",
# "Fazer Café Kluuvikatu 3") say where a place is, not which place it is; left
# in, they make neighbours on the same street look alike.
_STREET_WORD = re.compile(
    r"\b[a-z]*(katu|tie|kuja|polku|tori|aukio|ranta|puistikko|esplanadi|kaari|linja|laituri|gatan|vagen)\b"
    r"|\b\d+[a-z]?\b"
)

PERMIT_COLUMNS = ["permit_id", "permit_name", "permit_kind", "district", "address", "status", "rental_ends"]


def normalize_name(name: str) -> str:
    norm = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    norm = norm.lower()
    norm = re.sub(r"\b(%s)\b" % "|".join(_GENERIC_WORDS), " ", norm)
    norm = re.sub(r"[^a-z0-9]+", " ", norm).strip()
    # Keep the street words when they are all there is ("Eerikin kulma" stays whole).
    stripped = re.sub(r"\s+", " ", _STREET_WORD.sub(" ", norm)).strip()
    return stripped or norm


def name_similarity(a: str, b: str) -> float:
    a, b = normalize_name(a), normalize_name(b)
    if not a or not b:
        return 0.0
    # Whole-word containment ("femma" in "femma iv") counts as a full match, but
    # only for names long enough not to turn up inside unrelated ones.
    short, long_ = sorted((a, b), key=len)
    if len(short) >= 3 and re.search(rf"(?<![a-z0-9]){re.escape(short)}(?![a-z0-9])", long_):
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def permit_name(raw: str) -> str:
    return re.sub(r"^\s*terassialue(et)?\s*:\s*", "", raw or "", flags=re.IGNORECASE).strip()


def permits_from_wfs(collection: dict) -> gpd.GeoDataFrame:
    """A WFS GetFeature response (EPSG:4326 GeoJSON) -> one row per permit."""
    records = []
    for feature in collection.get("features", []):
        props = feature.get("properties", {})
        geometry = feature.get("geometry")
        if geometry is None:
            continue
        records.append(
            {
                "permit_id": props.get("hakemustunnus"),
                "permit_name": permit_name(props.get("nimi") or ""),
                "permit_kind": props.get("hakemuksen_laji"),
                "district": props.get("kaupunginosa"),
                "address": props.get("osoite"),
                "status": props.get("status"),
                "rental_ends": props.get("vuokraus_paattyy"),
                "geometry": shape(geometry),
            }
        )
    return gpd.GeoDataFrame(records, columns=[*PERMIT_COLUMNS, "geometry"], geometry="geometry", crs="EPSG:4326")


def fetch_wfs_permits(kinds: tuple[str, ...] = (SUMMER, WINTER)) -> dict:
    kind_list = ",".join(f"'{k}'" for k in kinds)
    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeNames": LAYER,
        "outputFormat": "application/json",
        "srsName": "EPSG:4326",
        "count": "5000",
        "cql_filter": f"hakemuksen_laji IN ({kind_list})",
    }
    with httpx.Client(timeout=120.0, follow_redirects=True) as client:
        response = client.get(WFS_URL, params=params)
        response.raise_for_status()
        return response.json()


def fetch_terrace_permits(kinds: tuple[str, ...] = (SUMMER, WINTER)) -> gpd.GeoDataFrame:
    return permits_from_wfs(fetch_wfs_permits(kinds))


def load_permits(input_path: str | None = None, save_path: str | None = None) -> gpd.GeoDataFrame:
    """Every live summer and winter permit, from the WFS or a saved response."""
    if input_path:
        collection = json.loads(pathlib.Path(input_path).read_text(encoding="utf-8"))
    else:
        collection = fetch_wfs_permits()
        if save_path:
            pathlib.Path(save_path).write_text(json.dumps(collection, ensure_ascii=False), encoding="utf-8")
    return permits_from_wfs(collection)


def within_area(permits: gpd.GeoDataFrame, area=None, margin_m: float = MAX_MATCH_DISTANCE_M) -> gpd.GeoDataFrame:
    """Permits that could match a venue inside the covered area."""
    area = (load_area() if area is None else area).buffer(margin_m)
    local = permits.to_crs(LOCAL_CRS)
    return permits[local.intersects(area).values].reset_index(drop=True)


@dataclass(frozen=True)
class PermitMatch:
    permit: int  # positional index into the permits frame
    venue: int  # positional index into the venues frame
    similarity: float
    distance_m: float
    runner_up: tuple[int, float, float] | None = None  # (venue, similarity, distance) of a close call


def match_permits(
    permits: gpd.GeoDataFrame,
    venues: gpd.GeoDataFrame,
    tie_break: Sequence[Hashable] | None = None,
    name_column: str = "name",
) -> list[PermitMatch]:
    """The single venue each permit fits best, for permits that fit any.

    Several venues often share an address (three pubs at Mikonkatu 15, a
    chain's branches 50 m apart), and letting every venue that clears the
    thresholds take the permit would hand one terrace to all of them. So each
    permit goes to the venue with the most similar name within the distance
    limit, then the nearest, then the lowest `tie_break` key (default: the
    venue's position). Callers that must agree on a match pass keys that order
    the venues the same way.

    Candidate pairs come from a spatial index, which keeps this fast with
    hundreds of summer permits against a city's worth of venues.
    """
    if permits.empty or venues.empty:
        return []
    permit_geoms = permits.to_crs(LOCAL_CRS).geometry.values
    venue_geoms = venues.to_crs(LOCAL_CRS).geometry.values
    names = [str(n or "") for n in venues[name_column]]
    permit_names = [str(n or "") for n in permits["permit_name"]]
    keys = list(range(len(venues))) if tie_break is None else list(tie_break)

    tree = shapely.STRtree(venue_geoms)
    permit_idx, venue_idx = tree.query(permit_geoms, predicate="dwithin", distance=MAX_MATCH_DISTANCE_M)
    distances = shapely.distance(permit_geoms[permit_idx], venue_geoms[venue_idx]) if len(permit_idx) else []

    candidates: dict[int, list[tuple[float, float, int]]] = {}
    for p, v, distance in zip(permit_idx.tolist(), venue_idx.tolist(), np.asarray(distances).tolist()):
        similarity = name_similarity(names[v], permit_names[p])
        if similarity >= MIN_NAME_SIMILARITY:
            candidates.setdefault(p, []).append((similarity, float(distance), v))

    matches = []
    for p in sorted(candidates):
        ranked = sorted(candidates[p], key=lambda c: (-c[0], c[1], keys[c[2]]))
        similarity, distance, v = ranked[0]
        runner_up = None
        if len(ranked) > 1 and ranked[1][0] >= similarity - CLOSE_CALL_SIMILARITY:
            runner_up = (ranked[1][2], ranked[1][0], ranked[1][1])
        matches.append(PermitMatch(p, v, similarity, distance, runner_up))
    return matches
