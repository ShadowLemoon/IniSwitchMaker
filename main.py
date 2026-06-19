"""程序入口。"""
from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from app.i18n.core import SYSTEM_LOCALE_KEY, i18n
from app.ui.main_window import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    # 启动时按系统 locale 装载翻译（无 .mo 时回退到原文）
    i18n.install(SYSTEM_LOCALE_KEY)

    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
