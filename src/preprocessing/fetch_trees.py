#!/usr/bin/env python3
"""Place the trees the app's map draws.

HSY's land cover maps tree canopy as outlines in four height classes. The map
only needs to suggest where trees stand, so each outline is filled with crowns
on a loose honeycomb and only a position and a crown radius are kept per tree.
The page gives every crown its own shape when it opens.
"""

from __future__ import annotations

import argparse
import pathlib

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

from src.preprocessing.build_city_blocks import CRS, REGISTER_WFS_URL, fetch_layer, map_bounds

CANOPY_LAYERS = tuple(
    f"asuminen_ja_maankaytto:maanpeite_puusto_{band}_2024" for band in ("2_10m", "10_15m", "15_20m", "yli20m")
)
DEFAULT_OUTPUT = pathlib.Path("data/processed/map_trees.parquet")
DEFAULT_BLOCKS = pathlib.Path("data/processed/city_blocks.parquet")

MIN_CANOPY_M2 = 4.0
# Crown radius grows with the tree's height, within what street and park trees reach.
RADIUS_PER_METRE, RADIUS_BASE_M, MIN_RADIUS_M, MAX_RADIUS_M = 0.26, 1.3, 2.4, 5.6
SPACING = 1.45  # crown centres this many radii apart, so neighbours overlap a little
SEED = 11  # a fixed draw, so rerunning gives the same file


def fetch_canopy(bounds: tuple[float, float, float, float]) -> gpd.GeoDataFrame:
    """Tree canopy outlines with their mean height in metres."""
    frames = [
        fetch_layer(layer, bounds, sort_by="kohde_id", url=REGISTER_WFS_URL)[["korkeus_ka_m", "geometry"]]
        for layer in CANOPY_LAYERS
    ]
    canopy = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), geometry="geometry", crs=CRS)
    return canopy.rename(columns={"korkeus_ka_m": "height"}).explode(ignore_index=True)


def crown_radius(height: float) -> float:
    return float(np.clip(RADIUS_PER_METRE * height + RADIUS_BASE_M, MIN_RADIUS_M, MAX_RADIUS_M))


def place_crowns(outline, height: float, rng: np.random.Generator) -> list[tuple[float, float, float]]:
    """(x, y, radius) of the crowns filling one canopy outline."""
    base = crown_radius(max(height, 4.0))
    step = base * SPACING
    min_x, min_y, max_x, max_y = outline.bounds
    spots = []
    for row, y in enumerate(np.arange(min_y + step / 2, max_y, step * 0.87)):
        for x in np.arange(min_x + (step / 2 if row % 2 else 0.0) + 0.8, max_x, step):
            jx, jy = rng.uniform(-0.22, 0.22, 2) * step
            spots.append((x + jx, y + jy))
    if spots:
        xs, ys = np.array(spots).T
        inside = shapely.contains_xy(outline, xs, ys)
        if inside.any():
            return [(float(x), float(y), base * float(rng.uniform(0.82, 1.2))) for x, y in zip(xs[inside], ys[inside])]
    # Too small for the honeycomb: one crown the size of the outline.
    centre = outline.representative_point()
    return [(centre.x, centre.y, float(np.clip(np.sqrt(outline.area / np.pi), 1.6, base)))]


def main() -> int:
    parser = argparse.ArgumentParser(description="Place the map's trees from HSY's canopy data.")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--blocks", default=str(DEFAULT_BLOCKS))
    args = parser.parse_args()

    bounds = map_bounds()
    canopy = fetch_canopy(bounds)
    canopy = canopy[canopy.area >= MIN_CANOPY_M2]
    print(f"{len(canopy)} canopy outlines, {canopy.area.sum() / 1e4:.0f} ha")

    rng = np.random.default_rng(SEED)
    crowns = [crown for outline, height in zip(canopy.geometry, canopy["height"]) for crown in place_crowns(outline, height, rng)]
    trees = pd.DataFrame(crowns, columns=["x", "y", "r"])

    # A crown centred on a roof would be hidden by the building anyway.
    min_x, min_y, max_x, max_y = bounds
    keep = trees["x"].between(min_x, max_x) & trees["y"].between(min_y, max_y)
    blocks_path = pathlib.Path(args.blocks)
    if blocks_path.exists():
        built = gpd.read_parquet(blocks_path).to_crs(CRS)
        on_roof = built.sindex.query(gpd.points_from_xy(trees["x"], trees["y"]), predicate="within")[0]
        keep &= ~trees.index.isin(on_roof)
    # Whole metres are all the map shows, and they keep the file small.
    trees = trees[keep].reset_index(drop=True)
    trees = pd.DataFrame({
        "x": trees["x"].round().astype("int32"),
        "y": trees["y"].round().astype("int32"),
        "r": trees["r"].round(1).astype("float32"),
    }).sort_values(["y", "x"], ignore_index=True)

    output = pathlib.Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    trees.to_parquet(output, index=False)
    print(f"Wrote {output}: {len(trees)} trees")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
