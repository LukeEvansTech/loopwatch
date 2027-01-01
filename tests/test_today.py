"""Today keeps current issues separate from the day's most recent news."""

import datetime as dt

import pytest
from fieldkit import runs
from loops import status, sweep, view
from loops.db import open_db

from . import data


def test_current_requests_and_problems_win_over_updates(made):
    client, db, _ = made
    answer = client.get("/api/v1/today").json()
    assert [(i["slug"], i["badge_label"]) for i in answer["attention"]] == [
        ("mail-poll", "Failed"),
        ("cert-watch", "Partial"),
        ("disk-health", "Needs you"),
    ]
    assert not answer["updates"]
    item = answer["attention"][-1]
    assert item["run_id"] == 2 and item["summary"].startswith("Free space on sdd")
    # A later success clears the failure. The earlier change is still worth reading.
    sweep.store(
        db, [data.finish("mail-poll", "retry", data.NOW, "nothing", "Quiet", 2400, 30)]
    )
    answer = client.get("/api/v1/today").json()
    assert [i["run_id"] for i in answer["updates"]] == [3]
    assert [i["slug"] for i in answer["attention"]] == ["cert-watch", "disk-health"]


def test_latest_news_only_even_after_quiet_checks(settings):
    db = open_db(settings().common.db_path)
    now = status.moment(data.NOW)
    sweep.store(
        db,
        [
            data.finish(
                "daily", "1", "2026-01-02T07:00:00Z", "changed", "First", 86400, 10
            ),
            data.finish(
                "daily",
                "2",
                "2026-01-02T08:00:00Z",
                "changed",
                "Two offers\n\nNew  2",
                86400,
                10,
            ),
            data.finish(
                "daily", "3", "2026-01-02T09:00:00Z", "nothing", "Quiet", 86400, 10
            ),
            data.finish(
                "news", "1", "2026-01-02T10:00:00Z", "changed", "A bulletin", 86400, 10
            ),
            data.finish("watch", "1", data.NOW, "nothing", "Nothing new", 86400, 10),
            {
                "_time": data.NOW,
                "loop": "watch",
                "event": "report",
                "run": "1",
                "report": "Checks",
            },
            data.finish("old", "1", data.NOW, "changed", "News", 86400, 10),
            {"_time": data.NOW, "loop": "old", "event": "retire"},
        ],
    )
    answer = view.today(db, now, "UTC")
    assert not answer["attention"]
    assert [(i["slug"], i["summary"], i["time_text"]) for i in answer["updates"]] == [
        ("news", "A bulletin", "10:00"),
        ("daily", "Two offers", "08:00"),
    ]
    assert answer["updates"][1]["run_id"] == 2


def test_local_day_uses_finish_and_keeps_unresolved_issues(settings):
    db = open_db(settings().common.db_path)
    now = dt.datetime(2026, 7, 1, 23, 30, tzinfo=dt.timezone.utc)
    sweep.store(
        db,
        [
            data.start("daily", "1", "2026-07-01T22:59:00Z", 86400, 90000),
            data.finish(
                "daily", "1", "2026-07-01T23:00:00Z", "changed", "News", 90000, 60
            ),
            data.finish(
                "other", "1", "2026-07-01T22:59:59Z", "changed", "Yesterday", 90000, 10
            ),
            data.finish(
                "help",
                "1",
                "2026-07-01T19:00:00Z",
                "nothing",
                "Quiet",
                90000,
                10,
                needs_human="Renew",
            ),
        ],
    )
    answer = view.today(db, now, "Europe/London")
    assert [(i["slug"], i["time_text"]) for i in answer["updates"]] == [
        ("daily", "00:00")
    ]
    assert [(i["summary"], i["time_text"]) for i in answer["attention"]] == [
        ("Renew", "Wed 1 Jul 2026, 20:00")
    ]


def test_stale_missed_and_overdue_runs_clear_on_recovery(settings):
    db = open_db(settings().common.db_path)
    now = status.moment(data.NOW)
    old = "2026-01-01T06:00:00Z"
    sweep.store(
        db,
        [
            data.finish("late", "1", old, "nothing", "No news", 86400, 10),
            data.start("stuck", "1", old, 900, 1800),
            {"_time": data.NOW, "loop": "absent", "event": "missed", "due": old},
        ],
    )
    answer = view.today(db, now, "UTC")
    assert [
        (i["slug"], i["badge_label"], i["run_id"]) for i in answer["attention"]
    ] == [
        ("absent", "Missed", 3),
        ("late", "Stale", None),
        ("stuck", "No finish", 2),
    ]
    sweep.store(
        db,
        [
            data.finish(name, "2", data.NOW, "nothing", "No news", 86400, 10)
            for name in ("late", "stuck", "absent")
        ],
    )
    answer = view.today(db, now, "UTC")
    assert not answer["attention"] and not answer["updates"]
    assert answer["empty_title"] == "All caught up"


def test_resolving_a_request_keeps_the_news_but_not_the_request(made):
    client, db, _ = made
    sweep.store(
        db,
        [
            data.finish(
                "disk-health", "retry", data.NOW, "nothing", "Quiet", 43800, 15
            ),
            data.finish(
                "disk-health",
                "future",
                "2026-01-02T12:10:00Z",
                "changed",
                "Later",
                43800,
                15,
            ),
            data.start("mail-poll", "retry", "2026-01-02T11:59:00Z", 900, 2400),
        ],
    )
    answer = client.get("/api/v1/today").json()
    assert [(i["slug"], i["badge_label"]) for i in answer["attention"]] == [
        ("mail-poll", "Failed"),
        ("cert-watch", "Partial"),
    ]
    assert [(i["run_id"], i["summary"]) for i in answer["updates"]] == [
        (2, "sdd is at 91%: warned once.")
    ]


def test_source_coverage_keeps_quiet_lists_honest(made):
    client, db, _ = made
    db.run("DELETE FROM loop_runs")
    db.run("DELETE FROM loops")
    assert client.get("/api/v1/today").json()["coverage"]["title"] == "No loops yet"
    sweep.store(
        db, [data.finish("daily", "1", data.NOW, "nothing", "Quiet", 86400, 10)]
    )

    def checks():
        today, needs = [
            client.get(f"/api/v1/{name}").json() for name in ("today", "needs")
        ]
        for page in (today, needs):
            assert page["coverage"]["title"] == page["empty_title"]
            assert page["coverage"]["text"] == page["empty_text"]
        assert needs["coverage"]["title"] in client.get("/").text
        return today["coverage"], needs["coverage"]

    today, needs = checks()
    assert today["tone"] == needs["tone"] == "ok"
    assert today["title"] == "All caught up" and needs["title"] == "Nothing needs you"
    assert today["last_success_at"] == "2026-01-02T11:55:02Z"
    db.run("UPDATE runs SET finished = '2026-01-02 11:48:00'")
    assert all("overdue" in check["title"] for check in checks())
    db.run(
        "INSERT INTO runs (id, started, finished, status, trigger) VALUES "
        "(2, '2026-01-02 11:55:00', '2026-01-02 11:55:30', 'failed', 'schedule')"
    )
    for check in checks():
        assert check["tone"] == "bad" and check["path"] == "/reads"
        assert check["last_success_at"] == "2026-01-02T11:48:00Z"
    db.run("DELETE FROM runs")
    db.run("DELETE FROM loop_runs")
    db.run("DELETE FROM loops")
    for check in checks():
        assert check["title"] == "Waiting for the first read"
        assert check["tone"] == "plain" and check["last_success_at"] is None


def test_failed_source_keeps_existing_requests_and_warns_above_them(made):
    client, db, _ = made
    db.run("UPDATE run_sources SET error = 'offline' WHERE name = 'loop records'")
    needs = client.get("/api/v1/needs").json()
    assert needs["coverage"]["tone"] == "bad" and needs["items"]
    page = client.get("/").text
    assert page.index(needs["coverage"]["title"]) < page.index("Free space on sdd")


def test_refresh_allows_time_for_ingestion_and_rechecks_while_reading(
    made, monkeypatch
):
    client, db, _ = made
    for seconds, delay in ((-1, 6), (0, 5), (2, 3), (6, 299)):
        at = status.moment(data.NOW) + dt.timedelta(seconds=seconds)
        monkeypatch.setattr(view, "now", lambda at=at: at)
        for path in ("today", "needs", "loops"):
            assert (
                client.get("/api/v1/" + path).json()["refresh_after_seconds"] == delay
            )
    db.run("UPDATE runs SET finished='2026-01-02 12:00:03', status='partial'")
    assert client.get("/api/v1/today").json()["coverage"]["tone"] == "warn"
    with runs.only(db):
        runs.start(db)
        for previous, tone in (
            ("success", "plain"),
            ("partial", "warn"),
            ("failed", "bad"),
        ):
            db.run("UPDATE runs SET status = ? WHERE id = 1", previous)
            answer = client.get("/api/v1/today").json()
            assert answer["refresh_after_seconds"] == 5
            assert answer["coverage"]["tone"] == tone
            if previous != "success":
                assert "Reading again" in answer["coverage"]["text"]
        db.run(
            "UPDATE runs SET status='success', finished='2026-01-02 11:00:03' WHERE id=1"
        )
        assert "overdue" in client.get("/api/v1/needs").json()["coverage"]["title"]


def test_read_finishing_between_ledger_and_lock_is_not_a_failure(made, monkeypatch):
    client, db, _ = made
    for locked in (True, False):
        db.run("UPDATE runs SET status = 'running'")

        def finished(_db, busy=locked):
            db.run("UPDATE runs SET status = 'success'")
            return busy

        monkeypatch.setattr(runs, "busy", finished)
        assert client.get("/api/v1/needs").json()["coverage"]["tone"] == "ok"


def test_an_active_read_accounts_for_its_slot_but_not_the_previous_one(
    made, monkeypatch
):
    client, db, _ = made
    at = status.moment(data.NOW) + dt.timedelta(seconds=6)
    monkeypatch.setattr(view, "now", lambda: at)
    with runs.only(db):
        runs.start(db)
        db.run("UPDATE runs SET started='2026-01-02 12:00:00' WHERE id=2")
        answer = client.get("/api/v1/needs").json()
        assert (
            answer["coverage"]["tone"] == "plain"
            and answer["refresh_after_seconds"] == 5
        )
        db.run("UPDATE runs SET finished='2026-01-02 11:54:59' WHERE id=1")
        assert "overdue" in client.get("/api/v1/needs").json()["coverage"]["title"]


OLD = "2026-01-02T12:00:00Z"
DAY = 86400


def silent(db, listed_at, read_at):
    """Loops last heard of at OLD: one failed, one with a request, and the catalogue's own one."""
    ask = {"needs_human": "Renew"}
    sweep.store(
        db,
        [
            data.finish("gone-failed", "1", OLD, "failed", "Refused", DAY, 10),
            data.finish("gone-asks", "1", OLD, "changed", "News", DAY, 10, **ask),
            data.finish("kept", "1", OLD, "failed", "Refused", DAY, 10, **ask),
        ],
    )
    sweep.store_catalogue(db, {"kept": {"schedule": "", "purpose": ""}})
    epoch = status.moment(OLD).timestamp()
    db.put("catalogue_read_at", epoch + listed_at)
    db.put("logs_read_at", epoch + read_at)


def shown(db, seconds):
    at = status.moment(OLD) + dt.timedelta(seconds=seconds)
    today = {i["slug"] for i in view.today(db, at, "UTC")["attention"]}
    needs = {i["slug"] for i in view.needs(db, at, "UTC", "example/loops")["items"]}
    return today, needs


def test_a_loop_deleted_without_a_retire_record_leaves_today_after_28_days(settings):
    db = open_db(settings().common.db_path)
    everything = ({"gone-failed", "gone-asks", "kept"}, {"gone-asks", "kept"})
    silent(db, 28 * DAY, 28 * DAY)
    assert shown(db, 28 * DAY) == everything
    db.put("logs_read_at", status.moment(OLD).timestamp() + 28 * DAY + 1)
    assert shown(db, 28 * DAY + 1) == ({"kept"}, {"kept"})
    at = status.moment(OLD) + dt.timedelta(days=365)
    answer = view.loops(db, at, "UTC", "example/loops")
    assert [i["slug"] for i in answer["items"]] == ["kept"]
    assert [i["slug"] for i in answer["retired"]] == ["gone-asks", "gone-failed"]
    assert db.one("SELECT COUNT(*) n FROM loop_runs")["n"] == 3
    # In the catalogue again, it is judged like any other.
    sweep.store_catalogue(
        db, {s: {"schedule": "", "purpose": ""} for s in everything[0]}
    )
    assert shown(db, 365 * DAY) == everything


@pytest.mark.parametrize(
    "listed_at, read_at",
    [(-1, 365 * DAY), (365 * DAY, 28 * DAY)],
    ids=["catalogue", "log store"],
)
def test_a_source_not_read_since_does_not_end_a_loop(settings, listed_at, read_at):
    db = open_db(settings().common.db_path)
    silent(db, listed_at, read_at)
    assert shown(db, 365 * DAY)[0] == {"gone-failed", "gone-asks", "kept"}


def test_without_a_catalogue_no_loop_counts_as_deleted(settings):
    db = open_db(settings().common.db_path)
    sweep.store(db, [data.finish("alone", "1", OLD, "failed", "Refused", DAY, 10)])
    db.put("logs_read_at", status.moment(OLD).timestamp() + 365 * DAY)
    assert shown(db, 365 * DAY)[0] == {"alone"}


LATE = "2026-01-20T12:00:00Z"


@pytest.mark.parametrize(
    "late",
    [
        data.start("gone-failed", "2", LATE, DAY, DAY),
        {"_time": LATE, "loop": "gone-failed", "event": "missed", "due": LATE},
        {
            "_time": LATE,
            "loop": "gone-failed",
            "event": "report",
            "run": "2",
            "report": "Checks",
        },
        {
            "_time": LATE,
            "loop": "gone-failed",
            "event": "missed",
            "due": "2026-01-03T12:00:00Z",
        },
        {
            "_time": LATE,
            "loop": "gone-failed",
            "event": "report",
            "run": "1",
            "report": "Checks",
        },
        data.prices("gone-failed", LATE, [(*data.CAR_A, 1)]),
        None,  # one refused for its signature
    ],
    ids=[
        "start",
        "missed",
        "report",
        "missed due earlier",
        "report on an old run",
        "prices",
        "refused",
    ],
)
def test_any_later_record_keeps_a_deleted_loop_in_sight(settings, late):
    db = open_db(settings().common.db_path)
    silent(db, 40 * DAY, 40 * DAY)
    assert "gone-failed" not in shown(db, 40 * DAY)[0]
    if late:
        assert sweep.store(db, [late]) == (1, 0)
    else:
        db.run(
            "INSERT INTO record_checks (loop, event, result, at, reason, n)"
            " VALUES ('gone-failed', 'finish', 'refused', ?, 'no signature', 1)",
            LATE,
        )
    assert "gone-failed" in shown(db, 40 * DAY)[0]
    db.put("logs_read_at", status.moment(LATE).timestamp() + 28 * DAY + 1)
    db.put("catalogue_read_at", status.moment(LATE).timestamp() + 28 * DAY)
    assert "gone-failed" not in shown(db, 60 * DAY)[0]
