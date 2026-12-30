"""Prices a loop follows: what a read stores, what counts as gone, and what page and phone say."""

import json
from pathlib import Path

import pytest
from loops import prices, sweep
from loops.db import open_db

from . import data

FIXTURE = Path(__file__).parent / "fixtures" / "phone" / "prices.json"
PATH = "/loops/car-prices/prices"


def tables(db):
    return [
        [tuple(r) for r in db.all(f"SELECT * FROM {t} ORDER BY 1, 2, 3")]
        for t in ("price_reads", "price_items", "price_points")
    ]


def cheapest(client):
    return [p["value"] for p in client.get("/api/v1" + PATH).json()["trend"]["points"]]


def by_title(found):
    return {i["title"]: i for i in found}


@pytest.fixture
def kept(made):
    client, db, _ = made
    assert sweep.store(db, data.PRICES) == (4, 0)
    return client, db


def test_reads_stored_again_or_backwards_change_nothing(kept, tmp_path):
    _, db = kept
    before = tables(db)
    assert sweep.store(db, list(reversed(data.PRICES))) == (4, 0)
    assert tables(db) == before
    other = open_db(tmp_path / "other.db")
    sweep.store(other, list(reversed(data.PRICES)))
    assert tables(other) == before


def test_what_is_listed_new_moved_and_gone(kept):
    client, db = kept
    got = prices.view(db, "car-prices", "UTC")
    assert [i["title"] for i in got["items"]] == ["Saloon, white", "Estate, blue", "Saloon, grey"]
    now = by_title(got["items"])
    assert now["Saloon, white"]["badge_label"] == "New"
    assert now["Saloon, white"]["seen_text"] == "First seen 2 Jan"
    blue = now["Estate, blue"]
    assert (blue["price_text"], blue["badge_label"], blue["tone"]) == ("£20,250", "Down £750", "ok")
    assert (
        blue["history_text"] == "£21,000 on 30 Dec 2025, £20,750 on 31 Dec 2025, £20,250 on 1 Jan"
    )
    assert blue["seen_text"] == "First seen 30 Dec 2025 or earlier"
    assert now["Saloon, grey"]["badge_label"] == "Up £500"
    assert [i["seen_text"] for i in got["gone"]] == ["Seen 30 Dec 2025 to 31 Dec 2025"]
    assert got["summary"] == (
        "3 items listed; 2 below your order, £20,500. Last read Fri 2 Jan 2026, 07:00."
    )
    assert cheapest(client) == [20000, 20000, 20250, 19950]


def test_a_part_read_calls_nothing_gone_and_stays_off_the_chart(kept):
    client, db = kept
    part = data.prices(
        "car-prices", "2026-01-03T07:00:00Z", [(*data.CAR_C, 22500)], complete="false"
    )
    assert sweep.store(db, [part]) == (1, 0)
    got = prices.view(db, "car-prices", "UTC")
    assert len(got["items"]) == 3 and len(got["gone"]) == 1
    assert len(cheapest(client)) == 4


@pytest.mark.parametrize(
    "change",
    [
        {"read_at": "yesterday"},
        {"read_at": "9999-12-31T23:59:59Z"},
        {"read_at": "0001-01-01T00:00:00Z"},
        {"complete": "perhaps"},
        {"source": ""},
        {"money": ""},
        {"items": '[{"url": "https://a.example/1", "title": "\\ud800", "price": 1}]'},
        {"items": "[" * 200000},
        {"items": "not json"},
        {"items": "[]", "complete": "false"},
        {"items": '[{"url": "https://a.example/a b", "title": "x", "price": 1}]'},
        {"items": '[{"url": "https://a.example/1", "title": "x", "price": 1' + "0" * 350 + "}]"},
        {"items": '[{"url": "javascript:alert(1)", "title": "x", "price": 1}]'},
        {"items": '[{"url": "https://a.example/1", "title": "x", "price": "1"}]'},
        {"items": '[{"url": "https://a.example/1", "title": "x", "price": NaN}]'},
        {"items": '["x"]'},
    ],
)
def test_a_read_out_of_shape_is_skipped_whole(made, change):
    _, db, _ = made
    assert sweep.store(db, [{**data.PRICES[0], **change}]) == (0, 1)
    assert tables(db) == [[], [], []]


def test_the_phone_gets_its_fixture_in_the_pages_words(kept):
    client, _ = kept
    got = client.get("/api/v1" + PATH).json()
    # To accept a deliberate change: delete the file, run once, read the new file, commit it.
    if not FIXTURE.exists():
        FIXTURE.write_text(json.dumps(got, indent=2, ensure_ascii=False) + "\n", "utf-8")
    assert got == json.loads(FIXTURE.read_text("utf-8"))
    page = client.get(PATH).text
    for item in got["items"] + got["gone"]:
        assert f'href="{item["url"]}"' in page and item["price_text"] in page
        assert item["seen_text"] in page and (item["history_text"] or "") in page
    assert got["summary"] in page


def test_outside_text_is_escaped(made):
    client, db, _ = made
    row = ("x", "<script>alert(1)</script>", "<b>dealer</b>", 100)
    sweep.store(db, [data.prices("car-prices", "2026-01-02T07:00:00Z", [row])])
    page = client.get(PATH).text
    assert "<script>alert(1)" not in page and "<b>dealer" not in page


def test_only_a_loop_with_prices_offers_them(kept):
    client, _ = kept
    assert PATH in client.get("/loops/car-prices").text
    assert client.get("/api/v1/loops/car-prices").json()["prices"] == {
        "label": "Prices",
        "path": PATH,
        "count_text": "4 items",
    }
    assert "/prices" not in client.get("/loops/cert-watch").text
    assert client.get("/api/v1/loops/cert-watch").json()["prices"] is None
    assert "No prices yet" in client.get("/loops/cert-watch/prices").text
    assert client.get("/loops/no-such/prices").status_code == 404
    assert client.get("/api/v1/loops/no-such/prices").status_code == 404


def test_a_whole_read_with_nothing_in_it_means_all_have_gone(kept):
    _, db = kept
    assert sweep.store(db, [data.prices("car-prices", "2026-01-03T07:00:00Z", [])]) == (1, 0)
    got = prices.view(db, "car-prices", "UTC")
    assert (len(got["items"]), len(got["gone"])) == (0, 4)


def test_a_loop_keeps_to_one_currency(kept):
    _, db = kept
    other = {**data.prices("car-prices", "2026-01-03T07:00:00Z", [(*data.CAR_A, 1)]), "money": "$"}
    assert sweep.store(db, [other]) == (0, 1)


def test_a_read_sent_twice_with_other_items_keeps_the_first(kept):
    _, db = kept
    before = tables(db)
    sweep.store(db, [data.prices("car-prices", "2026-01-02T07:00:00Z", [("z", "Van", "", 5)])])
    assert tables(db) == before


def test_pence_are_shown_and_noise_is_not(made):
    client, db, _ = made
    for day, price in ((1, 199.99), (2, 199.80)):
        sweep.store(
            db, [data.prices("car-prices", f"2026-01-0{day}T07:00:00Z", [(*data.CAR_A, price)])]
        )
    for day, price in ((1, 0.3), (2, 0.30000000000000004)):
        rec = data.prices("feed-digest", f"2026-01-0{day}T07:00:00Z", [(*data.CAR_A, price)])
        sweep.store(db, [{**rec, "mark": ""}])
    item = client.get("/api/v1" + PATH).json()["items"][0]
    assert (item["price_text"], item["badge_label"]) == ("£199.80", "Down £0.19")
    assert client.get("/loops/feed-digest/prices").status_code == 200


def test_the_order_prices_are_fetched_in_changes_nothing(made, monkeypatch):
    """Two sources read in turn, one link in both, and an old read that is stored last."""
    client, db, _ = made
    a, b, c = data.CAR_A, data.CAR_B, data.CAR_C
    reads = [
        ("2025-12-31T07:00:00Z", "Zeta Motors", [(*a, 300), (*b, 200)]),
        ("2025-12-31T08:00:00Z", "Alpha Motors", [(*a, 110), (*c, 150)]),
        ("2026-01-01T07:00:00Z", "Zeta Motors", [(*a, 280)]),
        ("2026-01-01T08:00:00Z", "Alpha Motors", [(*a, 120), (*c, 150)]),
        ("2025-12-30T07:00:00Z", "Zeta Motors", [(*a, 310), (*b, 210)]),
    ]
    for at, source, rows in reads:
        assert sweep.store(db, [data.prices("car-prices", at, rows, source=source)]) == (1, 0)
    got = prices.view(db, "car-prices", "UTC")
    page = client.get(PATH).text
    assert [
        (i["source"], i["price"], i["badge_label"], i["history_text"]) for i in got["items"]
    ] == [
        ("Alpha Motors", 120, "Up £10", "£110 on 31 Dec 2025, £120 on 1 Jan"),
        ("Alpha Motors", 150, None, None),
        ("Zeta Motors", 280, "Down £30", "£310 on 30 Dec 2025, £300 on 31 Dec 2025, £280 on 1 Jan"),
    ]
    assert [(i["price"], i["badge_label"], i["seen_text"]) for i in got["gone"]] == [
        (200, "Down £10", "Seen 30 Dec 2025 to 31 Dec 2025")
    ]
    trend = client.get("/api/v1" + PATH).json()["trend"]
    assert [p["value"] for p in trend["points"]] == [210, 110, 120]
    assert [p["value"] for p in trend["line"]["points"]] == [260, 175, 150]
    # The same page as from prices in order of time alone.
    monkeypatch.setattr(prices, "POINTS", "SELECT * FROM price_points WHERE loop = ? ORDER BY at")
    assert prices.view(db, "car-prices", "UTC") == got
    assert client.get(PATH).text == page


def test_a_loops_prices_are_read_without_a_sort(made):
    _, db, _ = made
    with db.tx() as c:  # several seasons: 60 items a day for three years, in two loops
        c.execute(
            "WITH RECURSIVE n(i) AS (SELECT 0 UNION ALL SELECT i + 1 FROM n WHERE i < 131399)"
            " INSERT INTO price_points (loop, source, url, at, price)"
            " SELECT 'loop-' || (i % 2), 'source-' || (i / 2 % 3), 'https://motors.example/' ||"
            " (i / 2 % 60), strftime('%Y-%m-%dT07:00:00Z', '2023-01-01', (i / 120) || ' days'), i"
            " FROM n"
        )
        for statistics in (False, True):
            if statistics:
                c.execute("ANALYZE")
            plan = [
                r["detail"] for r in c.execute("EXPLAIN QUERY PLAN " + prices.POINTS, ("loop-1",))
            ]
            assert any("SEARCH price_points" in step for step in plan), plan
            assert not any("TEMP B-TREE" in step for step in plan), plan
