#!/usr/bin/env python3
"""Hand-made corrections to the venue list, kept in `data/venue_overrides.json`.

OpenStreetMap cannot tell an arcade cafe's tables from a terrace, or say where
on a square the seating is. This file records what local knowledge adds:

- `exclude`: OSM venues to leave out of the list (`osm_id` such as `node/123`).
- `include`: OSM venues to list although nothing in OSM or the city's permits
  says they have a terrace, although they lie outside the covered area, or
  although OSM calls them something the list otherwise skips (a nightclub).
- `hours`: a venue's opening hours (`osm_id`, and `hours` in OpenStreetMap's
  `opening_hours` syntax), for venues OSM gives none for or gets wrong. They
  replace the OSM tag. `source` and `checked` say where and when they were read.
- `names`: the name of the venue now at an OSM venue's spot (`osm_id`, `name`),
  for a place that changed hands while OSM still has the old one. `was` keeps
  the old name for the reader. The venue gets a new id from the new name, so
  prices reported for the old place do not carry over.
- `addresses`: a venue's street address (`osm_id`, `address`), for venues OSM
  gives none for or gets wrong. It replaces the one made from OSM's tags.
- `terrace_points`: where a venue's terrace is, by venue `id`. The sun/shade
  rays start there instead of from the venue's own point or permit outline.
- `terrace_outlines`: the whole terrace, as corners (`[lat, lon]`, in order)
  traced from an aerial photo. Rays start from a grid across it. An outline
  beats a point, and both beat a permit outline. `under_trees: true` is for one
  that reaches under tree crowns: the mesh has crowns as solid lumps, so the
  ground there is taken from the open part of the outline (see
  `ground_under_trees` in `compute_shadows.py`).

`reason`, `note`, `source`, `checked` and `was` are for the reader, and so is
`name` outside `names`; the code ignores them.
"""
from __future__ import annotations

import json
import pathlib
from typing import NamedTuple

DEFAULT_OVERRIDES_PATH = pathlib.Path("data/venue_overrides.json")


class Overrides(NamedTuple):
    excluded_osm_ids: frozenset[str]
    included_osm_ids: frozenset[str]
    terrace_points: dict[str, tuple[float, float]]  # venue id -> (lon, lat)
    terrace_outlines: dict[str, list[tuple[float, float]]] = {}  # venue id -> corners as (lon, lat)
    hours: dict[str, str] = {}  # osm id -> opening hours in OSM syntax
    names: dict[str, str] = {}  # osm id -> the venue's name now
    addresses: dict[str, str] = {}  # osm id -> street address
    under_trees: frozenset[str] = frozenset()  # ids of outlines that reach under tree crowns


def load_overrides(path: pathlib.Path | str = DEFAULT_OVERRIDES_PATH) -> Overrides:
    path = pathlib.Path(path)
    if not path.exists():
        return Overrides(frozenset(), frozenset(), {})
    data = json.loads(path.read_text(encoding="utf-8"))
    return Overrides(
        frozenset(entry["osm_id"] for entry in data.get("exclude", [])),
        frozenset(entry["osm_id"] for entry in data.get("include", [])),
        {entry["id"]: (float(entry["lon"]), float(entry["lat"])) for entry in data.get("terrace_points", [])},
        {
            entry["id"]: [(float(lon), float(lat)) for lat, lon in entry["outline"]]
            for entry in data.get("terrace_outlines", [])
        },
        {entry["osm_id"]: entry["hours"] for entry in data.get("hours", [])},
        {entry["osm_id"]: entry["name"] for entry in data.get("names", [])},
        {entry["osm_id"]: entry["address"] for entry in data.get("addresses", [])},
        frozenset(entry["id"] for entry in data.get("terrace_outlines", []) if entry.get("under_trees")),
    )
