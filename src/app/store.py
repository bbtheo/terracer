"""Where visitors' price reports and the usage log are kept.

The host resets every file the app writes on each deploy, so both live in a
Supabase (Postgres) project, reached over its REST API with the SUPABASE_URL
and SUPABASE_KEY settings. Without them the app keeps both in a local SQLite
file, which is enough to develop and test with.

Rows are plain dicts. A price report: venue_id, item, cents, kind (`report`,
`vouch` or `pending`), visit, created_at. A happy hour report has days,
start_min and end_min in place of item and cents: the weekdays as bits with
Monday the lowest, and minutes from midnight, all zero for "no happy hour".
A closure report: venue_id, closed, visit, created_at. A drink a visitor
suggests: venue_id, name, cents (what it costs there, or None), visit,
created_at. An event: visit, name, detail, created_at. Times are ISO 8601 in UTC. Zero Shiny imports, so this is
testable on its own.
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

# The price shown for a venue's item is its newest `report` row that is not
# hidden. `vouches` counts everyone else who saw that price: the vouches made
# since, and the `pending` rows that waited for it. Hiding a bad report brings
# back the one before it. `supabase/migrations/` holds the same queries: when
# one changes here, add a migration that replaces the view.
CURRENT_PRICES_SQL = """
select r.venue_id, r.item, r.cents,
  (select count(*) from price_reports v
    where not v.hidden and v.venue_id = r.venue_id and v.item = r.item and v.cents = r.cents
      and ((v.kind = 'vouch' and v.id > r.id)
        or (v.kind = 'pending' and v.id < r.id and v.id > coalesce((select max(p.id) from price_reports p
          where p.kind = 'report' and not p.hidden and p.venue_id = r.venue_id and p.item = r.item and p.id < r.id), 0)))) as vouches,
  coalesce((select max(v.created_at) from price_reports v
    where v.kind = 'vouch' and not v.hidden and v.venue_id = r.venue_id
      and v.item = r.item and v.cents = r.cents and v.id > r.id), r.created_at) as confirmed_at
from price_reports r
where r.kind = 'report' and not r.hidden
  and r.id = (select max(n.id) from price_reports n
    where n.kind = 'report' and not n.hidden and n.venue_id = r.venue_id and n.item = r.item)
"""

# A changed price waits as a `pending` row until someone else reports the same.
# These are the ones still waiting: newer than the price that shows.
WAITING_PRICES_SQL = """
select w.venue_id, w.item, w.cents, w.visit
from price_reports w
where w.kind = 'pending' and not w.hidden
  and w.id > coalesce((select max(n.id) from price_reports n
    where n.kind = 'report' and not n.hidden and n.venue_id = w.venue_id and n.item = w.item), 0)
"""

# A venue's happy hour is kept the same way as a price: the newest `report` row
# shows, a change waits as `pending` for a second visitor, and hiding a bad
# report brings back the one before it.
CURRENT_HAPPY_HOURS_SQL = """
select r.venue_id, r.days, r.start_min, r.end_min,
  (select count(*) from happy_hours v
    where not v.hidden and v.venue_id = r.venue_id and v.days = r.days and v.start_min = r.start_min and v.end_min = r.end_min
      and ((v.kind = 'vouch' and v.id > r.id)
        or (v.kind = 'pending' and v.id < r.id and v.id > coalesce((select max(p.id) from happy_hours p
          where p.kind = 'report' and not p.hidden and p.venue_id = r.venue_id and p.id < r.id), 0)))) as vouches,
  coalesce((select max(v.created_at) from happy_hours v
    where v.kind = 'vouch' and not v.hidden and v.venue_id = r.venue_id
      and v.days = r.days and v.start_min = r.start_min and v.end_min = r.end_min and v.id > r.id), r.created_at) as confirmed_at
from happy_hours r
where r.kind = 'report' and not r.hidden
  and r.id = (select max(n.id) from happy_hours n
    where n.kind = 'report' and not n.hidden and n.venue_id = r.venue_id)
"""

WAITING_HAPPY_HOURS_SQL = """
select w.venue_id, w.days, w.start_min, w.end_min, w.visit
from happy_hours w
where w.kind = 'pending' and not w.hidden
  and w.id > coalesce((select max(n.id) from happy_hours n
    where n.kind = 'report' and not n.hidden and n.venue_id = w.venue_id), 0)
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
create table if not exists happy_hours (
  id integer primary key autoincrement,
  venue_id text not null,
  days integer not null,
  start_min integer not null,
  end_min integer not null,
  kind text not null,
  visit text not null,
  created_at text not null,
  hidden integer not null default 0
);
create index if not exists happy_hours_venue on happy_hours (venue_id, id);
create table if not exists closure_reports (
  id integer primary key autoincrement,
  venue_id text not null,
  closed integer not null,
  visit text not null,
  created_at text not null
);
create table if not exists drink_suggestions (
  id integer primary key autoincrement,
  venue_id text not null,
  name text not null,
  cents integer,
  visit text not null,
  created_at text not null
);
create table if not exists events (
  id integer primary key autoincrement,
  visit text not null,
  name text not null,
  detail text not null default '{{}}',
  created_at text not null
);
drop view if exists current_prices;
create view current_prices as {CURRENT_PRICES_SQL};
drop view if exists waiting_prices;
create view waiting_prices as {WAITING_PRICES_SQL};
drop view if exists current_happy_hours;
create view current_happy_hours as {CURRENT_HAPPY_HOURS_SQL};
drop view if exists waiting_happy_hours;
create view waiting_happy_hours as {WAITING_HAPPY_HOURS_SQL};
"""

_PRICE_COLUMNS = ("venue_id", "item", "cents", "vouches", "confirmed_at")
_REPORT_COLUMNS = ("venue_id", "item", "cents", "kind", "visit", "created_at")
_HAPPY_COLUMNS = ("venue_id", "days", "start_min", "end_min", "vouches", "confirmed_at")
_HAPPY_REPORT_COLUMNS = ("venue_id", "days", "start_min", "end_min", "kind", "visit", "created_at")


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
        # A file made before suggestions could carry a price.
        if "cents" not in [row[1] for row in self._db.execute("pragma table_info(drink_suggestions)")]:
            self._db.execute("alter table drink_suggestions add column cents integer")

    def current_prices(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(f"select {', '.join(_PRICE_COLUMNS)} from current_prices").fetchall()
        return [dict(zip(_PRICE_COLUMNS, row)) for row in rows]

    def waiting(self, venue: str, item: str, cents: int) -> list[str]:
        """The visits that reported this price for a venue's item and still wait for a second."""
        with self._lock:
            rows = self._db.execute(
                "select visit from waiting_prices where venue_id = ? and item = ? and cents = ?", [venue, item, cents]
            ).fetchall()
        return [row[0] for row in rows]

    def add_report(self, row: dict) -> None:
        self.add_reports([row])

    def add_reports(self, rows: list[dict]) -> None:
        with self._lock, self._db:
            self._db.executemany(
                f"insert into price_reports ({', '.join(_REPORT_COLUMNS)}) values (?, ?, ?, ?, ?, ?)",
                [[row[k] for k in _REPORT_COLUMNS] for row in rows],
            )

    def current_happy_hours(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(f"select {', '.join(_HAPPY_COLUMNS)} from current_happy_hours").fetchall()
        return [dict(zip(_HAPPY_COLUMNS, row)) for row in rows]

    def waiting_happy_hours(self, venue: str, days: int, start: int, end: int) -> list[str]:
        """The visits that reported this happy hour for a venue and still wait for a second."""
        with self._lock:
            rows = self._db.execute(
                "select visit from waiting_happy_hours where venue_id = ? and days = ? and start_min = ? and end_min = ?",
                [venue, days, start, end],
            ).fetchall()
        return [row[0] for row in rows]

    def add_happy_hours(self, rows: list[dict]) -> None:
        with self._lock, self._db:
            self._db.executemany(
                f"insert into happy_hours ({', '.join(_HAPPY_REPORT_COLUMNS)}) values (?, ?, ?, ?, ?, ?, ?)",
                [[row[k] for k in _HAPPY_REPORT_COLUMNS] for row in rows],
            )

    def add_closure(self, row: dict) -> None:
        with self._lock, self._db:
            self._db.execute(
                "insert into closure_reports (venue_id, closed, visit, created_at) values (?, ?, ?, ?)",
                [row["venue_id"], int(row["closed"]), row["visit"], row["created_at"]],
            )

    def add_suggestion(self, row: dict) -> None:
        with self._lock, self._db:
            self._db.execute(
                "insert into drink_suggestions (venue_id, name, cents, visit, created_at) values (?, ?, ?, ?, ?)",
                [row["venue_id"], row["name"], row.get("cents"), row["visit"], row["created_at"]],
            )

    def forget_suggestions(self, before: str) -> None:
        """Delete the suggested drinks made before a time (ISO 8601)."""
        with self._lock, self._db:
            self._db.execute("delete from drink_suggestions where created_at < ?", [before])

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

    def _all(self, path: str, columns: tuple[str, ...], order: str) -> list[dict]:
        rows: list[dict] = []
        while True:
            response = self._http.get(path, params={"select": ",".join(columns), "order": order, "limit": self.PAGE, "offset": len(rows)})
            response.raise_for_status()
            page = response.json()
            if not page:  # an empty page, not a short one: the project may allow fewer rows per request
                return rows
            rows += page

    def current_prices(self) -> list[dict]:
        return self._all("/current_prices", _PRICE_COLUMNS, "venue_id,item")

    def current_happy_hours(self) -> list[dict]:
        return self._all("/current_happy_hours", _HAPPY_COLUMNS, "venue_id")

    def waiting_happy_hours(self, venue: str, days: int, start: int, end: int) -> list[str]:
        response = self._http.get(
            "/waiting_happy_hours",
            params={"select": "visit", "venue_id": f"eq.{venue}", "days": f"eq.{days}", "start_min": f"eq.{start}", "end_min": f"eq.{end}"},
        )
        response.raise_for_status()
        return [row["visit"] for row in response.json()]

    def waiting(self, venue: str, item: str, cents: int) -> list[str]:
        response = self._http.get(
            "/waiting_prices",
            params={"select": "visit", "venue_id": f"eq.{venue}", "item": f"eq.{item}", "cents": f"eq.{cents}"},
        )
        response.raise_for_status()
        return [row["visit"] for row in response.json()]

    def add_report(self, row: dict) -> None:
        self._insert("/price_reports", row)

    def add_reports(self, rows: list[dict]) -> None:
        self._insert("/price_reports", rows)

    def add_happy_hours(self, rows: list[dict]) -> None:
        self._insert("/happy_hours", rows)

    def add_closure(self, row: dict) -> None:
        self._insert("/closure_reports", row)

    def add_suggestion(self, row: dict) -> None:
        self._insert("/drink_suggestions", row)

    def forget_suggestions(self, before: str) -> None:
        """Delete the suggested drinks made before a time (ISO 8601)."""
        self._http.delete("/drink_suggestions", params={"created_at": f"lt.{before}"}, headers={"Prefer": "return=minimal"}).raise_for_status()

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
