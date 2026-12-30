"""A read: what is stored from the records, how far back it asks, and what a failure leaves."""

import base64
import itertools
import json

import pytest
from fieldkit import net, runs
from loops import catalogue, logs, sweep, view
from loops.db import open_db

from . import data


@pytest.fixture
def env(settings, monkeypatch):
    s = settings(LOOPS_LOGS_URL="https://logs.example.test", LOOPS_REPO="example/loops")
    # A token-shaped value made while the test runs; nothing here is a real credential.
    object.__setattr__(s, "token", "t" * 12)
    db = open_db(s.common.db_path)
    state = {"records": list(data.RECORDS), "asked": [], "catalogue": dict(data.CATALOGUE)}

    def records(base, app, seconds):
        state["asked"].append((base, app, seconds))
        if state["records"] is None:
            raise net.GaveUp("connection refused")
        return state["records"]

    def read(_repo, _token):
        if state["catalogue"] is None:
            raise ValueError("GitHub said no")
        return state["catalogue"]

    monkeypatch.setattr(sweep.logs, "records", records)
    monkeypatch.setattr(sweep.catalogue, "read", read)
    return s, db, state


def dump(db):
    return [tuple(r) for r in db.all("SELECT * FROM loop_runs ORDER BY loop, run")] + [
        tuple(r) for r in db.all("SELECT * FROM loops ORDER BY slug")
    ]


def run_of(db, run):
    return db.one("SELECT * FROM loop_runs WHERE run = ?", run)


def test_a_runs_records_merge_into_one_row(env):
    _, db, _ = env
    assert sweep.store(db, data.RECORDS) == (len(data.RECORDS), 0)
    row = run_of(db, "1767333600-12")
    assert (row["started"], row["finished"]) == ("2026-01-02T06:00:01Z", "2026-01-02T06:04:31Z")
    assert (row["outcome"], row["summary"]) == ("changed", data.UPDATE)
    assert (row["every_s"], row["max_age_s"], row["duration_s"]) == (21600, 43800, 270)
    assert row["report"] == data.REPORT and row["state"] == data.STATE
    assert row["at"] == row["started"] and row["setup"] == "v12"
    assert db.one("SELECT COUNT(*) n FROM loop_runs")["n"] == 9  # eight runs and one missed


def test_storing_the_same_records_again_changes_nothing(env):
    _, db, _ = env
    sweep.store(db, data.RECORDS)
    before = dump(db)
    sweep.store(db, data.RECORDS)
    sweep.store(db, list(reversed(data.RECORDS)))
    assert dump(db) == before


def test_the_order_records_arrive_in_does_not_matter(env, tmp_path):
    _, db, _ = env
    sweep.store(db, data.RECORDS)
    other = open_db(tmp_path / "other.db")
    for rec in reversed(data.RECORDS):  # report before finish before start, one at a time
        sweep.store(other, [rec])

    def strip(rows):  # the row ids differ
        return [r[1:] for r in rows]

    assert strip(dump(other)[:9]) == strip(dump(db)[:9])
    assert dump(other)[9:] == dump(db)[9:]


def test_the_newest_finish_of_a_run_wins_in_any_order(env):
    """A finish whose delivery could not be confirmed is sent again for the same run."""
    _, db, _ = env
    first, again = (
        data.finish("disk-health", "91-3", f"2026-01-02T06:0{n}:00Z", outcome, outcome, 86400, 1)
        for n, outcome in enumerate(["failed", "changed"])
    )
    for records in ([first, again], [again, first]):  # the log store answers in no set order
        sweep.store(db, records)
        row = run_of(db, "91-3")
        assert (row["outcome"], row["finished"]) == ("changed", "2026-01-02T06:01:00Z")


def test_a_corrected_finish_clears_the_earlier_request_in_any_order(env):
    """What only a finish writes is the newest finish's whole, also what that one left empty."""
    _, db, _ = env
    begin = data.start("disk-health", "91-4", "2026-01-02T06:00:00Z", 900, 2400, "inbox")
    first = data.finish(
        "disk-health", "91-4", "2026-01-02T06:01:00Z", "failed", "sdd is full.", 86400, 60,
        needs_human="Free space on sdd.", blocked="sdd", note="Stopped early.",
    )  # fmt: skip
    again = {
        "_time": "2026-01-02T06:02:00Z", "_msg": "sdd was cleared.", "loop": "disk-health",
        "event": "finish", "run": "91-4", "outcome": "changed",
    }  # fmt: skip
    for order in itertools.permutations([begin, first, again]):
        db.run("DELETE FROM loop_runs")
        for records in (order, order, order[::-1]):  # and read again, in either order
            for rec in records:
                sweep.store(db, [rec])
            row = run_of(db, "91-4")
            assert (row["outcome"], row["summary"]) == ("changed", "sdd was cleared.")
            assert (row["finished"], row["at"]) == (again["_time"], begin["_time"])
            empty = ("needs_human", "blocked", "note", "state", "duration_s")
            assert not any(row[name] for name in empty)
            named = {**dict(row), "loop_name": "Disk health"}
            assert view.alert_message(named) == ("Disk health", "sdd was cleared.")


def test_a_corrected_finish_without_a_shared_field_keeps_the_starts(env):
    _, db, _ = env
    begin = data.start("disk-health", "91-5", "2026-01-02T06:00:00Z", 900, 2400, "inbox")
    first, again = (
        {"_time": f"2026-01-02T06:0{n}:00Z", "_msg": outcome, "loop": "disk-health",
         "event": "finish", "run": "91-5", "outcome": outcome}
        for n, outcome in enumerate(["failed", "changed"], 1)
    )  # fmt: skip
    for order in itertools.permutations([begin, first, again]):
        db.run("DELETE FROM loop_runs")
        sweep.store(db, order)
        row = run_of(db, "91-5")
        assert (row["outcome"], row["sources"], row["max_age_s"], row["session"]) == (
            "changed", "inbox", 2400, "session-91-5",
        )  # fmt: skip


def test_a_corrected_finish_leaves_the_report_alone(env):
    _, db, _ = env
    report = {"_time": "2026-01-02T06:01:30Z", "loop": "disk-health", "event": "report",
              "run": "91-6", "report": "Checked 4 disks."}  # fmt: skip
    first, again = (
        data.finish("disk-health", "91-6", f"2026-01-02T06:0{n}:00Z", outcome, outcome, 86400, 1)
        for n, outcome in enumerate(["failed", "changed"], 1)
    )
    for order in itertools.permutations([report, first, again]):
        db.run("DELETE FROM loop_runs")
        sweep.store(db, order)
        row = run_of(db, "91-6")
        assert (row["outcome"], row["report"]) == ("changed", "Checked 4 disks.")


def test_a_missed_time_is_a_row_of_its_own_and_a_retire_marks_the_loop(env):
    _, db, _ = env
    sweep.store(db, data.RECORDS)
    missed = db.one("SELECT * FROM loop_runs WHERE missed = 1")
    assert (missed["loop"], missed["at"], missed["run"]) == (
        "cert-watch",
        "2026-01-01T07:00:00Z",
        "missed-2026-01-01T07:00:00Z",
    )
    loop = db.one("SELECT * FROM loops WHERE slug = 'feed-digest'")
    assert (loop["retired_at"], loop["first_seen"]) == (
        "2025-12-27T09:00:00Z",
        "2025-12-26T07:00:00Z",
    )
    assert not db.one("SELECT 1 FROM loop_runs WHERE run = '1766826000-52'")  # retire is no run


def test_records_not_in_the_agreed_shape_are_skipped_and_counted(env):
    _, db, _ = env
    odd = [
        {"_time": "2026-01-02T06:00:00Z", "loop": "Bad Slug!", "event": "start", "run": "1"},
        {"_time": "not a time", "loop": "disk-health", "event": "start", "run": "1"},
        {"_time": "2026-01-02T06:00:00Z", "loop": "disk-health", "event": "start"},
        {"_time": "2026-01-02T06:00:00Z", "loop": "disk-health", "event": "pass", "run": "1"},
        {"_time": "2026-01-02T06:00:00Z", "loop": "../etc", "event": "finish", "run": "1"},
        {"_time": "2026-01-02T06:00:00Z", "event": "finish", "run": "1"},
    ]
    assert sweep.store(db, odd) == (0, 6)
    assert db.one("SELECT COUNT(*) n FROM loop_runs")["n"] == 0


def missed(**more):
    rec = {"_time": "2026-01-02T07:10:00Z", "loop": "cert-watch", "event": "missed"}
    return {**rec, **more}


@pytest.mark.parametrize(
    "odd",
    [
        # A lone surrogate is a character SQLite cannot store.
        data.finish("mail-poll", "9-3", "2026-01-02T10:01:00Z", "changed", "\ud800", 2400, 60),
        missed(due="0001-01-01T00:00:00Z"),
        missed(due="9999-12-31T23:59:59Z"),
        missed(_time="0001-01-01T00:00:00+14:00"),
    ],
)
def test_a_record_that_cannot_be_stored_is_skipped_and_the_read_goes_on(env, monkeypatch, odd):
    s, db, state = env
    monkeypatch.setattr(sweep.time, "time", lambda: 1_800_000_000.0)
    sent = []
    monkeypatch.setattr(sweep.alerts, "dispatch", lambda *args: sent.append(args[2]))
    good = data.finish(
        "disk-health", "9-4", "2026-01-02T10:02:00Z", "changed", "Stored.", 86400, 60
    )
    state["records"] = [odd, good]
    run_id = sweep.run(db, s)
    rows = db.all("SELECT loop, run, summary FROM loop_runs")
    assert [tuple(r) for r in rows] == [("disk-health", "9-4", "Stored.")]
    assert db.get("logs_read_at", 0) == 1_800_000_000.0 and sent == [1_800_000_000.0]
    source = db.one(
        "SELECT count, error, partial FROM run_sources WHERE run_id = ? AND name = ?",
        run_id,
        sweep.RECORDS,
    )
    assert (source["count"], source["error"], bool(source["partial"])) == (1, None, True)


def test_a_record_that_fails_part_way_leaves_nothing_behind(env):
    _, db, _ = env
    odd = {"_time": "2026-01-02T10:00:00Z", "loop": "new-loop", "event": "report", "run": "1"}
    assert sweep.store(db, [{**odd, "report": "\ud800"}]) == (0, 1)
    assert not db.all("SELECT 1 FROM loops") and not db.all("SELECT 1 FROM loop_runs")


def test_skipped_records_neither_create_loops_nor_move_first_seen(env):
    _, db, _ = env
    good = missed(_time="2026-01-02T08:00:00Z")
    skipped = missed(due="2026-01-03T07:10:01Z")
    assert sweep.store(db, [good, skipped, {**skipped, "loop": "new-loop"}]) == (1, 2)
    assert [tuple(r) for r in db.all("SELECT slug, first_seen FROM loops")] == [
        (good["loop"], good["_time"])
    ]


@pytest.mark.parametrize("broken", [{"run": ""}, {"run": None}, {"run": 7}, {"event": "pass"}])
def test_a_record_without_a_run_or_a_known_event_leaves_its_loop_as_it_was(env, broken):
    _, db, _ = env
    good = data.start("mail-poll", "9-7", "2026-01-02T10:00:00Z", 900, 2400)
    odd = {**good, "_time": "2026-01-01T10:00:00Z", **broken}
    records = [odd, {**odd, "loop": "new-loop"}, good, odd]
    assert sweep.store(db, records) == (1, 3)
    assert [tuple(r) for r in db.all("SELECT slug, first_seen FROM loops")] == [
        ("mail-poll", good["_time"])
    ]
    assert [r["run"] for r in db.all("SELECT run FROM loop_runs")] == ["9-7"]


def test_a_read_is_stored_whole_or_not_at_all(env, monkeypatch):
    """A fault of the app's own is not a bad record: it undoes the records before it too."""
    _, db, _ = env
    good = data.start("mail-poll", "9-5", "2026-01-02T10:00:00Z", 900, 2400)
    upsert = sweep._upsert  # pylint: disable=protected-access

    def fails(c, loop, run, *args, **kw):
        if run == "9-6":
            raise RuntimeError("stop")
        upsert(c, loop, run, *args, **kw)

    monkeypatch.setattr(sweep, "_upsert", fails)
    with pytest.raises(RuntimeError):
        sweep.store(db, [good, {**good, "run": "9-6"}])
    assert not db.all("SELECT 1 FROM loop_runs")


def test_a_number_of_seconds_past_ten_years_counts_as_none(env):
    _, db, _ = env
    most = 10 * 365 * 86400
    for n, (sent, kept) in enumerate([(most, most), (most + 1, 0), (2**63, 0), (-5, 0)]):
        rec = data.finish("mail-poll", f"8-{n}", "2026-01-02T10:01:00Z", "changed", "x", sent, sent)
        assert sweep.store(db, [rec]) == (1, 0)
        row = run_of(db, f"8-{n}")
        assert (row["max_age_s"], row["duration_s"]) == (kept, kept)


def test_a_missed_time_is_kept_up_to_a_day_after_its_record(env):
    _, db, _ = env
    dues = ["2026-01-02T07:00:00Z", "2026-01-03T07:10:00Z", "2026-01-03T07:10:01Z", "soon"]
    assert sweep.store(db, [missed(due=due) for due in dues]) == (3, 1)
    # A due time that cannot be read is still the record's own time.
    assert [r["at"] for r in db.all("SELECT at FROM loop_runs ORDER BY at")] == [
        "2026-01-02T07:00:00Z",
        "2026-01-02T07:10:00Z",
        "2026-01-03T07:10:00Z",
    ]


def test_a_finish_never_blanks_what_its_start_stored(env):
    _, db, _ = env
    sweep.store(db, [data.start("mail-poll", "9-1", "2026-01-02T10:00:00Z", 900, 2400, "inbox")])
    sweep.store(
        db,
        [{"_time": "2026-01-02T10:01:00Z", "loop": "mail-poll", "event": "finish", "run": "9-1",
          "outcome": "failed", "_msg": "No start state."}],
    )  # fmt: skip
    row = run_of(db, "9-1")
    assert (row["sources"], row["max_age_s"], row["outcome"]) == ("inbox", 2400, "failed")
    assert row["at"] == "2026-01-02T10:00:00Z"


def test_what_a_start_and_a_finish_both_carry_is_the_finishs_in_either_order(env):
    _, db, _ = env
    begin = data.start("mail-poll", "9-2", "2026-01-02T10:00:00Z", 900, 2400, "inbox")
    end = data.finish("mail-poll", "9-2", "2026-01-02T10:01:00Z", "changed", "Done.", 3000, 60)
    for order in ([begin, end], [end, begin]):
        db.run("DELETE FROM loop_runs")
        sweep.store(db, order)
        row = run_of(db, "9-2")
        assert (row["sources"], row["max_age_s"], row["at"]) == (
            "a,b",
            3000,
            "2026-01-02T10:00:00Z",
        )


def test_the_first_read_takes_28_days_and_later_reads_go_back_past_the_last(env, monkeypatch):
    s, db, state = env
    clock = [1_800_000_000.0]
    monkeypatch.setattr(sweep.time, "time", lambda: clock[0])
    sweep.run(db, s)
    clock[0] += 300
    sweep.run(db, s)
    clock[0] += 40 * 86400  # a long gap: back to everything the store keeps
    sweep.run(db, s)
    assert [a[2] for a in state["asked"]] == [28 * 86400, 300 + 3600, 28 * 86400]
    assert state["asked"][0][:2] == ("https://logs.example.test", "loops")


def test_a_failed_read_keeps_what_was_stored_and_asks_for_the_gap_next_time(env, monkeypatch):
    s, db, state = env
    clock = [1_800_000_000.0]
    monkeypatch.setattr(sweep.time, "time", lambda: clock[0])
    good = sweep.run(db, s)
    before, success = dump(db), runs.last_success(db, sweep.DELIVERED)
    state["records"] = None
    clock[0] += 300
    bad = sweep.run(db, s)
    assert db.one("SELECT status FROM runs WHERE id = ?", bad)["status"] == "failed"
    assert runs.coverage(db, bad) == ["loop records: FAILED (GaveUp: connection refused)"]
    assert dump(db) == before and runs.last_success(db, sweep.DELIVERED) == success > 0
    state["records"] = []
    clock[0] += 300
    quiet = sweep.run(db, s)
    assert state["asked"][-1][2] == 600 + 3600  # from the last good read, not the failed one
    # A quiet window is a good read: it counts though it stored nothing.
    assert db.one("SELECT status, listings FROM runs WHERE id = ?", quiet)["listings"] == 0
    assert runs.last_success(db, sweep.DELIVERED) > 0 and good


def test_no_log_store_configured_is_a_failed_read(settings):
    s = settings()
    db = open_db(s.common.db_path)
    run_id = sweep.run(db, s)
    assert db.one("SELECT status FROM runs WHERE id = ?", run_id)["status"] == "failed"
    assert runs.last_success(db, sweep.DELIVERED) == 0


def test_the_catalogue_is_read_hourly_and_a_failure_is_tried_again(env, monkeypatch):
    s, db, state = env
    clock = [1_800_000_000.0]
    monkeypatch.setattr(sweep.time, "time", lambda: clock[0])

    def names(run_id):
        rows = db.all("SELECT name FROM run_sources WHERE run_id = ? ORDER BY name", run_id)
        return [r["name"] for r in rows]

    assert names(sweep.run(db, s)) == ["catalogue", "loop records"]
    loop = db.one("SELECT * FROM loops WHERE slug = 'link-audit'")  # in the catalogue only
    assert (loop["schedule"], loop["listed"], loop["first_seen"]) == ("0 5 * * 1", 1, "")
    clock[0] += 300
    assert names(sweep.run(db, s)) == ["loop records"]
    clock[0] += 3600
    state["catalogue"] = None
    failed = sweep.run(db, s)
    assert db.one("SELECT status FROM runs WHERE id = ?", failed)["status"] == "partial"
    assert db.one("SELECT purpose FROM loops WHERE slug = 'disk-health'")["purpose"]  # kept
    clock[0] += 300
    state["catalogue"] = {"disk-health": {"schedule": "", "purpose": "New words."}}
    assert names(sweep.run(db, s)) == ["catalogue", "loop records"]
    assert db.one("SELECT purpose FROM loops WHERE slug = 'disk-health'")["purpose"] == "New words."
    gone = db.one("SELECT * FROM loops WHERE slug = 'mail-poll'")  # still a loop, no longer listed
    assert (gone["listed"], gone["schedule"], gone["name"]) == (0, "", "Mail filing")
    assert db.one("SELECT name FROM loops WHERE slug = 'feed-digest'")["name"] == "Feed digest"


def test_a_database_from_before_names_is_given_them(env):
    _, db, _ = env
    sweep.store(db, data.RECORDS)
    db.run("ALTER TABLE loops DROP COLUMN name")
    names = {r["slug"]: r["name"] for r in open_db(db.path).all("SELECT slug, name FROM loops")}
    assert names["disk-health"] == "Disk health" and all(names.values())


def test_a_read_does_not_start_while_another_holds_the_lock(env):
    s, db, _ = env
    with runs.only(db):
        assert sweep.run(db, s) == 0
    assert sweep.run(db, s) > 0


def test_only_the_name_schedule_and_purpose_lines_are_taken_from_a_prompt():
    prompt = "# disk-health\n\n- Name: Disk watch\nSchedule: `0 */6 * * *`\n**Purpose:** Watch the disks.\n\nSecret steps."
    assert catalogue.facts(prompt) == {
        "name": "Disk watch",
        "schedule": "0 */6 * * *",
        "purpose": "Watch the disks.",
    }
    assert catalogue.facts("Do the thing.") == {"name": "", "schedule": "", "purpose": ""}
    assert catalogue.facts("Schedule: every morning\nPurpose: " + "x" * 900) == {
        "name": "",
        "schedule": "",
        "purpose": "x" * 300,
    }
    assert catalogue.facts("- schedule: 61 * * * *")["schedule"] == ""
    assert catalogue.facts("# d\n\n## Mail\n\nName: <product>")["name"] == ""
    lead = catalogue.facts("# d\n\n- Name: Disk watch\n\nNightly check. More.")
    assert (lead["name"], lead["purpose"]) == ("Disk watch", "Nightly check.")


def test_the_catalogue_reads_each_loops_prompt_and_keeps_no_prompt_text(monkeypatch):
    token = "t" * 12
    asked = []

    def get(method, url, **kw):
        asked.append((method, url, kw["bearer"]))
        path = url.split("/contents/", 1)[1]
        if path == "loops":
            listing = [
                {"name": "disk-health", "type": "dir"},
                {"name": "README.md", "type": "file"},
                {"name": "Bad Name", "type": "dir"},
                {"name": "empty-dir", "type": "dir"},
            ]
            return net.Response(200, {}, json.dumps(listing).encode(), 0, 1, 0.0)
        if "empty-dir" in path:
            gone = net.StatusError("GET api.github.com: HTTP 404")
            gone.status = 404
            raise gone
        text = "Schedule: 0 */6 * * *\nPurpose: Watch the disks.\nThe private prompt."
        body = {"content": base64.b64encode(text.encode()).decode()}
        return net.Response(200, {}, json.dumps(body).encode(), 0, 1, 0.0)

    monkeypatch.setattr(catalogue.net, "request", get)
    found = catalogue.read("example/loops", token)
    assert found == {
        "disk-health": {"name": "", "schedule": "0 */6 * * *", "purpose": "Watch the disks."}
    }
    assert all(m == "GET" and b == token for m, _, b in asked) and len(asked) == 3
    assert catalogue.prompt_url("example/loops", "disk-health") == (
        "https://github.com/example/loops/blob/HEAD/loops/disk-health/prompt.md"
    )


def test_the_log_store_is_asked_with_a_form_post_and_a_broken_answer_raises(monkeypatch):
    sent = {}

    def post(method, url, **kw):
        sent.update(method=method, url=url, **kw)
        return net.Response(200, {}, sent["body"], 0, 1, 0.0)

    monkeypatch.setattr(logs.net, "request", post)
    sent["body"] = b'{"_time":"2026-01-02T06:00:00Z","loop":"disk-health"}\n\n'
    assert logs.records("https://logs.example.test", "loops", 300) == [
        {"_time": "2026-01-02T06:00:00Z", "loop": "disk-health"}
    ]
    assert (sent["method"], sent["url"]) == (
        "POST",
        "https://logs.example.test/select/logsql/query",
    )
    assert sent["form"] == {"query": '_time:300s {app="loops"}'}
    # The store leaves these unescaped, and str.splitlines would end a line at each.
    text = "one\u2028two\u2029three\u0085four"
    record = {"_time": "2026-01-02T06:00:00Z", "report": text}
    sent["body"] = json.dumps(record, ensure_ascii=False).encode() + b"\n"
    assert logs.records("https://logs.example.test", "loops", 300) == [record]
    sent["body"] = b""
    assert not logs.records("https://logs.example.test", "loops", 300)
    cut_off = b'{"_time":"2026-01-02T06:00:00Z","report":"done \xc3'  # ends inside a character
    for broken in (b'{"error":"cut off"}', b"<html>sign in</html>", b'["x"]', cut_off):
        sent["body"] = broken
        with pytest.raises(ValueError):
            logs.records("https://logs.example.test", "loops", 300)


def test_an_answer_is_read_with_replaced_bytes_and_all_its_records_are_stored(
    settings, monkeypatch
):
    db = open_db(settings().common.db_path)
    first, second, third = (
        data.finish("disk-health", f"92-{n}", "2026-01-02T06:00:00Z", "changed", text, 86400, 1)
        for n, text in enumerate(["One.", "Two: ?.", "Three."])
    )
    lines = [json.dumps(rec).encode() for rec in (first, second, third)]
    lines[1] = lines[1].replace(b"Two: ?.", b"Two: \xff.")
    answer = net.Response(200, {}, b"\n".join(lines) + b"\n", 0, 1, 0.0)
    monkeypatch.setattr(logs.net, "request", lambda *_args, **_kw: answer)
    records = logs.records("https://logs.example.test", "loops", 300)
    assert records == [first, {**second, "_msg": "Two: \ufffd."}, third]
    assert sweep.store(db, records) == (3, 0)
    rows = db.all("SELECT summary FROM loop_runs ORDER BY run")
    assert [r["summary"] for r in rows] == ["One.", "Two: \ufffd.", "Three."]


def test_settings_that_would_be_written_into_a_query_or_a_link_are_checked(settings):
    with pytest.raises(ValueError):
        settings(LOOPS_LOGS_APP='loops"} or {app="x')
    with pytest.raises(ValueError):
        settings(LOOPS_REPO="https://example.test/x")
    s = settings(LOOPS_GITHUB_TOKEN="t" * 12)
    assert "tttt" not in repr(s)


def test_facts_reads_a_schedule_inside_a_sentence_and_the_lead_paragraph_as_purpose():
    prompt = "# disk-health\n\nNightly check of the disks. Read-only.\n\n- Slug: `disk-health`.\n- Schedule: `37 1 * * *` (UTC). Runs at night.\n"
    assert catalogue.facts(prompt) == {
        "name": "",
        "schedule": "37 1 * * *",
        "purpose": "Nightly check of the disks.",
    }
    inline = "# mail-poll\n\n- **How often is a setting.** Schedule: `30 6,12,18 * * *` (UTC; later in summer)\n"
    assert catalogue.facts(inline) == {
        "name": "",
        "schedule": "30 6,12,18 * * *",
        "purpose": "",
    }
