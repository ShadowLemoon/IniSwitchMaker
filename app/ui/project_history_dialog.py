"""工程历史对话框：列出 projects/ 下所有 .iswm.json，提供打开/删除入口。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
    PushButton,
    SubtitleLabel,
    TableWidget,
)

from app.core.project import ProjectEntry, delete_project_file, list_projects
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin


class ProjectHistoryDialog(QDialog, RetranslatableMixin):
    """工程历史对话框。emit `open_requested(str)` 把选中的源 ini 路径回传给主页。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("projectHistoryDialog")
        self.setModal(True)
        self.resize(900, 520)
        self._selected_source: str | None = None
        self._entries: list[ProjectEntry] = []
        self._build_ui()
        self._refresh()
        self._bind_i18n()

    # ---- 公开访问 ----
    def selected_source_path(self) -> str | None:
        """对话框关闭后，调用方读这里拿到要打开的 ini 路径。None 表示取消。"""
        return self._selected_source

    # ---- UI ----
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        self.title = SubtitleLabel("")
        root.addWidget(self.title)

        self.hint = CaptionLabel("")
        root.addWidget(self.hint)

        self.table = TableWidget(self)
        self.table.setColumnCount(5)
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
        self.table.itemDoubleClicked.connect(lambda _it: self._on_open())
        root.addWidget(self.table, 1)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.btn_open = PrimaryPushButton(FluentIcon.FOLDER, "")
        self.btn_open.clicked.connect(self._on_open)
        bar.addWidget(self.btn_open)
        self.btn_delete = PushButton(FluentIcon.DELETE, "")
        self.btn_delete.clicked.connect(self._on_delete)
        bar.addWidget(self.btn_delete)
        bar.addStretch(1)
        self.btn_refresh = PushButton(FluentIcon.SYNC, "")
        self.btn_refresh.clicked.connect(self._refresh)
        bar.addWidget(self.btn_refresh)
        self.btn_close = PushButton(FluentIcon.CLOSE, "")
        self.btn_close.clicked.connect(self.reject)
        bar.addWidget(self.btn_close)
        root.addLayout(bar)

    def retranslate_ui(self) -> None:
        self.setWindowTitle(_("工程历史"))
        self.title.setText(_("工程历史"))
        self.btn_open.setText(_("打开"))
        self.btn_delete.setText(_("删除"))
        self.btn_refresh.setText(_("刷新"))
        self.btn_close.setText(_("关闭"))
        self.table.setHorizontalHeaderLabels([
            _("名称"), _("游戏"), _("组数"), _("保存时间"), _("源 ini 路径"),
        ])
        self._refresh_hint()

    def _refresh_hint(self) -> None:
        if not self._entries:
            self.hint.setText(_("（暂无工程文件）"))
        else:
            self.hint.setText(_("共 {n} 个工程；双击行或选中后点「打开」加载源 ini。").format(n=len(self._entries)))

    # ---- 行为 ----
    def _refresh(self) -> None:
        self._entries = list_projects()
        self.table.setRowCount(len(self._entries))
        for row, e in enumerate(self._entries):
            name = e.ini_stem if e.source_exists else f"⚠ {e.ini_stem}"
            self.table.setItem(row, 0, QTableWidgetItem(name))
            self.table.setItem(row, 1, QTableWidgetItem(e.game))
            self.table.setItem(row, 2, QTableWidgetItem(str(e.group_count)))
            self.table.setItem(row, 3, QTableWidgetItem(e.saved_at))
            self.table.setItem(row, 4, QTableWidgetItem(str(e.source_ini_path)))
        self._refresh_hint()

    def _current_entry(self) -> ProjectEntry | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        r = rows[0].row()
        if 0 <= r < len(self._entries):
            return self._entries[r]
        return None

    def _on_open(self) -> None:
        e = self._current_entry()
        if e is None:
            InfoBar.warning(
                title=_("未选中"), content=_("请先选择一行工程。"),
                parent=self, position=InfoBarPosition.TOP, duration=2500,
            )
            return
        if not e.source_exists:
            InfoBar.error(
                title=_("源文件找不到"),
                content=_("路径不存在：{p}").format(p=str(e.source_ini_path)),
                parent=self, position=InfoBarPosition.TOP, duration=4000,
            )
            return
        self._selected_source = str(e.source_ini_path)
        self.accept()

    def _on_delete(self) -> None:
        e = self._current_entry()
        if e is None:
            return
        delete_project_file(e.file_path)
        InfoBar.success(
            title=_("已删除"), content=str(e.file_path.name),
            parent=self, position=InfoBarPosition.TOP, duration=2000,
        )
        self._refresh()
