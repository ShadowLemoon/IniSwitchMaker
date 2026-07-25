"""新建或编辑简单 IB 跳过成员。"""
from __future__ import annotations

from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QWidget
from qfluentwidgets import BodyLabel, LineEdit, MessageBoxBase, SubtitleLabel

from app.i18n.core import _
from app.models import SIMPLE_SKIP_SECTION_PREFIX


class SimpleSkipEditDialog(MessageBoxBase):
    def __init__(
        self,
        parent: QWidget,
        section: str,
        hash_value: str = "",
        editing: bool = False,
    ) -> None:
        super().__init__(parent)

        self.titleLabel = SubtitleLabel(
            _("编辑简单跳过 IB") if editing else _("添加简单跳过 IB")
        )
        self.viewLayout.addWidget(self.titleLabel)

        form_holder = QWidget()
        form = QFormLayout(form_holder)
        form.setSpacing(12)

        section_holder = QWidget()
        section_layout = QHBoxLayout(section_holder)
        section_layout.setContentsMargins(0, 0, 0, 0)
        section_layout.setSpacing(0)
        self.section_prefix = BodyLabel(SIMPLE_SKIP_SECTION_PREFIX)
        section_layout.addWidget(self.section_prefix)
        self.edit_section = LineEdit()
        suffix = (
            section.removeprefix(SIMPLE_SKIP_SECTION_PREFIX)
            if section.startswith(SIMPLE_SKIP_SECTION_PREFIX)
            else section
        )
        self.edit_section.setText(suffix)
        self.edit_section.setPlaceholderText(_("例如 SimpleSkipIB"))
        section_layout.addWidget(self.edit_section, 1)

        self.edit_hash = LineEdit()
        self.edit_hash.setText(hash_value)
        self.edit_hash.setPlaceholderText(_("请输入 IB hash"))

        form.addRow(BodyLabel(_("Section 名：")), section_holder)
        form.addRow(BodyLabel(_("Hash：")), self.edit_hash)
        self.viewLayout.addWidget(form_holder)

        self.yesButton.setText(_("确定"))
        self.cancelButton.setText(_("取消"))
        self.widget.setMinimumWidth(500)

    def values(self) -> tuple[str, str]:
        return (
            SIMPLE_SKIP_SECTION_PREFIX + self.edit_section.text().strip(),
            self.edit_hash.text().strip(),
        )
