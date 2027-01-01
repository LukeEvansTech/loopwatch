"""What the pages and the phone show, read from the database and worded once. Every function
returns plain data (strings, numbers, lists, None): a template prints it and a phone route
sends it as it is, so the two can never word a thing differently.

Everything a loop wrote (summary, needs-you text, note, state) is passed on as plain text.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import unicodedata
from typing import Any

from fieldkit import api, markdown, pages, scheduler
from fieldkit.db import DB

from . import catalogue, status

PER_PAGE = api.PER_PAGE
# A run's outcome as its word and tone. "running" and "unfinished" are a run with no finish
# record, inside and past its allowance; "missed" is a scheduled time with no start.
OUTCOMES = {
    "changed": ("Changed", "ok"),
    "nothing": ("Nothing to do", "ok"),
    "partial": ("Partial", "warn"),
    "failed": ("Failed", "bad"),
    "running": ("Running", "plain"),
    "unfinished": ("No finish", "warn"),
    "missed": ("Missed", "bad"),
}
NOT_TAKEN = ("Not taken", "warn")
STATES = {
    "ok": ("OK", "ok"),
    "stale": ("Stale", "bad"),
    "failed": ("Failed", "bad"),
    "partial": ("Partial", "warn"),
    "running": ("Running", "plain"),
    "retired": ("Retired", "plain"),
    "new": ("No runs yet", "plain"),
}
# The outcome filter: what is stored, so "running" and "unfinished" are one choice.
FILTER = {
    "changed": "outcome = 'changed'",
    "nothing": "outcome = 'nothing'",
    "partial": "outcome = 'partial'",
    "failed": "outcome = 'failed'",
    "unfinished": "finished = '' AND missed = 0",
    "missed": "missed = 1",
}
BY_NAME = "ORDER BY name COLLATE NOCASE, slug"
# Every run with its loop's row, for the name: storing a record always makes the loop's row.
NAMED_RUNS = "loop_runs JOIN loops ON slug = loop"
MISSED = "No run started at the time one was due."
NEEDS_TITLE = "Needs you"
NEEDS_EMPTY = ("Nothing needs you", "No loop's last run asked for a person.")
OPEN_RUN = "Open the run"
SHOW_ALL = "Show all"


def alert_choice(enabled: bool, revision: int) -> dict[str, Any]:
    return {
        "label": "Also alert me to changes and problems",
        "enabled": enabled,
        "revision": revision,
    }


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def alert_message(row: Any) -> tuple[str, str]:
    """A finished run's alert: the loop's name, then its request, or its headline and the start
    of its findings. A headline alone does not say that a run failed, so its outcome leads."""
    if row["needs_human"]:
        return f"{row['loop_name']} needs you", _clip(row["needs_human"], 500)
    label = OUTCOMES.get(row["outcome"], ("Finished", "plain"))[0]
    text, findings, _ = _update(row["summary"])
    # Text not in the agreed shape comes back whole: its first line is the headline.
    headline = _clip(text.strip().splitlines()[0], 240) if text and text.strip() else ""
    if row["outcome"] != "changed" or not headline:
        headline = " · ".join(filter(None, (label, headline)))
    return row["loop_name"], "\n".join(filter(None, (headline, _clip(findings or "", 240))))


OPEN_PROMPT = "Prompt on GitHub"
RETIRED_TITLE = "Retired"
STATE_TITLE = "Saved state"
REPORT_TITLE = "Report"
LOOPS_EMPTY = ("No loops yet", "A loop appears here after its first record is read.")
RUNS_EMPTY = ("No runs yet", "A run appears here once its records are read.")
RUN_WAITING = (
    "This run is not here yet",
    "Its mail can arrive before its records are read. Press Read now, or try again in a few "
    "minutes.",
)


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(stamp: str) -> str | None:
    return stamp or None


def _when(stamp: str, tz: str) -> str | None:
    return pages.local(stamp, tz) if stamp else None


def report_revision(row: Any) -> str | None:
    """Changes when a run's Report arrives or is replaced, and at no other time; None without one.
    The Report is a record of its own, so a run's outcome and time do not show it. A phone that
    keeps a run to read with no signal compares this to know when its copy is old."""
    text = row["report"]
    return hashlib.sha256(text.encode()).hexdigest()[:16] if text else None


def outcome(row: Any, at: dt.datetime) -> str:
    """A run's outcome key: its finish's own, or how a run with no finish reads now."""
    if row["missed"]:
        return "missed"
    if row["finished"]:
        return row["outcome"] or "unfinished"
    return "running" if status.running(row["started"], row["max_age_s"], at) else "unfinished"


def word(key: str, table: dict[str, tuple[str, str]]) -> tuple[str, str]:
    """A key's word and tone; an outcome this app does not know is shown as written, plain."""
    return table.get(key) or (key.capitalize(), "plain")


def run_item(row: Any, at: dt.datetime, tz: str) -> dict[str, Any]:
    """One run as a row of a list."""
    key = outcome(row, at)
    label, tone = word(key, OUTCOMES)
    took = row["duration_s"]
    return {
        "id": row["id"],
        "path": f"/runs/{row['id']}",
        "loop": row["loop"],
        "loop_name": row["loop_name"],
        "loop_path": f"/loops/{row['loop']}",
        "outcome": key,
        "outcome_label": label,
        "tone": tone,
        "summary": MISSED if row["missed"] else row["summary"] or None,
        "started_label": "Due" if row["missed"] else "Started",
        "started_at": _iso(row["at"]),
        "started_text": _when(row["at"], tz),
        "took_text": pages.duration(took, seconds=True) if took else None,
        "needs_human": row["needs_human"] or None,
        "has_report": bool(row["report"]),
    }


def _plain(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return ", ".join(_plain(v) for v in value)
    return json.dumps(value, ensure_ascii=False)


def state_rows(text: str) -> list[dict[str, str]]:
    """A run's saved state as label and value rows: an object inside the object is flattened
    one level (``parent.child``), a list is joined, anything deeper is shown as JSON."""
    if not text:
        return []
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return [{"label": "State", "value": text}]
    out = []
    for key, value in data.items():
        inner = value.items() if isinstance(value, dict) and value else [("", value)]
        for sub, leaf in inner:
            out.append({"label": f"{key}.{sub}" if sub else str(key), "value": _plain(leaf)})
    return out


def _names(text: str) -> str | None:
    return ", ".join(n.strip() for n in text.split(",") if n.strip()) or None


# A loop cannot supply the app's own facts. Use the same names on both detail pages and
# their previews, even when a particular run has no value for one of them.
APP_FACTS = {
    "started",
    "due",
    "finished",
    "took",
    "sources covered",
    "sources blocked",
    "sources not accounted for",
    "note",
    "model",
    "purpose",
    "schedule",
    "next due",
    "last run",
    "last success",
    "allowed between successes",
}


def _update(text: str | None) -> tuple[str | None, str | None, list[dict[str, str]]]:
    """A headline, its findings as one line, then rows of label and value separated by two
    spaces, with an empty line between the parts. The findings or the rows can be missing.
    Keep the whole original if any other part is prose or cannot be drawn as a row."""
    lines = text.splitlines() if text else []
    if len(lines) < 3 or not lines[0].strip() or lines[1].strip():
        return text, None, []
    body = lines[2:]
    findings = None
    # Findings are one line on their own. More lines than that could be a list, which joining would
    # spoil, and two spaces make a row.
    if body[0].strip() and "  " not in body[0] and not "".join(body[1:2]).strip():
        findings, body = body[0], body[2:]
    rows = []
    seen = set()
    for line in body:
        label, _, value = line.partition("  ")
        label, value = label.strip(), value.strip()
        # Swift identifies rows by the pair and considers equivalent Unicode spellings equal.
        key = (unicodedata.normalize("NFC", label), unicodedata.normalize("NFC", value))
        if not label or not value or label.casefold() in APP_FACTS or key in seen:
            return text, None, []
        seen.add(key)
        rows.append({"label": label, "value": value})
    return lines[0], findings, rows


def _detail(item: dict[str, Any], facts: list[tuple[str, Any]]) -> dict[str, Any]:
    """Keep the loop's rows separate from the app's own facts for link handling on the web."""
    headline, findings, progress = _update(item["summary"])
    return {
        **item,
        "summary": headline,
        "findings": findings,
        "progress": progress,
        "lines": [{"label": k, "value": v} for k, v in facts if v],
    }


def run_detail(row: Any, at: dt.datetime, tz: str) -> dict[str, Any]:
    """One run in full: the list row plus its facts, saved state and Report as blocks."""
    item = run_item(row, at, tz)
    facts = [
        (item["started_label"], item["started_text"]),
        ("Finished", _when(row["finished"], tz)),
        ("Took", item["took_text"]),
        ("Sources covered", _names(row["covered"])),
        ("Sources blocked", row["blocked"] or None),
        ("Sources not accounted for", _names(row["unaccounted"])),
        ("Note", row["note"] or None),
        ("Model", row["model"] or None),
    ]
    return {
        **_detail(item, facts),
        "finished_at": _iso(row["finished"]),
        "open_loop_label": "Open loop",
        "needs_title": NEEDS_TITLE,
        "state_title": STATE_TITLE,
        "state_rows": state_rows(row["state"]),
        "report_title": REPORT_TITLE,
        "report_blocks": markdown.plain(markdown.blocks(row["report"])),
    }


def _silence(db: DB, slug: str) -> dict[str, Any]:
    """What ``status.dropped`` reads for a loop the catalogue does not list. A refused record
    counts as one: a loop that still sends them must stay in sight."""
    row = db.one(
        "SELECT MAX(t) t FROM (SELECT MAX(at) t FROM loop_runs WHERE loop = ?"
        " UNION ALL SELECT MAX(finished) FROM loop_runs WHERE loop = ?"
        " UNION ALL SELECT last_record FROM loops WHERE slug = ?"
        " UNION ALL SELECT MAX(at) FROM price_reads WHERE loop = ?"
        " UNION ALL SELECT MAX(at) FROM record_checks WHERE loop = ?)",
        *[slug] * 5,
    )
    last = row["t"] or ""
    # Never read, or not since the loop's last record: its absence says nothing.
    listed_at, read_at = (
        dt.datetime.fromtimestamp(float(db.get(k, 0)), dt.timezone.utc).strftime(status.FORMAT)
        for k in ("catalogue_read_at", "logs_read_at")
    )
    return {"delisted": listed_at > last, "last_record": last, "read_at": read_at}


def facts(db: DB, loop: Any) -> tuple[status.Facts, Any, Any]:
    """What the freshness rule reads for one loop, with its newest finish and newest run. Each
    query reads from the newest row back through an index, however many runs a loop has."""
    slug = loop["slug"]
    ok = db.one(
        "SELECT finished t FROM loop_runs WHERE loop = ? AND outcome IN ('changed', 'nothing')"
        " ORDER BY finished DESC LIMIT 1",
        slug,
    )
    start = db.one("SELECT MAX(started) t FROM loop_runs WHERE loop = ?", slug)
    age = db.one(
        "SELECT max_age_s FROM loop_runs WHERE loop = ? AND max_age_s > 0"
        " ORDER BY MAX(started, finished) DESC LIMIT 1",
        slug,
    )
    finish = db.one(
        "SELECT * FROM loop_runs WHERE loop = ? AND finished != '' ORDER BY finished DESC, id DESC LIMIT 1",
        slug,
    )
    newest = db.one(
        "SELECT * FROM loop_runs WHERE loop = ? AND missed = 0 ORDER BY at DESC, id DESC LIMIT 1",
        slug,
    )
    still = newest is not None and newest["started"] and not newest["finished"]
    found = status.Facts(
        first_seen=loop["first_seen"],
        last_ok=(ok["t"] if ok else "") or "",
        last_start=(start["t"] if start else "") or "",
        retired_at=loop["retired_at"],
        max_age_s=age["max_age_s"] if age else 0,
        outcome=finish["outcome"] if finish else "",
        open_started=newest["started"] if still else "",
        open_max_age_s=newest["max_age_s"] if still else 0,
        **({} if loop["listed"] else _silence(db, slug)),
    )
    return found, finish, newest


def schedule_text(cron: str, every_s: int) -> str | None:
    """A loop's schedule in words: the catalogue's cron line (UTC), else how often its last
    start said it runs."""
    if cron:
        return pages.schedule_words(cron, "UTC")
    return f"every {pages.duration(every_s)}" if every_s else None


def _index_time(stamp: str, at: dt.datetime, tz: str) -> str | None:
    text = _when(stamp, tz)
    if text and pages.day(stamp, tz) == pages.day(at, tz):
        return text.rsplit(", ", 1)[-1]
    return text


def loop_item(db: DB, loop: Any, at: dt.datetime, tz: str, repo: str) -> dict[str, Any]:
    """One loop as a row of the Loops page, and the head of its own page."""
    found, finish, newest = facts(db, loop)
    key = status.state(found, at)
    label, tone = word(key, STATES)
    due = None
    if loop["schedule"] and key != "retired":
        due = scheduler.next_time(loop["schedule"], "UTC", at).strftime(status.FORMAT)
    needs = finish["needs_human"] if finish is not None and key != "retired" else ""
    stamp = finish["finished"] if finish else newest["at"] if newest is not None else ""
    allowance = found.max_age_s or status.DEFAULT_MAX_AGE_S
    return {
        "slug": loop["slug"],
        "name": loop["name"],
        "path": f"/loops/{loop['slug']}",
        "purpose": loop["purpose"] or None,
        "state": key,
        "state_label": label,
        "tone": tone,
        "index_time": _index_time(stamp, at, tz),
        "last_outcome": word(finish["outcome"], OUTCOMES)[0] if finish else None,
        "last_finish_text": _when(finish["finished"], tz) if finish else None,
        "summary": (finish["summary"] if finish is not None else "") or None,
        "headline": (_update(finish["summary"])[0] if finish is not None else "") or None,
        "last_run_at": _iso(newest["at"]) if newest is not None else None,
        "last_run_text": _when(newest["at"], tz) if newest is not None else None,
        "last_run_path": f"/runs/{newest['id']}" if newest is not None else None,
        "last_success_at": _iso(found.last_ok),
        "last_success_text": _when(found.last_ok, tz),
        "allowance_text": pages.duration(allowance),
        "schedule_text": schedule_text(loop["schedule"], newest["every_s"] if newest else 0),
        "next_due_at": due,
        "next_due_text": _when(due, tz) if due else None,
        "prompt_label": OPEN_PROMPT,
        "prompt_url": catalogue.prompt_url(repo, loop["slug"]) if repo and loop["listed"] else None,
        "needs_human": needs or None,
        "needs_at": _iso(finish["finished"]) if needs else None,
        "needs_text": _when(finish["finished"], tz) if needs else None,
        "needs_path": f"/runs/{finish['id']}" if needs else None,
        "needs_run_id": finish["id"] if needs else None,
        "needs_report_revision": report_revision(finish) if needs else None,
        "needs_label": OPEN_RUN,
    }


def loops(db: DB, at: dt.datetime, tz: str, repo: str) -> dict[str, Any]:
    """Every loop: those still going by name, then the retired ones."""
    items = [loop_item(db, row, at, tz, repo) for row in db.all(f"SELECT * FROM loops {BY_NAME}")]
    live = [i for i in items if i["state"] != "retired"]
    return {
        "count_text": pages.count(len(live), "loop"),
        "items": live,
        "retired_title": RETIRED_TITLE,
        "retired": [i for i in items if i["state"] == "retired"],
        "empty_title": LOOPS_EMPTY[0],
        "empty_text": LOOPS_EMPTY[1],
    }


def needs(db: DB, at: dt.datetime, tz: str, repo: str) -> dict[str, Any]:
    """One item per loop whose newest finish asked for a person. A retired loop asks nothing."""
    items = [i for i in loops(db, at, tz, repo)["items"] if i["needs_human"]]
    return {
        "title": NEEDS_TITLE,
        "count": len(items),
        "count_text": pages.count(len(items), "loop") if items else NEEDS_EMPTY[0],
        "items": items,
        "empty_title": NEEDS_EMPTY[0],
        "empty_text": NEEDS_EMPTY[1],
    }


def checked(answer: dict[str, Any], last: float, state: str, running: bool) -> dict[str, Any]:
    """Only a recent read of the log store can establish a quiet day."""
    if state == "healthy":
        empty = not (answer.get("items") or answer.get("attention") or answer.get("updates"))
        check = api.coverage(
            answer["empty_title"] if empty else "Loop records are up to date",
            tone="ok",
            text=answer["empty_text"] if empty else None,
            last_success=last,
            action=("Open Loops", "/loops"),
        )
    else:
        title, text = {
            "waiting": ("Waiting for the first read", "Loop records have not been read yet."),
            "reading": ("Reading loop records", "The latest read is still in progress."),
            "failed": ("The last read failed", "Some loop records may be missing."),
            "partial": ("The last read was incomplete", "Some loop records may be missing."),
            "overdue": ("A read is overdue", "New requests and updates may not be here yet."),
            "no-loops": LOOPS_EMPTY,
        }[state]
        if running and state != "reading":
            text = "Reading again now. " + text
        check = api.coverage(
            title,
            tone=(
                "bad"
                if state == "failed"
                else "warn" if state in ("partial", "overdue") else "plain"
            ),
            text=text,
            last_success=last,
            action=("Open Reads", "/reads"),
        )
        # Older apps still read these words when the list is empty.
        answer.update(empty_title=title, empty_text=text)
        if answer.get("count") == 0:
            answer["count_text"] = title
    return {**answer, "coverage": check}


def _refused(db: DB, slug: str) -> Any:
    """The loop's newest record that was not taken for its signature (signed.py), until a later
    one is taken. A loop whose records are refused must not look like one with nothing to say."""
    return db.one(
        "SELECT at, reason FROM record_checks WHERE loop = ? AND result = 'refused' AND at >="
        " (SELECT coalesce(MAX(at), '') FROM record_checks WHERE loop = ? AND result != 'refused')"
        " ORDER BY at DESC, event LIMIT 1",
        slug,
        slug,
    )


def _attention(db: DB, loop: Any, at: dt.datetime, finish: Any, newest: Any, state: str):
    """Keep an outstanding request visible even while the next run is in progress."""
    if finish and finish["needs_human"]:
        return finish, (NEEDS_TITLE, "warn"), finish["needs_human"]
    missed = db.one(
        "SELECT id, at, finished, report FROM loop_runs WHERE loop = ? AND missed = 1 AND at > ?"
        " ORDER BY at DESC, id DESC LIMIT 1",
        loop["slug"],
        newest["at"] if newest else "",
    )
    if missed:
        return missed, OUTCOMES["missed"], MISSED
    if (
        newest
        and newest["started"]
        and not newest["finished"]
        and outcome(newest, at) == "unfinished"
    ):
        return newest, OUTCOMES["unfinished"], "This run did not finish in time."
    if finish and finish["outcome"] in ("failed", "partial"):
        return finish, OUTCOMES[finish["outcome"]], _update(finish["summary"])[0]
    if state == "stale":
        return None, STATES[state], "No successful run within the expected time."
    refused = _refused(db, loop["slug"])
    if refused:
        row = {"id": None, "finished": refused["at"], "at": refused["at"], "report": ""}
        return row, NOT_TAKEN, f"A record with this loop's name was not taken: {refused['reason']}."
    return None


def today(db: DB, at: dt.datetime, tz: str) -> dict[str, Any]:
    """One row per live loop. Current problems take precedence over today's news."""
    attention: list[dict[str, Any]] = []
    updates: list[dict[str, Any]] = []
    for loop in db.all("SELECT * FROM loops ORDER BY slug"):
        found, finish, newest = facts(db, loop)
        state = status.state(found, at)
        if state == "retired":
            continue
        issue = _attention(db, loop, at, finish, newest, state)
        if issue:
            row, (label, tone), summary = issue
            target = attention
        else:
            # A later quiet check can resolve a request without erasing the news.
            row = db.one(
                "SELECT id, finished, summary, report FROM loop_runs WHERE loop = ?"
                " AND outcome = 'changed' AND finished <= ?"
                " ORDER BY finished DESC, id DESC LIMIT 1",
                loop["slug"],
                at.strftime(status.FORMAT),
            )
            if not row or pages.day(row["finished"], tz) != pages.day(at, tz):
                continue
            label, tone = OUTCOMES["changed"]
            summary = _update(row["summary"])[0]
            target = updates
        stamp = (row["finished"] or row["at"]) if row else found.last_ok or found.first_seen
        target.append(
            {
                "slug": loop["slug"],
                "name": loop["name"],
                "run_id": row["id"] if row else None,
                "report_revision": report_revision(row) if row else None,
                "badge_label": label,
                "tone": tone,
                "summary": summary or None,
                "at": stamp,
                "time_text": _index_time(stamp, at, tz),
            }
        )
    return {
        "title": "Today",
        "attention_title": "Needs attention",
        "attention": sorted(attention, key=lambda i: i["at"], reverse=True),
        "updates_title": "To read",
        "updates": sorted(updates, key=lambda i: i["at"], reverse=True),
        "empty_title": "All caught up",
        "empty_text": "No new updates today and nothing needs attention.",
    }


def loop_detail(item: dict[str, Any]) -> dict[str, Any]:
    """The last update and the label and value rows on a loop's own page."""
    rows = [
        ("Purpose", item["purpose"]),
        ("Schedule", item["schedule_text"]),
        ("Next due", item["next_due_text"]),
        ("Last run", item["last_run_text"]),
        ("Last success", item["last_success_text"]),
        ("Allowed between successes", item["allowance_text"]),
    ]
    return _detail(item, rows)


def runs_empty(loop: str = "", kind: str = "", q: str = "") -> tuple[str, str]:
    """The title and sentence of a list of runs with nothing in it."""
    if q:
        return f"No runs match “{q}”", "Try fewer words, or another filter."
    if loop or kind:
        return "No runs match", "No run meets this filter."
    return RUNS_EMPTY


# What a run's row says of its outcome, in SQL, for the search: as outcome() and run_item() word
# it, and running by the rule in status.running().
SHOWN = f"""CASE WHEN missed THEN '{OUTCOMES["missed"][0]} {MISSED}'
 WHEN finished = '' AND unixepoch(?) - unixepoch(started)
  < coalesce(nullif(max_age_s, 0), {status.DEFAULT_MAX_AGE_S}) THEN '{OUTCOMES["running"][0]}'
 WHEN finished = '' OR outcome = '' THEN '{OUTCOMES["unfinished"][0]}'
 {" ".join(f"WHEN outcome = '{key}' THEN '{label}'" for key, (label, _) in OUTCOMES.items())}
 ELSE outcome END"""


def one_run(db: DB, where: str, *args: Any) -> Any:
    """A run's row with its loop's name, for ``run_detail``; ``where`` is this app's own SQL."""
    return db.one(
        f"SELECT loop_runs.*, name loop_name FROM {NAMED_RUNS} WHERE {where}", *args
    )  # nosec B608


def run_filter(at: dt.datetime, loop: str, kind: str, q: str = "") -> tuple[str, tuple]:
    """The SQL condition for the Runs filters, its values bound. An outcome that is not a
    choice matches nothing, so a page never shows everything under a filter it ignored."""
    conds, args = [], []
    if loop:
        conds.append("loop = ?")
        args.append(loop)
    if kind:
        conds.append(FILTER.get(kind, "0"))
    if q:
        conds.append(f"found(?, loop, name, {SHOWN}, summary, needs_human, note)")
        args += [q, at.strftime(status.FORMAT)]
    return " AND ".join(conds), tuple(args)


def run_list(  # pylint: disable=too-many-arguments
    db: DB,
    at: dt.datetime,
    tz: str,
    page: int,
    loop: str = "",
    kind: str = "",
    q: str = "",
    clamp: bool = False,
) -> dict:
    """One page of runs, newest first: ``items``, ``total`` and ``page``. With ``clamp`` a
    page past the end is the last page (a web page); without, it is empty (the phone)."""
    cond, args = run_filter(at, loop, kind, q)
    where = f" WHERE {cond}" if cond else ""
    total = db.one(f"SELECT COUNT(*) n FROM {NAMED_RUNS}{where}", *args)["n"]  # nosec B608
    if clamp:
        page = pages.pager(page, PER_PAGE, total).page
    rows = db.all(
        f"SELECT loop_runs.*, name loop_name FROM {NAMED_RUNS}{where} ORDER BY at DESC, id DESC LIMIT ? OFFSET ?",  # nosec B608
        *args,
        PER_PAGE,
        (page - 1) * PER_PAGE,
    )
    items = [run_item(r, at, tz) for r in rows]
    for item in items:
        item["summary"], _, _ = _update(item["summary"])
    return {
        "items": items,
        "total": total,
        "page": page,
        "count_text": pages.count(total, "run", sep=True),
    }


def filters(db: DB, loop: str, kind: str) -> dict[str, Any]:
    """The Runs filters as a phone or a form draws them: each choice's value and label."""
    loops_by_name = db.all(f"SELECT slug, name FROM loops {BY_NAME}")
    return {
        "loop": {
            "label": "Loop",
            "blank": "All loops",
            "current": loop,
            "choices": [{"value": r["slug"], "label": r["name"]} for r in loops_by_name],
        },
        "outcome": {
            "label": "Outcome",
            "blank": "Any outcome",
            "current": kind,
            "choices": [{"value": k, "label": OUTCOMES[k][0]} for k in FILTER],
        },
    }
