"""工程历史对话框：列出 projects/ 下所有 .iswm.json，提供搜索/打开/删除/重新指向入口。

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
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    FluentIcon,
    InfoBarPosition,
    MessageBox,
    MessageBoxBase,
    PushButton,
    SearchLineEdit,
    SubtitleLabel,
    TableWidget,
)

from app.core.game_template import GAME_DISPLAY_NAMES, GameKind
from app.core.project import (
    ProjectEntry,
    delete_project_file,
    list_projects,
    relocate_project,
)
from app.i18n.core import _, i18n
from app.i18n.retranslatable import RetranslatableMixin
from app.ui.info_bar import InfoBar


def format_game_name(game_code: str) -> str:
    """将工程中保存的游戏代号转成可读的本地化名称。"""
    normalized = (game_code or "").strip().lower()
    try:
        kind = GameKind(normalized)
    except ValueError:
        return game_code if game_code else _(GAME_DISPLAY_NAMES[GameKind.UNKNOWN])
    return _(GAME_DISPLAY_NAMES.get(kind, game_code))


class ProjectHistoryDialog(MessageBoxBase, RetranslatableMixin):
    """工程历史对话框。

    用 fluent MessageBoxBase 做基底，确保跟随主题。
    打开（yesButton）/ 关闭（cancelButton）由 MessageBoxBase 提供；
    刷新/删除/重新指向及搜索过滤位于 viewLayout 顶部工具栏。
    打开成功后由 selected_source_path() 取选中的 ini 路径。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._selected_source: str | None = None
        self._all_entries: list[ProjectEntry] = []
        self._entries: list[ProjectEntry] = []
        self._signals_disconnected = False
        self._build_view()
        # 让对话框宽一些以容纳表格（fluent 内部 widget 的最小宽）
        self.widget.setMinimumWidth(900)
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

        # 搜索框 + 工具栏（刷新 / 删除 / 重新指向）
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.search = SearchLineEdit(self)
        self.search.textChanged.connect(self._apply_filter)
        bar.addWidget(self.search, 1)

        self.btn_refresh = PushButton(FluentIcon.SYNC, "")
        self.btn_refresh.clicked.connect(self._refresh)
        bar.addWidget(self.btn_refresh)

        self.btn_delete = PushButton(FluentIcon.DELETE, "")
        self.btn_delete.clicked.connect(self._on_delete)
        bar.addWidget(self.btn_delete)

        self.btn_repoint = PushButton(FluentIcon.FOLDER, "")
        self.btn_repoint.clicked.connect(self._on_repoint)
        bar.addWidget(self.btn_repoint)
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
        self.table.itemSelectionChanged.connect(self._update_action_states)
        self.viewLayout.addWidget(self.table, 1)

        # 让 MessageBoxBase 的 yesButton 当"打开"——点击时拦截校验后再 accept
        self.yesButton.clicked.disconnect()
        self.yesButton.clicked.connect(self._try_accept_open)

    def retranslate_ui(self) -> None:
        self.title.setText(_("工程历史"))
        self.yesButton.setText(_("打开"))
        self.cancelButton.setText(_("关闭"))
        self.search.setPlaceholderText(_("搜索工程名称、游戏或源 ini 路径…"))
        self.btn_delete.setText(_("删除"))
        self.btn_refresh.setText(_("刷新"))
        self.btn_repoint.setText(_("重新指向…"))
        self.table.setHorizontalHeaderLabels([
            _("名称"), _("游戏"), _("组数"), _("保存时间"), _("源 ini 路径"),
        ])
        self._apply_filter()

    def _refresh_hint(self) -> None:
        if not self._all_entries:
            self.hint.setText(_("（暂无工程文件）"))
        elif len(self._entries) != len(self._all_entries):
            self.hint.setText(
                _("显示 {shown}/{total} 个工程；双击行或选中后点「打开」加载源 ini。").format(
                    shown=len(self._entries),
                    total=len(self._all_entries),
                )
            )
        else:
            self.hint.setText(
                _("共 {n} 个工程；双击行或选中后点「打开」加载源 ini。").format(
                    n=len(self._all_entries)
                )
            )

    def _update_action_states(self) -> None:
        entry = self._current_entry()
        if entry is None:
            self.yesButton.setEnabled(False)
            self.btn_delete.setEnabled(False)
            self.btn_repoint.setEnabled(False)
            return
        self.yesButton.setEnabled(entry.source_exists)
        self.btn_delete.setEnabled(True)
        self.btn_repoint.setEnabled(not entry.source_exists)

    # ---- 行为 ----
    def _refresh(self) -> None:
        self._all_entries = list_projects()
        self._apply_filter()

    def _apply_filter(self) -> None:
        query = self.search.text().strip().casefold()
        if not query:
            filtered = list(self._all_entries)
        else:
            filtered = []
            for entry in self._all_entries:
                game_label = format_game_name(entry.game)
                haystack = "\n".join((
                    entry.ini_stem,
                    entry.file_path.name,
                    str(entry.source_ini_path),
                    entry.game,
                    game_label,
                )).casefold()
                if query in haystack:
                    filtered.append(entry)

        self._entries = filtered
        self.table.clearSelection()
        self.table.setRowCount(len(self._entries))
        for row, entry in enumerate(self._entries):
            name = entry.ini_stem if entry.source_exists else f"⚠ {entry.ini_stem}"
            name_item = QTableWidgetItem(name)
            if not entry.source_exists:
                name_item.setToolTip(_("源 ini 文件不存在，可使用「重新指向…」迁移工程。"))
            self.table.setItem(row, 0, name_item)
            self.table.setItem(row, 1, QTableWidgetItem(format_game_name(entry.game)))
            self.table.setItem(row, 2, QTableWidgetItem(str(entry.group_count)))
            self.table.setItem(row, 3, QTableWidgetItem(entry.saved_at))
            path_item = QTableWidgetItem(str(entry.source_ini_path))
            path_item.setToolTip(str(entry.source_ini_path))
            self.table.setItem(row, 4, path_item)
        self._refresh_hint()
        self._update_action_states()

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
        confirm = MessageBox(
            _("确认删除工程"),
            _("确定要删除工程文件「{name}」吗？\n仅删除工程记录，不会影响源 ini 文件。").format(
                name=e.file_path.name
            ),
            self,
        )
        confirm.yesButton.setText(_("删除"))
        confirm.cancelButton.setText(_("取消"))
        if not confirm.exec():
            return
        delete_project_file(e.file_path)
        InfoBar.success(
            title=_("已删除"), content=str(e.file_path.name),
            parent=self, position=InfoBarPosition.TOP, duration=2000,
        )
        self._refresh()
