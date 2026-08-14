"""中栏：分组列表。

每个组一张卡：组名、按键、变量、档位数、删除。点击切到当前组。
右键弹菜单允许编辑组名、变量、按键。
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    FluentIcon,
    ListWidget,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    StrongBodyLabel,
)

from app.core.ini_writer import group_key_section_conflicts
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.models import Group
from app.ui.group_edit_dialog import GroupEditDialog
from app.ui.state import AppState


# 候选按键池（用户感觉自然的常见键），按优先级排序
_KEY_POOL: list[str] = [
    "VK_RIGHT", "VK_LEFT", "VK_UP", "VK_DOWN",
    "VK_F1", "VK_F2", "VK_F3", "VK_F4",
    "VK_F5", "VK_F6", "VK_F7", "VK_F8",
    "VK_F9", "VK_F10", "VK_F11", "VK_F12",
    "VK_HOME", "VK_END", "VK_PRIOR", "VK_NEXT",
    "VK_RBUTTON", "VK_MBUTTON",
]


def _pick_unused_key(used: set[str]) -> str:
    """从候选池里挑一个未占用的按键；都占用了就 fallback VK_RIGHT。"""
    for k in _KEY_POOL:
        if k not in used:
            return k
    return "VK_RIGHT"


class GroupList(QWidget, RetranslatableMixin):
    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self._syncing_drag_order = False
        self._build_ui()
        self._state.groups_changed.connect(self._refresh)
        self._state.current_group_changed.connect(self._refresh_selection)
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        self.title = StrongBodyLabel("")
        root.addWidget(self.title)

        self.btn_new = PrimaryPushButton(FluentIcon.ADD, "")
        self.btn_new.clicked.connect(self._on_new)
        root.addWidget(self.btn_new)

        self.list = ListWidget()
        self.list.setSelectionMode(ListWidget.SingleSelection)
        # 允许拖动组顺序；rowsMoved 后同步到底层 AppState.groups
        self.list.setDragEnabled(True)
        self.list.setAcceptDrops(True)
        self.list.setDropIndicatorShown(True)
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list.model().rowsMoved.connect(self._on_rows_moved)
        self.list.currentRowChanged.connect(self._on_row_changed)
        # 右键菜单：编辑
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._on_context_menu)
        # 双击也触发编辑
        self.list.itemDoubleClicked.connect(lambda _i: self._edit_current_group())
        root.addWidget(self.list, 1)

        self.btn_delete = PushButton(FluentIcon.DELETE, "")
        self.btn_delete.clicked.connect(self._on_delete)
        root.addWidget(self.btn_delete)

    def retranslate_ui(self) -> None:
        self.title.setText(_("切换组"))
        self.btn_new.setText(_("新建分组"))
        self.btn_delete.setText(_("删除当前组"))
        self._refresh()

    # ------ 行为 ------
    def _on_new(self) -> None:
        used_keys = {
            key
            for group in self._state.groups()
            for key in (group.key, group.back)
            if key
        }
        used_vars = {g.var for g in self._state.groups() if g.var}
        # 把 ini 自身已有的 [Key*] 节也算占用
        doc = self._state.document()
        if doc is not None:
            for kb in doc.key_bindings:
                if kb.key:
                    used_keys.add(kb.key)
                if kb.back:
                    used_keys.add(kb.back)
                if kb.var:
                    used_vars.add(kb.var)
        # 变量名：从 $switch1 起向上找未占用
        idx = 1
        while f"$switch{idx}" in used_vars:
            idx += 1
        var = f"$switch{idx}"
        # 名字编号也用同一个 idx，方便用户对应
        name = _("分组 {n}").format(n=idx)
        key = _pick_unused_key(used_keys)
        g = Group(name=name, key=key, var=var)
        self._state.add_group(g)

    def _on_context_menu(self, pos: QPoint) -> None:
        item = self.list.itemAt(pos)
        if item is None:
            return
        row = self.list.row(item)
        self._state.set_current_group(row)

        menu = RoundMenu(parent=self.list)
        act_edit = Action(FluentIcon.EDIT, _("编辑（组名/变量/按键/back）"))
        act_edit.triggered.connect(self._edit_current_group)
        act_delete = Action(FluentIcon.DELETE, _("删除"))
        act_delete.triggered.connect(self._on_delete)
        menu.addAction(act_edit)
        menu.addSeparator()
        menu.addAction(act_delete)
        menu.exec(self.list.viewport().mapToGlobal(pos), ani=True)

    def _edit_current_group(self) -> None:
        cur = self._state.current_index()
        groups = self._state.groups()
        if not (0 <= cur < len(groups)):
            return
        g = groups[cur]
        dlg = GroupEditDialog(self.window(), g.name, g.var, g.key, g.back)
        if not dlg.exec():
            return
        name, var, key, back = dlg.values()
        if not name:
            name = g.name
        if var and not var.startswith("$"):
            var = "$" + var
        if not var:
            var = g.var
        if not key:
            key = g.key
        g.name = name
        g.var = var
        g.key = key
        g.back = back
        self._state.notify_group_mutated()

    def _on_delete(self) -> None:
        cur = self._state.current_index()
        if cur >= 0:
            self._state.remove_group(cur)

    def _on_rows_moved(
        self,
        _source_parent,
        source_start: int,
        source_end: int,
        _dest_parent,
        dest_child: int,
    ) -> None:
        """用户拖动 ListWidget 行后，同步到底层 groups 顺序。

        Qt 的 dest_child 是插入位置：向下移动时，源行被移除后目标索引要 -1。
        这里只支持单行移动；多行选择已禁用。
        """
        if self._syncing_drag_order:
            return
        if source_start != source_end:
            self._refresh()
            return
        old = source_start
        new = dest_child
        if dest_child > source_start:
            new = dest_child - 1
        if old == new:
            return
        self._syncing_drag_order = True
        try:
            self._state.move_group(old, new)
        finally:
            self._syncing_drag_order = False

    def _on_row_changed(self, row: int) -> None:
        self._state.set_current_group(row)

    def _refresh(self) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        groups = self._state.groups()
        doc = self._state.document()
        conflicts = group_key_section_conflicts(
            groups,
            tuple(doc.source_section_names) if doc is not None else (),
        )
        for index, group in enumerate(groups):
            stage_n = len(group.stages)
            member_n = len(group.members)
            back_text = (
                _(" · back {back}").format(back=group.back)
                if group.back else ""
            )
            text = _("{name} · {key}{back} · {var} · {n} 档 · {m} 成员").format(
                name=group.name,
                key=group.key,
                back=back_text,
                var=group.var,
                n=stage_n,
                m=member_n,
            )
            item = QListWidgetItem(text)
            conflict_name = conflicts.get(index)
            if conflict_name is not None:
                warning = _("将生成重复 Section：[{section}]").format(
                    section=conflict_name
                )
                item.setForeground(QColor("#e81123"))
                item.setToolTip(warning)
            self.list.addItem(item)
        self.list.blockSignals(False)
        self._refresh_selection(self._state.current_index())

    def _refresh_selection(self, idx: int) -> None:
        if 0 <= idx < self.list.count():
            self.list.setCurrentRow(idx)
        else:
            self.list.setCurrentRow(-1)
