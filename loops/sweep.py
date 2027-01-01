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
from collections import Counter
from typing import Any, Callable, Collection

from fieldkit import notify, runs
from fieldkit.db import DB

from . import alerts, catalogue, logs, prices, signed
from .config import Settings
from .status import FORMAT, moment, stamp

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
OVERLAP_S = (
    3600  # each read goes back past the last good one, so a late record is not lost
)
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
# What only a finish writes: the finish that stays replaces all of it, also with empty values, so
# nothing of an earlier finish (a request it made, say) is left beside a later one's outcome.
FINISH_ONLY = ("summary", *(n for n in FINISH if n not in START))
EVENTS = ("start", "finish", "report", "retire", "missed", "prices")
REFUSED_LOGGED = 50  # kinds of refused record named in one log line
UNKNOWN = (
    "(unknown)"  # in the counts, a name the app does not know; never a loop's name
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


def _upsert(c, loop: str, run: str, at: str, cols: dict, event: str = "") -> None:
    """Write one record's own columns into its run's row. Empty values are left out, so a
    record never blanks what another kind of record of the same run stored; only what a finish
    alone writes (``FINISH_ONLY``) is replaced whole by the finish that stays. A run's row is dated by
    its start; what a start and a finish both carry (sources, session, allowance) is the
    finish's, whichever arrives first, so the order records are read in never matters.
    Of two signed records of one ``event`` the one signed last stays, and one that was not
    checked never takes the place of a signed one."""
    start = event == "start"
    whole = FINISH_ONLY if event == "finish" else ()
    names = [k for k, v in cols.items() if v not in ("", 0) or k in whole]
    sets = [f"{n} = excluded.{n}" for n in names if not (start and n in FINISH)]
    if start:
        sets.append("at = excluded.at")
        sets += [
            f"{n} = CASE WHEN loop_runs.{n} IN ('', 0) THEN excluded.{n} ELSE loop_runs.{n} END"
            for n in names
            if n in FINISH
        ]
    elif (
        event == "finish"
    ):  # with no start known the run is dated by the finish that stays
        sets.append(
            "at = CASE WHEN loop_runs.started = '' THEN excluded.at ELSE loop_runs.at END"
        )
    then = f"UPDATE SET {', '.join(sets)}" if sets else "NOTHING"
    if sets and event:
        newer = [f"{event}_signed"]
        if (
            event == "finish"
        ):  # it can be sent twice, and the log store answers in no set order
            newer.append("finished")
        ours, theirs = (
            ", ".join(f"{t}.{n}" for n in newer) for t in ("excluded", "loop_runs")
        )
        then += f" WHERE ({ours}) >= ({theirs})"
    into = [
        "loop",
        "run",
        "at",
        *names,
    ]  # column names from this module, never from a record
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


def store(
    db: DB, records: list[dict], signed_at: list[str] | None = None
) -> tuple[int, int]:
    """Store records; (how many were stored, how many were skipped: not in the agreed shape, or
    not storable). Storing the same record again changes nothing: a row is keyed on its loop and
    run, and each kind of record writes only its own columns. ``signed_at`` has, for each record,
    the time in a signature that was checked, which is then the record's time, or ""."""
    stored = skipped = 0
    with db.tx() as c:
        c.execute("BEGIN")  # else each record's savepoint would commit by itself
        for rec, at in zip(records, signed_at or [""] * len(records)):
            if _store_one(c, rec, at):
                stored += 1
            else:
                skipped += 1
    return stored, skipped


def _store_one(c: sqlite3.Connection, rec: dict, signed_at: str) -> bool:
    """Keep one record, or none of it: one that cannot be stored must not stop the others."""
    c.execute("SAVEPOINT record")
    try:
        stored = _store(c, rec, signed_at)
    except (ValueError, OverflowError, RecursionError):
        stored = False
    if not stored:
        c.execute("ROLLBACK TO record")
    c.execute("RELEASE record")
    return stored


def _store(c: sqlite3.Connection, rec: dict, signed_at: str) -> bool:
    """Store one record. False when it is not in the agreed shape."""
    loop, event, at = (
        rec.get("loop"),
        rec.get("event"),
        signed_at or stamp(rec.get("_time")),
    )
    run = rec.get("run")
    if not (isinstance(loop, str) and catalogue.SLUG.fullmatch(loop) and at):
        return False
    c.execute(
        "INSERT INTO loops (slug, name, first_seen) VALUES (?, ?, ?) ON CONFLICT(slug) DO UPDATE"
        " SET first_seen = excluded.first_seen"
        " WHERE loops.first_seen = '' OR excluded.first_seen < loops.first_seen",
        (loop, catalogue.spoken(loop), at),
    )
    c.execute(
        "UPDATE loops SET last_record = ? WHERE slug = ? AND last_record < ?",
        (at, loop, at),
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
    elif event not in ("start", "finish", "report") or not (
        isinstance(run, str) and run
    ):
        return False
    elif event == "start":
        cols = {
            "started": at,
            "start_signed": signed_at,
            **{n: _value(rec, n) for n in START},
        }
        _upsert(c, loop, run[:80], at, cols, event)
    elif event == "finish":
        cols = {
            "finished": at,
            "finish_signed": signed_at,
            "summary": _value(rec, "_msg"),
        }
        _upsert(
            c,
            loop,
            run[:80],
            at,
            {**cols, **{n: _value(rec, n) for n in FINISH}},
            event,
        )
    else:
        cols = {
            "report": str(rec.get("report") or "")[:REPORT_MAX],
            "report_signed": signed_at,
        }
        _upsert(c, loop, run[:80], at, cols, event)
    return True


def _known(value: Any, names: Collection[str]) -> str:
    return value if isinstance(value, str) and value in names else UNKNOWN


def checked(
    db: DB, s: Settings, records: list[dict], now: float
) -> tuple[list[dict], list[str]]:
    """The records to take and, for each, the time it was signed or "". The rest are refused:
    counted for each loop, and named in the log with the reason. Without a key every record is
    taken and nothing is counted."""
    if not s.checks_records:
        db.run(
            "DELETE FROM record_checks"
        )  # else an old refusal would stay on the pages
        return records, [""] * len(records)
    taken: list[dict] = []
    times: list[str] = []
    slugs = {row["slug"] for row in db.all("SELECT slug FROM loops")} | set(
        s.record_keys
    )
    latest = dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime(FORMAT)
    # (loop, event, result) -> how many, and the time and reason of the newest
    found: dict[tuple[str, str, str], tuple[int, str, str]] = {}
    refused = Counter[str]()
    for rec in records:
        loop, reason, signed_at = rec.get("loop"), "", ""
        try:
            if not (isinstance(loop, str) and catalogue.SLUG.fullmatch(loop)):
                raise signed.Refused("not a loop's name")
            keys = s.keys_for(loop)
            signed_at = signed.check(rec, s.logs_app, keys, s.refuse_unsigned, now)
            result = "signed" if signed_at else "unsigned"
            taken.append(rec)
            times.append(signed_at)
        except signed.Refused as e:
            result, reason = "refused", str(e)
        event = _known(rec.get("event"), EVENTS)
        at = min(signed_at or stamp(rec.get("_time")) or latest, latest)
        if reason:
            # A name in the agreed shape is safe to log, also one the app has not seen before.
            named = UNKNOWN if reason == "not a loop's name" else loop
            refused[f"{named} {event}: {reason}"] += 1
        # Only names the app knows get a row, so the counts stay as many as the loops.
        key = (_known(loop, slugs), event, result)
        n, newest, why = found.get(key, (0, "", ""))
        found[key] = (n + 1, max(newest, at), reason if at >= newest else why)
    with db.tx() as c:
        c.execute("UPDATE record_checks SET n = 0")
        c.executemany(
            "INSERT INTO record_checks (loop, event, result, n, at, reason) VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(loop, event, result) DO UPDATE SET n = excluded.n,"
            " at = MAX(record_checks.at, excluded.at), reason = CASE"
            " WHEN excluded.at >= record_checks.at THEN excluded.reason ELSE record_checks.reason END",
            [(*key, *counted) for key, counted in found.items()],
        )
    if refused:
        log.warning("records not taken: %s", dict(refused.most_common(REFUSED_LOGGED)))
    return taken, times


def read_logs(db: DB, s: Settings) -> tuple[int, bool]:
    if not s.logs_url:
        raise ValueError("no log store configured")
    # Back to the last good read, with overlap; the first read, or one after a long gap, takes
    # everything the store still holds. So does the first read that may take what an earlier one
    # refused: with a new key, with none any more, or once unsigned records are accepted again.
    began = time.time()
    keys, refuse = signed.marks(s.record_keys, s.record_key), s.refuse_unsigned
    old_keys, old_refuse = db.get("records_checked_with", [[], False])
    # Losing the last key for a loop can make the shared policy apply again.
    # Keep the scopes separate from the opaque key marks so retiring just one
    # key during rotation does not trigger a full scan. Older reads only
    # recorded marks, so check once if their scopes are unknown.
    scopes = sorted(s.record_keys)
    if s.record_key:
        scopes.append("")  # the shared policy
    previous = db.get("record_key_scopes", None)
    removed = previous is None and bool(old_keys)
    if previous is not None:
        removed = bool(set(previous) - set(scopes))
    again = set(keys) - set(old_keys) or removed or (old_refuse and not refuse)
    # Once after the upgrade that added loops.last_record, to fill it from what the store holds.
    again = again or not db.get("last_record_filled", False)
    since = began - (0 if again else float(db.get("logs_read_at", 0)))
    window = int(min(RETENTION_S, since + OVERLAP_S))
    records = logs.records(s.logs_url, s.logs_app, window)
    taken, signed_at = checked(db, s, records, began)
    stored, skipped = store(db, taken, signed_at)
    if previous != scopes:
        db.put("record_key_scopes", scopes)
    db.put("logs_read_at", began)
    db.put("last_record_filled", True)
    if [keys, refuse] != [old_keys, old_refuse]:
        db.put("records_checked_with", [keys, refuse])
    return stored, bool(skipped) or len(taken) < len(records)


def catalogue_due(db: DB, s: Settings) -> bool:
    return (
        bool(s.repo)
        and time.time() - float(db.get("catalogue_read_at", 0)) >= CATALOGUE_EVERY_S
    )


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
                (
                    slug,
                    f.get("name") or catalogue.spoken(slug),
                    f["purpose"],
                    f["schedule"],
                )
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
    jobs: list[tuple[str, Callable[[], tuple[int, bool]]]] = [
        (RECORDS, lambda: read_logs(db, s))
    ]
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
                runs.source(
                    db, run_id, name, error=_why(e), seconds=time.monotonic() - began
                )
                continue
            if name == RECORDS:
                records_at = db.get("logs_read_at", None)
            runs.source(
                db, run_id, name, count, None, time.monotonic() - began, partial
            )
        if records_at is not None:
            alerts.dispatch(db, s, records_at)
        runs.finish(db, run_id, common=s.common, noun="read", path="/reads")
    except Exception as e:
        notify.crashed(db, s.common, e, noun="read", path="/reads")
        runs.finish(db, run_id, status="failed", error=_why(e), noun="read")
        raise
    return run_id
