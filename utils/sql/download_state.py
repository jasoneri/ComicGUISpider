from __future__ import annotations

from utils import conf

from . import SqlRecorder


class DownloadStateStore:
    """Query persisted downloaded state for id_and_md5-capable items."""

    def __init__(self, sql_factory=SqlRecorder):
        self._sql = sql_factory()

    @staticmethod
    def _md5_by_item(items) -> dict[str, object]:
        lookup = {}
        for item in items or []:
            if not hasattr(item, "id_and_md5"):
                continue
            _, item_md5 = item.id_and_md5()
            if item_md5:
                lookup[item_md5] = item
        return lookup

    def downloaded_md5s(self, items) -> set[str]:
        if not conf.isDeduplicate:
            return set()
        md5_lookup = self._md5_by_item(items)
        if not md5_lookup:
            return set()
        return self._sql.batch_check_dupe(list(md5_lookup))

    def downloaded_items(self, items) -> list:
        md5_lookup = self._md5_by_item(items)
        if not md5_lookup:
            return []
        downloaded_md5s = self.downloaded_md5s(md5_lookup.values())
        return [item for item_md5, item in md5_lookup.items() if item_md5 in downloaded_md5s]

    @staticmethod
    def _parse_pages(item) -> int:
        raw = getattr(item, "pages", None)
        if raw is None:
            return 0
        try:
            return max(0, int(str(raw).strip()))
        except (TypeError, ValueError):
            return 0

    def check_newer_version(self, items) -> dict[str, int]:
        """Return {item_md5: delta} where remote pages > recorded_pages > 0."""
        md5_lookup = self._md5_by_item(items)
        if not md5_lookup:
            return {}
        recorded_map = self._sql.batch_get_pages(list(md5_lookup))
        deltas: dict[str, int] = {}
        for item_md5, item in md5_lookup.items():
            recorded_pages = int(recorded_map.get(item_md5, 0) or 0)
            remote_pages = self._parse_pages(item)
            if recorded_pages > 0 and remote_pages > recorded_pages:
                deltas[item_md5] = remote_pages - recorded_pages
        return deltas

    def filter_pending(self, items, running_ids=(), *, bypass_downloaded: bool = False) -> tuple[list, dict]:
        skip_info = {"running": 0, "downloaded": 0}
        if not items:
            return [], skip_info

        running_lookup = set(running_ids or ())
        downloaded_lookup = set() if bypass_downloaded else self.downloaded_md5s(items)
        pending = []
        for item in items:
            if not hasattr(item, "id_and_md5"):
                pending.append(item)
                continue
            _, item_md5 = item.id_and_md5()
            if item_md5 in running_lookup:
                skip_info["running"] += 1
                continue
            if not bypass_downloaded and not getattr(item, "_allow_update_redownload", False) and item_md5 in downloaded_lookup:
                skip_info["downloaded"] += 1
                continue
            pending.append(item)
        return pending, skip_info
