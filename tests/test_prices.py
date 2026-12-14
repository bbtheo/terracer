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


def _books(tmp_path, clock=None):
    clock = clock or Clock()
    db = store.SqliteStore(tmp_path / "t.sqlite")
    limits = prices.Limits(clock)
    return prices.PriceBook(db, {"a", "b"}, clock, limits), prices.HappyHourBook(db, {"a", "b"}, clock, limits), db


WEEKDAYS = 0b0011111  # Monday to Friday


def test_a_happy_hour_price_is_a_price_of_its_own(tmp_path):
    book, _ = _book(tmp_path)
    assert book.submit("a", "beer", 790, "v1")[0] == "report"
    assert book.submit("a", "beer_hh", 550, "v1")[0] == "report"
    assert book.snapshot()["a"] == {"beer": book.current("a", "beer"), "beer_hh": book.current("a", "beer_hh")}
    assert book.submit("a", "beer_hh", 500, "v2")[0] == "pending"
    assert book.current("a", "beer")[0] == 790
    # It may be half as low as the drink's normal price, and no lower.
    assert book.submit("b", "beer_hh", 100, "v1")[0] == "report"
    with pytest.raises(prices.Rejected):
        book.submit("b", "beer", 100, "v1")
    with pytest.raises(prices.Rejected):
        book.submit("b", "beer_hh", 99, "v1")
    assert set(prices.PRICED) == set(prices.ITEMS) | {item + prices.HAPPY for item in prices.ITEMS}
    assert "HAPPY = '_hh'" in (APP / "www" / "terracer.js").read_text()


def test_a_happy_hour_shows_and_a_change_waits(tmp_path):
    clock = Clock()
    _, hours, db = _books(tmp_path, clock)
    assert hours.snapshot() == {}
    assert hours.submit("a", [WEEKDAYS, 900, 1080], "v1") == ("report", [WEEKDAYS, 900, 1080, 0, int(clock.now)])
    assert hours.submit("a", (WEEKDAYS, 900, 1080), "v2")[0] == "vouch"  # how Shiny hands a list over
    # One visitor alone does not change it, and it can still be vouched for meanwhile.
    assert hours.submit("a", [127, 960, 1140], "v3") == ("pending", [WEEKDAYS, 900, 1080, 1, int(clock.now)])
    assert hours.submit("a", [127, 960, 1140], "v3")[0] == "pending"
    assert db.waiting_happy_hours("a", 127, 960, 1140) == ["v3"]
    assert hours.vouch("a", [WEEKDAYS, 900, 1080], "v4")[:4] == [WEEKDAYS, 900, 1080, 2]
    clock.now += 3600
    assert hours.submit("a", [127, 960, 1140], "v5") == ("report", [127, 960, 1140, 1, int(clock.now)])
    assert db.waiting_happy_hours("a", 127, 960, 1140) == []
    with pytest.raises(prices.Rejected):
        hours.submit("a", [WEEKDAYS, 900, 1080], "v6", vouch=True)
    assert hours.vouch("a", [WEEKDAYS, 900, 1080], "v6")[:3] == [127, 960, 1140]  # a stale vouch changes nothing
    assert hours.current("a")[3] == 1
    assert hours.current("b") is None


def test_a_venue_can_be_said_to_have_no_happy_hour(tmp_path):
    _, hours, _ = _books(tmp_path)
    # The first word on a venue shows at once, whichever it is.
    assert hours.submit("b", [0, 600, 700], "v1")[1][:3] == [0, 0, 0]
    hours.submit("a", [WEEKDAYS, 900, 1080], "v1")
    assert hours.submit("a", [0, 0, 0], "v2")[0] == "pending"
    assert hours.current("a")[:3] == [WEEKDAYS, 900, 1080]
    assert hours.submit("a", [0, 0, 0], "v3")[0] == "report"
    assert hours.snapshot()["a"][:3] == [0, 0, 0]


def test_the_store_agrees_with_the_happy_hour_book(tmp_path):
    clock = Clock()
    _, hours, db = _books(tmp_path, clock)
    hours.submit("a", [WEEKDAYS, 900, 1080], "v1")
    hours.submit("a", [WEEKDAYS, 900, 1080], "v2", vouch=True)
    hours.submit("a", [96, 840, 1020], "v3")
    hours.submit("a", [96, 840, 1020], "v4")
    clock.now += 60
    hours.submit("a", [96, 840, 1020], "v5", vouch=True)
    hours.submit("a", [0, 0, 0], "v6")  # still waiting
    hours.submit("b", [127, 960, 1140], "v1")
    cached = hours.snapshot()
    assert prices.HappyHourBook(db, {"a", "b"}, clock).snapshot() == cached
    assert cached == {"a": [96, 840, 1020, 2, int(clock.now)], "b": [127, 960, 1140, 0, int(clock.now)]}
    db._db.execute("update happy_hours set hidden = 1 where days = 96")
    db._db.commit()
    assert [(r["days"], r["vouches"]) for r in db.current_happy_hours()] == [(WEEKDAYS, 1), (127, 0)]


@pytest.mark.parametrize(
    "venue, hours",
    [
        ("nowhere", [WEEKDAYS, 900, 1080]),
        ("a", [128, 900, 1080]),
        ("a", [-1, 900, 1080]),
        ("a", [WEEKDAYS, 1080, 900]),
        ("a", [WEEKDAYS, 900, 900]),
        ("a", [WEEKDAYS, 900, 1470]),
        ("a", [WEEKDAYS, 905, 1080]),
        ("a", [WEEKDAYS, 900]),
        ("a", [WEEKDAYS, 900.0, 1080]),
        ("a", [True, 900, 1080]),
        ("a", "weekdays 15-18"),
        ("a", None),
    ],
)
def test_bad_happy_hours_are_turned_away(tmp_path, venue, hours):
    _, book, db = _books(tmp_path)
    with pytest.raises(prices.Rejected):
        book.submit(venue, hours, "v1")
    assert db.current_happy_hours() == []


def test_a_card_is_saved_in_one_message(tmp_path):
    book, hours, _ = _books(tmp_path)
    reply, logs = prices.take(book, hours, {"venue": "a", "prices": {"beer": 790, "beer_hh": 550, "wine": 1}, "happy": (WEEKDAYS, 900, 1080)}, "v1")
    assert reply["prices"]["beer"][0] == 790 and reply["prices"]["beer_hh"][0] == 550 and reply["prices"]["wine"] is None
    assert reply["happy"][:3] == [WEEKDAYS, 900, 1080] and reply["happy_waiting"] is False
    assert reply["waiting"] == {} and list(reply["errors"]) == ["wine"]
    assert [name for name, _ in logs] == ["price", "price", "price_rejected", "happy_hour"]
    # A second visitor's changes wait, and the reply says which.
    reply, _ = prices.take(book, hours, {"venue": "a", "prices": {"beer": 820}, "happy": [0, 0, 0]}, "v2")
    assert reply["prices"]["beer"][0] == 790 and reply["waiting"] == {"beer": 820}
    assert reply["happy"][:3] == [WEEKDAYS, 900, 1080] and reply["happy_waiting"] is True
    reply, _ = prices.take(book, hours, {"venue": "a", "happy": [WEEKDAYS, 900, 1500]}, "v3")
    assert reply["errors"] == {"happy": "Pick the days and the hours"} and reply["happy"][:3] == [WEEKDAYS, 900, 1080]
    for sent in ({"venue": "nowhere", "prices": {"beer": 700}}, {"venue": "a", "prices": {str(n): 700 for n in range(11)}}):
        reply, _ = prices.take(book, hours, sent, "v4")
        assert reply["errors"] and not any(reply["prices"].values())
    assert prices.take(book, hours, {"venue": "a", "prices": {"beer": 700}, "vouch": True, "happy": "daily"}, "v4")[0]["errors"]
    for sent in (None, "beer", ("a", 700), {"prices": "all"}):  # nothing in it to save
        assert prices.take(book, hours, sent, "v4")[0]["errors"] == {}
    assert book.snapshot() == {"a": {"beer": book.current("a", "beer"), "beer_hh": book.current("a", "beer_hh")}}


def test_a_whole_card_is_vouched_for_at_once(tmp_path):
    clock = Clock()
    book, hours, db = _books(tmp_path, clock)
    prices.take(book, hours, {"venue": "a", "prices": {"beer": 790, "beer_hh": 550, "wine": 850}, "happy": [WEEKDAYS, 900, 1080]}, "v1")
    clock.now += 3600
    # The visitor saw an older wine price: that one is left alone, the rest is backed.
    seen = {"venue": "a", "prices": {"beer": 790, "beer_hh": 550, "wine": 800, "cider": 800}, "happy": [WEEKDAYS, 900, 1080], "vouch": True}
    reply, logs = prices.take(book, hours, seen, "v2")
    assert reply["prices"] == {"beer": [790, 1, int(clock.now)], "beer_hh": [550, 1, int(clock.now)], "wine": [850, 0, int(clock.now) - 3600], "cider": None}
    assert reply["happy"] == [WEEKDAYS, 900, 1080, 1, int(clock.now)] and reply["errors"] == {}
    assert [name for name, _ in logs] == ["check"]
    # Asking again adds nothing, and the store counts the same.
    assert prices.take(book, hours, seen, "v2")[0]["prices"]["beer"][1] == 1
    assert {(r["item"], r["vouches"]) for r in db.current_prices()} == {("beer", 1), ("beer_hh", 1), ("wine", 0)}
    assert db.current_happy_hours()[0]["vouches"] == 1
    # However many prices are on it, a card counts once towards what a visit may send.
    for n in range(prices.MAX_PER_VISIT - 2):
        assert prices.take(book, hours, seen, "v2")[0]["errors"] == {}
    assert prices.take(book, hours, seen, "v2")[0]["errors"] == {"all": "Too much at once, try again later"}
    assert prices.take(book, hours, {**seen, "prices": {"vodka": 700}}, "v3")[0]["errors"]


def test_prices_and_happy_hours_share_what_a_visit_may_send(tmp_path):
    book, hours, _ = _books(tmp_path)
    for n in range(prices.MAX_PER_VISIT - 1):
        book.submit("a", "beer", 500 + n, "v1")
    hours.submit("a", [WEEKDAYS, 900, 1080], "v1")
    with pytest.raises(prices.Rejected):
        hours.submit("a", [127, 900, 1080], "v1")
    with pytest.raises(prices.Rejected):
        book.submit("a", "beer", 900, "v1")
    hours.forget("v1")
    assert book.submit("a", "beer", 900, "v1")[0] == "pending"


def test_a_closed_venue_is_reported_and_taken_back(tmp_path):
    book, _, db = _books(tmp_path)
    prices.report_closed(db, {"a", "b"}, book.limits, "a", True, "v1", 1_800_000_000)
    prices.report_closed(db, {"a", "b"}, book.limits, "a", False, "v1", 1_800_000_060)
    rows = db._db.execute("select venue_id, closed, visit, created_at from closure_reports order by id").fetchall()
    assert rows == [("a", 1, "v1", "2027-01-15T08:00:00+00:00"), ("a", 0, "v1", "2027-01-15T08:01:00+00:00")]
    for venue, closed in (("nowhere", True), ("a", "yes"), ("a", None), (["a"], True)):
        with pytest.raises(prices.Rejected):
            prices.report_closed(db, {"a", "b"}, book.limits, venue, closed, "v1", 1_800_000_000)
    for n in range(prices.MAX_PER_VISIT - 2):
        prices.report_closed(db, {"a", "b"}, book.limits, "b", True, "v1", 1_800_000_000)
    with pytest.raises(prices.Rejected):
        prices.report_closed(db, {"a", "b"}, book.limits, "b", True, "v1", 1_800_000_000)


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
    assert squeeze(store.CURRENT_HAPPY_HOURS_SQL) in squeeze(newest("current_happy_hours"))
    assert squeeze(store.WAITING_HAPPY_HOURS_SQL) in squeeze(newest("waiting_happy_hours"))
    for item in prices.PRICED:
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


def test_supabase_keeps_happy_hours_and_closures():
    seen = []
    shown = [{"venue_id": "node/1", "days": WEEKDAYS, "start_min": 900, "end_min": 1080, "vouches": 2, "confirmed_at": "2026-12-10T12:00:00+00:00"}]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            seen.append((request.url.path, json.loads(request.content)))
            return httpx.Response(201)
        seen.append((request.url.path, dict(request.url.params)))
        if request.url.path.endswith("/waiting_happy_hours"):
            return httpx.Response(200, json=[{"visit": "v1"}])
        return httpx.Response(200, json=shown if request.url.params["offset"] == "0" else [])

    db = _supabase(handler)
    hours = prices.HappyHourBook(db, {"node/1"})
    assert hours.snapshot() == {"node/1": [WEEKDAYS, 900, 1080, 2, store.epoch("2026-12-10T12:00:00+00:00")]}
    assert seen[0][0] == "/rest/v1/current_happy_hours" and seen[0][1]["select"] == "venue_id,days,start_min,end_min,vouches,confirmed_at"
    del seen[:]
    assert hours.submit("node/1", [127, 960, 1140], "v2")[0] == "report"  # v1 was waiting with the same
    assert seen[0] == ("/rest/v1/waiting_happy_hours", {"select": "visit", "venue_id": "eq.node/1", "days": "eq.127", "start_min": "eq.960", "end_min": "eq.1140"})
    path, rows = seen[1]
    assert path == "/rest/v1/happy_hours" and [(r["days"], r["start_min"], r["end_min"], r["kind"], r["visit"]) for r in rows] == [(127, 960, 1140, "report", "v2")]
    del seen[:]
    closure = {"venue_id": "node/1", "closed": True, "visit": "v1", "created_at": store.now_iso(0)}
    db.add_closure(closure)
    db.add_reports([{"venue_id": "node/1", "item": "beer", "cents": 750, "kind": "vouch", "visit": "v1", "created_at": store.now_iso(0)}] * 2)
    assert seen[0] == ("/rest/v1/closure_reports", closure)
    assert seen[1][0] == "/rest/v1/price_reports" and len(seen[1][1]) == 2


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
