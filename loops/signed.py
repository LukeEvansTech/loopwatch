"""The signature a loop's record can carry, and when a record is taken.

A signed record has three more fields, all text: ``sig_version`` ("1"), ``sig_time`` (when it was
signed, in whole seconds since 1970, ten digits) and ``sig`` (HMAC-SHA256, 64 lowercase
hexadecimal characters). What is signed, byte for byte, in UTF-8 (LF is one 0x0A byte):

    <app>/run/1 LF <loop> LF <run> LF <event> LF <sig_time> LF
    then for every other field, in the order of the names:
    <name> SPACE <length of the value in bytes> LF <value> LF

``<app>`` is the label the records are read by; ``run/1`` says that this is a run record and which
form it has, so the signature of another kind of record never fits. The first five parts cannot
hold a line feed, and each value's length is written before it, so the bytes can be read back in
one way only: two different records never give the same bytes.

The other fields are the record's own as the log store hands them back. Every value is text and an
empty one is left out, because the store does not keep it. ``_msg`` counts under the name it is sent
by, ``summary``. The store's own fields, whose names start with ``_``, are not signed; the app takes
nothing from them but ``_time``, and dates a signed record by ``sig_time`` instead.

The key is used as it stands, as text. The program that signs has the same rule: a change here is a
new version there too.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import re
from typing import Any

from .status import FORMAT

VERSION = "1"
FIELDS = ("sig_version", "sig_time", "sig")
HEAD = ("app", "loop", "run", "event")
KEY = re.compile(r"[A-Za-z0-9_+/=-]{32,}")
_RUN = re.compile(r"[A-Za-z0-9:-]{0,80}")  # empty for an event that belongs to no run
_EVENT = re.compile(r"[a-z]{1,20}")
_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
_TIME = re.compile(r"[1-9][0-9]{9}")
_SIG = re.compile(r"[0-9a-f]{64}")
# The oldest record the app ever asks the log store for (sweep.RETENTION_S), so a first read takes
# everything it finds there. SKEW_S is how far the two clocks may be apart.
MAX_AGE_S, SKEW_S = 28 * 86400, 600


class Refused(ValueError):
    """Why a record is not taken. The text is fixed, so it can be shown, logged and counted."""


def marks(own: dict[str, tuple[str, ...]], shared: tuple[str, ...]) -> list[str]:
    """One mark for each key and the loop it is for, so that a read can tell a key it did not have
    before. A key is long and random, so it cannot be found from its mark."""
    held = [(loop, key) for loop, keys in own.items() for key in keys] + [("", k) for k in shared]
    return sorted(hashlib.sha256(f"{loop}={key}".encode()).hexdigest() for loop, key in held)


def _fields(rec: dict[str, Any]) -> dict[str, str]:
    """The fields that are signed one by one, under the names they were sent by."""
    out: dict[str, str] = {}
    for name, value in rec.items():
        if name in FIELDS or name in HEAD or (name.startswith("_") and name != "_msg"):
            continue
        name = "summary" if name == "_msg" else name
        if not isinstance(value, str) or not _NAME.fullmatch(name) or name in out:
            raise Refused("incomplete signature")
        if value:
            out[name] = value
    return out


def signature(key: str, app: str, rec: dict[str, Any], at: str) -> str:
    """The signature of a record signed at ``at``. Its head is checked by ``check``."""
    head = (f"{app}/run/{VERSION}", rec["loop"], rec.get("run") or "", rec["event"], at)
    text = "".join(f"{part}\n" for part in head).encode()
    for name, value in sorted(_fields(rec).items()):
        # A lone surrogate, which JSON can spell, has no UTF-8 form: it must not stop the read.
        raw = value.encode("utf-8", "surrogatepass")
        text += f"{name} {len(raw)}\n".encode() + raw + b"\n"
    return hmac.new(key.encode(), text, hashlib.sha256).hexdigest()


def check(
    rec: dict[str, Any], app: str, keys: tuple[str, ...], refuse_unsigned: bool, now: float
) -> str:
    """The time a record was signed, as the app stores one; empty for a record taken without a
    checked signature. Raises ``Refused`` for one that is not taken. ``keys`` are those of the loop
    the record names.

    Without a key for that loop no signature can be checked. Such a record counts as unsigned, so
    that a loop can sign its records before the app has its key."""
    if not keys:
        if refuse_unsigned:
            raise Refused("no key for this loop")
        return ""
    if not any(rec.get(f) for f in FIELDS):
        if refuse_unsigned:
            raise Refused("not signed")
        return ""
    version, at, sig = (rec.get(f) for f in FIELDS)
    if version != VERSION:
        raise Refused("unknown signature version")
    run, event = rec.get("run") or "", rec.get("event")
    if (
        not (isinstance(at, str) and _TIME.fullmatch(at))
        or not (isinstance(sig, str) and _SIG.fullmatch(sig))
        or not (isinstance(run, str) and _RUN.fullmatch(run))
        or not (isinstance(event, str) and _EVENT.fullmatch(event))
    ):
        raise Refused("incomplete signature")
    # Every key is tried, so the time taken does not say which one fitted.
    fits = [hmac.compare_digest(signature(k, app, rec, at), sig) for k in keys]
    if not any(fits):
        raise Refused("wrong signature")
    age = now - int(at)
    if age > MAX_AGE_S + SKEW_S:
        raise Refused("signed too long ago")
    if age < -SKEW_S:
        raise Refused("signed in the future")
    return dt.datetime.fromtimestamp(int(at), dt.timezone.utc).strftime(FORMAT)
