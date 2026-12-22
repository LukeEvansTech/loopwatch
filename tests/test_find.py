"""The search box above each list: runs are in pages, so the server searches them, for the page
and the phone alike; the other lists are whole on the page. Every loop is invented."""

import html
import re

import pytest
from loops import status, sweep, view

from . import data

OLD = "Renewed the café certificate."


@pytest.fixture
def client(made):
    """More runs than fit a page, with the one to find older than them all."""
    client, db, _ = made
    many = [
        data.finish("mail-poll", f"7-{n}", f"2026-01-01T{n // 60:02d}:{n % 60:02d}:30Z", "nothing", f"Poll {n}.", 2400, 1)
        for n in range(60)
    ]  # fmt: skip
    old = data.finish("mail-poll", "7-old", "2025-12-01T00:00:00Z", "partial", OLD, 2400, 1)
    sweep.store(db, [*many, {**old, "note": "Wildcard skipped"}])
    return client


@pytest.mark.parametrize("path", ["runs", "loops/mail-poll"])
@pytest.mark.parametrize("q", ["cafe", "CERTIFICATE mail-poll", "partial wildcard", " café "])
def test_a_run_past_the_first_page_is_found(client, path, q):
    assert OLD not in client.get(f"/{path}").text
    assert OLD in client.get(f"/{path}", params={"q": q}).text
    got = client.get(f"/api/v1/{path}", params={"q": q}).json()
    got = got if path == "runs" else got["runs"]
    assert (got["total"], got["items"][0]["summary"]) == (1, OLD)


@pytest.mark.parametrize("path", ["runs", "loops/mail-poll"])
def test_every_word_must_match_and_an_empty_answer_names_the_search(client, path):
    page = html.unescape(client.get(f"/{path}", params={"q": "cafe healthy"}).text)
    assert "No runs match “cafe healthy”" in page and 'id="results"' in page
    got = client.get(f"/api/v1/{path}", params={"q": "cafe healthy"}).json()
    assert got["empty_title"] == "No runs match “cafe healthy”"
    # a blank search is no search
    assert OLD not in client.get(f"/{path}?q=+").text


def test_a_run_is_found_by_the_words_its_row_shows(made):
    """Every outcome and app-worded summary, stored or worked out from the clock."""
    client, _, _ = made
    rows = client.get("/api/v1/runs").json()["items"]
    assert {"Running", "Missed", "No finish"} & {r["outcome_label"] for r in rows}
    for row in rows:
        q = f"{row['loop']} {row['outcome_label']} {row['summary'] or ''}"
        got = client.get("/api/v1/runs", params={"q": q}).json()["items"]
        assert row["id"] in [r["id"] for r in got], q


def test_an_open_run_is_found_as_running_then_as_unfinished(made, monkeypatch):
    client, db, _ = made
    sweep.store(db, [data.start("mail-poll", "9-1", "2026-01-02T11:50:00Z", 900, 2400)])

    def found(q):
        return client.get("/api/v1/runs", params={"q": f"mail-poll {q}"}).json()["total"]

    assert (found("running"), found("no finish")) == (1, 0)
    monkeypatch.setattr(view, "now", lambda: status.moment("2026-01-02T12:30:00Z"))
    assert (found("running"), found("no finish")) == (0, 1)


def test_the_search_stays_in_the_page_links_and_beside_the_filters(client):
    page = client.get("/runs?q=poll&loop=mail-poll&outcome=nothing").text
    assert "/runs?q=poll&amp;loop=mail-poll&amp;outcome=nothing&amp;page=2" in page
    assert "/loops/mail-poll?q=poll&amp;page=2" in client.get("/loops/mail-poll?q=poll").text


def test_lists_that_are_whole_search_on_the_page(made):
    client, db, _ = made
    sweep.store(db, data.PRICES)
    loop = data.PRICES[0]["loop"]
    for path, ids in (
        ("/", "needs"),
        ("/loops", "loops retired"),
        (f"/loops/{loop}/prices", "listed gone"),
    ):
        page = client.get(path).text
        assert f'data-find="{ids}"' in page, path
        for name in ids.split():
            assert page.count(f'id="{name}"') == 1, (path, name)
    words = re.findall(r'data-q="([^"]*)"', client.get(f"/loops/{loop}/prices").text)
    assert words and not any("£" in q for q in words)
