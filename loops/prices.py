"""Prices a loop follows: one ``prices`` record is one read of one source, with every item it
listed. Kept for good, shown on the loop's Prices page and in the phone app in the same words.

Titles, details and links come from outside pages: they are stored as text, and a link only when
it is ``https``."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import statistics
from typing import Any
from zoneinfo import ZoneInfo

from fieldkit import chart, pages
from fieldkit.db import DB

from .status import FORMAT, moment, stamp

TITLE = "Prices"
GONE_TITLE = "No longer listed"
EMPTY = ("No prices yet", "Prices appear here once a read of them is stored.")
TREND_EMPTY = "The chart starts with the second day of prices."
MAX_ITEMS = 2000
TEXT_MAX = 300
URL_MAX = 2000
PRICE_MAX = 1e9


def _price(raw: Any) -> float | None:
    """A price to the penny, or None for anything that is not one (a huge number, NaN, 0)."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not 0 < raw < PRICE_MAX:
        return None
    return round(float(raw), 2) or None


def _link(raw: Any) -> str:
    """An address the page will draw as a link, or ""."""
    if not (isinstance(raw, str) and raw.startswith("https://") and len(raw) <= URL_MAX):
        return ""
    try:
        return raw if pages.href(raw) else ""
    except ValueError:
        return ""


def _amount(value: float, money: str) -> str:
    """Whole, or with its pence when it has some, however large it is."""
    return chart.amount(value, money, 1.0 if value.is_integer() else 0.01)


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
    """Keep one read, or none of it: a record that cannot be stored must not stop the others."""
    c.execute("SAVEPOINT prices")
    try:
        return _store(c, loop, rec)
    except (ValueError, OverflowError, RecursionError):
        c.execute("ROLLBACK TO prices")
        return False
    finally:
        c.execute("RELEASE prices")


def _store(c: sqlite3.Connection, loop: str, rec: dict) -> bool:
    """Keep one read. False, and nothing stored, when it is not in the agreed shape. The same
    read again changes nothing, and reads may arrive in any order. A whole read with no items is
    kept: it says everything has gone."""
    at, source, raw = stamp(rec.get("read_at")), _text(rec.get("source")), _decoded(rec, "items")
    complete, money = _decoded(rec, "complete"), _text(rec.get("money"))[:3]
    soon = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)
    if not isinstance(complete, bool) or not "2000" < at < soon.strftime(FORMAT):
        return False
    if not (at and source and isinstance(raw, list) and len(raw) <= MAX_ITEMS):
        return False
    if not money.strip() or not (raw or complete):
        return False
    # One currency a loop: prices in two could not share a chart or a comparison.
    if c.execute(
        "SELECT 1 FROM price_reads WHERE loop = ? AND money != ?", (loop, money)
    ).fetchone():
        return False
    items = []
    for i in raw:
        if not isinstance(i, dict):
            return False
        price, url, title = _price(i.get("price")), _link(i.get("url")), _text(i.get("title"))
        if not (price and title and url):
            return False
        items.append((url, title, _text(i.get("detail")), price))
    added = c.execute(
        "INSERT INTO price_reads (loop, source, at, complete, money, mark, mark_label)"
        " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (
            loop,
            source,
            at,
            complete,
            money,
            _price(_decoded(rec, "mark")),
            _text(rec.get("mark_label")),
        ),
    ).rowcount
    if not added:
        return True
    for url, title, detail, price in items:
        c.execute(
            "INSERT INTO price_items (loop, url, source, title, detail, seen) VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(loop, source, url) DO UPDATE SET title = excluded.title,"
            " detail = excluded.detail, seen = excluded.seen WHERE excluded.seen > price_items.seen",
            (loop, url, source, title, detail, at),
        )
        c.execute(
            "INSERT INTO price_points (loop, source, url, at, price) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT DO NOTHING",
            (loop, source, url, at, price),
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
        badge = (f"{word} {_amount(abs(round(change, 2)), money)}", tone)
    start, end = day(points[0]["at"]), day(points[-1]["at"])
    seen = f"First seen {start}"
    if not row["listed"]:
        seen = f"Seen {start} to {end}" if start != end else f"Seen {start}"
    elif points[0]["at"] == first_read:  # it may have been listed long before
        seen = f"First seen {start} or earlier"
    return {
        "url": row["url"],
        "title": row["title"],
        "detail": row["detail"] or None,
        "source": row["source"],
        "price": now,
        "price_text": _amount(now, money),
        "badge_label": badge[0] if badge else None,
        "tone": badge[1] if badge else "plain",
        "seen_text": seen,
        "seen_at": points[0]["at"],
        "history_text": (
            ", ".join(f"{_amount(p['price'], money)} on {day(p['at'])}" for p in moves)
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
        label, value = drawn["refs"][0]["label"], _amount(mark, money)
        out["refs"] = [{"label": label, "value": mark, "value_label": value}]
    return out


# In the primary key's own order, so SQLite does not sort a loop's whole history to open the page.
# Each item's prices are together and oldest first, which is all the view needs.
POINTS = "SELECT * FROM price_points WHERE loop = ? ORDER BY source, url, at"


def _stored(c: sqlite3.Connection, loop: str) -> tuple[list[Any], list[Any], list[Any]]:
    """A loop's reads, oldest first, its items, and every price, each item's oldest first."""
    return (
        c.execute(
            "SELECT * FROM price_reads WHERE loop = ? ORDER BY at, source", (loop,)
        ).fetchall(),
        # Gone is for a whole read to say: a part read may have stepped over the item.
        c.execute(
            "SELECT i.*, NOT EXISTS (SELECT 1 FROM price_reads r WHERE r.loop = i.loop"
            " AND r.source = i.source AND r.complete AND r.at > i.seen) AS listed"
            " FROM price_items i WHERE i.loop = ?",
            (loop,),
        ).fetchall(),
        c.execute(POINTS, (loop,)).fetchall(),
    )


def view(db: DB, loop: str, tz: str) -> dict[str, Any]:
    """The Prices page: what is listed now, cheapest first, then what has gone, newest first.

    shortcut: reads every stored price of the loop, about 20,000 a season; add a table of the
    changes alone if a loop ever follows thousands of items."""
    zone = ZoneInfo(tz)

    with db.tx() as c:
        c.execute("BEGIN")  # one snapshot: a read stored in between would not fit the rest
        reads, rows, points = _stored(c, loop)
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
    year = _local(reads[-1]["at"], zone).year

    def day(at: str) -> str:
        d = _local(at, zone)
        return f"{d.day} {d:%b}" if d.year == year else f"{d.day} {d:%b %Y}"

    newest = {r["source"]: r for r in reads}
    oldest = {r["source"]: r["at"] for r in reversed(reads)}
    by_item: dict[tuple[str, str], list[Any]] = {}
    for p in points:
        by_item.setdefault((p["source"], p["url"]), []).append(p)
    made = []
    for r in rows:
        source = r["source"]
        prices = by_item[source, r["url"]]
        made.append((r, _item(r, prices, newest[source], oldest[source], day)))
    out["items"] = sorted((i for r, i in made if r["listed"]), key=lambda i: (i["price"], i["url"]))
    gone = sorted((x for x in made if not x[0]["listed"]), key=lambda x: x[0]["seen"], reverse=True)
    out["gone"] = [i for _, i in gone]

    last = reads[-1]
    mark, money = last["mark"], last["money"]
    words = [f"{pages.count(len(out['items']), 'item', sep=True)} listed"]
    refs = []
    if mark:
        label = f"{last['mark_label'] or 'Your price'}, {_amount(mark, money)}"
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
