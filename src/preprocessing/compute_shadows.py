#!/usr/bin/env python3
from __future__ import annotations

import argparse
import multiprocessing
import os
import pathlib
import re
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
import trimesh

from src.core.overrides import DEFAULT_OVERRIDES_PATH, load_overrides
from src.core.mesh import collect_obj_paths, load_mesh_from_objs
from src.core.shadow import (
    SunCaster,
    _extrude_building,
    build_building_mesh,
    estimate_terrace_origins,
    sample_ground_heights,
    uncover_points,
)
from src.core.sun import HELSINKI_TZ, sun_position
from src.core.terraces import (
    load_terraces,
    sample_polygon_points,
    terraces_to_local_crs,
)


DEFAULT_BUILDINGS_PATH = pathlib.Path("data/processed/buildings.parquet")
DEFAULT_TERRACES_PATH = pathlib.Path("data/terraces.geojson")
DEFAULT_POLYGONS_PATH = pathlib.Path("data/terrace_polygons.geojson")
DEFAULT_OUTPUT_PATH = pathlib.Path("data/shadows/terrace_shadows.parquet")
DEFAULT_MESH_ROOT = pathlib.Path("data/raw/mesh")
DEFAULT_BLOCKS_PATH = pathlib.Path("data/processed/city_blocks.parquet")
# Coarser levels round off roof edges and read too sunny: against a box model of
# the buildings, L13 agreed on 86% of samples, L15 on 91% and L17 on 93%, with
# L17 matching the overall share of sun. Finer levels start to pick up parasols.
DEFAULT_MESH_LOD = "L17"

ORIGIN_HEIGHT_M = 1.5
BURIED_M = 1.0
# Boxes for newer buildings start a little below the street so that no gap
# opens under them on sloping ground.
NEW_BUILDING_SINK_M = 2.0


def _date_range(start: date, end: date, day_step: int) -> list[date]:
    dates = []
    current = start
    while current <= end:
        dates.append(current)
        current = current + timedelta(days=day_step)
    return dates


def _time_grid(start_hour: int, end_hour: int, minute_step: int) -> list[time]:
    """Times from start_hour:00 to end_hour:00 inclusive, every minute_step minutes."""
    grid = []
    minute = start_hour * 60
    end = end_hour * 60
    while minute <= end:
        grid.append(time(hour=minute // 60, minute=minute % 60))
        minute += minute_step
    return grid


def _build_datetimes(
    start_date: date,
    end_date: date,
    day_step: int,
    times: list[time],
    tz: ZoneInfo,
) -> list[datetime]:
    dates = _date_range(start_date, end_date, day_step)
    datetimes = []
    for day in dates:
        for t in times:
            datetimes.append(datetime.combine(day, t, tzinfo=tz))
    return datetimes


def _load_buildings(path: pathlib.Path) -> gpd.GeoDataFrame:
    return gpd.read_parquet(path)


def _street_cluster(
    mesh,
    origin: np.ndarray,
    terrain: bool,
    half: float = 2.5,
    step: float = 1.6,
    tol: float = 1.2,
    max_points: int = 10,
) -> np.ndarray:
    """A small cluster of street-level ray origins around a relocated bar point.

    Single-point bars have no terrace geometry, so to draw a per-point sun map we
    approximate the terrace as a patch of sidewalk: sample a grid around the
    relocated street origin and keep points whose ground sits at the same street
    level (rejecting ones that fall onto a building). Returns (n, 3) ray origins
    `origin_height` (1.5 m) above ground; falls back to the single origin.
    """
    ox, oy, oz = float(origin[0]), float(origin[1]), float(origin[2])
    ground0 = oz - 1.5
    xs = np.arange(ox - half, ox + half + 1e-6, step)
    ys = np.arange(oy - half, oy + half + 1e-6, step)
    cand = [(float(x), float(y)) for x in xs for y in ys]
    if terrain:
        heights = sample_ground_heights(mesh, cand, probe_radii=(0.0,))
    else:
        heights = np.zeros(len(cand))
    pts = []
    for (x, y), gz in zip(cand, heights):
        if terrain and abs(float(gz) - ground0) > tol:
            continue  # not street level (roof / different level) -> skip
        pts.append((x, y, (float(gz) if terrain else 0.0) + 1.5))
    if not pts:
        return np.array([[ox, oy, oz]], dtype=float)
    if len(pts) > max_points:
        keep = np.linspace(0, len(pts) - 1, max_points).round().astype(int)
        pts = [pts[i] for i in keep]
    return np.array(pts, dtype=float)


# A terrace on this floor or higher is ray cast from where it is, not from the street.
ELEVATED_FROM_LEVEL = 2
_ROOFTOP_NAME = re.compile(r"roof ?top|kattoterassi|sky ?bar", re.IGNORECASE)


def is_elevated(venue) -> bool:
    """Whether a venue's terrace is above the street: an OSM `level` of 2 or
    more, or a name that says rooftop."""
    level = venue.get("level")
    if level is not None and not pd.isna(level) and float(level) >= ELEVATED_FROM_LEVEL:
        return True
    return bool(_ROOFTOP_NAME.search(str(venue.get("name") or "")))


FACADE_GAP_M = 2.5  # how far in front of the wall a pavement terrace sits
FACADE_REACH_M = 25.0
STREET_PULL = 0.35  # how strongly a wall that faces a street is preferred over a nearer one


def facade_spots(
    venue_points: list[tuple[float, float]],
    footprints: gpd.GeoDataFrame,
    roads: gpd.GeoDataFrame | None,
) -> list[tuple[float, float] | None]:
    """The spot just outside the wall of the building each venue point sits in.

    OpenStreetMap puts a venue inside its building, and its terrace is nearly
    always on the pavement in front. So the spot is a step out from the nearest
    wall, leaning toward a wall that faces a street over one that faces a yard.
    None for a point that is not inside a building, or has no free spot nearby.

    This replaces looking for the lowest ground near the point, which on a
    sloping street picks the far side of the road.
    """
    index = footprints.sindex
    shapes = footprints.geometry.values
    streets = shapely.union_all(roads.geometry.values) if roads is not None and len(roads) else None
    spots: list[tuple[float, float] | None] = []
    for x, y in venue_points:
        point = shapely.Point(x, y)
        if not len(index.query(point, predicate="intersects")):
            spots.append(None)
            continue
        built = shapely.union_all(shapes[index.query(point.buffer(FACADE_REACH_M + FACADE_GAP_M + 1.0))])
        wall = built.boundary.intersection(point.buffer(FACADE_REACH_M))
        if wall.is_empty:
            spots.append(None)
            continue
        steps = np.arange(0.5, wall.length, 1.0)
        candidates = shapely.line_interpolate_point(wall, steps) if wall.geom_type == "LineString" else np.concatenate(
            [shapely.line_interpolate_point(part, np.arange(0.5, part.length, 1.0)) for part in wall.geoms if part.geom_type == "LineString"]
        )
        if not len(candidates):
            spots.append(None)
            continue
        cx, cy = shapely.get_x(candidates), shapely.get_y(candidates)
        away = np.hypot(cx - x, cy - y)
        cost = away + (STREET_PULL * shapely.distance(candidates, streets) if streets is not None else 0.0)
        spot = None
        for k in np.argsort(cost)[:12]:
            if away[k] < 1e-6:
                continue
            ux, uy = (cx[k] - x) / away[k], (cy[k] - y) / away[k]
            out = (cx[k] + ux * FACADE_GAP_M, cy[k] + uy * FACADE_GAP_M)
            if not built.buffer(0.8).contains(shapely.Point(out)):
                spot = (float(out[0]), float(out[1]))
                break
        spots.append(spot)
    return spots


CROWN_M = 2.5  # ground this far above the outline's lowest is a tree crown


def ground_under_trees(ground: np.ndarray) -> np.ndarray:
    """Street level for the points of an outline that reaches under tree crowns.

    The mesh has a crown as a solid lump down to the street, so the ground probe
    of a point well inside one finds the treetop, and a ray from there starts
    above the leaves and reads as sunny. A terrace is close to level, so such a
    point takes the lowest ground found in the outline, which needs a part in
    the open.
    """
    ground = np.asarray(ground, dtype=float)
    lowest = ground.min()
    return np.where(ground > lowest + CROWN_M, lowest, ground)


def add_newer_buildings(mesh, footprints: gpd.GeoDataFrame):
    """Add the buildings the mesh predates, as boxes standing on the street.

    build_city_blocks marks them `source == "floors"`: finished after the mesh
    was flown, with a height estimated from the floor count.
    """
    newer = footprints[(footprints["source"] == "floors") & footprints["street"].notna()]
    boxes = []
    for geometry, height, street in zip(newer.geometry, newer["height"], newer["street"]):
        box = _extrude_building(geometry, float(height) + NEW_BUILDING_SINK_M)
        if box is not None:
            box.apply_translation([0.0, 0.0, float(street) - NEW_BUILDING_SINK_M])
            boxes.append(box)
    if not boxes:
        return mesh, 0
    return trimesh.util.concatenate([mesh, *boxes]), len(boxes)


_worker: dict = {}


def _init_worker(caster: SunCaster, origins: np.ndarray, groups: np.ndarray) -> None:
    _worker.update(caster=caster, origins=origins, groups=groups)


def _cast(direction: np.ndarray) -> np.ndarray:
    return _worker["caster"].in_sun(_worker["origins"], direction, _worker["groups"])


def cast_all(
    caster: SunCaster,
    origins: np.ndarray,
    groups: np.ndarray,
    directions: list[np.ndarray],
    workers: int,
) -> list[np.ndarray]:
    """Sun/shade of every origin for each sun direction, spread over processes."""
    if workers <= 1 or len(directions) < 4:
        return [caster.in_sun(origins, direction, groups) for direction in directions]
    # Forked workers share the mesh instead of each receiving a copy.
    methods = multiprocessing.get_all_start_methods()
    context = multiprocessing.get_context("fork" if "fork" in methods else None)
    with ProcessPoolExecutor(
        max_workers=workers,
        mp_context=context,
        initializer=_init_worker,
        initargs=(caster, origins, groups),
    ) as pool:
        return list(pool.map(_cast, directions, chunksize=4))


def _validate_sun(latitude: float, longitude: float) -> None:
    midsummer = datetime(2026, 6, 21, 12, 0, tzinfo=HELSINKI_TZ)
    midwinter = datetime(2026, 12, 21, 12, 0, tzinfo=HELSINKI_TZ)
    summer_pos = sun_position(latitude, longitude, midsummer)
    winter_pos = sun_position(latitude, longitude, midwinter)
    print(
        "Sun altitude check:",
        f"midsummer={summer_pos.altitude_deg:.2f}deg",
        f"midwinter={winter_pos.altitude_deg:.2f}deg",
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Precompute sun/shade table for terraces.",
    )
    parser.add_argument(
        "--buildings",
        default=str(DEFAULT_BUILDINGS_PATH),
        help="Path to buildings parquet file.",
    )
    parser.add_argument(
        "--terraces",
        default=str(DEFAULT_TERRACES_PATH),
        help="Path to terraces GeoJSON.",
    )
    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT_PATH),
        help="Output parquet path for sun/shade table.",
    )
    parser.add_argument(
        "--polygons",
        default=str(DEFAULT_POLYGONS_PATH),
        help="Terrace permit polygons GeoJSON (from fetch_terrace_polygons).",
    )
    parser.add_argument(
        "--mesh-root",
        default=str(DEFAULT_MESH_ROOT),
        help="Root directory for Helsinki 3D mesh tiles (OBJ).",
    )
    parser.add_argument(
        "--mesh-lod",
        default=DEFAULT_MESH_LOD,
        help=f"Mesh level of detail to ray cast against (default: {DEFAULT_MESH_LOD}).",
    )
    parser.add_argument(
        "--start-date",
        default="2026-01-01",
        help="Start date for time grid (YYYY-MM-DD).",
    )
    parser.add_argument(
        "--end-date",
        default="2026-12-31",
        help="End date for time grid (YYYY-MM-DD).",
    )
    parser.add_argument(
        "--day-step",
        type=int,
        default=14,
        help="Day step for sampling (default: 14).",
    )
    parser.add_argument(
        "--start-hour",
        type=int,
        default=8,
        help="First hour of the daily time grid (default: 8).",
    )
    parser.add_argument(
        "--end-hour",
        type=int,
        default=23,
        help="Last hour of the daily time grid, inclusive (default: 23).",
    )
    parser.add_argument(
        "--minute-step",
        type=int,
        default=30,
        help="Minutes between samples within the day (default: 30 = half-hour).",
    )
    parser.add_argument(
        "--latitude",
        type=float,
        default=60.1695,
        help="Latitude for sun position calculations (default: Helsinki center).",
    )
    parser.add_argument(
        "--longitude",
        type=float,
        default=24.9417,
        help="Longitude for sun position calculations (default: Helsinki center).",
    )
    parser.add_argument(
        "--blocks",
        default=str(DEFAULT_BLOCKS_PATH),
        help="Building footprints (from build_city_blocks), for the buildings newer than the mesh.",
    )
    parser.add_argument(
        "--roads",
        default="data/processed/map_roads.parquet",
        help="Street centrelines (from fetch_map_base): a wall facing a street is preferred for the terrace.",
    )
    parser.add_argument(
        "--overrides",
        default=str(DEFAULT_OVERRIDES_PATH),
        help="Hand-made corrections; its `terrace_points` say where a venue's terrace is.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=min(4, os.cpu_count() or 1),
        help="Processes to ray cast with (default: up to 4; each needs about 1 GB at L17).",
    )
    parser.add_argument(
        "--allow-uncovered",
        action="store_true",
        help="Compute even if some terraces lie outside the mesh (they will read as always sunny).",
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Print sun altitude sanity checks.",
    )
    args = parser.parse_args()

    if args.validate:
        _validate_sun(args.latitude, args.longitude)

    buildings_path = pathlib.Path(args.buildings)
    terraces_path = pathlib.Path(args.terraces)
    output_path = pathlib.Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    terraces = load_terraces(terraces_path)
    blocks_path = pathlib.Path(args.blocks)
    footprints = None
    mesh_root = pathlib.Path(args.mesh_root)
    obj_paths = collect_obj_paths(mesh_root, args.mesh_lod) if mesh_root.exists() else []

    if obj_paths:
        print(f"Loading {len(obj_paths)} mesh tiles ({args.mesh_lod}) from {mesh_root}")
        mesh = load_mesh_from_objs(obj_paths)
        terraces_local = terraces_to_local_crs(terraces, target_crs="EPSG:3879")
        mesh_includes_terrain = True
        if blocks_path.exists():
            footprints = gpd.read_parquet(blocks_path).to_crs(terraces_local.crs)
            if "source" in footprints:
                mesh, added = add_newer_buildings(mesh, footprints)
                print(f"Added {added} buildings newer than the mesh")
    else:
        print(f"No mesh tiles under {mesh_root}; falling back to {buildings_path}")
        buildings = _load_buildings(buildings_path)
        terraces_local = terraces_to_local_crs(
            terraces, target_crs=buildings.crs or "EPSG:3879"
        )
        mesh = build_building_mesh(buildings)
        mesh_includes_terrain = False

    # One caster does both the ground probes and the sun tests.
    caster = SunCaster(mesh)
    del mesh

    polygons_path = pathlib.Path(args.polygons)
    polygons_by_id: dict[str, object] = {}
    if polygons_path.exists():
        polygons = gpd.read_file(polygons_path).to_crs(terraces_local.crs)
        polygons_by_id = dict(
            zip(polygons["terrace_id"].astype(str), polygons.geometry)
        )

    # Hand-placed terrace spots and hand-traced terrace outlines, in the terraces' CRS.
    overrides = load_overrides(args.overrides)
    traced = dict(zip(overrides.terrace_outlines, gpd.GeoSeries(
        [shapely.Polygon(corners) for corners in overrides.terrace_outlines.values()], crs="EPSG:4326",
    ).to_crs(terraces_local.crs))) if overrides.terrace_outlines else {}
    placed = overrides.terrace_points
    placed_local = dict(zip(placed, gpd.GeoSeries(
        gpd.points_from_xy([p[0] for p in placed.values()], [p[1] for p in placed.values()]), crs="EPSG:4326",
    ).to_crs(terraces_local.crs))) if placed else {}

    terrace_points = []
    terrace_ids = []
    sources = []
    elevated_ids = set()
    id_series = terraces_local.get("id")
    for idx, geom in enumerate(terraces_local.geometry):
        if geom is None or geom.geom_type != "Point":
            continue
        terrace_id = str(id_series.iloc[idx]) if id_series is not None else str(idx)
        spot = placed_local.get(terrace_id, geom)
        terrace_points.append((spot.x, spot.y))
        terrace_ids.append(terrace_id)
        sources.append(terraces_local.iloc[idx].get("source"))
        if is_elevated(terraces_local.iloc[idx]):
            elevated_ids.add(terrace_ids[-1])

    if not terrace_points:
        print("No terrace points found; nothing to compute.")
        return 1

    # Build ray origins. Terraces with a real permit polygon are sampled on a
    # dense grid across the polygon; single-point bars approximate the terrace
    # with a street-level cluster around the relocated point. Both yield several
    # per-point origins so a per-point sun map can show which parts are lit.
    polygon_origins: list[np.ndarray | None] = []
    fallback_indices = []
    uncovered_points = 0
    still_covered: dict[str, str] = {}
    for index, (terrace_id, point) in enumerate(zip(terrace_ids, terrace_points)):
        # A hand-traced outline beats a hand-placed spot, which beats the permit outline.
        polygon = traced.get(terrace_id)
        if polygon is None and terrace_id not in placed_local:
            polygon = polygons_by_id.get(terrace_id)
        if polygon is None:
            polygon_origins.append(None)
            fallback_indices.append(index)
            continue
        samples = sample_polygon_points(polygon, spacing=1.4, max_points=20)
        if mesh_includes_terrain:
            ground = sample_ground_heights(caster, samples, probe_radii=(0.0, 3.0))
            if terrace_id in overrides.under_trees:
                # What covers these points is the trees, so they stay under them.
                ground = ground_under_trees(ground)
            else:
                samples, moved, covered = uncover_points(caster, samples, ground)
                uncovered_points += int(moved.sum())
                if covered.any():
                    still_covered[terrace_id] = f"{int(covered.sum())}/{len(samples)}"
        else:
            ground = np.zeros(len(samples))
        polygon_origins.append(
            np.array([[x, y, z + 1.5] for (x, y), z in zip(samples, ground)])
        )

    if uncovered_points:
        print(f"Moved {uncovered_points} permit-outline points out from under the building skin")
    if still_covered:
        print("Permit-outline points still under cover (arcade, canopy or trees): "
              + ", ".join(f"{name} {count}" for name, count in sorted(still_covered.items())))

    fallback_points = [terrace_points[i] for i in fallback_indices]
    relocated = estimate_terrace_origins(caster, fallback_points, terrain=mesh_includes_terrain)
    # Two kinds of point are used where they stand, with no search for lower
    # ground: spots placed by hand, and, for OpenStreetMap venues inside a
    # building, the pavement in front of its wall. Curated bars keep the
    # relocation they were checked with.
    stay: dict[int, tuple[float, float]] = {
        k: fallback_points[k] for k, i in enumerate(fallback_indices) if terrace_ids[i] in placed_local
    }
    if footprints is not None and mesh_includes_terrain:
        roads_path = pathlib.Path(args.roads)
        roads = gpd.read_parquet(roads_path).to_crs(terraces_local.crs) if roads_path.exists() else None
        if roads is not None:
            roads = roads[roads["width"] >= 8]
        inside = [
            k for k, i in enumerate(fallback_indices)
            if sources[i] == "osm" and k not in stay and terrace_ids[i] not in elevated_ids
        ]
        for k, spot in zip(inside, facade_spots([fallback_points[k] for k in inside], footprints, roads)):
            if spot is not None:
                stay[k] = spot
        print(f"{len(stay) - len(placed_local)} venues are sampled in front of their building's wall")
    if stay and mesh_includes_terrain:
        order = sorted(stay)
        spots = np.array([stay[k] for k in order])
        ground = sample_ground_heights(caster, spots, probe_radii=(0.0, 2.0))
        spots, _, _ = uncover_points(caster, spots, ground)
        relocated[order] = np.column_stack([spots, ground + ORIGIN_HEIGHT_M])

    # Rooftop and upper-floor terraces stay where they are, on the surface the
    # mesh has at that spot, instead of being moved down to the street.
    on_roof = [k for k, i in enumerate(fallback_indices) if terrace_ids[i] in elevated_ids]
    if on_roof and mesh_includes_terrain:
        spots = np.array([fallback_points[k] for k in on_roof])
        tops = caster.surface_heights(spots)
        for k, (x, y), top in zip(on_roof, spots, tops):
            if not np.isnan(top):
                relocated[k] = (x, y, top + ORIGIN_HEIGHT_M)
        print("Kept at roof level: " + ", ".join(terrace_ids[fallback_indices[k]] for k in on_roof))
    fallback_clusters = [
        _street_cluster(caster, origin, mesh_includes_terrain) for origin in relocated
    ]

    origin_rows: list[np.ndarray] = []
    origin_terrace = []
    point_idx_rows = []
    fallback_cursor = 0
    for index in range(len(terrace_ids)):
        if polygon_origins[index] is not None:
            block = polygon_origins[index]
        else:
            block = fallback_clusters[fallback_cursor]
            fallback_cursor += 1
        origin_rows.append(block)
        origin_terrace.extend([index] * len(block))
        point_idx_rows.append(np.arange(len(block)))

    origins = np.vstack(origin_rows)
    origin_terrace = np.asarray(origin_terrace)
    point_idx = np.concatenate(point_idx_rows)
    sample_counts = np.bincount(origin_terrace, minlength=len(terrace_ids))

    # Outside the mesh a ray meets nothing, so a terrace would read as sunny all
    # day instead of failing. Refuse to write that.
    if mesh_includes_terrain:
        surface = caster.surface_heights(origins[:, :2], origin_terrace)
        # A ray that starts with mesh above it is under a roof, a canopy or a
        # tree, or inside the building's skin, and reads as shade all day.
        buried = surface > origins[:, 2] + BURIED_M
        if buried.any():
            counts = np.bincount(origin_terrace[buried], minlength=len(terrace_ids))
            print("Check: sample points with mesh above them: " + ", ".join(
                f"{terrace_ids[i]} {counts[i]}/{sample_counts[i]}" for i in np.flatnonzero(counts)))
        uncovered = np.isnan(surface)
        missing = sorted({terrace_ids[t] for t in origin_terrace[uncovered]})
        if missing:
            print(f"{len(missing)} terraces have sample points outside the mesh: {', '.join(missing)}",
                  file=sys.stderr)
            if not args.allow_uncovered:
                print("Download the missing tiles (pixi run download_mesh) or pass --allow-uncovered.",
                      file=sys.stderr)
                return 1
    unknown = sorted((set(placed_local) | set(traced)) - set(terrace_ids))
    if unknown:
        print(f"Overrides name venues that are not in the list: {', '.join(unknown)}", file=sys.stderr)
    print(
        f"{len(terrace_ids) - len(fallback_indices)} terraces use an outline (permit or hand-traced), "
        f"{len(fallback_indices)} use street-cluster fallback; {len(traced)} outlines and "
        f"{len(set(placed_local) - set(traced))} spots are placed by hand; "
        f"{len(origins)} sample points total"
    )

    start_date = datetime.fromisoformat(args.start_date).date()
    end_date = datetime.fromisoformat(args.end_date).date()
    times = _time_grid(args.start_hour, args.end_hour, args.minute_step)
    datetimes = _build_datetimes(
        start_date=start_date,
        end_date=end_date,
        day_step=args.day_step,
        times=times,
        tz=HELSINKI_TZ,
    )

    n_dt, n_or = len(datetimes), len(origins)
    positions = [sun_position(args.latitude, args.longitude, current) for current in datetimes]
    daylight = [di for di, position in enumerate(positions) if position.altitude_deg > 0]
    print(f"Ray casting {n_or} points at {len(daylight)} daylight moments on {args.workers} processes")
    results = cast_all(
        caster, origins, origin_terrace, [positions[di].direction for di in daylight], args.workers
    )
    sun_matrix = np.zeros((n_dt, n_or), dtype=bool)  # per-datetime, per-point
    for di, sunny in zip(daylight, results, strict=True):
        sun_matrix[di] = sunny

    records = []
    for current, sunny in zip(datetimes, sun_matrix, strict=True):
        fraction = (
            np.bincount(origin_terrace, weights=sunny, minlength=len(terrace_ids))
            / sample_counts
        )
        for terrace_id, value in zip(terrace_ids, fraction, strict=True):
            records.append(
                {
                    "terrace_id": terrace_id,
                    "datetime": current,
                    "in_sun": bool(value >= 0.5),
                    "sun_fraction": float(value),
                }
            )

    # A street-level terrace is never lit, or never shaded, all year round.
    lit = np.bincount(origin_terrace, weights=sun_matrix[daylight].sum(axis=0), minlength=len(terrace_ids))
    share = lit / (sample_counts * max(len(daylight), 1))
    always = [terrace_ids[i] for i in np.flatnonzero(share > 0.97)]
    never = [terrace_ids[i] for i in np.flatnonzero(share < 0.03)]
    if always:
        print(f"Check: sunny in over 97% of daylight samples ({len(always)}): {', '.join(always)}")
    if never:
        print(f"Check: sunny in under 3% of daylight samples ({len(never)}): {', '.join(never)}")

    table = pd.DataFrame.from_records(records)
    table.to_parquet(output_path, index=False)
    print(f"Wrote {len(table)} rows to {output_path}")

    # --- Per-point outputs for the terrace sun-map infographic ---
    out_dir = output_path.parent
    lonlat = gpd.GeoSeries(
        gpd.points_from_xy(origins[:, 0], origins[:, 1]), crs=terraces_local.crs
    ).to_crs("EPSG:4326")
    origin_terrace_ids = np.array([terrace_ids[t] for t in origin_terrace])
    points_df = pd.DataFrame(
        {
            "terrace_id": origin_terrace_ids,
            "point_idx": point_idx,
            "lon": lonlat.x.to_numpy(),
            "lat": lonlat.y.to_numpy(),
            # Height the ray starts from (N2000), so sample points can be audited.
            "z": origins[:, 2].round(2),
        }
    )
    points_df.to_parquet(out_dir / "terrace_points.parquet", index=False)

    point_sun = pd.DataFrame(
        {
            "terrace_id": np.tile(origin_terrace_ids, n_dt),
            "datetime": np.repeat(datetimes, n_or),
            "point_idx": np.tile(point_idx, n_dt),
            "in_sun": sun_matrix.reshape(-1),
        }
    )
    point_sun.to_parquet(out_dir / "point_shadows.parquet", index=False)
    print(
        f"Wrote {len(points_df)} sample points and {len(point_sun)} point-sun rows"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
