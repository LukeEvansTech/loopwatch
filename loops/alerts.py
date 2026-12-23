"""Native alerts for newly finished runs. The first successful read establishes a baseline."""

from __future__ import annotations

import datetime as dt
import re
import sqlite3
from typing import Any

from fieldkit import api, delivery, scheduler
from fieldkit.db import DB
from pydantic import BaseModel, StrictBool, StrictInt

from . import catalogue, status, view
from .config import Settings

RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9:-]{0,79}")


class Change(BaseModel):
    enabled: StrictBool
    revision: StrictInt


def _default(c: sqlite3.Connection, slug: str) -> bool:
    loop = c.execute("SELECT schedule FROM loops WHERE slug = ?", (slug,)).fetchone()
    if not loop:
        raise api.Problem(404, "No loop by that name.")
    if loop["schedule"]:
        # Use a fixed starting point. The default must not change with the time of a read.
        first = scheduler.next_time(
            loop["schedule"], "UTC", dt.datetime(2025, 1, 1, tzinfo=dt.timezone.utc)
        )
        return scheduler.next_time(loop["schedule"], "UTC", first) - first >= dt.timedelta(days=1)
    latest = c.execute(
        "SELECT every_s FROM loop_runs WHERE loop = ? AND every_s > 0 ORDER BY at DESC LIMIT 1",
        (slug,),
    ).fetchone()
    return bool(latest and latest["every_s"] >= 86400)


def _choice(c: sqlite3.Connection, slug: str) -> dict[str, Any]:
    row = c.execute("SELECT * FROM loop_alerts WHERE slug = ?", (slug,)).fetchone()
    enabled = bool(row["enabled"]) if row else _default(c, slug)
    # Distinguish both automatic defaults from all explicit revisions.
    return view.alert_choice(enabled, row["revision"] if row else -int(enabled))


def preference(db: DB, slug: str, change: Change | None = None) -> dict[str, Any]:
    with db.tx() as c:
        if change is None:
            return _choice(c, slug)
        c.execute("BEGIN IMMEDIATE")
        api.check_seen(change.revision, _choice(c, slug)["revision"])
        c.execute(
            "INSERT INTO loop_alerts (slug, enabled, revision) VALUES (?, ?, 1)"
            " ON CONFLICT(slug) DO UPDATE SET enabled=excluded.enabled, revision=revision+1",
            (slug, change.enabled),
        )
        if not change.enabled:
            c.execute(
                "UPDATE loop_deliveries SET state='muted' WHERE state IN ('pending','failed','sending')"
                " AND run_id IN (SELECT id FROM loop_runs WHERE loop = ? AND needs_human = '')",
                (slug,),
            )
        return _choice(c, slug)


def _queue(db: DB, began: float) -> None:
    with db.tx() as c:
        # A restart after a claim reuses the same durable FieldKit receipt.
        c.execute("UPDATE loop_deliveries SET state='pending' WHERE state='sending'")
        first = c.execute(
            "INSERT OR IGNORE INTO alert_baseline (id, at) VALUES (1, ?)",
            (dt.datetime.fromtimestamp(began, dt.timezone.utc).strftime(status.FORMAT),),
        )
        c.execute(
            "INSERT OR IGNORE INTO loop_deliveries (run_id, state)"
            " SELECT id, CASE WHEN ? OR finished <= (SELECT at FROM alert_baseline WHERE id=1)"
            " THEN 'baseline' ELSE 'pending' END FROM loop_runs WHERE finished != ''",
            (first.rowcount == 1,),
        )


def _claim(db: DB, row: sqlite3.Row) -> bool:
    # Recheck immediately before delivery. A switch can cancel the rest of a batch.
    with db.tx() as c:
        c.execute("BEGIN IMMEDIATE")
        slug = row["loop"]
        if not catalogue.SLUG.fullmatch(slug) or not RUN_ID.fullmatch(row["run"]):
            state = "invalid"
        else:
            # A request always gets through, even on an otherwise quiet run.
            send = row["needs_human"] or (
                row["outcome"] != "nothing" and _choice(c, slug)["enabled"]
            )
            state = "sending" if send else "muted"
        claimed = c.execute(
            "UPDATE loop_deliveries SET state=? WHERE run_id=? AND state IN ('pending','failed')",
            (state, row["id"]),
        )
        return state == "sending" and claimed.rowcount == 1


def dispatch(db: DB, s: Settings, began: float) -> None:
    """Called under the read lock. A retry uses the same receipt, including after a restart."""
    _queue(db, began)
    for row in db.all(
        "SELECT r.*, l.name loop_name FROM loop_runs r JOIN loop_deliveries d ON r.id=d.run_id"
        " JOIN loops l ON l.slug=r.loop"
        " WHERE d.state IN ('pending','failed') ORDER BY r.finished, r.id"
    ):
        slug, run = row["loop"], row["run"]
        if not _claim(db, row):
            continue
        title, body = view.alert_message(row)
        state = delivery.deliver(
            db,
            s.common,
            f"loop:{slug}:{run}",
            title,
            body,
            s.common.link(f"/runs/{row['id']}"),
            view.OPEN_RUN,
            open=f"runs/{slug}/{run}",
        ).phone
        with db.tx() as c:
            c.execute(
                "UPDATE loop_deliveries SET state=? WHERE run_id=? AND (state='sending' OR ? IN ('sent','unknown'))",
                (state, row["id"], state),
            )
