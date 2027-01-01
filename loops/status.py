"""Whether a loop is fresh, judged as the recorder's own ``status`` command and the stale
alert judge it: only ``changed`` and ``nothing`` are successes; a loop is stale when its last
success (or, with none, its first record) is older than its allowance, ``max_age_s`` from its
newest record that names one; a retire record newer than the last start ends the loop. Both look
back 28 days, so a loop with no record in that time is gone from them; here it has ended too, once
the catalogue no longer has it.
Pure functions over stored times (``2026-01-02T07:00:00Z``), so they are tested on their own."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

SUCCESS = ("changed", "nothing")
DEFAULT_MAX_AGE_S = 86400  # for a loop whose records name no allowance
LOOKBACK_S = 28 * 86400  # how far back the recorder's status and the stale alert look
FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def stamp(text: object) -> str:
    """A record's time as stored: UTC, whole seconds; "" for anything that is not a time."""
    if not isinstance(text, str):
        return ""
    try:
        # Fractions go first: the log store writes up to nine digits of them.
        at = dt.datetime.fromisoformat(re.sub(r"\.\d+", "", text.strip()).replace("Z", "+00:00"))
        if at.tzinfo is None:
            at = at.replace(tzinfo=dt.timezone.utc)
        return at.astimezone(dt.timezone.utc).strftime(FORMAT)
    except (ValueError, OverflowError):  # OverflowError: in UTC it is outside the calendar
        return ""


def moment(text: str) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(text, FORMAT).replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


@dataclass(frozen=True)
class Facts:
    """What is stored about one loop. Times are stored stamps, "" when there is none."""

    first_seen: str = ""  # its oldest record of any kind
    last_ok: str = ""  # its newest finish that was a success
    last_start: str = ""
    retired_at: str = ""
    max_age_s: int = 0
    outcome: str = ""  # of its newest finish
    open_started: str = ""  # the start of its newest run, when that run has no finish
    open_max_age_s: int = 0
    delisted: bool = False  # the catalogue was read after its last record and does not have it
    last_record: str = ""  # its newest record of any kind; read only for a loop not listed
    read_at: str = ""  # the last good read of the log store: silence is known up to here


def retired(f: Facts) -> bool:
    return bool(f.retired_at) and f.retired_at >= f.last_start


def dropped(f: Facts) -> bool:
    """Whether a loop deleted from the catalogue without a retire record has been silent for longer
    than the recorder looks back. Judged at the last good read, not now: while the log store
    cannot be read, a loop with no new record is not known to be silent."""
    last, read = moment(f.last_record), moment(f.read_at)
    if not f.delisted or last is None or read is None:
        return False
    return (read - last).total_seconds() > LOOKBACK_S


def stale(f: Facts, now: dt.datetime) -> bool:
    since = moment(f.last_ok or f.first_seen)
    if since is None:
        return False  # no record at all: nothing to be late
    return (now - since).total_seconds() > (f.max_age_s or DEFAULT_MAX_AGE_S)


def running(started: str, max_age_s: int, now: dt.datetime) -> bool:
    """A start with no finish is a run still going until its allowance has passed."""
    at = moment(started)
    return at is not None and (now - at).total_seconds() < (max_age_s or DEFAULT_MAX_AGE_S)


def state(f: Facts, now: dt.datetime) -> str:
    """``retired``, ``new`` (no record yet), ``running``, ``stale``, ``failed``, ``partial``
    or ``ok``, the first that applies."""
    if retired(f) or dropped(f):
        return "retired"
    if not f.first_seen:
        return "new"
    if running(f.open_started, f.open_max_age_s, now):
        return "running"
    if stale(f, now):
        return "stale"
    return f.outcome if f.outcome in ("failed", "partial") else "ok"
