"""RetranslatableMixin：UI 类语言切换钩子。

约定：
    - `_build_ui()` 只搭骨架，不写文案。
    - `retranslate_ui()` 集中 setText 所有可见文本。
    - 构造结尾调用 `_bind_i18n()`。
"""
from __future__ import annotations

from app.i18n.core import i18n


class RetranslatableMixin:
    """让 UI 类自动响应语言切换。

    用法：
        class MyPanel(QWidget, RetranslatableMixin):
            def __init__(self):
                super().__init__()
                self._build_ui()
                self._bind_i18n()

            def _build_ui(self): ...      # 只搭骨架、保存 widget 引用
            def retranslate_ui(self): ... # 集中 setText
    """

    def _bind_i18n(self) -> None:
        i18n.language_changed.connect(self.retranslate_ui)
        self.retranslate_ui()

    def retranslate_ui(self) -> None:  # pragma: no cover - 由子类实现
        raise NotImplementedError
