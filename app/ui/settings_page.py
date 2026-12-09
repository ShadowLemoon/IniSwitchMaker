"""设置页：语言切换 + 主题切换 + 工程与配置目录入口。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QVBoxLayout, QWidget
from qfluentwidgets import (
    ComboBox,
    FluentIcon,
    PushSettingCard,
    SettingCard,
    SettingCardGroup,
    SubtitleLabel,
    Theme,
    setTheme,
)

from app.core.config import (
    VALID_THEMES,
    config_path,
    load_app_config,
    save_app_config,
)
from app.i18n.core import SUPPORTED_LOCALES, SYSTEM_LOCALE_KEY, _, i18n
from app.i18n.retranslatable import RetranslatableMixin

_LANG_DISPLAY = {"zh_CN": "简体中文", "en_US": "English"}
_THEMES: tuple[Theme, ...] = (Theme.AUTO, Theme.LIGHT, Theme.DARK)
_THEME_BY_KEY: dict[str, Theme] = dict(zip(VALID_THEMES, _THEMES, strict=True))
_KEY_BY_THEME: dict[Theme, str] = dict(zip(_THEMES, VALID_THEMES, strict=True))


def theme_from_key(key: str) -> Theme:
    """将配置中的主题键映射为 QFluentWidgets Theme。"""
    return _THEME_BY_KEY.get(key, Theme.AUTO)


def theme_to_key(theme: Theme) -> str:
    """将 QFluentWidgets Theme 映射为配置键。"""
    return _KEY_BY_THEME.get(theme, "auto")


class SettingsPage(QWidget, RetranslatableMixin):
    """语言、主题（持久化到 config.json）与工程数据目录。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsPage")
        self._build_ui()
        self._sync_from_config()
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(20)

        self.title = SubtitleLabel("")
        root.addWidget(self.title)

        # ---- 外观与语言 ----
        self.appearance_group = SettingCardGroup("", self)

        self.lang_card = SettingCard(FluentIcon.LANGUAGE, "", "", self.appearance_group)
        self.cb_lang = ComboBox(self.lang_card)
        self.cb_lang.setMinimumWidth(160)
        # 第 0 项 = 跟随系统；之后按 SUPPORTED_LOCALES 顺序
        self.cb_lang.addItem("")
        for code in SUPPORTED_LOCALES:
            self.cb_lang.addItem(_LANG_DISPLAY.get(code, code))
        self.cb_lang.currentIndexChanged.connect(self._on_lang_changed)
        self.lang_card.hBoxLayout.addWidget(self.cb_lang, 0, Qt.AlignmentFlag.AlignRight)
        self.lang_card.hBoxLayout.addSpacing(16)
        self.appearance_group.addSettingCard(self.lang_card)

        self.theme_card = SettingCard(FluentIcon.BRUSH, "", "", self.appearance_group)
        self.cb_theme = ComboBox(self.theme_card)
        self.cb_theme.setMinimumWidth(160)
        for _t in _THEMES:
            self.cb_theme.addItem("")
        self.cb_theme.currentIndexChanged.connect(self._on_theme_changed)
        self.theme_card.hBoxLayout.addWidget(self.cb_theme, 0, Qt.AlignmentFlag.AlignRight)
        self.theme_card.hBoxLayout.addSpacing(16)
        self.appearance_group.addSettingCard(self.theme_card)

        root.addWidget(self.appearance_group)

        # ---- 数据与配置目录 ----
        self.storage_group = SettingCardGroup("", self)
        self.data_dir_card = PushSettingCard(
            "",
            FluentIcon.FOLDER,
            "",
            "",
            self.storage_group,
        )
        self.data_dir_card.clicked.connect(self._on_open_data_dir)
        self.storage_group.addSettingCard(self.data_dir_card)
        root.addWidget(self.storage_group)

        root.addStretch(1)

    def retranslate_ui(self) -> None:
        self.title.setText(_("设置"))
        self.appearance_group.titleLabel.setText(_("外观与语言"))
        self.lang_card.setTitle(_("语言"))
        self.lang_card.setContent(_("切换界面显示语言并自动保存"))
        self.cb_lang.setItemText(0, _("跟随系统"))

        self.theme_card.setTitle(_("主题"))
        self.theme_card.setContent(_("切换深色、浅色或跟随系统主题并自动保存"))
        theme_labels = (_("跟随系统"), _("浅色"), _("深色"))
        for i, label in enumerate(theme_labels):
            self.cb_theme.setItemText(i, label)

        self.storage_group.titleLabel.setText(_("数据目录"))
        self.data_dir_card.setTitle(_("工程与配置目录"))
        self.data_dir_card.setContent(str(config_path().parent))
        self.data_dir_card.button.setText(_("打开目录"))

    # ---- 行为 ----
    def _on_lang_changed(self, idx: int) -> None:
        if idx == 0:
            code = SYSTEM_LOCALE_KEY
        elif 1 <= idx <= len(SUPPORTED_LOCALES):
            code = SUPPORTED_LOCALES[idx - 1]
        else:
            return
        save_app_config(locale=code)
        i18n.install(code)

    def _on_theme_changed(self, idx: int) -> None:
        if 0 <= idx < len(_THEMES):
            theme = _THEMES[idx]
            save_app_config(theme=theme_to_key(theme))
            setTheme(theme, save=False)

    def _on_open_data_dir(self) -> None:
        folder = config_path().parent
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _sync_from_config(self) -> None:
        """启动时从持久化配置同步语言与主题下拉框，不触发信号或写入。"""
        cfg = load_app_config()
        lang_idx = (
            SUPPORTED_LOCALES.index(cfg.locale) + 1
            if cfg.locale in SUPPORTED_LOCALES
            else 0
        )
        theme_idx = (
            VALID_THEMES.index(cfg.theme)
            if cfg.theme in VALID_THEMES
            else 0
        )
        self.cb_lang.blockSignals(True)
        self.cb_lang.setCurrentIndex(lang_idx)
        self.cb_lang.blockSignals(False)

        self.cb_theme.blockSignals(True)
        self.cb_theme.setCurrentIndex(theme_idx)
        self.cb_theme.blockSignals(False)
