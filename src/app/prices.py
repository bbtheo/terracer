"""Prices and happy hours that visitors report for a venue, and the rules for accepting them.

Anyone may report a price or vouch for the one shown. The first price for a
venue's drink shows at once. A different price after that waits until a second
visitor reports the same one, and then replaces the price shown.
A venue's happy hour follows the same rule: its days and hours, or that it has
none. So does what a drink costs during it, which is a price of its own
(`beer_hh` beside `beer`).
The books keep what shows in memory and read it again from the store once it
is a minute old, so several server processes stay in step.
"""

from __future__ import annotations

import sys
import threading
import time
from collections import deque
from pathlib import Path

# Import the sibling module whether loaded as a script, a module or by file path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import store as storage  # noqa: E402

# Lowest and highest price accepted, in cents. Each glass a drink comes in is a
# price of its own. The drink's own name is the glass a card offers first (beer
# 0,5 l, long drink and cider 0,33 l, wine 12 cl), and the other glasses add
# their size in centilitres (`beer_40cl`); a wine bottle is `wine_bottle`.
# From `guinness` on are drinks a card adds by name: beers in a beer's
# glasses, the rest in one measure.
ITEMS = {
    "beer": (200, 2000),
    "beer_33cl": (200, 2000),
    "beer_40cl": (200, 2000),
    "long_drink": (200, 2000),
    "long_drink_40cl": (200, 2000),
    "long_drink_50cl": (200, 2000),
    "cider": (200, 2000),
    "cider_40cl": (200, 2000),
    "cider_50cl": (200, 2000),
    "wine": (300, 2500),
    "wine_16cl": (300, 3000),
    "wine_24cl": (400, 4000),
    "wine_bottle": (1500, 15000),
    "coffee": (100, 1000),
    "guinness": (200, 2000),
    "guinness_33cl": (200, 2000),
    "guinness_40cl": (200, 2000),
    "spaten": (200, 2000),
    "spaten_33cl": (200, 2000),
    "spaten_40cl": (200, 2000),
    "pilsner_urquell": (200, 2000),
    "pilsner_urquell_33cl": (200, 2000),
    "pilsner_urquell_40cl": (200, 2000),
    "paulaner": (200, 2000),
    "paulaner_33cl": (200, 2000),
    "paulaner_40cl": (200, 2000),
    "na_beer": (200, 1500),
    "seltzer": (200, 1500),
    "gin_tonic": (400, 2500),
    "spritz": (400, 2500),
    "sparkling_wine": (300, 2500),
    "shot": (200, 1500),
    "soft_drink": (100, 1000),
}
# A drink's happy hour price is kept under the drink's name with this ending, and may be half as low.
HAPPY = "_hh"
PRICED = {**ITEMS, **{item + HAPPY: (low // 2, high) for item, (low, high) in ITEMS.items()}}
# What one visit, and all visits together in a window, may send. A message
# counts once however many prices it carries: a card saved, a card vouched for,
# a closure. Suggested drinks have limits of their own, so they never use up
# what prices may send.
MAX_PER_VISIT = 20
MAX_PER_WINDOW = 60
SUGGEST_PER_VISIT = 5
SUGGEST_PER_WINDOW = 20
WINDOW_S = 600
MAX_DRINK_NAME = 60  # characters in a drink a visitor suggests
# A suggested drink may come with what it costs, between these (cents, as the database checks).
SUGGEST_CENTS = (50, 15000)
SUGGEST_KEEP_DAYS = 90  # suggestions nobody has dealt with by then are deleted
MAX_AGE_S = 60
ALL_DAYS = 127  # the weekdays as bits, Monday the lowest
DAY_MIN = 1440
STEP_MIN = 30


def _euros(cents: int) -> str:
    """5,50 or 20: how a price reads on the page."""
    return f"{cents // 100},{cents % 100:02d}" if cents % 100 else str(cents // 100)


class Rejected(ValueError):
    """A report that was not saved; the message is shown to the visitor."""


class Limits:
    """How much one visit, and all visits together, may send in a while."""

    def __init__(self, clock=time.time, per_visit: int = MAX_PER_VISIT, per_window: int = MAX_PER_WINDOW):
        self._clock = clock
        self._per_visit_max = per_visit
        self._per_window_max = per_window
        self._lock = threading.Lock()
        self._per_visit: dict[str, int] = {}
        self._recent: deque[float] = deque()

    def spend(self, visit: str) -> None:
        now = self._clock()
        with self._lock:
            while self._recent and now - self._recent[0] > WINDOW_S:
                self._recent.popleft()
            if self._per_visit.get(visit, 0) >= self._per_visit_max or len(self._recent) >= self._per_window_max:
                raise Rejected("Too much at once, try again later")
            self._per_visit[visit] = self._per_visit.get(visit, 0) + 1
            self._recent.append(now)

    def forget(self, visit: str) -> None:
        with self._lock:
            self._per_visit.pop(visit, None)


class _Book:
    """What shows for each key, and the rule for changing it. A key is what a
    report is about and a value is what it says. An entry is
    [value, vouches, confirmed (seconds since 1970)]."""

    CHANGED = "That has just changed"

    def __init__(self, store, venues: set[str], clock=time.time, limits: Limits | None = None):
        self._store = store
        self._venues = venues
        self._clock = clock
        self.limits = limits or Limits(clock)
        self._lock = threading.Lock()
        self._shown: dict = {}
        self._loaded: float | None = None
        self._backed: dict = {}  # (visit, key): the value it reported or vouched for

    def _read(self) -> dict:
        raise NotImplementedError

    def _waiting(self, key, value) -> list[str]:
        raise NotImplementedError

    def _row(self, key, value, kind: str, visit: str, now: float) -> dict:
        raise NotImplementedError

    def _add(self, rows: list[dict]) -> None:
        raise NotImplementedError

    def _refresh(self) -> None:
        if self._loaded is None or self._clock() - self._loaded > MAX_AGE_S:
            shown = self._read()
            with self._lock:
                self._shown = shown
                self._loaded = self._clock()

    def _current(self, key) -> list | None:
        with self._lock:
            entry = self._shown.get(key)
            return list(entry) if entry else None

    def _submit(self, key, value, visit: str, vouch: bool = False, counted: bool = False) -> tuple[str, list]:
        """Save a value, or a vouch for the one shown. Returns what happened and
        the entry that shows: `report` when the value now shows, `vouch` when it
        backed the one shown, `pending` when it is a change that waits for a
        second visitor, and `same` when this visit had already backed it.
        `counted`: the message it came in has already counted towards the limits."""
        now = self._clock()
        with self._lock:
            entry = self._shown.get(key)
            same = entry is not None and entry[0] == value
            if vouch and not same:
                raise Rejected(self.CHANGED)
            if entry is not None and self._backed.get((visit, key)) == value:
                return ("same" if same else "pending"), list(entry)
        if not counted:
            self.limits.spend(visit)
        # A change to what shows needs someone else to have reported it too.
        others = 0
        if not same and entry is not None:
            others = len([v for v in self._waiting(key, value) if v != visit])
        kind = "vouch" if same else "report" if entry is None or others else "pending"
        self._add([self._row(key, value, kind, visit, now)])
        with self._lock:
            entry = self._shown.get(key)
            if kind == "vouch" and entry is not None and entry[0] == value:
                entry[1] += 1
                entry[2] = int(now)
            elif kind != "pending" or entry is None:
                entry = self._shown[key] = [value, others, int(now)]
            self._backed[(visit, key)] = value
            return kind, list(entry)

    def _vouch(self, seen: dict, visit: str) -> dict:
        """Vouch for every value in `seen` that still shows and that this visit
        has not backed yet. Returns the entry that shows for each of its keys."""
        now = self._clock()
        with self._lock:
            keys = [
                key
                for key, value in seen.items()
                if key in self._shown and self._shown[key][0] == value and self._backed.get((visit, key)) != value
            ]
        if keys:
            self._add([self._row(key, seen[key], "vouch", visit, now) for key in keys])
        with self._lock:
            for key in keys:
                entry = self._shown.get(key)
                if entry is not None and entry[0] == seen[key]:
                    entry[1] += 1
                    entry[2] = int(now)
                self._backed[(visit, key)] = seen[key]
            return {key: (list(self._shown[key]) if key in self._shown else None) for key in seen}

    def forget(self, visit: str) -> None:
        """Drop what is kept per visit once it has ended."""
        self.limits.forget(visit)
        with self._lock:
            for key in [k for k in self._backed if k[0] == visit]:
                del self._backed[key]


class PriceBook(_Book):
    """Keys are (venue, item) and values are cents."""

    CHANGED = "That price has just changed"

    def _read(self) -> dict:
        return {
            (r["venue_id"], r["item"]): [int(r["cents"]), int(r["vouches"]), storage.epoch(r["confirmed_at"])]
            for r in self._store.current_prices()
        }

    def _waiting(self, key, value) -> list[str]:
        return self._store.waiting(key[0], key[1], value)

    def _row(self, key, value, kind: str, visit: str, now: float) -> dict:
        return {"venue_id": key[0], "item": key[1], "cents": value, "kind": kind, "visit": visit, "created_at": storage.now_iso(now)}

    def _add(self, rows: list[dict]) -> None:
        if len(rows) == 1:
            self._store.add_report(rows[0])
        else:
            self._store.add_reports(rows)

    def _check(self, venue, item, cents) -> None:
        if not isinstance(venue, str) or not isinstance(item, str) or venue not in self._venues or item not in PRICED:
            raise Rejected("That terrace is not on the list")
        low, high = PRICED[item]
        if isinstance(cents, bool) or not isinstance(cents, int) or not low <= cents <= high:
            raise Rejected(f"Enter a price between {_euros(low)} and {_euros(high)} euros")

    def snapshot(self) -> dict[str, dict[str, list[int]]]:
        """{venue: {item: [cents, vouches, confirmed (seconds since 1970)]}}."""
        self._refresh()
        out: dict[str, dict[str, list[int]]] = {}
        with self._lock:
            for (venue, item), entry in self._shown.items():
                out.setdefault(venue, {})[item] = list(entry)
        return out

    def current(self, venue: str, item: str) -> list[int] | None:
        return self._current((venue, item))

    def submit(self, venue, item, cents, visit: str, vouch: bool = False, counted: bool = False) -> tuple[str, list[int]]:
        """Save a price, or a vouch for the price shown (see `_Book._submit`)."""
        self._check(venue, item, cents)
        return self._submit((venue, item), cents, visit, vouch, counted)

    def vouch_all(self, venue, seen: dict, visit: str) -> dict[str, list[int] | None]:
        """Vouch for the prices a visitor saw at a venue, {item: cents}, where they still show."""
        for item, cents in seen.items():
            self._check(venue, item, cents)
        return {key[1]: entry for key, entry in self._vouch({(venue, item): cents for item, cents in seen.items()}, visit).items()}


class HappyHourBook(_Book):
    """Keys are venues and values are (days, start, end): the weekdays as bits
    with Monday the lowest, and minutes from midnight. No days at all says the
    venue has no happy hour. Entries are handed out flat:
    [days, start, end, vouches, confirmed]."""

    CHANGED = "The happy hour has just changed"

    def _read(self) -> dict:
        return {
            r["venue_id"]: [(int(r["days"]), int(r["start_min"]), int(r["end_min"])), int(r["vouches"]), storage.epoch(r["confirmed_at"])]
            for r in self._store.current_happy_hours()
        }

    def _waiting(self, key, value) -> list[str]:
        return self._store.waiting_happy_hours(key, *value)

    def _row(self, key, value, kind: str, visit: str, now: float) -> dict:
        days, start, end = value
        return {"venue_id": key, "days": days, "start_min": start, "end_min": end, "kind": kind, "visit": visit, "created_at": storage.now_iso(now)}

    def _add(self, rows: list[dict]) -> None:
        self._store.add_happy_hours(rows)

    def _check(self, venue, hours) -> tuple[int, int, int]:
        if not isinstance(venue, str) or venue not in self._venues:
            raise Rejected("That terrace is not on the list")
        whole = isinstance(hours, (list, tuple)) and len(hours) == 3 and all(isinstance(v, int) and not isinstance(v, bool) for v in hours)
        if not whole or not 0 <= hours[0] <= ALL_DAYS:
            raise Rejected("Pick the days and the hours")
        days, start, end = hours
        if days == 0:
            return (0, 0, 0)
        if not 0 <= start < end <= DAY_MIN or start % STEP_MIN or end % STEP_MIN:
            raise Rejected("Pick the days and the hours")
        return (days, start, end)

    @staticmethod
    def _flat(entry: list | None) -> list[int] | None:
        return [*entry[0], entry[1], entry[2]] if entry else None

    def snapshot(self) -> dict[str, list[int]]:
        """{venue: [days, start, end, vouches, confirmed (seconds since 1970)]}."""
        self._refresh()
        with self._lock:
            return {venue: self._flat(entry) for venue, entry in self._shown.items()}

    def current(self, venue: str) -> list[int] | None:
        return self._flat(self._current(venue))

    def submit(self, venue, hours, visit: str, vouch: bool = False, counted: bool = False) -> tuple[str, list[int]]:
        """Save a venue's happy hour, or a vouch for the one shown (see `_Book._submit`)."""
        kind, entry = self._submit(venue, self._check(venue, hours), visit, vouch, counted)
        return kind, self._flat(entry)

    def vouch(self, venue, hours, visit: str) -> list[int] | None:
        """Vouch for the happy hour a visitor saw, if it still shows."""
        return self._flat(self._vouch({venue: self._check(venue, hours)}, visit)[venue])


def take(book: PriceBook, hours: HappyHourBook, sent, visit: str) -> tuple[dict, list[tuple[str, dict]]]:
    """One message from a venue's price card: {venue, prices: {item: cents},
    happy: [days, start, end], vouch}. With `vouch` it backs what the visitor
    saw, in one go. Otherwise each price and the happy hour is a report.

    Returns the reply for the page and what to add to the usage log. The reply:
    `prices` and `happy` are the entries that now show, `waiting` and
    `happy_waiting` say which of the visitor's changes need a second visitor,
    and `errors` ({item, `happy`, or `all` for the whole message: text})
    which were not saved and why."""
    sent = sent if isinstance(sent, dict) else {}
    venue, prices, happy = sent.get("venue"), sent.get("prices"), sent.get("happy")
    prices = prices if isinstance(prices, dict) else {}
    reply: dict = {"venue": venue, "prices": {}, "waiting": {}, "errors": {}}
    logs: list[tuple[str, dict]] = []
    if len(prices) > len(PRICED):
        reply["errors"]["all"] = "That terrace is not on the list"
        return reply, logs
    if not prices and happy is None:
        return reply, logs
    try:
        book.limits.spend(visit)  # the whole card counts once, however many prices are on it
        if sent.get("vouch"):
            reply["prices"] = book.vouch_all(venue, prices, visit)
            if happy is not None:
                reply["happy"] = hours.vouch(venue, happy, visit)
            logs.append(("check", {"venue": venue, "prices": len(prices), "happy": happy is not None}))
            return reply, logs
    except Rejected as error:
        reply["errors"]["all"] = str(error)
        logs.append(("price_rejected", {"reason": str(error)}))
        return reply, logs
    for item, cents in prices.items():
        try:
            kind, entry = book.submit(venue, item, cents, visit, counted=True)
        except Rejected as error:
            reply["errors"][item] = str(error)
            if isinstance(venue, str) and isinstance(item, str):
                reply["prices"][item] = book.current(venue, item)
            logs.append(("price_rejected", {"reason": str(error)}))
            continue
        reply["prices"][item] = entry
        if kind == "pending":
            reply["waiting"][item] = cents
        if kind != "same":
            logs.append(("price", {"venue": venue, "item": item, "cents": cents, "kind": kind}))
    if happy is not None:
        try:
            kind, entry = hours.submit(venue, happy, visit, counted=True)
        except Rejected as error:
            reply["errors"]["happy"] = str(error)
            if isinstance(venue, str):
                reply["happy"] = hours.current(venue)
            logs.append(("price_rejected", {"reason": str(error)}))
        else:
            reply["happy"] = entry
            reply["happy_waiting"] = kind == "pending"
            if kind != "same":
                logs.append(("happy_hour", {"venue": venue, "none": happy[0] == 0, "kind": kind}))
    return reply, logs


def report_closed(store, venues: set[str], limits: Limits, venue, closed, visit: str, now: float) -> None:
    """A visitor says a venue has closed for good, or takes that back. It is
    kept for whoever looks after the venue list and changes nothing by itself."""
    if not isinstance(venue, str) or venue not in venues or not isinstance(closed, bool):
        raise Rejected("That terrace is not on the list")
    limits.spend(visit)
    store.add_closure({"venue_id": venue, "closed": closed, "visit": visit, "created_at": storage.now_iso(now)})


def suggest_drink(store, venues: set[str], limits: Limits, venue, name, visit: str, now: float, cents=None) -> None:
    """A visitor names a drink a card does not list, and may say what it costs
    at the venue. It is kept for whoever looks after the list of drinks and
    never shows on the page. Once the drink is on the list, the price can go
    in as that visit's report (see CLAUDE.md)."""
    if not isinstance(venue, str) or venue not in venues:
        raise Rejected("That terrace is not on the list")
    # Half of a character that takes two in JavaScript cannot be stored, so it goes.
    name = "".join(c for c in name if not "\ud800" <= c <= "\udfff") if isinstance(name, str) else ""
    name = " ".join(name.split())
    if not name or len(name) > MAX_DRINK_NAME:
        raise Rejected("Name the drink")
    low, high = SUGGEST_CENTS
    if cents is not None and (isinstance(cents, bool) or not isinstance(cents, int) or not low <= cents <= high):
        raise Rejected(f"Enter a price between {_euros(low)} and {_euros(high)} euros")
    limits.spend(visit)
    store.add_suggestion({"venue_id": venue, "name": name, "cents": cents, "visit": visit, "created_at": storage.now_iso(now)})


def forget_suggestions(store, now: float) -> None:
    """Delete the suggested drinks nobody has dealt with in SUGGEST_KEEP_DAYS."""
    store.forget_suggestions(storage.now_iso(now - SUGGEST_KEEP_DAYS * 86400))
