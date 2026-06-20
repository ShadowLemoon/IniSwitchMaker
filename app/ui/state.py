"""全局 UI 状态：当前 IniDocument、切换组、选中索引。

各 panel 通过 AppState.signals 联动，不直接互相引用。
"""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from app.core.game_template import GameKind
from app.models import Group, GroupMember, IniDocument


class AppState(QObject):
    """UI 共享状态。"""

    # 加载了新的 ini（或清空），payload: IniDocument | None
    document_changed = Signal(object)
    # 任一切换组的成员/档位/属性发生改变
    groups_changed = Signal()
    # 当前选中的组发生改变，payload: index（-1 表示无选中）
    current_group_changed = Signal(int)
    # 当前游戏类型改变（用户在下拉里切换、或加载 ini 时自动识别）
    game_changed = Signal(object)  # payload: GameKind

    def __init__(self) -> None:
        super().__init__()
        self._doc: IniDocument | None = None
        self._groups: list[Group] = []
        self._fixed_members: list[GroupMember] = []
        self._current: int = -1
        self._game: GameKind = GameKind.AUTO

    # ---- 文档 ----
    def document(self) -> IniDocument | None:
        return self._doc

    def set_document(self, doc: IniDocument | None) -> None:
        self._doc = doc
        # 切换 ini 时清空组和常显成员
        self._groups = []
        self._fixed_members = []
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

    def set_groups(self, groups: list[Group]) -> None:
        """批量替换组列表（用于从工程文件恢复时）。

        会重置 current_index 到 0（若非空）或 -1（若空），并触发 groups_changed。
        """
        self._groups = list(groups)
        if self._groups:
            self._current = 0
        else:
            self._current = -1
        self.groups_changed.emit()
        self.current_group_changed.emit(self._current)

    def remove_group(self, idx: int) -> None:
        if 0 <= idx < len(self._groups):
            del self._groups[idx]
            self.groups_changed.emit()
            if self._current >= len(self._groups):
                self.set_current_group(len(self._groups) - 1)

    def move_group(self, old: int, new: int) -> None:
        """移动组顺序。new 是移动后的目标索引。"""
        if old == new:
            return
        if not (0 <= old < len(self._groups) and 0 <= new < len(self._groups)):
            return
        current_group = self.current_group()
        item = self._groups.pop(old)
        self._groups.insert(new, item)
        self.groups_changed.emit()
        if current_group is not None:
            try:
                self.set_current_group(self._groups.index(current_group))
            except ValueError:
                self.set_current_group(-1)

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

    # ---- 常显成员 ----
    def fixed_members(self) -> list[GroupMember]:
        return self._fixed_members

    def set_fixed_members(self, members: list[GroupMember]) -> None:
        self._fixed_members = list(members)
        self.groups_changed.emit()

    def is_fixed_member(self, member: GroupMember) -> bool:
        return any(
            m.section == member.section
            and m.label == member.label
            and m.raw_args == member.raw_args
            for m in self._fixed_members
        )

    def toggle_fixed_member(self, member: GroupMember) -> None:
        for i, m in enumerate(self._fixed_members):
            if (
                m.section == member.section
                and m.label == member.label
                and m.raw_args == member.raw_args
            ):
                del self._fixed_members[i]
                self.groups_changed.emit()
                return
        self._fixed_members.append(member)
        self.groups_changed.emit()

    # ---- 游戏类型 ----
    def game(self) -> GameKind:
        return self._game

    def set_game(self, game: GameKind) -> None:
        if game == self._game:
            return
        self._game = game
        self.game_changed.emit(game)
