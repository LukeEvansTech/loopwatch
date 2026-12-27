"""Preference writes and replay of invented log records with a fake phone."""

import contextlib
import time
from dataclasses import replace

import pytest
from fieldkit import notify, push
from loops import __main__ as cli
from loops import alerts, sweep, view
from loops.db import open_db

from . import data
from .conftest import HOST


def test_defaults_and_guarded_overrides(made):
    client, db, _ = made
    url = "/api/v1/loops/cert-watch"
    daily = client.get(url).json()["alert"]
    assert daily["enabled"]
    assert not alerts.preference(db, "disk-health")["enabled"]
    change = {"enabled": False, "revision": daily["revision"]}
    endpoint = url + "/alerts"
    assert (
        client.put(endpoint, json=change, headers={"Origin": "https://other.test"}).status_code
        == 403
    )
    answer = client.put(endpoint, json=change, headers={"Origin": f"https://{HOST}"})
    assert answer.status_code == 200 and not answer.json()["enabled"]
    assert client.put(endpoint, json=change).status_code == 409
    assert client.put(endpoint, json={**change, "enabled": "yes"}).status_code == 422
    assert client.put("/api/v1/loops/absent/alerts", json=change).status_code == 404
    assert client.get(url).json()["alert"] == answer.json()
    assert alerts.preference(db, "link-audit")["enabled"]


def _push_on(s):
    return replace(
        s,
        repo="",
        common=replace(
            s.common, apns_topic="test", apns_key_id="test", apns_key="test", apns_team_id="test"
        ),
    )


def _fake_phone(s, monkeypatch, statuses):
    s = _push_on(s)
    records = []
    calls = []
    answers = iter(statuses)

    def send(_db, _common, title, body, **kw):
        calls.append((title, body, kw["open"]))
        return [push.Result("test", next(answers), "")]

    monkeypatch.setattr(push, "send", send)
    monkeypatch.setattr(sweep.logs, "records", lambda *_: records)
    return s, records, calls


def test_replay_and_retry_after_restart(made, monkeypatch):
    client, db, s = made
    s, records, calls = _fake_phone(s, monkeypatch, [503, 200, 503])
    sweep.run(db, s)
    assert not calls
    for slug in ["disk-health", "cert-watch"]:
        records.append(
            data.finish(slug, "91-3", "2030-03-02T04:05:06Z", "failed", "private text", 86400, 1)
        )
    records.append(
        data.finish(
            "cert-watch", "91-1", "2020-03-02T04:05:06Z", "changed", "late history", 86400, 1
        )
    )
    sweep.run(db, s)
    db = open_db(db.path)
    sweep.run(db, s)
    sweep.run(db, s)
    assert calls == [("Certificate watch", "Failed · private text", "runs/cert-watch/91-3")] * 2
    assert [r["status"] for r in notify.history(db, 10)[0]] == ["sent", "failed"]
    assert client.get("/api/v1/loops/cert-watch/runs/91-3").status_code == 200
    page = client.get("/loops/cert-watch/runs/91-3?fk_open=runs%2Fcert-watch%2F91-3")
    assert "loops://open" in page.text
    records.append(
        data.finish("cert-watch", "91-4", "2030-03-03T04:05:06Z", "changed", "private", 86400, 1)
    )
    sweep.run(db, s)
    assert calls[-1] == ("Certificate watch", "private", "runs/cert-watch/91-4")
    alerts.preference(db, "cert-watch", alerts.Change(enabled=False, revision=-1))
    alerts.preference(db, "cert-watch", alerts.Change(enabled=True, revision=1))
    sweep.run(db, s)
    assert len(calls) == 3


def test_nothing_stays_in_history_and_only_alerts_for_a_request(made, monkeypatch):
    client, db, s = made
    s, records, calls = _fake_phone(s, monkeypatch, [200, 200])
    sweep.run(db, s)
    assert alerts.preference(db, "cert-watch")["enabled"]
    for run, needs in [("31-1", "  "), ("31-2", "Choose a date.")]:
        records.append(
            data.finish(
                "cert-watch",
                run,
                "2030-03-02T04:05:06Z",
                "nothing",
                "No change.",
                86400,
                1,
                needs_human=needs,
            )
        )
    sweep.run(db, s)
    sweep.run(open_db(db.path), s)
    assert calls == [("Certificate watch needs you", "Choose a date.", "runs/cert-watch/31-2")]
    run_detail = client.get("/api/v1/loops/cert-watch/runs/31-1").json()
    assert run_detail["outcome_label"] == "Nothing to do"


def test_needs_you_replaces_the_outcome_and_survives_muting(made, monkeypatch):
    client, db, s = made
    s, records, calls = _fake_phone(s, monkeypatch, [503, 200, 200])
    sweep.run(db, s)  # the baseline includes a request
    assert not calls
    request = "Choose a date.\n" + "More detail. " * 50
    for slug, run, needs in [
        ("cert-watch", "21-1", "Check the renewal."),
        ("disk-health", "21-2", request),
        ("disk-health", "21-3", "  \n\t"),
    ]:
        records.append(
            data.finish(
                slug,
                run,
                "2030-03-02T04:05:06Z",
                "changed",
                "private summary",
                86400,
                1,
                needs_human=needs,
                state="private state",
            )
        )
    sweep.run(db, s)
    assert len(calls) == 2
    alerts.preference(db, "cert-watch", alerts.Change(enabled=False, revision=-1))
    db = open_db(db.path)
    sweep.run(db, s)
    sweep.run(db, s)
    renewal = ("Certificate watch needs you", "Check the renewal.", "runs/cert-watch/21-1")
    preview = " ".join(request.split())[:499].rstrip() + "…"
    assert calls == [renewal, ("Disk health needs you", preview, "runs/disk-health/21-2"), renewal]
    run = client.get("/api/v1/loops/disk-health/runs/21-2").json()
    assert run["needs_human"] == request.strip()


@pytest.mark.parametrize(
    "outcome, summary, body",
    [
        (
            "changed",
            data.UPDATE,
            data.UPDATE.split("\n\nFullest", maxsplit=1)[0].replace("\n\n", "\n"),
        ),
        ("changed", "One new item\n\nPrice  £10", "One new item"),
        ("changed", "First line\nnot in the agreed shape", "First line"),
        ("changed", "", "Changed"),
        ("partial", "Shop not read\n\nIt refused.", "Partial · Shop not read\nIt refused."),
        ("changed", "Sale\n\n" + "Long. " * 90, "Sale\n" + ("Long. " * 90)[:239] + "…"),
    ],
)
def test_an_alert_has_the_headline_and_the_start_of_the_findings(outcome, summary, body):
    row = {"loop_name": "Disk health", "outcome": outcome, "summary": summary, "needs_human": ""}
    assert view.alert_message(row) == ("Disk health", body)


def test_crash_is_reported_without_channel_urls(settings, monkeypatch):
    s = settings(LOOPS_LOGS_URL="https://logs.example.test", APPRISE_URLS="test://unused")
    db = open_db(s.common.db_path)
    calls = []

    def crash(*_args):
        raise RuntimeError("internal detail")

    monkeypatch.setattr(sweep.logs, "records", lambda *_: [])
    monkeypatch.setattr(alerts, "dispatch", crash)
    monkeypatch.setattr(notify, "send", lambda *args, **_kw: calls.append(args) or "sent")
    with pytest.raises(RuntimeError):
        sweep.run(db, s)
    assert calls[0][:3] == ("", "Problem: the read crashed", "RuntimeError")
    assert db.one("SELECT status FROM runs")["status"] == "failed"


def test_mute_then_unmute_during_delivery_cancels_remaining_run(made, monkeypatch):
    _, db, s = made
    alerts.dispatch(db, s, 0)
    calls = []

    def send(_db, _common, event, *_args, **_kwargs):
        calls.append(event)
        alerts.preference(db, "cert-watch", alerts.Change(enabled=False, revision=-1))
        alerts.preference(db, "cert-watch", alerts.Change(enabled=True, revision=1))
        return alerts.delivery.Result((), "sent")

    monkeypatch.setattr(alerts.delivery, "deliver", send)
    records = [
        data.finish("cert-watch", run, "2030-01-01T10:00:00Z", "changed", "", 86400, 1)
        for run in ("91-3", "91-4")
    ]
    sweep.store(db, records)
    alerts.dispatch(db, s, 0)
    alerts.dispatch(db, s, 0)
    assert calls == ["loop:cert-watch:91-3"]
    assert [
        r["state"]
        for r in db.all(
            "SELECT d.state FROM loop_deliveries d JOIN loop_runs r ON r.id=d.run_id"
            " WHERE r.run IN ('91-3','91-4') ORDER BY r.run"
        )
    ] == ["sent", "muted"]


def test_failed_read_is_reported_once_until_recovery(settings, monkeypatch):
    s = settings(LOOPS_LOGS_URL="https://logs.example.test", APPRISE_URLS="test://unused")
    db = open_db(s.common.db_path)
    calls = []
    broken = True

    def records(*_args):
        if broken:
            raise RuntimeError("private detail")
        return []

    monkeypatch.setattr(sweep.logs, "records", records)
    monkeypatch.setattr(notify, "send", lambda *args, **_kw: calls.append(args) or "sent")
    sweep.run(db, s)
    sweep.run(db, s)
    assert len(calls) == 1 and calls[0][0] == "" and "private detail" not in str(calls)
    broken = False
    sweep.run(db, s)
    broken = True
    sweep.run(db, s)
    assert len(calls) == 2


def _tokens(db):
    return {r["token"] for r in db.all("SELECT token FROM fk_devices")}


def test_retention_only_uses_the_setting_given_to_the_fixture(settings):
    assert settings(APNS_KEEP_DAYS="0").common.apns_keep_days == 0
    assert settings().common.apns_keep_days == 90


@pytest.mark.parametrize("unlimited", [False, True])
def test_phone_retention_at_send_time(made, monkeypatch, unlimited):
    _, db, s = made
    monkeypatch.setattr(time, "time", lambda: 1_800_000_000.0)  # before the new finish
    s = _push_on(s)
    if unlimited:
        s = replace(s, common=replace(s.common, apns_keep_days=0))
    records, sent = [], []

    def one(_db, _client, token, *_args):
        sent.append(token)
        return push.Result(token[:8], 200, "")

    # Everything of push.send but the signing and the request to Apple.
    monkeypatch.setattr(push, "provider_token", lambda *_: "signed")
    monkeypatch.setattr(push, "_client", contextlib.nullcontext)
    monkeypatch.setattr(push, "_one", one)
    monkeypatch.setattr(sweep.logs, "records", lambda *_: records)
    old, kept = "ab" * 32, "cd" * 32
    push.register(db, old, "production", now=time.time() - 91 * 86400)
    push.register(db, kept, "production", now=time.time() - 89 * 86400)
    sweep.run(db, s)  # the baseline sends nothing, so it drops nothing
    assert not sent and _tokens(db) == {old, kept}
    records.append(
        data.finish("cert-watch", "91-3", "2030-03-02T04:05:06Z", "changed", "Renewed.", 86400, 1)
    )
    sweep.run(db, s)
    expected = [kept, old] if unlimited else [kept]
    assert sent == expected and _tokens(db) == set(expected)


def test_the_commands_list_the_phones_and_remove_one(made, monkeypatch, capsys):
    _, db, _ = made
    monkeypatch.setattr(cli.logs, "setup", lambda: None)

    def run(*argv):
        code = cli.main(list(argv))
        return code, capsys.readouterr().out.splitlines()

    assert run("push-phones") == (0, ["No phone is registered."])
    first, twin, other = "ab" * 32, "ab" * 4 + "ef" * 28, "cd" * 32
    push.register(db, first, "production", now=1767323045)
    push.register(db, other, "sandbox", now=1767409445)
    listed = [
        "cdcdcdcd  sandbox  last seen 2026-01-03 03:04 UTC",
        "abababab  production  last seen 2026-01-02 03:04 UTC",
    ]
    assert run("push-phones") == (0, listed)  # the start of each token and no more
    push.register(db, twin, "production")
    for device, why in [
        ("abababab", "2 phones start with that"),
        ("ffff", "no phone starts with that"),
        ("", "no device given"),
    ]:
        code, said = run("push-forget", device)
        assert code == 1 and len(said) == 1 and why in said[0]
        assert _tokens(db) == {first, twin, other}
    assert run("push-forget", "cdcdcdcd") == (0, ["removed"])
    assert _tokens(db) == {first, twin}
