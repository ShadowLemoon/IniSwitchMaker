"""中栏：分组列表（树形）。

每个组一行：组名、按键、挂载点/变量、删除。子组缩进显示，点击切到当前组。
右键菜单：编辑组名/变量（当前挂载点）/按键/back、新建子组、添加挂载点、删除。
拖动重排仅允许在同一父节点内（顶层组之间或兄弟子组之间）。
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
    MessageBox,
    MessageBoxBase,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    StrongBodyLabel,
)

from app.core.ini_writer import group_key_section_conflicts
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.models import Group, StageSlot
from app.models.texture import ColorGroup
from app.ui.group_edit_dialog import GroupEditDialog
from app.ui.info_bar import InfoBar
from app.ui.state import AppState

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
        self.btn_new.clicked.connect(self._show_new_menu)
        root.addWidget(self.btn_new)

        self.btn_new_child = PushButton(FluentIcon.ADD_TO, "")
        self.btn_new_child.setEnabled(False)
        self.btn_new_child.clicked.connect(self._on_new_child)
        root.addWidget(self.btn_new_child)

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
        # 右键菜单：编辑/新建子组/添加挂载点/删除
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
        self.btn_new_child.setText(_("新建子组"))
        self.btn_delete.setText(_("删除当前组"))
        self._refresh()

    # ------ 节点模型（扁平行 → 树节点） ------
    def _flatten(self) -> list[tuple[Group, int]]:
        """返回 [(group, 层级)]，深度优先。"""
        result: list[tuple[Group, int]] = []

        def visit(group: Group, depth: int) -> None:
            result.append((group, depth))
            for child in (group.children if isinstance(group, Group) else []):
                visit(child, depth + 1)

        for group in self._state.root_groups():
            visit(group, 0)
        return result

    def _group_at_row(self, row: int) -> Group | None:
        flat = self._flatten()
        if 0 <= row < len(flat):
            return flat[row][0]
        return None

    # ------ 行为 ------
    def _show_new_menu(self) -> None:
        menu = RoundMenu(parent=self)
        ordinary = Action(FluentIcon.ADD, _("普通切换组"))
        ordinary.triggered.connect(self._on_new)
        color = Action(FluentIcon.PALETTE, _("换色组"))
        color.triggered.connect(self._on_new_color)
        menu.addAction(ordinary)
        menu.addAction(color)
        menu.exec(self.btn_new.mapToGlobal(QPoint(0, self.btn_new.height())))

    def _on_new_color(self) -> None:
        idx = 1
        used = self._state.used_variables()
        while f"$switch{idx}" in used:
            idx += 1
        self._state.add_color_group(ColorGroup(_("换色 {n}").format(n=len(self._state.color_groups()) + 1), self._state.next_key(), f"$switch{idx}"))

    def _on_new(self) -> None:
        key = self._state.next_key()
        idx = 1
        used_names = {g.name for g in self._state.groups()}
        while _("分组 {n}").format(n=idx) in used_names:
            idx += 1
        name = _("分组 {n}").format(n=idx)
        # 变量名：$switchN 递增（覆盖全部挂载点占用）
        used_vars = self._state.used_variables()
        v_idx = 1
        while f"$switch{v_idx}" in used_vars:
            v_idx += 1
        g = Group(name=name, key=key)
        g.slots.append(StageSlot(var=f"$switch{v_idx}"))
        self._state.add_group(g)

    def _on_new_child(self) -> None:
        g = self._state.current_group()
        slot = self._state.current_slot()
        if g is None or slot is None:
            return
        parent_slot_index = self._state.current_slot_index()
        # 同一父档可并列多个子组，只要仍有未被其他分支占用的成员。
        available = self._state.available_child_stages(g, parent_slot_index)
        if not available:
            InfoBar.warning(
                title=_("无法新建子组"),
                content=_("当前挂载点没有仍含未使用部件的档位。"),
                parent=self.window(),
                duration=4000,
            )
            return
        dlg = _ChildStageDialog(available, g.name, self.window())
        if not dlg.exec():
            return
        child = self._state.add_child_group(
            g,
            parent_slot_index,
            dlg.selected_stage(),
        )
        if child is None:
            InfoBar.warning(
                title=_("无法新建子组"),
                content=_("选中的档位不满足挂载条件。"),
                parent=self.window(),
                duration=4000,
            )

    def _on_context_menu(self, pos: QPoint) -> None:
        item = self.list.itemAt(pos)
        if item is None:
            return
        row = self.list.row(item)
        group = self._group_at_row(row)
        if group is None:
            return
        if isinstance(group, ColorGroup):
            self._state.select_color_group(group)
            menu = RoundMenu(parent=self.list)
            edit = Action(FluentIcon.EDIT, _("编辑换色组"))
            edit.triggered.connect(self._edit_current_group)
            delete = Action(FluentIcon.DELETE, _("删除换色组"))
            delete.triggered.connect(self._on_delete)
            menu.addAction(edit)
            menu.addAction(delete)
            menu.exec(self.list.viewport().mapToGlobal(pos))
            return
        self._state.set_current_group_ref(group)

        menu = RoundMenu(parent=self.list)
        parent_info = self._state.parent_of(group)
        act_edit = Action(FluentIcon.EDIT, _("编辑（组名/挂载点变量/按键/back）"))
        act_edit.triggered.connect(self._edit_current_group)
        act_new_child = Action(FluentIcon.ADD_TO, _("新建子组"))
        act_new_child.triggered.connect(self._new_child_for(group))
        act_add_slot = Action(FluentIcon.ADD, _("添加挂载点"))
        act_add_slot.setEnabled(parent_info is not None)
        act_add_slot.triggered.connect(lambda: self._add_slot_for(group))
        act_delete = Action(FluentIcon.DELETE, _("删除"))
        act_delete.triggered.connect(self._delete_for(group))
        menu.addAction(act_edit)
        menu.addAction(act_new_child)
        menu.addAction(act_add_slot)
        menu.addSeparator()
        menu.addAction(act_delete)
        menu.exec(self.list.viewport().mapToGlobal(pos), ani=True)

    def _new_child_for(self, group: Group) -> object:
        def handler() -> None:
            self._state.set_current_group_ref(group)
            self._on_new_child()
        return handler

    def _add_slot_for(self, group: Group) -> None:
        self._state.set_current_group_ref(group)
        parent = self._state.parent_of(group)
        current_slot = self._state.current_slot()
        if parent is None or current_slot is None:
            return
        parent_group, _child_index = parent
        parent_slot_index = current_slot.parent_slot
        if not (0 <= parent_slot_index < len(parent_group.slots)):
            return
        parent_slot = parent_group.slots[parent_slot_index]
        available = [
            i for i, stage in enumerate(parent_slot.stages)
            if stage and not any(
                s.parent_slot == parent_slot_index and s.parent_stage == i
                for s in group.slots
            )
        ]
        if not available:
            InfoBar.warning(
                title=_("无法添加挂载点"),
                content=_("父组没有候选池非空且未占用的档位。"),
                parent=self.window(),
                duration=4000,
            )
            return
        dlg = _ChildStageDialog(available, parent_group.name, self.window())
        if not dlg.exec():
            return
        self._state.add_slot_to_current_group(dlg.selected_stage())

    def _edit_current_group(self) -> None:
        g = self._state.selected_group()
        if g is None:
            return
        slot = g if isinstance(g, ColorGroup) else (self._state.current_slot() or (g.slots[0] if g.slots else None))
        if slot is None:
            return
        dlg = GroupEditDialog(self.window(), g.name, slot.var, g.key, g.back)
        if not dlg.exec():
            return
        name, var, key, back = dlg.values()
        if not name:
            name = g.name
        if var and not var.startswith("$"):
            var = "$" + var
        if not var:
            var = slot.var
        if not key:
            key = g.key
        g.name = name
        slot.var = var
        g.key = key
        g.back = back
        self._state.notify_group_mutated()

    def _delete_for(self, group: Group) -> object:
        def handler() -> None:
            self._state.set_current_group_ref(group)
            self._on_delete()
        return handler

    def _on_delete(self) -> None:
        color = self._state.current_color_group()
        if color is not None:
            box = MessageBox(_("删除换色组"), _("将移除 {slots} 个槽、{stages} 个档位的配置。保存后恢复接管前来源；不删除图片。").format(slots=len(color.slots), stages=len(color.stages)), self.window())
            if box.exec():
                self._state.remove_color_group(color)
            return
        g = self._state.current_group()
        if g is None:
            return
        parent = self._state.parent_of(g)
        if parent is not None:
            # 子组：直接删除（不拦截）
            parent_group, _idx = parent
            mb = MessageBox(
                _("确认删除子组"),
                _("将删除子组「{name}」及其全部挂载点配置。").format(name=g.name),
                self.window(),
            )
            mb.yesButton.setText(_("删除"))
            mb.cancelButton.setText(_("取消"))
            if not mb.exec():
                return
            self._state.remove_child_group(parent_group, g)
            return
        # 顶层组：挂有子组时拦截
        ok, msg = self._state.remove_group_with_rules(
            self._state.current_index()
        )
        if not ok:
            InfoBar.warning(
                title=_("无法删除"),
                content=msg,
                parent=self.window(),
                duration=4000,
            )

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
        只允许同一父节点内的重排；跨父拖动直接刷新还原。
        """
        if self._syncing_drag_order:
            return
        if source_start != source_end:
            self._refresh()
            return
        flat = self._flatten()
        if not (0 <= source_start < len(flat)):
            return
        source_group = flat[source_start][0]
        parent = self._state.parent_of(source_group)
        siblings = (
            self._state.root_groups()
            if parent is None
            else parent[0].children
        )
        source_row_in_siblings = self._index_of(siblings, source_group)
        if source_row_in_siblings < 0:
            self._refresh()
            return

        old = source_start
        new = dest_child
        if dest_child > source_start:
            new = dest_child - 1
        if old == new:
            return
        dest_group = flat[new][0] if 0 <= new < len(flat) else None
        if dest_group is None:
            self._refresh()
            return
        dest_parent = self._state.parent_of(dest_group)
        if (parent is None) != (dest_parent is None):
            self._refresh()
            return
        if parent is not None and dest_parent is not None and parent[0] is not dest_parent[0]:
            self._refresh()
            return

        self._syncing_drag_order = True
        try:
            if parent is None:
                self._state.move_root_group(source_group, dest_group)
            else:
                siblings_list = parent[0].children
                src_idx = self._index_of(siblings_list, source_group)
                dst_idx = self._index_of(siblings_list, dest_group)
                if src_idx < 0 or dst_idx < 0:
                    return
                item = siblings_list.pop(src_idx)
                siblings_list.insert(dst_idx, item)
                self._state.notify_group_mutated()
        finally:
            self._syncing_drag_order = False

    @staticmethod
    def _index_of(groups: list, target: Group) -> int:
        for idx, g in enumerate(groups):
            if g is target:
                return idx
        return -1

    def _on_row_changed(self, row: int) -> None:
        group = self._group_at_row(row)
        if isinstance(group, ColorGroup):
            self._state.select_color_group(group)
        elif group is not None:
            self._state.set_current_group_ref(group)

    def _node_text(self, group: Group, depth: int) -> str:
        if isinstance(group, ColorGroup):
            return _("换色 · {name} · {key} · {var} · {stages} 档 · {slots} 槽").format(name=group.name, key=group.key, var=group.var, stages=len(group.stages), slots=len(group.slots))
        slots = group.slots
        slot = self._state.current_slot() if self._state.current_group() is group else None
        var_text = ""
        if slot is not None and slot.var:
            var_text = slot.var
        elif slots:
            var_text = slots[0].var
        stage_n = len(slot.stages) if slot is not None else (len(slots[0].stages) if slots else 0)
        member_n = len(slot.members) if slot is not None else (len(slots[0].members) if slots else 0)
        suffix = f"{stage_n} 档 · {member_n} 成员"
        indent = "    " * depth
        back_text = (
            _(" · back {back}").format(back=group.back)
            if group.back else ""
        )
        mounting = ""
        parent = self._state.parent_of(group)
        if parent is not None and len(group.slots) > 1:
            mounting = _(" · {n} 挂载点").format(n=len(group.slots))
        elif parent is not None:
            mounting = _(" · 1 挂载点")
        return _("{indent}{name} · {key}{back} · {var}{mounting} · {suffix}").format(
            indent=indent,
            name=group.name,
            key=group.key,
            back=back_text,
            var=var_text or _("(无变量)"),
            mounting=mounting,
            suffix=suffix,
        )

    def _refresh(self) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        groups = self._state.groups()
        doc = self._state.document()
        conflicts = group_key_section_conflicts(
            groups,
            tuple(doc.source_section_names) if doc is not None else (),
            self._state.color_groups(),
        )
        flat = self._flatten()
        for index, (group, depth) in enumerate(flat):
            text = self._node_text(group, depth)
            item = QListWidgetItem(text)
            conflict_names = {
                name for (gid, _sidx), name in conflicts.items() if gid == id(group)
            }
            if conflict_names:
                warning = _("将生成重复 Section：[{section}]").format(
                    section="、".join(sorted(conflict_names, key=str.casefold))
                )
                item.setForeground(QColor("#e81123"))
                item.setToolTip(warning)
            self.list.addItem(item)
        self.list.blockSignals(False)
        self._refresh_selection(self._state.current_index())
        self.btn_new_child.setEnabled(self._state.current_group() is not None)

    def _refresh_selection(self, idx: int) -> None:
        """按当前组对象在扁平列表里定位并高亮。"""
        self.btn_new_child.setVisible(self._state.current_color_group() is None)
        current = self._state.selected_group()
        if current is None:
            self.list.setCurrentRow(-1)
            return
        flat = self._flatten()
        for row, (group, _depth) in enumerate(flat):
            if group is current:
                self.list.setCurrentRow(row)
                return
        self.list.setCurrentRow(-1)


class _ChildStageDialog(MessageBoxBase):
    """选择挂载/新建子组挂到父组的哪个档位。"""

    def __init__(self, stages: list[int], parent_name: str, parent=None) -> None:
        from qfluentwidgets import ComboBox, SubtitleLabel
        super().__init__(parent)
        self._stage = stages[0]
        self.titleLabel = SubtitleLabel(
            _("选择挂在「{name}」的哪个档位：").format(name=parent_name)
        )
        self.viewLayout.addWidget(self.titleLabel)
        self.combo = ComboBox(self)
        for i in stages:
            self.combo.addItem(_("档 {n}").format(n=i))
        if stages:
            self.combo.setCurrentIndex(0)
        self.combo.currentIndexChanged.connect(self._on_index)
        self.viewLayout.addWidget(self.combo)
        self.yesButton.setText(_("确定"))
        self.cancelButton.setText(_("取消"))
        self.widget.setMinimumWidth(360)

    def _on_index(self, idx: int) -> None:
        self._stage = idx

    def selected_stage(self) -> int:
        return self._stage