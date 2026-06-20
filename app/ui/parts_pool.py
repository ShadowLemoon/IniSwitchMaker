"""左栏：部位池。

按 TextureOverride 节折叠展示所有 DrawCall，支持：
    - 拖拽部位卡片到右栏矩阵（mime = DRAWCALL_MIME）
ini 的打开/拖入由主窗口统一接管。
"""
from __future__ import annotations

from PySide6.QtCore import QMimeData, Qt
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import (
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    CaptionLabel,
    FluentIcon,
    ListWidget,
    RoundMenu,
    ScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    isDarkTheme,
)

from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.models import DrawCall, GroupMember, IniDocument
from app.ui.state import AppState

DRAWCALL_MIME = "application/x-iniswitchmaker-drawcall"
"""拖拽 mime：payload = 'section\\tlabel\\traw_args'。

部位身份由 (section, label, raw_args) 三元组确定，不用 index——index 在不同 parse
路径下会变（含 if/elif 块再 parse 时顺序可能变）。
"""


class _DrawCallList(ListWidget):
    """单个 TextureOverride 节内的 drawcall 列表，支持拖出。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setSelectionMode(ListWidget.SingleSelection)
        self.setSizeAdjustPolicy(ListWidget.AdjustToContents)
        self.setVerticalScrollMode(ListWidget.ScrollPerPixel)

    def startDrag(self, _supportedActions) -> None:  # noqa: N802 (Qt 命名)
        item = self.currentItem()
        if item is None:
            return
        if not (item.flags() & Qt.ItemIsDragEnabled):
            return  # 被禁用拖（已被某 Group 接管）
        dc: DrawCall | None = item.data(Qt.UserRole)
        if dc is None:
            return
        mime = QMimeData()
        payload = f"{dc.section}\t{dc.label or ''}\t{dc.raw_args or ''}"
        mime.setData(DRAWCALL_MIME, payload.encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.CopyAction)


class PartsPool(QWidget, RetranslatableMixin):
    """左栏入口。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self._section_lists: dict[str, _DrawCallList] = {}
        self._sections_container: QWidget | None = None
        self._build_ui()
        self._state.document_changed.connect(self._on_document_changed)
        # 接管状态变化（任何组的成员变化）需要重画 managed 标记
        self._state.groups_changed.connect(self._refresh_managed_state)
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        self.title = StrongBodyLabel("")
        root.addWidget(self.title)

        # CaptionLabel 跟主题走，暗色下也可见
        self.empty_hint = CaptionLabel("")
        self.empty_hint.setAlignment(Qt.AlignCenter)
        root.addWidget(self.empty_hint)

        # 滚动区容纳节列表（用 stylesheet 让滚动区与内容容器都透明）
        self.scroll = ScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet(
            "QScrollArea { background-color: transparent; border: none; }"
        )

        self._sections_container = QWidget()
        self._sections_container.setStyleSheet(
            "QWidget { background-color: transparent; }"
        )
        self._sections_layout = QVBoxLayout(self._sections_container)
        self._sections_layout.setContentsMargins(0, 0, 0, 0)
        self._sections_layout.setSpacing(8)
        self._sections_layout.addStretch(1)

        self.scroll.setWidget(self._sections_container)
        root.addWidget(self.scroll, 1)

    def retranslate_ui(self) -> None:
        self.title.setText(_("部位池"))
        self.empty_hint.setText(_("（尚未加载 ini，可拖入或用左上角按钮选择）"))

    def _managed_set(self) -> set[tuple[str, str, str]]:
        """所有当前被任意切换组或常显集合接管的 (section, label, raw_args) 集合。"""
        s: set[tuple[str, str, str]] = set()
        for g in self._state.groups():
            for m in g.members:
                s.add((m.section, m.label, m.raw_args))
        for m in self._state.fixed_members():
            s.add((m.section, m.label, m.raw_args))
        return s

    def _apply_item_state(self, item: QListWidgetItem, c, managed: set[tuple[str, str, str]]) -> None:
        """根据当前 DrawCall 状态（已接管 / 普通）刷新 item 的字色和可拖标志。"""
        disabled_color = Qt.lightGray if isDarkTheme() else Qt.gray
        is_managed = (c.section, c.label or "", c.raw_args or "") in managed
        lock = "✓ " if is_managed else ""
        label = c.label or _("<未命名>")
        item.setText(f"{lock}{label}")
        if is_managed:
            item.setFlags(item.flags() & ~Qt.ItemIsDragEnabled)
            item.setForeground(disabled_color)
        else:
            item.setFlags(item.flags() | Qt.ItemIsDragEnabled)
            # 恢复主题默认前景色：清除自定义 brush
            item.setData(Qt.ForegroundRole, None)

    def _refresh_managed_state(self) -> None:
        """组发生变化时遍历所有 item 重画接管标记。"""
        managed = self._managed_set()
        for lst in self._section_lists.values():
            for row in range(lst.count()):
                item = lst.item(row)
                c = item.data(Qt.UserRole)
                if c is None:
                    continue
                self._apply_item_state(item, c, managed)

    def _show_part_context_menu(self, lst: _DrawCallList, pos) -> None:
        item = lst.itemAt(pos)
        if item is None:
            return
        c: DrawCall | None = item.data(Qt.UserRole)
        if c is None:
            return
        member = GroupMember(
            section=c.section,
            label=c.label or "",
            raw_args=c.raw_args or "",
        )
        is_fixed = self._state.is_fixed_member(member)
        menu = RoundMenu(parent=lst)
        icon = FluentIcon.UNPIN if is_fixed else FluentIcon.PIN
        action_text = _("移出常显") if is_fixed else _("加入常显")
        act = Action(icon, action_text)
        act.triggered.connect(lambda: self._state.toggle_fixed_member(member))
        menu.addAction(act)
        menu.exec(lst.viewport().mapToGlobal(pos), ani=True)

    def _on_document_changed(self, doc: IniDocument | None) -> None:
        # 清空旧节列表
        for sec_list in self._section_lists.values():
            sec_list.setParent(None)
            sec_list.deleteLater()
        self._section_lists.clear()
        while self._sections_layout.count() > 1:
            item = self._sections_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        if doc is None or not doc.sections:
            self.empty_hint.setVisible(True)
            return
        self.empty_hint.setVisible(False)

        managed = self._managed_set()

        insert_at = 0
        for sec_name, calls in doc.sections.items():
            head = SubtitleLabel(f"[{sec_name}]")
            self._sections_layout.insertWidget(insert_at, head)
            insert_at += 1

            lst = _DrawCallList()
            lst.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            lst.customContextMenuRequested.connect(
                lambda pos, list_widget=lst: self._show_part_context_menu(list_widget, pos)
            )
            lst.setMaximumHeight(min(220, 28 * len(calls) + 8))
            for c in calls:
                item = QListWidgetItem("")
                item.setData(Qt.UserRole, c)
                self._apply_item_state(item, c, managed)
                lst.addItem(item)
            self._sections_layout.insertWidget(insert_at, lst)
            insert_at += 1
            self._section_lists[sec_name] = lst
