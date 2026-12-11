"""Prices that visitors report for a venue, and the rules for accepting them.

Anyone may report a price or vouch for the one shown. The first price for a
venue's drink shows at once. A different price after that waits until a second
visitor reports the same one, and then replaces the price shown.
The book keeps the current prices in memory and reads them again from the
store once they are a minute old, so several server processes stay in step.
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

# Lowest and highest price accepted, in cents.
ITEMS = {
    "beer": (200, 2000),
    "long_drink": (200, 2000),
    "cider": (200, 2000),
    "wine": (300, 2500),
    "coffee": (100, 1000),
}
MAX_PER_VISIT = 20
MAX_PER_WINDOW = 60  # from all visitors together
WINDOW_S = 600
MAX_AGE_S = 60


class Rejected(ValueError):
    """A price that was not saved; the message is shown to the visitor."""


class PriceBook:
    def __init__(self, store, venues: set[str], clock=time.time):
        self._store = store
        self._venues = venues
        self._clock = clock
        self._lock = threading.Lock()
        self._prices: dict[tuple[str, str], list[int]] = {}  # (venue, item): [cents, vouches, confirmed]
        self._loaded: float | None = None
        self._backed: dict[tuple[str, str, str], int] = {}  # (visit, venue, item): the price it reported or vouched for
        self._per_visit: dict[str, int] = {}
        self._recent: deque[float] = deque()

    def snapshot(self) -> dict[str, dict[str, list[int]]]:
        """{venue: {item: [cents, vouches, confirmed (seconds since 1970)]}}."""
        if self._loaded is None or self._clock() - self._loaded > MAX_AGE_S:
            rows = self._store.current_prices()
            with self._lock:
                self._prices = {
                    (r["venue_id"], r["item"]): [int(r["cents"]), int(r["vouches"]), storage.epoch(r["confirmed_at"])]
                    for r in rows
                }
                self._loaded = self._clock()
        out: dict[str, dict[str, list[int]]] = {}
        with self._lock:
            for (venue, item), entry in self._prices.items():
                out.setdefault(venue, {})[item] = list(entry)
        return out

    def current(self, venue: str, item: str) -> list[int] | None:
        with self._lock:
            entry = self._prices.get((venue, item))
            return list(entry) if entry else None

    def submit(self, venue, item, cents, visit: str, vouch: bool = False) -> tuple[str, list[int]]:
        """Save a price, or a vouch for the price shown. Returns what happened
        and the entry that shows for the venue's item: `report` when the price
        now shows, `vouch` when it backed the one shown, `pending` when it is a
        change that waits for a second visitor, and `same` when this visit had
        already backed the price shown."""
        if not isinstance(venue, str) or not isinstance(item, str) or venue not in self._venues or item not in ITEMS:
            raise Rejected("That terrace is not on the list")
        low, high = ITEMS[item]
        if isinstance(cents, bool) or not isinstance(cents, int) or not low <= cents <= high:
            raise Rejected(f"Enter a price between {low // 100} and {high // 100} euros")
        now = self._clock()
        with self._lock:
            entry = self._prices.get((venue, item))
            same = entry is not None and entry[0] == cents
            if vouch and not same:
                raise Rejected("That price has just changed")
            if entry is not None and self._backed.get((visit, venue, item)) == cents:
                return ("same" if same else "pending"), list(entry)
            while self._recent and now - self._recent[0] > WINDOW_S:
                self._recent.popleft()
            if self._per_visit.get(visit, 0) >= MAX_PER_VISIT or len(self._recent) >= MAX_PER_WINDOW:
                raise Rejected("Too many prices at once, try again later")
            self._per_visit[visit] = self._per_visit.get(visit, 0) + 1
            self._recent.append(now)
        # A change to the price shown needs someone else to have reported it too.
        others = 0
        if not same and entry is not None:
            others = len([v for v in self._store.waiting(venue, item, cents) if v != visit])
        kind = "vouch" if same else "report" if entry is None or others else "pending"
        self._store.add_report(
            {"venue_id": venue, "item": item, "cents": cents, "kind": kind, "visit": visit, "created_at": storage.now_iso(now)}
        )
        with self._lock:
            entry = self._prices.get((venue, item))
            if kind == "vouch" and entry is not None and entry[0] == cents:
                entry[1] += 1
                entry[2] = int(now)
            elif kind != "pending" or entry is None:
                entry = self._prices[(venue, item)] = [cents, others, int(now)]
            self._backed[(visit, venue, item)] = cents
            return kind, list(entry)

    def forget(self, visit: str) -> None:
        """Drop what is kept per visit once it has ended."""
        with self._lock:
            self._per_visit.pop(visit, None)
            for key in [k for k in self._backed if k[0] == visit]:
                del self._backed[key]
