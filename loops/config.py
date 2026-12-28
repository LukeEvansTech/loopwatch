"""Settings from the environment. Every value has a default that works on a laptop."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from fieldkit import net
from fieldkit.config import Common, env_str

from . import catalogue, signed

REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
LABEL = re.compile(r"[A-Za-z0-9_.-]+")


@dataclass(frozen=True)
class Settings:
    common: Common
    schedule: str  # the app's own reads, five-field cron
    logs_url: str = ""
    logs_app: str = "loops"  # the stream label the loops' records carry
    repo: str = ""  # owner/name of the catalogue repository; empty: no catalogue
    token: str = field(default="", repr=False)  # read-only, for the catalogue repository
    allowed_hosts: str = ""  # comma separated; with the public URL's host, the only names served
    # The keys a record may be signed with (signed.py): a loop's own, else the shared ones. More
    # than one for a loop only while its key changes.
    record_keys: dict[str, tuple[str, ...]] = field(default_factory=dict, repr=False)
    record_key: tuple[str, ...] = field(default=(), repr=False)
    refuse_unsigned: bool = False

    @property
    def checks_records(self) -> bool:
        return bool(self.record_keys or self.record_key)

    def keys_for(self, loop: str) -> tuple[str, ...]:
        """A loop with keys of its own is held to them: the shared key does not fit it."""
        return self.record_keys.get(loop) or self.record_key


def _keys(raw: str) -> tuple[str, ...]:
    """One key, or several with a comma between them; empty when one of them is not a key."""
    keys = tuple(k.strip() for k in raw.split(","))
    return keys if all(signed.KEY.fullmatch(k) for k in keys) else ()


def _record_key() -> tuple[str, ...]:
    """`LOOPS_RECORD_KEY`. A value that is not a key stops the app at start-up, and is not
    repeated in the message."""
    raw = env_str("LOOPS_RECORD_KEY")
    if raw and not _keys(raw):
        raise ValueError(
            "LOOPS_RECORD_KEY needs 32 or more letters, digits or _ + / = - in each key"
        )
    return _keys(raw)


def _record_keys() -> dict[str, tuple[str, ...]]:
    """`LOOPS_RECORD_KEYS`: `<loop>=<key>` for each loop with a key of its own, with spaces or
    line ends between them. One that cannot be read stops the app; the message has its place."""
    out: dict[str, tuple[str, ...]] = {}
    for n, entry in enumerate(env_str("LOOPS_RECORD_KEYS").split(), 1):
        loop, _, raw = entry.partition("=")
        keys = _keys(raw)
        if not catalogue.SLUG.fullmatch(loop) or not keys or loop in out:
            raise ValueError(
                f"LOOPS_RECORD_KEYS: entry {n} is not <loop>=<key>, with each loop once and"
                " 32 or more letters, digits or _ + / = - in each key"
            )
        out[loop] = keys
    return out


def _refuse_unsigned(checks: bool) -> bool:
    """`LOOPS_UNSIGNED_RECORDS`, by default `accept`. Another word, or `refuse` with no key to
    check a signature with, stops the app at start-up."""
    raw = env_str("LOOPS_UNSIGNED_RECORDS", "accept")
    if raw not in ("accept", "refuse"):
        raise ValueError(f"LOOPS_UNSIGNED_RECORDS is not accept or refuse: {raw}")
    if raw == "refuse" and not checks:
        raise ValueError(
            "LOOPS_UNSIGNED_RECORDS=refuse needs LOOPS_RECORD_KEYS or LOOPS_RECORD_KEY"
        )
    return raw == "refuse"


def load() -> Settings:
    repo = env_str("LOOPS_REPO")
    if repo and not REPO.fullmatch(repo):
        raise ValueError("LOOPS_REPO must be owner/name")
    logs_app = env_str("LOOPS_LOGS_APP", "loops")
    if not LABEL.fullmatch(logs_app):  # it is written into a query
        raise ValueError("LOOPS_LOGS_APP must be letters, digits, dot, dash or underscore")
    record_keys, record_key = _record_keys(), _record_key()
    s = Settings(
        common=replace(Common.load("LOOPS"), apprise_urls=""),
        schedule=env_str("LOOPS_SCHEDULE", "*/5 * * * *"),
        logs_url=env_str("LOOPS_LOGS_URL").rstrip("/"),
        logs_app=logs_app,
        repo=repo,
        token=env_str("LOOPS_GITHUB_TOKEN"),
        allowed_hosts=env_str("LOOPS_ALLOWED_HOSTS"),
        record_keys=record_keys,
        record_key=record_key,
        refuse_unsigned=_refuse_unsigned(bool(record_keys or record_key)),
    )
    net.set_agent(f"loops/{s.common.version} (+https://github.com/LukeEvansTech/loopwatch)")
    return s
