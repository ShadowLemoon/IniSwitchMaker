"""主窗口：FluentWindow 外壳 + 编辑器/设置 两个子界面。"""
from __future__ import annotations
from PySide6.QtWidgets import QApplication

from qfluentwidgets import FluentIcon, FluentWindow, NavigationItemPosition

from app.i18n.core import _, i18n
from app.ui.editor_page import EditorPage
from app.ui.settings_page import SettingsPage
from app.ui.state import AppState


class MainWindow(FluentWindow):
    def __init__(self) -> None:
        super().__init__()
        self.resize(1400, 860)
        self._state = AppState()

        # 初始化位置
        screen = QApplication.primaryScreen()
        geometry = screen.availableGeometry()
        w, h = geometry.width(), geometry.height()
        self.move(w // 2 - self.width() // 2, h // 2 - self.height() // 2)

        self.editor_page = EditorPage(self._state)
        self.settings_page = SettingsPage()

        self.addSubInterface(self.editor_page, FluentIcon.EDIT, _("编辑器"))
        self.addSubInterface(
            self.settings_page, FluentIcon.SETTING, _("设置"),
            position=NavigationItemPosition.BOTTOM,
        )

        # 子界面文本随语言切换刷新（导航栏标签）
        i18n.language_changed.connect(self._retranslate_nav)
        self._retranslate_nav()

    def _retranslate_nav(self) -> None:
        self.setWindowTitle(_("INI 切换组编辑器"))
        # 更新左侧导航栏每项的文本
        nav = self.navigationInterface
        # 通过 widget() 取得 NavigationPushButton 后调用 setText
        for page, text in (
            (self.editor_page, _("编辑器")),
            (self.settings_page, _("设置")),
        ):
            item = nav.widget(page.objectName())
            if item is not None and hasattr(item, "setText"):
                item.setText(text)
