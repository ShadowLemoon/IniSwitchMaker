"""组元数据面板：显示当前组的名字 / 按键 / back / 当前挂载点变量，并直接编辑。

嵌套切换组：name / key / back 是 Group 级字段；var 是挂载点（slot）级字段，
编辑作用于当前挂载点。
"""
from __future__ import annotations

from PySide6.QtWidgets import QGridLayout, QWidget
from qfluentwidgets import BodyLabel, CaptionLabel, LineEdit

from app.core.ini_writer import group_key_section_conflicts
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.ui.state import AppState


class GroupMetaBar(QWidget, RetranslatableMixin):
    """组元数据条；没有选中组时禁用输入框。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self._suspend_emit = False
        self._build_ui()
        self._state.current_group_changed.connect(lambda _i: self._refresh())
        self._state.current_slot_changed.connect(lambda _i: self._refresh())
        self._state.groups_changed.connect(self._refresh)
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QGridLayout(self)
        root.setContentsMargins(12, 8, 12, 8)
        root.setHorizontalSpacing(10)
        root.setVerticalSpacing(8)

        self.lbl_name = BodyLabel("")
        self.edit_name = LineEdit()
        self.edit_name.setMinimumWidth(160)
        self.edit_name.editingFinished.connect(self._on_name_done)
        self.name_warning = CaptionLabel("")
        self.name_warning.setStyleSheet("color: #e81123;")
        self.name_warning.setWordWrap(True)
        root.addWidget(self.lbl_name, 0, 0)
        root.addWidget(self.edit_name, 0, 1)
        root.addWidget(self.name_warning, 0, 2, 1, 4)

        self.lbl_key = BodyLabel("")
        self.edit_key = LineEdit()
        self.edit_key.setMinimumWidth(110)
        self.edit_key.editingFinished.connect(self._on_key_done)
        root.addWidget(self.lbl_key, 1, 0)
        root.addWidget(self.edit_key, 1, 1)

        self.lbl_back = BodyLabel("")
        self.edit_back = LineEdit()
        self.edit_back.setMinimumWidth(110)
        self.edit_back.editingFinished.connect(self._on_back_done)
        root.addWidget(self.lbl_back, 1, 2)
        root.addWidget(self.edit_back, 1, 3)

        self.lbl_var = BodyLabel("")
        self.edit_var = LineEdit()
        self.edit_var.setMinimumWidth(110)
        self.edit_var.editingFinished.connect(self._on_var_done)
        self.slot_hint = CaptionLabel("")
        self.slot_hint.setWordWrap(True)
        root.addWidget(self.lbl_var, 1, 4)
        root.addWidget(self.edit_var, 1, 5)
        root.addWidget(self.slot_hint, 1, 6, 1, 2)

        root.setColumnStretch(1, 2)
        root.setColumnStretch(3, 1)
        root.setColumnStretch(5, 1)

    def retranslate_ui(self) -> None:
        self.lbl_name.setText(_("分组名："))
        self.lbl_key.setText(_("按键："))
        self.lbl_back.setText(_("反向按键："))
        self.lbl_var.setText(_("挂载点变量："))
        self.edit_name.setPlaceholderText(_("分组名"))
        self.edit_key.setPlaceholderText(_("VK_RIGHT 等"))
        self.edit_back.setPlaceholderText(_("可选，例如 VK_LEFT"))
        self.edit_var.setPlaceholderText(_("变量名"))
        self._refresh()

    def _refresh(self) -> None:
        g = self._state.selected_group()
        slot = self._state.current_color_group() or self._state.current_slot()
        enabled = g is not None and slot is not None
        for editor in (self.edit_name, self.edit_key, self.edit_back, self.edit_var):
            editor.setEnabled(enabled)

        self._suspend_emit = True
        try:
            self.edit_name.setText(g.name if g else "")
            self.edit_key.setText(g.key if g else "")
            self.edit_back.setText(g.back if g else "")
            self.edit_var.setText((slot.var.lstrip("$") if slot else ""))
        finally:
            self._suspend_emit = False

        color = self._state.current_color_group()
        self.lbl_var.setText(_("变量：") if color else _("挂载点变量："))
        self.slot_hint.setVisible(color is None)
        if slot is not None and color is None:
            parent = self._state.parent_of(g) if g is not None else None
            if parent is None:
                self.slot_hint.setText(_("根挂载点"))
            else:
                parent_group, _child_index = parent
                if 0 <= slot.parent_slot < len(parent_group.slots):
                    self.slot_hint.setText(
                        _("挂在 {parent} › 档 {stage}").format(
                            parent=parent_group.name,
                            stage=slot.parent_stage,
                        )
                    )
                else:
                    self.slot_hint.clear()
        else:
            self.slot_hint.clear()

        conflict_name = None
        if g is not None and slot is not None:
            doc = self._state.document()
            conflicts = group_key_section_conflicts(
                self._state.groups(),
                tuple(doc.source_section_names) if doc is not None else (),
                self._state.color_groups(),
            )
            for (gid, _sidx), name in conflicts.items():
                if gid == id(g):
                    conflict_name = name
                    break

        if conflict_name is None:
            self.name_warning.clear()
            self.name_warning.hide()
            self.edit_var.setToolTip("")
        else:
            warning = _("⚠ 将生成重复 Section：[{section}]").format(
                section=conflict_name
            )
            self.name_warning.setText(warning)
            self.name_warning.show()
            self.edit_var.setToolTip(warning)

    def _on_name_done(self) -> None:
        if self._suspend_emit:
            return
        g = self._state.selected_group()
        if g is None:
            return
        value = self.edit_name.text().strip()
        if not value or value == g.name:
            return
        g.name = value
        self._state.notify_group_mutated()

    def _on_key_done(self) -> None:
        if self._suspend_emit:
            return
        g = self._state.selected_group()
        if g is None:
            return
        value = self.edit_key.text().strip()
        if not value or value == g.key:
            return
        g.key = value
        self._state.notify_group_mutated()

    def _on_back_done(self) -> None:
        if self._suspend_emit:
            return
        g = self._state.selected_group()
        if g is None:
            return
        value = self.edit_back.text().strip()
        if value == g.back:
            return
        g.back = value
        self._state.notify_group_mutated()

    def _on_var_done(self) -> None:
        if self._suspend_emit:
            return
        slot = self._state.current_color_group() or self._state.current_slot()
        if slot is None:
            return
        raw = self.edit_var.text().strip()
        if not raw:
            return
        new = "$" + raw.lstrip("$")
        if new == slot.var:
            return
        slot.var = new
        self._state.notify_group_mutated()