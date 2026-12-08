# -*- coding: utf-8 -*-
"""Visual manager dialog for persistent Remap Rules (CGS-UX-06)."""
from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QVBoxLayout,
)
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    FluentIcon as FIF,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    TableView,
)

from utils import conf
from utils.remap_rules import RemapRule, RemapRuleStore, get_remap_store


class RemapRulesDialog(QDialog):
    """Manage persistent download title/collection remap rules."""

    def __init__(self, parent=None, *, store: RemapRuleStore | None = None):
        super().__init__(parent)
        self.store = store or get_remap_store()
        self._rules: list[RemapRule] = []
        self._editing_rule_id: str | None = None
        self.setObjectName("RemapRulesDialog")
        self.setWindowTitle("映射规则管理")
        self.setMinimumSize(820, 460)
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(StrongBodyLabel("长期映射规则", self))
        self.search_edit = LineEdit(self)
        self.search_edit.setObjectName("RemapSearchEdit")
        self.search_edit.setPlaceholderText("搜索站点 / 原标题 / 目标标题")
        self.search_edit.textChanged.connect(lambda _t: self.refresh())
        top.addWidget(self.search_edit, 1)
        root.addLayout(top)

        self.table = TableView(self)
        self.table.setObjectName("RemapRulesTable")
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._model = QStandardItemModel(self.table)
        self._model.setHorizontalHeaderLabels(["站点", "源匹配模式", "Book ID", "目标目录名", "跳过合集"])
        self.table.setModel(self._model)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.doubleClicked.connect(lambda _idx: self.load_selected_rule_for_edit())
        root.addWidget(self.table, 1)

        form_row1 = QHBoxLayout()
        form_row1.setSpacing(6)
        self.site_edit = LineEdit(self)
        self.site_edit.setPlaceholderText("站点 (*=全部)")
        self.site_edit.setText("*")
        self.site_edit.setFixedWidth(110)
        self.pattern_edit = LineEdit(self)
        self.pattern_edit.setPlaceholderText("源标题关键字或 re:正则")
        self.book_id_edit = LineEdit(self)
        self.book_id_edit.setPlaceholderText("Book ID (可选)")
        self.book_id_edit.setFixedWidth(140)
        form_row1.addWidget(self.site_edit)
        form_row1.addWidget(self.pattern_edit, 2)
        form_row1.addWidget(self.book_id_edit)
        root.addLayout(form_row1)

        form_row2 = QHBoxLayout()
        form_row2.setSpacing(6)
        self.target_edit = LineEdit(self)
        self.target_edit.setPlaceholderText("映射目标目录名")
        self.pick_target_dir_btn = PushButton(FIF.FOLDER, "从本地书库选择目录", self)
        self.pick_target_dir_btn.setObjectName("RemapPickTargetDirBtn")
        self.pick_target_dir_btn.clicked.connect(lambda _checked=False: self.pick_target_directory())
        self.skip_collection_check = CheckBox("跳过合集", self)
        form_row2.addWidget(self.target_edit, 1)
        form_row2.addWidget(self.pick_target_dir_btn)
        form_row2.addWidget(self.skip_collection_check)
        root.addLayout(form_row2)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.add_btn = PrimaryPushButton(FIF.ADD, "记住并立即应用", self)
        self.add_btn.setObjectName("RemapAddRuleBtn")
        self.add_btn.clicked.connect(self.add_rule_from_inputs)
        self.edit_btn = PushButton(FIF.EDIT, "编辑选中", self)
        self.edit_btn.setObjectName("RemapEditRuleBtn")
        self.edit_btn.clicked.connect(self.load_selected_rule_for_edit)
        self.cancel_edit_btn = PushButton(FIF.CANCEL, "取消编辑", self)
        self.cancel_edit_btn.setObjectName("RemapCancelEditBtn")
        self.cancel_edit_btn.clicked.connect(self.cancel_editing)
        self.cancel_edit_btn.hide()
        self.delete_btn = PushButton(FIF.DELETE, "删除选中", self)
        self.delete_btn.setObjectName("RemapDeleteRuleBtn")
        self.delete_btn.clicked.connect(self.delete_selected_rule)
        self.status_label = CaptionLabel("", self)
        self.status_label.setObjectName("RemapStatusLabel")
        actions.addWidget(self.add_btn)
        actions.addWidget(self.edit_btn)
        actions.addWidget(self.cancel_edit_btn)
        actions.addWidget(self.delete_btn)
        actions.addStretch(1)
        actions.addWidget(self.status_label)
        root.addLayout(actions)

    def refresh(self) -> None:
        query = self.search_edit.text().strip()
        self._rules = self.store.list_rules(query)
        self._model.setRowCount(0)
        for rule in self._rules:
            row = [
                QStandardItem(rule.site),
                QStandardItem(rule.source_pattern),
                QStandardItem(rule.book_id),
                QStandardItem(rule.target_title),
                QStandardItem("是" if rule.skip_collection else "否"),
            ]
            row[0].setData(rule.id, Qt.ItemDataRole.UserRole)
            self._model.appendRow(row)
        if self._editing_rule_id and not any(r.id == self._editing_rule_id for r in self._rules):
            self._reset_edit_mode()
        self.status_label.setText(f"共 {len(self._rules)} 条规则（新下载即时生效）")

    def _selected_rule(self) -> RemapRule | None:
        sel = self.table.selectionModel()
        if sel is None or not sel.hasSelection():
            return None
        row = sel.selectedRows()[0].row()
        if 0 <= row < len(self._rules):
            return self._rules[row]
        return None

    def load_selected_rule_for_edit(self) -> RemapRule | None:
        rule = self._selected_rule()
        if rule is None:
            self.status_label.setText("请先选择要编辑的规则")
            return None
        self._editing_rule_id = rule.id
        self.site_edit.setText(rule.site or "*")
        self.pattern_edit.setText(rule.source_pattern)
        self.book_id_edit.setText(rule.book_id)
        self.target_edit.setText(rule.target_title)
        self.skip_collection_check.setChecked(bool(rule.skip_collection))
        self.add_btn.setText("保存修改并立即应用")
        self.cancel_edit_btn.show()
        self.status_label.setText(f"正在编辑规则：{rule.source_pattern or rule.book_id}")
        return rule

    def cancel_editing(self) -> None:
        self._reset_edit_mode(clear_inputs=True)
        self.status_label.setText("已取消编辑")

    def _reset_edit_mode(self, *, clear_inputs: bool = False) -> None:
        self._editing_rule_id = None
        self.add_btn.setText("记住并立即应用")
        self.cancel_edit_btn.hide()
        if clear_inputs:
            self.site_edit.setText("*")
            self.pattern_edit.clear()
            self.book_id_edit.clear()
            self.target_edit.clear()
            self.skip_collection_check.setChecked(False)

    def pick_target_directory(self, chosen_dir: str | None = None) -> str:
        sv_root = Path(conf.sv_path or ".").resolve()
        selected = chosen_dir
        if not selected:
            selected = QFileDialog.getExistingDirectory(self, "从本地书库选择目录", str(sv_root))
        if not selected:
            return ""
        chosen_path = Path(selected).resolve()
        if chosen_path == sv_root:
            self.status_label.setText("请选择具体漫画目录而非书库根目录")
            return ""
        target_name = chosen_path.name
        self.target_edit.setText(target_name)
        self.status_label.setText(f"已选择目标目录：{target_name}")
        return target_name

    def _validate_inputs(self) -> tuple[str, str] | None:
        pattern = self.pattern_edit.text().strip()
        book_id = self.book_id_edit.text().strip()
        if not pattern and not book_id:
            self.status_label.setText("请填写源匹配模式或 Book ID")
            return None
        if pattern.startswith("re:"):
            raw_regex = pattern[3:]
            if not raw_regex:
                self.status_label.setText("正则表达式不能为空")
                return None
            try:
                re.compile(raw_regex)
            except re.error as exc:
                self.status_label.setText(f"正则语法错误：{exc}")
                return None
        return pattern, book_id

    def add_rule_from_inputs(self) -> RemapRule | None:
        validated = self._validate_inputs()
        if validated is None:
            return None
        pattern, book_id = validated
        site_val = self.site_edit.text().strip() or "*"
        target_val = self.target_edit.text().strip()
        skip_val = self.skip_collection_check.isChecked()

        if self._editing_rule_id:
            updated = self.store.update_rule(
                self._editing_rule_id,
                site=site_val,
                source_pattern=pattern,
                book_id=book_id,
                target_title=target_val,
                skip_collection=skip_val,
            )
            self._reset_edit_mode(clear_inputs=True)
            self.refresh()
            if updated is not None:
                self.status_label.setText(f"已更新并立即应用规则：{updated.source_pattern or updated.book_id}")
            return updated

        rule = self.store.add_rule(
            site=site_val,
            source_pattern=pattern,
            book_id=book_id,
            target_title=target_val,
            skip_collection=skip_val,
        )
        self._reset_edit_mode(clear_inputs=True)
        self.refresh()
        self.status_label.setText(f"已保存并立即应用规则：{rule.source_pattern or rule.book_id}")
        return rule

    def delete_selected_rule(self) -> bool:
        sel = self.table.selectionModel()
        if sel is None or not sel.hasSelection():
            self.status_label.setText("请先选择要删除的规则")
            return False
        row = sel.selectedRows()[0].row()
        rule_id = self._model.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if rule_id and self.store.delete_rule(str(rule_id)):
            if self._editing_rule_id == str(rule_id):
                self._reset_edit_mode(clear_inputs=True)
            self.refresh()
            self.status_label.setText("已删除规则")
            return True
        return False
