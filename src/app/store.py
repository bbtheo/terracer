"""Where visitors' price reports and the usage log are kept.

The host resets every file the app writes on each deploy, so both live in a
Supabase (Postgres) project, reached over its REST API with the SUPABASE_URL
and SUPABASE_KEY settings. Without them the app keeps both in a local SQLite
file, which is enough to develop and test with.

Rows are plain dicts. A price report: venue_id, item, cents, kind (`report` or
`vouch`), visit, created_at. An event: visit, name, detail, created_at. Times
are ISO 8601 in UTC. Zero Shiny imports, so this is testable on its own.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

import httpx

LOCAL_FILE = Path(__file__).resolve().parents[2] / "data" / "local" / "terracer.sqlite"

# The price shown for a venue's item is its newest report that is not hidden,
# with the vouches made for that same price since. Hiding a bad report brings
# back the one before it. `supabase/schema.sql` holds the same query.
CURRENT_PRICES_SQL = """
select r.venue_id, r.item, r.cents,
  (select count(*) from price_reports v
    where v.kind = 'vouch' and not v.hidden and v.venue_id = r.venue_id
      and v.item = r.item and v.cents = r.cents and v.id > r.id) as vouches,
  coalesce((select max(v.created_at) from price_reports v
    where v.kind = 'vouch' and not v.hidden and v.venue_id = r.venue_id
      and v.item = r.item and v.cents = r.cents and v.id > r.id), r.created_at) as confirmed_at
from price_reports r
where r.kind = 'report' and not r.hidden
  and r.id = (select max(n.id) from price_reports n
    where n.kind = 'report' and not n.hidden and n.venue_id = r.venue_id and n.item = r.item)
"""

_SQLITE_SCHEMA = f"""
create table if not exists price_reports (
  id integer primary key autoincrement,
  venue_id text not null,
  item text not null,
  cents integer not null,
  kind text not null,
  visit text not null,
  created_at text not null,
  hidden integer not null default 0
);
create index if not exists price_reports_venue on price_reports (venue_id, item, id);
create table if not exists events (
  id integer primary key autoincrement,
  visit text not null,
  name text not null,
  detail text not null default '{{}}',
  created_at text not null
);
create view if not exists current_prices as {CURRENT_PRICES_SQL};
"""

_PRICE_COLUMNS = ("venue_id", "item", "cents", "vouches", "confirmed_at")


def now_iso(seconds: float | None = None) -> str:
    moment = datetime.now(timezone.utc) if seconds is None else datetime.fromtimestamp(seconds, timezone.utc)
    return moment.isoformat(timespec="seconds")


def epoch(text: str) -> int:
    """Seconds since 1970 for a stored time; one without a zone is UTC."""
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp())


class SqliteStore:
    def __init__(self, path: Path | str):
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.executescript(_SQLITE_SCHEMA)

    def current_prices(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(f"select {', '.join(_PRICE_COLUMNS)} from current_prices").fetchall()
        return [dict(zip(_PRICE_COLUMNS, row)) for row in rows]

    def add_report(self, row: dict) -> None:
        with self._lock, self._db:
            self._db.execute(
                "insert into price_reports (venue_id, item, cents, kind, visit, created_at) values (?, ?, ?, ?, ?, ?)",
                [row[k] for k in ("venue_id", "item", "cents", "kind", "visit", "created_at")],
            )

    def add_events(self, rows: list[dict]) -> None:
        with self._lock, self._db:
            self._db.executemany(
                "insert into events (visit, name, detail, created_at) values (?, ?, ?, ?)",
                [(r["visit"], r["name"], json.dumps(r["detail"]), r["created_at"]) for r in rows],
            )


class SupabaseStore:
    PAGE = 1000  # Supabase returns at most this many rows per request by default

    def __init__(self, url: str, key: str, transport: httpx.BaseTransport | None = None):
        # A secret key goes on `apikey` alone; the older service_role token also wants it as a bearer.
        headers = {"apikey": key}
        if not key.startswith("sb_"):
            headers["Authorization"] = f"Bearer {key}"
        self._http = httpx.Client(base_url=url.rstrip("/") + "/rest/v1", headers=headers, timeout=10, transport=transport)

    def current_prices(self) -> list[dict]:
        rows: list[dict] = []
        while True:
            response = self._http.get(
                "/current_prices",
                params={"select": ",".join(_PRICE_COLUMNS), "order": "venue_id,item", "limit": self.PAGE, "offset": len(rows)},
            )
            response.raise_for_status()
            page = response.json()
            if not page:  # an empty page, not a short one: the project may allow fewer rows per request
                return rows
            rows += page

    def add_report(self, row: dict) -> None:
        self._insert("/price_reports", row)

    def add_events(self, rows: list[dict]) -> None:
        self._insert("/events", rows)

    def _insert(self, path: str, body) -> None:
        self._http.post(path, json=body, headers={"Prefer": "return=minimal"}).raise_for_status()


def open_store():
    """The Supabase project named in the settings, or a local file without them."""
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_KEY")
    if url and key:
        return SupabaseStore(url, key)
    path = Path(os.environ.get("TERRACER_DB") or LOCAL_FILE)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        store = SqliteStore(path)
    except (OSError, sqlite3.Error):  # a read-only app folder
        path = Path(tempfile.mkdtemp(prefix="terracer-")) / "terracer.sqlite"
        store = SqliteStore(path)
    print(f"SUPABASE_URL and SUPABASE_KEY are not set: prices and the usage log go to {path}", file=sys.stderr)
    return store
