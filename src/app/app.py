"""Terracer — Shiny for Python app: are Helsinki bar terraces in sun?

Run via:  shiny run src/app/app.py   (pixi run app)

Shiny hosts one client-side page. `data.py` bundles the data into it once, and
`www/terracer.js` does all drawing and interaction, so scrubbing never waits
for the server. This module defines the module-level `app` the pixi task expects.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import sys
import tempfile
import threading
from pathlib import Path

import asyncio
import time

from shiny import App, reactive, ui

# Import the pure data layer robustly whether launched as a script or a module.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import data as D  # noqa: E402
import prices  # noqa: E402
import store  # noqa: E402
import sunshine  # noqa: E402
import usage  # noqa: E402

WWW = Path(__file__).resolve().parent / "www"
# The page's font comes from here too, so no visitor's address goes to a font
# host and a slow one cannot hold the page up. terracer.css names the files with
# this version, which stands in for the content hash other files get.
FONT = "nunito-latin.woff2?v=32"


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


SUBTITLE = "Where sun is shining and beer is cheap"

app_ui = ui.TagList(
    ui.head_content(
        ui.tags.title(f"Tuopille – {SUBTITLE}"),
        ui.tags.meta(name="description", content=SUBTITLE),
        # The home screen label on iOS, which would otherwise be the whole title.
        ui.tags.meta(name="apple-mobile-web-app-title", content="Tuopille"),
        ui.tags.link(rel="icon", href=_asset("favicon.ico"), sizes="32x32"),
        ui.tags.link(rel="icon", href=_asset("icon.svg"), type="image/svg+xml"),
        ui.tags.link(rel="apple-touch-icon", href=_asset("apple-touch-icon.png")),
        ui.tags.meta(name="viewport", content="width=device-width, initial-scale=1, viewport-fit=cover"),
        # Otherwise iOS Safari turns the row of hour labels into a phone-number link.
        ui.tags.meta(name="format-detection", content="telephone=no"),
        ui.tags.link(rel="preload", href=FONT, type="font/woff2", crossorigin="", **{"as": "font"}),
        ui.tags.link(rel="stylesheet", href=_asset("terracer.css")),
    ),
    ui.div(id="app"),
    ui.tags.script(
        ui.HTML(D.payload_json()), id="terracer-data", type="application/json",
        data_map=MAP_URL, data_trees=TREES_URL, data_layers=_asset("terracer-layers.js"),
    ),
    # The map's layers are drawn by terracer-layers.js: in the page, or in a worker on a wide window.
    ui.tags.script(src=_asset("terracer-layers.js")),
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


STORE = store.open_store()
VENUES = {bar["id"] for bar in D.build_payload()["bars"]}
LIMITS = prices.Limits()
SUGGEST_LIMITS = prices.Limits(per_visit=prices.SUGGEST_PER_VISIT, per_window=prices.SUGGEST_PER_WINDOW)
BOOK = prices.PriceBook(STORE, VENUES, limits=LIMITS)
HOURS = prices.HappyHourBook(STORE, VENUES, limits=LIMITS)
DAY_S = 86400
NOT_SAVED = "Could not save that, try again"


def _forget_old_suggestions() -> None:
    """Suggested drinks nobody has dealt with go after a while: now, and once a day."""
    while True:
        try:
            prices.forget_suggestions(STORE, time.time())
        except Exception as error:
            print(f"Could not delete old drink suggestions: {error}", file=sys.stderr)
        time.sleep(DAY_S)


threading.Thread(target=_forget_old_suggestions, name="forget-suggestions", daemon=True).start()


def server(input, output, session):
    # One page load. The id never leaves the server, so visits cannot be linked.
    visit = secrets.token_hex(8)
    started = time.time()
    logged = 0

    async def log(rows: list[dict], last: bool = False) -> None:
        """Add rows to the usage log, up to a limit per visit that only the
        closing row may pass. A failure costs the rows, never the page."""
        nonlocal logged
        if not last:
            rows = rows[: max(0, usage.MAX_PER_VISIT - logged)]
        if not rows:
            return
        logged += len(rows)
        try:
            await asyncio.to_thread(STORE.add_events, rows)
        except Exception as error:
            print(f"Could not write the usage log: {error}", file=sys.stderr)

    @reactive.effect
    async def send_recent_sunshine():
        days = await _recent_sunshine()
        if days:
            await session.send_custom_message("terracer-sunshine", days)

    @reactive.effect
    async def send_prices():
        try:
            shown = {"prices": await asyncio.to_thread(BOOK.snapshot), "happy": await asyncio.to_thread(HOURS.snapshot)}
        except Exception as error:  # the page still works without prices
            print(f"Could not read the prices: {error}", file=sys.stderr)
            return
        await session.send_custom_message("terracer-prices", shown)

    @reactive.effect
    @reactive.event(input.terracer_report)
    async def save_report():
        """What a price card sends: prices and a happy hour to save, or to vouch
        for (see `prices.take`). The reply carries what shows after it."""
        sent = input.terracer_report()
        try:
            reply, logs = await asyncio.to_thread(prices.take, BOOK, HOURS, sent, visit)
            await log([usage.row(visit, name, detail, time.time()) for name, detail in logs])
        except Exception as error:
            print(f"Could not save a report: {error}", file=sys.stderr)
            reply = {"venue": sent.get("venue") if isinstance(sent, dict) else None, "errors": {"all": NOT_SAVED}}
        await session.send_custom_message("terracer-report", reply)

    @reactive.effect
    @reactive.event(input.terracer_closed)
    async def save_closed():
        """A visitor says a venue has closed for good, or takes it back: {venue, closed}.
        The page says so only once the answer, the same with any `error`, is in."""
        sent = input.terracer_closed()
        sent = sent if isinstance(sent, dict) else {}
        reply = {"venue": sent.get("venue"), "closed": sent.get("closed")}
        try:
            await asyncio.to_thread(prices.report_closed, STORE, VENUES, LIMITS, sent.get("venue"), sent.get("closed"), visit, time.time())
        except prices.Rejected as error:
            reply["error"] = str(error)
        except Exception as error:
            print(f"Could not save a closure report: {error}", file=sys.stderr)
            reply["error"] = NOT_SAVED
        await session.send_custom_message("terracer-closed", reply)
        if "error" not in reply:
            await log([usage.row(visit, "closed", {"venue": sent["venue"], "closed": sent["closed"]}, time.time())])

    @reactive.effect
    @reactive.event(input.terracer_suggest)
    async def save_suggestion():
        """A visitor names a drink the card does not list, and may say what it costs: {venue, name, cents}.
        The page gives thanks only once the answer, {venue} with any `error`, is in."""
        sent = input.terracer_suggest()
        sent = sent if isinstance(sent, dict) else {}
        reply = {"venue": sent.get("venue")}
        try:
            await asyncio.to_thread(
                prices.suggest_drink, STORE, VENUES, SUGGEST_LIMITS, sent.get("venue"), sent.get("name"), visit, time.time(), sent.get("cents")
            )
        except prices.Rejected as error:
            reply["error"] = str(error)
        except Exception as error:
            print(f"Could not save a suggested drink: {error}", file=sys.stderr)
            reply["error"] = NOT_SAVED
        await session.send_custom_message("terracer-suggest", reply)
        if "error" not in reply:
            await log([usage.row(visit, "suggest", {"venue": sent["venue"], "priced": sent.get("cents") is not None}, time.time())])

    @reactive.effect
    @reactive.event(input.terracer_events)
    async def save_events():
        await log(usage.clean(input.terracer_events(), visit, started, time.time(), usage.MAX_PER_VISIT - logged))

    async def ended():
        BOOK.forget(visit)
        HOURS.forget(visit)
        SUGGEST_LIMITS.forget(visit)
        now = time.time()
        await log([usage.row(visit, "end", {"seconds": round(now - started)}, now)], last=True)

    session.on_ended(ended)


app = App(app_ui, server, static_assets=STATIC)
# Shiny renders the page once, here, and has no way to say which language it is in.
app.ui["html"] = app.ui["html"].replace("<html>", '<html lang="en">', 1)
