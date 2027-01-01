"""The freshness rule, mirrored from the recorder's own status command."""

import datetime as dt

from loops import status, view
from loops.status import Facts

NOW = status.moment("2026-01-02T12:00:00Z")
HOUR = 3600


def ago(seconds):
    return (NOW - dt.timedelta(seconds=seconds)).strftime(status.FORMAT)


def test_stamps_are_utc_whole_seconds():
    assert status.stamp("2026-01-02T06:04:31.123456789Z") == "2026-01-02T06:04:31Z"
    assert status.stamp("2026-01-02T07:04:31+01:00") == "2026-01-02T06:04:31Z"
    assert status.stamp("2026-01-02 06:04:31") == "2026-01-02T06:04:31Z"
    outside = ("0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-01:00")  # once in UTC
    for bad in ("", "soon", None, 5, "2026-13-40T00:00:00Z", *outside):
        assert status.stamp(bad) == ""


def test_only_changed_and_nothing_are_successes():
    assert status.SUCCESS == ("changed", "nothing")


def test_fresh_inside_the_allowance_and_stale_past_it():
    f = Facts(first_seen=ago(90 * HOUR), last_ok=ago(HOUR), max_age_s=2 * HOUR)
    assert not status.stale(f, NOW) and status.state(f, NOW) == "ok"
    f = Facts(first_seen=ago(90 * HOUR), last_ok=ago(2 * HOUR + 1), max_age_s=2 * HOUR)
    assert status.stale(f, NOW) and status.state(f, NOW) == "stale"
    edge = Facts(first_seen=ago(90 * HOUR), last_ok=ago(2 * HOUR), max_age_s=2 * HOUR)
    assert not status.stale(edge, NOW)  # stale only once the age is more than the allowance


def test_a_loop_with_no_success_ages_from_its_first_record():
    assert status.state(Facts(first_seen=ago(HOUR), max_age_s=2 * HOUR), NOW) == "ok"
    assert status.state(Facts(first_seen=ago(3 * HOUR), max_age_s=2 * HOUR), NOW) == "stale"


def test_no_allowance_on_record_means_a_day():
    assert status.state(Facts(first_seen=ago(23 * HOUR)), NOW) == "ok"
    assert status.state(Facts(first_seen=ago(25 * HOUR)), NOW) == "stale"


def test_a_failed_or_partial_finish_shows_until_the_loop_goes_stale():
    base = {"first_seen": ago(90 * HOUR), "max_age_s": 2 * HOUR}
    assert status.state(Facts(**base, last_ok=ago(HOUR), outcome="failed"), NOW) == "failed"
    assert status.state(Facts(**base, last_ok=ago(HOUR), outcome="partial"), NOW) == "partial"
    assert status.state(Facts(**base, last_ok=ago(3 * HOUR), outcome="failed"), NOW) == "stale"


def test_a_retire_newer_than_the_last_start_ends_the_loop():
    old = {"first_seen": ago(900 * HOUR), "last_ok": ago(800 * HOUR)}
    assert status.state(
        Facts(**old, last_start=ago(800 * HOUR), retired_at=ago(700 * HOUR)), NOW
    ) == ("retired")
    # Started again after it was retired: it is a loop again, and judged like any other.
    again = Facts(**old, last_start=ago(600 * HOUR), retired_at=ago(700 * HOUR))
    assert not status.retired(again) and status.state(again, NOW) == "stale"
    assert status.retired(Facts(retired_at=ago(HOUR)))  # retired with no start on record


def test_a_start_with_no_finish_is_running_until_its_allowance_passes():
    assert status.running(ago(60), 2 * HOUR, NOW)
    assert not status.running(ago(2 * HOUR), 2 * HOUR, NOW)
    assert not status.running("", 2 * HOUR, NOW)
    going = Facts(first_seen=ago(90 * HOUR), open_started=ago(60), open_max_age_s=2 * HOUR)
    assert status.state(going, NOW) == "running"
    hung = Facts(first_seen=ago(90 * HOUR), open_started=ago(3 * HOUR), open_max_age_s=2 * HOUR)
    assert status.state(hung, NOW) == "stale"


def test_a_loop_with_no_record_is_new_not_stale():
    assert status.state(Facts(), NOW) == "new"


def test_a_loops_facts_are_read_from_its_newest_rows(made):
    """Runs are kept for good, so none of the five may read or sort them all."""
    _, db, _ = made
    plans = []

    class Explain:
        def one(self, sql, *args):
            plans.append(" ".join(r["detail"] for r in db.all(f"EXPLAIN QUERY PLAN {sql}", *args)))
            return db.one(sql, *args)

    view.facts(Explain(), db.one("SELECT * FROM loops LIMIT 1"))
    assert len(plans) == 5
    for plan in plans:
        assert "USING" in plan and "INDEX" in plan and "TEMP B-TREE" not in plan, plan


def test_a_delisted_loop_ends_once_silent_past_the_recorders_28_days():
    days = 28 * 24 * HOUR
    base = {"first_seen": ago(2 * days), "outcome": "failed", "delisted": True, "read_at": ago(0)}
    assert status.state(Facts(**base, last_record=ago(days)), NOW) == "stale"
    assert status.state(Facts(**base, last_record=ago(days + 1)), NOW) == "retired"
    silent = {**base, "last_record": ago(2 * days)}
    # Still in the catalogue, or silent only as far as a log store not read since can tell.
    for change in ({"delisted": False}, {"read_at": ago(days)}, {"read_at": ""}):
        assert status.state(Facts(**{**silent, **change}), NOW) == "stale"
