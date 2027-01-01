"""The Reports page: each section's figures on a small invented set of loops, and its empty
words. ``fixtures/phone/reports.json`` is the phone's exact answer to the same data.

To accept a deliberate change: delete the file, run once, format it with Prettier, read it,
commit it."""

import datetime as dt
import json

import pytest
from fastapi.testclient import TestClient
from loops import reports, status, view
from loops.db import open_db
from loops.web import create_app

from . import data
from .conftest import HOST
from .test_phone import FIXTURES

NOW = status.moment(data.NOW)  # Friday 2 January 2026, 12:00
# One run a day at 06:00 from the day given, a letter for each: c changed, n nothing, p partial,
# f failed, m missed, u no finish, z nothing with no time recorded; a capital also asked for a
# person. A space ends a week (Sunday), so the weeks can be counted by eye.
LOOPS = [  # slug, name, first day, seconds a run took, its runs
    ("disk-health", "Disk health", "2025-12-03", 120, "nnfnn nnCnnmn nfnnCnn nnnmmnn nncnu"),
    ("mail-poll", "Mail filing", "2025-12-08", 1800, "CcPcccc ccfcCcc cccccpc cCczc"),
    ("cert-watch", "Certificate watch", "2025-12-15", 30, "nnnnnnn nnnunnn nnnnn"),
    ("backup-check", "Backup check", "2025-12-29", 600, "ncNmn"),
    # retired on the 20th, after its last start: in no figure, whatever it did
    ("link-audit", "Link audit", "2025-12-08", 60, "fffffff fffff"),
    ("new-loop", "New loop", "2026-01-02", 60, "u"),  # its first run is still going: none due yet
]
OUTCOME = {"c": "changed", "n": "nothing", "p": "partial", "f": "failed", "z": "nothing"}


def add(db, slug, day, letter, took=60):
    """One run of ``slug`` due at 06:00 on ``day``."""
    at = f"{day}T06:00:00Z"
    if letter == "m":
        db.run(
            "INSERT INTO loop_runs (loop, run, at, missed) VALUES (?, ?, ?, 1)",
            *(slug, f"missed-{at}", at),
        )
        return
    kind = OUTCOME.get(letter.lower(), "")
    db.run(
        "INSERT INTO loop_runs (loop, run, at, started, finished, outcome, needs_human,"
        " duration_s, max_age_s) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 86400)",
        *(slug, f"run-{day}", at, at, f"{day}T06:30:00Z" if kind else "", kind),
        *("Look at this." if letter.isupper() else "", took if kind and letter != "z" else 0),
    )


def seed(db):
    for slug, name, first, took, letters in LOOPS:
        retired = "2025-12-20T00:00:00Z" if slug == "link-audit" else ""
        db.run(
            "INSERT INTO loops (slug, name, first_seen, retired_at, listed) VALUES (?, ?, ?, ?, 1)",
            *(slug, name, f"{first}T06:00:00Z", retired),
        )
        for i, letter in enumerate(letters.replace(" ", "")):
            day = dt.date.fromisoformat(first) + dt.timedelta(days=i)
            add(db, slug, day.isoformat(), letter, took)


@pytest.fixture
def blank(settings, monkeypatch):
    monkeypatch.setattr(view, "now", lambda: NOW)
    s = settings(LOOPS_PUBLIC_URL=f"https://{HOST}")
    return s, open_db(s.common.db_path)


@pytest.fixture
def seeded(blank):
    seed(blank[1])
    return blank


def built(db):
    with db.tx() as con:
        return reports.build(con, now=NOW)


def section(db, title):
    return next(s for s in built(db) if s["title"] == title)


def drawn(one):
    """What a section has to draw, whatever its kind."""
    if one["kind"] == "trend":
        return [p for panel in one["panels"] for p in panel["points"]]
    return one["items"] if one["kind"] == "stats" else one["rows"]


def rows(one):
    return [(r["label"], r["text"]) for r in one["rows"]]


def test_the_tiles_add_up_the_loops_that_still_run(seeded):
    one = section(seeded[1], "Runs")
    assert [(i["label"], i["value"], i["note"]) for i in one["items"]] == [
        ("Runs due", "80", "4 loops"),  # the run still going on the 2nd is not due yet
        ("Succeeded", "88%", "70 of 80 due"),
        ("Changed something", "35%", "26 of 75 finished"),
        ("Needed you", "7", "9% of finished runs"),
        ("Failed or missed", "7", "3 failed, 4 missed"),
        ("Agent time", "14 h", "74 runs timed"),  # 14 h 13 min: a tile keeps to whole hours
    ]
    assert one["note"] == (
        "Runs due since Wed 3 Dec 2025, in loops that still run: this week and at most 12 whole"
        " weeks before it. 1 retired loop is left out of every figure here."
    )


def test_reliability_is_the_share_of_due_runs_that_succeeded(seeded):
    one = section(seeded[1], "Reliability per loop")
    assert rows(one) == [
        ("Disk health", "83% · 25 of 30"),
        ("Mail filing", "88% · 23 of 26"),
        ("Certificate watch", "95% · 18 of 19"),  # its run with no finish counts against it
    ]
    assert [r["share"] for r in one["rows"]] == [0.833, 0.885, 0.947]
    assert one["note"].endswith("1 loop with fewer than 10 runs due is left out.")


def test_a_loop_that_finds_nothing_comes_first(seeded):
    one = section(seeded[1], "Which loops find something")
    assert rows(one) == [
        ("Certificate watch", "0% · 0 of 18"),
        ("Disk health", "11% · 3 of 27"),
        ("Mail filing", "85% · 22 of 26"),
    ]
    assert one["note"].endswith("1 loop with fewer than 10 finished runs is left out.")


def test_the_loops_that_asked_for_a_person_most(seeded):
    one = section(seeded[1], "Which loops need you most")
    assert rows(one) == [
        ("Mail filing", "4 of 26"),
        ("Disk health", "2 of 27"),
        ("Backup check", "1 of 4"),
    ]
    assert [r["share"] for r in one["rows"]] == [1.0, 0.5, 0.25]  # against the most
    assert one["note"].endswith("1 loop asked for nothing.")


def test_agent_time_says_how_many_runs_have_none_recorded(seeded):
    one = section(seeded[1], "Agent time per loop")
    assert rows(one) == [
        ("Mail filing", "12 h 30 min · 25 runs"),
        ("Disk health", "54 min · 27 runs"),
        ("Backup check", "40 min · 4 runs"),
        ("Certificate watch", "9 min · 18 runs"),
    ]
    assert one["note"].endswith("1 finished run has no time recorded and is left out.")


def test_agent_time_each_week_is_in_hours_over_the_whole_weeks(seeded):
    (panel,) = section(seeded[1], "Agent time each week")["panels"]
    # the week the records begin and the week in progress are part weeks
    assert [(p["at"], p["value"]) for p in panel["points"]] == [
        ("2025-12-08", 3.7),
        ("2025-12-15", 3.7917),
        ("2025-12-22", 3.7167),
    ]
    assert panel["points"][-1]["label"] == "Week of 22 Dec 2025 · 3 h 43 min · 18 runs"
    assert panel["sentence"] == (
        "3 h 43 min in the last whole week, against 3 h 47 min in the week before."
    )
    # the one run with no time is in the week in progress, which the chart does not show
    note = section(seeded[1], "Agent time each week")["note"]
    assert note.endswith(" Every finished run has its time recorded.")


def test_a_week_says_which_of_its_runs_have_no_time(seeded):
    _, db = seeded
    add(db, "backup-check", "2025-12-23", "z")
    one = section(db, "Agent time each week")
    assert one["panels"][0]["points"][-1]["label"] == (
        "Week of 22 Dec 2025 · 3 h 43 min · 18 runs · 1 more with no time recorded"
    )
    assert one["note"].endswith(" 1 finished run has no time recorded and is left out.")


def test_failed_and_missed_runs_are_counted_in_whole_weeks(seeded):
    failed, missed = section(seeded[1], "Failed and missed runs each week")["panels"]
    assert (failed["title"], [p["value"] for p in failed["points"]]) == ("Failed", [0, 2, 0])
    assert (missed["title"], [p["value"] for p in missed["points"]]) == ("Missed", [1, 0, 2])
    assert failed["points"][0]["at"] == "2025-12-08"  # not the part week the records begin in
    assert missed["sentence"] == "2 runs in the last whole week, against 0 in the week before."


def test_a_retired_loop_does_not_say_when_counting_began(seeded):
    _, db = seeded
    add(db, "link-audit", "2025-11-03", "f")  # older than any run of a loop that still runs
    failed = section(db, "Failed and missed runs each week")["panels"][0]
    assert [p["at"] for p in failed["points"]] == ["2025-12-08", "2025-12-15", "2025-12-22"]
    assert section(db, "Runs")["note"].startswith("Runs due since Wed 3 Dec 2025,")


def test_a_section_draws_ten_loops_and_says_the_rest_in_its_note(blank):
    _, db = blank
    for i in range(12):  # twelve runs each: the first i partial and asking, a minute longer each
        db.run(
            "INSERT INTO loops (slug, name, listed) VALUES (?, ?, 1)",
            f"loop-{i:02}",
            f"Loop {i:02}",
        )
        for n in range(12):
            add(db, f"loop-{i:02}", f"2025-12-{15 + n}", "P" if n < i else "n", 60 * (i + 1))
    low, finds, asks, time = built(db)[1:5]
    assert [len(one["rows"]) for one in (low, finds, asks, time)] == [10] * 4
    assert rows(low)[0] == ("Loop 11", "8% · 1 of 12") and rows(low)[-1][0] == "Loop 02"
    assert low["note"].endswith(" The 10 lowest of 12 loops are shown.")
    assert finds["note"].endswith(" The 10 lowest of 12 loops are shown.")
    assert rows(asks)[0] == ("Loop 11", "11 of 12")
    assert asks["note"].endswith(
        " 1 more loop asked 1 time between them. 1 loop asked for nothing."
    )
    assert rows(time)[0] == ("Loop 11", "2 h 24 min · 12 runs")
    assert " 2 more loops took 36 min between them." in time["note"]


def test_a_finish_with_no_outcome_still_has_its_request_and_its_time(blank):
    _, db = blank
    db.run("INSERT INTO loops (slug, name, listed) VALUES ('odd-loop', 'Odd loop', 1)")
    add(db, "odd-loop", "2025-12-30", "C", 90)
    db.run("UPDATE loop_runs SET outcome = ''")  # the Runs page calls it No finish
    tiles = {i["label"]: (i["value"], i.get("note")) for i in section(db, "Runs")["items"]}
    assert tiles["Succeeded"] == ("0%", "0 of 1 due")
    db.run("UPDATE loop_runs SET outcome = 'running'")  # a finish may name any outcome
    assert section(db, "Runs")["items"][0]["value"] == "1"  # it has finished, so it was due
    assert tiles["Needed you"] == ("1", "100% of finished runs")
    assert tiles["Agent time"] == ("1 min", "1 run timed")


def test_the_clock_may_be_in_any_zone(seeded):
    east = NOW.astimezone(dt.timezone(dt.timedelta(hours=9)))
    with seeded[1].tx() as con:
        assert reports.build(con, now=east) == built(seeded[1])


def test_a_run_outside_the_twelve_weeks_and_this_one_is_in_no_figure(seeded):
    _, db = seeded
    add(db, "disk-health", "2025-10-05", "f")  # the Sunday before the first of the twelve weeks
    add(db, "disk-health", "2026-01-03", "m")  # dated tomorrow: not due yet
    tiles = {i["label"]: i["value"] for i in section(db, "Runs")["items"]}
    assert tiles["Runs due"] == "80" and tiles["Failed or missed"] == "7"
    assert section(db, "Runs")["note"].startswith("Runs due since Mon 6 Oct 2025,")
    failed = section(db, "Failed and missed runs each week")["panels"][0]
    assert len(failed["points"]) == 12 and failed["points"][0]["at"] == "2025-10-06"


def test_a_loop_the_catalogue_dropped_is_left_out_like_a_retired_one(blank):
    _, db = blank
    db.run("INSERT INTO loops (slug, name, listed) VALUES ('old-loop', 'Old loop', 0)")
    add(db, "old-loop", "2025-11-20", "c")
    assert section(db, "Runs")["items"][0]["value"] == "1"
    read = NOW.timestamp()  # both read since, and it has been silent for more than 28 days
    db.put("catalogue_read_at", read)
    db.put("logs_read_at", read)
    assert drawn(section(db, "Runs")) == []


def test_an_empty_database_says_so_in_every_section(blank):
    s, db = blank
    sections = built(db)
    assert len(sections) == 7 and [drawn(one) for one in sections] == [[]] * 7
    page = TestClient(create_app(s, db), base_url=f"https://{HOST}").get("/reports")
    assert page.status_code == 200
    for one in sections:
        assert one["empty"] != "Nothing to show yet." and one["empty"] in page.text


def test_the_page_has_its_tab_and_the_phone_is_sent_the_same_sections(seeded):
    s, db = seeded
    c = TestClient(create_app(s, db), base_url=f"https://{HOST}")
    page = c.get("/reports")
    assert page.status_code == 200
    assert page.text.index('href="/runs"') < page.text.index('href="/reports"')
    assert page.text.index('href="/reports"') < page.text.index('href="/reads"')
    marked = page.text[page.text.index('aria-current="page"') - 80 :][:200]
    assert "/reports" in marked
    assert "83% · 25 of 30" in page.text and "12 h 30 min · 25 runs" in page.text
    sent = c.get("/api/v1/reports").json()
    assert dt.datetime.fromisoformat(sent["generated"])
    assert sent["sections"] == built(db)
    sent["generated"] = data.NOW
    file = FIXTURES / "reports.json"
    if not file.exists():
        file.write_text(json.dumps(sent, indent=2, ensure_ascii=False) + "\n", "utf-8")
    assert sent == json.loads(file.read_text("utf-8"))
