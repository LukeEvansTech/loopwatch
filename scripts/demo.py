"""The pages on localhost with invented loops, for a look in a browser. No scheduler and no
settings for the log store or GitHub, so nothing here reaches a network; the data is the
tests' own (``tests/data.py``), moved in time so it ends now, in a throwaway database.

    python scripts/demo.py [port]
"""

import datetime as dt
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

for name in [n for n in os.environ if n.startswith("LOOPS_")]:
    del os.environ[name]
os.environ["LOOPS_DATA"] = tempfile.mkdtemp(prefix="loops-demo-")
os.environ["LOOPS_REPO"] = "example/loops"
os.environ["LOOPS_ALLOWED_HOSTS"] = "localhost,127.0.0.1"

import uvicorn  # noqa: E402  pylint: disable=wrong-import-position
from fieldkit import runs  # noqa: E402  pylint: disable=wrong-import-position
from loops import config  # noqa: E402  pylint: disable=wrong-import-position
from loops import sweep  # noqa: E402  pylint: disable=wrong-import-position
from loops.db import open_db  # noqa: E402  pylint: disable=wrong-import-position
from loops.web import create_app  # noqa: E402  pylint: disable=wrong-import-position
from tests import data  # noqa: E402  pylint: disable=wrong-import-position

shift = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(data.NOW)


def moved(rec: dict) -> dict:
    out = dict(rec)
    for key in ("_time", "due", "read_at"):
        if key in out:
            out[key] = (dt.datetime.fromisoformat(out[key][:19] + "+00:00") + shift).isoformat()
    return out


data.RECORDS[:] = [moved(r) for r in data.RECORDS]
settings = config.load()
db = open_db(settings.common.db_path)
data.seed(db)
sweep.store(db, [moved(r) for r in data.PRICES])
db.run("UPDATE runs SET started = ?, finished = ?", runs.now(), runs.now())
port = int(sys.argv[1]) if len(sys.argv) > 1 else 8799
uvicorn.run(create_app(settings, db), host="127.0.0.1", port=port)
