"""One read: the loops' records from the log store, and now and then the catalogue.

The app stores records and can tell the phone when a run finishes. Records are kept for
good and never deleted; a source that could not be read is recorded as failed and what was
stored before stays as it was.
"""

from __future__ import annotations

import datetime as dt
import logging
import sqlite3
import time
from typing import Callable

from fieldkit import notify, runs
from fieldkit.db import DB

from . import alerts, catalogue, logs, prices
from .config import Settings
from .status import moment, stamp

log = logging.getLogger(__name__)
RECORDS, CATALOGUE = "loop records", "catalogue"
# A read counts when it finished and the log store answered. A quiet window is a good read
# with a count of 0, so the count is not the test.
DELIVERED = (
    "status IN ('success', 'partial') AND EXISTS (SELECT 1 FROM run_sources s"
    f" WHERE s.run_id = runs.id AND s.name = '{RECORDS}' AND s.error IS NULL"
    " AND s.count IS NOT NULL)"
)
RETENTION_S = 28 * 86400  # what the log store keeps: the first read takes all of it
OVERLAP_S = 3600  # each read goes back past the last good one, so a late record is not lost
CATALOGUE_EVERY_S = 3600  # the catalogue changes rarely and GitHub's budget is shared
REPORT_MAX = 200_000  # characters; the recorder allows 100,000 bytes
TEXT_MAX = 20_000
START = ("sources", "session", "setup", "max_age_s", "every_s")
FINISH = (
    "outcome",
    "sources",
    "covered",
    "blocked",
    "unaccounted",
    "needs_human",
    "state",
    "note",
    "model",
    "session",
    "max_age_s",
    "duration_s",
)
NUMBERS = ("max_age_s", "every_s", "duration_s")
SECONDS_MAX = 10 * 365 * 86400  # ten years; a longer time is not one a loop means
EARLIEST = dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc)


def _why(e: Exception) -> str:
    """A reason safe to store: fieldkit's request errors carry no URL path or credential."""
    return f"{type(e).__name__}: {e}"[:300]


def _value(rec: dict, name: str) -> str | int:
    raw = rec.get(name)
    if name == "needs_human" and isinstance(raw, str):
        return raw[:TEXT_MAX].strip()
    if name in NUMBERS:
        try:
            seconds = int(str(raw))
        except ValueError:
            return 0
        return seconds if 0 < seconds <= SECONDS_MAX else 0
    return raw[:TEXT_MAX] if isinstance(raw, str) else ""


def _upsert(c, loop: str, run: str, at: str, cols: dict, start: bool = False) -> None:
    """Write one record's own columns into its run's row. Empty values are left out, so a
    record never blanks what another record of the same run stored. A run's row is dated by
    its start; what a start and a finish both carry (sources, session, allowance) is the
    finish's, whichever arrives first, so the order records are read in never matters."""
    names = [k for k, v in cols.items() if v not in ("", 0)]
    sets = [f"{n} = excluded.{n}" for n in names if not (start and n in FINISH)]
    if start:
        sets.append("at = excluded.at")
        sets += [
            f"{n} = CASE WHEN loop_runs.{n} IN ('', 0) THEN excluded.{n} ELSE loop_runs.{n} END"
            for n in names
            if n in FINISH
        ]
    then = f"UPDATE SET {', '.join(sets)}" if sets else "NOTHING"
    if "finished" in cols:  # a finish can be sent twice, and the log store answers in no set order
        then += " WHERE excluded.finished >= loop_runs.finished"
    into = ["loop", "run", "at", *names]  # column names from this module, never from a record
    c.execute(
        f"INSERT INTO loop_runs ({', '.join(into)}) VALUES ({', '.join('?' * len(into))})"  # nosec B608
        f" ON CONFLICT(loop, run) DO {then}",
        (loop, run, at, *[cols[n] for n in names]),
    )


def _due_in_range(due: str, at: str) -> bool:
    """Whether a missed run's due time is one to keep: from 2000 to a day after its record."""
    when, sent = moment(due), moment(at)
    if when is None or sent is None:
        return False
    return EARLIEST <= when <= sent + dt.timedelta(days=1)


def store(db: DB, records: list[dict]) -> tuple[int, int]:
    """Store records; (how many were stored, how many were skipped: not in the agreed shape, or
    not storable). Storing the same record again changes nothing: a row is keyed on its loop and
    run, and each kind of record writes only its own columns."""
    stored = skipped = 0
    with db.tx() as c:
        c.execute("BEGIN")  # else each record's savepoint would commit by itself
        for rec in records:
            if _store_one(c, rec):
                stored += 1
            else:
                skipped += 1
    return stored, skipped


def _store_one(c: sqlite3.Connection, rec: dict) -> bool:
    """Keep one record, or none of it: one that cannot be stored must not stop the others."""
    c.execute("SAVEPOINT record")
    try:
        stored = _store(c, rec)
    except (ValueError, OverflowError, RecursionError):
        stored = False
    if not stored:
        c.execute("ROLLBACK TO record")
    c.execute("RELEASE record")
    return stored


def _store(c: sqlite3.Connection, rec: dict) -> bool:
    """Store one record. False when it is not in the agreed shape."""
    loop, event, at = rec.get("loop"), rec.get("event"), stamp(rec.get("_time"))
    run = rec.get("run")
    if not (isinstance(loop, str) and catalogue.SLUG.fullmatch(loop) and at):
        return False
    c.execute(
        "INSERT INTO loops (slug, name, first_seen) VALUES (?, ?, ?) ON CONFLICT(slug) DO UPDATE"
        " SET first_seen = excluded.first_seen"
        " WHERE loops.first_seen = '' OR excluded.first_seen < loops.first_seen",
        (loop, catalogue.spoken(loop), at),
    )
    if event == "retire":
        c.execute(
            "UPDATE loops SET retired_at = ? WHERE slug = ? AND retired_at < ?",
            (at, loop, at),
        )
    elif event == "missed":
        due = stamp(rec.get("due")) or at
        if not _due_in_range(due, at):
            return False
        _upsert(c, loop, f"missed-{due}", due, {"missed": 1})
    elif event == "prices":
        return prices.store(c, loop, rec)
    elif event not in ("start", "finish", "report") or not (isinstance(run, str) and run):
        return False
    elif event == "start":
        cols = {"started": at, **{n: _value(rec, n) for n in START}}
        _upsert(c, loop, run[:80], at, cols, start=True)
    elif event == "finish":
        cols = {"finished": at, "summary": _value(rec, "_msg")}
        _upsert(c, loop, run[:80], at, {**cols, **{n: _value(rec, n) for n in FINISH}})
    else:
        text = rec.get("report")
        _upsert(c, loop, run[:80], at, {"report": str(text or "")[:REPORT_MAX]})
    return True


def read_logs(db: DB, s: Settings) -> tuple[int, bool]:
    if not s.logs_url:
        raise ValueError("no log store configured")
    # Back to the last good read, with overlap; the first read, or one after a long gap, takes
    # everything the store still holds.
    began = time.time()
    since = began - float(db.get("logs_read_at", 0))
    window = int(min(RETENTION_S, since + OVERLAP_S))
    stored, skipped = store(db, logs.records(s.logs_url, s.logs_app, window))
    db.put("logs_read_at", began)
    return stored, bool(skipped)


def catalogue_due(db: DB, s: Settings) -> bool:
    return bool(s.repo) and time.time() - float(db.get("catalogue_read_at", 0)) >= CATALOGUE_EVERY_S


def read_catalogue(db: DB, s: Settings) -> tuple[int, bool]:
    if not s.token:
        raise ValueError("no token for the catalogue repository")
    found = catalogue.read(s.repo, s.token)
    store_catalogue(db, found)
    db.put("catalogue_read_at", time.time())
    return len(found), False


def store_catalogue(db: DB, found: dict[str, dict[str, str]]) -> None:
    with db.tx() as c:  # the catalogue is replaced whole, or not at all
        c.execute("UPDATE loops SET listed = 0, purpose = '', schedule = ''")
        c.executemany(
            "INSERT INTO loops (slug, name, purpose, schedule, listed) VALUES (?, ?, ?, ?, 1)"
            " ON CONFLICT(slug) DO UPDATE SET name = excluded.name, purpose = excluded.purpose,"
            " schedule = excluded.schedule, listed = 1",
            [
                (slug, f.get("name") or catalogue.spoken(slug), f["purpose"], f["schedule"])
                for slug, f in found.items()
            ],
        )


def run(db: DB, s: Settings, trigger: str = "schedule") -> int:
    """Run one read; returns its id in the ledger, or 0 when another read is still going."""
    with runs.only(db) as mine:  # reads never overlap, across processes too
        return _run(db, s, trigger) if mine else 0


def start(db: DB, s: Settings, trigger: str = "manual") -> bool | str:
    """A read in the background, for Read now: True once it holds the lock, False when another
    read does. The lock decides, so two presses start one read."""
    return runs.begin(db, lambda t: run(db, s, t) > 0, trigger)


def _run(db: DB, s: Settings, trigger: str) -> int:
    run_id = runs.start(db, trigger)
    jobs: list[tuple[str, Callable[[], tuple[int, bool]]]] = [(RECORDS, lambda: read_logs(db, s))]
    # A failed catalogue read leaves its time alone, so it is tried again at the next read.
    if catalogue_due(db, s) or (trigger == "manual" and s.repo):
        jobs.append((CATALOGUE, lambda: read_catalogue(db, s)))
    try:
        records_at = None
        for name, job in jobs:
            began = time.monotonic()
            try:
                count, partial = job()
            except Exception as e:  # pylint: disable=broad-exception-caught
                # A failed read is not an empty one: record it and leave its data alone.
                log.warning("%s not read: %s", name, _why(e))
                runs.source(db, run_id, name, error=_why(e), seconds=time.monotonic() - began)
                continue
            if name == RECORDS:
                records_at = db.get("logs_read_at", None)
            runs.source(db, run_id, name, count, None, time.monotonic() - began, partial)
        if records_at is not None:
            alerts.dispatch(db, s, records_at)
        runs.finish(db, run_id, common=s.common, noun="read", path="/reads")
    except Exception as e:
        notify.crashed(db, s.common, e, noun="read", path="/reads")
        runs.finish(db, run_id, status="failed", error=_why(e), noun="read")
        raise
    return run_id
