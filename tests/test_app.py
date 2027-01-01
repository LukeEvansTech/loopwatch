"""The pages: what they show, what they refuse, and that nothing a loop wrote reaches a page
as markup."""

import re

import pytest
from fieldkit import runs
from loops import sweep, web

from . import data
from .conftest import HOST

HTML = {"Accept": "text/html"}
EVIL = '<script>alert(1)</script><img src=x onerror=alert(2)><a href="javascript:alert(3)">x</a>'


def text(response):
    """A page's words: tags out, entities left as they are, white space folded."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", response.text))


def test_needs_you_lists_each_loop_whose_newest_finish_asks(made):
    client, _, _ = made
    page = client.get("/")
    assert page.status_code == 200
    words = text(page)
    assert "Free space on sdd or approve a bigger disk." in words
    assert 'href="/runs/2"' in page.text and "Disk health" in words
    assert "Mail filing" not in words  # its failed run asked for nobody
    assert re.search(r'Needs you <b class="num">1</b>', page.text)  # the tab's count


def test_an_older_ask_is_dropped_once_a_newer_finish_does_not_ask(made):
    client, db, _ = made
    end = data.finish(
        "disk-health", "9-9", "2026-01-02T11:00:00Z", "nothing", "All fine.", 43800, 5
    )
    sweep.store(db, [end])
    page = client.get("/")
    assert "Nothing needs you" in text(page) and "Free space" not in page.text


def test_loops_show_state_summary_schedule_and_retired_ones_in_a_fold(made):
    client, _, _ = made
    page = client.get("/loops")
    words = text(page)
    for state in ("OK", "Stale", "Failed", "Running", "No runs yet", "Retired"):
        assert state in words
    assert "Watch disk space and SMART health." in words and "every 15 minutes" in words
    assert "sdd is at 91%: warned once." in words
    fold = page.text.index("<details")
    assert page.text.index("Feed digest") > fold > page.text.index("Mail filing")
    assert "5 loops" in words or re.search(r">5<", page.text)


def test_a_loops_page_has_its_facts_its_prompt_link_and_its_runs_with_missed_ones(made):
    client, _, _ = made
    page = client.get("/loops/cert-watch")
    words = text(page)
    assert "daily at 07:00 UTC" in words and "Stale" in words
    assert (
        'href="https://github.com/example/loops/blob/HEAD/loops/cert-watch/prompt.md"'
        in page.text
    )
    assert "Missed" in words and "No run started at the time one was due." in words
    assert (
        words.index("Read 5 of 6 hosts.")
        < words.index("Missed")
        < words.index("No certificate")
    )
    # A loop the catalogue does not list has no prompt to link to.
    assert "prompt.md" not in client.get("/loops/feed-digest").text


def test_a_runs_page_shows_its_facts_state_rows_and_report(made):
    client, _, _ = made
    page = client.get("/runs/2")
    words = text(page)
    for piece in (
        "Changed",
        "Disk health",
        "sdd is at 91%: warned once.",
        "so it fills in nine days.",
        "4 min 30 s",
        "model-large",
        "Saved state",
    ):
        assert piece in words
    assert (
        "<dt>disks.sdd</dt><dd>91</dd>" in page.text
        and "<dt>warned</dt><dd>sdd</dd>" in page.text
    )
    assert (
        "<h3>Disk health</h3>" in page.text and "<strong>4 disks</strong>" in page.text
    )
    # The report's HTML is text; its Markdown link keeps its words as text, and only the
    # address itself is a link, to exactly what it shows.
    assert "&lt;b&gt;before&lt;/b&gt;" in page.text
    assert (
        '[the runbook](<a href="https://example.test/runbook" dir="ltr" target="_blank"'
        ' rel="noopener noreferrer">https://example.test/runbook</a>)' in page.text
    )
    failed = text(client.get("/runs/4"))
    assert "inbox: sign-in refused; calendar: not reached" in failed
    assert "downgraded from changed: blocked sources" in failed


def test_a_run_with_no_finish_is_running_then_shown_as_unfinished(made, monkeypatch):
    client, _, _ = made
    assert "Running" in text(client.get("/runs/8"))
    later = web.view.status.moment("2026-01-09T12:00:00Z")
    monkeypatch.setattr(web.view, "now", lambda: later)
    assert "No finish" in text(client.get("/runs/8"))
    assert "Stale" in text(client.get("/loops/backup-check"))


def test_runs_filter_by_loop_and_outcome(made):
    client, _, _ = made
    everything = client.get("/runs")
    assert everything.text.count("<tr>") == 10  # the head and nine rows
    assert (
        '<form class="panel filters" method="get" action="/runs" data-live='
        in everything.text
    )
    page = client.get("/runs?loop=mail-poll&outcome=failed")
    assert page.text.count("<tr>") == 2 and "Mailbox refused the sign-in." in page.text
    assert client.get("/runs?outcome=missed").text.count("<tr>") == 2
    assert client.get("/runs?outcome=unfinished").text.count("<tr>") == 2
    none = client.get("/runs?loop=mail-poll&outcome=missed")
    assert "No runs match" in none.text
    # A filter this app does not know matches nothing: it never shows everything instead.
    assert "No runs match" in client.get("/runs?outcome=bogus").text
    assert "No runs match" in client.get("/runs?loop=%27%20OR%201=1--").text


def test_runs_are_paged_newest_first(made):
    client, db, _ = made
    many = [
        data.finish("mail-poll", f"7-{n}", f"2026-01-01T{n // 60:02d}:{n % 60:02d}:00Z", "nothing", f"Poll {n}.", 2400, 1)
        for n in range(60)
    ]  # fmt: skip
    sweep.store(db, many)
    first = client.get("/runs?loop=mail-poll")
    assert (
        first.text.count("<tr>") == 51
        and 'href="/runs?loop=mail-poll&amp;page=2"' in first.text
    )
    second = client.get("/runs?loop=mail-poll&page=2")
    assert second.text.count("<tr>") == 13 and "Poll 0." in second.text
    assert client.get("/runs?page=0").status_code == 400
    assert client.get("/runs?page=x").status_code == 400
    assert client.get("/loops/mail-poll?page=2").text.count("<tr>") == 13


def test_what_a_loop_wrote_is_shown_as_text_everywhere(made):
    client, db, _ = made
    rec = data.finish(
        "disk-health", "9-8", "2026-01-02T11:30:00Z", "changed", EVIL, 43800, 5,
        needs_human=EVIL, note=EVIL, blocked=EVIL, covered=EVIL, model=EVIL,
        state='{"' + EVIL.replace('"', "'") + '": "' + EVIL.replace('"', "'") + '"}',
    )  # fmt: skip
    report = {
        **rec,
        "event": "report",
        "report": EVIL + "\n\n| a |\n|---|\n| " + EVIL + " |",
    }
    sweep.store(db, [rec, report])
    sweep.store_catalogue(db, {"disk-health": {"schedule": "", "purpose": EVIL}})
    run_id = db.one("SELECT id FROM loop_runs WHERE run = '9-8'")["id"]
    for path in ("/", "/loops", "/loops/disk-health", "/runs", f"/runs/{run_id}"):
        page = client.get(path).text
        assert "&lt;script&gt;alert(1)" in page, path
        assert page.count("<img") == 1, path  # the layout's own icon
        for bad in (
            "<script>alert",
            "<img src=x",
            "onerror=alert(2)>",
            'href="javascript',
            "href='javascript",
        ):
            assert bad not in page, (path, bad)


def test_missing_things_are_not_found(made):
    client, _, _ = made
    for path in (
        "/loops/none-such",
        "/loops/..%2Fx",
        "/runs/999",
        "/runs/abc",
        "/runs/-1",
        "/nope",
    ):
        assert client.get(path, headers=HTML).status_code == 404, path
    page = client.get("/runs/999", headers=HTML)
    assert "Run not found." in page.text and 'href="/runs"' in page.text


def test_a_mailed_address_opens_its_run_and_waits_for_one_not_read_yet(made):
    client, db, _ = made
    row = db.one("SELECT id, loop, run FROM loop_runs WHERE id = 2")
    path = f"/loops/{row['loop']}/runs/{row['run']}"
    sent = client.get(path, follow_redirects=False)
    assert (sent.status_code, sent.headers["location"]) == (302, "/runs/2")
    assert client.get("/api/v1" + path).json() == client.get("/api/v1/runs/2").json()
    # the mail goes out before the run's records are read: said plainly, not a 404
    waiting = client.get("/loops/disk-health/runs/1797231987-30358", headers=HTML)
    assert waiting.status_code == 200 and "This run is not here yet" in waiting.text
    assert 'href="/loops/disk-health"' in waiting.text
    first = client.get(
        "/loops/brand-new/runs/1797231987-30358", headers=HTML
    )  # its first run
    assert first.status_code == 200 and 'href="/loops/brand-new"' not in first.text
    assert client.get("/api/v1/loops/disk-health/runs/1-1").status_code == 404
    # another loop's run is not this loop's
    assert (
        "not here yet"
        in client.get(f"/loops/mail-poll/runs/{row['run']}", headers=HTML).text
    )
    for bad in ("/loops/disk-health/runs/%3Cb%3E", "/loops/No_Such/runs/1-1"):
        assert client.get(bad, headers=HTML).status_code == 404, bad


def test_a_mails_button_opens_the_app_only_on_an_iphone_whose_app_can(made):
    client, _, _ = made
    link = "/open?to=/loops/disk-health/runs/1-2&phone=runs/disk-health/1-2"

    def goes_to(url, agent):
        sent = client.get(url, headers={"User-Agent": agent}, follow_redirects=False)
        return sent.status_code, sent.headers.get("location")

    iphone = "Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X)"
    page = (302, "/loops/disk-health/runs/1-2")
    mobile = (302, page[1] + "?fk_open=runs%2Fdisk-health%2F1-2")
    assert goes_to(link, iphone) == mobile  # no phone app has called yet
    refused = {"User-Agent": "Loops/0.3.1 (8; iOS 27.2)", "Host": "evil.example.test"}
    assert client.get("/api/v1/status", headers=refused).status_code == 400
    assert goes_to(link, iphone) == mobile  # a refused request does not count
    for version in ("0.2.2", "0.3.0", "0.3.1"):
        called = {"User-Agent": f"Loops/{version} (8; iOS 27.2)"}
        assert client.get("/api/v1/status", headers=called).status_code == 200
        assert goes_to(link, iphone) == mobile, version
    assert goes_to(link, "Mozilla/5.0 (Macintosh)") == page
    assert goes_to("/open?to=//evil.example.test&phone=", iphone)[0] == 400


def test_run_and_loop_pages_reject_writes(made):
    client, _, _ = made
    origin = {"Origin": f"https://{HOST}"}
    for path in (
        "/",
        "/loops",
        "/loops/disk-health",
        "/runs",
        "/runs/2",
        "/reads",
        "/api/v1/runs",
    ):
        for method in ("post", "put", "patch", "delete"):
            assert getattr(client, method)(path, headers=origin).status_code == 405, (
                method,
                path,
            )
    assert client.put("/api/v1/runs/2", headers=origin, json={}).status_code == 405


def test_read_now_starts_one_read_and_says_so(made, monkeypatch):
    client, db, _ = made
    started = []
    monkeypatch.setattr(
        sweep, "start", lambda _db, _s, trigger: started.append(trigger) or True
    )
    origin = {"Origin": f"https://{HOST}"}
    went = client.post("/reads/now", headers=origin, follow_redirects=False)
    assert went.status_code == 303 and went.headers["location"] == "/reads?run=started"
    assert started == ["manual"]
    assert "Read started." in client.get("/reads?run=started").text
    monkeypatch.setattr(sweep, "start", lambda *_: False)
    busy = client.post("/reads/now", headers=origin, follow_redirects=False)
    assert busy.headers["location"] == "/reads?run=busy"
    # Another site cannot press it.
    assert (
        client.post(
            "/reads/now", headers={"Origin": "https://evil.example"}
        ).status_code
        == 403
    )
    assert db.one("SELECT COUNT(*) n FROM runs")["n"] == 1


def test_reads_page_lists_the_apps_own_reads_in_its_own_words(made):
    client, _, _ = made
    page = client.get("/reads")
    words = text(page)
    assert "Reads" in words and "Read now" in words and "19 records read." in words
    assert "These are not runs of a loop." in words and "Run now" not in words
    assert (
        'Needs you <b class="num">1</b>' in page.text
    )  # the tab's count is on this page too


def test_a_failed_read_shows_on_every_page_and_keeps_what_was_read(made, monkeypatch):
    client, db, s = made

    def down(*_):
        raise OSError("connection refused")

    monkeypatch.setattr(sweep.logs, "records", down)
    assert sweep.run(db, s) > 0
    for path in ("/", "/loops", "/runs", "/reads"):
        assert "Loop records not read: OSError: connection refused" in text(
            client.get(path)
        ), path
    assert "sdd is at 91%: warned once." in client.get("/loops").text
    # and in the metrics the cluster alerts on
    body = client.get("/metrics").text
    assert re.search(
        r'^fieldkit_run_last_status\{[^}]*status="failed"[^}]*\} 1(\.0)?$', body, re.M
    )
    failed = r'^fieldkit_run_last_failure_timestamp_seconds\{[^}]*status="failed"[^}]*\} (\S+)$'
    assert float(re.search(failed, body, re.M).group(1)) > 0


def test_only_known_hosts_are_served_and_health_and_metrics_stay_open(made):
    client, _, _ = made
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400
    assert (
        client.get("/api/v1/loops", headers={"Host": "evil.example"}).status_code == 400
    )
    for path in ("/health", "/metrics"):
        assert client.get(path, headers={"Host": "10.0.0.7:8080"}).status_code == 200


def test_metrics_carry_the_last_good_read_and_the_loop_counts(made):
    client, db, _ = made
    body = client.get("/metrics").text
    assert (
        float(
            re.search(r"^loops_last_success_timestamp_seconds (\S+)", body, re.M).group(
                1
            )
        )
        > 0
    )
    assert re.search(r"^loops_loops 5(\.0)?$", body, re.M)
    assert re.search(r"^loops_loops_stale 1(\.0)?$", body, re.M)
    assert re.search(r"^loops_needs_you 1(\.0)?$", body, re.M)
    assert runs.last_success(db, sweep.DELIVERED) > 0
    # the series every app shares: the schedule is every five minutes
    assert re.search(r"^fieldkit_schedule_interval_seconds\S* 300(\.0)?$", body, re.M)


def test_the_prompt_itself_is_never_stored(made):
    _, db, _ = made
    columns = {r["name"] for r in db.all("PRAGMA table_info(loops)")}
    assert columns == {
        "slug",
        "first_seen",
        "retired_at",
        "purpose",
        "schedule",
        "listed",
        "name",
        "last_record",
    }


@pytest.mark.parametrize(
    "path", ["/", "/loops", "/loops/disk-health", "/runs", "/runs/2", "/reads"]
)
def test_pages_use_only_the_shared_design(made, path):
    client, _, _ = made
    page = client.get(path).text
    assert "<style" not in page and "style=" not in page
    assert set(re.findall(r'<script[^>]*src="([^"?]+)', page)) <= {"/design/app.js"}
    assert "<script>" not in page
    sheets = re.findall(r'<link[^>]*rel="stylesheet"[^>]*>', page)
    assert len(sheets) == 1 and 'href="/design/app.css' in sheets[0]


def test_start_up_reads_only_when_a_scheduled_read_was_missed(made, monkeypatch):
    _, db, s = made
    reads = []
    monkeypatch.setattr(web.scheduler, "start", lambda *_: None)

    class Thread:  # the start-up thread: only its trigger is kept, nothing is read
        def __init__(self, args, **_):
            self.trigger = args[-1]

        def start(self):
            reads.append(self.trigger)

    monkeypatch.setattr(web.threading, "Thread", Thread)

    web.create_app(s, db, start_scheduler=True)
    assert reads == ["start"]  # no read on record: one is due
    runs.finish(db, runs.start(db), "success")  # a read just now: none was missed
    web.create_app(s, db, start_scheduler=True)
    assert reads == ["start"]
