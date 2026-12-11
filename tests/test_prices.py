"""Tests for visitor-reported prices, the usage log and where both are kept."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parents[1]
APP = REPO / "src" / "app"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"terracer_{name}", APP / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


store = _load("store")
prices = _load("prices")
usage = _load("usage")


class Clock:
    def __init__(self, now: float = 1_800_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


def _book(tmp_path, clock=None):
    db = store.SqliteStore(tmp_path / "t.sqlite")
    return prices.PriceBook(db, {"a", "b"}, clock or Clock()), db


def test_a_report_shows_and_a_vouch_counts(tmp_path):
    clock = Clock()
    book, _ = _book(tmp_path, clock)
    assert book.snapshot() == {}
    assert book.submit("a", "beer", 750, "v1") == ("report", [750, 0, int(clock.now)])
    clock.now += 3600
    assert book.submit("a", "beer", 750, "v2", vouch=True) == ("vouch", [750, 1, int(clock.now)])
    assert book.snapshot() == {"a": {"beer": [750, 1, int(clock.now)]}}


def test_the_same_price_from_someone_else_is_a_vouch(tmp_path):
    book, _ = _book(tmp_path)
    book.submit("a", "beer", 750, "v1")
    assert book.submit("a", "beer", 750, "v2")[0] == "vouch"
    assert book.current("a", "beer")[:2] == [750, 1]


def test_one_visit_backs_a_price_once(tmp_path):
    book, db = _book(tmp_path)
    book.submit("a", "beer", 750, "v1")
    assert book.submit("a", "beer", 750, "v1", vouch=True)[0] == "same"
    book.submit("a", "beer", 750, "v2", vouch=True)
    assert book.submit("a", "beer", 750, "v2", vouch=True) == ("same", book.current("a", "beer"))
    assert db.current_prices()[0]["vouches"] == 1


def test_a_changed_price_waits_for_a_second_visitor(tmp_path):
    clock = Clock()
    book, db = _book(tmp_path, clock)
    book.submit("a", "beer", 750, "v1")
    book.submit("a", "beer", 750, "v2", vouch=True)
    # One visitor alone does not change the price, however often they say it.
    assert book.submit("a", "beer", 800, "v3") == ("pending", [750, 1, int(clock.now)])
    assert book.submit("a", "beer", 800, "v3") == ("pending", [750, 1, int(clock.now)])
    assert db.waiting("a", "beer", 800) == ["v3"]
    assert [r["cents"] for r in db.current_prices()] == [750]
    # The price shown can still be vouched for meanwhile.
    assert book.submit("a", "beer", 750, "v4", vouch=True)[1][:2] == [750, 2]
    clock.now += 3600
    # The second visitor's report makes it the price, seen by one other.
    assert book.submit("a", "beer", 800, "v5") == ("report", [800, 1, int(clock.now)])
    assert db.waiting("a", "beer", 800) == []
    # A vouch sent for the price that was showing before must not bring it back.
    with pytest.raises(prices.Rejected):
        book.submit("a", "beer", 750, "v6", vouch=True)
    assert book.current("a", "beer")[0] == 800


def test_a_report_from_before_the_price_changed_no_longer_counts(tmp_path):
    book, _ = _book(tmp_path)
    book.submit("a", "beer", 700, "v1")
    assert book.submit("a", "beer", 800, "v2")[0] == "pending"
    assert book.submit("a", "beer", 900, "v3")[0] == "pending"
    assert book.submit("a", "beer", 900, "v4")[0] == "report"
    # v2 said 800 while 700 was showing. Now 900 shows, and 800 starts over.
    assert book.submit("a", "beer", 800, "v5") == ("pending", book.current("a", "beer"))
    assert book.current("a", "beer")[0] == 900


def test_a_venues_drinks_wait_apart(tmp_path):
    book, _ = _book(tmp_path)
    book.submit("a", "beer", 700, "v1")
    book.submit("b", "beer", 700, "v1")
    book.submit("a", "wine", 900, "v1")
    assert book.submit("a", "beer", 800, "v2")[0] == "pending"
    assert book.submit("b", "beer", 800, "v3")[0] == "pending"
    assert book.submit("a", "wine", 800, "v4")[0] == "pending"
    assert book.submit("a", "beer", 800, "v5")[0] == "report"


def test_long_drink_and_cider_are_priced_apart(tmp_path):
    book, _ = _book(tmp_path)
    assert book.submit("a", "long_drink", 900, "v1")[0] == "report"
    assert book.submit("a", "cider", 850, "v1")[0] == "report"
    assert book.snapshot()["a"]["long_drink"][0] == 900
    assert book.snapshot()["a"]["cider"][0] == 850
    assert list(prices.ITEMS) == ["beer", "long_drink", "cider", "wine", "coffee"]
    page = (APP / "www" / "terracer.js").read_text()
    for item in prices.ITEMS:  # the page offers the same drinks as the server takes
        assert f"key: '{item}'" in page


def test_the_store_agrees_with_the_book(tmp_path):
    clock = Clock()
    book, db = _book(tmp_path, clock)
    book.submit("a", "beer", 700, "v1")
    book.submit("a", "beer", 700, "v2", vouch=True)
    book.submit("a", "beer", 750, "v3")
    book.submit("a", "beer", 750, "v4")
    book.submit("a", "beer", 700, "v5")  # back towards a price that had a vouch before
    book.submit("a", "beer", 700, "v6")
    book.submit("a", "wine", 900, "v1")
    clock.now += 60
    book.submit("a", "wine", 900, "v2", vouch=True)
    book.submit("a", "wine", 950, "v3")  # still waiting
    book.submit("b", "coffee", 350, "v1")
    cached = book.snapshot()
    fresh = prices.PriceBook(db, {"a", "b"}, clock).snapshot()
    assert fresh == cached
    assert fresh["a"] == {"beer": [700, 1, int(clock.now) - 60], "wine": [900, 1, int(clock.now)]}


def test_hiding_a_report_brings_back_the_one_before(tmp_path):
    book, db = _book(tmp_path)
    book.submit("a", "beer", 700, "v1")
    book.submit("a", "beer", 1900, "v2")
    assert book.submit("a", "beer", 1900, "v3")[1][:2] == [1900, 1]
    db._db.execute("update price_reports set hidden = 1 where cents = 1900")
    db._db.commit()
    assert [(r["cents"], r["vouches"]) for r in db.current_prices()] == [(700, 0)]


@pytest.mark.parametrize(
    "venue, item, cents",
    [
        ("nowhere", "beer", 700),
        ("a", "vodka", 700),
        ("a", "beer", 199),
        ("a", "beer", 2001),
        ("a", "coffee", 1500),
        ("a", "beer", 7.5),
        ("a", "beer", "700"),
        ("a", "beer", True),
        ("a", "beer", None),
        (["a"], "beer", 700),
        ("a", {"x": 1}, 700),
    ],
)
def test_bad_prices_are_turned_away(tmp_path, venue, item, cents):
    book, db = _book(tmp_path)
    with pytest.raises(prices.Rejected):
        book.submit(venue, item, cents, "v1")
    assert db.current_prices() == []


def test_a_visit_can_only_send_so_many(tmp_path):
    book, _ = _book(tmp_path)
    for n in range(prices.MAX_PER_VISIT):
        book.submit("a", "beer", 500 + n, "v1")
    with pytest.raises(prices.Rejected):
        book.submit("a", "beer", 900, "v1")
    assert book.submit("a", "beer", 900, "v2")[0] == "pending"
    book.forget("v1")
    assert book.submit("a", "beer", 910, "v1")[0] == "pending"


def test_everyone_together_can_only_send_so_many(tmp_path):
    clock = Clock()
    book, _ = _book(tmp_path, clock)
    for n in range(prices.MAX_PER_WINDOW):
        book.submit("a", "beer", 500 + n, f"v{n}")
    with pytest.raises(prices.Rejected):
        book.submit("a", "beer", 900, "late")
    clock.now += prices.WINDOW_S + 1
    assert book.submit("a", "beer", 900, "late")[0] == "pending"


def test_the_book_reads_again_after_a_minute(tmp_path):
    clock = Clock()
    book, db = _book(tmp_path, clock)
    other = prices.PriceBook(db, {"a", "b"}, clock)
    assert other.snapshot() == {}
    book.submit("a", "beer", 750, "v1")
    assert other.snapshot() == {}
    clock.now += prices.MAX_AGE_S + 1
    assert other.snapshot() == {"a": {"beer": [750, 0, int(clock.now) - prices.MAX_AGE_S - 1]}}


def test_a_failed_save_leaves_the_price_alone(tmp_path):
    book, db = _book(tmp_path)
    book.submit("a", "beer", 750, "v1")

    def broken(row):
        raise OSError("no connection")

    db.add_report = broken
    with pytest.raises(OSError):
        book.submit("a", "beer", 800, "v2")
    assert book.current("a", "beer")[0] == 750


def test_the_migrations_hold_the_same_price_queries():
    squeeze = lambda text: " ".join(text.split())  # noqa: E731
    migrations = [path.read_text() for path in sorted((REPO / "supabase" / "migrations").glob("*.sql"))]

    def newest(view):
        """The last definition of a view, which is the one the database ends up with."""
        found = None
        for text in migrations:
            start = text.find(f"view public.{view} ")
            if start >= 0:
                found = text[start : text.index(";", start)]
        return found

    assert squeeze(store.CURRENT_PRICES_SQL) in squeeze(newest("current_prices"))
    assert squeeze(store.WAITING_PRICES_SQL) in squeeze(newest("waiting_prices"))
    for item in prices.ITEMS:
        assert f"'{item}'" in "".join(migrations)


def test_migrations_are_named_so_they_apply_in_order():
    names = [path.name for path in (REPO / "supabase" / "migrations").glob("*.sql")]
    assert names
    for name in names:
        stamp, _, rest = name.partition("_")
        assert len(stamp) == 14 and stamp.isdigit() and rest.endswith(".sql"), name


def test_times_round_trip():
    assert store.epoch(store.now_iso(1_800_000_000)) == 1_800_000_000
    assert store.epoch("2026-12-10T12:00:00") == store.epoch("2026-12-10T12:00:00+00:00")
    assert store.epoch("2026-12-10T14:00:00.123456+02:00") == store.epoch("2026-12-10T12:00:00+00:00")


def test_events_are_kept(tmp_path):
    db = store.SqliteStore(tmp_path / "t.sqlite")
    db.add_events([usage.row("v1", "open", {"wide": True}, 1_800_000_000), usage.row("v1", "end", {"seconds": 12}, 1_800_000_012)])
    rows = db._db.execute("select visit, name, detail, created_at from events order by id").fetchall()
    assert rows[0] == ("v1", "open", '{"wide": true}', "2027-01-15T08:00:00+00:00")
    assert json.loads(rows[1][2]) == {"seconds": 12}


def test_only_known_events_pass():
    started, now = 1_800_000_000.0, 1_800_000_100.0
    sent = [
        {"n": "open", "t": 0, "d": {"wide": True, "lang": "fi-FI", "from": ""}},
        {"n": "select", "t": 5, "d": {"venue": "node/1", "name": "x" * 200, "nested": {"a": 1}, "list": [1]}},
        {"n": "price", "t": 6, "d": {"cents": 1}},  # only the server writes this one
        {"n": "time", "t": 1e9, "d": None},
        {"n": "date", "t": -50},
        {"n": "view", "t": "soon", "d": {str(k): k for k in range(20)}},
        "open",
        None,
    ]
    rows = usage.clean(sent, "v1", started, now, 100)
    assert [r["name"] for r in rows] == ["open", "select", "time", "date", "view"]
    assert all(r["visit"] == "v1" for r in rows)
    assert rows[0]["detail"] == {"wide": True, "lang": "fi-FI", "from": ""}
    assert rows[1]["detail"] == {"venue": "node/1", "name": "x" * usage.MAX_TEXT}
    assert rows[1]["created_at"] == store.now_iso(started + 5)
    # Times stay inside the visit, whatever the page claims.
    assert rows[2]["created_at"] == store.now_iso(now) and rows[3]["created_at"] == store.now_iso(started)
    assert rows[4]["created_at"] == store.now_iso(now) and len(rows[4]["detail"]) == usage.MAX_FIELDS
    assert usage.clean(sent, "v1", started, now, 2) == rows[:2]
    assert usage.clean(tuple(sent), "v1", started, now, 100) == rows  # how Shiny hands a list over
    assert usage.clean({"n": "open"}, "v1", started, now, 100) == []


def _supabase(handler, key="sb_secret_abc"):
    return store.SupabaseStore("https://ref.supabase.co/", key, transport=httpx.MockTransport(handler))


def test_supabase_reads_every_page():
    rows = [{"venue_id": f"n{i}", "item": "beer", "cents": 700, "vouches": 0, "confirmed_at": "2026-12-10T12:00:00+00:00"} for i in range(5)]
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        offset = int(request.url.params["offset"])
        return httpx.Response(200, json=rows[offset : offset + 2])  # a project that allows two rows a request

    db = _supabase(handler)
    assert db.current_prices() == rows
    assert [int(r.url.params["offset"]) for r in seen] == [0, 2, 4, 5]
    assert seen[0].url.path == "/rest/v1/current_prices"
    assert seen[0].headers["apikey"] == "sb_secret_abc" and "authorization" not in seen[0].headers
    book = prices.PriceBook(db, {"n0"})
    assert book.snapshot()["n0"] == {"beer": [700, 0, store.epoch("2026-12-10T12:00:00+00:00")]}


def test_supabase_writes_rows():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, request.headers.get("prefer"), json.loads(request.content)))
        return httpx.Response(201)

    db = _supabase(handler, key="eyJlegacy")
    report = {"venue_id": "a", "item": "beer", "cents": 750, "kind": "report", "visit": "v1", "created_at": store.now_iso(0)}
    db.add_report(report)
    event = usage.row("v1", "open", {"wide": False}, 0)
    db.add_events([event])
    assert seen == [("/rest/v1/price_reports", "return=minimal", report), ("/rest/v1/events", "return=minimal", [event])]
    assert db._http.headers["authorization"] == "Bearer eyJlegacy"  # the older service_role token


def test_supabase_asks_who_waits_for_a_price():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, dict(request.url.params)))
        return httpx.Response(200, json=[{"visit": "v1"}, {"visit": "v2"}])

    db = store.SupabaseStore("https://x.supabase.co", "sb_secret_abc", transport=httpx.MockTransport(handler))
    assert db.waiting("node/1", "beer", 800) == ["v1", "v2"]
    assert seen == [("/rest/v1/waiting_prices", {"select": "visit", "venue_id": "eq.node/1", "item": "eq.beer", "cents": "eq.800"})]


def test_supabase_errors_are_raised():
    db = _supabase(lambda request: httpx.Response(401, json={"message": "Invalid API key"}))
    with pytest.raises(httpx.HTTPStatusError):
        db.current_prices()
    with pytest.raises(httpx.HTTPStatusError):
        db.add_events([usage.row("v1", "open", {}, 0)])


def test_without_settings_the_store_is_a_local_file(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("TERRACER_DB", str(tmp_path / "deep" / "t.sqlite"))
    assert isinstance(store.open_store(), store.SqliteStore)
    assert (tmp_path / "deep" / "t.sqlite").exists()
    monkeypatch.setenv("SUPABASE_URL", "https://ref.supabase.co")
    monkeypatch.setenv("SUPABASE_KEY", "sb_secret_abc")
    assert isinstance(store.open_store(), store.SupabaseStore)


def test_a_change_of_drink_is_logged():
    kept = usage.clean([{"n": "drink", "t": 3, "d": {"item": "wine"}}], "v1", 1_800_000_000.0, 1_800_000_010.0, 10)
    assert [(row["name"], row["detail"]) for row in kept] == [("drink", {"item": "wine"})]
