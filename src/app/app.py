"""Terracer — Shiny for Python app: are Helsinki bar terraces in sun?

Run via:  shiny run src/app/app.py   (pixi run app)

Shiny hosts one client-side page. `data.py` bundles the data into it once, and
`www/terracer.js` does all drawing and interaction, so scrubbing never waits
for the server. This module defines the module-level `app` the pixi task expects.
"""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
from pathlib import Path

import asyncio
import time

from shiny import App, reactive, ui

# Import the pure data layer robustly whether launched as a script or a module.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import data as D  # noqa: E402
import sunshine  # noqa: E402

WWW = Path(__file__).resolve().parent / "www"
FONT_URL = "https://fonts.googleapis.com/css2?family=Nunito:wght@600;700;800&display=swap"


def _asset(name: str, folder: Path = WWW) -> str:
    """URL for a static file, versioned so a redeploy is never served stale."""
    digest = hashlib.md5((folder / name).read_bytes()).hexdigest()[:8]
    return f"{name}?v={digest}"


MAP_FILE = "terracer-map.json"
TREES_FILE = "terracer-trees.json"


def _write_generated(files: dict[str, str]) -> tuple[dict[str, str], dict[str, Path]]:
    """Write generated static files and return their URLs and the mounts.

    They are generated at startup because the host resets runtime-written files
    on deploy. The page fetches them after first paint, so the table never waits
    on them.
    """
    try:
        for name, text in files.items():
            path = WWW / name
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                # Written aside and moved into place, so a second worker never serves half a file.
                partial = path.with_suffix(f".{os.getpid()}.tmp")
                partial.write_text(text, encoding="utf-8")
                os.replace(partial, path)
        return {name: _asset(name) for name in files}, {"/": WWW}
    except OSError:  # a read-only app folder: serve them from a temporary one
        folder = Path(tempfile.mkdtemp(prefix="terracer-"))
        for name, text in files.items():
            (folder / name).write_text(text, encoding="utf-8")
        return {name: "generated/" + _asset(name, folder) for name in files}, {"/generated": folder, "/": WWW}


URLS, STATIC = _write_generated({MAP_FILE: D.map_json(), TREES_FILE: D.trees_json()})
MAP_URL, TREES_URL = URLS[MAP_FILE], URLS[TREES_FILE]


app_ui = ui.TagList(
    ui.head_content(
        ui.tags.title("Terracer"),
        ui.tags.meta(name="viewport", content="width=device-width, initial-scale=1, viewport-fit=cover"),
        # Otherwise iOS Safari turns the row of hour labels into a phone-number link.
        ui.tags.meta(name="format-detection", content="telephone=no"),
        ui.tags.link(rel="preconnect", href="https://fonts.gstatic.com", crossorigin=""),
        ui.tags.link(rel="stylesheet", href=FONT_URL),
        ui.tags.link(rel="stylesheet", href=_asset("terracer.css")),
    ),
    ui.div(id="app"),
    ui.tags.script(ui.HTML(D.payload_json()), id="terracer-data", type="application/json", data_map=MAP_URL, data_trees=TREES_URL),
    ui.tags.script(src=_asset("terracer.js")),
)

RECENT_MAX_AGE_S = 3600
_recent: dict[str, str] = {}
_recent_fetched = 0.0
_recent_lock = asyncio.Lock()


async def _recent_sunshine() -> dict[str, str]:
    """Days newer than the bundled history, fetched at most once an hour."""
    global _recent, _recent_fetched
    async with _recent_lock:
        if time.monotonic() - _recent_fetched > RECENT_MAX_AGE_S or not _recent_fetched:
            try:
                _recent = await asyncio.to_thread(sunshine.recent_days, sunshine.read_history())
                _recent_fetched = time.monotonic()
            except Exception as error:  # the page still works from the bundled history
                print(f"Could not fetch recent sunshine: {error}", file=sys.stderr)
    return _recent


def server(input, output, session):
    @reactive.effect
    async def send_recent_sunshine():
        days = await _recent_sunshine()
        if days:
            await session.send_custom_message("terracer-sunshine", days)


app = App(app_ui, server, static_assets=STATIC)
