"""Invented loops and their records, as the log store would answer them. The tests and the
local demo (``scripts/demo.py``) store the same set, through the app's own ``sweep.store``."""

import json

from loops import sweep

NOW = "2026-01-02T12:00:00Z"
REPORT = """# Disk health

Checked **4 disks** on `store-1`. One is *close* to its limit.

## Findings

- `sda`: fine
- `sdd`: 91% full, growing about 1% a day

| Disk | Used | Trend |
|------|-----:|-------|
| sda  | 42%  | flat  |
| sdd  | 91%  | +1%/day |

1. Free space on `sdd`
2. Re-run the check

```
/dev/sdd  3.6T  3.3T  0.3T  91% /srv/store
```

See [the runbook](https://example.test/runbook) <b>before</b> deleting anything.
"""
# The three parts of an update: a headline, its findings and its rows.
UPDATE = """sdd is at 91%: warned once.

It grows about 1% a day, so it fills in nine days. The other three disks have plenty of room, and the overnight self-tests found no errors.

Fullest  sdd 91% · sda 42%
Self-tests  4 of 4 passed"""
STATE = '{"cursor": "2026-01-02", "disks": {"sda": 42, "sdd": 91}, "warned": ["sdd"], "retries": 0}'
CATALOGUE = {
    "disk-health": {"schedule": "0 */6 * * *", "purpose": "Watch disk space and SMART health."},
    "mail-poll": {
        "name": "Mail filing",
        "schedule": "*/15 * * * *",
        "purpose": "File new mail and flag what needs a reply.",
    },
    "cert-watch": {"name": "Certificate watch", "schedule": "0 7 * * *", "purpose": ""},
    "backup-check": {"schedule": "", "purpose": "Check last night's backups finished."},
    "link-audit": {"schedule": "0 5 * * 1", "purpose": "Find dead links in the notes."},
}


def start(loop, run, time, every, max_age, sources="a,b"):
    return {
        "_time": time,
        "_msg": "start",
        "loop": loop,
        "event": "start",
        "run": run,
        "sources": sources,
        "every_s": str(every),
        "max_age_s": str(max_age),
        "session": "session-" + run,
        "setup": "v12",
    }


def finish(loop, run, time, outcome, summary, max_age, duration, **more):
    rec = {
        "_time": time,
        "_msg": summary,
        "loop": loop,
        "event": "finish",
        "run": run,
        "outcome": outcome,
        "sources": "a,b",
        "covered": "a,b",
        "max_age_s": str(max_age),
        "duration_s": str(duration),
        "session": "session-" + run,
        "model": "model-large",
    }
    return {**rec, **more}


RECORDS = [
    # disk-health: every 6 hours, healthy, its newest run asks for a person and left a report.
    start("disk-health", "1767312000-11", "2026-01-02T00:00:02Z", 21600, 43800),
    finish(
        "disk-health",
        "1767312000-11",
        "2026-01-02T00:03:10.123456789Z",
        "nothing",
        "All four disks healthy.",
        43800,
        188,
    ),
    start("disk-health", "1767333600-12", "2026-01-02T06:00:01Z", 21600, 43800),
    finish(
        "disk-health",
        "1767333600-12",
        "2026-01-02T06:04:31Z",
        "changed",
        UPDATE,
        43800,
        270,
        needs_human="Free space on sdd or approve a bigger disk.\nIt fills in about nine days.",
        state=STATE,
    ),
    {
        "_time": "2026-01-02T06:04:33Z",
        "_msg": "report",
        "loop": "disk-health",
        "event": "report",
        "run": "1767333600-12",
        "report": REPORT,
    },
    # mail-poll: every 15 minutes, its newest run failed but a success is still in allowance.
    start("mail-poll", "1767353400-21", "2026-01-02T11:30:00Z", 900, 2400, "inbox,calendar"),
    finish(
        "mail-poll",
        "1767353400-21",
        "2026-01-02T11:31:05Z",
        "changed",
        "Filed 3 messages, 1 flagged for a reply.",
        2400,
        65,
    ),
    start("mail-poll", "1767354300-22", "2026-01-02T11:45:00Z", 900, 2400, "inbox,calendar"),
    finish(
        "mail-poll",
        "1767354300-22",
        "2026-01-02T11:45:40Z",
        "failed",
        "Mailbox refused the sign-in.",
        2400,
        40,
        covered="",
        blocked="inbox: sign-in refused; calendar: not reached",
        unaccounted="",
        note="downgraded from changed: blocked sources",
    ),
    # cert-watch: daily, no success for three days, so stale; one scheduled time had no start.
    start("cert-watch", "1767078000-31", "2025-12-30T07:00:00Z", 86400, 173400),
    finish(
        "cert-watch",
        "1767078000-31",
        "2025-12-30T07:02:00Z",
        "nothing",
        "No certificate expires within 30 days.",
        173400,
        120,
    ),
    {
        "_time": "2026-01-01T07:30:00Z",
        "_msg": "missed",
        "loop": "cert-watch",
        "event": "missed",
        "due": "2026-01-01T07:00:00Z",
    },
    start("cert-watch", "1767337200-32", "2026-01-02T07:00:00Z", 86400, 173400),
    finish(
        "cert-watch",
        "1767337200-32",
        "2026-01-02T07:01:00Z",
        "partial",
        "Read 5 of 6 hosts.",
        173400,
        60,
        covered="a",
        unaccounted="b",
    ),
    # backup-check: started two minutes ago, still going.
    start("backup-check", "1767355080-41", "2026-01-02T11:58:00Z", 86400, 173400),
    # feed-digest: ran once, then retired.
    start("feed-digest", "1766732400-51", "2025-12-26T07:00:00Z", 86400, 173400),
    finish(
        "feed-digest",
        "1766732400-51",
        "2025-12-26T07:05:00Z",
        "changed",
        "Sent the last digest.",
        173400,
        300,
    ),
    {
        "_time": "2025-12-27T09:00:00Z",
        "_msg": "retired",
        "loop": "feed-digest",
        "event": "retire",
        "run": "1766826000-52",
    },
]


def prices(loop, read_at, rows, complete="true", source="Example Motors"):
    """One read of a source's prices; the log store hands every field back as text."""
    items = [
        {"url": f"https://motors.example/{key}", "title": title, "detail": detail, "price": price}
        for key, title, detail, price in rows
    ]
    return {
        "_time": read_at,
        "_msg": "prices",
        "loop": loop,
        "event": "prices",
        "source": source,
        "read_at": read_at,
        "complete": complete,
        "money": "£",
        "mark": "20500",
        "mark_label": "Your order",
        "items": json.dumps(items),
    }


CAR_A = ("a", "Estate, blue", "North Motors, Leeds")
CAR_B = ("b", "Estate, red", "South Motors, York")
CAR_C = ("c", "Saloon, grey", "West Motors, Bath")
CAR_D = ("d", "Saloon, white", "East Motors, Ely")
# Not part of RECORDS: a loop that follows prices, for prices' own tests and the demo.
PRICES = [
    prices(
        "car-prices", "2025-12-30T07:00:00Z", [(*CAR_A, 21000), (*CAR_B, 20000), (*CAR_C, 22000)]
    ),
    prices(
        "car-prices", "2025-12-31T07:00:00Z", [(*CAR_A, 20750), (*CAR_B, 20000), (*CAR_C, 22000)]
    ),
    prices("car-prices", "2026-01-01T07:00:00Z", [(*CAR_A, 20250), (*CAR_C, 22500)]),
    prices(
        "car-prices", "2026-01-02T07:00:00Z", [(*CAR_A, 20250), (*CAR_C, 22500), (*CAR_D, 19950)]
    ),
]


def seed(db):
    """The records and the catalogue above, plus one good read in the app's own ledger."""
    sweep.store(db, RECORDS)
    sweep.store_catalogue(db, CATALOGUE)
    db.run(
        "INSERT INTO runs (id, started, finished, status, trigger, listings)"
        " VALUES (1, '2026-01-02 11:55:00', '2026-01-02 11:55:02', 'success', 'schedule', 19)"
    )
    db.run("INSERT INTO run_sources VALUES (1, 'catalogue', 5, NULL, 1.2, 0)")
    db.run("INSERT INTO run_sources VALUES (1, 'loop records', 14, NULL, 0.4, 0)")
