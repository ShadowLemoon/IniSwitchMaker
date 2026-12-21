"""右下：预览面板（生效组合速览 / INI 切换片段 / 完整文件 + 语法着色 + 一键复制）。"""
from __future__ import annotations

import re

from PySide6.QtCore import Signal
from PySide6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import QApplication, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    ComboBox,
    FluentIcon,
    InfoBarPosition,
    PlainTextEdit,
    PushButton,
    StrongBodyLabel,
    isDarkTheme,
    qconfig,
)

from app.core.ini_writer import render_full_ini
from app.core.preview import (
    render_color_group_snippet,
    render_color_group_summary,
    render_effective_summary,
    render_slot_at_path,
)
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.ui.info_bar import InfoBar
from app.ui.state import AppState


class _IniPreviewHighlighter(QSyntaxHighlighter):
    """轻量 INI 与生效组合摘要语法着色器，随明暗主题自动切换配色。"""

    _RE_SECTION = re.compile(r"^\s*\[[^\]]+\]")
    _RE_COMMENT = re.compile(r";.*$")
    _RE_KEYWORD = re.compile(r"\b(?:if|elif|else\s+if|else|endif|global|persist|post)\b", re.I)
    _RE_VAR = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*")
    _RE_SUMMARY_HEAD = re.compile(r"^(?:【[^】]+】|路径：|切换组：|换色组：|触发模式：|按键：|生效条件：|生效前提[^：]*：|同级并列子组：|全局常显：)")

    def __init__(self, document) -> None:
        super().__init__(document)
        self._build_formats()

    def _build_formats(self) -> None:
        dark = isDarkTheme()

        self._fmt_section = QTextCharFormat()
        self._fmt_section.setForeground(QColor("#60A5FA" if dark else "#1D4ED8"))
        self._fmt_section.setFontWeight(QFont.Weight.Bold)

        self._fmt_comment = QTextCharFormat()
        self._fmt_comment.setForeground(QColor("#6EE7B7" if dark else "#15803D"))

        self._fmt_keyword = QTextCharFormat()
        self._fmt_keyword.setForeground(QColor("#C084FC" if dark else "#7E22CE"))
        self._fmt_keyword.setFontWeight(QFont.Weight.Bold)

        self._fmt_var = QTextCharFormat()
        self._fmt_var.setForeground(QColor("#FBBF24" if dark else "#B45309"))

        self._fmt_summary = QTextCharFormat()
        self._fmt_summary.setForeground(QColor("#38BDF8" if dark else "#0369A1"))
        self._fmt_summary.setFontWeight(QFont.Weight.Bold)

    def refresh_theme(self) -> None:
        self._build_formats()
        self.rehighlight()

    def highlightBlock(self, text: str) -> None:  # noqa: N802
        if not text:
            return
        m_sec = self._RE_SECTION.match(text)
        if m_sec:
            self.setFormat(m_sec.start(), m_sec.end() - m_sec.start(), self._fmt_section)
            return
        m_sum = self._RE_SUMMARY_HEAD.match(text)
        if m_sum:
            self.setFormat(m_sum.start(), m_sum.end() - m_sum.start(), self._fmt_summary)
        for m in self._RE_KEYWORD.finditer(text):
            self.setFormat(m.start(), m.end() - m.start(), self._fmt_keyword)
        for m in self._RE_VAR.finditer(text):
            self.setFormat(m.start(), m.end() - m.start(), self._fmt_var)
        m_cmt = self._RE_COMMENT.search(text)
        if m_cmt:
            self.setFormat(m_cmt.start(), m_cmt.end() - m_cmt.start(), self._fmt_comment)


class PreviewPanel(QWidget, RetranslatableMixin):
    MODE_SUMMARY = "summary"
    MODE_GROUP = "group"
    MODE_FULL = "full"

    popout_requested = Signal(bool)

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self._popped_out = False
        self._build_ui()
        self._state.groups_changed.connect(self._refresh)
        self._state.current_group_changed.connect(lambda _i: self._refresh())
        self._state.current_slot_changed.connect(lambda _i: self._refresh())
        self._state.document_changed.connect(lambda _d: self._refresh())
        self._state.game_changed.connect(lambda _g: self._refresh())
        qconfig.themeChanged.connect(self._on_theme_changed)
        self.destroyed.connect(self._disconnect_theme)
        self._bind_i18n()

    def _disconnect_theme(self) -> None:
        try:
            qconfig.themeChanged.disconnect(self._on_theme_changed)
        except (RuntimeError, TypeError):
            pass

    def _on_theme_changed(self, _theme) -> None:
        self._highlighter.refresh_theme()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 8)
        root.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(8)
        self.title = StrongBodyLabel("")
        header.addWidget(self.title)
        header.addStretch(1)

        self.mode_combo = ComboBox()
        # 固定 index 映射：0=生效组合，1=切换部分，2=全文件
        self.mode_combo.addItem("")
        self.mode_combo.addItem("")
        self.mode_combo.addItem("")
        self.mode_combo.currentIndexChanged.connect(lambda _i: self._refresh())
        header.addWidget(self.mode_combo)

        self.btn_copy = PushButton(FluentIcon.COPY, "")
        self.btn_copy.clicked.connect(self._on_copy)
        header.addWidget(self.btn_copy)

        self.btn_popout = PushButton(FluentIcon.FULL_SCREEN, "")
        self.btn_popout.clicked.connect(self._on_popout_clicked)
        header.addWidget(self.btn_popout)
        root.addLayout(header)

        self.edit = PlainTextEdit()
        self.edit.setReadOnly(True)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        mono.setPointSize(9)
        self.edit.setFont(mono)
        self._highlighter = _IniPreviewHighlighter(self.edit.document())
        root.addWidget(self.edit, 1)

    def is_popped_out(self) -> bool:
        return self._popped_out

    def set_popped_out(self, popped: bool) -> None:
        self._popped_out = bool(popped)
        self._refresh_popout_button()

    def _on_popout_clicked(self) -> None:
        self.popout_requested.emit(not self._popped_out)

    def _refresh_popout_button(self) -> None:
        if self._popped_out:
            self.btn_popout.setIcon(FluentIcon.BACK_TO_WINDOW)
            self.btn_popout.setText(_("收回主界面"))
            self.btn_popout.setToolTip(_("关闭独立窗口并将 INI 预览收回主界面下方"))
        else:
            self.btn_popout.setIcon(FluentIcon.FULL_SCREEN)
            self.btn_popout.setText(_("弹出"))
            self.btn_popout.setToolTip(_("将 INI 预览弹出为独立可调整大小的窗口，腾出档位矩阵高度"))

    def retranslate_ui(self) -> None:
        self.title.setText(_("预览"))
        self.mode_combo.setItemText(0, _("生效组合"))
        self.mode_combo.setItemText(1, _("切换部分"))
        self.mode_combo.setItemText(2, _("全文件"))
        self.btn_copy.setText(_("复制"))
        self.btn_copy.setToolTip(_("复制当前预览内容到剪贴板"))
        self._refresh_popout_button()
        self._refresh()

    def _mode(self) -> str:
        idx = self.mode_combo.currentIndex()
        if idx == 2:
            return self.MODE_FULL
        if idx == 1:
            return self.MODE_GROUP
        return self.MODE_SUMMARY

    def _on_copy(self) -> None:
        text = self.edit.toPlainText()
        if not text:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
            InfoBar.success(
                title=_("已复制"),
                content=_("预览内容已复制到剪贴板。"),
                parent=self.window(),
                position=InfoBarPosition.TOP,
                duration=2000,
            )

    def _refresh(self) -> None:
        try:
            mode = self._mode()
            if mode == self.MODE_FULL:
                self._refresh_full_file()
            elif mode == self.MODE_GROUP:
                self._refresh_group_snippet()
            else:
                self._refresh_effective_summary()
        except Exception as e:
            self.edit.setPlainText(_("; 预览生成失败：{err}").format(err=e))

    def _refresh_effective_summary(self) -> None:
        color = self._state.current_color_group()
        if color is not None:
            self.edit.setPlainText(
                render_color_group_summary(
                    self._state.document(),
                    color,
                    registered_resources=self._state.registered_resources(),
                    root_groups=self._state.groups(),
                    part_bundles=self._state.part_bundles(),
                )
            )
            return
        g = self._state.current_group()
        slot = self._state.current_slot()
        if g is None or slot is None:
            self.edit.setPlainText(_("; 尚未选择切换组"))
            return
        self.edit.setPlainText(
            render_effective_summary(
                self._state.document(),
                g,
                slot_idx=self._state.current_slot_index(),
                fixed_group=self._state.fixed_group(),
                root_groups=self._state.groups(),
                part_bundles=self._state.part_bundles(),
            )
        )

    def _refresh_group_snippet(self) -> None:
        color = self._state.current_color_group()
        if color is not None:
            self.edit.setPlainText(
                render_color_group_snippet(
                    self._state.document(),
                    color,
                    registered_resources=self._state.registered_resources(),
                    root_groups=self._state.groups(),
                    part_bundles=self._state.part_bundles(),
                )
            )
            return
        g = self._state.current_group()
        slot = self._state.current_slot()
        if g is None or slot is None:
            self.edit.setPlainText(_("; 尚未选择切换组"))
            return
        path_cond = self._slot_path_condition(g, slot)
        self.edit.setPlainText(
            render_slot_at_path(
                g,
                slot,
                path_cond,
                part_bundles=self._state.part_bundles(),
                root_groups=self._state.groups(),
            )
        )

    def _slot_path_condition(self, group, slot) -> str:
        """从根到 (group, slot) 的路径条件（不含 $active）。"""
        groups = self._state.groups()
        for idx, own_slot in enumerate(group.slots):
            if own_slot is slot:
                slot_index = idx
                break
        else:
            return ""
        from app.core.ini_writer import slot_path_conditions
        paths = slot_path_conditions(groups)
        return paths.get((id(group), slot_index), "")

    def _refresh_full_file(self) -> None:
        doc = self._state.document()
        if doc is None:
            self.edit.setPlainText(_("; 尚未加载 ini"))
            return
        self.edit.setPlainText(
            render_full_ini(
                doc,
                self._state.groups(),
                self._state.game(),
                simple_skips=self._state.simple_skips(),
                fixed_group=self._state.fixed_group(),
                color_groups=self._state.color_groups(),
                texture_resources=self._state.registered_resources(),
                texture_sources=self._state.texture_sources(),
                part_bundles=self._state.part_bundles(),
            )
        )
