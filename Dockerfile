# Terracer's web app: the Shiny page and the precomputed data it serves.
# Nothing from the offline pipeline (pixi, trimesh, the 3D mesh) goes in.
FROM python:3.12-slim-trixie
LABEL org.opencontainers.image.source=https://github.com/bbtheo/terracer

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv/terracer
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY data data
COPY src/app src/app

# The map and tree files the app writes at startup are written here instead, so
# the app folder can stay read-only: at startup app.py finds them unchanged and
# leaves them alone.
RUN python -c "import sys; sys.path.insert(0, 'src/app'); import data as D; \
open('src/app/www/terracer-map.json', 'w', encoding='utf-8').write(D.map_json()); \
open('src/app/www/terracer-trees.json', 'w', encoding='utf-8').write(D.trees_json())"

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin terracer \
    && mkdir -p /var/lib/terracer \
    && chown terracer /var/lib/terracer
USER terracer

# Prices and the usage log go to Supabase when SUPABASE_URL and SUPABASE_KEY are
# set, otherwise to this file (keep it on a volume).
ENV TERRACER_DB=/var/lib/terracer/terracer.sqlite

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/', timeout=4)"

# One process: Shiny keeps each visit in memory, so a second worker would need
# sticky sessions. No access log, and no forwarded headers are read (the only
# address uvicorn sees is Caddy's), so the logs never hold a visitor's address.
CMD ["uvicorn", "app:app", "--app-dir", "src/app", "--host", "0.0.0.0", "--port", "8000", \
     "--no-access-log", "--timeout-graceful-shutdown", "5"]
