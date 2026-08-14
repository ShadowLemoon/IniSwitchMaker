"""应用内 InfoBar 入口：同一父窗口只保留一条提示。"""
from __future__ import annotations

import weakref
from collections.abc import Callable

from PySide6.QtWidgets import QWidget
from qfluentwidgets import InfoBar as FluentInfoBar


class InfoBar:
    """规避 qfluentwidgets 堆叠 InfoBar 的无终值位移动画。"""

    _active: weakref.WeakKeyDictionary[QWidget, FluentInfoBar] = (
        weakref.WeakKeyDictionary()
    )

    @classmethod
    def _show(cls, factory: Callable, *args, **kwargs) -> FluentInfoBar:
        parent = kwargs.get("parent")
        if parent is not None:
            previous = cls._active.get(parent)
            if previous is not None:
                try:
                    previous.close()
                except RuntimeError:
                    pass

        bar = factory(*args, **kwargs)
        if parent is not None:
            cls._active[parent] = bar
            parent_ref = weakref.ref(parent)
            bar_ref = weakref.ref(bar)

            def clear_active(_object=None) -> None:
                active_parent = parent_ref()
                active_bar = bar_ref()
                if active_parent is None or active_bar is None:
                    return
                if cls._active.get(active_parent) is active_bar:
                    cls._active.pop(active_parent, None)

            bar.destroyed.connect(clear_active)
        return bar

    @classmethod
    def info(cls, *args, **kwargs) -> FluentInfoBar:
        return cls._show(FluentInfoBar.info, *args, **kwargs)

    @classmethod
    def success(cls, *args, **kwargs) -> FluentInfoBar:
        return cls._show(FluentInfoBar.success, *args, **kwargs)

    @classmethod
    def warning(cls, *args, **kwargs) -> FluentInfoBar:
        return cls._show(FluentInfoBar.warning, *args, **kwargs)

    @classmethod
    def error(cls, *args, **kwargs) -> FluentInfoBar:
        return cls._show(FluentInfoBar.error, *args, **kwargs)
