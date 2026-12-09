"""主窗口：FluentWindow 外壳 + 编辑器/模组合并/设置子界面。"""
from __future__ import annotations

from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication
from qfluentwidgets import FluentIcon, FluentWindow, NavigationItemPosition

from app.i18n.core import _, i18n
from app.ui.editor_page import EditorPage
from app.ui.merge_page import MergePage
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
        self.merge_page = MergePage()
        self.settings_page = SettingsPage()
        self.merge_page.open_in_editor_requested.connect(self._open_ini_in_editor)

        self.addSubInterface(self.editor_page, FluentIcon.EDIT, _("编辑器"))
        self.addSubInterface(self.merge_page, FluentIcon.TILES, _("模组合并"))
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
            (self.merge_page, _("模组合并")),
            (self.settings_page, _("设置")),
        ):
            item = nav.widget(page.objectName())
            if item is not None and hasattr(item, "setText"):
                item.setText(text)

    def _open_ini_in_editor(self, path: str) -> None:
        self.switchTo(self.editor_page)
        self.editor_page.open_ini_path(path)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.merge_page.wait_for_task()
        super().closeEvent(event)
