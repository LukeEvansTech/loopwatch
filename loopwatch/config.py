"""Settings from the environment. Every value has a default that works on a laptop."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from fieldkit import net
from fieldkit.config import Common, env_str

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


def load() -> Settings:
    repo = env_str("LOOPWATCH_REPO")
    if repo and not REPO.fullmatch(repo):
        raise ValueError("LOOPWATCH_REPO must be owner/name")
    logs_app = env_str("LOOPWATCH_LOGS_APP", "loops")
    if not LABEL.fullmatch(logs_app):  # it is written into a query
        raise ValueError("LOOPWATCH_LOGS_APP must be letters, digits, dot, dash or underscore")
    s = Settings(
        common=Common.load("LOOPWATCH"),
        schedule=env_str("LOOPWATCH_SCHEDULE", "*/5 * * * *"),
        logs_url=env_str("LOOPWATCH_LOGS_URL").rstrip("/"),
        logs_app=logs_app,
        repo=repo,
        token=env_str("LOOPWATCH_GITHUB_TOKEN"),
        allowed_hosts=env_str("LOOPWATCH_ALLOWED_HOSTS"),
    )
    net.set_agent(f"loopwatch/{s.common.version} (+https://github.com/LukeEvansTech/loopwatch)")
    return s
