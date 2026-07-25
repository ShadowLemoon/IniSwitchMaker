"""右栏：档位矩阵。

单表显示，行按 TextureOverride 节分组：每个节起始处插入一行"分组标题"
（整行合并，无 checkbox）。其余行 = 该节下被加入本组的成员。
列 = 档位（0..N-1），单元格 = qfw.CheckBox。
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
from app.models import DrawCall, DrawIndexedMember, SimpleSkipMember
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


def _sort_members(group, doc) -> None:
    """把 group.members 按 (doc.sections 中节出现顺序, 节内 drawcall 出现顺序) 重排，
    并同步修正 group.stages 里的索引。

    没有 doc（state 中未加载）时不动。
    """
    if doc is None or not group.members:
        return
    # 节顺序
    section_order = {name: idx for idx, name in enumerate(doc.sections.keys())}
    # 节内 drawcall 顺序（按 raw_args 匹配）
    in_section_order: dict[tuple[str, str], int] = {}
    for sec, calls in doc.sections.items():
        for i, c in enumerate(calls):
            in_section_order[(sec, c.raw_args or "")] = i

    def key(m):
        sec_idx = section_order.get(m.section, 9999)
        if isinstance(m, SimpleSkipMember):
            return (sec_idx, 9999)
        ds_idx = in_section_order.get((m.section, m.raw_args), 9999)
        return (sec_idx, ds_idx)

    # 计算 old_idx -> new_idx 映射
    indexed = list(enumerate(group.members))
    sorted_indexed = sorted(indexed, key=lambda t: key(t[1]))
    old_to_new = {old: new for new, (old, _m) in enumerate(sorted_indexed)}
    # 重排 members
    group.members = [m for _, m in sorted_indexed]
    # 修正 stages
    new_stages = []
    for stage in group.stages:
        new_stages.append([old_to_new[i] for i in stage if i in old_to_new])
    group.stages = new_stages


class StageMatrix(QWidget, RetranslatableMixin):
    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self.setAcceptDrops(True)
        # 表格行 → 全局 member 索引（section 标题行存 -1）
        self._row_to_member: list[int] = []
        self._current_member: int = -1
        self._build_ui()
        self._state.current_group_changed.connect(lambda _i: self._refresh())
        self._state.groups_changed.connect(self._refresh)
        self._state.document_changed.connect(lambda _d: self._refresh())
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        self.title = StrongBodyLabel("")
        root.addWidget(self.title)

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
            if member is None or self._state.is_fixed_member(member):
                ev.ignore()
                return
            if any(
                isinstance(existing, SimpleSkipMember)
                and existing.section.casefold() == section.casefold()
                for existing in group.members
            ):
                ev.acceptProposedAction()
                return
            group.members.append(member)
            if not group.stages:
                group.stages.append([])
            _sort_members(group, doc)
            self._state.notify_group_mutated()
            ev.acceptProposedAction()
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

        # 去重：组内已经有这条
        for m in group.members:
            if (
                isinstance(m, DrawIndexedMember)
                and m.section == sec
                and m.raw_args == raw_args
                and m.label == label
            ):
                ev.acceptProposedAction()
                return

        group.members.append(DrawIndexedMember(
            section=sec, label=label or dc.label or "", raw_args=raw_args,
        ))
        if not group.stages:
            group.stages.append([])
        _sort_members(group, doc)
        self._state.notify_group_mutated()
        ev.acceptProposedAction()

    # ---- 增删档位 / 删成员 ----
    def _on_add_stage(self) -> None:
        g = self._state.current_group()
        if g is None:
            return
        g.stages.append([])
        self._state.notify_group_mutated()

    def _on_del_stage(self) -> None:
        g = self._state.current_group()
        if g is None or not g.stages:
            return
        g.stages.pop()
        self._state.notify_group_mutated()

    def _on_cell_toggled(self, member_idx: int, stage_idx: int, checked: bool) -> None:
        g = self._state.current_group()
        if g is None:
            return
        if stage_idx >= len(g.stages):
            return
        stage = g.stages[stage_idx]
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

        g = self._state.current_group()
        if g is None:
            return

        menu = RoundMenu(parent=self.table)
        act_up = Action(FluentIcon.UP, _("上移"))
        act_up.triggered.connect(lambda: self._move_member(m_idx, -1))
        act_up.setEnabled(self._can_move(g, m_idx, -1))
        act_down = Action(FluentIcon.DOWN, _("下移"))
        act_down.triggered.connect(lambda: self._move_member(m_idx, +1))
        act_down.setEnabled(self._can_move(g, m_idx, +1))
        act_del = Action(FluentIcon.DELETE, _("删除部位"))
        act_del.triggered.connect(lambda: self._delete_member_with_confirm(m_idx))

        menu.addAction(act_up)
        menu.addAction(act_down)
        menu.addSeparator()
        menu.addAction(act_del)
        menu.exec(vh.mapToGlobal(pos), ani=True)

    def _move_target(self, g, m_idx: int, delta: int) -> int | None:
        bucket = _member_bucket(g.members[m_idx])
        step = -1 if delta < 0 else 1
        for target in range(m_idx + step, len(g.members) if step > 0 else -1, step):
            if _member_bucket(g.members[target]) == bucket:
                return target
        return None

    def _can_move(self, g, m_idx: int, delta: int) -> bool:
        return self._move_target(g, m_idx, delta) is not None

    def _move_member(self, m_idx: int, delta: int) -> None:
        g = self._state.current_group()
        if g is None:
            return
        target = self._move_target(g, m_idx, delta)
        if target is None:
            return
        g.members[m_idx], g.members[target] = g.members[target], g.members[m_idx]

        def remap(i: int) -> int:
            if i == m_idx:
                return target
            if i == target:
                return m_idx
            return i
        g.stages = [[remap(i) for i in stage] for stage in g.stages]
        self._current_member = target
        self._state.notify_group_mutated()

    def _delete_member_with_confirm(self, m_idx: int) -> None:
        g = self._state.current_group()
        if g is None or not (0 <= m_idx < len(g.members)):
            return
        m = g.members[m_idx]
        label = (
            _("{name} · {hash}").format(name=m.name, hash=m.hash)
            if isinstance(m, SimpleSkipMember)
            else (m.label or _("<未命名>"))
        )
        mb = MessageBox(
            _("确认删除部位"),
            _("将从切换组移除：{label}\n（不影响左栏来源或原 ini 内容）").format(
                label=label,
            ),
            self.window(),
        )
        mb.yesButton.setText(_("删除"))
        mb.cancelButton.setText(_("取消"))
        if not mb.exec():
            return
        del g.members[m_idx]

        def remap(i):
            if i == m_idx:
                return None
            return i - 1 if i > m_idx else i
        new_stages = []
        for stage in g.stages:
            new_stages.append([j for j in (remap(i) for i in stage) if j is not None])
        g.stages = new_stages
        self._current_member = -1
        self._state.notify_group_mutated()

    # ---- 表头拖动重排 ----
    def _on_column_header_context_menu(self, pos: QPoint) -> None:
        hh = self.table.horizontalHeader()
        col = hh.logicalIndexAt(pos)
        g = self._state.current_group()
        if g is None or not (0 <= col < len(g.stages)):
            return

        menu = RoundMenu(parent=self.table)
        act_left = Action(FluentIcon.LEFT_ARROW, _("左移"))
        act_left.triggered.connect(lambda: self._move_stage(col, -1))
        act_left.setEnabled(self._can_move_stage(g, col, -1))
        act_right = Action(FluentIcon.RIGHT_ARROW, _("右移"))
        act_right.triggered.connect(lambda: self._move_stage(col, +1))
        act_right.setEnabled(self._can_move_stage(g, col, +1))
        act_del = Action(FluentIcon.DELETE, _("删除档位"))
        act_del.triggered.connect(lambda: self._delete_stage_with_confirm(col))

        menu.addAction(act_left)
        menu.addAction(act_right)
        menu.addSeparator()
        menu.addAction(act_del)
        menu.exec(hh.mapToGlobal(pos), ani=True)

    def _can_move_stage(self, g, stage_idx: int, delta: int) -> bool:
        target = stage_idx + delta
        return 0 <= stage_idx < len(g.stages) and 0 <= target < len(g.stages)

    def _move_stage(self, stage_idx: int, delta: int) -> None:
        g = self._state.current_group()
        if g is None or not self._can_move_stage(g, stage_idx, delta):
            return
        stage = g.stages.pop(stage_idx)
        g.stages.insert(stage_idx + delta, stage)
        self._state.notify_group_mutated()

    def _delete_stage_with_confirm(self, stage_idx: int) -> None:
        g = self._state.current_group()
        if g is None or not (0 <= stage_idx < len(g.stages)):
            return
        mb = MessageBox(
            _("确认删除档位"),
            _("将删除档位 {n}，该档位下的勾选状态也会一起删除。").format(n=stage_idx),
            self.window(),
        )
        mb.yesButton.setText(_("删除"))
        mb.cancelButton.setText(_("取消"))
        if not mb.exec():
            return
        g.stages.pop(stage_idx)
        self._state.notify_group_mutated()

    def _on_column_moved(self, _logical: int, old_visual: int, new_visual: int) -> None:
        """列拖动：直接重排 g.stages 列表，触发 refresh 让 visual 顺序复位。"""
        g = self._state.current_group()
        if g is None or old_visual == new_visual:
            return
        if not (0 <= old_visual < len(g.stages) and 0 <= new_visual < len(g.stages)):
            return
        stage = g.stages.pop(old_visual)
        g.stages.insert(new_visual, stage)
        self._state.notify_group_mutated()

    def _on_row_moved(self, _logical: int, old_visual: int, new_visual: int) -> None:
        """行拖动：只允许同一显示分组内移动。

        普通成员按 Section 分组，所有简单跳过成员共用一个分组。
        oldVisual/newVisual 是表格内的视觉行号，需要先映射到 member 索引。
        """
        g = self._state.current_group()
        if g is None or old_visual == new_visual:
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
        if _member_bucket(g.members[m_old]) != _member_bucket(g.members[m_new]):
            self._state.notify_group_mutated()
            return
        member = g.members.pop(m_old)
        g.members.insert(m_new, member)

        def remap(i: int) -> int:
            if i == m_old:
                return m_new
            if m_old < m_new and m_old < i <= m_new:
                return i - 1
            if m_new < m_old and m_new <= i < m_old:
                return i + 1
            return i
        g.stages = [[remap(i) for i in stage] for stage in g.stages]
        self._current_member = m_new
        self._state.notify_group_mutated()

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
        g = self._state.current_group()
        if g is None:
            self.hint.setVisible(True)
            self.hint.setText(_("从中栏选择一个组，或新建一个组开始编辑。"))
            self._show_empty_table([_("(无档位)")])
            self.btn_add_stage.setEnabled(False)
            self.btn_del_stage.setEnabled(False)
            return

        self.btn_add_stage.setEnabled(True)
        self.btn_del_stage.setEnabled(bool(g.stages))

        if not g.members:
            self.hint.setVisible(True)
            self.hint.setText(_("把左栏的部位拖到这里加入本组。"))
            headers = [_("档 {n}").format(n=i) for i in range(len(g.stages))]
            self._show_empty_table(headers or [_("(无档位)")])
            return

        self.hint.setVisible(False)
        self.table.setVisible(True)

        # 普通成员按 Section 分桶；所有简单跳过成员聚合到同一个桶。
        buckets: dict[tuple[str, str], list[int]] = {}
        for i, m in enumerate(g.members):
            buckets.setdefault(_member_bucket(m), []).append(i)

        # 计算表格行数 = 每个显示分组一个标题行 + 该组成员行
        total_rows = sum(1 + len(v) for v in buckets.values())
        col_count = max(1, len(g.stages))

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

        if g.stages:
            self.table.setHorizontalHeaderLabels(
                [_("档 {n}").format(n=i) for i in range(len(g.stages))]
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
                m = g.members[mi]
                self._row_to_member.append(mi)
                if isinstance(m, SimpleSkipMember):
                    vh_labels.append(
                        _("{name} · {hash}").format(name=m.name, hash=m.hash)
                    )
                else:
                    vh_labels.append(m.label)
                for c in range(len(g.stages)):
                    cb = CheckBox()
                    cb.setChecked(mi in g.stages[c])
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
        if not (0 <= self._current_member < len(g.members)):
            self._current_member = -1