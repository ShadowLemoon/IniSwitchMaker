"""右下：预览面板。

只读 QTextEdit，展示当前组导出的 ini 片段。
完整文件回写在 P2 实现，本面板仅用 core.preview.render_group_snippet。
"""
from __future__ import annotations

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QVBoxLayout, QWidget
from qfluentwidgets import PlainTextEdit, StrongBodyLabel

from app.core.preview import render_group_snippet
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.ui.state import AppState


class PreviewPanel(QWidget, RetranslatableMixin):
    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self._build_ui()
        self._state.groups_changed.connect(self._refresh)
        self._state.current_group_changed.connect(lambda _i: self._refresh())
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        self.title = StrongBodyLabel("")
        root.addWidget(self.title)

        self.edit = PlainTextEdit()
        self.edit.setReadOnly(True)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.Monospace)
        mono.setPointSize(9)
        self.edit.setFont(mono)
        root.addWidget(self.edit, 1)

    def retranslate_ui(self) -> None:
        self.title.setText(_("预览（当前组）"))
        self._refresh()

    def _refresh(self) -> None:
        g = self._state.current_group()
        if g is None:
            self.edit.setPlainText(_("; 尚未选择切换组"))
            return
        try:
            self.edit.setPlainText(render_group_snippet(g))
        except Exception as e:  # noqa: BLE001 - 预览失败不该崩
            self.edit.setPlainText(_("; 预览生成失败：{err}").format(err=e))
