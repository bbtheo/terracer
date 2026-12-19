# Deploying Terracer

Terracer is moving to a server of its own, where it runs as one container
behind Caddy (next section). Until the move is done it also runs on
[Posit Connect Cloud](https://connect.posit.cloud), which deploys straight from
this GitHub repo and builds the Python environment from `requirements.txt`
(further down).

## Own server (Docker and Caddy)

- **`Dockerfile`** builds the image: Python 3.12, the pinned `requirements.txt`,
  `data/` (without `data/raw/`) and `src/app/`. The map and tree files the app
  would write at startup are written into the image, so the app folder stays
  read-only. It runs one uvicorn process, because Shiny keeps each visit in
  memory and a second process would need sticky sessions. The app uses about
  220 MB, Caddy about 30 MB, so a 1 GB server is enough.
- **`deploy/compose.yaml`** runs the image with Caddy in front
  (`deploy/Caddyfile`): HTTPS certificates from Let's Encrypt, zstd and gzip,
  a one-year cache for URLs that carry a content hash (`?v=`), and `www.`
  redirected to the bare domain. Settings come from `deploy/.env` (copy
  `deploy/.env.example`). Without Supabase settings, prices and the log go to a
  SQLite file on a volume.
- **No visitor addresses are kept.** Caddy writes no access log, uvicorn runs
  with `--no-access-log` and reads no forwarded headers, so the only address in
  its log is Caddy's. The usage log needs no consent banner because of this, so
  keep it that way.
- **`.github/workflows/deploy.yml`** builds the image on every push to `main`
  and after every nightly sunshine update (the page bundles the sunshine
  history when the app starts). It checks that the image serves the page and
  the map, pushes it to `ghcr.io/bbtheo/terracer` as `:main` and `:<commit
  sha>`, and, once the repository variable `DEPLOY_HOST` is set, runs
  `deploy/update.sh --settings` on the server over SSH. That script writes the
  repo secrets `SUPABASE_URL` and `SUPABASE_KEY` (sent on stdin) into
  `deploy/.env`, pulls the repo and the image, and restarts what changed. If the
  image can't be pulled it builds the same commit on the server instead.

### Setting up the server (once)

1. Create a Debian 13 server in Helsinki (UpCloud or Hetzner), 1 or 2 GB, with
   your SSH key.
2. Point the domain's A record (and AAAA, if the server has IPv6) and `www` at
   the server. If the DNS is at Cloudflare, leave both records "DNS only" (grey
   cloud): Cloudflare's proxy closes idle websockets, and the page keeps one
   open.
3. As root on the server, install Docker Engine from Docker's own apt
   repository ([guide](https://docs.docker.com/engine/install/debian/)), which
   includes `docker compose`, then:

   ```bash
   apt install -y git ufw unattended-upgrades
   ufw allow OpenSSH && ufw allow 80/tcp && ufw allow 443 && ufw enable
   adduser --disabled-password --gecos "" deploy
   usermod -aG docker deploy
   install -d -o deploy -g deploy /srv/terracer
   sudo -u deploy git clone https://github.com/bbtheo/terracer.git /srv/terracer
   ```

4. As `deploy`, in `/srv/terracer/deploy`: `cp .env.example .env`, set
   `DOMAIN`, and `chmod 600 .env`. The Supabase settings are repo secrets
   (`SUPABASE_URL`, `SUPABASE_KEY`, under **Settings → Secrets and variables →
   Actions**) that every deploy writes into `.env`, so change them there. Until
   the first deploy, or without them, the app keeps prices and the log in its
   SQLite file.
5. If the image on GitHub's registry is private, the server builds each commit
   itself (about a minute). To have it pull the tested image instead, open the
   package's settings
   (github.com/users/bbtheo/packages/container/terracer/settings) and set its
   visibility to public. The image holds nothing that isn't in this public
   repo.
6. As `deploy`, in `/srv/terracer/deploy`: `docker compose up -d`. Caddy gets
   the certificates as soon as DNS points at the server;
   `docker compose logs caddy` shows how that went.
7. Automatic deploys. Make a key pair for GitHub
   (`ssh-keygen -t ed25519 -N "" -f terracer-deploy`) and add the public half
   to `/home/deploy/.ssh/authorized_keys`, limited to the update script:

   ```
   command="/srv/terracer/deploy/update.sh --settings",restrict ssh-ed25519 AAAA... terracer-deploy
   ```

   Then, under the repo's **Settings → Secrets and variables → Actions**, add
   the secret `DEPLOY_SSH_KEY` (the private half) and the variables
   `DEPLOY_HOST` (the server's address) and `DEPLOY_KNOWN_HOSTS` (the output of
   `ssh-keyscan <server>`). From then on every push to `main` and every
   nightly sunshine update redeploys.

To roll back, set `TAG` in `deploy/.env` to the commit SHA of a good build and
run `docker compose up -d`. Set it back to `main` to follow `main` again.

To try the setup locally: in `deploy/`, write a `.env` with `DOMAIN=localhost`
and empty Supabase settings, run `docker compose up -d --build`, and open
https://localhost (Caddy signs it with its own local certificate, so the
browser warns). `docker compose down -v` removes it again.

## What ships

- **`requirements.txt`** (repo root) — the **runtime** dependency subset only,
  pinned to versions validated on **Python 3.12** (Connect Cloud's build).
  geopandas reads the GeoJSON via `pyogrio` (GDAL bundled in its wheels), so no
  system libraries are needed.
- **`src/app/app.py`** — the Shiny entry point. At startup it writes the map
  geometry and the trees to `src/app/www/terracer-map.json` and
  `terracer-trees.json` (gitignored), which the page fetches after first
  paint. If the app folder is read-only it uses a temp folder instead.
- **`src/app/www/`** — the page's script and stylesheet.
- **`data/`** — the precomputed inputs the app loads at startup
  (`terraces.geojson`, `processed/city_blocks.parquet`,
  `processed/map_roads.parquet`, `processed/map_water.parquet`,
  `processed/map_rails.parquet`,
  `processed/map_trees.parquet`, `shadows/terrace_shadows.parquet`,
  `shadows/terrace_points.parquet`, about 2.1 MB in total). The page itself is
  about 360 kB, plus a 520 kB map file and a 400 kB tree file.
  `data/raw/` (the 3D mesh, about 27 GB) is **gitignored** and only used by the
  offline pipeline.

`pixi` and the preprocessing pipeline (`src/preprocessing/`, `src/core/`,
`trimesh`, `rtree`, …) are **development/offline only** — they are not part of
the deployed runtime.

## Deploy steps (Connect Cloud UI)

1. Sign in at [connect.posit.cloud](https://connect.posit.cloud).
2. Click **Publish** → **Shiny**.
3. Select the repo **`bbtheo/terracer`**, branch **`main`**.
4. Set the primary file to **`src/app/app.py`**.
5. Choose Python **3.12**.
6. Click **Publish**.

Re-deploy after changes by pushing to `main` and clicking **republish** on the
content item (or enabling auto-republish).

## Prices and the usage log (Supabase)

Visitors' prices and the usage log cannot live in the app's folder, which
Connect Cloud resets on every deploy. They are kept in a Supabase project.

1. Create a project at [supabase.com](https://supabase.com), in an EU region.
2. Link it to this repo. Under **Project Settings → Integrations**, find
   **GitHub Integration**, click **Authorize GitHub** and pick
   `bbtheo/terracer`. Set **Working directory** to `.`, turn on **Deploy to
   production** with `main` as the production branch, and click **Enable
   integration**.
3. Push `main`. Supabase applies the files in `supabase/migrations/` that the
   database has not seen yet. Check **Table Editor**: `price_reports` and
   `events` should be there.
4. Under **Project Settings → API keys**, copy the project URL and the
   **secret** key (`sb_secret_...`). The secret key skips row level security,
   so it belongs only in the server's settings, never in the page.
5. In Connect Cloud, open the content's settings and add two secret variables:
   `SUPABASE_URL` (`https://<project>.supabase.co`) and `SUPABASE_KEY`.
   Republish.

Without the two variables the app still runs and writes to a local SQLite file
that is lost on the next deploy; the server log says so at startup.

To change the schema, add a file to `supabase/migrations/` named
`<UTC time as YYYYMMDDHHMMSS>_<what>.sql` and push it to `main`. Do not edit a
file that has been applied: Supabase runs each file once and skips it after
that. Each file runs in one transaction, so a failed one changes nothing. To
try one first, apply the folder to a scratch Postgres with
`npx supabase db push --remote=<connection string>`. Without the GitHub link
the same command, given the project's connection string, applies the
migrations by hand.

Reading the data, in the Supabase table editor or SQL editor:

- `current_prices`: the price now shown per venue and item, with how many
  others reported the same.
- `waiting_prices`: changed prices that one visitor reported and that wait for
  a second visitor to report the same.
- `price_reports`: every report and vouch. Set `hidden` to true on the rows of
  a wrong price, its `pending` rows too, and the price before it shows again
  within a minute.
- `usage_daily`: visits per day and what was done in them.
- `usage_venues`: the venues selected most in the last 30 days.
- `events`: the raw log, one row per event, grouped by `visit` (one page load).

## Regenerating the data (offline, not needed to deploy)

The sun/shade table is precomputed for **2026, half-hourly 08:00–23:00** on a
biweekly date grid. After changing the venue list, run the steps in this order:

```bash
pixi run venues           # OpenStreetMap venues into data/terraces.geojson (curated rows are kept)
pixi run fetch_polygons   # city terrace permits into data/terrace_polygons.geojson
pixi run download_mesh --insecure   # 3D mesh archives around the venues (about 16 GB of downloads)
pixi run blocks           # data/processed/city_blocks.parquet: footprints with heights
pixi run basemap          # data/processed/map_roads.parquet, map_water.parquet and map_rails.parquet
pixi run trees            # data/processed/map_trees.parquet: a position and crown radius per tree
pixi run shadows          # data/shadows/*.parquet, about 4 minutes, under 12 GB of memory
pixi run sunshine         # adds finished days to data/weather/sunshine.csv
```

`shadows` prints the venues that read as sunny or shaded nearly all year.
Those are usually a map point in the wrong place, so check them.

The city only serves terrace permits that are valid today. Run `venues` and
`fetch_polygons` again once the summer permits return in April: both keep what
is already on disk and add the new ones.

## Local check against the deploy environment

To reproduce Connect Cloud's pip-only build before pushing:

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest tests/test_app.py
.venv/bin/python -m shiny run src/app/app.py   # then open the printed URL
```
