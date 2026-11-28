#!/usr/bin/env python3
"""The part of Helsinki the app covers: the downtown peninsula, Kallio and Suomenlinna.

The area is a set of city districts, clipped to a box that the downloaded 3D
mesh fully surrounds. `pixi run area` fetches the district outlines and writes
their union to `data/venue_area.geojson`, which the rest of the pipeline reads.
"""
from __future__ import annotations

import argparse
import pathlib

import geopandas as gpd
import httpx
import shapely
from shapely.geometry import box

CRS = "EPSG:3879"
WFS_URL = "https://kartta.hel.fi/ws/geoserver/avoindata/wfs"
DISTRICT_LAYER = "avoindata:Kaupunginosajako"
DEFAULT_AREA_PATH = pathlib.Path("data/venue_area.geojson")

# City district numbers (`tunnus`): Kruununhaka, Kluuvi, Kaartinkaupunki, Kamppi,
# Punavuori, Eira, Ullanlinna, Katajanokka, Kaivopuisto, Sörnäinen, Kallio,
# Alppiharju, Etu-Töölö, Taka-Töölö, Länsisatama and Suomenlinna.
DISTRICTS = ("01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11", "12", "13", "14", "20", "52")

# Venues must sit inside this box (EPSG:3879). It runs out to open water in the
# west and south, takes in Suomenlinna's main islands but not Vallisaari, and
# stays within the 3D mesh archives the pipeline downloads.
CLIP_BOUNDS = (25494200.0, 6668800.0, 25499900.0, 6675800.0)


def fetch_districts() -> gpd.GeoDataFrame:
    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeNames": DISTRICT_LAYER,
        "outputFormat": "application/json",
        "srsName": CRS,
    }
    with httpx.Client(timeout=120.0, follow_redirects=True) as client:
        response = client.get(WFS_URL, params=params)
        response.raise_for_status()
    districts = gpd.GeoDataFrame.from_features(response.json()["features"], crs=CRS)
    return districts[districts["tunnus"].isin(DISTRICTS)]


def build_area() -> gpd.GeoDataFrame:
    districts = fetch_districts()
    missing = set(DISTRICTS) - set(districts["tunnus"])
    if missing:
        raise ValueError(f"District outlines missing from the city WFS: {sorted(missing)}")
    area = shapely.union_all(districts.geometry.values).intersection(box(*CLIP_BOUNDS))
    return gpd.GeoDataFrame({"name": ["Downtown peninsula, Kallio and Suomenlinna"]}, geometry=[area], crs=CRS)


def load_area(path: pathlib.Path | str = DEFAULT_AREA_PATH) -> shapely.geometry.base.BaseGeometry:
    """The covered area as one geometry in EPSG:3879."""
    return gpd.read_file(path).to_crs(CRS).geometry.iloc[0]


def main() -> int:
    parser = argparse.ArgumentParser(description="Write the outline of the area the app covers.")
    parser.add_argument("--output", default=str(DEFAULT_AREA_PATH))
    args = parser.parse_args()

    area = build_area()
    output = pathlib.Path(args.output)
    area.to_crs("EPSG:4326").to_file(output, driver="GeoJSON")
    print(f"Wrote {output}: {area.geometry.iloc[0].area / 1e6:.1f} km2")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
