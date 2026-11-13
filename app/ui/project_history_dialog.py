"""工程历史对话框：列出 projects/ 下所有 .iswm.json，提供打开/删除入口。

继承 fluent MessageBoxBase，自动跟随主题（暗色/亮色背景、遮罩、动画）。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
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
    PushButton,
    SubtitleLabel,
    TableWidget,
)

from app.core.project import (
    ProjectEntry,
    delete_project_file,
    list_projects,
    relocate_project,
)
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.ui.info_bar import InfoBar


class ProjectHistoryDialog(MessageBoxBase, RetranslatableMixin):
    """工程历史对话框。

    用 fluent MessageBoxBase 做基底，确保跟随主题。
    打开（yesButton）/ 关闭（cancelButton）由 MessageBoxBase 提供；
    刷新/删除作为 viewLayout 内的工具栏按钮自处理。
    打开成功后由 selected_source_path() 取选中的 ini 路径。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._selected_source: str | None = None
        self._entries: list[ProjectEntry] = []
        self._build_view()
        # 让对话框宽一些以容纳表格（fluent 内部 widget 的最小宽）
        self.widget.setMinimumWidth(900)
        self._refresh()
        self._bind_i18n()

    # ---- 公开访问 ----
    def selected_source_path(self) -> str | None:
        """对话框关闭后，调用方读这里拿到要打开的 ini 路径。None 表示取消。"""
        return self._selected_source

    # ---- UI ----
    def _build_view(self) -> None:
        # MessageBoxBase 的 viewLayout 已经是 QVBoxLayout
        self.title = SubtitleLabel("")
        self.viewLayout.addWidget(self.title)

        self.hint = CaptionLabel("")
        self.viewLayout.addWidget(self.hint)

        # 工具栏（刷新 / 删除）
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.btn_refresh = PushButton(FluentIcon.SYNC, "")
        self.btn_refresh.clicked.connect(self._refresh)
        bar.addWidget(self.btn_refresh)
        self.btn_delete = PushButton(FluentIcon.DELETE, "")
        self.btn_delete.clicked.connect(self._on_delete)
        bar.addWidget(self.btn_delete)
        self.btn_repoint = PushButton(FluentIcon.FOLDER, "")
        self.btn_repoint.clicked.connect(self._on_repoint)
        bar.addWidget(self.btn_repoint)
        bar.addStretch(1)
        self.viewLayout.addLayout(bar)

        # 表格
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
        self.table.setMinimumHeight(360)
        self.table.itemDoubleClicked.connect(lambda _it: self._try_accept_open())
        self.viewLayout.addWidget(self.table, 1)

        # 让 MessageBoxBase 的 yesButton 当"打开"——点击时拦截校验后再 accept
        self.yesButton.clicked.disconnect()
        self.yesButton.clicked.connect(self._try_accept_open)

    def retranslate_ui(self) -> None:
        self.title.setText(_("工程历史"))
        self.yesButton.setText(_("打开"))
        self.cancelButton.setText(_("关闭"))
        self.btn_delete.setText(_("删除"))
        self.btn_refresh.setText(_("刷新"))
        self.btn_repoint.setText(_("重新指向…"))
        self.table.setHorizontalHeaderLabels([
            _("名称"), _("游戏"), _("组数"), _("保存时间"), _("源 ini 路径"),
        ])
        self._refresh_hint()

    def _refresh_hint(self) -> None:
        if not self._entries:
            self.hint.setText(_("（暂无工程文件）"))
        else:
            self.hint.setText(
                _("共 {n} 个工程；双击行或选中后点「打开」加载源 ini。").format(n=len(self._entries))
            )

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

    def _try_accept_open(self) -> None:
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

    def _on_repoint(self) -> None:
        """让源 ini 已丢失的工程手动指向移动或重命名后的新 ini。"""
        e = self._current_entry()
        if e is None:
            InfoBar.warning(
                title=_("未选中"), content=_("请先选择一行工程。"),
                parent=self, position=InfoBarPosition.TOP, duration=2500,
            )
            return
        if e.source_exists:
            InfoBar.warning(
                title=_("无需重新指向"), content=_("该工程的源 ini 仍然存在。"),
                parent=self, position=InfoBarPosition.TOP, duration=3000,
            )
            return
        path, _f = QFileDialog.getOpenFileName(
            self, _("选择新的 ini 文件"), "", _("ini 文件 (*.ini);;所有文件 (*.*)")
        )
        if not path:
            return
        try:
            relocate_project(e.file_path, Path(path))
        except Exception as exc:  # noqa: BLE001
            InfoBar.error(
                title=_("重新指向失败"), content=str(exc),
                parent=self, position=InfoBarPosition.TOP, duration=5000,
            )
            return
        InfoBar.success(
            title=_("工程已迁移"), content=Path(path).name,
            parent=self, position=InfoBarPosition.TOP, duration=2500,
        )
        self._refresh()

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
