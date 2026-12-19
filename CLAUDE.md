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

Terracer (shown to visitors as Tuopille, at https://tuopille.fi): a Shiny for Python web app that shows whether Helsinki terraces are in sun at a chosen time, using the City of Helsinki 3D data and ray casting. It covers the downtown peninsula, Kallio and Suomenlinna (`data/venue_area.geojson`): hand-curated Kallio bars plus OpenStreetMap bars, pubs, restaurants and cafes with outdoor seating or a city terrace permit. The preprocessing pipeline supports CityGML (buildings parquet) and the full-city mesh tiles (OBJ) to cover the terrace area. See `plan.md` for architecture.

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
pixi run basemap      # Fetch map streets and water (city WFS) and railway tracks (OpenStreetMap)
pixi run trees        # Place the map's trees from HSY's canopy data
pixi run shadows      # Ray cast the sun/shade tables (about 5 minutes)
pixi run sunshine     # Add finished days of FMI measured sunshine (also runs nightly in GitHub Actions)
pixi run test         # Run tests
pixi shell            # Enter the environment shell
```

## Directory Structure

- `src/preprocessing/` - offline data pipeline (download 3D model, parse CityGML, compute shadows)
- `src/app/` - Shiny host (`app.py`), data bundling (`data.py`), visitor prices (`prices.py`), usage log (`usage.py`), where both are kept (`store.py`), client page (`www/terracer.js`, `www/terracer.css`)
- `src/core/` - shared logic (sun position, ray casting, terrace model)
- `data/raw/` - downloaded CityGML + mesh tiles (gitignored)
- `data/processed/` - CityGML buildings parquet, `city_blocks.parquet` (map footprints with mesh heights), `map_roads.parquet`, `map_water.parquet` and `map_rails.parquet` (map base), `map_trees.parquet` (a position and crown radius per tree)
- `data/shadows/` - precomputed sun/shade tables
- `data/weather/sunshine.csv` - measured sunshine per half-hour slot, per day (FMI Kumpula)
- `data/terraces.geojson` - terrace locations + metadata (`source` is `curated` or `osm`)
- `data/terrace_polygons.geojson` - terrace permit polygons matched to venues (city WFS)
- `data/venue_area.geojson` - outline of the covered area
- `data/venue_overrides.json` - hand-made corrections: OSM venues to leave out, to add or to rename, opening hours OSM lacks, and where a venue's terrace really is
- `supabase/migrations/` - the tables and views for visitor prices, happy hours, closure reports and the usage log, applied by Supabase's GitHub link when `main` is pushed
- `Dockerfile`, `deploy/` - the app's container image, and how a server runs it behind Caddy (`compose.yaml`, `Caddyfile`, `update.sh`); see `DEPLOY.md`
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
- When a venue has changed hands and OSM still has the old name, add an entry to `names` in `data/venue_overrides.json` (the `osm_id` and the new `name`). `pixi run venues` then lists it under the new name with a new id, so it needs a `shadows` rerun, and prices reported for the old place stay behind under the old id.
- Opening hours come from OSM. Where OSM has none or has them wrong, add an entry to `hours` in `data/venue_overrides.json`: the venue's `osm_id`, the hours in OSM's `opening_hours` syntax, and the page they were read from with the date. `pixi run venues` then uses them in place of the tag. Only add hours read from the venue's own page or one as good, with one clear schedule: unknown hours show the venue as open, wrong hours show an open terrace as closed. Hours never need a `shadows` rerun.
- `shadows` needs about 10 GB of memory. On this machine run it as `systemd-run --user --scope -p MemoryMax=12G -p MemorySwapMax=0 .pixi/envs/default/bin/python -m src.preprocessing.compute_shadows`, so an overrun kills only the job.
- Measured sunshine comes from the FMI sensor at Kumpula; half hours it misses are filled from cloud cover at Kaisaniemi (`src/app/sunshine.py`).
- The map covers the covered area's box (`map_bounds` in `build_city_blocks.py`), which runs to open water in the west and south, widened to any venue near its edge.
- Mesh archive `674500x2` is cut short on the city's server; `download_mesh` unpacks the part that can be read (the quarter next to Mustikkamaa).
- Railway tracks come from OpenStreetMap, one line per track (`build_rails` in `fetch_map_base.py`): trains, and the metro where it runs above ground. Tunnels, trams and short stretches of track on their own (slipways, crane rails) are left out. The page draws them on a layer of their own (`railMask` in `terracer.js`), under the streets and buildings, as a faint bed with a line per track in a tone between shade and buildings, so they show on sunlit ground, in shade and at night.
- Trees: the page gets only a position and a radius per tree (`build_trees` in `src/app/data.py`) and gives each crown a random outline when it opens. Zoomed out they are a flat tint, from the default zoom inwards individual crowns with dappled shade.
- Where rays start (`compute_shadows.py`), in order of preference: a hand-traced outline or hand-placed spot from `data/venue_overrides.json`; a city permit outline; for OpenStreetMap venues, the pavement in front of the wall of the building the venue sits in (`facade_spots`); for curated bars, the nearest street-level ground. The city's 5 cm aerial photos (WMS `avoindata:Ortoilmakuva_2024_5cm`) show parasols and decks, and are the way to check or trace a terrace.
- North of the map the page draws land with random woods wherever the map's north edge is land (`north` in the map file), fanning out at 45 degrees from both ends of each stretch; elsewhere beyond the edges it draws water.
- Visitors see the name Tuopille; the code, the repo and the browser storage keys (`terracer-view`, `terracer-drink` and the rest in `terracer.js`) keep Terracer, and renaming the keys would drop what browsers have saved. The tab title and subtitle are `SUBTITLE` in `app.py`. The browser icon is `src/app/www/icon.svg`; after changing it, remake `favicon.ico` (16, 32 and 48 px from `rsvg-convert`, joined with `magick`) and `apple-touch-icon.png` (`rsvg-convert -w 180 -h 180 -b '#E25A1E' icon.svg`: full bleed, since iOS rounds the corners itself).
- Windows at least 900 × 560 px get the desktop layout (`WIDE` in `terracer.js`, `#app.wide` in `terracer.css`): the map edge to edge, the list as a floating card on the left and the time pill on a bar along the bottom. The same elements move between the phone's sheet and the time bar when the window crosses that size.
- Visitors report prices (beer, long drink, cider, wine, coffee), each drink's happy hour price, and when the happy hour is (`src/app/prices.py`). A happy hour price is a price of its own under the drink's key with `_hh` (`beer_hh`). The happy hour is weekdays as bits with Monday the lowest (Mon to Fri is 31) and a start and end in minutes from midnight, in half hours; all zero says the venue has none. The same rule covers all three. The first report shows at once. A different one after that is kept as a `pending` row and replaces what shows only when a second visit reports the same while the old one still shows. One "Still right" button vouches for everything on the card, and a vouch counts as a report for "Last checked".
- Visits cannot be told apart beyond a page load, so the page keeps a browser's own waiting change (`terracer-unconfirmed`): that browser sees its change on the card, the list and the map, and does not send it again, while everyone else sees the old value. The page never says a change is waiting or what would make it show. That would tell anyone how to push a wrong price through alone, so keep such text out.
- The price card sends one message per action (`terracer_report` with the prices typed, the happy hour and whether it is a vouch; `take` in `prices.py`) and one for "closed for good" (`terracer_closed`). A closure report changes nothing by itself. Read the `reported_closed` view in Supabase, check the venue, then leave it out in `data/venue_overrides.json`.
- To change the Supabase schema, add a file to `supabase/migrations/` named `<UTC time as YYYYMMDDHHMMSS>_<what>.sql`. Never edit one that has been applied. A changed view goes in as `create or replace view`, and `tests/test_prices.py` checks that the newest price views match the queries in `src/app/store.py`. `npx supabase db push --remote=<connection string>` applies the folder to any Postgres, which is the way to try a migration first.
- Every report is kept, and the page shows the `current_prices` and `current_happy_hours` views, so setting `hidden` on the wrong rows in `price_reports` or `happy_hours` brings back what showed before them. Hide the `pending` rows of a wrong report too, or the next report of it counts as the second.
- In the list a row carries one price as plain text: the chosen drink's, or failing that another drink's with its name in front. While a happy hour is on at the chosen time the row shows that price with the normal one struck through, and on days with a happy hour the row's sun strip has a frame around its hours (`stripHtml` in `terracer.js`). Rows carry no sun notes, only `closed` or `hours unknown`. The selected row is taller by what it shows (`picked` in `terracer.js`): the time its sun ends written on the strip (nothing when no sun is left), a caption under the frame ("Happy hour until 18:00" while on, otherwise "Happy hour 15–18"), and every price in place of the one on the top line, wrapped onto as many lines as they need, with the button that opens the price panel. A venue without any price asks for the chosen drink's instead ("Know what a beer costs here?"), and its button opens the panel ready to type that price. With the list closed, the card under the map shows the selected venue the same way and is taller by that much (`miniHeight` in `terracer.js`). That is the phone layout. On a wide window the row stays its normal height and the price panel itself is a card in the bottom right corner, level with the list, that follows the selected venue (`syncCard` in `terracer.js`, `#app.wide .prices` in `terracer.css`). It scrolls its drinks in a window too short for them and stays closed after its close button until a venue is picked. While the card shows (`#app.has-card`) the time bar shrinks to fill the gap between the list and the card. Windows narrower than 1120 px keep the time bar's full width and the card above it.
- The price panel (`renderPrices` in `terracer.js`) starts with the happy hour: Yes or No, then the days and hours as presets, where "Other" replaces the presets with seven day buttons or a two-handle slider. Under it is a table of the drinks with a normal and a happy hour column: tap a price to change it, "+" where none is known. One Save sends everything changed on the card.
- On the map, the chosen drink's prices show only when zoomed in past `PRICE_ZOOM` (`layoutMarks` in `terracer.js`), and only for venues open at the chosen time: the price is the marker where it has room, a tag beside the dot where markers would touch, and a plain dot where no side is free. A happy hour price that is on at the chosen time has a small clock in front of it (`drawClock`). Zoomed out the map shows dots only.
- A round button picks the drink whose price the map and the list show (`setDrink` in `terracer.js`, kept in the browser under `terracer-drink`). On a phone it sits under the locate button, or beside the leaderboard button once the list covers the map, unfolds into a row of the drinks' icons and names the drink picked for a moment. On a wide window it sits under the leaderboard button and opens a menu with the names.
- The usage log (`src/app/usage.py`) records what happens in a visit under an id the server makes up per page load. Nothing for it is stored in the browser and no address is kept, so it needs no consent banner. Keep it that way: a stored id would need one.
- Prices and the log live in Supabase, set with `SUPABASE_URL` and `SUPABASE_KEY` (the secret key). Without them the app writes to `data/local/terracer.sqlite` (or `TERRACER_DB`), which Connect Cloud wipes on every deploy; in the container it is on a volume. Shiny hands the page's lists to the server as tuples.
- On its own server the app is one container (`Dockerfile`) behind Caddy (`deploy/`), deployed by `.github/workflows/deploy.yml` on every push to `main` and after every nightly sunshine update, since the page bundles the sunshine history at startup. It runs one uvicorn process because Shiny keeps visits in memory. Caddy writes no access log and uvicorn runs without one and reads no forwarded headers, so no visitor's address is ever logged; the usage log's no-banner promise depends on that, so keep it. Its Supabase settings are the repo secrets `SUPABASE_URL` and `SUPABASE_KEY`, which each deploy sends to `deploy/update.sh --settings` on stdin and which land in the server's `deploy/.env`. A new file under `data/` reaches the image by itself (only `data/raw/` and `data/local/` are left out, see `.dockerignore`).
- On a wide window the map's centre is the middle of the gap between the list card and the price card (`viewCentreX` in `terracer.js`), and the map pans until its west, east and south edges clear the list card, the price card and the time bar (`clearLeft`, `clearRight`, `clearBottom`). At night only land is shaded, so the water past the map's edge matches the water on it.
- The locate button shows the phone's position as a blue dot (`toMap` projects GPS degrees to EPSG:3879) only inside the map's bounds. If location was allowed before, the page shows it and pans there on load. That is for phones: a wide window has no locate button and shows no position.
