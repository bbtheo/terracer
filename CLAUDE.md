# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Quick Start

```bash
pixi install
pixi run download_mesh --insecure
pixi run shadows --validate
pixi run app
```

## Project Overview

Terracer: a Shiny for Python web app that shows whether Helsinki terraces are in sun at a chosen time, using the City of Helsinki 3D data and ray casting. It covers the downtown peninsula, Kallio and Suomenlinna (`data/venue_area.geojson`): hand-curated Kallio bars plus OpenStreetMap bars, pubs, restaurants and cafes with outdoor seating or a city terrace permit. The preprocessing pipeline supports CityGML (buildings parquet) and the full-city mesh tiles (OBJ) to cover the terrace area. See `plan.md` for architecture.

## Commands

```bash
pixi install          # Install dependencies
pixi run app          # Run the Shiny app
pixi run shiny        # Alias for running the Shiny app
pixi run preprocess   # Run preprocessing pipeline
pixi run download     # Download CityGML (manual URL required)
pixi run area         # Write the outline of the covered area (city districts)
pixi run venues       # Fetch OpenStreetMap venues into data/terraces.geojson (keeps curated rows)
pixi run fetch_polygons # Fetch terrace permit polygons (Helsinki WFS), match to venues
pixi run download_mesh # Download the 2 km mesh archives around the venues
pixi run blocks       # Build map footprints (city WFS) with mesh-measured heights
pixi run basemap      # Fetch map streets and water (city WFS)
pixi run trees        # Place the map's trees from HSY's canopy data
pixi run shadows      # Ray cast the sun/shade tables (about 5 minutes)
pixi run sunshine     # Add finished days of FMI measured sunshine (also runs nightly in GitHub Actions)
pixi run test         # Run tests
pixi shell            # Enter the environment shell
```

## Directory Structure

- `src/preprocessing/` - offline data pipeline (download 3D model, parse CityGML, compute shadows)
- `src/app/` - Shiny host (`app.py`), data bundling (`data.py`), client page (`www/terracer.js`, `www/terracer.css`)
- `src/core/` - shared logic (sun position, ray casting, terrace model)
- `data/raw/` - downloaded CityGML + mesh tiles (gitignored)
- `data/processed/` - CityGML buildings parquet, `city_blocks.parquet` (map footprints with mesh heights), `map_roads.parquet` and `map_water.parquet` (map base), `map_trees.parquet` (a position and crown radius per tree)
- `data/shadows/` - precomputed sun/shade tables
- `data/weather/sunshine.csv` - measured sunshine per half-hour slot, per day (FMI Kumpula)
- `data/terraces.geojson` - terrace locations + metadata (`source` is `curated` or `osm`)
- `data/terrace_polygons.geojson` - terrace permit polygons matched to venues (city WFS)
- `data/venue_area.geojson` - outline of the covered area
- `data/venue_overrides.json` - hand-made corrections: OSM venues to leave out or to add, and where a venue's terrace really is
- `tests/` - test suites

## Code Style

- Python: 4 spaces
- File naming: `lower_snake_case`

## Key Libraries

- `pixi` - dependency management
- `pysolar` - sun position calculation
- `trimesh` - 3D mesh processing and ray casting
- `shiny` - web framework
- `geopandas` - geospatial operations
- `rtree` - spatial index for mesh ray casting

## Notes

- Mesh downloads from `3d.hel.ninja` use an expired TLS cert; use `--insecure` with `pixi run download` or `pixi run download_mesh`.
- Rebuild order after changing the venue list: `venues`, `fetch_polygons`, `download_mesh`, `blocks`, `basemap`, `trees`, `shadows`. `blocks` must come before `shadows`, which reads it to add buildings newer than the 2017 mesh.
- The city only serves terrace permits that are currently valid: summer permits from April to October, winter permits otherwise. `fetch_polygons` merges with the file on disk, so run it again in season to pick up the summer terraces.
- Curated rows in `data/terraces.geojson` (`source: curated`) are hand-checked; `pixi run venues` replaces only the `osm` rows.
- To drop a venue, add one OSM does not mark as having a terrace, move a sample point or trace a terrace's outline from an aerial photo, edit `data/venue_overrides.json` (see `src/core/overrides.py`), then rerun `venues` and `shadows`.
- `shadows` needs about 10 GB of memory. On this machine run it as `systemd-run --user --scope -p MemoryMax=12G -p MemorySwapMax=0 .pixi/envs/default/bin/python -m src.preprocessing.compute_shadows`, so an overrun kills only the job.
- Measured sunshine comes from the FMI sensor at Kumpula; half hours it misses are filled from cloud cover at Kaisaniemi (`src/app/sunshine.py`).
- The map covers the covered area's box (`map_bounds` in `build_city_blocks.py`), which runs to open water in the west and south, widened to any venue near its edge.
- Mesh archive `674500x2` is cut short on the city's server; `download_mesh` unpacks the part that can be read (the quarter next to Mustikkamaa).
- Trees: the page gets only a position and a radius per tree (`build_trees` in `src/app/data.py`) and gives each crown a random outline when it opens. Zoomed out they are a flat tint, from the default zoom inwards individual crowns with dappled shade.
- Where rays start (`compute_shadows.py`), in order of preference: a hand-traced outline or hand-placed spot from `data/venue_overrides.json`; a city permit outline; for OpenStreetMap venues, the pavement in front of the wall of the building the venue sits in (`facade_spots`); for curated bars, the nearest street-level ground. The city's 5 cm aerial photos (WMS `avoindata:Ortoilmakuva_2024_5cm`) show parasols and decks, and are the way to check or trace a terrace.
- North of the map the page draws land with random woods wherever the map's north edge is land (`north` in the map file), fanning out at 45 degrees from both ends of each stretch; elsewhere beyond the edges it draws water.
- Windows at least 900 × 560 px get the desktop layout (`WIDE` in `terracer.js`, `#app.wide` in `terracer.css`): the map edge to edge, the list as a floating card on the left and the time pill on a bar along the bottom. The same elements move between the phone's sheet and the time bar when the window crosses that size.
- The locate button shows the phone's position as a blue dot (`toMap` projects GPS degrees to EPSG:3879) only inside the map's bounds. If location was allowed before, the page shows it and pans there on load.
