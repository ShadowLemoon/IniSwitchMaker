"""回滚历史对话框：列出当前 ini 的回滚点，支持内容预览、打开目录与恢复。"""
from __future__ import annotations

import difflib
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QFontDatabase
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    FluentIcon,
    InfoBarPosition,
    MessageBoxBase,
    PlainTextEdit,
    PushButton,
    SubtitleLabel,
    TableWidget,
)

from app.core.rollback import RollbackEntry, _rollback_dir, list_rollback_points
from app.i18n.core import _, i18n
from app.i18n.retranslatable import RetranslatableMixin
from app.ui.info_bar import InfoBar

_REASON_LABELS = {
    "before_save": "保存前",
    "before_restore": "恢复前",
}
_MAX_PREVIEW_CHARS = 200_000


def _decode_ini_bytes(raw: bytes) -> str:
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    for encoding in ("utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _summarize_diff(snapshot_lines: list[str], current_path: Path) -> str:
    if not current_path.is_file():
        return _("当前源 ini 不存在")
    try:
        current_lines = _decode_ini_bytes(current_path.read_bytes()).splitlines()
    except OSError:
        return _("无法读取当前源 ini")
    if snapshot_lines == current_lines:
        return _("与当前磁盘文件内容一致")
    added = 0
    removed = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
        None, current_lines, snapshot_lines
    ).get_opcodes():
        if tag == "insert":
            added += j2 - j1
        elif tag == "delete":
            removed += i2 - i1
        elif tag == "replace":
            removed += i2 - i1
            added += j2 - j1
    return _("恢复此版本将变更：+{added} / -{removed} 行").format(
        added=added,
        removed=removed,
    )


class RollbackHistoryDialog(MessageBoxBase, RetranslatableMixin):
    """当前源 ini 的回滚历史。"""

    def __init__(self, source_ini_path: str | Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._source_ini_path = Path(source_ini_path)
        self._selected_entry: RollbackEntry | None = None
        self._entries: list[RollbackEntry] = []
        self._signals_disconnected = False
        self._build_view()
        self.widget.setMinimumWidth(860)
        self.finished.connect(self._disconnect_signals)
        self._refresh()
        self._bind_i18n()

    def _disconnect_signals(self, _result: int = 0) -> None:
        if self._signals_disconnected:
            return
        self._signals_disconnected = True
        try:
            i18n.language_changed.disconnect(self.retranslate_ui)
        except (RuntimeError, TypeError):
            pass

    def done(self, code: int) -> None:
        self._disconnect_signals()
        super().done(code)

    def closeEvent(self, event) -> None:
        self._disconnect_signals()
        super().closeEvent(event)

    def selected_entry(self) -> RollbackEntry | None:
        return self._selected_entry

    def _build_view(self) -> None:
        self.title = SubtitleLabel("")
        self.viewLayout.addWidget(self.title)

        self.hint = CaptionLabel("")
        self.viewLayout.addWidget(self.hint)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.btn_preview = PushButton(FluentIcon.VIEW, "")
        self.btn_preview.setCheckable(True)
        self.btn_preview.toggled.connect(self._on_toggle_preview)
        bar.addWidget(self.btn_preview)

        self.btn_open_dir = PushButton(FluentIcon.FOLDER, "")
        self.btn_open_dir.clicked.connect(self._on_open_folder)
        bar.addWidget(self.btn_open_dir)
        bar.addStretch(1)
        self.viewLayout.addLayout(bar)

        self.table = TableWidget(self)
        self.table.setColumnCount(4)
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setWordWrap(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hh.setStretchLastSection(True)
        self.table.setMinimumHeight(280)
        self.table.itemDoubleClicked.connect(lambda _it: self._try_accept_restore())
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.viewLayout.addWidget(self.table, 1)

        self.preview_container = QWidget(self)
        preview_layout = QVBoxLayout(self.preview_container)
        preview_layout.setContentsMargins(0, 4, 0, 0)
        preview_layout.setSpacing(6)
        self.preview_summary = CaptionLabel("")
        self.preview_summary.setWordWrap(True)
        preview_layout.addWidget(self.preview_summary)

        self.preview_edit = PlainTextEdit(self.preview_container)
        self.preview_edit.setReadOnly(True)
        self.preview_edit.setFixedHeight(200)
        self.preview_edit.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        )
        preview_layout.addWidget(self.preview_edit)
        self.preview_container.hide()
        self.viewLayout.addWidget(self.preview_container)

        self.yesButton.clicked.disconnect()
        self.yesButton.clicked.connect(self._try_accept_restore)

    def retranslate_ui(self) -> None:
        self.title.setText(_("回滚历史"))
        self.yesButton.setText(_("恢复选中版本"))
        self.cancelButton.setText(_("关闭"))
        self.btn_preview.setText(
            _("收起预览") if self.btn_preview.isChecked() else _("预览内容")
        )
        self.btn_open_dir.setText(_("打开回滚目录"))
        self.table.setHorizontalHeaderLabels([
            _("时间"), _("原因"), _("大小"), _("文件名"),
        ])
        for row, entry in enumerate(self._entries):
            item = self.table.item(row, 1)
            if item is not None:
                item.setText(_(_REASON_LABELS.get(entry.reason, entry.reason)))
        self._refresh_hint()
        if self.btn_preview.isChecked():
            self._update_preview()

    def _refresh(self) -> None:
        self._entries = list_rollback_points(self._source_ini_path)
        self.table.clearSelection()
        self.table.setRowCount(len(self._entries))
        for row, entry in enumerate(self._entries):
            self.table.setItem(row, 0, QTableWidgetItem(entry.created_at))
            self.table.setItem(row, 1, QTableWidgetItem(_(_REASON_LABELS.get(entry.reason, entry.reason))))
            self.table.setItem(row, 2, QTableWidgetItem(self._format_size(entry.size_bytes)))
            self.table.setItem(row, 3, QTableWidgetItem(entry.ini_path.name))
        self._refresh_hint()
        self._on_selection_changed()

    def _refresh_hint(self) -> None:
        if not self._entries:
            self.hint.setText(_("当前 ini 暂无回滚点。"))
        else:
            self.hint.setText(
                _("共 {n} 个回滚点；双击行或选中后点「恢复选中版本」。").format(n=len(self._entries))
            )

    def _current_entry(self) -> RollbackEntry | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        r = rows[0].row()
        if 0 <= r < len(self._entries):
            return self._entries[r]
        return None

    def _on_selection_changed(self) -> None:
        has_entry = self._current_entry() is not None
        self.yesButton.setEnabled(has_entry)
        self.btn_preview.setEnabled(has_entry)
        if not has_entry and self.btn_preview.isChecked():
            self.btn_preview.setChecked(False)
        elif self.btn_preview.isChecked():
            self._update_preview()

    def _on_toggle_preview(self, checked: bool) -> None:
        self.btn_preview.setText(_("收起预览") if checked else _("预览内容"))
        if checked and self._current_entry() is None:
            self.btn_preview.setChecked(False)
            return
        self.preview_container.setVisible(checked)
        if checked:
            self._update_preview()

    def _update_preview(self) -> None:
        entry = self._current_entry()
        if entry is None:
            self.preview_summary.clear()
            self.preview_edit.clear()
            return
        try:
            text = _decode_ini_bytes(entry.ini_path.read_bytes())
        except OSError as exc:
            self.preview_summary.setText(_("读取回滚文件失败：{error}").format(error=exc))
            self.preview_edit.clear()
            return

        lines = text.splitlines()
        section_count = sum(
            1 for line in lines if line.strip().startswith("[") and line.strip().endswith("]")
        )
        diff_summary = _summarize_diff(lines, self._source_ini_path)
        self.preview_summary.setText(
            _("{name} · {lines} 行 · {sections} 个节 · SHA256 {sha} · {diff}").format(
                name=entry.ini_path.name,
                lines=len(lines),
                sections=section_count,
                sha=entry.source_sha256[:8],
                diff=diff_summary,
            )
        )
        if len(text) > _MAX_PREVIEW_CHARS:
            display = text[:_MAX_PREVIEW_CHARS] + "\n" + _("……（内容较长，仅预览前部分）")
        else:
            display = text
        self.preview_edit.setPlainText(display)

    def _rollback_folder_target(self) -> Path | None:
        if self._entries:
            return self._entries[0].ini_path.parent
        rdir = _rollback_dir(self._source_ini_path)
        if rdir.is_dir():
            return rdir
        if rdir.parent.is_dir():
            return rdir.parent
        return None

    def _on_open_folder(self) -> None:
        target = self._rollback_folder_target()
        if target is None:
            InfoBar.info(
                title=_("暂无回滚目录"),
                content=_("当前尚未生成过回滚文件。"),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=2500,
            )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _try_accept_restore(self) -> None:
        entry = self._current_entry()
        if entry is None:
            InfoBar.warning(
                title=_("未选中"), content=_("请先选择一个回滚点。"),
                parent=self, position=InfoBarPosition.TOP, duration=2500,
            )
            return
        self._selected_entry = entry
        self.accept()

    @staticmethod
    def _format_size(size: int) -> str:
        if size < 1024:
            return f"{size} B"
        if size < 1024 * 1024:
            return f"{size / 1024:.1f} KB"
        return f"{size / 1024 / 1024:.1f} MB"
