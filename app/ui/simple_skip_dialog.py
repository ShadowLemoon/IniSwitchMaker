"""新建或编辑简单 IB 跳过成员。"""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    LineEdit,
    MessageBoxBase,
    SubtitleLabel,
    isDarkTheme,
)

from app.i18n.core import _, i18n
from app.i18n.retranslatable import RetranslatableMixin
from app.models import SIMPLE_SKIP_SECTION_PREFIX


def _error_color() -> str:
    return "#FF6B6B" if isDarkTheme() else "#C42B1C"


class SimpleSkipEditDialog(MessageBoxBase, RetranslatableMixin):
    def __init__(
        self,
        parent: QWidget | None,
        section: str,
        hash_value: str = "",
        editing: bool = False,
        *,
        validator: Callable[[str, str], str | None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._editing = editing
        self._validator = validator
        self._signals_disconnected = False

        self.titleLabel = SubtitleLabel("")
        self.viewLayout.addWidget(self.titleLabel)

        self.rule_hint = CaptionLabel("")
        self.rule_hint.setWordWrap(True)
        self.viewLayout.addWidget(self.rule_hint)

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
        section_layout.addWidget(self.edit_section, 1)

        self.edit_hash = LineEdit()
        self.edit_hash.setText(hash_value)

        self.section_label = BodyLabel("")
        self.hash_label = BodyLabel("")
        form.addRow(self.section_label, section_holder)
        form.addRow(self.hash_label, self.edit_hash)
        self.viewLayout.addWidget(form_holder)

        self.error_label = CaptionLabel("")
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(f"color: {_error_color()};")
        self.error_label.hide()
        self.viewLayout.addWidget(self.error_label)

        self.edit_section.textChanged.connect(self._clear_error)
        self.edit_hash.textChanged.connect(self._clear_error)

        self.widget.setMinimumWidth(520)
        self.finished.connect(self._disconnect_signals)
        self._bind_i18n()

    def _disconnect_signals(self, _result: int = 0) -> None:
        if self._signals_disconnected:
            return
        self._signals_disconnected = True
        try:
            i18n.language_changed.disconnect(self.retranslate_ui)
        except (RuntimeError, TypeError):
            pass

    def done(self, code: int) -> None:
        self._disconnect_signals()
        super().done(code)

    def closeEvent(self, event) -> None:
        self._disconnect_signals()
        super().closeEvent(event)

    def retranslate_ui(self) -> None:
        self.titleLabel.setText(
            _("编辑简单跳过 IB") if self._editing else _("添加简单跳过 IB")
        )
        self.rule_hint.setText(
            _("Section 固定以 TextureOverride 开头；档位矩阵中勾选即显示、未勾选则跳过。")
        )
        self.section_label.setText(_("Section 名："))
        self.hash_label.setText(_("Hash："))
        self.edit_section.setPlaceholderText(_("例如 SimpleSkipIB"))
        self.edit_hash.setPlaceholderText(_("请输入 IB hash"))
        self.yesButton.setText(_("确定"))
        self.cancelButton.setText(_("取消"))

    def _clear_error(self) -> None:
        if not self.error_label.isHidden() or self.error_label.text():
            self.error_label.clear()
            self.error_label.hide()

    def validate_values(self) -> str | None:
        section, hash_value = self.values()
        if not section:
            return _("Section 名不能为空。")
        if not section.startswith(SIMPLE_SKIP_SECTION_PREFIX):
            return _("Section 名前缀必须是 TextureOverride。")
        if section == SIMPLE_SKIP_SECTION_PREFIX:
            return _("Section 名必须包含 TextureOverride 后缀。")
        if any(ch in section for ch in "[]\t\r\n"):
            return _("Section 名不能包含方括号、制表符或换行。")
        if not hash_value:
            return _("Hash 不能为空。")
        if any(ch in hash_value for ch in "\r\n"):
            return _("Hash 不能包含换行。")
        if self._validator is not None:
            return self._validator(section, hash_value)
        return None

    def validate(self) -> bool:
        error = self.validate_values()
        if error:
            self.error_label.setStyleSheet(f"color: {_error_color()};")
            self.error_label.setText(error)
            self.error_label.show()
            return False
        self._clear_error()
        return True

    def values(self) -> tuple[str, str]:
        return (
            SIMPLE_SKIP_SECTION_PREFIX + self.edit_section.text().strip(),
            self.edit_hash.text().strip(),
        )
