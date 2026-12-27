"""Every test starts from only the settings it names, in an empty folder, with the clock at
``data.NOW``. Nothing here reaches a network: the log store and GitHub are faked per test."""

import os

import pytest
from fastapi.testclient import TestClient
from loops import config, status, view
from loops.db import open_db
from loops.web import create_app

from . import data

HOST = "loops.example.test"


@pytest.fixture
def settings(tmp_path, monkeypatch):
    def build(**env):
        monkeypatch.delenv("APNS_KEEP_DAYS", raising=False)
        for name in list(os.environ):
            if name.startswith("LOOPS_") or name in ("APP_VERSION", "APPRISE_URLS"):
                monkeypatch.delenv(name)
        monkeypatch.setenv("LOOPS_DATA", str(tmp_path))
        monkeypatch.setenv("LOOPS_TZ", "UTC")
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        return config.load()

    return build


@pytest.fixture
def made(settings, monkeypatch):
    """The app over the invented data: (client, db, settings)."""
    monkeypatch.setattr(view, "now", lambda: status.moment(data.NOW))
    s = settings(
        LOOPS_PUBLIC_URL=f"https://{HOST}",
        LOOPS_REPO="example/loops",
        LOOPS_LOGS_URL="https://logs.example.test",
        LOOPS_SCHEDULE="*/5 * * * *",
    )
    db = open_db(s.common.db_path)
    data.seed(db)
    return TestClient(create_app(s, db), base_url=f"https://{HOST}"), db, s
