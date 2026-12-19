"""Client-runtime schema and version helpers for cutin dialogue corpus and user state."""

from __future__ import annotations

import re
import sqlite3
from urllib.parse import urlsplit

SCHEMA_VERSION = "1"
ALLOWED_OPEN_URL_HOSTS: tuple[str, ...] = ("101114105.xyz", "github.com")
KNOWN_ACTION_KINDS: frozenset[str | None] = frozenset({
    None,
    "ags_inject",
    "open_shortcuts",
    "replay_tour",
    "open_tool_workspace",
    "open_conf_dialog",
    "open_url",
})


def is_safe_open_url(url: object) -> bool:
    """Return True iff *url* is an HTTPS URL whose hostname is in ALLOWED_OPEN_URL_HOSTS."""
    if not isinstance(url, str):
        return False
    raw = url.strip()
    if not raw:
        return False
    if any(ch == "\\" or ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in raw):
        return False
    try:
        parts = urlsplit(raw)
    except ValueError:
        return False
    if parts.scheme.lower() != "https":
        return False
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        return False
    try:
        port = parts.port
    except ValueError:
        return False
    if port is not None and port != 443:
        return False
    hostname = (parts.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        return False
    return any(hostname == host or hostname.endswith("." + host) for host in ALLOWED_OPEN_URL_HOSTS)

USER_STATE_DDL = """
CREATE TABLE IF NOT EXISTS line_state (
    line_uid             TEXT PRIMARY KEY,
    seen_count           INTEGER NOT NULL DEFAULT 0,
    last_seen_at         INTEGER NOT NULL DEFAULT 0,
    action_clicked_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sync_state (
    key TEXT PRIMARY KEY,
    val TEXT NOT NULL
);
"""

_SEMVER_PART_RE = re.compile(r"(\d+)")


def init_user_state_schema(conn: sqlite3.Connection) -> None:
    """Initialize persistent user state DB (never overwritten by remote corpus updates)."""
    conn.execute("PRAGMA journal_mode=DELETE;")
    conn.executescript(USER_STATE_DDL)
    conn.execute("PRAGMA journal_mode=DELETE;")


def parse_semver(ver: str | None) -> tuple[int, int, int]:
    """Parse version string like 'v2.13.0' or '2.14.1-beta' into a 3-int tuple."""
    raw = str(ver or "").strip().lstrip("vV")
    parts = raw.split(".") if raw else []
    nums: list[int] = []
    for part in parts[:3]:
        m = _SEMVER_PART_RE.match(part.strip())
        nums.append(int(m.group(1)) if m else 0)
    while len(nums) < 3:
        nums.append(0)
    return (nums[0], nums[1], nums[2])
