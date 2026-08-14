"""回滚历史对话框：列出当前 ini 的回滚点，供用户恢复。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QTableWidgetItem,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    InfoBarPosition,
    MessageBoxBase,
    SubtitleLabel,
    TableWidget,
)

from app.core.rollback import RollbackEntry, list_rollback_points
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.ui.info_bar import InfoBar


_REASON_LABELS = {
    "before_save": "保存前",
    "before_restore": "恢复前",
}


class RollbackHistoryDialog(MessageBoxBase, RetranslatableMixin):
    """当前源 ini 的回滚历史。"""

    def __init__(self, source_ini_path: str | Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._source_ini_path = Path(source_ini_path)
        self._selected_entry: RollbackEntry | None = None
        self._entries: list[RollbackEntry] = []
        self._build_view()
        self.widget.setMinimumWidth(820)
        self._refresh()
        self._bind_i18n()

    def selected_entry(self) -> RollbackEntry | None:
        return self._selected_entry

    def _build_view(self) -> None:
        self.title = SubtitleLabel("")
        self.viewLayout.addWidget(self.title)

        self.hint = CaptionLabel("")
        self.viewLayout.addWidget(self.hint)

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
        self.table.setMinimumHeight(340)
        self.table.itemDoubleClicked.connect(lambda _it: self._try_accept_restore())
        self.viewLayout.addWidget(self.table, 1)

        self.yesButton.clicked.disconnect()
        self.yesButton.clicked.connect(self._try_accept_restore)

    def retranslate_ui(self) -> None:
        self.title.setText(_("回滚历史"))
        self.yesButton.setText(_("恢复选中版本"))
        self.cancelButton.setText(_("关闭"))
        self.table.setHorizontalHeaderLabels([
            _("时间"), _("原因"), _("大小"), _("文件名"),
        ])
        self._refresh_hint()

    def _refresh(self) -> None:
        self._entries = list_rollback_points(self._source_ini_path)
        self.table.setRowCount(len(self._entries))
        for row, entry in enumerate(self._entries):
            self.table.setItem(row, 0, QTableWidgetItem(entry.created_at))
            self.table.setItem(row, 1, QTableWidgetItem(_(_REASON_LABELS.get(entry.reason, entry.reason))))
            self.table.setItem(row, 2, QTableWidgetItem(self._format_size(entry.size_bytes)))
            self.table.setItem(row, 3, QTableWidgetItem(entry.ini_path.name))
        self._refresh_hint()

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
