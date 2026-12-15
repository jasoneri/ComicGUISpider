"""Windows file-lock-immune dual-tier click-dialogue store and sampler."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import random
import sqlite3
import time

from loguru import logger

from utils.config import conf_dir, ori_path
from variables import VER, Spider

from .schema import KNOWN_ACTION_KINDS, init_user_state_schema, is_safe_open_url, parse_semver

DEFAULT_RESIDENT_DB_NAME = "cutin_resident.db"
DEFAULT_LIVE_DB_NAME = "cutin_live.db"
DEFAULT_USER_STATE_DB_NAME = "cutin_user_state.db"

_DIALOGUE_SELECT_SQL = (
    "SELECT "
    "d.line_uid, d.topic_kind, d.nsfw_tier, d.context_site, d.trigger_slot, "
    "d.text, d.emotion_preset, d.action_kind, d.btn_label, d.bundle_uid, "
    "d.valid_from, d.valid_until, d.weight, d.min_client_ver, d.ext_json, "
    "COALESCE(b.nsfw_tier, 0) "
    "FROM dialogue_lines AS d "
    "LEFT JOIN ags_bundles AS b ON d.bundle_uid = b.bundle_uid "
    "WHERE d.is_active = 1 AND d.nsfw_tier <= ?"
)

_BUNDLE_ITEMS_SELECT_SQL = (
    "SELECT "
    "bundle_uid, sort_order, work_kind, display_title, search_keyword, "
    "creator_name, event_tag, ext_json "
    "FROM ags_bundle_items "
    "WHERE bundle_uid = ? "
    "ORDER BY sort_order ASC, id ASC"
)


@dataclass(frozen=True, slots=True)
class BundleItem:
    bundle_uid: str
    sort_order: int
    work_kind: str
    display_title: str
    search_keyword: str
    creator_name: str
    event_tag: str
    ext_json: str


@dataclass(frozen=True, slots=True)
class DialogueLine:
    line_uid: str
    topic_kind: str
    nsfw_tier: int
    context_site: str
    trigger_slot: str
    text: str
    emotion_preset: str
    action_kind: str | None
    btn_label: str | None
    bundle_uid: str | None
    valid_from: str | None
    valid_until: str | None
    weight: int
    min_client_ver: str
    ext_json: str
    source_tier: str = "resident"
    keywords: tuple[str, ...] = ()
    bundle_items: tuple[BundleItem, ...] = ()
    action_url: str | None = None

    def parsed_ext(self) -> dict:
        try:
            obj = json.loads(self.ext_json or "{}")
            return obj if isinstance(obj, dict) else {}
        except (TypeError, ValueError):
            return {}


def resolve_spider(site: Spider | int | str | None) -> tuple[Spider | None, str | None]:
    """Normalize a site index, Spider enum, or spider name into (Spider | None, spider_name | None)."""
    if site is None:
        return None, None
    if isinstance(site, Spider):
        return site, site.spider_name
    if isinstance(site, int):
        try:
            sp = Spider(site)
            return sp, sp.spider_name
        except ValueError:
            return None, None
    name = str(site).strip().lower()
    if not name or name == "*":
        return None, None
    for sp in Spider:
        if sp.spider_name == name:
            return sp, sp.spider_name
    return None, name


class CutinCorpusStore:
    """Short-lived-connection reader over resident + live SQLite DBs and user state DB."""

    def __init__(
        self,
        *,
        resident_db_path: Path | str | None = None,
        live_db_path: Path | str | None = None,
        user_state_db_path: Path | str | None = None,
        client_ver: str | None = None,
    ):
        self.resident_db_path = (
            Path(resident_db_path)
            if resident_db_path is not None
            else ori_path.joinpath("__temp", DEFAULT_RESIDENT_DB_NAME)
        )
        self.live_db_path = (
            Path(live_db_path)
            if live_db_path is not None
            else ori_path.joinpath("__temp", DEFAULT_LIVE_DB_NAME)
        )
        self.user_state_db_path = (
            Path(user_state_db_path)
            if user_state_db_path is not None
            else Path(conf_dir).joinpath(DEFAULT_USER_STATE_DB_NAME)
        )
        self._client_ver_override = client_ver
        self._last_line_uid: str | None = None

    @property
    def client_ver(self) -> str:
        return str(self._client_ver_override if self._client_ver_override is not None else VER)

    @staticmethod
    def _open_preset_ro(db_path: Path) -> sqlite3.Connection:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        return sqlite3.connect(uri, uri=True, timeout=2.0)

    def _open_user_state(self) -> sqlite3.Connection:
        self.user_state_db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.user_state_db_path), timeout=3.0)
        init_user_state_schema(conn)
        return conn

    def _read_tier_candidates(
        self,
        db_path: Path,
        source_tier: str,
        *,
        allow_nsfw: bool,
        spider_name: str | None,
        trigger_slot: str,
        today: str,
        client_ver_tuple: tuple[int, int, int],
    ) -> list[DialogueLine]:
        if not db_path.is_file() or db_path.stat().st_size <= 0:
            return []
        max_nsfw = 2 if allow_nsfw else 0
        conn: sqlite3.Connection | None = None
        results: list[DialogueLine] = []
        try:
            conn = self._open_preset_ro(db_path)
            rows = conn.execute(_DIALOGUE_SELECT_SQL, (max_nsfw,)).fetchall()
            bundle_cache: dict[str, tuple[BundleItem, ...]] = {}
            for row in rows:
                (
                    line_uid,
                    topic_kind,
                    nsfw_tier,
                    context_site,
                    row_trigger_slot,
                    text,
                    emotion_preset,
                    raw_action_kind,
                    raw_btn_label,
                    raw_bundle_uid,
                    valid_from,
                    valid_until,
                    weight,
                    min_client_ver,
                    ext_json,
                    bundle_nsfw_tier,
                ) = row

                # Site gating
                norm_site = str(context_site or "*").strip().lower() or "*"
                if norm_site != "*":
                    if not spider_name or norm_site != spider_name:
                        continue

                # Trigger slot gating
                norm_slot = str(row_trigger_slot or "click_any").strip() or "click_any"
                if norm_slot not in ("click_any", trigger_slot):
                    continue

                # Date window gating
                if valid_from and today < str(valid_from):
                    continue
                if valid_until and today > str(valid_until):
                    continue

                # Client SemVer gating
                if parse_semver(min_client_ver) > client_ver_tuple:
                    continue

                # Action degradation & bundle resolution
                action_kind = str(raw_action_kind).strip() if raw_action_kind else None
                btn_label = str(raw_btn_label).strip() if raw_btn_label else None
                bundle_uid = str(raw_bundle_uid).strip() if raw_bundle_uid else None
                bundle_items: tuple[BundleItem, ...] = ()
                keywords: tuple[str, ...] = ()
                action_url: str | None = None

                if action_kind not in KNOWN_ACTION_KINDS:
                    # Unknown future action_kind degrades safely to pure text dialogue
                    action_kind = None
                    btn_label = None
                    bundle_uid = None
                elif action_kind in ("open_shortcuts", "replay_tour", "open_tool_workspace", "open_conf_dialog"):
                    if not btn_label:
                        action_kind = None
                        btn_label = None
                    bundle_uid = None
                elif action_kind == "open_url":
                    bundle_uid = None
                    try:
                        ext_obj = json.loads(ext_json or "{}")
                    except (TypeError, ValueError):
                        ext_obj = {}
                    raw_url = ext_obj.get("url") if isinstance(ext_obj, dict) else None
                    if btn_label and is_safe_open_url(raw_url):
                        action_url = str(raw_url).strip()
                    else:
                        action_kind = None
                        btn_label = None
                        action_url = None
                elif action_kind == "ags_inject":
                    if (not allow_nsfw and int(bundle_nsfw_tier or 0) > 0) or not bundle_uid or not btn_label:
                        action_kind = None
                        btn_label = None
                        bundle_uid = None
                    else:
                        if bundle_uid not in bundle_cache:
                            b_rows = conn.execute(_BUNDLE_ITEMS_SELECT_SQL, (bundle_uid,)).fetchall()
                            bundle_cache[bundle_uid] = tuple(
                                BundleItem(
                                    bundle_uid=str(br[0]),
                                    sort_order=int(br[1]),
                                    work_kind=str(br[2]),
                                    display_title=str(br[3]),
                                    search_keyword=str(br[4]),
                                    creator_name=str(br[5]),
                                    event_tag=str(br[6]),
                                    ext_json=str(br[7]),
                                )
                                for br in b_rows
                                if str(br[4] or "").strip()
                            )
                        bundle_items = bundle_cache[bundle_uid]
                        keywords = tuple(item.search_keyword.strip() for item in bundle_items if item.search_keyword.strip())
                        if not keywords:
                            action_kind = None
                            btn_label = None
                            bundle_uid = None

                results.append(
                    DialogueLine(
                        line_uid=str(line_uid),
                        topic_kind=str(topic_kind),
                        nsfw_tier=int(nsfw_tier),
                        context_site=norm_site,
                        trigger_slot=norm_slot,
                        text=str(text),
                        emotion_preset=str(emotion_preset or "happy"),
                        action_kind=action_kind,
                        btn_label=btn_label,
                        bundle_uid=bundle_uid,
                        valid_from=str(valid_from) if valid_from else None,
                        valid_until=str(valid_until) if valid_until else None,
                        weight=max(1, int(weight or 1)),
                        min_client_ver=str(min_client_ver or "2.13.0"),
                        ext_json=str(ext_json or "{}"),
                        source_tier=source_tier,
                        keywords=keywords,
                        bundle_items=bundle_items,
                        action_url=action_url,
                    )
                )
            return results
        except (sqlite3.DatabaseError, OSError) as exc:
            logger.warning(f"[cutin_corpus] failed reading {source_tier} DB ({db_path}): {exc}")
            return []
        finally:
            if conn is not None:
                conn.close()

    def list_candidates(
        self,
        *,
        site: Spider | int | str | None = None,
        trigger_slot: str = "click_any",
        today: str | None = None,
    ) -> list[DialogueLine]:
        """Return all eligible dialogue lines merged across synced resident and live DBs."""
        spider_enum, spider_name = resolve_spider(site)
        allow_nsfw = bool(spider_enum is not None and spider_enum in Spider.specials())
        today_str = str(today or date.today().isoformat())
        ver_tuple = parse_semver(self.client_ver)

        merged: dict[str, DialogueLine] = {}
        for line in self._read_tier_candidates(
            self.resident_db_path,
            "resident",
            allow_nsfw=allow_nsfw,
            spider_name=spider_name,
            trigger_slot=trigger_slot,
            today=today_str,
            client_ver_tuple=ver_tuple,
        ):
            merged[line.line_uid] = line

        for line in self._read_tier_candidates(
            self.live_db_path,
            "live",
            allow_nsfw=allow_nsfw,
            spider_name=spider_name,
            trigger_slot=trigger_slot,
            today=today_str,
            client_ver_tuple=ver_tuple,
        ):
            merged[line.line_uid] = line

        return list(merged.values())

    def _get_seen_counts(self, line_uids: list[str]) -> dict[str, int]:
        if not line_uids or not self.user_state_db_path.is_file():
            return {}
        conn: sqlite3.Connection | None = None
        try:
            conn = self._open_user_state()
            placeholders = ",".join("?" for _ in line_uids)
            rows = conn.execute(
                f"SELECT line_uid, seen_count FROM line_state WHERE line_uid IN ({placeholders})",
                line_uids,
            ).fetchall()
            return {str(r[0]): int(r[1]) for r in rows}
        except (sqlite3.DatabaseError, OSError) as exc:
            logger.debug(f"[cutin_corpus] read seen_counts failed: {exc}")
            return {}
        finally:
            if conn is not None:
                conn.close()

    def score_candidates(
        self,
        candidates: list[DialogueLine],
        *,
        site: Spider | int | str | None = None,
    ) -> list[tuple[DialogueLine, float]]:
        """Compute effective sampling weights for *candidates*."""
        if not candidates:
            return []
        _, spider_name = resolve_spider(site)
        seen_map = self._get_seen_counts([line.line_uid for line in candidates])
        scored: list[tuple[DialogueLine, float]] = []
        for line in candidates:
            weight = float(max(1, line.weight))
            seen_count = seen_map.get(line.line_uid, 0)
            if seen_count == 0:
                weight *= 3.5 if line.source_tier == "live" else 3.0
            if spider_name and line.context_site == spider_name:
                weight *= 2.5
            scored.append((line, weight))
        return scored

    def sample_dialogue(
        self,
        *,
        site: Spider | int | str | None = None,
        trigger_slot: str = "click_any",
        today: str | None = None,
        last_line_uid: str | None = None,
        record_seen: bool = True,
        rng: random.Random | None = None,
    ) -> DialogueLine | None:
        """Sample a weighted dialogue line and optionally record seen_count."""
        candidates = self.list_candidates(site=site, trigger_slot=trigger_slot, today=today)
        if not candidates:
            return None

        avoid_uid = last_line_uid if last_line_uid is not None else self._last_line_uid
        if avoid_uid and len(candidates) >= 2:
            filtered = [line for line in candidates if line.line_uid != avoid_uid]
            if filtered:
                candidates = filtered

        scored = self.score_candidates(candidates, site=site)
        lines = [item[0] for item in scored]
        weights = [item[1] for item in scored]
        picker = rng if rng is not None else random
        chosen = picker.choices(lines, weights=weights, k=1)[0]
        self._last_line_uid = chosen.line_uid
        if record_seen:
            self.record_line_seen(chosen.line_uid)
        return chosen

    def record_line_seen(self, line_uid: str) -> None:
        now_ts = int(time.time())
        conn: sqlite3.Connection | None = None
        try:
            conn = self._open_user_state()
            with conn:
                conn.execute(
                    "INSERT INTO line_state(line_uid, seen_count, last_seen_at, action_clicked_count) "
                    "VALUES (?, 1, ?, 0) "
                    "ON CONFLICT(line_uid) DO UPDATE SET "
                    "seen_count = seen_count + 1, last_seen_at = excluded.last_seen_at",
                    (str(line_uid), now_ts),
                )
        except (sqlite3.DatabaseError, OSError) as exc:
            logger.debug(f"[cutin_corpus] record_line_seen failed: {exc}")
        finally:
            if conn is not None:
                conn.close()

    def record_action_clicked(self, line_uid: str) -> None:
        conn: sqlite3.Connection | None = None
        try:
            conn = self._open_user_state()
            with conn:
                conn.execute(
                    "INSERT INTO line_state(line_uid, seen_count, last_seen_at, action_clicked_count) "
                    "VALUES (?, 0, 0, 1) "
                    "ON CONFLICT(line_uid) DO UPDATE SET "
                    "action_clicked_count = action_clicked_count + 1",
                    (str(line_uid),),
                )
        except (sqlite3.DatabaseError, OSError) as exc:
            logger.debug(f"[cutin_corpus] record_action_clicked failed: {exc}")
        finally:
            if conn is not None:
                conn.close()

    def get_line_state(self, line_uid: str) -> dict[str, int]:
        default = {"seen_count": 0, "last_seen_at": 0, "action_clicked_count": 0}
        if not self.user_state_db_path.is_file():
            return default
        conn: sqlite3.Connection | None = None
        try:
            conn = self._open_user_state()
            row = conn.execute(
                "SELECT seen_count, last_seen_at, action_clicked_count FROM line_state WHERE line_uid = ?",
                (str(line_uid),),
            ).fetchone()
            if not row:
                return default
            return {
                "seen_count": int(row[0]),
                "last_seen_at": int(row[1]),
                "action_clicked_count": int(row[2]),
            }
        except (sqlite3.DatabaseError, OSError):
            return default
        finally:
            if conn is not None:
                conn.close()

    def get_sync_state(self, key: str, default: str | None = None) -> str | None:
        if not self.user_state_db_path.is_file():
            return default
        conn: sqlite3.Connection | None = None
        try:
            conn = self._open_user_state()
            row = conn.execute("SELECT val FROM sync_state WHERE key = ?", (str(key),)).fetchone()
            return str(row[0]) if row is not None else default
        except (sqlite3.DatabaseError, OSError):
            return default
        finally:
            if conn is not None:
                conn.close()

    def set_sync_state(self, key: str, val: str) -> None:
        conn: sqlite3.Connection | None = None
        try:
            conn = self._open_user_state()
            with conn:
                conn.execute(
                    "INSERT INTO sync_state(key, val) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET val = excluded.val",
                    (str(key), str(val)),
                )
        except (sqlite3.DatabaseError, OSError) as exc:
            logger.debug(f"[cutin_corpus] set_sync_state({key}) failed: {exc}")
        finally:
            if conn is not None:
                conn.close()
