from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QWidget
from qfluentwidgets import InfoBarManager, InfoBarPosition
from shiboken6 import isValid

from app.ui.info_bar import InfoBar

_APP = QApplication.instance() or QApplication([])


class InfoBarTests(unittest.TestCase):
    def test_same_parent_replaces_previous_bar_before_stacking(self) -> None:
        parent = QWidget()
        parent.resize(800, 600)
        parent.show()
        first = InfoBar.info(
            "第一条",
            "content",
            duration=-1,
            position=InfoBarPosition.TOP,
            parent=parent,
        )
        second = InfoBar.success(
            "第二条",
            "content",
            duration=-1,
            position=InfoBarPosition.TOP,
            parent=parent,
        )
        _APP.processEvents()

        manager = InfoBarManager.make(InfoBarPosition.TOP)
        self.assertFalse(isValid(first))
        self.assertEqual(manager.infoBars[parent], [second])
        self.assertIsNone(second.property("dropAni"))

        second.close()
        parent.close()
        _APP.processEvents()


if __name__ == "__main__":
    unittest.main()
