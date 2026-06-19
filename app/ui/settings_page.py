"""设置页：语言切换 + 主题切换。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFormLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    ComboBox,
    SubtitleLabel,
    Theme,
    isDarkTheme,
    setTheme,
)

from app.i18n.core import SUPPORTED_LOCALES, SYSTEM_LOCALE_KEY, _, i18n
from app.i18n.retranslatable import RetranslatableMixin


_LANG_DISPLAY = {"zh_CN": "简体中文", "en_US": "English"}
# 主题列表：(占位文案 key, Theme 枚举)；显示文案在 retranslate_ui 中刷新
_THEMES: list[Theme] = [Theme.AUTO, Theme.LIGHT, Theme.DARK]


class SettingsPage(QWidget, RetranslatableMixin):
    """语言 + 主题切换。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsPage")
        self._build_ui()
        # 初始化主题下拉到当前实际主题
        self._sync_theme_combo()
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(16)

        self.title = SubtitleLabel("")
        root.addWidget(self.title)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignLeft)
        form.setSpacing(12)

        # ---- 语言 ----
        self.lbl_lang = BodyLabel("")
        self.cb_lang = ComboBox()
        # 第 0 项 = 跟随系统；之后是 SUPPORTED_LOCALES 顺序
        self.cb_lang.addItem("")  # 跟随系统占位
        for code in SUPPORTED_LOCALES:
            self.cb_lang.addItem(_LANG_DISPLAY.get(code, code))
        self.cb_lang.currentIndexChanged.connect(self._on_lang_changed)
        form.addRow(self.lbl_lang, self.cb_lang)

        # ---- 主题 ----
        self.lbl_theme = BodyLabel("")
        self.cb_theme = ComboBox()
        # 占位文本，retranslate_ui 里填
        for _t in _THEMES:
            self.cb_theme.addItem("")
        self.cb_theme.currentIndexChanged.connect(self._on_theme_changed)
        form.addRow(self.lbl_theme, self.cb_theme)

        root.addLayout(form)
        root.addStretch(1)

    def retranslate_ui(self) -> None:
        self.title.setText(_("设置"))
        self.lbl_lang.setText(_("语言"))
        self.lbl_theme.setText(_("主题"))
        # 语言下拉首项
        self.cb_lang.setItemText(0, _("跟随系统"))
        # 主题下拉文案
        theme_labels = [_("跟随系统"), _("浅色"), _("深色")]
        for i, label in enumerate(theme_labels):
            self.cb_theme.setItemText(i, label)

    # ---- 行为 ----
    def _on_lang_changed(self, idx: int) -> None:
        if idx == 0:
            code = SYSTEM_LOCALE_KEY
        elif 1 <= idx <= len(SUPPORTED_LOCALES):
            code = SUPPORTED_LOCALES[idx - 1]
        else:
            return
        i18n.install(code)

    def _on_theme_changed(self, idx: int) -> None:
        if 0 <= idx < len(_THEMES):
            setTheme(_THEMES[idx])

    def _sync_theme_combo(self) -> None:
        """启动时根据当前实际主题选中下拉项；不触发 setTheme。"""
        self.cb_theme.blockSignals(True)
        # 暂时没有 AUTO 状态读取 API，按"暗色 -> DARK；其余 -> LIGHT"近似
        self.cb_theme.setCurrentIndex(2 if isDarkTheme() else 1)
        self.cb_theme.blockSignals(False)
