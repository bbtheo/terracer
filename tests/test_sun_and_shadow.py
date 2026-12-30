from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import shapely
import trimesh
from shapely.geometry import Polygon

from src.core.mesh import collect_obj_paths
from src.core.shadow import (
    SunCaster,
    build_building_mesh,
    estimate_terrace_origins,
    origins_in_sun,
    sample_ground_heights,
    surface_heights,
    terrace_in_sun,
    uncover_points,
)
from src.core.sun import sun_position

import geopandas as gpd

HELSINKI = (60.1695, 24.9417)
TZ = ZoneInfo("Europe/Helsinki")


def test_noon_sun_is_in_the_south():
    # At solar noon in Helsinki the sun is due south: the direction vector
    # (x=east, y=north, z=up) must point south (negative y) and up.
    pos = sun_position(*HELSINKI, datetime(2024, 6, 21, 13, 20, tzinfo=TZ))
    assert 170 < pos.azimuth_deg < 190
    x, y, z = pos.direction
    assert y < -0.5
    assert abs(x) < 0.3
    assert z > 0.5


def test_morning_sun_is_in_the_east():
    pos = sun_position(*HELSINKI, datetime(2024, 6, 21, 8, 0, tzinfo=TZ))
    x, y, z = pos.direction
    assert x > 0.5  # east
    assert z > 0


def test_collect_obj_paths_matches_tile_names(tmp_path):
    (tmp_path / "Tile_+017_+000_L13.obj").touch()
    (tmp_path / "Tile_+017_+000_L14_0.obj").touch()
    (tmp_path / "Tile_+017_+000_L15_00.obj").touch()
    assert [p.name for p in collect_obj_paths(tmp_path, "L13")] == [
        "Tile_+017_+000_L13.obj"
    ]
    assert [p.name for p in collect_obj_paths(tmp_path, "L14")] == [
        "Tile_+017_+000_L14_0.obj"
    ]


def _wall_mesh():
    # A 20 m tall wall along the x (east) axis, 1 m thick, centred at y=0.
    footprint = Polygon([(-10, -0.5), (10, -0.5), (10, 0.5), (-10, 0.5)])
    gdf = gpd.GeoDataFrame(
        {"height_min": [0.0], "height_max": [20.0]}, geometry=[footprint]
    )
    return build_building_mesh(gdf)


def test_wall_shades_point_opposite_the_sun():
    mesh = _wall_mesh()
    # Sun low in the south: a point just north of the wall is shaded,
    # a point south of the wall is in sun.
    sun_from_south = np.array([0.0, -np.cos(np.deg2rad(20)), np.sin(np.deg2rad(20))])
    north_point, south_point = (0.0, 5.0), (0.0, -5.0)
    result = terrace_in_sun(mesh, [north_point, south_point], sun_from_south)
    assert not result[0]
    assert result[1]


def test_high_sun_clears_the_wall():
    mesh = _wall_mesh()
    sun_steep = np.array([0.0, -np.cos(np.deg2rad(80)), np.sin(np.deg2rad(80))])
    result = terrace_in_sun(mesh, [(0.0, 5.0)], sun_steep)
    assert result[0]


def test_concave_footprint_does_not_overshadow():
    # L-shaped building; a point inside the concave notch with the sun
    # directly overhead-ish from the open side must be in sun. The old
    # Delaunay triangulation filled the notch with phantom roof.
    footprint = Polygon([(0, 0), (10, 0), (10, 4), (4, 4), (4, 10), (0, 10)])
    gdf = gpd.GeoDataFrame(
        {"height_min": [0.0], "height_max": [10.0]}, geometry=[footprint]
    )
    mesh = build_building_mesh(gdf)
    straight_up = np.array([0.0, 0.0, 1.0])
    result = terrace_in_sun(mesh, [(7.0, 7.0)], straight_up)
    assert result[0]


def test_sample_ground_heights_on_box():
    box = trimesh.creation.box(bounds=[[-5, -5, 0], [5, 5, 3]])
    heights = sample_ground_heights(box, [(0.0, 0.0)])
    assert np.isclose(heights[0], 3.0)


def _city_scene():
    # Flat ground with one 20 m building in the middle, like a mesh tile.
    ground = trimesh.creation.box(bounds=[[-50, -50, -1], [50, 50, 0]])
    building = trimesh.creation.box(bounds=[[-5, -5, 0], [5, 5, 20]])
    return trimesh.util.concatenate([ground, building])


def test_point_inside_building_is_relocated_to_street():
    # A POI geocoded inside the building footprint must not read as
    # permanently shaded: its ray origin moves to the nearest street spot.
    mesh = _city_scene()
    origins = estimate_terrace_origins(mesh, [(0.0, 0.0)])
    x, y, z = origins[0]
    assert np.hypot(x, y) > 5.0  # outside the footprint
    assert np.isclose(z, 1.5, atol=0.1)  # street level + origin height
    straight_up = np.array([0.0, 0.0, 1.0])
    assert origins_in_sun(mesh, origins, straight_up)[0]


def test_sample_polygon_points_covers_polygon():
    from src.core.terraces import sample_polygon_points

    terrace = Polygon([(0, 0), (8, 0), (8, 4), (0, 4)])
    points = sample_polygon_points(terrace, spacing=2.0, max_points=16)
    assert 4 <= len(points) <= 16
    assert all(terrace.contains(shapely.geometry.Point(x, y)) for x, y in points)

    sliver = Polygon([(0, 0), (0.5, 0), (0.5, 0.5), (0, 0.5)])
    assert len(sample_polygon_points(sliver, spacing=2.0)) == 1


def test_point_on_street_is_not_relocated():
    mesh = _city_scene()
    origins = estimate_terrace_origins(mesh, [(20.0, 20.0)])
    assert np.allclose(origins[0], [20.0, 20.0, 1.5], atol=0.1)


def test_sun_caster_agrees_with_ray_casting():
    # The fast parallel-ray test must give the answers the mesh ray engine gives.
    mesh = _city_scene()
    rng = np.random.default_rng(7)
    origins = np.column_stack([rng.uniform(-45, 45, 300), rng.uniform(-45, 45, 300), np.full(300, 1.5)])
    origins = origins[(np.abs(origins[:, 0]) > 6) | (np.abs(origins[:, 1]) > 6)]  # not inside the building
    groups = (np.arange(len(origins)) // 7)
    caster = SunCaster(mesh)
    for azimuth, altitude in [(90, 10), (135, 25), (180, 50), (250, 15), (300, 4), (0, 89.9)]:
        az, alt = np.deg2rad(azimuth), np.deg2rad(altitude)
        direction = np.array([np.sin(az) * np.cos(alt), np.cos(az) * np.cos(alt), np.sin(alt)])
        expected = origins_in_sun(mesh, origins, direction)
        assert 0 < expected.sum() < len(expected) or altitude > 80
        assert (caster.in_sun(origins, direction, groups) == expected).all()
        assert (caster.in_sun(origins, direction) == expected).all()


def test_sun_caster_handles_city_coordinates():
    # Helsinki coordinates are in the tens of millions; precision must survive.
    mesh = _city_scene()
    mesh.apply_translation([25_496_000.0, 6_673_000.0, 12.0])
    origin = np.array([[25_496_000.0, 6_673_010.0, 13.5]])
    low_south = np.array([0.0, -np.cos(np.deg2rad(20)), np.sin(np.deg2rad(20))])
    low_north = np.array([0.0, np.cos(np.deg2rad(20)), np.sin(np.deg2rad(20))])
    caster = SunCaster(mesh)
    assert not caster.in_sun(origin, low_south)[0]  # the building is to the south
    assert caster.in_sun(origin, low_north)[0]


def test_surface_heights_reports_gaps():
    mesh = _city_scene()
    heights = surface_heights(mesh, np.array([[0.0, 0.0], [20.0, 20.0], [500.0, 0.0]]))
    assert np.isclose(heights[0], 20.0) and np.isclose(heights[1], 0.0)
    assert np.isnan(heights[2])  # outside the mesh


def test_ground_probes_take_a_caster():
    # One caster serves the ground probes and the sun tests alike.
    caster = SunCaster(_city_scene())
    assert np.isclose(sample_ground_heights(caster, [(0.0, 0.0)])[0], 0.0)  # street, not the roof
    origins = estimate_terrace_origins(caster, [(0.0, 0.0)])
    assert np.hypot(*origins[0][:2]) > 5.0 and np.isclose(origins[0][2], 1.5, atol=0.1)
    heights = caster.surface_heights(np.array([[0.0, 0.0], [20.0, 20.0], [500.0, 0.0]]), np.array([0, 0, 1]))
    assert np.isclose(heights[0], 20.0) and np.isclose(heights[1], 0.0) and np.isnan(heights[2])


def test_newer_buildings_are_added_as_boxes():
    from src.preprocessing.compute_shadows import add_newer_buildings

    ground = trimesh.creation.box(bounds=[[-50, -50, -1], [50, 50, 0]])
    footprints = gpd.GeoDataFrame(
        {"height": [20.0, 30.0], "source": ["floors", "mesh"], "street": [0.0, 0.0]},
        geometry=[shapely.box(-5, -5, 5, 5), shapely.box(20, 20, 30, 30)],
    )
    mesh, added = add_newer_buildings(ground, footprints)
    assert added == 1  # only the building the mesh lacks
    heights = surface_heights(mesh, np.array([[0.0, 0.0], [25.0, 25.0]]))
    assert np.isclose(heights[0], 20.0) and np.isclose(heights[1], 0.0)


def test_rooftop_venues_are_recognised():
    import pandas as pd

    from src.preprocessing.compute_shadows import is_elevated

    assert is_elevated(pd.Series({"name": "Ateljée Bar", "level": 14.0}))
    assert is_elevated(pd.Series({"name": "Rooftop Bar Humu", "level": None}))
    assert not is_elevated(pd.Series({"name": "Kappeli", "level": float("nan")}))
    assert not is_elevated(pd.Series({"name": "Upstairs", "level": 1.0}))
    assert not is_elevated(pd.Series({"name": "No level column"}))


def test_mesh_archive_names():
    from src.preprocessing.download_mesh_tiles import _archive_code, _wanted

    assert _archive_code(25_496_500.0, 6_674_500.0) == "674496x2"
    assert _archive_code(25_499_999.0, 6_670_000.0) == "670498x2"
    assert _wanted("674496a1/Tile_+031_+025_L13.obj", 17)
    assert _wanted("674496a1/Tile_+031_+025_L17_0001.obj", 17)
    assert _wanted("metadata.xml", 17)
    assert not _wanted("674496a1/Tile_+031_+025_L18_00010.obj", 17)


def test_points_under_the_building_skin_move_out():
    # A wall that leans out over the pavement, like the photogrammetric mesh
    # does: a terrace point against the facade must not stay beneath it.
    ground = trimesh.creation.box(bounds=[[-50, -50, -1], [50, 50, 0]])
    building = trimesh.creation.box(bounds=[[-5, -5, 0], [5, 5, 20]])
    bulge = trimesh.creation.box(bounds=[[5, -5, 3], [8, 5, 20]])
    mesh = trimesh.util.concatenate([ground, building, bulge])
    points = np.array([[6.0, 0.0], [11.0, 0.0]])
    ground_z = sample_ground_heights(mesh, points, probe_radii=(0.0, 3.0))
    assert np.allclose(ground_z, 0.0)
    fixed, moved, covered = uncover_points(mesh, points, ground_z)
    assert moved.tolist() == [True, False] and not covered.any()
    assert fixed[0][0] > 8.0 and np.allclose(fixed[1], points[1])
    high_east = np.array([np.cos(np.deg2rad(60)), 0.0, np.sin(np.deg2rad(60))])
    assert terrace_in_sun(mesh, fixed, high_east, ground_heights=ground_z).all()
    # Left in place, the first point would read as shade with the sun full on it.
    assert not terrace_in_sun(mesh, points[:1], high_east, ground_heights=ground_z[:1])[0]


def test_points_with_no_open_spot_stay_put():
    ground = trimesh.creation.box(bounds=[[-50, -50, -1], [50, 50, 0]])
    canopy = trimesh.creation.box(bounds=[[-20, -20, 4], [20, 20, 4.2]])
    mesh = trimesh.util.concatenate([ground, canopy])
    points = np.array([[0.0, 0.0]])
    fixed, moved, covered = uncover_points(mesh, points, np.array([0.0]))
    assert not moved.any() and covered.all() and np.allclose(fixed, points)


def test_ground_under_a_crown_is_street_level():
    from src.preprocessing.compute_shadows import ground_under_trees

    ground = trimesh.creation.box(bounds=[[-50, -50, -1], [50, 50, 0]])
    crown = trimesh.creation.box(bounds=[[-10, -10, 0], [10, 10, 15]])  # solid to the street, as in the mesh
    mesh = trimesh.util.concatenate([ground, crown])
    points = [(0.0, 0.0), (12.0, 0.0)]
    probed = sample_ground_heights(mesh, points, probe_radii=(0.0, 3.0))
    assert np.allclose(probed, [15.0, 0.0])  # the first point finds the treetop
    assert np.allclose(ground_under_trees(probed), [0.0, 0.0])
    # A sloping terrace keeps its slope.
    assert np.allclose(ground_under_trees(np.array([18.0, 19.0, 20.0])), [18.0, 19.0, 20.0])


def test_facade_spot_is_in_front_of_the_wall_that_faces_the_street():
    from shapely.geometry import LineString

    from src.preprocessing.compute_shadows import FACADE_GAP_M, facade_spots

    footprints = gpd.GeoDataFrame({"height": [20.0]}, geometry=[shapely.box(0, 0, 30, 20)])
    street = gpd.GeoDataFrame({"width": [8]}, geometry=[LineString([(-50, -8), (80, -8)])])  # runs along the south wall
    inside_near_south, inside_middle, outside = (15.0, 4.0), (15.0, 10.5), (15.0, -5.0)
    spots = facade_spots([inside_near_south, inside_middle, outside], footprints, street)
    assert np.allclose(spots[0], (15.0, -FACADE_GAP_M), atol=1.0)
    # Almost as near the north wall, but the south one faces the street.
    assert spots[1][1] < 0
    assert spots[2] is None  # already outside: left for the caller
    # Without streets the nearer wall wins.
    assert facade_spots([inside_middle], footprints, None)[0][1] > 20
