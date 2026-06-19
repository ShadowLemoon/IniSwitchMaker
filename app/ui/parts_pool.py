"""左栏：部位池。

按 TextureOverride 节折叠展示所有 DrawCall，支持：
    - 段首 fixed 部位灰锁、不可拖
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
    CaptionLabel,
    ListWidget,
    ScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    isDarkTheme,
)

from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.models import DrawCall, IniDocument
from app.ui.state import AppState

DRAWCALL_MIME = "application/x-iniswitchmaker-drawcall"
"""拖拽 mime：payload = 'section\\t{index_in_section}'."""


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
        dc: DrawCall | None = item.data(Qt.UserRole)
        if dc is None or dc.fixed:
            return  # fixed 不可拖
        mime = QMimeData()
        mime.setData(DRAWCALL_MIME, f"{dc.section}\t{dc.index_in_section}".encode())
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

        # fixed 部位的字色：暗色用浅灰，亮色用中灰
        fixed_color = Qt.lightGray if isDarkTheme() else Qt.gray

        insert_at = 0
        for sec_name, calls in doc.sections.items():
            head = SubtitleLabel(f"[{sec_name}]")
            self._sections_layout.insertWidget(insert_at, head)
            insert_at += 1

            lst = _DrawCallList()
            lst.setMaximumHeight(min(220, 28 * len(calls) + 8))
            for c in calls:
                lock = "🔒 " if c.fixed else ""
                label = c.label or _("<未命名>")
                item = QListWidgetItem(f"{lock}#{c.index_in_section}  {label}")
                item.setData(Qt.UserRole, c)
                if c.fixed:
                    item.setFlags(item.flags() & ~Qt.ItemIsDragEnabled)
                    item.setForeground(fixed_color)
                lst.addItem(item)
            self._sections_layout.insertWidget(insert_at, lst)
            insert_at += 1
            self._section_lists[sec_name] = lst
