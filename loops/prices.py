"""Prices a loop follows: one ``prices`` record is one read of one source, with every item it
listed. Kept for good, shown on the loop's Prices page and in the phone app in the same words.

Titles, details and links come from outside pages: they are stored as text, and a link only when
it is ``https``."""

from __future__ import annotations

import datetime as dt
import json
import math
import sqlite3
import statistics
from typing import Any
from zoneinfo import ZoneInfo

from fieldkit import chart, pages
from fieldkit.db import DB

from .status import moment, stamp

TITLE = "Prices"
GONE_TITLE = "No longer listed"
EMPTY = ("No prices yet", "Prices appear here once a read of them is stored.")
TREND_EMPTY = "The chart starts with the second day of prices."
MAX_ITEMS = 2000
TEXT_MAX = 300


def _price(raw: Any) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw) if math.isfinite(raw) and raw > 0 else None


def _text(raw: Any) -> str:
    return raw[:TEXT_MAX] if isinstance(raw, str) else ""


def _decoded(rec: dict, name: str) -> Any:
    """A field the log store may hand back as JSON text."""
    raw = rec.get(name)
    try:
        return json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return None


def store(c: sqlite3.Connection, loop: str, rec: dict) -> bool:
    """Keep one read. False, and nothing stored, when it is not in the agreed shape. The same
    read again changes nothing, and reads may arrive in any order."""
    at, source, raw = stamp(rec.get("read_at")), _text(rec.get("source")), _decoded(rec, "items")
    if not (at and source and isinstance(raw, list) and 0 < len(raw) <= MAX_ITEMS):
        return False
    items = []
    for i in raw:
        if not isinstance(i, dict):
            return False
        price, url, title = _price(i.get("price")), i.get("url"), _text(i.get("title"))
        if not (price and title and isinstance(url, str) and url.startswith("https://")):
            return False
        items.append((url[:1000], title, _text(i.get("detail")), price))
    c.execute(
        "INSERT INTO price_reads (loop, source, at, complete, money, mark, mark_label)"
        " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (
            loop,
            source,
            at,
            _decoded(rec, "complete") is True,
            _text(rec.get("money"))[:3],
            _price(_decoded(rec, "mark")),
            _text(rec.get("mark_label")),
        ),
    )
    for url, title, detail, price in items:
        c.execute(
            "INSERT INTO price_items (loop, url, source, title, detail, seen) VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(loop, url) DO UPDATE SET source = excluded.source, title = excluded.title,"
            " detail = excluded.detail, seen = excluded.seen WHERE excluded.seen > price_items.seen",
            (loop, url, source, title, detail, at),
        )
        c.execute(
            "INSERT INTO price_points (loop, url, at, price) VALUES (?, ?, ?, ?)"
            " ON CONFLICT DO NOTHING",
            (loop, url, at, price),
        )
    return True


def link(db: DB, loop: str) -> dict[str, str] | None:
    """What opens a loop's prices from its own page; None for a loop that follows none."""
    n = db.one("SELECT COUNT(*) n FROM price_items WHERE loop = ?", loop)["n"]
    if not n:
        return None
    return {
        "label": TITLE,
        "path": f"/loops/{loop}/prices",
        "count_text": pages.count(n, "item", sep=True),
    }


def _local(at: str, zone: ZoneInfo) -> dt.datetime:
    found = moment(at)
    if found is None:  # every stored time came through ``stamp``
        raise ValueError(f"not a stored time: {at}")
    return found.astimezone(zone)


def _item(row: Any, points: list[Any], read: Any, first_read: str, day: Any) -> dict[str, Any]:
    """One item in words. ``points`` is its price at each read, oldest first."""
    money = read["money"]
    moves = [p for i, p in enumerate(points) if i == 0 or p["price"] != points[i - 1]["price"]]
    now, change = points[-1]["price"], points[-1]["price"] - points[0]["price"]
    badge = None
    if points[0]["at"] == read["at"] and read["at"] != first_read:
        badge = ("New", "ok")
    elif change:
        word, tone = ("Down", "ok") if change < 0 else ("Up", "warn")
        badge = (f"{word} {chart.amount(abs(change), money)}", tone)
    start, end = day(points[0]["at"]), day(points[-1]["at"])
    seen = f"First seen {start}"
    if not row["listed"]:
        seen = f"Listed {start} to {end}" if start != end else f"Listed {start}"
    elif points[0]["at"] == first_read:  # it may have been listed long before
        seen = f"Listed since {start} or earlier"
    return {
        "url": row["url"],
        "title": row["title"],
        "detail": row["detail"] or None,
        "source": row["source"],
        "price": now,
        "price_text": chart.amount(now, money),
        "badge_label": badge[0] if badge else None,
        "tone": badge[1] if badge else "plain",
        "seen_text": seen,
        "history_text": (
            ", ".join(f"{chart.amount(p['price'], money)} on {day(p['at'])}" for p in moves)
            if len(moves) > 1
            else None
        ),
    }


def _daily(reads: list[Any], points: list[Any], zone: ZoneInfo) -> list[tuple[str, float, float]]:
    """(day, cheapest, median) from each source's last whole read of each day. A part read is
    left out: the cheapest item may be the one it missed."""
    last = {}
    for r in reads:
        if r["complete"]:
            last[_local(r["at"], zone).date().isoformat(), r["source"]] = r["at"]
    days: dict[str, list[float]] = {}
    day_of = {(at, source): day for (day, source), at in last.items()}
    for p in points:
        if day := day_of.get((p["at"], p["source"])):
            days.setdefault(day, []).append(p["price"])
    return [(d, min(v), statistics.median(v)) for d, v in sorted(days.items())]


def _panel(daily: list[tuple[str, float, float]], drawn: dict, read: Any) -> dict[str, Any]:
    """The chart as the phone draws it, with the page's own words."""
    money, mark = read["money"], read["mark"]
    out: dict[str, Any] = {
        "title": "Cheapest each day",
        "sentence": "",
        "tone": "plain",
        "empty_text": None if drawn["points"] else TREND_EMPTY,
        "points": [],
        "line": None,
        "ticks": [],
        "refs": [],
    }
    if not drawn["points"]:
        return out
    cheapest, middle = drawn["series"]
    out["points"] = [
        {"at": d, "value": low, "label": dot["title"]}
        for (d, low, _), dot in zip(daily, cheapest["dots"])
    ]
    out["line"] = {
        "label": middle["name"],
        "points": [{"at": d, "value": mid} for d, _, mid in daily],
    }
    values = [v for _, low, mid in daily for v in (low, mid)] + ([mark] if mark else [])
    ticks = chart.value_ticks(min(values), max(values))  # as chart.line placed its axis
    out["ticks"] = [{"value": v, "label": y["label"]} for v, y in zip(ticks, drawn["y"])]
    if mark:
        label, value = drawn["refs"][0]["label"], chart.amount(mark, money)
        out["refs"] = [{"label": label, "value": mark, "value_label": value}]
    return out


def view(db: DB, loop: str, tz: str) -> dict[str, Any]:
    """The Prices page: what is listed now, cheapest first, then what has gone, newest first.

    shortcut: reads every stored price of the loop, about 20,000 a season; add a table of the
    changes alone if a loop ever follows thousands of items."""
    zone = ZoneInfo(tz)

    def day(at: str) -> str:
        d = _local(at, zone)
        return f"{d.day} {d:%b}"

    reads = db.all("SELECT * FROM price_reads WHERE loop = ? ORDER BY at", loop)
    out: dict[str, Any] = {
        "title": TITLE,
        "summary": None,
        "items": [],
        "gone_title": GONE_TITLE,
        "gone": [],
        "empty_title": EMPTY[0],
        "empty_text": EMPTY[1],
        "chart": None,
        "trend": None,
    }
    if not reads:
        return out
    newest = {r["source"]: r for r in reads}
    oldest = {r["source"]: r["at"] for r in reversed(reads)}
    # Gone is for a whole read to say: a part read may have stepped over the item.
    rows = db.all(
        "SELECT i.*, NOT EXISTS (SELECT 1 FROM price_reads r WHERE r.loop = i.loop"
        " AND r.source = i.source AND r.complete AND r.at > i.seen) AS listed"
        " FROM price_items i WHERE i.loop = ?",
        loop,
    )
    points = db.all(
        "SELECT p.*, i.source FROM price_points p JOIN price_items i USING (loop, url)"
        " WHERE p.loop = ? ORDER BY p.at",
        loop,
    )
    by_url: dict[str, list[Any]] = {}
    for p in points:
        by_url.setdefault(p["url"], []).append(p)
    made = [
        (r, _item(r, by_url[r["url"]], newest[r["source"]], oldest[r["source"]], day)) for r in rows
    ]
    out["items"] = sorted((i for r, i in made if r["listed"]), key=lambda i: (i["price"], i["url"]))
    gone = sorted((x for x in made if not x[0]["listed"]), key=lambda x: x[0]["seen"], reverse=True)
    out["gone"] = [i for _, i in gone]

    last = reads[-1]
    mark, money = last["mark"], last["money"]
    words = [f"{pages.count(len(out['items']), 'item', sep=True)} listed"]
    refs = []
    if mark:
        label = f"{last['mark_label'] or 'Your price'}, {chart.amount(mark, money)}"
        refs = [(mark, label)]
        under = sum(i["price"] < mark for i in out["items"])
        words.append(f"{under} below {label[0].lower()}{label[1:]}")
    out["summary"] = f"{'; '.join(words)}. Last read {pages.local(last['at'], tz)}."
    daily = _daily(reads, points, zone)
    series = [
        {"name": "Cheapest", "points": [(d, low) for d, low, _ in daily], "draw": "both"},
        {"name": "Middle price", "points": [(d, mid) for d, _, mid in daily], "draw": "line"},
    ]
    out["chart"] = chart.line(series if len(daily) > 1 else [], money=money, refs=refs)
    out["trend"] = _panel(daily, out["chart"], last)
    return out
