"""程序入口。"""
from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication
from qfluentwidgets import setTheme

from app.core.config import load_app_config
from app.i18n.core import i18n
from app.ui.main_window import MainWindow
from app.ui.settings_page import theme_from_key


def main() -> int:
    app = QApplication(sys.argv)
    cfg = load_app_config()
    # 启动时按持久化配置装载翻译与主题（无 .mo 时回退到原文）
    i18n.install(cfg.locale)
    setTheme(theme_from_key(cfg.theme), save=False)

    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
