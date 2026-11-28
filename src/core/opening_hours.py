"""Read OpenStreetMap `opening_hours` strings into one opening span per weekday.

The app holds exactly one (open, close) span per weekday, so this is a lossy,
deliberately conservative reading of the OSM syntax: it handles the subset that
occurs in Helsinki venue data and returns "unknown" for anything it cannot
represent faithfully. Unknown hours are harmless downstream (the venue is shown
without hours); invented hours are not (a terrace shown closed when it is open).

`parse_opening_hours` returns a `ParsedHours` with:
  - `hours`: {weekday 0=Mon..6=Sun: (open_min, close_min) or None (closed)},
    or None when the string has no sound year-round reading;
  - `notes`: every approximation made, for review.

A schedule open round the clock (`24/7`, `Mo-Su 00:00-24:00`) is unknown too:
for a bar, restaurant or cafe the tag is far likelier a mapper's placeholder
than hours anyone keeps, and it would top the app's open-and-sunny ranking.

Minutes count from midnight. A close past midnight is written as the small
number (02:00 is 120, matching `data/terraces.geojson`), a close at midnight as
1440, and an open-ended close (`16:00+`) as None.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

WEEKDAYS = ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")
JSON_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
DAY_MINUTES = 24 * 60

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
# A rule starting with any of these only applies to part of the year.
_SCOPED_RULE = re.compile(
    r"^(?:(?:%s)\b|week\b|\d{4}\b|easter\b|SH\b)" % "|".join(_MONTHS), re.IGNORECASE
)
_DAY = r"(?:Mo|Tu|We|Th|Fr|Sa|Su|PH)"
_DAY_SELECTOR = re.compile(rf"^({_DAY}(?:\s*-\s*{_DAY})?(?:\s*,\s*{_DAY}(?:\s*-\s*{_DAY})?)*)(?![A-Za-z\[])\s*:?\s*")
_TIME = r"(\d{1,2}):(\d{2})"
_SPAN = re.compile(rf"^{_TIME}(?:\s*-\s*{_TIME})?(\+)?$")
# Comments that mean the day is not open to walk-in guests.
_RESERVATION_COMMENT = re.compile(r"reserv|appointment|request|varau|tilau|sopimu", re.IGNORECASE)
# `,` separates time spans (`11:00-14:00,17:00-23:00`) and weekdays (`Fr,Sa`)
# but also whole rules (`Mo-Th 16:00-23:00, Fr 16:00-24:00`). Only the last kind
# follows a time, `+`, `off` or a comment and precedes a letter.
_RULE_COMMA = re.compile(r'(?:(?<=\d)|(?<=\+)|(?<=off)|(?<=closed)|(?<="))\s*,\s*(?=[A-Za-z"])')


# The `reason` given for round-the-clock schedules, so callers can list them.
ROUND_THE_CLOCK = "open round the clock (24/7), not believable as a venue's hours"


class UnknownHours(ValueError):
    """The string (or one of its rules) has no faithful one-span-per-day reading."""


@dataclass
class ParsedHours:
    hours: dict[int, tuple[int, int | None] | None] | None
    notes: list[str] = field(default_factory=list)
    reason: str | None = None  # why hours is None

    @property
    def known(self) -> bool:
        return self.hours is not None


def _expand_days(selector: str) -> tuple[list[int], bool]:
    """'Mo,We-Fr' -> [0, 2, 3, 4]; ranges wrap (`Su-Tu`). Also reports whether PH was named."""
    days: list[int] = []
    has_ph = False
    for part in re.split(r"\s*,\s*", selector.strip()):
        bounds = [b.strip() for b in part.split("-")]
        if "PH" in bounds:
            if len(bounds) > 1:
                raise UnknownHours(f"public holiday inside a day range: {part!r}")
            has_ph = True
            continue
        start = WEEKDAYS.index(bounds[0])
        end = WEEKDAYS.index(bounds[-1])
        day = start
        while True:
            if day not in days:
                days.append(day)
            if day == end:
                break
            day = (day + 1) % 7
    return days, has_ph


def _parse_spans(text: str) -> list[tuple[int, int | None]]:
    """'11:00-14:00,17:00-23:00' -> [(660, 840), (1020, 1380)] with ends in
    extended minutes (02:00 after a 16:00 opening is 1560). None = open-ended."""
    spans = []
    for part in re.split(r"\s*,\s*", text.strip()):
        match = _SPAN.match(part)
        if not match:
            raise UnknownHours(f"cannot read time span {part!r}")
        oh, om, ch, cm, plus = match.groups()
        start = int(oh) * 60 + int(om)
        if int(om) >= 60 or start > DAY_MINUTES:
            raise UnknownHours(f"bad time {part!r}")
        if ch is None:
            if not plus:
                raise UnknownHours(f"time without an end {part!r}")
            spans.append((start, None))
            continue
        end = int(ch) * 60 + int(cm)
        if int(cm) >= 60 or end > 2 * DAY_MINUTES:
            raise UnknownHours(f"bad time {part!r}")
        if end <= start:
            # 16:00-02:00 runs past midnight; 00:00-00:00 is the whole day.
            end += DAY_MINUTES
        if end - start > DAY_MINUTES:
            raise UnknownHours(f"span longer than a day {part!r}")
        # `16:00-02:00+` is open-ended after the stated close.
        spans.append((start, None if plus else end))
    return spans


def _split_rules(text: str) -> list[tuple[str, bool]]:
    """Rules as (text, additional): `;` rules override, `,` rules add."""
    rules = []
    for chunk in text.split(";"):
        parts = _RULE_COMMA.split(chunk)
        for index, part in enumerate(parts):
            part = part.strip()
            if part:
                rules.append((part, index > 0))
    return rules


def _strip_comment(rule: str) -> tuple[str, str | None]:
    comments = re.findall(r'"([^"]*)"', rule)
    if rule.count('"') % 2:
        raise UnknownHours("unbalanced quote")
    if not comments:
        return rule, None
    return re.sub(r'\s*"[^"]*"\s*', " ", rule).strip(), " ".join(comments)


def parse_opening_hours(text: str | None) -> ParsedHours:
    if text is None or not str(text).strip():
        return ParsedHours(None, reason="no opening_hours")
    text = str(text).strip()
    try:
        return _parse(text)
    except UnknownHours as exc:
        return ParsedHours(None, reason=str(exc))


def _parse(text: str) -> ParsedHours:
    notes: list[str] = []
    if "||" in text:
        raise UnknownHours("fallback rules (||)")

    day_spans: dict[int, list[tuple[int, int | None]]] = {d: [] for d in range(7)}
    skipped_scoped = []
    used_rules = 0

    for rule, additional in _split_rules(text):
        if _SCOPED_RULE.match(rule):
            skipped_scoped.append(rule)
            continue
        body, comment = _strip_comment(rule)

        days = list(range(7))
        selector = _DAY_SELECTOR.match(body)
        if selector:
            days, has_ph = _expand_days(selector.group(1))
            body = body[selector.end():].strip()
            if has_ph:
                if not days:
                    notes.append(f"ignored public-holiday rule {rule!r}")
                    continue
                notes.append(f"ignored PH in {rule!r}")
        elif re.match(r"^[A-Z][a-z]", body) and body.split()[0].lower() not in ("off", "closed", "open"):
            raise UnknownHours(f"cannot read day selector in {rule!r}")

        body = re.sub(r"\s+open$", "", body).strip()
        if body in ("off", "closed"):
            spans: list[tuple[int, int | None]] = []
        elif body == "24/7":
            spans = [(0, DAY_MINUTES)]
        elif body == "":
            if comment and not selector:
                # A free-standing remark about the whole schedule.
                notes.append(f"ignored remark {rule!r}")
                continue
            if comment and _RESERVATION_COMMENT.search(comment):
                # Not open to walk-in guests, which is what the app shows.
                spans = []
                notes.append(f"read {rule!r} as closed (reservation only)")
            elif comment:
                raise UnknownHours(f"comment-only rule {rule!r}")
            else:
                raise UnknownHours(f"rule without times {rule!r}")
        elif body.endswith("unknown"):
            raise UnknownHours(f"rule marked unknown {rule!r}")
        else:
            spans = _parse_spans(body)
        if comment and body:
            notes.append(f"ignored comment {comment!r}")

        used_rules += 1
        for day in days:
            if additional:
                day_spans[day].extend(spans)
            else:
                day_spans[day] = list(spans)

    if skipped_scoped:
        if not used_rules:
            raise UnknownHours("only seasonal or dated rules: " + "; ".join(skipped_scoped))
        notes.append("ignored seasonal/dated rules: " + "; ".join(skipped_scoped))
    if not used_rules:
        raise UnknownHours("no year-round rule" + (f" ({'; '.join(notes)})" if notes else ""))

    _fold_after_midnight_tails(day_spans, notes)

    # Every open day covered for a full 24 hours (`24/7`, `Mo-Fr 00:00-24:00`,
    # `Mo-Su 10:00-10:00`). A single such day among ordinary ones is kept.
    open_days = [spans for spans in day_spans.values() if spans]
    if open_days and all(
        any(e is not None and e - s >= DAY_MINUTES for s, e in spans) for spans in open_days
    ):
        raise UnknownHours(ROUND_THE_CLOCK)

    hours: dict[int, tuple[int, int | None] | None] = {}
    joined = []
    for day in range(7):
        spans = day_spans[day]
        if not spans:
            hours[day] = None
            continue
        # One span per day: earliest opening to latest closing. Reading the
        # afternoon gap as open is a smaller error than reading the day as closed.
        opens = min(s for s, _ in spans)
        if any(e is None for _, e in spans):
            close = None
        else:
            close = max(e for _, e in spans)
        if len(spans) > 1:
            joined.append(WEEKDAYS[day])
        hours[day] = (opens, _encode_close(close))
    if joined:
        notes.append("joined split spans on " + ",".join(joined))
    return ParsedHours(hours, notes)


def _fold_after_midnight_tails(day_spans: dict[int, list], notes: list[str]) -> None:
    """`Th 00:00-02:00,11:00-24:00` writes Wednesday night's late close on
    Thursday. Joining that into Thursday's span would read as open all day, so
    move the tail onto the previous day when that day runs to midnight."""
    moved = []
    for day in range(7):
        tails = [s for s in day_spans[day] if s[0] == 0 and s[1] is not None and s[1] <= 12 * 60]
        if not tails:
            continue
        previous = day_spans[(day - 1) % 7]
        runs_to_midnight = [i for i, (s, e) in enumerate(previous) if e == DAY_MINUTES]
        for tail in tails:
            if runs_to_midnight:
                i = runs_to_midnight[0]
                previous[i] = (previous[i][0], DAY_MINUTES + tail[1])
                day_spans[day].remove(tail)
                moved.append(WEEKDAYS[day])
            elif len(day_spans[day]) > 1:
                day_spans[day].remove(tail)
                notes.append(f"dropped {WEEKDAYS[day]} early-morning span")
    if moved:
        notes.append("moved 00:00 tails onto the previous night on " + ",".join(moved))


def _encode_close(close: int | None) -> int | None:
    if close is None:
        return None
    if close > DAY_MINUTES:
        return close - DAY_MINUTES
    return close


def hours_to_json(hours: dict[int, tuple[int, int | None] | None] | None) -> str | None:
    """The `hours_json` string `src/app/data.py` reads, or None for unknown."""
    if hours is None:
        return None
    return json.dumps(
        {JSON_DAYS[d]: (None if hours[d] is None else list(hours[d])) for d in range(7)},
        separators=(",", ":"),
    )
