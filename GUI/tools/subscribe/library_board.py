# -*- coding: utf-8 -*-
"""Library waterfall board — cards map, filter paint, dispose lifecycle."""
from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, CaptionLabel, FlowLayout, ScrollArea

from utils.i18n import t
from utils.subscription.library import LocalLibraryStore
from utils.zh_conv import zh_match

from .card import SubscribeCard
from .common import subscribe_site_indexes
from .cover_session import CoverSession

if TYPE_CHECKING:
    from GUI.tools.workspace import ToolWorkspaceWindow


class LibraryBoard(QWidget):
    """Main pane: empty state + FlowLayout cards + status chrome slots stay on host header."""

    def __init__(
        self,
        host: "ToolWorkspaceWindow",
        *,
        cover_session: CoverSession,
        on_card_selected: Callable[[str], None],
        on_card_delete_requested: Callable[[str], None],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._host = host
        self.cover_session = cover_session
        self._on_card_selected = on_card_selected
        self._on_card_delete_requested = on_card_delete_requested
        self.cards: list[SubscribeCard] = []
        self.cards_by_key: dict[str, SubscribeCard] = {}
        self.batch_selected_keys: set[str] = set()
        self.filter_site_index: int | None = None
        self.filter_query: str = ""
        self.setObjectName("SubscribeMainPane")
        self._build_ui()

    def _build_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(6)

        self.empty_label = BodyLabel(t("暂无追更书目\n在预览勾选后点「加入订阅」"), self)
        self.empty_label.setObjectName("SubscribeEmptyLabel")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.hide()
        main_layout.addWidget(self.empty_label)

        self.scroll = ScrollArea(self)
        self.scroll.setObjectName("SubscribeScrollArea")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.cards_host = QWidget(self.scroll)
        self.cards_host.setObjectName("SubscribeCardsHost")
        self.cards_layout = FlowLayout(self.cards_host, needAni=False)
        self.cards_layout.setContentsMargins(0, 0, 10, 12)
        self.cards_layout.setHorizontalSpacing(12)
        self.cards_layout.setVerticalSpacing(12)
        self.scroll.setWidget(self.cards_host)
        main_layout.addWidget(self.scroll, 1)

        self.status_bar = QWidget(self)
        self.status_bar.setObjectName("SubscribeStatusBar")
        self.status_bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        status_layout = QVBoxLayout(self.status_bar)
        # placeholder — host replaces with real status strip after construct
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.setSpacing(0)
        main_layout.addWidget(self.status_bar, 0)

    def attach_status_bar(self, status_bar: QWidget) -> None:
        layout = self.layout()
        old = self.status_bar
        index = layout.indexOf(old)
        layout.removeWidget(old)
        old.deleteLater()
        self.status_bar = status_bar
        layout.insertWidget(index, status_bar, 0)

    def dispose_card_widget(self, card: SubscribeCard) -> None:
        if card is None:
            return
        card.hide()
        card.set_card_selected(False)
        self.cards_layout.removeWidget(card)
        card.deleteLater()

    def clear_cards(self) -> None:
        self.cover_session.invalidate_covers()
        cards = list(self.cards)
        self.cards.clear()
        self.cards_by_key.clear()
        for card in cards:
            self.dispose_card_widget(card)
        while self.cards_layout.count():
            leftover = self.cards_layout.takeAt(0)
            if leftover is None:
                continue
            leftover.hide()
            leftover.deleteLater()

    def remove_card(self, card_key: str) -> SubscribeCard | None:
        key = str(card_key or "")
        card = self.cards_by_key.get(key)
        if card is None:
            return None
        self.cover_session.forget_card(key)
        self.batch_selected_keys.discard(key)
        if card in self.cards:
            self.cards.remove(card)
        self.cards_by_key.pop(key, None)
        self.dispose_card_widget(card)
        return card

    def set_selection_visual(self, card_key: str | None) -> None:
        key = str(card_key or "")
        for other_key, card in self.cards_by_key.items():
            card.set_card_selected(bool(key) and other_key == key)

    def ordered_card_keys(self) -> list[str]:
        return [card.card_key for card in self.cards]

    def set_batch_selected(self, card_keys) -> set[str]:
        valid = {str(k) for k in (card_keys or ()) if str(k) in self.cards_by_key}
        self.batch_selected_keys = valid
        for key, card in self.cards_by_key.items():
            card.set_batch_checked(key in valid)
        return set(self.batch_selected_keys)

    def toggle_batch_card(self, card_key: str, checked: bool | None = None) -> set[str]:
        key = str(card_key or "")
        if key not in self.cards_by_key:
            return set(self.batch_selected_keys)
        next_val = (key not in self.batch_selected_keys) if checked is None else bool(checked)
        if next_val:
            self.batch_selected_keys.add(key)
        else:
            self.batch_selected_keys.discard(key)
        self.cards_by_key[key].set_batch_checked(next_val)
        return set(self.batch_selected_keys)

    def clear_batch_selection(self) -> None:
        self.batch_selected_keys.clear()
        for card in self.cards_by_key.values():
            card.set_batch_checked(False)

    def refresh(
        self,
        *,
        library: LocalLibraryStore,
        selected_card_key: str | None,
        count_label: CaptionLabel,
    ) -> str | None:
        """Rebuild cards from library. Returns selected key still present, else None."""
        self.clear_cards()
        allowed = subscribe_site_indexes()
        filter_site = self.filter_site_index
        query = str(self.filter_query or "").strip()
        rows = []
        for site_index, book in library.iter_all_books():
            site_index = int(site_index)
            if site_index not in allowed:
                continue
            if filter_site is not None and site_index != int(filter_site):
                continue
            if query:
                haystack = " ".join(
                    str(part)
                    for part in (
                        LocalLibraryStore.book_title(book),
                        getattr(book, "artist", ""),
                        " ".join(getattr(book, "tags", None) or ()),
                        getattr(book, "sub_dir", ""),
                    )
                    if part
                )
                if not zh_match(haystack, query):
                    continue
            rows.append((site_index, book))
        total_allowed = sum(
            1
            for site_index, _book in library.iter_all_books()
            if int(site_index) in allowed
        )
        count = len(rows)
        if filter_site is None or count == total_allowed:
            count_label.setText(t("%s 部", count))
        else:
            count_label.setText(t("%s 部", f"{count}/{total_allowed}"))
        if not rows:
            self.batch_selected_keys.clear()
            if filter_site is None:
                self.empty_label.setText(t("暂无追更书目\n在预览勾选后点「加入订阅」"))
            else:
                self.empty_label.setText(t("当前站点筛选下无书目\n可切换站点或选「全部」"))
            self.empty_label.show()
            self.scroll.hide()
            return None
        self.empty_label.hide()
        self.scroll.show()
        for site_index, book in rows:
            card_key = f"{site_index}:{LocalLibraryStore.book_unique_url(book) or id(book)}"
            card = SubscribeCard(self.cards_host, book, site_index=site_index, card_key=card_key)
            card.selected.connect(self._on_card_selected)
            card.batch_toggled.connect(lambda k, c: self.toggle_batch_card(k, c))
            card.delete_requested.connect(self._on_card_delete_requested)
            card.set_batch_checked(card_key in self.batch_selected_keys)
            self.cards.append(card)
            self.cards_by_key[card_key] = card
            self.cards_layout.addWidget(card)
            self.cover_session.apply_cover_for_card(card)
        self.batch_selected_keys.intersection_update(self.cards_by_key.keys())
        if selected_card_key and selected_card_key in self.cards_by_key:
            return selected_card_key
        return None

    def show_empty_after_delete(self, count_label: CaptionLabel) -> None:
        if not self.cards:
            self.empty_label.show()
            self.scroll.hide()
            count_label.setText(t("%s 部", 0))
        else:
            count_label.setText(t("%s 部", len(self.cards)))
