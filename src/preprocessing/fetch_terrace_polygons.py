#!/usr/bin/env python3
"""Fetch terrace permit polygons and match them to the terrace list.

The City of Helsinki publishes short-term land rental permits as WFS polygons,
among them summer terraces ("Kesäterassi", April to October) and winter
terraces ("Talviterassi", November to March). Each permit carries the
establishment name ("Terassialue: <name>"), so polygons can be matched to the
venues in data/terraces.geojson by name similarity plus proximity.

The service only lists permits that are currently valid, so in winter the
summer permits are gone. The output is therefore merged with what is already
on disk: a polygon is replaced only by a fresh match of the same or a better
kind (summer beats winter, since that is the terrace people sit on in the sun),
and every polygon records its permit kind and the date it was fetched.

Only terraces on rented public land appear in the permit data; unmatched
venues keep the point-based fallback in compute_shadows.

Run after `pixi run venues`: that script adds venues that have a permit but no
`outdoor_seating` tag in OpenStreetMap, using the same matcher
(`permit_matching.py`), so every permit that matches a venue there matches the
same venue here.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib

import geopandas as gpd
import shapely

from src.core.terraces import load_terraces
from src.preprocessing.permit_matching import (
    KIND_PRIORITY,
    MAX_MATCH_DISTANCE_M,
    MIN_NAME_SIMILARITY,
    SUMMER,
    WINTER,
    fetch_terrace_permits,
    load_permits,
    match_permits,
    name_similarity,
    permit_name,
    within_area,
)

DEFAULT_TERRACES_PATH = pathlib.Path("data/terraces.geojson")
DEFAULT_OUTPUT_PATH = pathlib.Path("data/terrace_polygons.geojson")

# Polygons written before permit kinds were recorded were all summer permits,
# fetched when that commit was made.
LEGACY_KIND = SUMMER
LEGACY_FETCHED = "2026-06-18"

__all__ = [
    "KIND_PRIORITY", "MAX_MATCH_DISTANCE_M", "MIN_NAME_SIMILARITY", "SUMMER", "WINTER", "LEGACY_KIND",
    "LEGACY_FETCHED", "fetch_terrace_permits", "load_permits", "within_area", "name_similarity", "permit_name",
    "match_to_terraces", "load_existing", "merge_with_existing", "write_features",
]

MATCH_COLUMNS = ["terrace_id", "bar_name", "permit_name", "permit_id", "permit_count", "distance_m",
                 "similarity", "permit_kind", "fetched", "rental_ends", "geometry"]


def match_to_terraces(
    permits: gpd.GeoDataFrame, terraces: gpd.GeoDataFrame, fetched: str
) -> tuple[gpd.GeoDataFrame, list[str]]:
    """Fresh matches, one row per (venue, permit kind), and review notes.

    Each permit goes to the single venue it fits best (`match_permits`), ties
    broken by venue id, the same order `fetch_venues` uses for venues already
    in the list.
    """
    permits = permits.reset_index(drop=True)
    terraces = terraces.reset_index(drop=True)
    ids = [str(i) for i in terraces["id"]]
    notes = []

    assigned: dict[tuple[int, str], list[tuple[int, float, float]]] = {}
    for match in match_permits(permits, terraces, tie_break=ids):
        permit = permits.loc[match.permit]
        if match.runner_up is not None:
            other, other_sim, other_dist = match.runner_up
            notes.append(
                f"permit {permit['permit_id']} {permit['permit_name']!r}: chose "
                f"{ids[match.venue]} (sim {match.similarity:.2f}, {match.distance_m:.0f} m) over "
                f"{ids[other]} (sim {other_sim:.2f}, {other_dist:.0f} m)"
            )
        key = (match.venue, permit["permit_kind"])
        assigned.setdefault(key, []).append((match.permit, match.similarity, match.distance_m))

    matches = []
    for (venue_index, kind), hits in sorted(assigned.items(), key=lambda item: (ids[item[0][0]], item[0][1])):
        # A terrace on more than one side of the building has a permit per
        # side. Unioning them yields a (Multi)Polygon that compute_shadows
        # grid-samples across all sides. Summer and winter permits are never
        # unioned: they are the same terrace in two seasons, or different ones.
        hits.sort(key=lambda h: (-h[1], h[2], str(permits.loc[h[0], "permit_id"])))
        best_index, similarity, distance = hits[0]
        geoms = [permits.loc[pi, "geometry"] for pi, _, _ in hits]
        merged = shapely.union_all(geoms) if len(geoms) > 1 else geoms[0]
        matches.append(
            {
                "terrace_id": ids[venue_index],
                "bar_name": terraces.loc[venue_index, "name"],
                "permit_name": permits.loc[best_index, "permit_name"],
                "permit_id": permits.loc[best_index, "permit_id"],
                "permit_count": len(hits),
                "distance_m": round(distance, 1),
                "similarity": round(similarity, 2),
                "permit_kind": kind,
                "fetched": fetched,
                "rental_ends": permits.loc[best_index, "rental_ends"],
                "geometry": merged,
            }
        )
    fresh = gpd.GeoDataFrame(matches, columns=MATCH_COLUMNS, geometry="geometry", crs=permits.crs)
    return fresh.to_crs("EPSG:4326"), notes


def load_existing(path: pathlib.Path) -> list[dict]:
    if not path.exists():
        return []
    features = json.loads(path.read_text(encoding="utf-8")).get("features", [])
    for feature in features:
        props = feature["properties"]
        props.setdefault("permit_kind", LEGACY_KIND)
        props.setdefault("fetched", LEGACY_FETCHED)
        props.setdefault("rental_ends", None)
    return features


def merge_with_existing(
    existing: list[dict], fresh: gpd.GeoDataFrame, terrace_ids: set[str]
) -> tuple[list[dict], dict[str, list[str]]]:
    """One polygon per venue: the best kind available, and the fresh one when kinds tie."""
    candidates: dict[str, list[tuple[tuple, dict]]] = {}
    for feature in existing:
        props = feature["properties"]
        rank = (KIND_PRIORITY.get(props["permit_kind"], 9), 1)  # 1: older than a fresh match
        candidates.setdefault(str(props["terrace_id"]), []).append((rank, feature))
    for feature in json.loads(fresh.to_json())["features"]:
        props = feature["properties"]
        rank = (KIND_PRIORITY.get(props["permit_kind"], 9), 0)
        candidates.setdefault(str(props["terrace_id"]), []).append((rank, feature))

    log: dict[str, list[str]] = {"kept": [], "replaced": [], "new": [], "dropped": [], "stale_kept": []}
    out = []
    for terrace_id, options in candidates.items():
        if terrace_id not in terrace_ids:
            log["dropped"].append(terrace_id)
            continue
        options.sort(key=lambda o: o[0])
        (kind_rank, age), chosen = options[0]
        had_old = any(o[0][1] == 1 for o in options)
        had_fresh = any(o[0][1] == 0 for o in options)
        if age == 0:
            log["replaced" if had_old else "new"].append(terrace_id)
        elif had_fresh:
            log["stale_kept"].append(terrace_id)  # an old summer polygon beat a fresh winter one
        else:
            log["kept"].append(terrace_id)
        props = {k: v for k, v in chosen["properties"].items()}
        out.append({"type": "Feature", "properties": props, "geometry": chosen["geometry"]})
    out.sort(key=lambda f: f["properties"]["terrace_id"])
    return out, log


def write_features(features: list[dict], path: pathlib.Path) -> None:
    for index, feature in enumerate(features):
        feature["id"] = str(index)
    collection = {"type": "FeatureCollection", "features": features}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(collection, indent=2, ensure_ascii=False), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--terraces", default=str(DEFAULT_TERRACES_PATH))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT_PATH))
    parser.add_argument("--fresh", action="store_true", help="Ignore polygons already in the output file.")
    parser.add_argument("--permits-input", help="Read a saved WFS permit response instead of querying.")
    parser.add_argument("--save-permits", help="Also save the WFS permit response to this path.")
    args = parser.parse_args()

    terraces = load_terraces(pathlib.Path(args.terraces))
    terraces["id"] = terraces["id"].astype(str)
    fetched = dt.date.today().isoformat()
    permits = within_area(load_permits(args.permits_input, args.save_permits))
    counts = permits["permit_kind"].value_counts().to_dict()
    print(f"Fetched {len(permits)} terrace permits in the covered area: {counts}")

    fresh, notes = match_to_terraces(permits, terraces, fetched)
    print(f"\nFresh matches ({len(fresh)}):")
    for _, row in fresh.sort_values("terrace_id").iterrows():
        print(
            f"  {row['terrace_id']:32s} <- {row['permit_name']!r} [{row['permit_kind']}, {row['permit_id']},"
            f" x{row['permit_count']}] ({row['distance_m']} m, sim {row['similarity']})"
        )
    if notes:
        print("\nClose calls between venues (review these):")
        for note in notes:
            print("  " + note)

    matched = {m.permit for m in match_permits(permits, terraces)}
    unmatched = permits[[i not in matched for i in range(len(permits))]].drop_duplicates("permit_id")
    if len(unmatched):
        print(f"\nPermits not matched to any venue ({len(unmatched)}; `pixi run venues` lists them too):")
        for _, row in unmatched.iterrows():
            print(f"  {row['permit_id']} {row['permit_name']!r} [{row['permit_kind']}] {row['address']}")

    output_path = pathlib.Path(args.output)
    existing = [] if args.fresh else load_existing(output_path)
    merged, log = merge_with_existing(existing, fresh, set(terraces["id"]))
    write_features(merged, output_path)

    print()
    for key, label in (
        ("new", "New"),
        ("replaced", "Replaced by a fresh match"),
        ("kept", "Kept from the existing file"),
        ("stale_kept", "Kept an older summer polygon over a fresh winter one"),
        ("dropped", "Dropped (venue no longer in the terrace list)"),
    ):
        if log[key]:
            print(f"{label} ({len(log[key])}): {', '.join(sorted(log[key]))}")
    by_kind: dict[str, int] = {}
    for feature in merged:
        by_kind[feature["properties"]["permit_kind"]] = by_kind.get(feature["properties"]["permit_kind"], 0) + 1
    print(f"\n{len(merged)}/{len(terraces)} venues have a polygon: {by_kind}")
    print(f"Wrote {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
