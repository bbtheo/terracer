#!/usr/bin/env python3
from __future__ import annotations

from typing import Iterable, NamedTuple

import geopandas as gpd
import numpy as np
import shapely
import trimesh


def _extrude_building(
    geometry: shapely.geometry.base.BaseGeometry, height: float
) -> trimesh.Trimesh | None:
    if geometry.is_empty or height <= 0:
        return None
    if geometry.geom_type == "MultiPolygon":
        polygons = list(geometry.geoms)
    elif geometry.geom_type == "Polygon":
        polygons = [geometry]
    else:
        return None

    meshes = []
    for polygon in polygons:
        try:
            # Proper polygon triangulation: respects concave footprints and
            # interior rings, unlike a Delaunay over the vertices.
            mesh = trimesh.creation.extrude_polygon(polygon, height)
        except (ValueError, IndexError):
            continue
        if mesh is not None and not mesh.is_empty:
            meshes.append(mesh)
    if not meshes:
        return None
    return trimesh.util.concatenate(meshes)


def build_building_mesh(
    buildings: gpd.GeoDataFrame,
    default_height: float = 12.0,
) -> trimesh.Trimesh:
    """Extrude building footprints into a single occluder mesh.

    All buildings are extruded from z=0, i.e. the mesh lives in a
    "local ground = 0" frame. Ray origins for this mesh must therefore
    use ground height 0 (see terrace_in_sun).
    """
    meshes: list[trimesh.Trimesh] = []
    for _, row in buildings.iterrows():
        height_min = row.get("height_min")
        height_max = row.get("height_max")
        height = None
        if height_min is not None and height_max is not None:
            height = float(height_max) - float(height_min)
        if height is None or not np.isfinite(height) or height <= 0:
            height = default_height

        mesh = _extrude_building(row.geometry, height)
        if mesh is None:
            continue
        meshes.append(mesh)

    if not meshes:
        raise ValueError("No building meshes could be created from input geometries.")

    return trimesh.util.concatenate(meshes)


def _caster(mesh: trimesh.Trimesh | SunCaster) -> SunCaster:
    return mesh if isinstance(mesh, SunCaster) else SunCaster(mesh)


def _ring_offsets(probe_radii: tuple[float, ...], n_angles: int) -> np.ndarray:
    """Probe offsets around a point: the centre for radius 0, a ring otherwise."""
    angles = np.linspace(0.0, 2.0 * np.pi, n_angles, endpoint=False)
    offsets = []
    for radius in probe_radii:
        if radius == 0.0:
            offsets.append((0.0, 0.0))
        else:
            offsets.extend((radius * np.cos(angle), radius * np.sin(angle)) for angle in angles)
    return np.array(offsets, dtype=float)


def sample_ground_heights(
    mesh: trimesh.Trimesh | SunCaster,
    points: Iterable[tuple[float, float]],
    probe_radii: tuple[float, ...] = (0.0, 4.0, 8.0, 12.0),
    n_angles: int = 8,
) -> np.ndarray:
    """Estimate the street-level elevation of `mesh` at each (x, y) point.

    Terrace points often geocode to the building address, which lies inside
    the building "bump" of the photogrammetric surface mesh, where looking
    straight down finds the roof, not the street. So each point is probed at
    the point itself plus rings around it, and the lowest surface found is
    taken as ground (streets are lower than roofs). Points with no surface at
    all (outside tile coverage) fall back to the median of the other points'
    heights.
    """
    points = np.array(list(points), dtype=float).reshape(-1, 2)
    if len(points) == 0:
        return np.empty(0, dtype=float)

    offsets = _ring_offsets(probe_radii, n_angles)
    probes = (points[:, None, :] + offsets[None, :, :]).reshape(-1, 2)
    owner = np.repeat(np.arange(len(points)), len(offsets))
    surface = _caster(mesh).surface_heights(probes, owner).reshape(len(points), len(offsets))

    found = ~np.isnan(surface).all(axis=1)
    heights = np.full(len(points), np.nan)
    heights[found] = np.nanmin(surface[found], axis=1)
    if not found.all():
        heights[~found] = float(np.median(heights[found])) if found.any() else 0.0
    return heights


def uncover_points(
    mesh: trimesh.Trimesh | SunCaster,
    points: np.ndarray,
    ground: np.ndarray,
    max_cover: float = 2.5,
    reach: tuple[float, ...] = (1.0, 2.0, 3.0, 4.0),
    n_angles: int = 12,
    tolerance: float = 1.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Move points that lie under the mesh surface to the nearest open spot.

    A terrace outline usually hugs the facade, and the photogrammetric wall is
    not a clean vertical: it bulges a metre or two over the pavement. A sample
    point there has the street as its ground but the building's skin above it,
    so a ray from it starts inside the building and always reads as shade. Such
    a point is moved to the nearest spot within `reach` where the surface is
    back at street level. Points with nothing open in reach (an arcade, a wide
    canopy, a big tree) stay where they are.

    Returns the points, a mask of those that moved and a mask of those still
    covered.
    """
    points = np.array(points, dtype=float).reshape(-1, 2)
    ground = np.asarray(ground, dtype=float)
    caster = _caster(mesh)
    covered = caster.surface_heights(points) - ground > max_cover
    moved = np.zeros(len(points), dtype=bool)
    if not covered.any():
        return points, moved, covered

    offsets = _ring_offsets(reach, n_angles)
    which = np.flatnonzero(covered)
    probes = (points[which, None, :] + offsets[None, :, :]).reshape(-1, 2)
    owner = np.repeat(np.arange(len(which)), len(offsets))
    surface = caster.surface_heights(probes, owner).reshape(len(which), len(offsets))
    for row, index in enumerate(which):
        # Offsets are ordered by ring radius, so the first open one is the nearest.
        is_open = surface[row] <= ground[index] + tolerance
        if is_open.any():
            points[index] += offsets[int(np.argmax(is_open))]
            moved[index] = True
    return points, moved, covered & ~moved


def surface_heights(mesh: trimesh.Trimesh | SunCaster, points: np.ndarray) -> np.ndarray:
    """Height of the top surface of `mesh` at each (x, y); NaN where there is none."""
    return _caster(mesh).surface_heights(points)


def estimate_terrace_origins(
    mesh: trimesh.Trimesh | SunCaster,
    points: Iterable[tuple[float, float]],
    origin_height: float = 1.5,
    terrain: bool = True,
    probe_radii: tuple[float, ...] = (0.0, 4.0, 8.0, 12.0, 16.0, 20.0),
    n_angles: int = 8,
    street_tolerance: float = 1.5,
) -> np.ndarray:
    """Build ray origins for terrace points, relocating points stuck inside buildings.

    POI coordinates (e.g. from OSM) usually sit inside the building footprint.
    In the photogrammetric city mesh the surface there is the roof, so a ray
    cast from that xy starts inside the building volume and always reports
    shade. Each point is probed looking straight down (centre + rings); ground
    is the lowest surface, and if the centre lands well above ground the origin
    is moved to the nearest street-level probe, i.e. the sidewalk in front of
    the bar. With terrain=False (extruded-buildings mesh in a ground=0 frame)
    "street level" means no surface at all.

    Returns an (n, 3) array of ray origins, origin_height metres above ground.
    """
    points = np.array(list(points), dtype=float).reshape(-1, 2)
    if len(points) == 0:
        return np.empty((0, 3), dtype=float)

    offsets = _ring_offsets(probe_radii, n_angles)
    per_point = len(offsets)
    probes = (points[:, None, :] + offsets[None, :, :]).reshape(-1, 2)
    owner = np.repeat(np.arange(len(points)), per_point)
    surface = _caster(mesh).surface_heights(probes, owner)

    result = np.empty((len(points), 3), dtype=float)
    for point_index, (x, y) in enumerate(points):
        zs = surface[point_index * per_point : (point_index + 1) * per_point]
        if terrain:
            hits = zs[~np.isnan(zs)]
            ground = float(hits.min()) if len(hits) else 0.0
            street_like = ~np.isnan(zs) & (zs <= ground + street_tolerance)
        else:
            ground = 0.0
            street_like = np.isnan(zs)

        if street_like[0]:
            chosen = 0
        else:
            # offsets are ordered by ring radius, so the first street-like
            # probe is the closest one.
            candidates = np.flatnonzero(street_like)
            chosen = int(candidates[0]) if len(candidates) else 0

        dx, dy = offsets[chosen]
        result[point_index] = (x + dx, y + dy, ground + origin_height)
    return result


def origins_in_sun(
    mesh: trimesh.Trimesh,
    origins: np.ndarray,
    direction: np.ndarray,
    standoff: float = 2.0,
) -> np.ndarray:
    """True where the ray from each origin toward the sun is unobstructed."""
    shifted = origins + direction.reshape(1, 3) * standoff
    return ~ray_occluded(mesh, shifted, direction)


def ray_occluded(
    mesh: trimesh.Trimesh,
    origins: np.ndarray,
    direction: np.ndarray,
) -> np.ndarray:
    directions = np.repeat(direction.reshape(1, 3), len(origins), axis=0)
    return mesh.ray.intersects_any(origins, directions)


def terrace_in_sun(
    mesh: trimesh.Trimesh,
    points: Iterable[tuple[float, float]],
    direction: np.ndarray,
    ground_heights: np.ndarray | None = None,
    origin_height: float = 1.5,
    standoff: float = 2.0,
) -> np.ndarray:
    """Return a boolean array: True where the ray toward the sun is unobstructed.

    `ground_heights` gives the terrain elevation at each point (same order);
    ray origins are placed `origin_height` metres above it. Omit it only for
    meshes built in a ground=0 frame (build_building_mesh). `standoff` moves
    each origin along the ray so that a slightly-too-low ground estimate
    cannot make the ray graze the terrain skin right at its start.
    """
    points = list(points)
    if ground_heights is None:
        ground_heights = np.zeros(len(points), dtype=float)
    origins = np.array(
        [[x, y, float(z) + origin_height] for (x, y), z in zip(points, ground_heights, strict=True)],
        dtype=float,
    )
    return origins_in_sun(mesh, origins, direction, standoff=standoff)


class SunCaster:
    """Sun/shade tests for many points against one sun direction at a time.

    Every ray at a given moment is parallel, so the test collapses to two
    dimensions: look along the sun's direction, and a point is shaded when some
    triangle covers it and lies nearer the sun. That avoids the per-ray search
    of `mesh.ray`, whose cost and memory grow with the extent of the mesh, and
    makes a city-sized mesh as quick as a neighbourhood. Looking straight down
    the same way gives the height of the surface (`surface_heights`).
    """

    # Triangles wider than this (flat sea, big roofs) are few; they are tested
    # against every group so the search window for the rest can stay narrow.
    WIDE_M = 25.0
    # The coarse pass runs in single precision to halve its memory; boxes are
    # widened by this much so rounding can never drop a real candidate.
    SLACK_M = 0.05

    def __init__(self, mesh: trimesh.Trimesh) -> None:
        vertices = np.asarray(mesh.vertices, dtype=float)
        # Work near the origin: city coordinates are in the tens of millions.
        self.centre = vertices.mean(axis=0)
        self.vertices = vertices - self.centre
        self.vertices32 = self.vertices.astype(np.float32)
        self.faces = np.asarray(mesh.faces, dtype=np.int32)
        self._from_above: _View | None = None

    def _view(self, basis: np.ndarray, behind: float | None = None) -> _View:
        """The mesh seen along the third column of `basis`, indexed for lookups.
        Triangles wholly at or below depth `behind` are left out."""
        seen = self.vertices32 @ basis.astype(np.float32)
        corners = [seen[self.faces[:, k]] for k in range(3)]
        low = np.minimum(np.minimum(corners[0], corners[1]), corners[2])
        high = np.maximum(np.maximum(corners[0], corners[1]), corners[2])
        del seen, corners
        low[:, :2] -= self.SLACK_M
        high += self.SLACK_M
        useful = np.ones(len(low), dtype=bool) if behind is None else high[:, 2] > behind
        wide = useful & (high[:, 0] - low[:, 0] > self.WIDE_M)
        narrow = np.flatnonzero(useful & ~wide)
        narrow = narrow[np.argsort(low[narrow, 0], kind="stable")]
        return _View(basis, low, high, narrow, low[narrow, 0], np.flatnonzero(wide))

    def _candidates(self, view: _View, group: np.ndarray, depth: float | None) -> np.ndarray:
        """Triangles that could cover any of a group of nearby points, as seen
        in `view` (double precision, one row of three corners each)."""
        first_corner, last_corner = group.min(axis=0), group.max(axis=0)
        # Needles in the array's own precision: a float64 needle makes numpy
        # convert the whole array on every call.
        start = np.float32(first_corner[0] - self.WIDE_M - 3 * self.SLACK_M)
        stop = np.float32(last_corner[0] + self.SLACK_M)
        first = np.searchsorted(view.narrow_start, start, side="left")
        last = np.searchsorted(view.narrow_start, stop, side="right")
        candidates = np.concatenate([view.narrow[first:last], view.wide])
        keep = (
            (view.high[candidates, 0] >= first_corner[0])
            & (view.low[candidates, 0] <= last_corner[0])
            & (view.high[candidates, 1] >= first_corner[1])
            & (view.low[candidates, 1] <= last_corner[1])
        )
        if depth is not None:
            keep &= view.high[candidates, 2] > depth
        # The exact test is in double precision, on the few that are left.
        return self.vertices[self.faces[candidates[keep]]] @ view.basis

    def in_sun(
        self,
        origins: np.ndarray,
        direction: np.ndarray,
        groups: np.ndarray | None = None,
        standoff: float = 2.0,
    ) -> np.ndarray:
        """True where the ray from each origin toward the sun is unobstructed.

        `groups` labels origins that sit close together (one label per
        terrace); candidates are looked up once per group.
        """
        origins = np.asarray(origins, dtype=float)
        if len(origins) == 0:
            return np.empty(0, dtype=bool)

        toward_sun = np.asarray(direction, dtype=float)
        toward_sun = toward_sun / np.linalg.norm(toward_sun)
        helper = np.array([0.0, 0.0, 1.0]) if abs(toward_sun[2]) < 0.99 else np.array([1.0, 0.0, 0.0])
        side = np.cross(toward_sun, helper)
        side /= np.linalg.norm(side)
        up = np.cross(toward_sun, side)
        # Columns: across, along (the plane seen from the sun) and depth toward it.
        basis = np.column_stack([side, up, toward_sun])

        points = (origins - self.centre) @ basis
        points[:, 2] += standoff
        # Nothing behind every point can shade any of them.
        view = self._view(basis, behind=points[:, 2].min())

        sunny = np.ones(len(origins), dtype=bool)
        for members in _grouped(groups, len(origins)):
            group = points[members]
            triangles = self._candidates(view, group, depth=group[:, 2].min())
            if len(triangles):
                sunny[members] = _top_hits(triangles, group) <= group[:, 2]
        return sunny

    def surface_heights(self, points: np.ndarray, groups: np.ndarray | None = None) -> np.ndarray:
        """Height of the mesh's top surface at each (x, y); NaN where there is none."""
        points = np.asarray(points, dtype=float).reshape(-1, 2)
        heights = np.full(len(points), np.nan)
        if len(points) == 0:
            return heights
        if self._from_above is None:
            self._from_above = self._view(np.eye(3))
        local = points - self.centre[:2]
        for members in _grouped(groups, len(points)):
            group = local[members]
            triangles = self._candidates(self._from_above, group, depth=None)
            if len(triangles):
                heights[members] = _top_hits(triangles, group)
        heights[np.isneginf(heights)] = np.nan
        return heights + self.centre[2]


class _View(NamedTuple):
    basis: np.ndarray
    low: np.ndarray
    high: np.ndarray
    narrow: np.ndarray
    narrow_start: np.ndarray
    wide: np.ndarray


def _grouped(groups: np.ndarray | None, count: int) -> list[np.ndarray]:
    """Index arrays of the points sharing each group label."""
    if groups is None:
        return [np.array([i]) for i in range(count)]
    groups = np.asarray(groups)
    order = np.argsort(groups, kind="stable")
    return np.split(order, np.flatnonzero(np.diff(groups[order])) + 1)


def _top_hits(triangles: np.ndarray, points: np.ndarray) -> np.ndarray:
    """For each point (across, along, ...): the greatest depth at which a
    triangle covers it, or -inf when none does."""
    a, b, c = triangles[:, 0], triangles[:, 1], triangles[:, 2]
    px, py = points[:, 0:1], points[:, 1:2]
    area = (b[:, 1] - c[:, 1]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (a[:, 1] - c[:, 1])
    facing = np.abs(area) > 1e-12  # edge-on triangles cover nothing
    area = np.where(facing, area, 1.0)
    w0 = ((b[:, 1] - c[:, 1]) * (px - c[:, 0]) + (c[:, 0] - b[:, 0]) * (py - c[:, 1])) / area
    w1 = ((c[:, 1] - a[:, 1]) * (px - c[:, 0]) + (a[:, 0] - c[:, 0]) * (py - c[:, 1])) / area
    w2 = 1.0 - w0 - w1
    depth = w0 * a[:, 2] + w1 * b[:, 2] + w2 * c[:, 2]
    covering = facing & (w0 >= 0.0) & (w1 >= 0.0) & (w2 >= 0.0)
    return np.where(covering, depth, -np.inf).max(axis=1)
