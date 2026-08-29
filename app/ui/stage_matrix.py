"""右栏：档位矩阵。

单表显示当前挂载点（slot）：行按 TextureOverride 节分组：每个节起始处插入一行"分组标题"
（整行合并，无 checkbox）。其余行 = 该节下被加入当前挂载点的成员。
列 = 档位（0..N-1），单元格 = qfw.CheckBox。

嵌套切换组：
    - 顶部挂载点标签一行，一次编辑一个挂载点（切换式，不同时显示多个矩阵）。
    - 档位增删/重排只作用于当前挂载点。
    - 删除挂有子组的档位按联动规则拦截或解除挂载。
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    CaptionLabel,
    CheckBox,
    FluentIcon,
    MessageBox,
    MessageBoxBase,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    StrongBodyLabel,
    TableItemDelegate,
    TableWidget,
    setCustomStyleSheet,
)

from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.models import DrawCall, DrawIndexedMember, Group, SimpleSkipMember, StageSlot
from app.ui.parts_pool import DRAWCALL_MIME, SIMPLE_SKIP_MIME
from app.ui.state import AppState


def _member_bucket(member) -> tuple[str, str]:
    if isinstance(member, SimpleSkipMember):
        return ("simple_skip", "")
    return ("section", member.section)


def _section_short(name: str) -> str:
    """去掉 'TextureOverride' 前缀和角色名前缀，只保留 BodyA/B/... 这种短名。

    例如 'TextureOverrideHyacineBodyA' → 'BodyA'。
    找不到 'Body'/'Head'/'Hair' 之类关键字时退化为节名末段。
    """
    raw = name.removeprefix("TextureOverride")
    for kw in ("Body", "Head", "Hair", "Face", "Coat", "Dress", "Arm", "Leg", "Chest"):
        idx = raw.rfind(kw)
        if idx >= 0:
            return raw[idx:]
    return raw or name


class _StageMatrixDelegate(TableItemDelegate):
    """禁用标题行 hover/pressed/selected 背景的 TableItemDelegate。

    qfluentwidgets 的 row hover 是 delegate 级别画的，item flags 无法禁用。
    标题行的判定交给 StageMatrix._is_title_row。
    """

    def __init__(self, table, is_title_row):
        super().__init__(table)
        self._is_title_row = is_title_row

    def paint(self, painter, option, index):
        if self._is_title_row(index.row()):
            old_hover = self.hoverRow
            old_pressed = self.pressedRow
            old_selected = self.selectedRows.copy()
            try:
                if self.hoverRow == index.row():
                    self.hoverRow = -1
                if self.pressedRow == index.row():
                    self.pressedRow = -1
                self.selectedRows.discard(index.row())
                return super().paint(painter, option, index)
            finally:
                self.hoverRow = old_hover
                self.pressedRow = old_pressed
                self.selectedRows = old_selected
        return super().paint(painter, option, index)


class StageMatrix(QWidget, RetranslatableMixin):
    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self.setAcceptDrops(True)
        # 表格行 → 当前挂载点内 member 索引（section 标题行存 -1）
        self._row_to_member: list[int] = []
        self._current_member: int = -1
        self._build_ui()
        self._state.current_group_changed.connect(lambda _i: self._refresh())
        self._state.current_slot_changed.connect(lambda _i: self._refresh())
        self._state.groups_changed.connect(self._refresh)
        self._state.document_changed.connect(lambda _d: self._refresh())
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        self.title = StrongBodyLabel("")
        root.addWidget(self.title)

        # 挂载点切换标签行
        self.slot_bar = QHBoxLayout()
        self.slot_bar.setSpacing(6)
        self.slot_label = CaptionLabel(_("挂载点："))
        self.slot_bar.addWidget(self.slot_label)
        self.slot_bar.addStretch(1)
        self.btn_add_mount = PushButton(FluentIcon.ADD, _("添加挂载点"))
        self.btn_add_mount.clicked.connect(self._on_add_mount)
        self.btn_add_mount.hide()
        self.slot_bar.addWidget(self.btn_add_mount)
        root.addLayout(self.slot_bar)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.btn_add_stage = PrimaryPushButton(FluentIcon.ADD, "")
        self.btn_add_stage.clicked.connect(self._on_add_stage)
        self.btn_del_stage = PushButton(FluentIcon.REMOVE, "")
        self.btn_del_stage.clicked.connect(self._on_del_stage)
        bar.addWidget(self.btn_add_stage)
        bar.addWidget(self.btn_del_stage)
        bar.addStretch(1)
        root.addLayout(bar)

        self.hint = CaptionLabel("")
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.hint)

        self.table = TableWidget(self)
        self.table.setItemDelegate(_StageMatrixDelegate(self.table, self._is_title_row))
        self.table.setColumnCount(0)
        self.table.setRowCount(0)
        # 全部对齐 ZZZ-OneDragon 的 area_table 设置
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setBorderVisible(True)
        self.table.setShowGrid(True)
        # gridline-color 与 fluent 表头边线一致，并保留 border-radius（必须合写，
        # 因为 setCustomStyleSheet 会整体覆盖之前的值——setBorderRadius 也是用它实现的）
        setCustomStyleSheet(
            self.table,
            "QTableView { gridline-color: rgba(0, 0, 0, 15); border-radius: 8px; }",
            "QTableView { gridline-color: rgba(255, 255, 255, 21); border-radius: 8px; }",
        )
        self.table.setWordWrap(True)
        self.table.verticalHeader().setVisible(True)
        # 行头右键菜单：删除/上移/下移
        vh = self.table.verticalHeader()
        vh.setContextMenuPolicy(Qt.CustomContextMenu)
        vh.customContextMenuRequested.connect(self._on_row_header_context_menu)
        # 禁止用户拖动行/列改尺寸
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        vh.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        # 允许拖表头重排：列任意；行只允许同一显示分组内
        hh = self.table.horizontalHeader()
        hh.setContextMenuPolicy(Qt.CustomContextMenu)
        hh.customContextMenuRequested.connect(self._on_column_header_context_menu)
        hh.setSectionsMovable(True)
        hh.sectionMoved.connect(self._on_column_moved)
        vh.setSectionsMovable(True)
        vh.sectionMoved.connect(self._on_row_moved)
        # 列宽我们在 _refresh 里 setColumnWidth；行高用默认
        self.table.setEditTriggers(TableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(TableWidget.SelectionMode.NoSelection)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # cellClicked: 点任意单元格（含 checkbox）都更新当前行
        self.table.cellClicked.connect(self._on_cell_clicked)
        root.addWidget(self.table, 1)

    def retranslate_ui(self) -> None:
        self.title.setText(_("档位矩阵"))
        self.btn_add_stage.setText(_("+ 档位"))
        self.btn_del_stage.setText(_("- 末档"))
        self.slot_label.setText(_("挂载点："))
        self.btn_add_mount.setText(_("添加挂载点"))
        self._refresh()

    # ---- 拖入 ----
    def dragEnterEvent(self, ev: QDragEnterEvent) -> None:
        has_member = (
            ev.mimeData().hasFormat(DRAWCALL_MIME)
            or ev.mimeData().hasFormat(SIMPLE_SKIP_MIME)
        )
        if has_member and self._state.current_group() is not None:
            ev.acceptProposedAction()

    def dragMoveEvent(self, ev) -> None:
        if (
            ev.mimeData().hasFormat(DRAWCALL_MIME)
            or ev.mimeData().hasFormat(SIMPLE_SKIP_MIME)
        ):
            ev.acceptProposedAction()

    def dropEvent(self, ev: QDropEvent) -> None:
        group = self._state.current_group()
        doc = self._state.document()
        if group is None or doc is None:
            ev.ignore()
            return

        if ev.mimeData().hasFormat(SIMPLE_SKIP_MIME):
            raw = ev.mimeData().data(SIMPLE_SKIP_MIME).data().decode(
                "utf-8", errors="ignore"
            )
            parts = raw.split("\t", 1)
            if len(parts) != 2:
                ev.ignore()
                return
            section, hash_value = parts
            member = next(
                (
                    item
                    for item in self._state.simple_skips()
                    if item.section == section and item.hash == hash_value
                ),
                None,
            )
            if member is None:
                ev.ignore()
                return
            if self._state.add_member_to_current_group(member):
                ev.acceptProposedAction()
            else:
                ev.ignore()
            return

        if not ev.mimeData().hasFormat(DRAWCALL_MIME):
            ev.ignore()
            return
        raw = ev.mimeData().data(DRAWCALL_MIME).data().decode("utf-8", errors="ignore")
        parts = raw.split("\t")
        if len(parts) != 3:
            ev.ignore()
            return
        sec, label, raw_args = parts

        # 在 doc 里找对应的 drawcall（按 section + raw_args）；label 仅用作 fallback
        dc: DrawCall | None = None
        for c in doc.sections.get(sec, []):
            if (c.raw_args or "") == raw_args:
                dc = c
                break
        if dc is None:
            ev.ignore()
            return

        member = DrawIndexedMember(
            section=sec,
            label=label or dc.label or "",
            raw_args=raw_args,
        )
        if self._state.add_member_to_current_group(member):
            ev.acceptProposedAction()
        else:
            ev.ignore()

    # ---- 挂载点切换 ----
    def _slot_buttons(self) -> list[PushButton]:
        found = []
        for i in range(self.slot_bar.count()):
            w = self.slot_bar.itemAt(i).widget()
            if isinstance(w, PushButton) and w is not self.btn_add_mount and w.property(
                "slot_index"
            ) is not None:
                found.append(w)
        return found

    def _refresh_slot_bar(self) -> None:
        """重建挂载点切换标签行。"""
        for btn in self._slot_buttons():
            self.slot_bar.removeWidget(btn)
            btn.hide()
            btn.deleteLater()

        g = self._state.current_group()
        if g is None:
            self.slot_label.hide()
            self.btn_add_mount.hide()
            return
        self.slot_label.show()

        for idx, slot in enumerate(g.slots):
            btn = PushButton(self._slot_display_name(g, idx, slot))
            btn.setProperty("slot_index", idx)
            btn.setCheckable(True)
            btn.setChecked(idx == self._state.current_slot_index())
            btn.clicked.connect(
                lambda _c, i=idx: self._state.set_current_slot(i)
            )
            self.slot_bar.insertWidget(self.slot_bar.count() - 2, btn)

        # 子组才允许添加挂载点；根组不提供。
        is_root = self._state.parent_of(g) is None
        self.btn_add_mount.setVisible(not is_root)

    def _slot_display_name(self, g: Group, idx: int, slot: StageSlot) -> str:
        parent = self._state.parent_of(g)
        if parent is None:
            return _("根挂载点")
        parent_group, _child_index = parent
        if not (0 <= slot.parent_slot < len(parent_group.slots)):
            return _("挂载点 {n}").format(n=idx + 1)
        parent_stage = slot.parent_stage
        stage_label = _("档 {n}").format(n=parent_stage)
        return f"{parent_group.name} › {stage_label}"

    def _on_add_mount(self) -> None:
        g = self._state.current_group()
        current_slot = self._state.current_slot()
        if g is None or current_slot is None:
            return
        parent = self._state.parent_of(g)
        if parent is None:
            return
        parent_group, _child_index = parent
        parent_slot_index = current_slot.parent_slot
        if not (0 <= parent_slot_index < len(parent_group.slots)):
            return
        parent_slot = parent_group.slots[parent_slot_index]
        # 找出候选池非空的档位列表
        available = [
            i for i, stage in enumerate(parent_slot.stages)
            if stage and not any(
                s.parent_slot == parent_slot_index
                and s.parent_stage == i
                for s in g.slots
            )
        ]
        if not available:
            InfoBar = _lazy_info_bar()
            InfoBar.warning(
                title=_("无法添加挂载点"),
                content=_("父组没有候选池非空且未占用的档位。"),
                parent=self.window(),
                duration=4000,
            )
            return
        # 让用户选择挂载到哪个父档
        dlg = _MountStageDialog(available, parent_group.name, self.window())
        if not dlg.exec():
            return
        self._state.add_slot_to_current_group(dlg.selected_stage())

    # ---- 增删档位 / 删成员 ----
    def _on_add_stage(self) -> None:
        self._state.add_stage_to_current_slot()

    def _on_del_stage(self) -> None:
        self._state.remove_last_stage_from_current_slot()

    def _on_cell_toggled(self, member_idx: int, stage_idx: int, checked: bool) -> None:
        slot = self._state.current_slot()
        if slot is None:
            return
        if stage_idx >= len(slot.stages):
            return
        stage = slot.stages[stage_idx]
        if checked and member_idx not in stage:
            stage.append(member_idx)
        elif not checked and member_idx in stage:
            stage.remove(member_idx)
        self._state.notify_group_mutated()

    def _is_title_row(self, row: int) -> bool:
        """表格行是否为 BodyA/BodyB/BodyC 标题行。"""
        return 0 <= row < len(self._row_to_member) and self._row_to_member[row] < 0

    def _on_cell_clicked(self, row: int, _col: int) -> None:
        if not (0 <= row < len(self._row_to_member)):
            return
        m_idx = self._row_to_member[row]
        # 标题行：忽略点击，不改变当前选中
        if m_idx < 0:
            self._current_member = -1
            return
        self._current_member = m_idx

    def _on_row_header_context_menu(self, pos: QPoint) -> None:
        vh = self.table.verticalHeader()
        row = vh.logicalIndexAt(pos)
        if not (0 <= row < len(self._row_to_member)):
            return
        m_idx = self._row_to_member[row]
        if m_idx < 0:
            return  # 标题行不响应
        self._current_member = m_idx

        slot = self._state.current_slot()
        if slot is None:
            return

        menu = RoundMenu(parent=self.table)
        act_up = Action(FluentIcon.UP, _("上移"))
        act_up.triggered.connect(lambda: self._move_member(slot, m_idx, -1))
        act_up.setEnabled(self._can_move(slot, m_idx, -1))
        act_down = Action(FluentIcon.DOWN, _("下移"))
        act_down.triggered.connect(lambda: self._move_member(slot, m_idx, +1))
        act_down.setEnabled(self._can_move(slot, m_idx, +1))
        act_del = Action(FluentIcon.DELETE, _("删除部位"))
        act_del.triggered.connect(lambda: self._delete_member_with_confirm(m_idx))

        menu.addAction(act_up)
        menu.addAction(act_down)
        menu.addSeparator()
        menu.addAction(act_del)
        menu.exec(vh.mapToGlobal(pos), ani=True)

    def _move_target(self, slot: StageSlot, m_idx: int, delta: int) -> int | None:
        bucket = _member_bucket(slot.members[m_idx])
        step = -1 if delta < 0 else 1
        for target in range(m_idx + step, len(slot.members) if step > 0 else -1, step):
            if _member_bucket(slot.members[target]) == bucket:
                return target
        return None

    def _can_move(self, slot: StageSlot, m_idx: int, delta: int) -> bool:
        return self._move_target(slot, m_idx, delta) is not None

    def _move_member(self, slot: StageSlot, m_idx: int, delta: int) -> None:
        if slot is None:
            return
        target = self._move_target(slot, m_idx, delta)
        if target is None:
            return
        self._state.switch_member_in_current_slot(m_idx, target)

    def _delete_member_with_confirm(self, m_idx: int) -> None:
        slot = self._state.current_slot()
        if slot is None or not (0 <= m_idx < len(slot.members)):
            return
        m = slot.members[m_idx]
        label = (
            _("{name} · {hash}").format(name=m.name, hash=m.hash)
            if isinstance(m, SimpleSkipMember)
            else (m.label or _("<未命名>"))
        )
        mb = MessageBox(
            _("确认删除部位"),
            _("将从当前挂载点移除：{label}\n（不影响左栏来源或原 ini 内容）").format(
                label=label,
            ),
            self.window(),
        )
        mb.yesButton.setText(_("删除"))
        mb.cancelButton.setText(_("取消"))
        if not mb.exec():
            return
        ok, extra = self._state.delete_member_from_current_slot(m_idx)
        if ok and extra:
            _lazy_info_bar().info(
                title=_("已删除"),
                content=extra,
                parent=self.window(),
                duration=4000,
            )

    # ---- 表头拖动重排 ----
    def _on_column_header_context_menu(self, pos: QPoint) -> None:
        hh = self.table.horizontalHeader()
        col = hh.logicalIndexAt(pos)
        slot = self._state.current_slot()
        if slot is None or not (0 <= col < len(slot.stages)):
            return

        menu = RoundMenu(parent=self.table)
        act_left = Action(FluentIcon.LEFT_ARROW, _("左移"))
        act_left.triggered.connect(lambda: self._move_stage(col, -1))
        act_left.setEnabled(self._can_move_stage(slot, col, -1))
        act_right = Action(FluentIcon.RIGHT_ARROW, _("右移"))
        act_right.triggered.connect(lambda: self._move_stage(col, +1))
        act_right.setEnabled(self._can_move_stage(slot, col, +1))
        act_del = Action(FluentIcon.DELETE, _("删除档位"))
        act_del.triggered.connect(lambda: self._delete_stage_with_confirm(col))

        menu.addAction(act_left)
        menu.addAction(act_right)
        menu.addSeparator()
        menu.addAction(act_del)
        menu.exec(hh.mapToGlobal(pos), ani=True)

    def _can_move_stage(self, slot: StageSlot, stage_idx: int, delta: int) -> bool:
        target = stage_idx + delta
        return 0 <= stage_idx < len(slot.stages) and 0 <= target < len(slot.stages)

    def _move_stage(self, stage_idx: int, delta: int) -> None:
        slot = self._state.current_slot()
        if slot is None or not self._can_move_stage(slot, stage_idx, delta):
            return
        self._state.move_stage_in_current_slot(stage_idx, delta)

    def _delete_stage_with_confirm(self, stage_idx: int) -> None:
        slot = self._state.current_slot()
        if slot is None or not (0 <= stage_idx < len(slot.stages)):
            return
        g = self._state.current_group()
        is_root = g is not None and self._state.parent_of(g) is None
        mounted = (
            g is not None
            and bool(self._state._children_mounted_on(g, self._state.current_slot_index(), stage_idx))
        )
        if mounted:
            mb = MessageBox(
                _("确认删除档位"),
                _(
                    "档位 {n} 下挂有子组。\n"
                    "若子组还有其他挂载点，将解除此挂载并丢弃该挂载点的勾选配置；"
                    "若这是子组最后一个挂载点，将被禁止。"
                ).format(n=stage_idx),
                self.window(),
            )
            mb.yesButton.setText(_("删除"))
            mb.cancelButton.setText(_("取消"))
            if not mb.exec():
                return
        ok, msg = self._state.delete_stage_with_rules(stage_idx)
        if not ok:
            _lazy_info_bar().warning(
                title=_("无法删除档位"),
                content=msg or _("该档位下挂有子组。"),
                parent=self.window(),
                duration=4000,
            )
        elif msg and (is_root or msg.startswith(_("已删除"))):
            pass  # 常规删除无需打扰

    def _on_column_moved(self, _logical: int, old_visual: int, new_visual: int) -> None:
        """列拖动：直接重排当前挂载点 stages 列表，触发 refresh 让 visual 顺序复位。"""
        slot = self._state.current_slot()
        if slot is None or old_visual == new_visual:
            return
        if not (0 <= old_visual < len(slot.stages) and 0 <= new_visual < len(slot.stages)):
            return
        self._state.move_stage_in_current_slot(old_visual, new_visual - old_visual)

    def _on_row_moved(self, _logical: int, old_visual: int, new_visual: int) -> None:
        """行拖动：只允许同一显示分组内移动。

        普通成员按 Section 分组，所有简单跳过成员共用一个分组。
        oldVisual/newVisual 是表格内的视觉行号，需要先映射到 member 索引。
        """
        slot = self._state.current_slot()
        if slot is None or old_visual == new_visual:
            return
        if not (0 <= old_visual < len(self._row_to_member)
                and 0 <= new_visual < len(self._row_to_member)):
            self._state.notify_group_mutated()
            return
        m_old = self._row_to_member[old_visual]
        m_new = self._row_to_member[new_visual]
        if m_old < 0 or m_new < 0:
            self._state.notify_group_mutated()
            return
        if _member_bucket(slot.members[m_old]) != _member_bucket(slot.members[m_new]):
            self._state.notify_group_mutated()
            return
        self._state.switch_member_in_current_slot(m_old, m_new)

    def _show_empty_table(self, headers: list[str]) -> None:
        """显示一个空表格承载框。

        用于未选择组/组内无成员时保持矩阵区域位置稳定，不再隐藏 table。
        """
        self.table.setVisible(True)
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.table.clearSpans()
        self.table.setColumnCount(max(1, len(headers)))
        self.table.setHorizontalHeaderLabels(headers or [_("(无档位)")])
        for c in range(self.table.columnCount()):
            self.table.setColumnWidth(c, 56)
        self.table.blockSignals(False)
        self._row_to_member = []

    # ---- 渲染 ----
    def _refresh(self) -> None:
        self._refresh_slot_bar()
        g = self._state.current_group()
        slot = self._state.current_slot()
        if g is None or slot is None:
            self.hint.setVisible(True)
            self.hint.setText(_("从中栏选择一个组，或新建一个组开始编辑。"))
            self._show_empty_table([_("(无档位)")])
            self.btn_add_stage.setEnabled(False)
            self.btn_del_stage.setEnabled(False)
            return

        self.btn_add_stage.setEnabled(True)
        self.btn_del_stage.setEnabled(bool(slot.stages))

        if not slot.members:
            self.hint.setVisible(True)
            self.hint.setText(_("把左栏的部位拖到这里加入当前挂载点。"))
            headers = [_("档 {n}").format(n=i) for i in range(len(slot.stages))]
            self._show_empty_table(headers or [_("(无档位)")])
            return

        self.hint.setVisible(False)
        self.table.setVisible(True)

        # 普通成员按 Section 分桶；所有简单跳过成员聚合到同一个桶。
        buckets: dict[tuple[str, str], list[int]] = {}
        for i, m in enumerate(slot.members):
            buckets.setdefault(_member_bucket(m), []).append(i)

        # 计算表格行数 = 每个显示分组一个标题行 + 该组成员行
        total_rows = sum(1 + len(v) for v in buckets.values())
        col_count = max(1, len(slot.stages))

        self.table.blockSignals(True)
        # 复位表头 visual 顺序（避免上一轮拖动残留）
        hh = self.table.horizontalHeader()
        vh = self.table.verticalHeader()
        hh.blockSignals(True)
        vh.blockSignals(True)
        for visual in range(hh.count()):
            logical = hh.logicalIndex(visual)
            if logical != visual:
                hh.moveSection(visual, logical)
        for visual in range(vh.count()):
            logical = vh.logicalIndex(visual)
            if logical != visual:
                vh.moveSection(visual, logical)
        hh.blockSignals(False)
        vh.blockSignals(False)
        # setRowCount(0) 比 clearContents() 更彻底：会销毁所有 cellWidget，
        # 避免上一轮 CheckBox 残留覆盖新填的标题 item。
        self.table.setRowCount(0)
        self.table.clearSpans()
        # 必须先设列数再设行数，否则新行可能按旧列数（或 0）建格子，
        # 后续即便 setColumnCount 也无法挽回，导致多列 widget 显示在同一格里。
        self.table.setColumnCount(col_count)
        self.table.setRowCount(total_rows)
        # 每列固定宽度，参照 ZZZ-OneDragon 那个表格的做法
        for c in range(col_count):
            self.table.setColumnWidth(c, 56)

        if slot.stages:
            self.table.setHorizontalHeaderLabels(
                [_("档 {n}").format(n=i) for i in range(len(slot.stages))]
            )
        else:
            self.table.setHorizontalHeaderLabels([_("(无档位)")])

        # row → member_idx 映射；标题行 = -1
        self._row_to_member = []
        vh_labels: list[str] = []

        row = 0
        for (bucket_kind, section), member_idxs in buckets.items():
            short = (
                _("简单跳过 IB")
                if bucket_kind == "simple_skip"
                else _section_short(section)
            )
            # ---- 分组标题行：section 名只放进行头，表格本体塞 disabled 空 item ----
            self._row_to_member.append(-1)
            vh_labels.append(short)
            for c in range(col_count):
                item = QTableWidgetItem("")
                # 无 selectable/enabled/editable，避免标题行右侧空格子 hover/选中
                item.setFlags(Qt.ItemFlag.NoItemFlags)
                self.table.setItem(row, c, item)
            # 标题行也设一下高度，避免被压扁
            self.table.setRowHeight(row, 32)
            row += 1

            # ---- 成员行 ----
            for mi in member_idxs:
                m = slot.members[mi]
                self._row_to_member.append(mi)
                if isinstance(m, SimpleSkipMember):
                    vh_labels.append(
                        _("{name} · {hash}").format(name=m.name, hash=m.hash)
                    )
                else:
                    vh_labels.append(m.label)
                for c in range(len(slot.stages)):
                    cb = CheckBox()
                    cb.setChecked(mi in slot.stages[c])
                    cb.setFixedSize(32, 32)
                    cb.setStyleSheet(cb.styleSheet() + 'CheckBox { margin-left: 8px; }')
                    cb.toggled.connect(
                        lambda checked, rr=mi, cc=c: self._on_cell_toggled(rr, cc, checked)
                    )
                    self.table.setCellWidget(row, c, cb)
                row += 1

        self.table.setVerticalHeaderLabels(vh_labels)
        self.table.blockSignals(False)
        self.table.resizeColumnsToContents()

        # 选中状态根据新表清理
        if not (0 <= self._current_member < len(slot.members)):
            self._current_member = -1


def _lazy_info_bar():
    from app.ui.info_bar import InfoBar
    return InfoBar


class _MountStageDialog(MessageBoxBase):
    """选择挂载到父组的哪个档位。"""

    def __init__(self, stages: list[int], parent_name: str, parent=None) -> None:
        from qfluentwidgets import ComboBox, SubtitleLabel
        super().__init__(parent)
        self._stage = stages[0]
        self.titleLabel = SubtitleLabel(
            _("选择挂载到「{name}」的哪个档位：").format(name=parent_name)
        )
        self.viewLayout.addWidget(self.titleLabel)
        from qfluentwidgets import BodyLabel
        self.contentLabel = BodyLabel(_("只有候选池非空的档位可以挂载。"))
        self.viewLayout.addWidget(self.contentLabel)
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