"""loops command line.

python -m loops serve                 # web UI on :8080 plus the scheduled reads
python -m loops sweep                 # one read now
python -m loops push-phones           # the phones registered for alerts
python -m loops push-forget DEVICE    # remove one, by the characters push-phones shows
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
from zoneinfo import ZoneInfo

from fieldkit import logs, push
from fieldkit.db import DB

from . import config, sweep
from .db import open_db


def _phones(db: DB, tz: str) -> str:
    """One line per phone, newest first, each named by the start of its token, never all of it."""
    lines = []
    for p in push.phones(db):
        seen = dt.datetime.fromtimestamp(p["last_seen"], ZoneInfo(tz))
        lines.append(f"{p['device']}  {p['environment']}  last seen {seen:%Y-%m-%d %H:%M %Z}")
    return "\n".join(lines) or "No phone is registered."


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="loops")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    sub.add_parser("sweep")
    sub.add_parser("push-phones")
    sub.add_parser("push-forget").add_argument("device")
    a = ap.parse_args(argv)
    logs.setup()
    s = config.load()
    db = open_db(s.common.db_path)

    if a.cmd == "serve":
        import uvicorn  # pylint: disable=import-outside-toplevel

        from .web import create_app  # pylint: disable=import-outside-toplevel

        app = create_app(s, db, start_scheduler=True)
        port = int(os.environ.get("PORT", "8080"))
        uvicorn.run(app, host="0.0.0.0", port=port, log_config=None)  # nosec B104
        return 0
    if a.cmd == "push-phones":
        print(_phones(db, s.common.timezone))
        return 0
    if a.cmd == "push-forget":
        said = push.forget_device(db, a.device)
        print(said)
        return 0 if said == "removed" else 1
    run_id = sweep.run(db, s, trigger="cli")
    row = db.one("SELECT status FROM runs WHERE id = ?", run_id)
    return 0 if row is not None and row["status"] == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
