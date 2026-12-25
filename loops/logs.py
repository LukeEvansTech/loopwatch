"""Reads the loops' records from VictoriaLogs. A failed read raises; it never looks empty."""

from __future__ import annotations

import json

from fieldkit import net

# shortcut: one answer holds the whole window, reports included (100,000 bytes each at most);
# read the first 28 days a day at a time if a store ever outgrows this.
MAX_BYTES = 200_000_000


def records(base: str, app: str, seconds: int) -> list[dict]:
    """Every record of every loop in the last ``seconds``. ``app`` is the stream label."""
    r = net.request(
        "POST",
        f"{base}/select/logsql/query",
        form={"query": f'_time:{int(seconds)}s {{app="{app}"}}'},
        idempotent=True,  # a query changes nothing, so a retry is safe
        max_bytes=MAX_BYTES,
    )
    out = []
    # Not splitlines(): it also ends a line at U+2028 and others, which JSON text may hold as they are.
    # What is not UTF-8 is read as U+FFFD, as the catalogue does.
    for line in r.body.decode("utf-8", "replace").split("\n"):
        if not line.strip():
            continue
        rec = json.loads(line)
        # The server can break off after answering 200 and leave an error in the body.
        if not isinstance(rec, dict) or "_time" not in rec:
            raise ValueError("the log store answered with something that is not a record")
        out.append(rec)
    return out
