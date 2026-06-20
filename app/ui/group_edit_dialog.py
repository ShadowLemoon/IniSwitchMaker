"""编辑切换组属性的对话框（组名 / 变量名 / 按键）。"""
from __future__ import annotations

from PySide6.QtWidgets import QFormLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    LineEdit,
    MessageBoxBase,
    SubtitleLabel,
)

from app.i18n.core import _


class GroupEditDialog(MessageBoxBase):
    """编辑切换组属性的 fluent 弹窗。"""

    def __init__(self, parent: QWidget, name: str, var: str, key: str) -> None:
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
        # 展示给用户的不带 $ 前缀；保存时自动补
        self.edit_var.setText(var.lstrip("$"))
        self.edit_var.setPlaceholderText(_("变量名"))

        self.edit_key = LineEdit()
        self.edit_key.setText(key)
        self.edit_key.setPlaceholderText(_("按键，例如 VK_RIGHT / VK_F1 / VK_LBUTTON"))

        form.addRow(BodyLabel(_("分组名：")), self.edit_name)
        form.addRow(BodyLabel(_("变量：")), self.edit_var)
        form.addRow(BodyLabel(_("按键：")), self.edit_key)

        self.viewLayout.addWidget(form_holder)

        self.yesButton.setText(_("确定"))
        self.cancelButton.setText(_("取消"))
        self.widget.setMinimumWidth(420)

    def values(self) -> tuple[str, str, str]:
        """返回 (name, var, key)；调用方负责规范化（如自动加 $）。"""
        return (
            self.edit_name.text().strip(),
            self.edit_var.text().strip(),
            self.edit_key.text().strip(),
        )
