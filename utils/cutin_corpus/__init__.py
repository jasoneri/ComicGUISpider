"""Dual-tier SQLite click-dialogue corpus reader and incremental sync package."""

from .schema import (
    ALLOWED_OPEN_URL_HOSTS,
    KNOWN_ACTION_KINDS,
    SCHEMA_VERSION,
    USER_STATE_DDL,
    init_user_state_schema,
    is_safe_open_url,
    parse_semver,
)
from .store import BundleItem, CutinCorpusStore, DialogueLine, resolve_spider
from .sync import LIVE_TTL_HOURS, CorpusSyncManager, SyncOutcome

__all__ = [
    "ALLOWED_OPEN_URL_HOSTS",
    "BundleItem",
    "CorpusSyncManager",
    "CutinCorpusStore",
    "DialogueLine",
    "KNOWN_ACTION_KINDS",
    "LIVE_TTL_HOURS",
    "SCHEMA_VERSION",
    "SyncOutcome",
    "USER_STATE_DDL",
    "init_user_state_schema",
    "is_safe_open_url",
    "parse_semver",
    "resolve_spider",
]
