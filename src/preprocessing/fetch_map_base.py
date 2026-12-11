#!/usr/bin/env python3
"""Fetch the streets, water and railway tracks the app's map draws under the buildings."""

from __future__ import annotations

import argparse
import pathlib

import geopandas as gpd
import shapely
from shapely.geometry import box

from src.preprocessing.build_city_blocks import CRS, fetch_layer, map_bounds
from src.preprocessing.fetch_venues import fetch_overpass

ROADS_LAYER = "avoindata:Liikennevaylat"
SEA_LAYER = "avoindata:Maavesi_merialue"
INLAND_WATER_LAYER = "avoindata:Maavesi_muut_vesialueet"

DEFAULT_ROADS = pathlib.Path("data/processed/map_roads.parquet")
DEFAULT_WATER = pathlib.Path("data/processed/map_water.parquet")
DEFAULT_RAILS = pathlib.Path("data/processed/map_rails.parquet")

# Drawn width in metres by street type. Sidewalks, crossings and cycle lanes
# are left out: they run alongside the streets and only add noise at map scale.
ROAD_WIDTH_M = {
    "Päätie": 13,
    "Alueellinen kokoojakatu": 13,
    "Paikallinen kokoojakatu": 8,
    "Asuntokatu": 8,
    "Tonttikatu": 8,
    "Puistotie- tai väylä": 3,
    "Piha- ja/tai kävelykatu": 3,
    "Kulkuväylä aukiolla": 3,
}
TUNNEL = "Alikulku, tunneli"
SIMPLIFY_ROAD_M = 1.0
SIMPLIFY_WATER_M = 1.5
MIN_WATER_AREA_M2 = 50.0
# The city's layers have no tracks, so they come from OpenStreetMap, one line
# per track: trains, and the metro where it runs above ground. Trams are left
# out, as they share the streets already drawn.
RAILWAYS = ("rail", "subway")
SIMPLIFY_RAIL_M = 0.5  # tracks lie 4.5 m apart, so less than for streets
# Tracks within this distance of each other belong together, and a group with
# less track than this is a slipway or a crane's rails, not a railway.
RAIL_GROUP_GAP_M = 10.0
MIN_RAIL_GROUP_M = 200.0


def build_roads(raw: gpd.GeoDataFrame, area) -> gpd.GeoDataFrame:
    """One merged, clipped line set per drawn width."""
    roads = raw[raw["alatyyppi"].isin(ROAD_WIDTH_M) & (raw["silta_alikulku"] != TUNNEL)]
    widths = roads["alatyyppi"].map(ROAD_WIDTH_M)
    rows = []
    for width, group in roads.groupby(widths):
        merged = shapely.line_merge(shapely.union_all(group.geometry.values))
        clipped = merged.intersection(area).simplify(SIMPLIFY_ROAD_M)
        for line in getattr(clipped, "geoms", [clipped]):
            if line.geom_type == "LineString" and not line.is_empty:
                rows.append({"width": int(width), "geometry": line})
    return gpd.GeoDataFrame(rows, geometry="geometry", crs=CRS)


def build_water(layers: list[gpd.GeoDataFrame], area) -> gpd.GeoDataFrame:
    """Sea and inland water as clipped polygons."""
    shapes = [geom for layer in layers for geom in layer.geometry]
    water = shapely.union_all(shapes).intersection(area).simplify(SIMPLIFY_WATER_M)
    parts = [p for p in getattr(water, "geoms", [water]) if p.geom_type == "Polygon" and p.area >= MIN_WATER_AREA_M2]
    return gpd.GeoDataFrame(geometry=parts, crs=CRS)


def rails_query(bounds: tuple[float, float, float, float], timeout_s: int = 120) -> str:
    """Overpass query for every track inside `bounds` (EPSG:3879)."""
    west, south, east, north = gpd.GeoSeries([box(*bounds)], crs=CRS).to_crs("EPSG:4326").total_bounds
    kinds = "|".join(RAILWAYS)
    return (
        f"[out:json][timeout:{timeout_s}];\n"
        f'way["railway"~"^({kinds})$"]({south:.6f},{west:.6f},{north:.6f},{east:.6f});\n'
        "out geom tags;\n"
    )


def build_rails(payload: dict, area) -> gpd.GeoDataFrame:
    """Tracks in the open as merged, clipped lines. Tunnels are left out, and
    so are short stretches of track that lie on their own."""
    lines = [
        shapely.LineString([(node["lon"], node["lat"]) for node in way["geometry"]])
        for way in payload.get("elements", [])
        if way.get("type") == "way"
        and way.get("tags", {}).get("railway") in RAILWAYS
        and way["tags"].get("tunnel", "no") == "no"
        and len(way.get("geometry", [])) >= 2
    ]
    tracks = gpd.GeoSeries(lines, crs="EPSG:4326").to_crs(CRS)
    every = shapely.union_all(tracks.values)
    near = every.buffer(RAIL_GROUP_GAP_M / 2)
    groups = [every.intersection(patch) for patch in getattr(near, "geoms", [near])]
    railways = shapely.union_all([group for group in groups if group.length >= MIN_RAIL_GROUP_M])
    clipped = shapely.line_merge(railways).intersection(area).simplify(SIMPLIFY_RAIL_M)
    parts = [line for line in getattr(clipped, "geoms", [clipped]) if line.geom_type == "LineString" and not line.is_empty]
    return gpd.GeoDataFrame(geometry=parts, crs=CRS)


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch map streets, water and railway tracks.")
    parser.add_argument("--roads", default=str(DEFAULT_ROADS))
    parser.add_argument("--water", default=str(DEFAULT_WATER))
    parser.add_argument("--rails", default=str(DEFAULT_RAILS))
    args = parser.parse_args()

    bounds = map_bounds()
    area = box(*bounds)
    roads = build_roads(fetch_layer(ROADS_LAYER, bounds, sort_by="id"), area)
    water = build_water([fetch_layer(SEA_LAYER, bounds), fetch_layer(INLAND_WATER_LAYER, bounds)], area)
    rails = build_rails(fetch_overpass(rails_query(bounds)), area)

    pathlib.Path(args.roads).parent.mkdir(parents=True, exist_ok=True)
    roads.to_parquet(args.roads)
    water.to_parquet(args.water)
    rails.to_parquet(args.rails)
    print(f"Wrote {len(roads)} road lines to {args.roads}, {len(water)} water areas to {args.water}")
    print(f"and {len(rails)} railway tracks to {args.rails}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
