"""编辑器主页面：顶部"打开 ini" + 路径显示，下方三栏 splitter。

剥离自原 MainWindow，作为 FluentWindow 的子界面注册。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
)

from app.core.ini_parser import parse_ini
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.ui.group_list import GroupList
from app.ui.parts_pool import PartsPool
from app.ui.preview_panel import PreviewPanel
from app.ui.stage_matrix import StageMatrix
from app.ui.state import AppState


class EditorPage(QWidget, RetranslatableMixin):
    """编辑器三栏页。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("editorPage")  # FluentWindow 要求每个子页面有 objectName
        self.setAcceptDrops(True)
        self._state = state
        self._build_ui()
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(8)

        # 顶部条：打开按钮 + 当前路径
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.btn_open = PrimaryPushButton(FluentIcon.FOLDER, "")
        self.btn_open.clicked.connect(self._on_open)
        bar.addWidget(self.btn_open)

        self.lbl_path = CaptionLabel("")
        self.lbl_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        bar.addWidget(self.lbl_path, 1)
        root.addLayout(bar)

        # 三栏
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(6)
        splitter.setStyleSheet("QSplitter::handle { background: transparent; }")

        self.parts_pool = PartsPool(self._state)
        splitter.addWidget(self.parts_pool)

        self.group_list = GroupList(self._state)
        splitter.addWidget(self.group_list)

        right = QSplitter(Qt.Vertical)
        right.setChildrenCollapsible(False)
        right.setHandleWidth(6)
        right.setStyleSheet("QSplitter::handle { background: transparent; }")
        self.stage_matrix = StageMatrix(self._state)
        self.preview = PreviewPanel(self._state)
        right.addWidget(self.stage_matrix)
        right.addWidget(self.preview)
        right.setSizes([520, 320])
        splitter.addWidget(right)

        splitter.setSizes([380, 280, 740])
        root.addWidget(splitter, 1)

    def retranslate_ui(self) -> None:
        self.btn_open.setText(_("打开 ini"))
        if not self.lbl_path.text() or self.lbl_path.text() == _("（未加载 ini）"):
            self.lbl_path.setText(_("（未加载 ini）"))

    # ---- 行为 ----
    def _on_open(self) -> None:
        path, _f = QFileDialog.getOpenFileName(
            self, _("选择 ini 文件"), "", _("ini 文件 (*.ini);;所有文件 (*.*)")
        )
        if path:
            self.load_ini(path)

    def dragEnterEvent(self, ev: QDragEnterEvent) -> None:  # noqa: N802
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()

    def dropEvent(self, ev: QDropEvent) -> None:  # noqa: N802
        for u in ev.mimeData().urls():
            p = Path(u.toLocalFile())
            if p.suffix.lower() == ".ini":
                self.load_ini(str(p))
                return
        ev.ignore()

    def load_ini(self, path: str) -> None:
        try:
            doc = parse_ini(path)
        except Exception as e:  # noqa: BLE001
            InfoBar.error(
                title=_("打开失败"),
                content=str(e),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=4000,
            )
            return

        self._state.set_document(doc)
        self.lbl_path.setText(str(doc.path))

        if doc.warnings:
            extra = (
                _("\n...还有 {n} 条").format(n=len(doc.warnings) - 3)
                if len(doc.warnings) > 3 else ""
            )
            InfoBar.warning(
                title=_("解析警告"),
                content="\n".join(doc.warnings[:3]) + extra,
                parent=self,
                position=InfoBarPosition.TOP,
                duration=6000,
            )
        else:
            InfoBar.success(
                title=_("已加载"),
                content=str(doc.path.name),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=2500,
            )
