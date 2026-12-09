"""编辑切换组属性的对话框（组名 / 变量名 / 按键 / 反向按键，含按键录制快选）。"""
from __future__ import annotations

from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QWidget
from qfluentwidgets import BodyLabel, FluentIcon, LineEdit, MessageBoxBase, SubtitleLabel, ToolButton

from app.i18n.core import _
from app.ui.group_meta_bar import show_key_picker_menu


class GroupEditDialog(MessageBoxBase):
    """编辑切换组属性的 fluent 弹窗。"""

    def __init__(
        self,
        parent: QWidget,
        name: str,
        var: str,
        key: str,
        back: str = "",
        *,
        var_label: str | None = None,
    ) -> None:
        super().__init__(parent)

        self.titleLabel = SubtitleLabel(_("编辑切换组"))
        self.viewLayout.addWidget(self.titleLabel)

        form_holder = QWidget()
        form = QFormLayout(form_holder)
        form.setSpacing(12)

        self.edit_name = LineEdit()
        self.edit_name.setText(name)
        self.edit_name.setPlaceholderText(_("分组名"))

        self.edit_var = LineEdit()
        self.edit_var.setText(var.lstrip("$"))
        self.edit_var.setPlaceholderText(_("变量名（不含 $）"))

        key_holder = QWidget()
        key_layout = QHBoxLayout(key_holder)
        key_layout.setContentsMargins(0, 0, 0, 0)
        key_layout.setSpacing(4)
        self.edit_key = LineEdit()
        self.edit_key.setText(key)
        self.edit_key.setPlaceholderText(_("按键，例如 VK_RIGHT / VK_F1 / VK_RBUTTON"))
        self.btn_pick_key = ToolButton(FluentIcon.CHEVRON_DOWN_MED)
        self.btn_pick_key.setFixedWidth(32)
        self.btn_pick_key.setToolTip(_("选择常用按键或直接录制"))
        self.btn_pick_key.clicked.connect(
            lambda: show_key_picker_menu(
                self.btn_pick_key,
                self.edit_key.text().strip(),
                self.edit_key.setText,
                allow_clear=False,
            )
        )
        key_layout.addWidget(self.edit_key, 1)
        key_layout.addWidget(self.btn_pick_key)

        back_holder = QWidget()
        back_layout = QHBoxLayout(back_holder)
        back_layout.setContentsMargins(0, 0, 0, 0)
        back_layout.setSpacing(4)
        self.edit_back = LineEdit()
        self.edit_back.setText(back)
        self.edit_back.setPlaceholderText(_("可选，例如 VK_LEFT"))
        self.btn_pick_back = ToolButton(FluentIcon.CHEVRON_DOWN_MED)
        self.btn_pick_back.setFixedWidth(32)
        self.btn_pick_back.setToolTip(_("选择或录制反向按键"))
        self.btn_pick_back.clicked.connect(
            lambda: show_key_picker_menu(
                self.btn_pick_back,
                self.edit_back.text().strip(),
                self.edit_back.setText,
                allow_clear=True,
            )
        )
        back_layout.addWidget(self.edit_back, 1)
        back_layout.addWidget(self.btn_pick_back)

        form.addRow(BodyLabel(_("分组名：")), self.edit_name)
        form.addRow(BodyLabel(var_label or _("变量：")), self.edit_var)
        form.addRow(BodyLabel(_("按键：")), key_holder)
        form.addRow(BodyLabel(_("反向按键：")), back_holder)

        self.viewLayout.addWidget(form_holder)

        self.yesButton.setText(_("确定"))
        self.cancelButton.setText(_("取消"))
        self.widget.setMinimumWidth(450)

    def values(self) -> tuple[str, str, str, str]:
        """返回 (name, var, key, back)；调用方负责变量名前缀规范化。"""
        return (
            self.edit_name.text().strip(),
            self.edit_var.text().strip(),
            self.edit_key.text().strip(),
            self.edit_back.text().strip(),
        )
