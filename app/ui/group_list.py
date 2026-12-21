"""中栏：切换组树形列表（支持紧凑双行卡片、多分表展开与快捷管理）。

基于 Fluent ListWidget + 自定义树形绘制委托：
- 根普通组、换色组、子组按层级缩进并绘制树形连接线，消除横向滚动截断。
- 单分表子组直接单行内联显示生效条件（如「当 0·穿鞋 · $leg1 · 3 档」）。
- 多分表子组显示「共享按键 · N 个分表」，并在下方展开可点击的分表叶子直达对应 (group, slot)。
- 保留 ListWidget 模型接口（currentRow / moveRows），兼容同父节点内拖动重排。
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QEvent, QModelIndex, QPoint, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QListWidgetItem,
    QSizePolicy,
    QStyle,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    ComboBox,
    FluentIcon,
    LineEdit,
    ListItemDelegate,
    ListWidget,
    MessageBox,
    MessageBoxBase,
    PushButton,
    RoundMenu,
    StrongBodyLabel,
    SubtitleLabel,
    isDarkTheme,
    themeColor,
)

from app.core.condition_solver import solve_condition_spec, solve_group_condition
from app.core.ini_writer import group_key_section_conflicts
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.models import Group, StageSlot
from app.models.texture import ColorGroup
from app.ui.group_edit_dialog import GroupEditDialog
from app.ui.info_bar import InfoBar
from app.ui.state import AppState

_ROW_META_ROLE = int(Qt.ItemDataRole.UserRole) + 10
_CHEVRON_WIDTH = 18
_INDENT_STEP = 16


@dataclass(frozen=True)
class _RowEntry:
    kind: str  # "group" | "branch" | "color"
    group: Group | ColorGroup
    depth: int
    slot_idx: int | None = None
    is_last: bool = False
    ancestor_continues: tuple[bool, ...] = ()
    has_sub_rows: bool = False
    is_collapsed: bool = False


@dataclass(frozen=True)
class _RowPaintData:
    entry: _RowEntry
    title: str
    subtitle: str
    key_badge: str
    tag_badge: str  # e.g. "换色" or ""
    conflict_text: str


class _GroupTreeDelegate(ListItemDelegate):
    """在 ListWidget 上绘制树形引导线、折叠箭头、双行紧凑卡片与胶囊按键徽标。"""

    def __init__(self, parent: ListWidget) -> None:
        super().__init__(parent)

    def sizeHint(self, option, index: QModelIndex) -> QSize:
        data: _RowPaintData | None = index.data(_ROW_META_ROLE)
        width = max(180, option.rect.width())
        if data is None:
            return QSize(width, 40)
        if data.entry.kind == "branch":
            return QSize(width, 32)
        return QSize(width, 52)

    @staticmethod
    def chevron_rect(item_rect: QRect, depth: int) -> QRect:
        x = item_rect.left() + 8 + depth * _INDENT_STEP
        y = item_rect.top() + (item_rect.height() - 18) // 2
        return QRect(x, y, _CHEVRON_WIDTH, 18)

    def paint(self, painter: QPainter, option, index: QModelIndex) -> None:
        data: _RowPaintData | None = index.data(_ROW_META_ROLE)
        if data is None:
            super().paint(painter, option, index)
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dark = isDarkTheme()
        rect = option.rect.adjusted(3, 2, -3, -2)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        accent = themeColor()

        # 1. 背景高亮卡片
        if selected:
            bg = QColor(255, 255, 255, 22) if dark else QColor(0, 0, 0, 14)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(rect, 6, 6)
            # Fluent 左侧指示条
            bar_h = max(14, rect.height() - 14)
            bar_rect = QRect(rect.left() + 1, rect.top() + (rect.height() - bar_h) // 2, 3, bar_h)
            painter.setBrush(accent)
            painter.drawRoundedRect(bar_rect, 1.5, 1.5)
        elif hovered:
            bg = QColor(255, 255, 255, 11) if dark else QColor(0, 0, 0, 7)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(rect, 6, 6)

        entry = data.entry
        guide_color = QColor(255, 255, 255, 38) if dark else QColor(0, 0, 0, 38)
        painter.setPen(QPen(guide_color, 1))

        # 2. 树形连接线（祖先竖线 + 本节点 L/T 线）
        base_x = option.rect.left() + 8
        for level, cont in enumerate(entry.ancestor_continues):
            if cont:
                gx = base_x + level * _INDENT_STEP + _CHEVRON_WIDTH // 2
                painter.drawLine(gx, option.rect.top(), gx, option.rect.bottom())

        if entry.depth > 0:
            gx = base_x + (entry.depth - 1) * _INDENT_STEP + _CHEVRON_WIDTH // 2
            mid_y = option.rect.center().y()
            end_y = mid_y if entry.is_last else option.rect.bottom()
            painter.drawLine(gx, option.rect.top(), gx, end_y)
            painter.drawLine(gx, mid_y, gx + _INDENT_STEP // 2 + 2, mid_y)

        # 3. 折叠箭头（仅在有子节点/分表叶子的组行绘制）
        text_left = base_x + entry.depth * _INDENT_STEP
        if entry.has_sub_rows:
            c_rect = self.chevron_rect(option.rect, entry.depth)
            chevron_color = QColor(210, 210, 210) if dark else QColor(90, 90, 90)
            painter.setPen(chevron_color)
            chev_font = QFont(option.font)
            chev_font.setPointSize(9)
            painter.setFont(chev_font)
            painter.drawText(c_rect, Qt.AlignmentFlag.AlignCenter, "▸" if entry.is_collapsed else "▾")
            text_left = c_rect.right() + 2
        else:
            text_left += 4

        primary_color = QColor("#e81123") if data.conflict_text else (
            QColor("#F3F3F3") if dark else QColor("#1F1F1F")
        )
        muted_color = QColor("#A6A6A6") if dark else QColor("#616161")

        # 4. 分表叶子行（紧凑单行）
        if entry.kind == "branch":
            right_edge = rect.right() - 8
            sub_font = QFont(option.font)
            sub_font.setPointSize(max(8, option.font.pointSize() - 1))
            sub_fm = QFontMetrics(sub_font)
            sub_w = min(155, sub_fm.horizontalAdvance(data.subtitle) + 4)

            if data.conflict_text:
                warn_w = 18
                painter.setFont(sub_font)
                painter.setPen(QColor("#e81123"))
                painter.drawText(
                    QRect(right_edge - warn_w, rect.top(), warn_w, rect.height()),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                    "⚠",
                )
                right_edge -= warn_w + 2

            painter.setFont(sub_font)
            painter.setPen(muted_color)
            sub_rect = QRect(right_edge - sub_w, rect.top(), sub_w, rect.height())
            painter.drawText(
                sub_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                sub_fm.elidedText(data.subtitle, Qt.TextElideMode.ElideRight, sub_w),
            )

            title_w = max(24, sub_rect.left() - text_left - 6)
            title_font = QFont(option.font)
            title_font.setPointSize(max(8, option.font.pointSize() - 1))
            if selected:
                title_font.setBold(True)
            title_fm = QFontMetrics(title_font)
            painter.setFont(title_font)
            painter.setPen(primary_color)
            painter.drawText(
                QRect(text_left, rect.top(), title_w, rect.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                title_fm.elidedText(data.title, Qt.TextElideMode.ElideRight, title_w),
            )
            painter.restore()
            return

        # 5. 组行（双行紧凑卡片）
        top_rect = QRect(text_left, rect.top() + 5, max(20, rect.right() - text_left - 8), 21)
        bot_rect = QRect(text_left, rect.top() + 27, max(20, rect.right() - text_left - 8), 18)

        right_cursor = top_rect.right()

        # 右侧冲突标记
        if data.conflict_text:
            warn_font = QFont(option.font)
            warn_font.setPointSize(9)
            painter.setFont(warn_font)
            painter.setPen(QColor("#e81123"))
            painter.drawText(
                QRect(right_cursor - 16, top_rect.top(), 16, top_rect.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                "⚠",
            )
            right_cursor -= 20

        # 右侧按键胶囊徽标
        if data.key_badge:
            pill_font = QFont(option.font)
            pill_font.setPointSize(max(7, option.font.pointSize() - 2))
            pill_fm = QFontMetrics(pill_font)
            pill_text = pill_fm.elidedText(data.key_badge, Qt.TextElideMode.ElideRight, 96)
            pill_w = pill_fm.horizontalAdvance(pill_text) + 12
            pill_h = 18
            pill_rect = QRect(
                right_cursor - pill_w,
                top_rect.top() + (top_rect.height() - pill_h) // 2,
                pill_w,
                pill_h,
            )
            pill_bg = QColor(255, 255, 255, 24) if dark else QColor(0, 0, 0, 16)
            pill_border = QColor(255, 255, 255, 36) if dark else QColor(0, 0, 0, 26)
            painter.setPen(QPen(pill_border, 1))
            painter.setBrush(pill_bg)
            painter.drawRoundedRect(pill_rect, 4, 4)
            painter.setFont(pill_font)
            painter.setPen(QColor("#DFDFDF") if dark else QColor("#303030"))
            painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, pill_text)
            right_cursor = pill_rect.left() - 6

        # 左侧可选类型徽标（换色 / 联动 / 常显 / 固定）
        title_left = top_rect.left()
        if data.tag_badge:
            tag_font = QFont(option.font)
            tag_font.setPointSize(max(7, option.font.pointSize() - 2))
            tag_fm = QFontMetrics(tag_font)
            tag_w = tag_fm.horizontalAdvance(data.tag_badge) + 10
            tag_h = 17
            tag_rect = QRect(
                title_left,
                top_rect.top() + (top_rect.height() - tag_h) // 2,
                tag_w,
                tag_h,
            )
            if entry.kind == "color":
                tag_bg = QColor(124, 92, 255, 55) if dark else QColor(124, 92, 255, 30)
                tag_fg = QColor("#C8B8FF") if dark else QColor("#5636C7")
            elif isinstance(entry.group, Group) and entry.group.is_default_fixed:
                tag_bg = QColor(34, 197, 94, 50) if dark else QColor(34, 197, 94, 28)
                tag_fg = QColor("#86EFAC") if dark else QColor("#15803D")
            elif isinstance(entry.group, Group) and entry.group.enable_condition and not entry.group.enable_switch:
                tag_bg = QColor(14, 165, 233, 55) if dark else QColor(14, 165, 233, 30)
                tag_fg = QColor("#7DD3FC") if dark else QColor("#0369A1")
            else:
                tag_bg = QColor(148, 163, 184, 50) if dark else QColor(100, 116, 139, 26)
                tag_fg = QColor("#CBD5E1") if dark else QColor("#475569")
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(tag_bg)
            painter.drawRoundedRect(tag_rect, 4, 4)
            painter.setFont(tag_font)
            painter.setPen(tag_fg)
            painter.drawText(tag_rect, Qt.AlignmentFlag.AlignCenter, data.tag_badge)
            title_left = tag_rect.right() + 6

        # 组标题（加粗）
        title_font = QFont(option.font)
        title_font.setBold(True)
        title_fm = QFontMetrics(title_font)
        avail_title_w = max(20, right_cursor - title_left)
        painter.setFont(title_font)
        painter.setPen(primary_color)
        painter.drawText(
            QRect(title_left, top_rect.top(), avail_title_w, top_rect.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            title_fm.elidedText(data.title, Qt.TextElideMode.ElideRight, avail_title_w),
        )

        # 第二行副标题
        sub_font = QFont(option.font)
        sub_font.setPointSize(max(8, option.font.pointSize() - 1))
        sub_fm = QFontMetrics(sub_font)
        painter.setFont(sub_font)
        painter.setPen(muted_color)
        painter.drawText(
            bot_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            sub_fm.elidedText(data.subtitle, Qt.TextElideMode.ElideRight, bot_rect.width()),
        )

        painter.restore()


class _GroupListWidget(ListWidget):
    """支持点击折叠箭头切换展开/收起的 ListWidget。"""

    def __init__(self, on_toggle_collapse, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._on_toggle_collapse = on_toggle_collapse

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            item = self.itemAt(pos)
            if item is not None:
                data: _RowPaintData | None = item.data(_ROW_META_ROLE)
                if data is not None and data.entry.has_sub_rows:
                    item_rect = self.visualItemRect(item)
                    c_rect = _GroupTreeDelegate.chevron_rect(item_rect, data.entry.depth)
                    if c_rect.adjusted(-4, -4, 4, 4).contains(pos):
                        self._on_toggle_collapse(data.entry.group)
                        event.accept()
                        return
        super().mousePressEvent(event)


class GroupList(QWidget, RetranslatableMixin):
    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self._syncing_drag_order = False
        self._collapsed_groups: set[int] = set()
        self._entries: list[_RowEntry] = []
        self._build_ui()
        self._state.groups_changed.connect(self._refresh)
        self._state.current_group_changed.connect(self._refresh_selection)
        self._state.current_slot_changed.connect(self._on_slot_changed)
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        self.title = StrongBodyLabel("")
        root.addWidget(self.title)

        action_bar = QHBoxLayout()
        action_bar.setSpacing(6)
        self.btn_new = PushButton(FluentIcon.ADD, "")
        self.btn_new.setMinimumWidth(0)
        self.btn_new.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.btn_new.clicked.connect(self._show_new_menu)
        action_bar.addWidget(self.btn_new, 1)

        self.btn_new_child = PushButton(FluentIcon.ADD_TO, "")
        self.btn_new_child.setMinimumWidth(0)
        self.btn_new_child.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.btn_new_child.setEnabled(False)
        self.btn_new_child.clicked.connect(self._on_new_child)
        action_bar.addWidget(self.btn_new_child, 1)
        root.addLayout(action_bar)

        self.list = _GroupListWidget(self._toggle_collapse)
        self.list.setSelectionMode(ListWidget.SingleSelection)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setItemDelegate(_GroupTreeDelegate(self.list))
        self.list.setDragEnabled(True)
        self.list.setAcceptDrops(True)
        self.list.setDropIndicatorShown(True)
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list.model().rowsMoved.connect(self._on_rows_moved)
        self.list.currentRowChanged.connect(self._on_row_changed)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._on_context_menu)
        self.list.itemDoubleClicked.connect(self._on_item_double_clicked)
        root.addWidget(self.list, 1)

        self.btn_delete = PushButton(FluentIcon.DELETE, "")
        self.btn_delete.setMinimumWidth(0)
        self.btn_delete.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.btn_delete.setEnabled(False)
        self.btn_delete.clicked.connect(self._on_delete)
        root.addWidget(self.btn_delete)

    def retranslate_ui(self) -> None:
        self.title.setText(_("切换组"))
        self.btn_new.setText(_("新建分组"))
        self.btn_new_child.setText(_("新建子组"))
        self.btn_delete.setText(_("删除当前组"))
        self._refresh()

    # ------ 节点展平（含多分表叶子） ------
    def _toggle_collapse(self, group: Group | ColorGroup) -> None:
        gid = id(group)
        if gid in self._collapsed_groups:
            self._collapsed_groups.remove(gid)
        else:
            self._collapsed_groups.add(gid)
        self._refresh()

    def _build_entries(self) -> list[_RowEntry]:
        """构建展平树节点列表；多分表子组在其下方展开可点击分表叶子。"""
        result: list[_RowEntry] = []

        def visit_group(
            group: Group | ColorGroup,
            depth: int,
            is_last: bool,
            ancestor_continues: tuple[bool, ...],
        ) -> None:
            if isinstance(group, ColorGroup):
                result.append(_RowEntry(
                    kind="color",
                    group=group,
                    depth=depth,
                    is_last=is_last,
                    ancestor_continues=ancestor_continues,
                ))
                return

            is_child = self._state.parent_of(group) is not None
            expand_branches = is_child and len(group.slots) > 1
            has_sub_rows = expand_branches or bool(group.children)
            collapsed = has_sub_rows and (id(group) in self._collapsed_groups)
            result.append(_RowEntry(
                kind="group",
                group=group,
                depth=depth,
                slot_idx=None,
                is_last=is_last,
                ancestor_continues=ancestor_continues,
                has_sub_rows=has_sub_rows,
                is_collapsed=collapsed,
            ))
            if collapsed:
                return

            next_ancestors = (*ancestor_continues, not is_last) if depth > 0 else ()
            if expand_branches:
                total_branches = len(group.slots)
                for s_idx in range(total_branches):
                    branch_is_last = (s_idx == total_branches - 1) and not group.children
                    result.append(_RowEntry(
                        kind="branch",
                        group=group,
                        depth=depth + 1,
                        slot_idx=s_idx,
                        is_last=branch_is_last,
                        ancestor_continues=next_ancestors,
                    ))
                    # 挂在此分表下的孙子组，紧随该分表叶子展示
                    sub_children = [
                        c for c in group.children
                        if any(cs.parent_slot == s_idx for cs in c.slots)
                    ]
                    # 仅对未已在其他分表下展示过的子组渲染一次
                    for c_i, child in enumerate(sub_children):
                        first_parent_slot = min(cs.parent_slot for cs in child.slots) if child.slots else 0
                        if first_parent_slot != s_idx:
                            continue
                        visit_group(
                            child,
                            depth + 2,
                            c_i == len(sub_children) - 1,
                            (*next_ancestors, not branch_is_last),
                        )
            else:
                children = group.children
                for c_i, child in enumerate(children):
                    visit_group(
                        child,
                        depth + 1,
                        c_i == len(children) - 1,
                        next_ancestors,
                    )

        roots = self._state.root_groups()
        for r_i, root_group in enumerate(roots):
            visit_group(root_group, 0, r_i == len(roots) - 1, ())
        return result

    def _entry_at_row(self, row: int) -> _RowEntry | None:
        if 0 <= row < len(self._entries):
            return self._entries[row]
        return None

    # ------ 新建与编辑 ------
    def _show_new_menu(self) -> None:
        menu = RoundMenu(parent=self)
        ordinary = Action(FluentIcon.ADD, _("部件组"))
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
        self._state.add_color_group(
            ColorGroup(
                _("换色 {n}").format(n=len(self._state.color_groups()) + 1),
                self._state.next_key(),
                f"$switch{idx}",
            )
        )

    def _on_new(self) -> None:
        key = self._state.next_key()
        idx = 1
        used_names = {g.name for g in self._state.groups()}
        while _("分组 {n}").format(n=idx) in used_names:
            idx += 1
        name = _("分组 {n}").format(n=idx)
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
        available = self._state.available_child_stages(g, parent_slot_index)
        if not available:
            InfoBar.warning(
                title=_("无法新建子组"),
                content=_("当前切换表没有仍含未使用部位的档位，请先在档位中勾选部位。"),
                parent=self.window(),
                duration=4000,
            )
            return
        stage_labels = [
            f"{self._state.stage_display_label(slot, i)}（{self._state.stage_summary_text(slot, i)}）"
            for i in available
        ]
        # 保留 (stages, parent_name, parent) 位置参数签名以兼容既有单测替身
        try:
            dlg = _ChildStageDialog(
                available,
                g.name,
                self.window(),
                stage_labels=stage_labels,
            )
        except TypeError:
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
                content=_("选中的档位不满足创建子组的条件。"),
                parent=self.window(),
                duration=4000,
            )

    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        row = self.list.row(item)
        entry = self._entry_at_row(row)
        if entry is None:
            return
        if entry.kind == "branch" and isinstance(entry.group, Group) and entry.slot_idx is not None:
            self._state.set_current_group_ref(entry.group, entry.slot_idx)
            self._edit_branch_var(entry.group, entry.slot_idx)
        elif isinstance(entry.group, Group) and (entry.group.is_default_fixed or not entry.group.enable_switch):
            self._state.set_current_group_ref(entry.group)
        else:
            self._edit_current_group()

    def _on_context_menu(self, pos: QPoint) -> None:
        item = self.list.itemAt(pos)
        if item is None:
            return
        row = self.list.row(item)
        entry = self._entry_at_row(row)
        if entry is None:
            return
        group = entry.group

        if isinstance(group, ColorGroup):
            self._state.select_color_group(group)
            menu = RoundMenu(parent=self.list)
            edit = Action(FluentIcon.EDIT, _("编辑换色组"))
            edit.triggered.connect(self._edit_current_group)
            delete = Action(FluentIcon.DELETE, _("删除换色组"))
            delete.triggered.connect(self._on_delete)
            menu.addAction(edit)
            menu.addAction(delete)
            menu.exec(self.list.viewport().mapToGlobal(pos), ani=True)
            return

        if group.is_default_fixed:
            self._state.set_current_group_ref(group)
            return

        if entry.kind == "branch" and entry.slot_idx is not None:
            slot_idx = entry.slot_idx
            self._state.set_current_group_ref(group, slot_idx)
            menu = RoundMenu(parent=self.list)
            act_var = Action(FluentIcon.EDIT, _("编辑本表变量…"))
            act_var.triggered.connect(lambda: self._edit_branch_var(group, slot_idx))
            act_child = Action(FluentIcon.ADD_TO, _("在此分表下新建下一级子组…"))
            act_child.setEnabled(bool(self._state.available_child_stages(group, slot_idx)))
            act_child.triggered.connect(self._new_child_for(group, slot_idx))
            act_remove = Action(FluentIcon.DELETE, _("移除此分表"))
            act_remove.setEnabled(len(group.slots) > 1)
            act_remove.triggered.connect(lambda: self._remove_branch_with_confirm(group, slot_idx))
            menu.addAction(act_var)
            menu.addAction(act_child)
            menu.addSeparator()
            menu.addAction(act_remove)
            menu.exec(self.list.viewport().mapToGlobal(pos), ani=True)
            return

        self._state.set_current_group_ref(group)
        parent_info = self._state.parent_of(group)
        is_child = parent_info is not None

        menu = RoundMenu(parent=self.list)
        if group.enable_switch:
            edit_label = (
                _("编辑共享属性（组名/按键/反向键）…")
                if is_child and len(group.slots) > 1
                else _("编辑属性（组名/变量/按键/反向键）…")
            )
            act_edit = Action(FluentIcon.EDIT, edit_label)
            act_edit.triggered.connect(self._edit_current_group)
            menu.addAction(act_edit)

            act_new_child = Action(FluentIcon.ADD_TO, _("新建子组…"))
            cur_slot_idx = self._state.current_slot_index() if self._state.current_group() is group else 0
            act_new_child.setEnabled(bool(self._state.available_child_stages(group, cur_slot_idx)))
            act_new_child.triggered.connect(self._new_child_for(group, cur_slot_idx))
            menu.addAction(act_new_child)

            if is_child:
                act_add_slot = Action(FluentIcon.ADD, _("扩展到其他上级档位…"))
                act_add_slot.setEnabled(bool(self._state.available_mount_targets_for_child(group)))
                act_add_slot.triggered.connect(lambda: self._add_slot_for(group))
                menu.addAction(act_add_slot)

            menu.addSeparator()
        delete_label = _("删除整个子组") if is_child else _("删除")
        act_delete = Action(FluentIcon.DELETE, delete_label)
        act_delete.triggered.connect(self._delete_for(group))
        menu.addAction(act_delete)
        menu.exec(self.list.viewport().mapToGlobal(pos), ani=True)

    def _new_child_for(self, group: Group, slot_idx: int = 0) -> object:
        def handler() -> None:
            self._state.set_current_group_ref(group, slot_idx)
            self._on_new_child()
        return handler

    def _add_slot_for(self, group: Group) -> None:
        self._state.set_current_group_ref(group)
        parent = self._state.parent_of(group)
        if parent is None:
            return
        parent_group, _child_index = parent
        targets = self._state.available_mount_targets_for_child(group)
        if not targets:
            InfoBar.warning(
                title=_("无法扩展到其他上级档位"),
                content=_("上级组中没有既含未使用部位、又尚未创建分表的档位。"),
                parent=self.window(),
                duration=4000,
            )
            return
        labels: list[str] = []
        for p_slot_idx, p_stage_idx, free_count, total_count in targets:
            p_slot = parent_group.slots[p_slot_idx]
            stage_lbl = self._state.stage_display_label(p_slot, p_stage_idx)
            if len(parent_group.slots) > 1:
                prefix = self._state.slot_mount_short_label(parent_group, p_slot_idx)
                stage_lbl = f"{prefix} › {stage_lbl}"
            labels.append(
                _("{stage}（可用 {free}/{total} 部位）").format(
                    stage=stage_lbl,
                    free=free_count,
                    total=total_count,
                )
            )
        dlg = _MountTargetDialog(targets, labels, parent_group.name, self.window())
        if not dlg.exec():
            return
        p_slot_idx, p_stage_idx = dlg.selected_target()
        self._state.add_slot_to_group(group, p_slot_idx, p_stage_idx)

    def _edit_branch_var(self, group: Group, slot_idx: int) -> None:
        if not (0 <= slot_idx < len(group.slots)):
            return
        slot = group.slots[slot_idx]
        mount_lbl = self._state.slot_mount_short_label(group, slot_idx)
        dlg = _SlotVarDialog(
            self.window(),
            group.name,
            mount_lbl,
            slot.var,
        )
        if not dlg.exec():
            return
        raw = dlg.value()
        if not raw:
            return
        slot.var = "$" + raw.lstrip("$")
        self._state.notify_group_mutated()

    def _remove_branch_with_confirm(self, group: Group, slot_idx: int) -> None:
        if not (0 <= slot_idx < len(group.slots)):
            return
        mount_lbl = self._state.slot_mount_short_label(group, slot_idx)
        mb = MessageBox(
            _("确认移除此分表"),
            _("将移除「{name}」在「{mount}」下的分表配置（含其档位勾选）。\n不会影响「{name}」在其他上级档位下的分表。").format(
                name=group.name,
                mount=mount_lbl,
            ),
            self.window(),
        )
        mb.yesButton.setText(_("移除"))
        mb.cancelButton.setText(_("取消"))
        if not mb.exec():
            return
        self._state.set_current_group_ref(group, slot_idx)
        ok, msg = self._state.remove_slot_with_rules(slot_idx)
        if not ok and msg:
            InfoBar.warning(
                title=_("无法移除此分表"),
                content=msg,
                parent=self.window(),
                duration=4000,
            )

    def _edit_current_group(self) -> None:
        g = self._state.selected_group()
        if g is None:
            return
        slot = (
            g
            if isinstance(g, ColorGroup)
            else (self._state.current_slot() or (g.slots[0] if g.slots else None))
        )
        if slot is None:
            return
        is_multi_slot_child = (
            isinstance(g, Group)
            and self._state.parent_of(g) is not None
            and len(g.slots) > 1
        )
        var_label = (
            _("当前分表变量（{mount}）：").format(
                mount=self._state.slot_mount_short_label(g, self._state.current_slot_index())
            )
            if is_multi_slot_child
            else None
        )
        dlg = GroupEditDialog(
            self.window(),
            g.name,
            slot.var,
            g.key,
            g.back,
            var_label=var_label,
        )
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
            box = MessageBox(
                _("删除换色组"),
                _("将移除 {slots} 个槽、{stages} 个档位的配置。保存后恢复接管前来源；不删除图片。").format(
                    slots=len(color.slots),
                    stages=len(color.stages),
                ),
                self.window(),
            )
            if box.exec():
                self._state.remove_color_group(color)
            return
        g = self._state.current_group()
        if g is None or g.is_default_fixed:
            return
        parent = self._state.parent_of(g)
        if parent is not None:
            parent_group, _idx = parent
            mb = MessageBox(
                _("确认删除子组"),
                _("将删除子组「{name}」及其全部 {n} 个分表配置。").format(
                    name=g.name,
                    n=len(g.slots),
                ),
                self.window(),
            )
            mb.yesButton.setText(_("删除"))
            mb.cancelButton.setText(_("取消"))
            if not mb.exec():
                return
            self._state.remove_child_group(parent_group, g)
            return
        ok, msg = self._state.remove_group_with_rules(self._state.current_index())
        if not ok:
            InfoBar.warning(
                title=_("无法删除"),
                content=msg,
                parent=self.window(),
                duration=4000,
            )

    # ------ 同父节点内拖动排序 ------
    def _on_rows_moved(
        self,
        _source_parent,
        source_start: int,
        source_end: int,
        _dest_parent,
        dest_child: int,
    ) -> None:
        if self._syncing_drag_order:
            return
        if source_start != source_end:
            self._refresh()
            return
        if not (0 <= source_start < len(self._entries)):
            self._refresh()
            return
        source_entry = self._entries[source_start]
        if source_entry.kind == "branch":
            self._refresh()
            return

        old = source_start
        new = dest_child - 1 if dest_child > source_start else dest_child
        if old == new:
            return
        if not (0 <= new < len(self._entries)):
            self._refresh()
            return
        dest_entry = self._entries[new]
        if dest_entry.kind == "branch":
            self._refresh()
            return

        source_group = source_entry.group
        dest_group = dest_entry.group
        if (isinstance(source_group, Group) and source_group.is_default_fixed) or (
            isinstance(dest_group, Group) and dest_group.is_default_fixed
        ):
            self._refresh()
            return
        parent = (
            None
            if isinstance(source_group, ColorGroup)
            else self._state.parent_of(source_group)
        )
        dest_parent = (
            None
            if isinstance(dest_group, ColorGroup)
            else self._state.parent_of(dest_group)
        )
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
                moved = siblings_list.pop(src_idx)
                siblings_list.insert(dst_idx, moved)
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
        entry = self._entry_at_row(row)
        if entry is None:
            return
        if entry.kind == "color" and isinstance(entry.group, ColorGroup):
            self._state.select_color_group(entry.group)
        elif entry.kind == "branch" and isinstance(entry.group, Group) and entry.slot_idx is not None:
            self._state.set_current_group_ref(entry.group, entry.slot_idx)
        elif isinstance(entry.group, Group):
            self._state.set_current_group_ref(entry.group)

    def _on_slot_changed(self, _slot_idx: int) -> None:
        self._refresh_selection(self._state.current_index())
        self._update_action_states()

    # ------ 展示文案构建 ------
    @staticmethod
    def _cond_mode_short(mode: str) -> str:
        return {
            "any": _("任意"),
            "all": _("全部"),
            "none": _("均不"),
        }.get(mode, mode)

    def _build_paint_data(
        self,
        entry: _RowEntry,
        conflicts: dict[tuple[int, int], str],
        orig_vars: set[str],
    ) -> _RowPaintData:
        group = entry.group

        if isinstance(group, ColorGroup):
            conflict_parts: list[str] = []
            conflict_sec = conflicts.get((id(group), 0))
            if conflict_sec:
                conflict_parts.append(_("将生成重复 Section：[{section}]").format(section=conflict_sec))
            elif group.var.casefold() in orig_vars:
                conflict_parts.append(_("变量 {var} 与原 INI [Constants] 冲突").format(var=group.var))
            cond_part = ""
            if group.enable_condition:
                solved = solve_condition_spec(
                    group.condition_mode,
                    group.condition_triggers,
                    self._state.groups(),
                    self._state.part_bundles(),
                )
                cond_part = _(" · 前提: {mode}({n})").format(
                    mode=self._cond_mode_short(group.condition_mode),
                    n=len(group.condition_triggers),
                )
                if solved.has_cycle:
                    conflict_parts.append(_("检测到循环依赖"))
                elif solved.missing_triggers:
                    conflict_parts.append(_("存在 {n} 项失效依赖").format(n=len(solved.missing_triggers)))
            back_part = _(" · back {back}").format(back=group.back) if group.back else ""
            subtitle = _("{var}{back} · {stages} 档 · {slots} 槽{cond}").format(
                var=group.var or _("(无变量)"),
                back=back_part,
                stages=len(group.stages),
                slots=len(group.slots),
                cond=cond_part,
            )
            return _RowPaintData(
                entry=entry,
                title=group.name,
                subtitle=subtitle,
                key_badge=group.key,
                tag_badge=_("换色"),
                conflict_text="\n".join(conflict_parts),
            )

        assert isinstance(group, Group)
        if entry.kind == "branch" and entry.slot_idx is not None:
            s_idx = entry.slot_idx
            slot = group.slots[s_idx]
            mount_lbl = self._state.slot_mount_short_label(group, s_idx)
            conflict_sec = conflicts.get((id(group), s_idx))
            conflict_text = (
                _("将生成重复 Section：[{section}]").format(section=conflict_sec)
                if conflict_sec
                else (
                    _("变量 {var} 与原 INI [Constants] 冲突").format(var=slot.var)
                    if slot.var.casefold() in orig_vars
                    else ""
                )
            )
            title = _("当 {mount}").format(mount=mount_lbl)
            subtitle = _("{var} · {stages} 档 · {members} 部位").format(
                var=slot.var or _("(无变量)"),
                stages=len(slot.stages),
                members=len(slot.members),
            )
            return _RowPaintData(
                entry=entry,
                title=title,
                subtitle=subtitle,
                key_badge="",
                tag_badge="",
                conflict_text=conflict_text,
            )

        # 部件组行（内置常显 / 纯条件联动 / 固定显示跳过 / 普通切换 / 子组）
        conflict_names = {
            name for (gid, _sidx), name in conflicts.items() if gid == id(group)
        }
        var_conflicts = [
            s.var for s in group.slots
            if group.enable_switch and s.var and s.var.casefold() in orig_vars
        ]
        conflict_parts: list[str] = []
        if conflict_names:
            conflict_parts.append(
                _("将生成重复 Section：[{section}]").format(
                    section="、".join(sorted(conflict_names, key=str.casefold))
                )
            )
        if var_conflicts:
            conflict_parts.append(
                _("变量与原 INI [Constants] 冲突：{vars}").format(
                    vars="、".join(var_conflicts)
                )
            )
        cond_part = ""
        if group.enable_condition:
            solved = solve_group_condition(
                group, self._state.groups(), self._state.part_bundles()
            )
            cond_part = _("前提: {mode}({n})").format(
                mode=self._cond_mode_short(group.condition_mode),
                n=len(group.condition_triggers),
            )
            if solved.has_cycle:
                conflict_parts.append(_("检测到循环依赖"))
            elif solved.missing_triggers:
                conflict_parts.append(
                    _("存在 {n} 项失效依赖").format(n=len(solved.missing_triggers))
                )
        conflict_text = "\n".join(conflict_parts)

        if group.is_default_fixed:
            slot = group.slots[0] if group.slots else None
            total = len(slot.members) if slot else 0
            checked = len(slot.stages[0]) if (slot and slot.stages) else 0
            subtitle = _("固定显示/跳过 · {checked}/{total} 显示").format(
                checked=checked, total=total
            ) if total else _("固定显示/跳过 · 0 部位")
            return _RowPaintData(
                entry=entry,
                title=group.name,
                subtitle=subtitle,
                key_badge="",
                tag_badge=_("常显"),
                conflict_text=conflict_text,
            )

        if not group.enable_switch:
            slot = group.slots[0] if group.slots else None
            total = len(slot.members) if slot else 0
            if group.enable_condition:
                subtitle = _("仅{cond} · {members} 部位").format(
                    cond=cond_part,
                    members=total,
                )
                tag = _("联动")
            else:
                subtitle = _("固定显示/跳过 · {members} 部位").format(members=total)
                tag = _("固定")
            return _RowPaintData(
                entry=entry,
                title=group.name,
                subtitle=subtitle,
                key_badge="",
                tag_badge=tag,
                conflict_text=conflict_text,
            )

        is_child = self._state.parent_of(group) is not None
        back_part = _(" · back {back}").format(back=group.back) if group.back else ""
        cond_suffix = f" · {cond_part}" if cond_part else ""
        if is_child and len(group.slots) > 1:
            subtitle = _("共享按键{back} · {n} 个分表{cond}").format(
                back=back_part,
                n=len(group.slots),
                cond=cond_suffix,
            )
        elif is_child and len(group.slots) == 1:
            slot = group.slots[0]
            mount_lbl = self._state.slot_mount_short_label(group, 0)
            subtitle = _("当 {mount} · {var} · {stages} 档 · {members} 部位{cond}").format(
                mount=mount_lbl,
                var=slot.var or _("(无变量)"),
                stages=len(slot.stages),
                members=len(slot.members),
                cond=cond_suffix,
            )
        else:
            slot = group.slots[0] if group.slots else None
            subtitle = _("{var}{back} · {stages} 档 · {members} 部位{cond}").format(
                var=(slot.var if slot and slot.var else _("(无变量)")),
                back=back_part,
                stages=len(slot.stages) if slot else 0,
                members=len(slot.members) if slot else 0,
                cond=cond_suffix,
            )
        return _RowPaintData(
            entry=entry,
            title=group.name,
            subtitle=subtitle,
            key_badge=group.key,
            tag_badge="",
            conflict_text=conflict_text,
        )

    def _update_action_states(self) -> None:
        selected = self._state.selected_group()
        color = self._state.current_color_group()
        is_default_fixed = isinstance(selected, Group) and selected.is_default_fixed
        self.btn_delete.setEnabled(selected is not None and not is_default_fixed)
        self.btn_new_child.setVisible(color is None)
        if color is not None:
            return
        g = self._state.current_group()
        if g is None or not g.enable_switch:
            self.btn_new_child.setEnabled(False)
            self.btn_new_child.setToolTip(_("请先选择一个启用按键切换的部件组"))
            return
        avail = self._state.available_child_stages(g, self._state.current_slot_index())
        self.btn_new_child.setEnabled(bool(avail))
        if avail:
            self.btn_new_child.setToolTip(_("在当前组的已有档位下创建二级子切换组"))
        else:
            self.btn_new_child.setToolTip(
                _("当前切换表没有仍含未使用部位的档位，请先勾选至少一个部位到档位中")
            )

    def _refresh(self) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        self._entries = self._build_entries()
        groups = self._state.groups()
        doc = self._state.document()
        conflicts = group_key_section_conflicts(
            groups,
            tuple(doc.source_section_names) if doc is not None else (),
            self._state.color_groups(),
        )
        orig_vars = self._state.original_constant_vars()
        for entry in self._entries:
            paint_data = self._build_paint_data(entry, conflicts, orig_vars)
            item = QListWidgetItem(f"{paint_data.title} · {paint_data.subtitle}")
            item.setData(_ROW_META_ROLE, paint_data)
            if entry.kind == "branch" or (isinstance(entry.group, Group) and entry.group.is_default_fixed):
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
            tooltip_lines = [paint_data.title, paint_data.subtitle]
            if paint_data.key_badge:
                tooltip_lines.append(_("按键：{key}").format(key=paint_data.key_badge))
            if paint_data.conflict_text:
                tooltip_lines.append("⚠ " + paint_data.conflict_text)
                item.setForeground(QColor("#e81123"))
            item.setToolTip("\n".join(tooltip_lines))
            self.list.addItem(item)
        self.list.blockSignals(False)
        self._refresh_selection(self._state.current_index())
        self._update_action_states()

    def _refresh_selection(self, _idx: int) -> None:
        self._update_action_states()
        current = self._state.selected_group()
        if current is None:
            self.list.blockSignals(True)
            self.list.setCurrentRow(-1)
            self.list.blockSignals(False)
            return

        cur_slot_idx = self._state.current_slot_index()
        target_row = -1
        # 优先精确高亮对应分表叶子（多分表子组展开时），否则高亮组自身行
        for row, entry in enumerate(self._entries):
            if entry.group is not current:
                continue
            if entry.kind == "branch" and entry.slot_idx == cur_slot_idx:
                target_row = row
                break
            if entry.kind in ("group", "color") and target_row < 0:
                target_row = row

        self.list.blockSignals(True)
        self.list.setCurrentRow(target_row)
        self.list.blockSignals(False)


class _ChildStageDialog(MessageBoxBase):
    """选择新建子组挂到父组的哪个档位（保留向后兼容构造签名）。"""

    def __init__(
        self,
        stages: list[int],
        parent_name: str,
        parent=None,
        *,
        stage_labels: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self._stages = list(stages)
        self._stage = self._stages[0] if self._stages else 0
        self.titleLabel = SubtitleLabel(
            _("在「{name}」的哪个档位下新建子组？").format(name=parent_name)
        )
        self.viewLayout.addWidget(self.titleLabel)
        self.hintLabel = CaptionLabel(
            _("子组只能从所选上级档位已勾选且未被其他子组占用的部位中进行切换。")
        )
        self.hintLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.hintLabel)
        self.combo = ComboBox(self)
        for idx, stage_num in enumerate(self._stages):
            text = (
                stage_labels[idx]
                if stage_labels and idx < len(stage_labels)
                else _("档 {n}").format(n=stage_num)
            )
            self.combo.addItem(text)
        if self._stages:
            self.combo.setCurrentIndex(0)
        self.combo.currentIndexChanged.connect(self._on_index)
        self.viewLayout.addWidget(self.combo)
        self.yesButton.setText(_("创建子组"))
        self.cancelButton.setText(_("取消"))
        self.widget.setMinimumWidth(420)

    def _on_index(self, idx: int) -> None:
        if 0 <= idx < len(self._stages):
            self._stage = self._stages[idx]

    def selected_stage(self) -> int:
        return self._stage


class _MountTargetDialog(MessageBoxBase):
    """选择把当前子组扩展到父组（任意分表下）的哪个档位。"""

    def __init__(
        self,
        targets: list[tuple[int, int, int, int]],
        labels: list[str],
        parent_name: str,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._targets = list(targets)
        self._selected = (targets[0][0], targets[0][1]) if targets else (0, 0)
        self.titleLabel = SubtitleLabel(
            _("扩展到「{name}」的其他档位").format(name=parent_name)
        )
        self.viewLayout.addWidget(self.titleLabel)
        self.hintLabel = BodyLabel(
            _("新分表将与当前子组共享按键，但拥有独立的变量和档位配置。")
        )
        self.hintLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.hintLabel)
        self.combo = ComboBox(self)
        for text in labels:
            self.combo.addItem(text)
        if labels:
            self.combo.setCurrentIndex(0)
        self.combo.currentIndexChanged.connect(self._on_index)
        self.viewLayout.addWidget(self.combo)
        self.yesButton.setText(_("添加分表"))
        self.cancelButton.setText(_("取消"))
        self.widget.setMinimumWidth(440)

    def _on_index(self, idx: int) -> None:
        if 0 <= idx < len(self._targets):
            p_slot_idx, p_stage_idx, _free, _total = self._targets[idx]
            self._selected = (p_slot_idx, p_stage_idx)

    def selected_target(self) -> tuple[int, int]:
        return self._selected


class _SlotVarDialog(MessageBoxBase):
    """快速编辑单个分表的变量名。"""

    def __init__(self, parent, group_name: str, mount_label: str, current_var: str) -> None:
        super().__init__(parent)
        self.titleLabel = SubtitleLabel(
            _("编辑分表变量 · {name}").format(name=group_name)
        )
        self.viewLayout.addWidget(self.titleLabel)
        self.hintLabel = CaptionLabel(
            _("适用上级档位：{mount}（不含 $ 前缀，保存时自动补 $）").format(mount=mount_label)
        )
        self.hintLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.hintLabel)
        self.edit_var = LineEdit(self)
        self.edit_var.setText(current_var.lstrip("$"))
        self.edit_var.setPlaceholderText(_("例如 leg1"))
        self.viewLayout.addWidget(self.edit_var)
        self.yesButton.setText(_("确定"))
        self.cancelButton.setText(_("取消"))
        self.widget.setMinimumWidth(380)

    def value(self) -> str:
        return self.edit_var.text().strip()
