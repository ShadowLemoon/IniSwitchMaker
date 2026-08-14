"""编辑切换组属性的对话框（组名 / 变量名 / 按键 / 反向按键）。"""
from __future__ import annotations

from PySide6.QtWidgets import QFormLayout, QWidget
from qfluentwidgets import BodyLabel, LineEdit, MessageBoxBase, SubtitleLabel

from app.i18n.core import _


class GroupEditDialog(MessageBoxBase):
    """编辑切换组属性的 fluent 弹窗。"""

    def __init__(
        self,
        parent: QWidget,
        name: str,
        var: str,
        key: str,
        back: str = "",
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
        self.edit_var.setPlaceholderText(_("变量名"))

        self.edit_key = LineEdit()
        self.edit_key.setText(key)
        self.edit_key.setPlaceholderText(_("按键，例如 VK_RIGHT / VK_F1 / VK_LBUTTON"))

        self.edit_back = LineEdit()
        self.edit_back.setText(back)
        self.edit_back.setPlaceholderText(_("可选，例如 VK_LEFT"))

        form.addRow(BodyLabel(_("分组名：")), self.edit_name)
        form.addRow(BodyLabel(_("变量：")), self.edit_var)
        form.addRow(BodyLabel(_("按键：")), self.edit_key)
        form.addRow(BodyLabel(_("反向按键：")), self.edit_back)

        self.viewLayout.addWidget(form_holder)

        self.yesButton.setText(_("确定"))
        self.cancelButton.setText(_("取消"))
        self.widget.setMinimumWidth(420)

    def values(self) -> tuple[str, str, str, str]:
        """返回 (name, var, key, back)；调用方负责变量名前缀规范化。"""
        return (
            self.edit_name.text().strip(),
            self.edit_var.text().strip(),
            self.edit_key.text().strip(),
            self.edit_back.text().strip(),
        )
