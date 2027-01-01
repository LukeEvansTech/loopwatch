"""The Reports page's figures, as the sections ``fieldkit.reports`` draws and the phone reads.

Every figure covers the same runs: those due this week and in the ``WEEKS`` whole weeks before
it, in loops that still run. A retired loop is left out of all of them, as it is of Needs
you. A run is named as the Runs page names it (``view.outcome``), and one still going is not
due yet. Nothing here knows what a run cost or when a request was dealt with."""

from __future__ import annotations

import collections
import dataclasses
import datetime as dt
import json
import sqlite3
import statistics
from typing import Any, cast
from zoneinfo import ZoneInfo

from fieldkit import pages
from fieldkit import reports as fk
from fieldkit.db import DB

from . import status, view

WEEKS = 12  # the whole weeks the page looks back, and the most a chart shows
LEAST = 10  # a share of fewer runs than this moves too far on one run
TOP = 10  # the bars of a section: the rest are said in its note, as a phone shows one a line
NO_WEEK = "No whole week of runs yet."
took = pages.duration


class _Read:
    """The page's one connection, as the ``DB`` that ``view.facts`` asks: which loops are
    retired is then judged at the same moment as every count."""

    def __init__(self, con: sqlite3.Connection):
        self.con = con

    def one(self, sql: str, *args: Any) -> Any:
        return self.con.execute(sql, args).fetchone()

    def get(self, key: str, default: Any) -> Any:
        row = self.one("SELECT value FROM kv WHERE key = ?", key)
        return json.loads(row["value"]) if row else default


@dataclasses.dataclass
class Tally:
    """What a loop's runs add up to. ``outcomes`` counts them by ``view.outcome``'s key; the
    rest count the runs with a finish record, whatever outcome it gave."""

    name: str = ""
    outcomes: collections.Counter[str] = dataclasses.field(default_factory=collections.Counter)
    going: int = 0  # started, no finish yet and still inside its allowance: not due yet
    finished: int = 0
    asked: int = 0
    seconds: int = 0
    timed: int = 0

    @property
    def due(self) -> int:
        return self.outcomes.total() - self.going

    @property
    def ok(self) -> int:
        return sum(self.outcomes[key] for key in status.SUCCESS)

    @property
    def changed(self) -> int:
        return self.outcomes["changed"]


def share(part: int, whole: int) -> str:
    """``part`` of ``whole`` as a whole percent. A few of many are not "0%", nor nearly all "100%"."""
    if not whole:
        return "none"
    percent = round(100 * part / whole)
    if part and not percent:
        return "under 1%"
    return "over 99%" if percent == 100 and part < whole else f"{percent}%"


def _tile(seconds: int) -> str:
    """A total for a tile, which has room for few words: whole hours once there are ten."""
    return f"{round(seconds / 3600):,} h" if seconds >= 36000 else took(seconds)


def _day(stamp: Any, zone: ZoneInfo) -> dt.date | None:
    at = pages.moment(stamp)
    return at.astimezone(zone).date() if at else None


def _monday(day: dt.date) -> dt.date:
    return day - dt.timedelta(days=day.weekday())


def _few(loops: list[Tally], rated: list[Tally], what: str) -> str:
    """The sentences of a note that say which loops a share shows and which it leaves out."""
    said = f" The {TOP} lowest of {len(rated)} loops are shown." if len(rated) > TOP else ""
    n = len(loops) - len(rated)
    if n:
        verb = "is" if n == 1 else "are"
        said += f" {pages.count(n, 'loop')} with fewer than {LEAST} {what} {verb} left out."
    return said


def figures(loops: list[Tally], covers: dt.date, retired: int) -> dict[str, Any]:
    both = Tally()
    for one in loops:
        both.outcomes.update(one.outcomes)
        both.going += one.going
        both.finished += one.finished
        both.asked += one.asked
        both.seconds += one.seconds
        both.timed += one.timed
    failed, missed = both.outcomes["failed"], both.outcomes["missed"]
    asked = f"{share(both.asked, both.finished)} of finished runs" if both.finished else ""
    items: list[tuple[Any, ...]] = [
        ("Runs due", both.due, pages.count(len(loops), "loop")),
        ("Succeeded", share(both.ok, both.due), f"{both.ok:,} of {both.due:,} due"),
        ("Changed something", share(both.changed, both.finished))
        + (f"{both.changed:,} of {both.finished:,} finished",),
        ("Needed you", both.asked, asked),
        ("Failed or missed", failed + missed, f"{failed:,} failed, {missed:,} missed"),
        ("Agent time", _tile(both.seconds), f"{pages.count(both.timed, 'run', sep=True)} timed"),
    ]
    note = f"Runs due since {pages.day(covers)}, in loops that still run: this week and at most"
    note += f" {WEEKS} whole weeks before it."
    if retired:
        verb = "is" if retired == 1 else "are"
        note += f" {pages.count(retired, 'retired loop')} {verb} left out of every figure here."
    return fk.stats(
        "Runs",
        items if both.due else [],
        note=note if both.due else "",
        empty=f"No loop that still runs had a run due this week or in the {WEEKS} before it.",
    )


def reliability(loops: list[Tally]) -> dict[str, Any]:
    rated = sorted((x for x in loops if x.due >= LEAST), key=lambda x: (x.ok / x.due, -x.due))
    return fk.bars(
        "Reliability per loop",
        [
            (x.name, round(100 * x.ok / x.due, 1), f"{share(x.ok, x.due)} · {x.ok:,} of {x.due:,}")
            for x in rated[:TOP]
        ],
        of=100,
        note="Of the runs that were due, the share that finished as Changed or Nothing to do,"
        " lowest first. A partial, failed or missed run counts against a loop, and so does one"
        " with no finish." + _few(loops, rated, "runs due"),
        empty=f"No loop has had {LEAST} runs due yet.",
    )


def finds(loops: list[Tally]) -> dict[str, Any]:
    rated = sorted(
        (x for x in loops if x.finished >= LEAST),
        key=lambda x: (x.changed / x.finished, -x.finished),
    )
    return fk.bars(
        "Which loops find something",
        [
            (x.name, round(100 * x.changed / x.finished, 1))
            + (f"{share(x.changed, x.finished)} · {x.changed:,} of {x.finished:,}",)
            for x in rated[:TOP]
        ],
        of=100,
        note="Of the runs that finished, the share that changed something, lowest first. A loop"
        " near 0% may run more often than it needs to." + _few(loops, rated, "finished runs"),
        empty=f"No loop has {LEAST} finished runs yet.",
    )


def needs(loops: list[Tally]) -> dict[str, Any]:
    asked = sorted((x for x in loops if x.asked), key=lambda x: -x.asked)
    quiet = len(loops) - len(asked)
    note = "Finished runs that asked for you, most first."
    if rest := asked[TOP:]:
        times = pages.count(sum(x.asked for x in rest), "time", sep=True)
        note += f" {pages.count(len(rest), 'more loop')} asked {times} between them."
    if quiet:
        note += f" {pages.count(quiet, 'loop')} asked for nothing."
    return fk.bars(
        "Which loops need you most",
        [(x.name, x.asked, f"{x.asked:,} of {x.finished:,}") for x in asked[:TOP]],
        note=note,
        empty="No run asked for you.",
    )


def _untimed(without: int) -> str:
    """The sentence of a note that says how many finished runs have no time to add."""
    if not without:
        return " Every finished run has its time recorded."
    verb = "has no time recorded and is" if without == 1 else "have no time recorded and are"
    return f" {pages.count(without, 'finished run', sep=True)} {verb} left out."


def agent_time(loops: list[Tally]) -> dict[str, Any]:
    timed = sorted((x for x in loops if x.seconds), key=lambda x: -x.seconds)
    note = "How long each loop's finished runs took, added up, most first."
    if rest := timed[TOP:]:
        between = took(sum(x.seconds for x in rest))
        note += f" {pages.count(len(rest), 'more loop')} took {between} between them."
    note += _untimed(sum(x.finished - x.timed for x in loops))
    return fk.bars(
        "Agent time per loop",
        [
            (x.name, x.seconds, f"{took(x.seconds)} · {pages.count(x.timed, 'run', sep=True)}")
            for x in timed[:TOP]
        ],
        note=note,
        empty="No finished run has its time recorded.",
    )


def _against(totals: list[int]) -> str:
    """The last whole week against those before it, as ``fieldkit.reports.weekly`` says a count."""
    *before, last = totals
    said = f"{took(last)} in the last whole week"
    odd = len(before) - 1 + len(before) % 2  # an odd number of weeks has a week for its median
    if odd == 1:
        said += f", against {took(before[-1])} in the week before"
    elif odd > 1:
        middle = took(statistics.median(before[-odd:]))
        said += f", against a median of {middle} a week over the {odd} weeks before"
    return said + "."


def agent_weeks(weeks: list[dict[str, Any]], spent: dict[dt.date, list[int]]) -> dict[str, Any]:
    """Agent time in each of ``weeks``, the points of the chart beside it, so both show the same
    weeks. ``spent`` is a week's seconds, the runs they are of and the runs with no time.
    ``fieldkit.reports.weekly`` counts things and ``trend`` has no unit, so the chart is in
    hours and its words are written here."""
    totals = [spent.get(dt.date.fromisoformat(week["at"]), [0, 0, 0]) for week in weeks]
    one = fk.panel(
        "",
        [(week["at"], round(seconds / 3600, 4)) for week, (seconds, *_) in zip(weeks, totals)],
        sentence=_against([seconds for seconds, *_ in totals]) if totals else "",
        empty=NO_WEEK,
        join=True,
    )
    for point, week, (seconds, runs, without) in zip(one["points"], weeks, totals):
        named = week["label"].split(" · ")[0]  # "Week of 14 Dec 2026"
        point["label"] = f"{named} · {took(seconds)} · {pages.count(runs, 'run', sep=True)}"
        if without:  # no time is not no time taken
            point["label"] += f" · {without:,} more with no time recorded"
    note = "The hours that finished runs took in each whole week, Monday to Sunday."
    note += _untimed(sum(without for *_, without in totals))
    return fk.trend("Agent time each week", [], note=note, empty=NO_WEEK) | {"panels": [one]}


def build(
    con: sqlite3.Connection, *, tz: str = "UTC", now: dt.datetime | None = None
) -> list[dict[str, Any]]:
    """Every section, the most telling first, each read on the one connection ``mount`` gives.
    ``now`` is for a test that must not hang on the clock."""
    at = (now or view.now()).astimezone(dt.timezone.utc)  # stored times are UTC text
    zone = ZoneInfo(tz)
    first = _monday(at.astimezone(zone).date()) - dt.timedelta(weeks=WEEKS)
    since = dt.datetime.combine(first, dt.time(), zone).astimezone(dt.timezone.utc)
    reader = cast(DB, _Read(con))
    known = con.execute(f"SELECT * FROM loops {view.BY_NAME}").fetchall()
    tallies = {
        row["slug"]: Tally(row["name"])
        for row in known
        if status.state(view.facts(reader, row)[0], at) != "retired"
    }
    failed, missed = [], []
    spent: dict[dt.date, list[int]] = {}  # a week's Monday: as agent_weeks reads it
    # Bounded by the window, through the index on ``at``: runs are kept for good. A record can
    # be dated a little ahead of the clock, and a run due later is not due yet.
    for run in con.execute(
        "SELECT loop, at, started, finished, missed, outcome, max_age_s, duration_s,"
        " needs_human != '' AS asked FROM loop_runs WHERE at >= ? AND at <= ?",
        (since.strftime(status.FORMAT), at.strftime(status.FORMAT)),
    ):
        one = tallies.get(run["loop"])
        if one is None:
            continue
        key = view.outcome(run, at)
        one.outcomes[key] += 1
        if key == "failed":
            failed.append(run["at"])
        elif key == "missed":
            missed.append(run["at"])
        if run["missed"] or not run["finished"]:
            one.going += key == "running"  # a finish can name any outcome, this word too
            continue
        one.finished += 1
        one.asked += run["asked"]
        day = _day(run["at"], zone)
        week = spent.setdefault(_monday(day), [0, 0, 0]) if day else [0, 0, 0]
        if run["duration_s"] > 0:
            one.seconds += run["duration_s"]
            one.timed += 1
            week[0] += run["duration_s"]
            week[1] += 1
        else:
            week[2] += 1
    # The oldest run of a loop that still runs says when counting began. weekly leaves that
    # week out as a part week, so the stamp is never a point, and the first whole week is not
    # lost. One seek for each loop, through the index on loop and at.
    oldest = "SELECT MIN(at) t FROM loop_runs WHERE loop = ?"
    firsts = (con.execute(oldest, (slug,)).fetchone()["t"] for slug in tallies)
    began = min(filter(None, firsts), default=None)
    weekly = fk.weekly(
        "Failed and missed runs each week",
        {"Failed": ([began] if began else []) + failed, "Missed": missed},
        noun="run",
        weeks=WEEKS,
        tz=tz,
        now=at,
        note="Runs that finished as Failed, and times a run was due and none started, in each"
        " whole week, Monday to Sunday.",
        empty=NO_WEEK,
    )
    loops = [one for one in tallies.values() if one.due]  # those with a run due in the window
    covers = max(first, _day(began, zone) or first)
    return [
        figures(loops, covers, len(known) - len(tallies)),
        reliability(loops),
        finds(loops),
        needs(loops),
        agent_time(loops),
        agent_weeks(weekly["panels"][0]["points"], spent),
        weekly,
    ]


def mount(app: Any, templates: Any, db: DB, tz: str, **more: Any) -> None:
    """The Reports page and the phone's route. fieldkit calls ``build`` inside one read
    transaction, so every query runs on the connection it is given. ``more`` is for
    ``fieldkit.reports.mount``: the page's template and what is drawn around it."""
    fk.mount(app, templates, build=lambda con: build(con, tz=tz), db=db, **more)
