"""组元数据面板：在右栏顶部独立显示当前组的名字 / 按键 / 变量，直接输入框编辑。"""
from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QWidget
from qfluentwidgets import BodyLabel, LineEdit

from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.ui.state import AppState


class GroupMetaBar(QWidget, RetranslatableMixin):
    """组元数据条：名字 / 按键 / 变量 LineEdit。

    用户在输入框里直接改，editingFinished 回写到 Group。
    没选中组时三个输入框禁用。
    """

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        # 防止 _refresh 给输入框 setText 时触发 editingFinished 回写
        self._suspend_emit = False
        self._build_ui()
        self._state.current_group_changed.connect(lambda _i: self._refresh())
        self._state.groups_changed.connect(self._refresh)
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(12, 8, 12, 8)
        root.setSpacing(10)

        self.lbl_name = BodyLabel("")
        self.edit_name = LineEdit()
        self.edit_name.setMinimumWidth(160)
        self.edit_name.editingFinished.connect(self._on_name_done)
        root.addWidget(self.lbl_name)
        root.addWidget(self.edit_name, 2)

        self.lbl_key = BodyLabel("")
        self.edit_key = LineEdit()
        self.edit_key.setMinimumWidth(120)
        self.edit_key.editingFinished.connect(self._on_key_done)
        root.addWidget(self.lbl_key)
        root.addWidget(self.edit_key, 1)

        self.lbl_var = BodyLabel("")
        self.edit_var = LineEdit()
        self.edit_var.setMinimumWidth(120)
        self.edit_var.editingFinished.connect(self._on_var_done)
        root.addWidget(self.lbl_var)
        root.addWidget(self.edit_var, 1)

    def retranslate_ui(self) -> None:
        self.lbl_name.setText(_("分组名："))
        self.lbl_key.setText(_("按键："))
        self.lbl_var.setText(_("变量："))
        self.edit_name.setPlaceholderText(_("分组名"))
        self.edit_key.setPlaceholderText(_("VK_RIGHT 等"))
        self.edit_var.setPlaceholderText(_("变量名"))
        self._refresh()

    def _refresh(self) -> None:
        g = self._state.current_group()
        enabled = g is not None
        self.edit_name.setEnabled(enabled)
        self.edit_key.setEnabled(enabled)
        self.edit_var.setEnabled(enabled)
        self._suspend_emit = True
        try:
            self.edit_name.setText(g.name if g else "")
            self.edit_key.setText(g.key if g else "")
            # 变量去掉 $ 前缀展示
            self.edit_var.setText((g.var.lstrip("$") if g else ""))
        finally:
            self._suspend_emit = False

    # ---- 输入回写 ----
    def _on_name_done(self) -> None:
        if self._suspend_emit:
            return
        g = self._state.current_group()
        if g is None:
            return
        v = self.edit_name.text().strip()
        if not v or v == g.name:
            return
        g.name = v
        self._state.notify_group_mutated()

    def _on_key_done(self) -> None:
        if self._suspend_emit:
            return
        g = self._state.current_group()
        if g is None:
            return
        v = self.edit_key.text().strip()
        if not v or v == g.key:
            return
        g.key = v
        self._state.notify_group_mutated()

    def _on_var_done(self) -> None:
        if self._suspend_emit:
            return
        g = self._state.current_group()
        if g is None:
            return
        raw = self.edit_var.text().strip()
        if not raw:
            return
        new = "$" + raw.lstrip("$")
        if new == g.var:
            return
        g.var = new
        self._state.notify_group_mutated()
