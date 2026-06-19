"""全局 UI 状态：当前 IniDocument、切换组、选中索引。

各 panel 通过 AppState.signals 联动，不直接互相引用。
"""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from app.models import Group, IniDocument


class AppState(QObject):
    """UI 共享状态。"""

    # 加载了新的 ini（或清空），payload: IniDocument | None
    document_changed = Signal(object)
    # 任一切换组的成员/档位/属性发生改变
    groups_changed = Signal()
    # 当前选中的组发生改变，payload: index（-1 表示无选中）
    current_group_changed = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self._doc: IniDocument | None = None
        self._groups: list[Group] = []
        self._current: int = -1

    # ---- 文档 ----
    def document(self) -> IniDocument | None:
        return self._doc

    def set_document(self, doc: IniDocument | None) -> None:
        self._doc = doc
        # 切换 ini 时清空组
        self._groups = []
        self._current = -1
        self.document_changed.emit(doc)
        self.groups_changed.emit()
        self.current_group_changed.emit(-1)

    # ---- 切换组 ----
    def groups(self) -> list[Group]:
        return self._groups

    def add_group(self, group: Group) -> None:
        self._groups.append(group)
        self.groups_changed.emit()
        self.set_current_group(len(self._groups) - 1)

    def remove_group(self, idx: int) -> None:
        if 0 <= idx < len(self._groups):
            del self._groups[idx]
            self.groups_changed.emit()
            if self._current >= len(self._groups):
                self.set_current_group(len(self._groups) - 1)

    def current_index(self) -> int:
        return self._current

    def current_group(self) -> Group | None:
        if 0 <= self._current < len(self._groups):
            return self._groups[self._current]
        return None

    def set_current_group(self, idx: int) -> None:
        if idx < 0 or idx >= len(self._groups):
            idx = -1
        if idx == self._current:
            return
        self._current = idx
        self.current_group_changed.emit(idx)

    def notify_group_mutated(self) -> None:
        """成员/档位/属性变化后由外部调用，触发 UI 刷新。"""
        self.groups_changed.emit()
