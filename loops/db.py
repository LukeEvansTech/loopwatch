"""The app's schema. The ledger of its own reads (``runs``) comes from fieldkit; a loop's runs
are ``loop_runs``."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fieldkit import runs
from fieldkit.db import DB, add_column

from . import catalogue

SCHEMA = runs.SCHEMA + """
-- One row per run of a loop, kept for good (the log store keeps 28 days). Each record of a
-- run (start, finish, report) fills its own columns, so storing a record twice changes
-- nothing. A missed run is a row of its own: run is 'missed-<due>', missed is 1.
-- Times are UTC as 2026-01-02T07:00:00Z, so they sort as text.
CREATE TABLE IF NOT EXISTS loop_runs (
    id INTEGER PRIMARY KEY,
    loop TEXT NOT NULL,
    run TEXT NOT NULL,
    at TEXT NOT NULL,  -- when it started (when it was due, or finished, if no start is known)
    started TEXT NOT NULL DEFAULT '',
    finished TEXT NOT NULL DEFAULT '',
    missed INTEGER NOT NULL DEFAULT 0,
    outcome TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    sources TEXT NOT NULL DEFAULT '',
    covered TEXT NOT NULL DEFAULT '',
    blocked TEXT NOT NULL DEFAULT '',
    unaccounted TEXT NOT NULL DEFAULT '',
    needs_human TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    session TEXT NOT NULL DEFAULT '',
    setup TEXT NOT NULL DEFAULT '',
    duration_s INTEGER NOT NULL DEFAULT 0,
    every_s INTEGER NOT NULL DEFAULT 0,
    max_age_s INTEGER NOT NULL DEFAULT 0,
    report TEXT NOT NULL DEFAULT '',
    UNIQUE (loop, run)
);
CREATE INDEX IF NOT EXISTS loop_runs_at ON loop_runs (at);
CREATE INDEX IF NOT EXISTS loop_runs_loop ON loop_runs (loop, at);
-- Runs are kept for good: with these, each read of view.facts() ends at a loop's newest rows.
CREATE INDEX IF NOT EXISTS loop_runs_started ON loop_runs (loop, started);
CREATE INDEX IF NOT EXISTS loop_runs_finished ON loop_runs (loop, finished);
CREATE INDEX IF NOT EXISTS loop_runs_age ON loop_runs (loop, MAX(started, finished)) WHERE max_age_s > 0;
-- One row per loop ever seen, in a record or in the catalogue. purpose and schedule come from
-- the catalogue; listed is 0 once the catalogue no longer has it. name (added in migrate) is what
-- people see: the catalogue's, else the slug in words. It stays when the loop leaves the catalogue.
CREATE TABLE IF NOT EXISTS loops (
    slug TEXT PRIMARY KEY,
    first_seen TEXT NOT NULL DEFAULT '',  -- its oldest record
    retired_at TEXT NOT NULL DEFAULT '',  -- its newest retire record
    purpose TEXT NOT NULL DEFAULT '',
    schedule TEXT NOT NULL DEFAULT '',
    listed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS loop_alerts (
    slug TEXT PRIMARY KEY REFERENCES loops(slug),
    enabled INTEGER NOT NULL,
    revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS alert_baseline (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS loop_deliveries (
    run_id INTEGER PRIMARY KEY REFERENCES loop_runs(id),
    state TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS delivery_state ON loop_deliveries(state);
-- What the check of the records' signatures (signed.py) found, only while there is a key: for each
-- loop, event and result (signed, unsigned, refused) the time of its newest record, how many there
-- were in the last read, and why the newest one was refused.
CREATE TABLE IF NOT EXISTS record_checks (
    loop TEXT NOT NULL,
    event TEXT NOT NULL,
    result TEXT NOT NULL,
    at TEXT NOT NULL,
    reason TEXT NOT NULL,
    n INTEGER NOT NULL,
    PRIMARY KEY (loop, event, result)
);
-- Prices a loop follows, kept for good: each read of a source, each item by its link with its
-- newest words, and the item's price at every read that listed it. mark is a price to compare
-- with; complete is 0 when the read did not see the whole list.
CREATE TABLE IF NOT EXISTS price_reads (
    loop TEXT NOT NULL,
    source TEXT NOT NULL,
    at TEXT NOT NULL,
    complete INTEGER NOT NULL,
    money TEXT NOT NULL,
    mark REAL,
    mark_label TEXT NOT NULL,
    PRIMARY KEY (loop, source, at)
);
CREATE TABLE IF NOT EXISTS price_items (
    loop TEXT NOT NULL,
    url TEXT NOT NULL,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL,
    seen TEXT NOT NULL,
    PRIMARY KEY (loop, source, url)
);
CREATE TABLE IF NOT EXISTS price_points (
    loop TEXT NOT NULL,
    source TEXT NOT NULL,
    url TEXT NOT NULL,
    at TEXT NOT NULL,
    price REAL NOT NULL,
    PRIMARY KEY (loop, source, url, at)
);
"""


def migrate(c: sqlite3.Connection) -> None:
    """Columns added after the first release go here, one ``add_column`` each."""
    add_column(c, "loops", "name", "TEXT NOT NULL DEFAULT ''")
    # When its newest record of any kind was written. A run's own times do not say: a report on
    # an old run leaves them alone, and a missed run is dated by when it was due.
    add_column(c, "loops", "last_record", "TEXT NOT NULL DEFAULT ''")
    # When each record of a run was signed, if its signature was checked. Empty: it was not.
    for event in ("start", "finish", "report"):
        add_column(c, "loop_runs", f"{event}_signed", "TEXT NOT NULL DEFAULT ''")
    # At every start, so one that was cut off after the column was added is put right.
    slugs = [row["slug"] for row in c.execute("SELECT slug FROM loops WHERE name = ''")]
    c.executemany(
        "UPDATE loops SET name = ? WHERE slug = ?",
        [(catalogue.spoken(s), s) for s in slugs],
    )


def open_db(path: Path) -> DB:
    db = DB(path, SCHEMA, migrate)
    with runs.only(db):  # marks a read a restart cut off, unless one is alive right now
        pass
    return db
