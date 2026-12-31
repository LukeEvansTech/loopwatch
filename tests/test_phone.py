"""The JSON a phone app reads. Each answer is compared whole with a file in
``fixtures/phone/``, which is also what the phone app's own tests decode; and each is the
same data the page prints, so the two cannot word a thing differently."""

import datetime as dt
import json
from pathlib import Path

import pytest
from loops import sweep, web

from . import data
from .conftest import HOST

FIXTURES = Path(__file__).parent / "fixtures" / "phone"
ROUTES = {
    "today": "/api/v1/today",
    "needs": "/api/v1/needs",
    "loops": "/api/v1/loops",
    "loop": "/api/v1/loops/cert-watch",
    "runs": "/api/v1/runs?loop=disk-health",
    "run": "/api/v1/runs/2",
    "run_failed": "/api/v1/runs/4",
    "reads": "/api/v1/reads",
    "status": "/api/v1/status",
    "notifications": "/api/v1/notifications",
}


@pytest.fixture
def client(made, monkeypatch):
    coming = dt.datetime(2026, 1, 2, 12, 5, tzinfo=dt.timezone.utc)
    monkeypatch.setattr(web, "next_read", lambda _s: coming)
    return made[0]


@pytest.mark.parametrize("name", sorted(ROUTES))
def test_each_route_answers_its_fixture(client, name):
    got = client.get(ROUTES[name])
    assert got.status_code == 200
    file = FIXTURES / f"{name}.json"
    # To accept a deliberate change: delete the file, run once, read the new file, commit it.
    if not file.exists():
        file.write_text(json.dumps(got.json(), indent=2, ensure_ascii=False) + "\n", "utf-8")
    assert got.json() == json.loads(file.read_text("utf-8"))


def strings(value):
    if isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)
    elif isinstance(value, str):
        yield value


def test_the_report_goes_out_as_blocks_of_plain_text(client):
    blocks = client.get("/api/v1/runs/2").json()["report_blocks"]
    assert [b["type"] for b in blocks] == [
        "heading", "paragraph", "heading", "list", "table", "list", "code", "paragraph",
    ]  # fmt: skip
    assert blocks[3] == {
        "type": "list",
        "ordered": False,
        "items": ["sda: fine", "sdd: 91% full, growing about 1% a day"],
    }
    assert blocks[4]["header"] == ["Disk", "Used", "Trend"] and blocks[4]["rows"][1][1] == "91%"
    # A link stays the text the loop wrote: the phone is given nothing to open.
    assert blocks[7]["text"].startswith("See [the runbook](https://example.test/runbook) <b>")


def test_page_and_phone_say_the_same_words(client):
    page = client.get("/runs/2").text
    run = client.get("/api/v1/runs/2").json()
    for line in run["lines"] + run["state_rows"]:
        assert f"<dt>{line['label']}</dt><dd>{line['value']}</dd>" in page
    assert run["outcome_label"] in page and run["report_title"] in page
    loops = client.get("/loops").text
    for item in client.get("/api/v1/loops").json()["items"]:
        assert item["state_label"] in loops and (item["schedule_text"] or "") in loops


def test_every_time_has_its_words_beside_it(client):
    for item in client.get("/api/v1/loops").json()["items"]:
        for key in ("last_run", "last_success", "next_due"):
            assert (item[f"{key}_at"] is None) == (item[f"{key}_text"] is None)


def test_runs_take_the_pages_filters_and_page_number(client):
    got = client.get("/api/v1/runs?outcome=missed").json()
    assert (got["total"], got["items"][0]["outcome_label"]) == (1, "Missed")
    assert got["items"][0]["summary"] == "No run started at the time one was due."
    assert got["count_text"] == "1 run" and got["filters"]["outcome"]["current"] == "missed"
    assert client.get("/api/v1/runs?page=9").json()["items"] == []
    none = client.get("/api/v1/runs?loop=none-such").json()
    assert (none["total"], none["empty_title"]) == (0, "No runs match")


def test_refusals_are_sentences_in_the_one_error_shape(client):
    for path, status in (
        ("/api/v1/loops/none-such", 404),
        ("/api/v1/runs/999", 404),
        ("/api/v1/runs/abc", 404),
        ("/api/v1/runs?outcome=bogus", 400),
        ("/api/v1/runs?page=0", 400),
        ("/api/v1/nope", 404),
    ):
        got = client.get(path)
        assert got.status_code == status, path
        assert set(got.json()) == {"error"} and got.json()["error"].endswith("."), path


def test_the_phone_routes_are_read_only(client):
    origin = {"Origin": f"https://{HOST}"}
    for path in ROUTES.values():
        for method in ("post", "put", "patch", "delete"):
            assert getattr(client, method)(path, headers=origin).status_code in (404, 405), path


def test_a_phone_registers_and_forgets_its_device(client, made):
    _, db, _ = made
    token = "ab" * 32
    path = f"/api/v1/devices/{token}"
    assert client.put(path, json={"environment": "production"}).status_code == 204
    row = db.one("SELECT * FROM fk_devices")
    assert (row["token"], row["environment"]) == (token, "production")
    assert client.get(path).status_code == 405
    assert client.delete(path).status_code == 204
    assert db.one("SELECT * FROM fk_devices") is None
    for bad in (client.put("/api/v1/devices/abc", json={"environment": "production"}),
                client.delete("/api/v1/devices/abc"), client.put(path, json={})):  # fmt: skip
        assert bad.status_code == 400
        assert set(bad.json()) == {"error"} and bad.json()["error"].endswith(".")
    assert db.one("SELECT * FROM fk_devices") is None


def test_no_route_sends_the_prompt_or_a_token(client, made):
    _, _, s = made
    everything = " ".join(
        text for route in ROUTES.values() for text in strings(client.get(route).json())
    )
    assert "prompt.md" in everything  # the link, and nothing of the file
    assert "Schedule:" not in everything and (not s.token or s.token not in everything)


def test_progress_uses_the_same_rows_as_the_run_and_loop_facts(made):
    client, db, _ = made
    summary = "Two drives checked\r\n\r\nSpace left  15 GB\r\nDisk  sda\r\nDisk  sdb  (spare)"
    before = client.get("/api/v1/runs/2").json()
    db.run("UPDATE loop_runs SET summary = ? WHERE id = 2", summary)
    rows = [
        {"label": "Space left", "value": "15 GB"},
        {"label": "Disk", "value": "sda"},
        {"label": "Disk", "value": "sdb  (spare)"},
    ]
    headline = "Two drives checked"
    own = [f for f in before["lines"] if f["label"] not in ("Fullest", "Self-tests")]
    expected = {**before, "summary": headline, "findings": None, "lines": rows + own}
    assert client.get("/api/v1/runs/2").json() == expected
    assert client.get("/api/v1/loops/disk-health/runs/1767333600-12").json() == expected
    loop = client.get("/api/v1/loops/disk-health").json()
    assert loop["loop"]["summary"] == headline and loop["loop"]["lines"][:3] == rows
    assert loop["runs"]["items"][0]["summary"] == headline
    assert client.get(ROUTES["runs"]).json()["items"][0]["summary"] == headline
    # The loop index searches the complete summary, including the figures.
    index = client.get("/api/v1/loops").json()["items"]
    assert next(i for i in index if i["slug"] == "disk-health")["summary"] == summary
    assert next(i for i in index if i["slug"] == "disk-health")["headline"] == headline
    for path, first in (("/runs/2", "Started"), ("/loops/disk-health", "Purpose")):
        page = client.get(path).text
        assert page.index(headline) < page.index("<dt>Space left</dt><dd>15 GB</dd>")
        assert page.index("<dt>Disk</dt><dd>sdb  (spare)</dd>") < page.index(f"<dt>{first}</dt>")


def test_only_summary_rows_link_bare_addresses(made):
    client, db, _ = made
    url = "https://example.test/detail"
    summary = f"Check <x>\n\n<b>Drive</b>  <script> {url}"
    db.run("UPDATE loop_runs SET summary = ?, note = ? WHERE id = 2", summary, url)
    for path in ("/runs/2", "/loops/disk-health"):
        page = client.get(path).text
        assert "Check &lt;x&gt;" in page
        assert "<dt>&lt;b&gt;Drive&lt;/b&gt;</dt><dd>&lt;script&gt;" in page
        assert page.count(f'href="{url}"') == 1
    assert f"<dt>Note</dt><dd>{url}</dd>" in client.get("/runs/2").text


@pytest.mark.parametrize(
    "summary",
    [
        "All clear",
        "First line\nDisk  sda",
        "Headline\n\nDisk  sda\nAnother paragraph",
        "Headline\n\nDisk  ",
        "Headline\n\n- one\n- two",
        "Headline\n\nOne finding.\n\nAnother paragraph",
        "Headline\n\n  Missing label",
        "Headline\n\nDisk  sda\nDisk  sda",
        "Headline\n\nSite  Café\nSite  Cafe\u0301",
        "Headline\n\nstarted  yesterday",
        "Headline\n\nNext due  tomorrow",
    ],
)
def test_ambiguous_updates_stay_intact(made, summary):
    client, db, _ = made
    before = client.get("/api/v1/runs/2").json()
    db.run("UPDATE loop_runs SET summary = ? WHERE id = 2", summary)
    own = [f for f in before["lines"] if f["label"] not in ("Fullest", "Self-tests")]
    expected = {**before, "summary": summary, "findings": None, "lines": own}
    assert client.get("/api/v1/runs/2").json() == expected
    assert client.get(ROUTES["runs"]).json()["items"][0]["summary"] == summary
    assert client.get("/api/v1/loops/disk-health").json()["loop"]["summary"] == summary


@pytest.mark.parametrize("rows", ["", "\n\nPrice  £10"])
def test_findings_are_the_paragraph_under_the_headline(made, rows):
    client, db, _ = made
    summary = "Sale over\n\nBack to <full> price. No stock until May." + rows
    db.run("UPDATE loop_runs SET summary = ? WHERE id = 2", summary)
    run = client.get("/api/v1/runs/2").json()
    loop = client.get("/api/v1/loops/disk-health").json()["loop"]
    for item in (run, loop):
        assert item["summary"] == "Sale over"
        assert item["findings"] == "Back to <full> price. No stock until May."
        assert (item["lines"][0] == {"label": "Price", "value": "£10"}) == bool(rows)
    for path in ("/runs/2", "/loops/disk-health"):
        assert "<p>Back to &lt;full&gt; price. No stock until May.</p>" in client.get(path).text


def test_needs_links_match_the_page_on_both_details_and_mailed_runs(made):
    client, db, _ = made
    address = "https://shop.example/item/123?a=1&b=2"
    request = f"Check <stock> & price.\r\n{address}.\nOr https://shop.example/item/456"
    db.run("UPDATE loop_runs SET needs_human = ? WHERE id = 2", request)
    run = client.get("/api/v1/runs/2").json()
    loop = client.get("/api/v1/loops/disk-health").json()
    mailed = client.get("/api/v1/loops/disk-health/runs/1767333600-12").json()
    assert run["needs_human"] == loop["loop"]["needs_human"] == request
    linked = run["needs_html"]
    assert linked == loop["loop"]["needs_html"] == mailed["needs_html"]
    assert linked.startswith("Check &lt;stock&gt; &amp; price.<br>")
    assert linked.replace("<br>", "\n") in client.get("/runs/2").text.replace("\r\n", "\n")
    assert linked.count("<a ") == 2
    escaped = "https://shop.example/item/123?a=1&amp;b=2"
    assert f'href="{escaped}"' in linked and f">{escaped}</a>.<br>Or " in linked
    assert linked.endswith(">https://shop.example/item/456</a>")
    assert "needs_html" not in loop["runs"]["items"][0]


def test_a_summarys_links_match_the_page(made):
    client, db, _ = made
    address = "https://shop.example/item/1"
    summary = f"Sale at {address}\n\nBack <soon>: {address}.\n\nPrice  £10\nWhere  {address}"
    db.run("UPDATE loop_runs SET summary = ? WHERE id = 2", summary)
    run = client.get("/api/v1/runs/2").json()
    loop = client.get("/api/v1/loops/disk-health").json()
    page = client.get("/runs/2").text
    for item in (run, loop["loop"]):
        assert (
            item["summary"] == f"Sale at {address}"
            and item["findings"] == f"Back <soon>: {address}."
        )
        price, where = item["lines"][:2]
        assert price == {"label": "Price", "value": "£10"} and where["value"] == address
        assert item["findings_html"].startswith("Back &lt;soon&gt;: <a ")
        for html in (item["summary_html"], item["findings_html"], where["html"]):
            assert html.count("<a ") == 1 and html in page
    assert "summary_html" not in loop["runs"]["items"][0]


def test_request_markup_cannot_supply_a_link_label(made):
    client, db, _ = made
    request = '<a href="https://other.example">Buy</a> [Pay](https://shop.example)'
    db.run("UPDATE loop_runs SET needs_human = ? WHERE id = 2", request)
    linked = client.get("/api/v1/runs/2").json()["needs_html"]
    assert linked.startswith("&lt;a href=") and "&lt;/a&gt; [Pay](" in linked
    assert ">Buy</a>" not in linked and ">Pay</a>" not in linked
    assert ">https://shop.example</a>" in linked


@pytest.mark.parametrize(
    "request_text",
    [
        '<a href="javascript:alert(1)">Buy</a> http://shop.example',
        "https://shop.example@other.example/item",
        "Hidden \u202e https://shop.example/item",
        "No action needed.",
    ],
)
def test_unlinked_requests_stay_plain(made, request_text):
    client, db, _ = made
    db.run("UPDATE loop_runs SET needs_human = ? WHERE id = 2", request_text)
    run = client.get("/api/v1/runs/2").json()
    assert run["needs_human"] == request_text and "needs_html" not in run
    db.run("UPDATE loop_runs SET summary = ? WHERE id = 2", request_text)
    assert "summary_html" not in client.get("/api/v1/runs/2").json()


def test_questions_are_read_before_findings_on_run_and_loop(made):
    app, db, _ = made
    db.run(
        "UPDATE loop_runs SET summary = ?, needs_human = ? WHERE id = 2",
        "Full disk\n\nA longer finding.",
        "Move the files?",
    )
    for path in ("/runs/2", "/loops/disk-health"):
        page = app.get(path).text
        assert page.index("Move the files?") < page.index("A longer finding.")


def revisions(client):
    """Each run Today and Needs you open, with the Report's revision each list gives for it."""
    today, needs = (client.get(ROUTES["today"]).json(), client.get(ROUTES["needs"]).json())
    rows = today["attention"] + today["updates"]
    return (
        {i["run_id"]: i["report_revision"] for i in rows if i["run_id"]},
        {i["needs_run_id"]: i["needs_report_revision"] for i in needs["items"]},
    )


def without_revisions(answer):
    def keep(found):
        return {k: v for k, v in found.items() if not k.endswith("report_revision")}

    return json.loads(json.dumps(answer), object_hook=keep)


@pytest.mark.parametrize("asks", ["Renew it", ""], ids=["in both lists", "in Today alone"])
def test_a_late_report_changes_its_runs_revision_once(made, asks):
    client, db, _ = made
    done = data.finish("late", "1", "2026-01-02T11:58:00Z", "changed", "News", 86400, 9)
    sweep.store(db, [{**done, "needs_human": asks}])
    run = db.one("SELECT id FROM loop_runs WHERE loop = 'late'")["id"]
    lists = [client.get(ROUTES[n]).json() for n in ("today", "needs")]
    before = revisions(client)
    assert (
        before[0][run] is None and before[1].get(run) is None and (run in before[1]) == bool(asks)
    )

    report = {"_time": "2026-01-02T11:58:04Z", "loop": "late", "event": "report", "run": "1"}
    sweep.store(db, [{**report, "report": "Checked **4** disks"}])
    after = revisions(client)
    assert after[0][run] and (after[1].get(run) == after[0][run]) == bool(asks)
    # The revision is the only thing in the two lists that tells the phone; no other run's moves.
    assert [without_revisions(client.get(ROUTES[n]).json()) for n in ("today", "needs")] == [
        without_revisions(a) for a in lists
    ]
    for old, new in zip(before, after):
        assert {**old, run: None} == {**new, run: None}

    # The next read overlaps the last one and stores the same records again.
    sweep.store(db, [{**report, "report": "Checked **4** disks"}, {**done, "needs_human": asks}])
    assert revisions(client) == after
    sweep.store(db, [{**report, "report": "Checked **5** disks"}])
    assert revisions(client)[0][run] not in (None, after[0][run])


def test_a_row_with_no_run_or_no_report_has_no_revision(client):
    today = client.get(ROUTES["today"]).json()
    for item in today["attention"] + today["updates"]:
        has = item["run_id"] and client.get(f"/api/v1/runs/{item['run_id']}").json()["has_report"]
        assert bool(item["report_revision"]) == bool(has)
