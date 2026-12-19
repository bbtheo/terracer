"""The usage log: what visitors do on the page, without saying who they are.

A visit is one page load. Its id is made up by the server when the page
connects and is never sent to the browser or kept there, so two visits by the
same person cannot be told apart. No address or browser name is stored.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Import the sibling module whether loaded as a script, a module or by file path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import store as storage  # noqa: E402

# Events the page may send. The server adds `price`, `price_rejected`, `check`, `happy_hour`, `closed`, `suggest` and `end` itself.
PAGE_EVENTS = frozenset({"open", "select", "time", "date", "view", "board", "locate", "prices", "drink"})
MAX_PER_VISIT = 400
MAX_FIELDS = 8
MAX_TEXT = 80


def _detail(raw) -> dict:
    """Up to MAX_FIELDS short values: numbers, yes/no and text cut to MAX_TEXT."""
    out = {}
    if not isinstance(raw, dict):
        return out
    for key, value in raw.items():
        if len(out) == MAX_FIELDS:
            break
        if not isinstance(key, str) or len(key) > 20:
            continue
        if isinstance(value, str):
            out[key] = value[:MAX_TEXT]
        elif isinstance(value, (bool, int, float)):
            out[key] = value
    return out


def clean(raw, visit: str, started: float, now: float, room: int) -> list[dict]:
    """Rows for the store from what a page sent: [{n: name, t: seconds since
    the page opened, d: detail}]. Anything unexpected is dropped, and no more
    than `room` rows are kept."""
    rows = []
    if not isinstance(raw, (list, tuple)):  # Shiny hands a list over as a tuple
        return rows
    for event in raw:
        if len(rows) >= room:
            break
        if not isinstance(event, dict) or event.get("n") not in PAGE_EVENTS:
            continue
        offset = event.get("t")
        if isinstance(offset, bool) or not isinstance(offset, (int, float)):
            offset = now - started
        at = min(max(started + offset, started), now)
        rows.append(row(visit, event["n"], event.get("d"), at))
    return rows


def row(visit: str, name: str, detail, at: float) -> dict:
    return {"visit": visit, "name": name, "detail": _detail(detail), "created_at": storage.now_iso(at)}
