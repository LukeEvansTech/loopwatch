"""The signature a loop's record can carry: what is taken, what is not, and what the app shows."""

import datetime as dt
import logging
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from loops import config, signed, status, sweep, view
from loops.db import open_db
from loops.web import create_app

from . import data

# The fixed example. The program that signs has the same key, record, time and signature in its
# own tests, so neither side can change the rule alone. The key is not a real one.
TEST_KEY = "not-a-real-key-" * 3
OTHER_KEY = "another-made-up-key-" * 2
AT = 1767336005  # 2026-01-02T06:40:05Z
SIG = "fd3bb769d85101b3" + "191160288381051c" + "8de3bcad639ce96b" + "eff1e2a8dc22e30c"
EXAMPLE = {
    "_time": "2026-01-02T06:40:04Z",
    "_stream": '{app="loops",loop="disk-health"}',
    "_stream_id": "0000000000000000",
    "_msg": 'Naïve "quoted" ✓\nline two',
    "app": "loops",
    "loop": "disk-health",
    "event": "finish",
    "run": "1767336000-4307",
    "outcome": "changed",
    "sources": "a,b",
    "covered": "a,b",
    "state": '{"cursor":"x"}',
    "rec": "1767336004-12345",
    "sig_version": "1",
    "sig_time": str(AT),
    "sig": SIG,
}
NOW = AT + 60
A, B = "disk-health", "mail-poll"


def stamp(at):
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).strftime(status.FORMAT)


def bare(rec):
    return {k: v for k, v in rec.items() if k not in signed.FIELDS}


def sign(rec, at=AT, key=TEST_KEY):
    sig = signed.signature(key, "loops", rec, str(at))
    return {**rec, "sig_version": "1", "sig_time": str(at), "sig": sig}


def start(run="9-1", at=AT - 60, loop=A):
    return data.start(loop, run, stamp(at), 21600, 43800)


def finish(run="9-1", outcome="changed", at=AT, loop=A, **more):
    return data.finish(loop, run, stamp(at), outcome, outcome, 43800, 60, **more)


def event(name, at=AT, loop=A, run="9-1", **more):
    return {
        "_time": stamp(at),
        "_msg": name,
        "loop": loop,
        "event": name,
        "run": run,
        **more,
    }


@pytest.fixture(name="read")
def fixture_read(settings, monkeypatch):
    """Reads the given records under the given settings, by default a minute after AT."""
    asked = []

    def read(*records, key=TEST_KEY, keys="", unsigned="accept", now=NOW):
        s = settings(
            LOOPS_LOGS_URL="https://logs.example.test",
            LOOPS_RECORD_KEY=key,
            LOOPS_RECORD_KEYS=keys,
            LOOPS_UNSIGNED_RECORDS=unsigned,
        )
        clock = SimpleNamespace(time=lambda: now, monotonic=time.monotonic)
        monkeypatch.setattr(sweep, "time", clock)

        def answer(_base, _app, seconds):
            asked.append(seconds)
            return list(records)

        monkeypatch.setattr(sweep.logs, "records", answer)
        db = open_db(s.common.db_path)
        return db, sweep.read_logs(db, s)

    read.asked = asked
    return read


def rows(db):
    return [tuple(r) for r in db.all("SELECT * FROM loop_runs ORDER BY loop, run")] + [
        # Not last_record: a record that changes nothing else still says the loop was heard of.
        tuple(r)[:-1]
        for r in db.all("SELECT * FROM loops ORDER BY slug")
    ]


def run_of(db, run="9-1", loop=A):
    return db.one("SELECT * FROM loop_runs WHERE loop = ? AND run = ?", loop, run)


def counted(db):
    found = db.all(
        "SELECT loop, result, SUM(n) n FROM record_checks GROUP BY loop, result"
    )
    return {(r["loop"], r["result"]): r["n"] for r in found if r["n"]}


def today(db, at=NOW):
    return view.today(db, status.moment(stamp(at)), "UTC")


def attention(db, at=NOW):
    return {
        i["slug"]: (i["badge_label"], i["summary"]) for i in today(db, at)["attention"]
    }


# The rule


def test_the_fixed_example_is_taken():
    assert signed.signature(TEST_KEY, "loops", EXAMPLE, str(AT)) == SIG
    for refuse in (False, True):
        got = signed.check(EXAMPLE, "loops", (TEST_KEY,), refuse, NOW)
        assert got == "2026-01-02T06:40:05Z"
    # Two keys while the key changes: either one fits.
    for keys in ((OTHER_KEY, TEST_KEY), (TEST_KEY, OTHER_KEY)):
        assert signed.check(EXAMPLE, "loops", keys, True, NOW)


@pytest.mark.parametrize(
    "change, reason",
    [
        ({"loop": B}, "wrong signature"),
        ({"run": "1767336000-4308"}, "wrong signature"),
        ({"run": None}, "wrong signature"),
        ({"event": "report"}, "wrong signature"),
        ({"sig_time": str(AT + 1)}, "wrong signature"),
        ({"_msg": "Two"}, "wrong signature"),
        ({"_msg": "\ud800"}, "wrong signature"),
        ({"outcome": "failed"}, "wrong signature"),
        ({"state": '{"cursor": "x"}'}, "wrong signature"),
        ({"covered": ""}, "wrong signature"),
        ({"needs_human": "One more field"}, "wrong signature"),
        ({"covered": "a", "sources": "a,b,b"}, "wrong signature"),
        ({"sig": SIG[::-1]}, "wrong signature"),
        ({"sig_version": "2"}, "unknown signature version"),
        ({"sig_version": 1}, "unknown signature version"),
        ({"sig_version": ""}, "unknown signature version"),
        ({"sig": ""}, "incomplete signature"),
        ({"sig": SIG.upper()}, "incomplete signature"),
        ({"sig": "é" * 64}, "incomplete signature"),
        ({"sig_time": ""}, "incomplete signature"),
        ({"sig_time": AT}, "incomplete signature"),
        ({"sig_time": f"{AT}\n"}, "incomplete signature"),
        ({"run": "1767336000\n4307"}, "incomplete signature"),
        ({"run": 7}, "incomplete signature"),
        ({"event": None}, "incomplete signature"),
        ({"event": "finish\n"}, "incomplete signature"),
        ({"outcome": 7}, "incomplete signature"),
        ({"summary": "beside _msg"}, "incomplete signature"),
        ({"a b": "x"}, "incomplete signature"),
    ],
)
def test_a_signature_that_does_not_fit_is_refused_in_both_modes(change, reason):
    for refuse in (False, True):
        with pytest.raises(signed.Refused, match=f"^{reason}$"):
            signed.check({**EXAMPLE, **change}, "loops", (TEST_KEY,), refuse, NOW)


@pytest.mark.parametrize(
    "label", [b"loops/pass/1", b"loops/run/2", b"other/run/1", b"loops/run"]
)
def test_the_signature_of_another_kind_of_record_does_not_fit(label, monkeypatch):
    real = signed.hmac.new
    with monkeypatch.context() as m:
        m.setattr(
            signed.hmac,
            "new",
            lambda key, text, how: real(
                key, text.replace(b"loops/run/1", label, 1), how
            ),
        )
        rec = sign(bare(EXAMPLE))
    with pytest.raises(signed.Refused, match="^wrong signature$"):
        signed.check(rec, "loops", (TEST_KEY,), False, NOW)


def test_what_the_log_store_does_to_a_record_does_not_matter():
    for change in (
        {"_time": "2026-01-02T09:00:00Z"},  # its own time and labels
        {"_stream_id": "1"},
        {"blocked": ""},  # it does not keep an empty value
    ):
        assert signed.check({**EXAMPLE, **change}, "loops", (TEST_KEY,), True, NOW)


def test_the_window_on_each_side():
    assert signed.MAX_AGE_S == sweep.RETENTION_S  # a first read takes all it finds
    oldest, newest = AT + signed.MAX_AGE_S + signed.SKEW_S, AT - signed.SKEW_S
    for refuse in (False, True):
        assert signed.check(EXAMPLE, "loops", (TEST_KEY,), refuse, oldest)
        assert signed.check(EXAMPLE, "loops", (TEST_KEY,), refuse, newest)
        with pytest.raises(signed.Refused, match="^signed too long ago$"):
            signed.check(EXAMPLE, "loops", (TEST_KEY,), refuse, oldest + 1)
        with pytest.raises(signed.Refused, match="^signed in the future$"):
            signed.check(EXAMPLE, "loops", (TEST_KEY,), refuse, newest - 1)


def test_a_record_without_a_checked_signature_follows_the_setting():
    assert signed.check(bare(EXAMPLE), "loops", (TEST_KEY,), False, NOW) == ""
    with pytest.raises(signed.Refused, match="^not signed$"):
        signed.check(bare(EXAMPLE), "loops", (TEST_KEY,), True, NOW)
    # Without a key for the loop nothing can be checked, so a signed record is like any other.
    for rec in (EXAMPLE, bare(EXAMPLE)):
        assert signed.check(rec, "loops", (), False, NOW) == ""
        with pytest.raises(signed.Refused, match="^no key for this loop$"):
            signed.check(rec, "loops", (), True, NOW)


# The read


def test_without_a_key_every_record_is_taken_and_nothing_is_counted(read):
    wrong = {**sign(finish("9-2")), "sig": SIG}
    db, got = read(start(), finish(), wrong, key="")
    assert got == (3, False) and not counted(db) and not attention(db)
    assert not db.all(
        "SELECT 1 FROM loop_runs WHERE start_signed != '' OR finish_signed != ''"
    )


def test_each_kind_of_record_is_taken_or_refused_and_the_rest_are_read(read, caplog):
    good, plain = sign(finish("9-1")), finish("9-2", at=AT - 60)
    wrong = {**sign(finish("9-3", at=AT - 30)), "sig": SIG}
    read(finish("9-0", at=AT - 90), key="")  # so the app knows the loop
    with caplog.at_level(logging.WARNING):
        db, got = read(plain, wrong, good)
    assert got == (2, True)  # two stored, and read in part
    assert counted(db) == {(A, "signed"): 1, (A, "unsigned"): 1, (A, "refused"): 1}
    assert "'disk-health finish: wrong signature': 1" in caplog.text
    assert TEST_KEY not in caplog.text
    assert run_of(db, "9-1")["finish_signed"] == "2026-01-02T06:40:05Z"
    assert run_of(db, "9-2")["finish_signed"] == "" and not run_of(db, "9-3")


def test_with_refuse_only_valid_records_are_taken(read):
    good, plain = sign(finish("9-1")), finish("9-2")
    keys = f"{A}={TEST_KEY}"
    db, got = read(good, plain, keys=keys, unsigned="refuse")
    assert got == (1, True) and counted(db) == {(A, "signed"): 1, (A, "refused"): 1}
    db, got = read(good, keys=keys, unsigned="refuse")
    assert got == (1, False) and counted(db) == {(A, "signed"): 1}


def test_every_event_is_checked(read):
    records = [
        start(),
        finish(),
        event("report", report="# Findings"),
        event("retire", loop=B),
        event("missed", loop=B, run="", due=stamp(AT - 90)),
        data.PRICES[0],
    ]
    db, got = read(*records, unsigned="refuse")
    assert got == (0, True) and not rows(db)
    changed = [{**sign(r), "rec": "added"} for r in records]
    db, got = read(*changed, unsigned="refuse")
    assert got == (0, True) and not rows(db)
    db, got = read(*[sign(r) for r in records], unsigned="refuse")
    assert got == (6, False) and run_of(db)["report"] == "# Findings"
    assert db.one("SELECT retired_at FROM loops WHERE slug = ?", B)[
        "retired_at"
    ] == stamp(AT)


def test_a_loop_with_its_own_key_is_held_to_it(read):
    keys = f"{A}={TEST_KEY}\n{B}={OTHER_KEY}"
    shared = "one-more-made-up-key-" * 2
    own = [sign(finish("1-1")), sign(finish("1-2", loop=B), key=OTHER_KEY)]
    crossed = sign(finish("1-3", loop=B))  # with A's key, naming B
    db, got = read(
        *own, crossed, sign(finish("1-4"), key=shared), key=shared, keys=keys
    )
    assert got == (2, True)
    assert counted(db) == {
        (A, "signed"): 1,
        (A, "refused"): 1,
        (B, "signed"): 1,
        (B, "refused"): 1,
    }
    assert not run_of(db, "1-3", B) and not run_of(db, "1-4")
    # The shared key is for the loops with none of their own.
    db, got = read(
        sign(finish("1-5", loop="cert-watch"), key=shared), key=shared, keys=keys
    )
    assert got == (1, False) and run_of(db, "1-5", "cert-watch")["finish_signed"]


def test_a_loop_without_a_key_does_not_look_healthy_under_refuse(read, caplog):
    keys = f"{A}={TEST_KEY}"
    db, _ = read(finish("1-1", "nothing", loop=B, at=AT - 3600), key="", keys=keys)
    assert run_of(db, "1-1", B) and not attention(db)
    with caplog.at_level(logging.WARNING):
        db, got = read(
            sign(finish("1-2", loop=B)), key="", keys=keys, unsigned="refuse"
        )
    assert got == (0, True) and counted(db) == {(B, "refused"): 1}
    assert "'mail-poll finish: no key for this loop': 1" in caplog.text
    words = "A record with this loop's name was not taken: no key for this loop."
    assert attention(db) == {B: ("Not taken", words)}
    # Past its allowance it is stale, as when no record came at all.
    late = AT + 43800
    db, _ = read(
        finish("1-3", loop=B, at=late), key="", keys=keys, unsigned="refuse", now=late
    )
    assert attention(db, late)[B] == (
        "Stale",
        "No successful run within the expected time.",
    )
    # Once the app has its key, the next record puts it right.
    keys += f" {B}={OTHER_KEY}"
    late += 60
    last = sign(finish("1-4", "nothing", loop=B, at=late), late, OTHER_KEY)
    db, _ = read(last, key="", keys=keys, unsigned="refuse", now=late)
    assert not attention(db, late)


def test_a_refused_finish_leaves_its_run_without_one(read):
    changed = {**sign(finish()), "outcome": "nothing"}
    db, _ = read(sign(start(), AT - 60), changed, unsigned="refuse")
    assert run_of(db)["finished"] == ""
    assert attention(db, AT + 43800)[A][0] == "No finish"


def test_a_refusal_in_the_same_second_as_a_taken_record_still_shows(read):
    report = {**sign(event("report", report="One")), "report": "Two"}
    read(sign(start(), AT - 60))  # so the app knows the loop
    db, _ = read(sign(finish("9-1", "nothing")), report)
    assert attention(db)[A][0] == "Not taken"
    db, _ = read(sign(finish("9-2", "nothing", AT + 1), AT + 1))
    assert not attention(db)


def test_a_name_the_app_does_not_know_is_logged_and_adds_no_series(read, caplog):
    odd = [finish("1-1", loop=f"made-up-{n}") for n in range(3)]
    with caplog.at_level(logging.WARNING):
        db, got = read(*odd, {**finish(), "loop": "Bad\nname"}, unsigned="refuse")
    assert got == (0, True) and counted(db) == {("(unknown)", "refused"): 4}
    assert "made-up-2 finish: not signed" in caplog.text and "Bad" not in caplog.text


# Order and time


@pytest.mark.parametrize("mode", ["accept", "refuse"])
def test_records_that_arrive_again_change_nothing(read, mode):
    old = [
        sign(start("9-1", AT - 900), AT - 900),
        sign(finish("9-1", "failed", AT - 800), AT - 800),
        sign(event("report", AT - 790, report="Old"), AT - 790),
        sign(event("retire", AT - 780), AT - 780),
    ]
    new = [
        sign(finish("9-1", "changed", AT - 700), AT - 700),
        sign(event("report", AT - 690, report="New"), AT - 690),
        sign(start("9-2", AT - 60), AT - 60),
        sign(finish("9-2", "nothing"), AT),
    ]
    db, _ = read(*old, *new, unsigned=mode)
    before = rows(db)
    assert (run_of(db)["outcome"], run_of(db)["report"]) == ("changed", "New")
    assert today(db)["updates"]  # it goes on: the start is newer than the retire
    again = [{**r, "_time": stamp(NOW)} for r in old]
    for records in (again, [*again, *new], [*reversed(new), *reversed(again)]):
        db, got = read(*records, unsigned=mode)
        assert got == (len(records), False) and rows(db) == before


def test_a_record_that_was_not_checked_never_replaces_a_signed_one(read):
    known = [
        sign(start(), AT - 60),
        sign(finish("9-1", "failed"), AT),
        sign(event("report", report="Signed"), AT),
    ]
    db, _ = read(*known)
    before = rows(db)
    later = [
        start(at=AT - 30),
        finish("9-1", "nothing", AT + 30),
        event("report", AT + 30, report="Plain"),
    ]
    for records in (later, [*later, *known], [*known, *later]):
        db, _ = read(*records)
        assert rows(db) == before
    # The other way round, a signed finish takes the place of all that the other one wrote.
    read(finish("9-5", "failed", AT + 30, needs_human="Look", blocked="a: b", note="x"))
    db, _ = read(sign(finish("9-5", "nothing"), AT))
    row = run_of(db, "9-5")
    assert (row["outcome"], row["finished"]) == ("nothing", stamp(AT))
    assert (row["needs_human"], row["blocked"], row["note"]) == ("", "", "")


def test_a_run_without_a_start_is_dated_by_the_finish_that_stays(read):
    plain, good = finish("9-6", "failed", AT + 30), sign(finish("9-6", "nothing"), AT)
    read(plain)
    db, _ = read(good)
    assert run_of(db, "9-6")["at"] == stamp(AT)
    db, _ = read(sign(start("9-6"), AT - 60), good)  # a start that comes later dates it
    assert run_of(db, "9-6")["at"] == stamp(AT - 60)


def test_what_was_stored_before_stays_and_an_old_unsigned_record_changes_nothing(read):
    db, _ = read(start(), finish(), event("report", report="Kept"), key="")
    before = rows(db)
    late = [
        finish("9-1", "failed", AT + 5),
        finish("9-0", at=AT - 600),
        event("retire", AT + 9),
    ]
    db, got = read(*late, unsigned="refuse")
    assert got == (0, True) and rows(db) == before


def test_a_new_key_reads_again_what_an_earlier_read_refused(read):
    rec, both = sign(finish()), f"{TEST_KEY},{OTHER_KEY}"
    read(rec, key=OTHER_KEY)
    db, got = read(rec, key=OTHER_KEY, now=NOW + 300)
    assert got == (0, True) and not rows(db)
    db, got = read(rec, key=both, now=NOW + 600)
    assert got == (1, False)
    read(rec, key=both, now=NOW + 900, unsigned="refuse")
    db, _ = read(rec, key=both, now=NOW + 1200)
    kept = " ".join(r["value"] for r in db.all("SELECT value FROM kv"))
    assert TEST_KEY not in kept and OTHER_KEY not in kept
    read(rec, now=NOW + 1500)  # the old key is taken out
    read(rec, key="", now=NOW + 1800)
    # All of it with a new key, with none any more and when unsigned records are accepted again.
    everything, short = sweep.RETENTION_S, sweep.OVERLAP_S + 300
    assert read.asked == [
        everything,
        short,
        everything,
        short,
        everything,
        short,
        everything,
    ]


@pytest.mark.parametrize("shared", [TEST_KEY, ""])
def test_removing_a_loops_last_override_reads_retained_history_once(read, shared):
    rec = sign(finish(), key=TEST_KEY)
    keep = f"{B}={OTHER_KEY}"
    db, got = read(rec, key=shared, keys=f"{A}={OTHER_KEY}\n{keep}")
    assert got == (0, True) and not run_of(db)
    db, got = read(rec, key=shared, keys=keep, now=NOW + 300)
    assert got == (1, False) and run_of(db)
    read(key=shared, keys=keep, now=NOW + 600)
    assert read.asked == [sweep.RETENTION_S, sweep.RETENTION_S, sweep.OVERLAP_S + 300]


def test_retiring_one_of_two_override_keys_keeps_the_short_window(read):
    read(keys=f"{A}={TEST_KEY},{OTHER_KEY}")
    read(keys=f"{A}={TEST_KEY}", now=NOW + 300)
    assert read.asked == [sweep.RETENTION_S, sweep.OVERLAP_S + 300]


def test_taking_the_keys_out_again_clears_what_the_check_found(read):
    rec = sign(finish(), key=OTHER_KEY)
    db, _ = read(rec)
    assert not run_of(db) and counted(db)
    db, got = read(rec, key="")
    assert got == (1, False) and run_of(db) and not counted(db)


# Settings and metrics


def test_the_keys_of_a_loop(settings):
    assert not settings().checks_records and not settings().keys_for(A)
    s = settings(
        LOOPS_RECORD_KEY=f" {TEST_KEY}, {OTHER_KEY}\n",
        LOOPS_RECORD_KEYS=f"\n  {A}={OTHER_KEY}\n  {B}={TEST_KEY},{OTHER_KEY}==\n",
        LOOPS_UNSIGNED_RECORDS="refuse",
    )
    assert s.checks_records and s.refuse_unsigned
    assert s.keys_for(A) == (OTHER_KEY,) and s.keys_for(B) == (
        TEST_KEY,
        f"{OTHER_KEY}==",
    )
    assert s.keys_for("cert-watch") == (TEST_KEY, OTHER_KEY)
    assert TEST_KEY not in repr(s) and OTHER_KEY not in repr(s)


def test_settings_that_cannot_work_stop_the_app(settings):
    with pytest.raises(
        ValueError, match="needs LOOPS_RECORD_KEYS or LOOPS_RECORD_KEY$"
    ):
        settings(LOOPS_UNSIGNED_RECORDS="refuse")
    for word in ("refused", "true", "no"):
        with pytest.raises(ValueError, match="not accept or refuse"):
            settings(LOOPS_UNSIGNED_RECORDS=word, LOOPS_RECORD_KEY=TEST_KEY)
    for bad in ("short", f"{TEST_KEY},", ",", f"{TEST_KEY},short", TEST_KEY + "é"):
        with pytest.raises(
            ValueError, match="^LOOPS_RECORD_KEY needs [^:]*in each key$"
        ):
            settings(LOOPS_RECORD_KEY=bad)
    good = f"{B}={TEST_KEY}"
    for bad in (
        TEST_KEY,
        f"{A}=",
        f"{A}=short",
        f"{A}={TEST_KEY},",
        f"{A}={TEST_KEY}, {OTHER_KEY}",
        f"Not_a_slug={TEST_KEY}",
        good,  # the same loop twice
    ):
        with pytest.raises(ValueError, match="^LOOPS_RECORD_KEYS: entry 2 is not") as e:
            settings(LOOPS_RECORD_KEYS=f"{good} {bad}")
        assert TEST_KEY not in str(e.value)


def series(name, result, value):
    return f'loops_run_{name}{{loop="{A}",event="finish",result="{result}"}} {value}\n'


def test_the_metrics_and_the_status_line_say_what_was_refused(read):
    db, _ = read(sign(finish()), key="")
    assert (
        "loops_run_record"
        not in TestClient(create_app(config.load(), db)).get("/metrics").text
    )
    db, _ = read(sign(finish()), finish("9-2", at=AT + 30), unsigned="refuse")
    client = TestClient(create_app(config.load(), db))
    got = client.get("/metrics").text
    for result, at in (("signed", AT), ("refused", AT + 30)):
        assert series("records", result, 1) in got
        assert series("record_last_timestamp_seconds", result, at) in got
    db.run(
        "INSERT INTO runs (id, started, finished, status, trigger)"
        " VALUES (1, '2026-01-02 06:41:05', '2026-01-02 06:41:06', 'partial', 'schedule')"
    )
    db.run("INSERT INTO run_sources VALUES (1, ?, 1, NULL, 0.4, 1)", sweep.RECORDS)
    assert "Loop records: 1 not taken for their signature" in client.get("/loops").text
    # A later read with neither record sets the counts to 0 and keeps the times.
    db, _ = read(unsigned="refuse", now=NOW + 300)
    got = TestClient(create_app(config.load(), db)).get("/metrics").text
    assert series("records", "refused", 0) in got
    assert series("record_last_timestamp_seconds", "refused", AT + 30) in got
