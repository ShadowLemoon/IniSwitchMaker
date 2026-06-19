"""国际化（i18n）：gettext 包装 + 运行时语言切换信号。

策略：
    - 业务文案统一用 `_("中文原文")` 包，中文原文即 msgid。
    - 不依赖 QFluentWidgets 的 FluentTranslator，所有 Fluent 控件文案在我们这一层
      用 RetranslatableMixin 强制覆盖（见 retranslatable.py）。
    - 运行时切换语言通过 `i18n.language_changed` 信号广播，各 UI 类自己处理。
"""
from __future__ import annotations

import gettext
import os
import sys
from pathlib import Path
from typing import Final

from PySide6.QtCore import QObject, Signal

DOMAIN: Final = "app"
SUPPORTED_LOCALES: Final = ("zh_CN", "en_US")
SYSTEM_LOCALE_KEY: Final = "system"


def _locales_dir() -> Path:
    """定位 .mo 所在目录，兼容 PyInstaller 打包。"""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))) / "locales"
    return Path(__file__).resolve().parent.parent.parent / "locales"


def _detect_system_locale() -> str:
    """检测系统 locale，回落到 zh_CN。"""
    try:
        import locale

        loc = locale.getlocale()[0] or ""
    except Exception:
        loc = ""

    loc = loc.replace("-", "_")
    for sup in SUPPORTED_LOCALES:
        if loc.startswith(sup.split("_")[0]) and sup in loc or loc == sup:
            return sup
    # 粗略推断
    low = loc.lower()
    if low.startswith("zh"):
        return "zh_CN"
    if low.startswith("en"):
        return "en_US"
    return "zh_CN"


class _I18N(QObject):
    """全局 i18n 单例。所有 UI 通过 `language_changed` 信号刷新文案。"""

    language_changed = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._translation: gettext.NullTranslations = gettext.NullTranslations()
        self._current: str = "zh_CN"

    def install(self, locale: str) -> None:
        """加载指定 locale 的翻译。`locale` 传 'system' 时自动检测。"""
        if locale == SYSTEM_LOCALE_KEY:
            locale = _detect_system_locale()
        if locale not in SUPPORTED_LOCALES:
            locale = "zh_CN"

        try:
            self._translation = gettext.translation(
                DOMAIN, localedir=str(_locales_dir()), languages=[locale]
            )
        except FileNotFoundError:
            # 没编译的 .mo 时，回退到 NullTranslations（msgstr=msgid 行为）
            self._translation = gettext.NullTranslations()

        self._current = locale
        self.language_changed.emit(locale)

    def current(self) -> str:
        return self._current

    def t(self, msgid: str) -> str:
        return self._translation.gettext(msgid)


# 单例 & 短别名
i18n = _I18N()
_ = i18n.t
