"""右栏：档位矩阵（上下文感知的分表工作区）。

- 普通根组：隐藏分表条，界面简洁无嵌套术语；已挂子组的父档在列头与单元格清晰区分「常驻」与「→子组」。
- 子切换组：顶部展示路径面包屑、分表切换条、本表变量、实时生效条件、移除分表，以及同级并列子组快捷条；父档自动常驻（直出）部位直接以灰色锁定行嵌入矩阵并保持与父表一致的排列顺序。
- 列头右键：重命名档位、在此档位下新建子组、跳转到子组、复制档位、全选/清空本档、左移/右移、删除档位。
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QSizePolicy,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    FlowLayout,
    FluentIcon,
    LineEdit,
    MessageBox,
    MessageBoxBase,
    PushButton,
    RoundMenu,
    StrongBodyLabel,
    SubtitleLabel,
    TableItemDelegate,
    TableWidget,
    TogglePushButton,
    isDarkTheme,
    qconfig,
    setCustomStyleSheet,
)

from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.models import (
    BundleMember,
    DrawCall,
    DrawIndexedMember,
    Group,
    SimpleSkipMember,
    StageSlot,
    SwitchMember,
    member_identity,
)
from app.ui.group_list import _MountTargetDialog
from app.ui.parts_pool import BUNDLE_MIME, DRAWCALL_MIME, SIMPLE_SKIP_MIME
from app.ui.state import AppState


@dataclass(frozen=True)
class _MatrixRow:
    kind: str  # "title" | "passthrough" | "member"
    section: str
    member_idx: int = -1
    member: SwitchMember | None = None


def _member_bucket(member) -> tuple[str, str]:
    if isinstance(member, BundleMember):
        return ("bundle", "")
    if isinstance(member, SimpleSkipMember):
        return ("simple_skip", "")
    return ("section", member.section)


def _section_short(name: str) -> str:
    """去掉 'TextureOverride' 前缀和角色名前缀，只保留 BodyA/B/... 这种短名。"""
    raw = name.removeprefix("TextureOverride")
    for kw in ("Body", "Head", "Hair", "Face", "Coat", "Dress", "Arm", "Leg", "Chest"):
        idx = raw.rfind(kw)
        if idx >= 0:
            return raw[idx:]
    return raw or name


class _ChipFlowLayout(FlowLayout):
    """流式芯片布局：最小宽度恒为 0（绝不撑宽三栏分界线），超宽时自动换行并自适应高度。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, needAni=False, isTight=False)
        self.setContentsMargins(0, 0, 0, 0)
        self.setHorizontalSpacing(6)
        self.setVerticalSpacing(4)

    def minimumSize(self) -> QSize:
        sz = super().minimumSize()
        return QSize(0, sz.height())

    def _doLayout(self, rect: QRect, move: bool) -> int:
        margin = self.contentsMargins()
        avail_w = max(0, rect.width() - margin.left() - margin.right())
        x = rect.x() + margin.left()
        y = rect.y() + margin.top()
        row_h = 0
        space_x = self.horizontalSpacing()
        space_y = self.verticalSpacing()
        right_edge = rect.right() - margin.right()

        for item in self._items:
            w = item.widget()
            if w is not None and w.isHidden():
                continue
            hint = item.sizeHint()
            item_w = min(hint.width(), avail_w) if avail_w > 0 else hint.width()
            item_h = hint.height()
            if x + item_w > right_edge + 1 and row_h > 0:
                x = rect.x() + margin.left()
                y += row_h + space_y
                row_h = 0
            if move:
                item.setGeometry(QRect(QPoint(x, y), QSize(item_w, item_h)))
            x += item_w + space_x
            row_h = max(row_h, item_h)

        return y + row_h + margin.bottom() - rect.y()


class _StageVerticalHeader(QHeaderView):
    """垂直行头：为自动常驻锁定行绘制柔和灰底与灰字，不受 QHeaderView QSS 硬编码文字颜色限制。"""

    def __init__(self, is_passthrough_row, parent=None) -> None:
        super().__init__(Qt.Orientation.Vertical, parent)
        self._is_passthrough_row = is_passthrough_row

    def paintSection(self, painter, rect, logicalIndex) -> None:
        if not self._is_passthrough_row(logicalIndex):
            super().paintSection(painter, rect, logicalIndex)
            return
        painter.save()
        dark = isDarkTheme()
        bg = QColor(255, 255, 255, 11) if dark else QColor(0, 0, 0, 11)
        border = QColor(255, 255, 255, 21) if dark else QColor(0, 0, 0, 15)
        painter.fillRect(rect, bg)
        painter.setPen(border)
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        painter.drawLine(rect.topRight(), rect.bottomRight())
        painter.drawLine(rect.topLeft(), rect.bottomLeft())

        text = ""
        model = self.model()
        if model is not None:
            raw = model.headerData(
                logicalIndex,
                Qt.Orientation.Vertical,
                Qt.ItemDataRole.DisplayRole,
            )
            if raw is not None:
                text = str(raw)
        font = self.font()
        font.setPixelSize(13)
        painter.setFont(font)
        painter.setPen(QColor("#8C8C8C") if dark else QColor("#787878"))
        text_rect = rect.adjusted(6, 0, -5, 0)
        elided = painter.fontMetrics().elidedText(
            text,
            Qt.TextElideMode.ElideRight,
            max(0, text_rect.width()),
        )
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided,
        )
        painter.restore()


class _StageMatrixDelegate(TableItemDelegate):
    """禁用标题行与自动常驻行 hover/pressed/selected 背景，并为自动常驻行绘制柔和灰底。"""

    def __init__(self, table, is_title_row, is_passthrough_row=None):
        super().__init__(table)
        self._is_title_row = is_title_row
        self._is_passthrough_row = is_passthrough_row or (lambda _r: False)

    def paint(self, painter, option, index):
        row = index.row()
        is_title = self._is_title_row(row)
        is_pt = self._is_passthrough_row(row)
        if is_title or is_pt:
            old_hover = self.hoverRow
            old_pressed = self.pressedRow
            old_selected = self.selectedRows.copy()
            try:
                if self.hoverRow == row:
                    self.hoverRow = -1
                if self.pressedRow == row:
                    self.pressedRow = -1
                self.selectedRows.discard(row)
                super().paint(painter, option, index)
                if is_pt:
                    painter.save()
                    tint = (
                        QColor(255, 255, 255, 11)
                        if isDarkTheme()
                        else QColor(0, 0, 0, 11)
                    )
                    painter.fillRect(option.rect, tint)
                    painter.restore()
                return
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
        # 表格行描述（含标题行、自动常驻锁定行、可编辑成员行）
        self._rows: list[_MatrixRow] = []
        # 表格行 → 当前挂载点内 member 索引（标题行与自动常驻行均存 -1）
        self._row_to_member: list[int] = []
        self._row_to_section: list[str] = []
        self._current_member: int = -1
        self._suspend_var_edit = False
        # 同根组树内切组时保持垂直滚动对齐
        self._last_root_group: Group | None = None
        self._last_group_ref: Group | None = None
        self._last_slot_idx: int = -1
        self._build_ui()
        self._state.current_group_changed.connect(lambda _i: self._refresh())
        self._state.current_slot_changed.connect(lambda _i: self._refresh())
        self._state.groups_changed.connect(self._refresh)
        self._state.document_changed.connect(lambda _d: self._refresh())
        qconfig.themeChanged.connect(self._on_theme_changed)
        self.destroyed.connect(self._disconnect_theme)
        self._bind_i18n()

    def _disconnect_theme(self) -> None:
        try:
            qconfig.themeChanged.disconnect(self._on_theme_changed)
        except (RuntimeError, TypeError):
            pass

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 4, 8, 6)
        root.setSpacing(4)

        # ---- 子组专属：分表上下文卡片（根组完全隐藏） ----
        self.branch_card = QFrame(self)
        self.branch_card.setObjectName("branchCard")
        branch_layout = QVBoxLayout(self.branch_card)
        branch_layout.setContentsMargins(10, 6, 10, 6)
        branch_layout.setSpacing(4)

        # Row A: 面包屑 + 返回父组
        crumb_row = QHBoxLayout()
        crumb_row.setSpacing(8)
        self.lbl_breadcrumb = CaptionLabel("")
        self.lbl_breadcrumb.setWordWrap(True)
        self.lbl_breadcrumb.setMinimumWidth(0)
        self.lbl_breadcrumb.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        crumb_row.addWidget(self.lbl_breadcrumb, 1)
        self.btn_back_parent = PushButton(FluentIcon.RETURN, "")
        self.btn_back_parent.setMaximumWidth(190)
        self.btn_back_parent.clicked.connect(self._on_back_to_parent)
        crumb_row.addWidget(self.btn_back_parent)
        branch_layout.addLayout(crumb_row)

        # Row B: 分表切换胶囊标签行（流式换行，避免多分表撑宽右栏） + 扩展到其他上级档位
        self._slot_btn_group = QButtonGroup(self)
        self._slot_btn_group.setExclusive(True)
        slot_row = QHBoxLayout()
        slot_row.setSpacing(6)
        self.slot_label = CaptionLabel("")
        self.slot_label.setContentsMargins(0, 5, 0, 0)
        slot_row.addWidget(self.slot_label, 0, Qt.AlignmentFlag.AlignTop)
        self.slot_chips_host = QWidget(self.branch_card)
        self.slot_chips_host.setMinimumWidth(0)
        self.slot_chips_host.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.slot_bar = _ChipFlowLayout(self.slot_chips_host)
        self.btn_add_mount = PushButton(FluentIcon.ADD, "", self.slot_chips_host)
        self.btn_add_mount.clicked.connect(self._on_add_mount)
        self.slot_bar.addWidget(self.btn_add_mount)
        slot_row.addWidget(self.slot_chips_host, 1)
        branch_layout.addLayout(slot_row)

        # Row C: 本表变量 + 生效条件 + 移除此分表
        var_row = QHBoxLayout()
        var_row.setSpacing(8)
        self.lbl_slot_var = BodyLabel("")
        var_row.addWidget(self.lbl_slot_var)
        self.edit_slot_var = LineEdit()
        self.edit_slot_var.setMinimumWidth(72)
        self.edit_slot_var.setMaximumWidth(120)
        self.edit_slot_var.editingFinished.connect(self._on_slot_var_done)
        var_row.addWidget(self.edit_slot_var)

        self.lbl_condition = CaptionLabel("")
        self.lbl_condition.setWordWrap(True)
        self.lbl_condition.setMinimumWidth(0)
        self.lbl_condition.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.lbl_condition.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        var_row.addWidget(self.lbl_condition, 1)

        self.btn_remove_mount = PushButton(FluentIcon.DELETE, "")
        self.btn_remove_mount.clicked.connect(self._on_remove_current_mount)
        var_row.addWidget(self.btn_remove_mount)
        branch_layout.addLayout(var_row)

        self.branch_card.hide()
        root.addWidget(self.branch_card)

        # ---- 子组：父档空候选池警示条 ----
        self.empty_parent_banner = QFrame(self)
        self.empty_parent_banner.setObjectName("emptyParentBanner")
        ep_layout = QHBoxLayout(self.empty_parent_banner)
        ep_layout.setContentsMargins(8, 4, 8, 4)
        ep_layout.setSpacing(6)
        self.lbl_empty_parent = CaptionLabel("")
        self.lbl_empty_parent.setWordWrap(True)
        self.lbl_empty_parent.setMinimumWidth(0)
        self.lbl_empty_parent.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        ep_layout.addWidget(self.lbl_empty_parent, 1)
        self.btn_goto_parent_check = PushButton(FluentIcon.EDIT, "")
        self.btn_goto_parent_check.clicked.connect(self._on_back_to_parent)
        ep_layout.addWidget(self.btn_goto_parent_check)
        self.empty_parent_banner.hide()
        root.addWidget(self.empty_parent_banner)

        # ---- 子组：同级并列子组快捷条（流式换行，绝不撑宽三栏） ----
        self.sibling_banner = QFrame(self)
        self.sibling_banner.setObjectName("siblingBanner")
        sib_outer = QHBoxLayout(self.sibling_banner)
        sib_outer.setContentsMargins(8, 4, 8, 4)
        sib_outer.setSpacing(6)
        self.lbl_siblings = CaptionLabel("")
        self.lbl_siblings.setContentsMargins(0, 5, 0, 0)
        sib_outer.addWidget(self.lbl_siblings, 0, Qt.AlignmentFlag.AlignTop)
        self.sibling_chips_host = QWidget(self.sibling_banner)
        self.sibling_chips_host.setMinimumWidth(0)
        self.sibling_chips_host.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.sibling_layout = _ChipFlowLayout(self.sibling_chips_host)
        sib_outer.addWidget(self.sibling_chips_host, 1)
        self.sibling_banner.hide()
        root.addWidget(self.sibling_banner)

        # ---- 父组：下级子组直达快捷条（流式换行，绝不撑宽三栏） ----
        self.children_banner = QFrame(self)
        self.children_banner.setObjectName("childrenBanner")
        ch_outer = QHBoxLayout(self.children_banner)
        ch_outer.setContentsMargins(8, 4, 8, 4)
        ch_outer.setSpacing(6)
        self.lbl_children_strip = CaptionLabel("")
        self.lbl_children_strip.setContentsMargins(0, 5, 0, 0)
        ch_outer.addWidget(self.lbl_children_strip, 0, Qt.AlignmentFlag.AlignTop)
        self.children_chips_host = QWidget(self.children_banner)
        self.children_chips_host.setMinimumWidth(0)
        self.children_chips_host.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.children_layout = _ChipFlowLayout(self.children_chips_host)
        ch_outer.addWidget(self.children_chips_host, 1)
        self.children_banner.hide()
        root.addWidget(self.children_banner)

        # ---- 矩阵标题与工具条 ----
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.title = StrongBodyLabel("")
        bar.addWidget(self.title)
        self.btn_add_stage = PushButton(FluentIcon.ADD, "")
        self.btn_add_stage.clicked.connect(self._on_add_stage)
        self.btn_del_stage = PushButton(FluentIcon.REMOVE, "")
        self.btn_del_stage.clicked.connect(self._on_del_stage)
        bar.addWidget(self.btn_add_stage)
        bar.addWidget(self.btn_del_stage)
        self.lbl_table_tip = CaptionLabel("")
        self.lbl_table_tip.setMinimumWidth(0)
        self.lbl_table_tip.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.lbl_table_tip.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        bar.addWidget(self.lbl_table_tip, 1)
        root.addLayout(bar)

        self.hint = CaptionLabel("")
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint.setWordWrap(True)
        self.hint.setMinimumWidth(0)
        self.hint.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        root.addWidget(self.hint)

        self.table = TableWidget(self)
        self.table.setItemDelegate(
            _StageMatrixDelegate(
                self.table,
                self._is_title_row,
                self._is_passthrough_row,
            )
        )
        vh = _StageVerticalHeader(self._is_passthrough_row, self.table)
        vh.setHighlightSections(False)
        vh.setDefaultSectionSize(34)
        self.table.setVerticalHeader(vh)
        self.table.setColumnCount(0)
        self.table.setRowCount(0)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table.setBorderVisible(True)
        self.table.setShowGrid(True)
        setCustomStyleSheet(
            self.table,
            "QTableView { gridline-color: rgba(0, 0, 0, 15); border-radius: 8px; }",
            "QTableView { gridline-color: rgba(255, 255, 255, 21); border-radius: 8px; }",
        )
        self.table.setWordWrap(True)
        vh.setVisible(True)
        vh.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        vh.customContextMenuRequested.connect(self._on_row_header_context_menu)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        vh.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        hh.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        hh.customContextMenuRequested.connect(self._on_column_header_context_menu)
        hh.setSectionsMovable(True)
        hh.sectionMoved.connect(self._on_column_moved)
        vh.setSectionsMovable(True)
        vh.sectionMoved.connect(self._on_row_moved)
        self.table.setEditTriggers(TableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(TableWidget.SelectionMode.NoSelection)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.cellClicked.connect(self._on_cell_clicked)
        root.addWidget(self.table, 1)

        self._apply_banner_styles()

    def _on_theme_changed(self, _theme) -> None:
        self._apply_banner_styles()
        self._refresh()

    def _apply_banner_styles(self) -> None:
        dark = isDarkTheme()
        card_bg = "rgba(255, 255, 255, 0.05)" if dark else "rgba(0, 0, 0, 0.035)"
        card_bd = "rgba(255, 255, 255, 0.11)" if dark else "rgba(0, 0, 0, 0.10)"
        self.branch_card.setStyleSheet(
            f"QFrame#branchCard {{ background: {card_bg}; border: 1px solid {card_bd}; border-radius: 8px; }}"
        )
        warn_bg = "rgba(217, 119, 6, 0.16)" if dark else "rgba(217, 119, 6, 0.12)"
        warn_bd = "rgba(217, 119, 6, 0.40)" if dark else "rgba(217, 119, 6, 0.35)"
        self.empty_parent_banner.setStyleSheet(
            f"QFrame#emptyParentBanner {{ background: {warn_bg}; border: 1px solid {warn_bd}; border-radius: 6px; }}"
        )
        info_bg = "rgba(99, 102, 241, 0.13)" if dark else "rgba(99, 102, 241, 0.08)"
        info_bd = "rgba(99, 102, 241, 0.30)" if dark else "rgba(99, 102, 241, 0.25)"
        self.sibling_banner.setStyleSheet(
            f"QFrame#siblingBanner {{ background: {info_bg}; border: 1px solid {info_bd}; border-radius: 6px; }}"
        )
        self.children_banner.setStyleSheet(
            f"QFrame#childrenBanner {{ background: {info_bg}; border: 1px solid {info_bd}; border-radius: 6px; }}"
        )

    def retranslate_ui(self) -> None:
        self.title.setText(_("档位矩阵"))
        self.btn_add_stage.setText(_("添加档位"))
        self.btn_del_stage.setText(_("移除末档"))
        self.slot_label.setText(_("适用分表："))
        self.btn_add_mount.setText(_("扩展到其他上级档位"))
        self.lbl_slot_var.setText(_("本表变量："))
        self.edit_slot_var.setPlaceholderText(_("不含 $"))
        self.btn_remove_mount.setText(_("移除此分表"))
        self.btn_goto_parent_check.setText(_("前往父组勾选"))
        self.lbl_siblings.setText(_("同级并列子组："))
        self.lbl_children_strip.setText(_("↳ 已挂子组："))
        self.lbl_table_tip.setText(_("右键表头可重命名/建子组/复制档 · 拖拽可排序"))
        self.table.horizontalHeader().setToolTip(_("右键管理档位或新建子组，按住拖动可调整档位顺序"))
        self.table.verticalHeader().setToolTip(
            _("右键可管理部位或将自动常驻项纳入本表切换，拖动可同节内排序")
        )
        self._refresh()

    # ---- 拖入 ----
    def dragEnterEvent(self, ev: QDragEnterEvent) -> None:
        has_member = (
            ev.mimeData().hasFormat(DRAWCALL_MIME)
            or ev.mimeData().hasFormat(SIMPLE_SKIP_MIME)
            or ev.mimeData().hasFormat(BUNDLE_MIME)
        )
        if has_member and self._state.current_group() is not None:
            ev.acceptProposedAction()

    def dragMoveEvent(self, ev) -> None:
        if (
            ev.mimeData().hasFormat(DRAWCALL_MIME)
            or ev.mimeData().hasFormat(SIMPLE_SKIP_MIME)
            or ev.mimeData().hasFormat(BUNDLE_MIME)
        ):
            ev.acceptProposedAction()

    def dropEvent(self, ev: QDropEvent) -> None:
        group = self._state.current_group()
        doc = self._state.document()
        if group is None or doc is None:
            ev.ignore()
            return

        if ev.mimeData().hasFormat(BUNDLE_MIME):
            bundle_id = (
                ev.mimeData().data(BUNDLE_MIME).data().decode("utf-8", errors="ignore").strip()
            )
            if not bundle_id or self._state.bundle_by_id(bundle_id) is None:
                ev.ignore()
                return
            if self._state.add_member_to_current_group(BundleMember(bundle_id=bundle_id)):
                ev.acceptProposedAction()
            else:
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

    # ---- 分表条与快捷芯片清理 ----
    @staticmethod
    def _clear_dynamic_buttons(layout: FlowLayout, prop_name: str) -> None:
        found: list[QWidget] = []
        for i in range(layout.count()):
            item = layout.itemAt(i)
            w = item.widget() if item is not None else None
            if w is not None and w.property(prop_name) is not None:
                found.append(w)
        for w in found:
            layout.removeWidget(w)
            w.hide()
            w.deleteLater()

    def _slot_buttons(self) -> list[PushButton]:
        found = []
        for i in range(self.slot_bar.count()):
            item = self.slot_bar.itemAt(i)
            w = item.widget() if item is not None else None
            if (
                isinstance(w, PushButton)
                and w is not self.btn_add_mount
                and w.property("slot_index") is not None
            ):
                found.append(w)
        return found

    def _refresh_slot_bar(self) -> None:
        """重建子组分表条（根组完全隐藏）与常驻/同级/下级快捷条。"""
        for btn in self._slot_buttons():
            self._slot_btn_group.removeButton(btn)
            self.slot_bar.removeWidget(btn)
            btn.hide()
            btn.deleteLater()
        self.slot_bar.removeWidget(self.btn_add_mount)
        self._clear_dynamic_buttons(self.sibling_layout, "sibling_chip")
        self._clear_dynamic_buttons(self.children_layout, "child_chip")

        g = self._state.current_group()
        slot = self._state.current_slot()
        if g is None or slot is None:
            self.slot_bar.addWidget(self.btn_add_mount)
            self.branch_card.hide()
            self.empty_parent_banner.hide()
            self.sibling_banner.hide()
            self.children_banner.hide()
            return

        parent = self._state.parent_of(g)
        slot_idx = self._state.current_slot_index()

        # 1. 父组下级子组直达条（当前分表的任意档位挂有子组时显示）
        child_chips: list[tuple[str, Group, int]] = []
        for st_idx in range(len(slot.stages)):
            stage_lbl = self._state.stage_display_label(slot, st_idx)
            for child, c_slot_idx in self._state.children_on_stage(g, slot_idx, st_idx):
                child_chips.append((f"{stage_lbl} → {child.name} ({child.key})", child, c_slot_idx))
        if child_chips:
            for chip_text, child, c_slot_idx in child_chips:
                btn = PushButton(chip_text, self.children_chips_host)
                btn.setProperty("child_chip", True)
                btn.setToolTip(_("点击直接跳转到子组「{name}」的对应分表").format(name=child.name))
                btn.clicked.connect(
                    lambda _c=False, cg=child, cs=c_slot_idx: self._state.set_current_group_ref(cg, cs)
                )
                self.children_layout.addWidget(btn)
            self.children_chips_host.updateGeometry()
            self.children_banner.show()
        else:
            self.children_banner.hide()

        # 2. 根组：彻底隐藏子组分表条与子组提示条
        if parent is None:
            self.slot_bar.addWidget(self.btn_add_mount)
            self.branch_card.hide()
            self.empty_parent_banner.hide()
            self.sibling_banner.hide()
            return

        parent_group, _child_idx = parent
        self.branch_card.show()
        crumb_text = _("路径：{path}").format(path=self._state.slot_breadcrumb(g, slot_idx))
        self.lbl_breadcrumb.setText(crumb_text)
        self.lbl_breadcrumb.setToolTip(crumb_text)
        back_text = _("返回父组「{name}」").format(name=parent_group.name)
        self.btn_back_parent.setText(back_text)
        self.btn_back_parent.setToolTip(back_text)

        for idx, own_slot in enumerate(g.slots):
            mount_lbl = self._state.slot_mount_short_label(g, idx)
            btn_text = _("当 {mount}（{n}档）").format(mount=mount_lbl, n=len(own_slot.stages))
            btn = TogglePushButton(btn_text, self.slot_chips_host)
            btn.setProperty("slot_index", idx)
            btn.setToolTip(btn_text)
            self._slot_btn_group.addButton(btn, idx)
            btn.setChecked(idx == slot_idx)
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda pos, b=btn, i=idx: self._on_slot_tab_menu(b, i, pos)
            )
            btn.clicked.connect(
                lambda _c=False, b=btn, i=idx: self._on_slot_button_clicked(b, i)
            )
            self.slot_bar.addWidget(btn)

        self.slot_bar.addWidget(self.btn_add_mount)
        self.slot_chips_host.updateGeometry()

        avail_targets = self._state.available_mount_targets_for_child(g)
        self.btn_add_mount.setVisible(True)
        self.btn_add_mount.setEnabled(bool(avail_targets))
        self.btn_add_mount.setToolTip(
            _("让「{name}」使用同一按键覆盖上级组的其他档位").format(name=g.name)
            if avail_targets
            else _("上级组已无其他含未使用部位的档位可供扩展")
        )

        # 本表变量与实时生效条件
        self._suspend_var_edit = True
        try:
            self.edit_slot_var.setText(slot.var.lstrip("$"))
        finally:
            self._suspend_var_edit = False
        cond_expr = self._state.slot_condition_expr(g, slot_idx)
        self.lbl_condition.setText(_("生效条件：{cond}").format(cond=cond_expr))
        self.lbl_condition.setToolTip(
            _("仅当满足 {cond} 时，按 {key} 才会切换本表变量 {var}").format(
                cond=cond_expr,
                key=g.key or _("(未设按键)"),
                var=slot.var or _("(未设变量)"),
            )
        )
        can_remove_slot = len(g.slots) > 1
        self.btn_remove_mount.setVisible(can_remove_slot)
        self.btn_remove_mount.setEnabled(can_remove_slot)

        # 父档空候选池警示条
        candidates = self._state.candidate_members()
        mount_lbl = self._state.slot_mount_short_label(g, slot_idx)
        if not candidates:
            self.lbl_empty_parent.setText(
                _("上级档位「{parent} › {mount}」目前未勾选任何部位，左栏暂无可选部位。").format(
                    parent=parent_group.name,
                    mount=mount_lbl,
                )
            )
            self.empty_parent_banner.show()
        else:
            self.empty_parent_banner.hide()

        # 同级并列子组条
        siblings = self._state.sibling_subgroups_for_slot(g, slot_idx)
        if siblings:
            for sib_group, sib_slot_idx, m_count in siblings:
                btn = PushButton(
                    _("{name} ({key} · 占 {n} 部位)").format(
                        name=sib_group.name,
                        key=sib_group.key,
                        n=m_count,
                    ),
                    self.sibling_chips_host,
                )
                btn.setProperty("sibling_chip", True)
                btn.setToolTip(_("点击切换到同级并列子组「{name}」").format(name=sib_group.name))
                btn.clicked.connect(
                    lambda _c=False, sg=sib_group, ss=sib_slot_idx: self._state.set_current_group_ref(sg, ss)
                )
                self.sibling_layout.addWidget(btn)
            self.sibling_chips_host.updateGeometry()
            self.sibling_banner.show()
        else:
            self.sibling_banner.hide()

    def _on_slot_button_clicked(self, btn: TogglePushButton, slot_idx: int) -> None:
        if not btn.isChecked():
            btn.setChecked(True)
        self._state.set_current_slot(slot_idx)

    def _on_slot_tab_menu(self, btn: PushButton, slot_idx: int, pos: QPoint) -> None:
        g = self._state.current_group()
        if g is None or len(g.slots) <= 1:
            return
        menu = RoundMenu(parent=btn)
        act_remove = Action(FluentIcon.DELETE, _("移除此分表"))
        act_remove.triggered.connect(lambda: self._remove_slot_with_confirm(slot_idx))
        menu.addAction(act_remove)
        menu.exec(btn.mapToGlobal(pos), ani=True)

    def _on_back_to_parent(self) -> None:
        g = self._state.current_group()
        slot = self._state.current_slot()
        if g is None or slot is None:
            return
        parent = self._state.parent_of(g)
        if parent is None:
            return
        parent_group, _child_idx = parent
        self._state.set_current_group_ref(parent_group, slot.parent_slot)

    def _on_slot_var_done(self) -> None:
        if self._suspend_var_edit:
            return
        slot = self._state.current_slot()
        if slot is None:
            return
        raw = self.edit_slot_var.text().strip()
        if not raw:
            self._suspend_var_edit = True
            self.edit_slot_var.setText(slot.var.lstrip("$"))
            self._suspend_var_edit = False
            return
        new = "$" + raw.lstrip("$")
        if new == slot.var:
            return
        slot.var = new
        self._state.notify_group_mutated()

    def _on_remove_current_mount(self) -> None:
        self._remove_slot_with_confirm(self._state.current_slot_index())

    def _remove_slot_with_confirm(self, slot_idx: int) -> None:
        g = self._state.current_group()
        if g is None or not (0 <= slot_idx < len(g.slots)):
            return
        mount_lbl = self._state.slot_mount_short_label(g, slot_idx)
        mb = MessageBox(
            _("确认移除此分表"),
            _("将移除「{name}」在「{mount}」下的分表配置（含其档位勾选）。\n不会影响「{name}」在其他上级档位下的分表。").format(
                name=g.name,
                mount=mount_lbl,
            ),
            self.window(),
        )
        mb.yesButton.setText(_("移除"))
        mb.cancelButton.setText(_("取消"))
        if not mb.exec():
            return
        ok, msg = self._state.remove_slot_with_rules(slot_idx)
        if not ok and msg:
            _lazy_info_bar().warning(
                title=_("无法移除此分表"),
                content=msg,
                parent=self.window(),
                duration=4000,
            )

    def _on_add_mount(self) -> None:
        g = self._state.current_group()
        if g is None:
            return
        parent = self._state.parent_of(g)
        if parent is None:
            return
        parent_group, _child_index = parent
        targets = self._state.available_mount_targets_for_child(g)
        if not targets:
            _lazy_info_bar().warning(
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
        self._state.add_slot_to_group(g, p_slot_idx, p_stage_idx)

    # ---- 增删档位 / 删成员 ----
    def _on_add_stage(self) -> None:
        self._state.add_stage_to_current_slot()

    def _on_del_stage(self) -> None:
        slot = self._state.current_slot()
        if slot is None or not slot.stages:
            return
        self._delete_stage_with_confirm(len(slot.stages) - 1)

    def _on_cell_toggled(self, member_idx: int, stage_idx: int, checked: bool) -> None:
        slot = self._state.current_slot()
        if slot is None or stage_idx >= len(slot.stages):
            return
        stage = slot.stages[stage_idx]
        if checked and member_idx not in stage:
            stage.append(member_idx)
        elif not checked and member_idx in stage:
            stage.remove(member_idx)
        self._state.notify_group_mutated()

    def _is_title_row(self, row: int) -> bool:
        return 0 <= row < len(self._rows) and self._rows[row].kind == "title"

    def _is_passthrough_row(self, row: int) -> bool:
        return 0 <= row < len(self._rows) and self._rows[row].kind == "passthrough"

    def is_passthrough_row(self, row: int) -> bool:
        return self._is_passthrough_row(row)

    def row_member(self, row: int) -> SwitchMember | None:
        if 0 <= row < len(self._rows):
            return self._rows[row].member
        return None

    def _root_group_of(self, g: Group | None) -> Group | None:
        if g is None:
            return None
        path = self._state.find_group_path(self._state.groups(), g)
        return path[0] if path else g

    def _promote_passthrough_member(self, member: SwitchMember) -> bool:
        """将父档自动常驻部位纳入当前子表切换成员列表（原地转为可编辑行）。"""
        return self._state.add_member_to_current_group(member)

    def _on_cell_clicked(self, row: int, _col: int) -> None:
        if not (0 <= row < len(self._rows)) or self._rows[row].kind != "member":
            self._current_member = -1
            return
        self._current_member = self._rows[row].member_idx

    def _on_row_header_context_menu(self, pos: QPoint) -> None:
        vh = self.table.verticalHeader()
        row = vh.logicalIndexAt(pos)
        if not (0 <= row < len(self._rows)):
            return
        row_info = self._rows[row]
        if row_info.kind == "title":
            return

        g = self._state.current_group()
        slot = self._state.current_slot()
        if g is None or slot is None:
            return

        if row_info.kind == "passthrough" and row_info.member is not None:
            self._current_member = -1
            member = row_info.member
            menu = RoundMenu(parent=self.table)

            can_promote = self._state.member_allowed_in_chain(member, g, slot)
            act_promote = Action(FluentIcon.ADD, _("纳入本表切换"))
            act_promote.setEnabled(can_promote)
            if not can_promote:
                blocker = self._state.member_cross_chain_owner(member)
                if blocker is not None:
                    act_promote.setToolTip(
                        _("已被同级或跨链分组「{name}」占用，无法纳入本表").format(
                            name=blocker.name
                        )
                    )
            act_promote.triggered.connect(
                lambda _c=False, m=member: self._promote_passthrough_member(m)
            )
            menu.addAction(act_promote)

            act_parent = Action(FluentIcon.RETURN, _("跳转到父组"))
            act_parent.triggered.connect(self._on_back_to_parent)
            menu.addAction(act_parent)

            menu.addSeparator()
            for icon, text in (
                (FluentIcon.CHECKBOX, _("全选此部位")),
                (FluentIcon.REMOVE, _("清空此部位")),
                (FluentIcon.UP, _("上移")),
                (FluentIcon.DOWN, _("下移")),
                (FluentIcon.DELETE, _("从本表移除")),
            ):
                act = Action(icon, text)
                act.setEnabled(False)
                menu.addAction(act)

            menu.exec(vh.mapToGlobal(pos), ani=True)
            return

        m_idx = row_info.member_idx
        if m_idx < 0 or m_idx >= len(slot.members):
            return
        self._current_member = m_idx

        menu = RoundMenu(parent=self.table)
        act_all = Action(FluentIcon.CHECKBOX, _("全选此部位"))
        act_all.setEnabled(bool(slot.stages))
        act_all.triggered.connect(lambda: self._state.set_member_all_stages(m_idx, True))
        act_none = Action(FluentIcon.REMOVE, _("清空此部位"))
        act_none.setEnabled(bool(slot.stages))
        act_none.triggered.connect(lambda: self._state.set_member_all_stages(m_idx, False))
        menu.addAction(act_all)
        menu.addAction(act_none)
        menu.addSeparator()

        act_up = Action(FluentIcon.UP, _("上移"))
        act_up.triggered.connect(lambda: self._move_member(slot, m_idx, -1))
        act_up.setEnabled(self._can_move(slot, m_idx, -1))
        act_down = Action(FluentIcon.DOWN, _("下移"))
        act_down.triggered.connect(lambda: self._move_member(slot, m_idx, +1))
        act_down.setEnabled(self._can_move(slot, m_idx, +1))
        act_del = Action(FluentIcon.DELETE, _("从本表移除"))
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
        if isinstance(m, BundleMember):
            bundle = self._state.bundle_by_id(m.bundle_id)
            label = (
                _("[打包] {name}（{n}）").format(name=bundle.name, n=len(bundle.members))
                if bundle is not None
                else m.bundle_id
            )
        elif isinstance(m, SimpleSkipMember):
            label = _("{name} · {hash}").format(name=m.name, hash=m.hash)
        else:
            label = m.label or _("<未命名>")
        mb = MessageBox(
            _("确认移除部位"),
            _("将从当前切换表移除：{label}\n（不影响左栏来源或原 ini 内容；若子组引用了此部位也会同步移除）").format(
                label=label,
            ),
            self.window(),
        )
        mb.yesButton.setText(_("移除"))
        mb.cancelButton.setText(_("取消"))
        if not mb.exec():
            return
        ok, extra = self._state.delete_member_from_current_slot(m_idx)
        if ok and extra:
            _lazy_info_bar().info(
                title=_("已移除"),
                content=extra,
                parent=self.window(),
                duration=4000,
            )

    # ---- 列头菜单与重排 ----
    def _on_column_header_context_menu(self, pos: QPoint) -> None:
        hh = self.table.horizontalHeader()
        col = hh.logicalIndexAt(pos)
        g = self._state.current_group()
        slot = self._state.current_slot()
        if g is None or slot is None or not (0 <= col < len(slot.stages)):
            return
        slot_idx = self._state.current_slot_index()

        menu = RoundMenu(parent=self.table)
        if not g.enable_switch:
            act_check_all = Action(FluentIcon.CHECKBOX, _("全部勾选显示"))
            act_check_all.setEnabled(bool(slot.members))
            act_check_all.triggered.connect(lambda: self._state.set_stage_all_checked(col, True))
            act_clear_all = Action(FluentIcon.REMOVE, _("全部取消勾选"))
            act_clear_all.setEnabled(bool(slot.stages[col]))
            act_clear_all.triggered.connect(lambda: self._state.set_stage_all_checked(col, False))
            menu.addAction(act_check_all)
            menu.addAction(act_clear_all)
            menu.exec(hh.mapToGlobal(pos), ani=True)
            return

        act_rename = Action(FluentIcon.EDIT, _("重命名档位…"))
        act_rename.triggered.connect(lambda: self._rename_stage_dialog(col))
        menu.addAction(act_rename)

        avail_child_stages = self._state.available_child_stages(g, slot_idx)
        act_new_child = Action(FluentIcon.ADD_TO, _("在此档位下新建子组…"))
        act_new_child.setEnabled(col in avail_child_stages)
        act_new_child.triggered.connect(lambda: self._create_child_on_stage(g, slot_idx, col))
        menu.addAction(act_new_child)

        mounted = self._state.children_on_stage(g, slot_idx, col)
        if mounted:
            sub = RoundMenu(_("跳转到子组"), parent=menu)
            for child, c_slot_idx in mounted:
                act_jump = Action(f"{child.name} ({child.key})")
                act_jump.triggered.connect(
                    lambda _c=False, cg=child, cs=c_slot_idx: self._state.set_current_group_ref(cg, cs)
                )
                sub.addAction(act_jump)
            menu.addMenu(sub)

        menu.addSeparator()
        act_dup = Action(FluentIcon.COPY, _("复制此档位"))
        act_dup.triggered.connect(lambda: self._state.duplicate_stage(col))
        act_check_all = Action(FluentIcon.CHECKBOX, _("全选本档"))
        act_check_all.setEnabled(bool(slot.members))
        act_check_all.triggered.connect(lambda: self._state.set_stage_all_checked(col, True))
        act_clear_all = Action(FluentIcon.REMOVE, _("清空本档"))
        act_clear_all.setEnabled(bool(slot.stages[col]))
        act_clear_all.triggered.connect(lambda: self._state.set_stage_all_checked(col, False))
        menu.addAction(act_dup)
        menu.addAction(act_check_all)
        menu.addAction(act_clear_all)

        menu.addSeparator()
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

    def _rename_stage_dialog(self, stage_idx: int) -> None:
        slot = self._state.current_slot()
        if slot is None or not (0 <= stage_idx < len(slot.stages)):
            return
        dlg = _RenameStageDialog(
            self.window(),
            stage_idx,
            slot.stage_short_name(stage_idx),
        )
        if dlg.exec():
            self._state.rename_stage(stage_idx, dlg.value())

    def _create_child_on_stage(self, parent: Group, parent_slot_idx: int, stage_idx: int) -> None:
        child = self._state.add_child_group(parent, parent_slot_idx, stage_idx)
        if child is None:
            _lazy_info_bar().warning(
                title=_("无法新建子组"),
                content=_("该档位没有尚未被其他子组占用的部位。"),
                parent=self.window(),
                duration=4000,
            )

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
        stage_lbl = self._state.stage_display_label(slot, stage_idx)
        mounted = (
            g is not None
            and bool(self._state._children_mounted_on(g, self._state.current_slot_index(), stage_idx))
        )
        has_checks = bool(slot.stages[stage_idx])
        if mounted:
            mb = MessageBox(
                _("确认删除档位"),
                _(
                    "档位「{label}」下挂有子组。\n"
                    "若子组还有其他分表，将解除此分表并丢弃其勾选配置；"
                    "若这是子组最后一个分表，将被禁止。"
                ).format(label=stage_lbl),
                self.window(),
            )
            mb.yesButton.setText(_("删除"))
            mb.cancelButton.setText(_("取消"))
            if not mb.exec():
                return
        elif has_checks:
            mb = MessageBox(
                _("确认删除档位"),
                _("将删除档位「{label}」及其已勾选的 {n} 项部位配置。").format(
                    label=stage_lbl,
                    n=len(slot.stages[stage_idx]),
                ),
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
        elif msg:
            _lazy_info_bar().info(
                title=_("档位已删除"),
                content=msg,
                parent=self.window(),
                duration=3500,
            )

    def _on_column_moved(self, _logical: int, old_visual: int, new_visual: int) -> None:
        g = self._state.current_group()
        slot = self._state.current_slot()
        if g is None or not g.enable_switch or slot is None or old_visual == new_visual:
            return
        if not (0 <= old_visual < len(slot.stages) and 0 <= new_visual < len(slot.stages)):
            return
        self._state.move_stage_in_current_slot(old_visual, new_visual - old_visual)

    def _on_row_moved(self, _logical: int, old_visual: int, new_visual: int) -> None:
        slot = self._state.current_slot()
        if slot is None or old_visual == new_visual:
            return
        if not (
            0 <= old_visual < len(self._rows)
            and 0 <= new_visual < len(self._rows)
        ):
            self._refresh()
            return
        r_old = self._rows[old_visual]
        r_new = self._rows[new_visual]
        if r_old.kind != "member" or r_new.kind != "member":
            self._refresh()
            return
        m_old = r_old.member_idx
        m_new = r_new.member_idx
        if _member_bucket(slot.members[m_old]) != _member_bucket(slot.members[m_new]):
            self._refresh()
            return
        self._state.switch_member_in_current_slot(m_old, m_new)

    def _show_empty_table(self, headers: list[str]) -> None:
        self.table.setVisible(True)
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.table.clearSpans()
        self.table.setColumnCount(max(1, len(headers)))
        self.table.setHorizontalHeaderLabels(headers or [_("(无档位)")])
        for c in range(self.table.columnCount()):
            self.table.setColumnWidth(c, 76)
        self.table.blockSignals(False)
        self._rows = []
        self._row_to_member = []
        self._row_to_section = []

    def _build_display_buckets(
        self,
        g: Group,
        slot: StageSlot,
        slot_idx: int,
    ) -> tuple[dict[tuple[str, str], list[_MatrixRow]], list[SwitchMember]]:
        """构建展示分组：子组将父档自动常驻成员按父表顺序交错嵌入，保证父↔子切组位置连续。"""
        parent = self._state.parent_of(g)
        if parent is None:
            buckets: dict[tuple[str, str], list[_MatrixRow]] = {}
            for mi, m in enumerate(slot.members):
                b = _member_bucket(m)
                buckets.setdefault(b, []).append(
                    _MatrixRow(kind="member", section=b[1], member_idx=mi, member=m)
                )
            return buckets, []

        parent_group, _child_idx = parent
        parent_slot = (
            parent_group.slots[slot.parent_slot]
            if 0 <= slot.parent_slot < len(parent_group.slots)
            else None
        )

        # 去重：成员一旦进入 slot.members（即便尚未勾选档位），立刻以可编辑行展示，不重复显示常驻行
        own_ids = {member_identity(m) for m in slot.members}
        seen_pt: set[tuple[str, ...]] = set()
        passthrough_members: list[SwitchMember] = []
        for pm in self._state.passthrough_members_for_slot(g, slot_idx):
            mid = member_identity(pm)
            if mid in own_ids or mid in seen_pt:
                continue
            seen_pt.add(mid)
            passthrough_members.append(pm)

        # 父表规范顺序（Section 顺序 + 节内成员顺序），回退到源文档 Section 顺序
        parent_member_rank: dict[tuple[str, ...], int] = {}
        parent_bucket_rank: dict[tuple[str, str], int] = {}
        if parent_slot is not None:
            for idx, pm in enumerate(parent_slot.members):
                mid = member_identity(pm)
                if mid not in parent_member_rank:
                    parent_member_rank[mid] = idx
                pb = _member_bucket(pm)
                if pb not in parent_bucket_rank:
                    parent_bucket_rank[pb] = len(parent_bucket_rank)

        doc = self._state.document()
        doc_sec_order = (
            {name: idx for idx, name in enumerate(doc.sections.keys())}
            if doc is not None
            else {}
        )

        def fallback_bucket_rank(bucket: tuple[str, str]) -> int:
            if bucket[0] == "bundle":
                return -1
            if bucket[0] == "simple_skip":
                return 10**5
            return doc_sec_order.get(bucket[1], 10**4)

        editable_by_bucket: dict[tuple[str, str], list[tuple[int, SwitchMember]]] = {}
        slot_bucket_seen: dict[tuple[str, str], int] = {}
        for mi, m in enumerate(slot.members):
            b = _member_bucket(m)
            if b not in slot_bucket_seen:
                slot_bucket_seen[b] = len(slot_bucket_seen)
            editable_by_bucket.setdefault(b, []).append((mi, m))

        pt_by_bucket: dict[tuple[str, str], list[SwitchMember]] = {}
        for pm in passthrough_members:
            b = _member_bucket(pm)
            pt_by_bucket.setdefault(b, []).append(pm)

        all_bucket_keys = list(dict.fromkeys([*editable_by_bucket.keys(), *pt_by_bucket.keys()]))
        all_bucket_keys.sort(
            key=lambda b: (
                parent_bucket_rank.get(b, 10**6 + fallback_bucket_rank(b)),
                slot_bucket_seen.get(b, 10**6),
            )
        )

        ordered_buckets: dict[tuple[str, str], list[_MatrixRow]] = {}
        for b in all_bucket_keys:
            editable = editable_by_bucket.get(b, [])
            pts = pt_by_bucket.get(b, [])
            if not pts:
                ordered_buckets[b] = [
                    _MatrixRow(kind="member", section=b[1], member_idx=mi, member=m)
                    for mi, m in editable
                ]
                continue
            if not editable:
                pts_sorted = sorted(
                    enumerate(pts),
                    key=lambda item: parent_member_rank.get(
                        member_identity(item[1]), 10**6 + item[0]
                    ),
                )
                ordered_buckets[b] = [
                    _MatrixRow(kind="passthrough", section=b[1], member_idx=-1, member=pm)
                    for _i, pm in pts_sorted
                ]
                continue

            # 交错合并：常驻项钉死在父表原相对位次，同时保留子表内手动上移/下移后的相对顺序
            slots_plan: list[tuple[int, int, str, SwitchMember | None]] = []
            for pos_i, (mi, m) in enumerate(editable):
                slots_plan.append(
                    (
                        parent_member_rank.get(member_identity(m), 10**6 + pos_i),
                        0,
                        "member",
                        None,
                    )
                )
            for pos_i, pm in enumerate(pts):
                slots_plan.append(
                    (
                        parent_member_rank.get(
                            member_identity(pm), 10**6 + len(editable) + pos_i
                        ),
                        1,
                        "passthrough",
                        pm,
                    )
                )
            slots_plan.sort(key=lambda item: (item[0], item[1]))
            ed_iter = iter(editable)
            rows_in_bucket: list[_MatrixRow] = []
            for _rank, _tie, kind, pm in slots_plan:
                if kind == "passthrough" and pm is not None:
                    rows_in_bucket.append(
                        _MatrixRow(kind="passthrough", section=b[1], member_idx=-1, member=pm)
                    )
                else:
                    mi, m = next(ed_iter)
                    rows_in_bucket.append(
                        _MatrixRow(kind="member", section=b[1], member_idx=mi, member=m)
                    )
            ordered_buckets[b] = rows_in_bucket

        return ordered_buckets, passthrough_members

    def _build_passthrough_cell_widget(
        self,
        parent_name: str,
        mount_lbl: str,
    ) -> QWidget:
        """构建自动常驻锁定行单元格：置灰禁用已勾选复选框 + 柔和灰色「常驻」徽章。"""
        holder = QWidget()
        layout = QHBoxLayout(holder)
        layout.setContentsMargins(6, 0, 6, 0)
        layout.setSpacing(4)

        cb = CheckBox()
        cb.setChecked(True)
        cb.setEnabled(False)
        cb.setFixedSize(22, 22)

        dark = isDarkTheme()
        badge = QLabel(_("常驻"))
        badge.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        fg = "#8C8C8C" if dark else "#757575"
        bg = "rgba(255, 255, 255, 0.08)" if dark else "rgba(0, 0, 0, 0.07)"
        badge.setStyleSheet(
            f"QLabel {{ color: {fg}; background: {bg}; border-radius: 4px; "
            "padding: 1px 4px; font-size: 11px; }"
        )

        tip = _(
            "来自「{parent} › {mount}」的自动常驻部位：在本表全部档位自动一起显示，无需重复拖入。\n"
            "若要在本表各档位单独控制，请右键行头选择「纳入本表切换」或从左栏拖入。"
        ).format(parent=parent_name, mount=mount_lbl)
        holder.setToolTip(tip)
        cb.setToolTip(tip)
        badge.setToolTip(tip)

        layout.addWidget(cb)
        layout.addWidget(badge)
        layout.addStretch(1)
        return holder

    def _build_cell_widget(
        self,
        member_idx: int,
        stage_idx: int,
        checked: bool,
        *,
        has_mounted_children: bool,
        controlling_child: Group | None,
        always_skip_badge: bool = False,
    ) -> QWidget:
        """构建单元格复选框；在挂有子组的父档列中标注「常驻」或「→子组」，或在无切换组中标注「始终跳过」。"""
        holder = QWidget()
        layout = QHBoxLayout(holder)
        layout.setContentsMargins(6, 0, 6, 0)
        layout.setSpacing(4)

        cb = CheckBox()
        cb.setChecked(checked)
        cb.setFixedSize(22, 22)
        cb.toggled.connect(
            lambda state, rr=member_idx, cc=stage_idx: self._on_cell_toggled(rr, cc, state)
        )

        if always_skip_badge and not checked:
            dark = isDarkTheme()
            layout.addWidget(cb)
            badge = QLabel(_("始终跳过"))
            badge.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            fg = "#FDBA74" if dark else "#C2410C"
            bg = "rgba(249, 115, 22, 0.22)" if dark else "rgba(249, 115, 22, 0.14)"
            badge.setStyleSheet(
                f"QLabel {{ color: {fg}; background: {bg}; border-radius: 4px; "
                "padding: 1px 4px; font-size: 11px; }"
            )
            tip = _("未勾选的简单跳过 IB 将无条件输出 handling = skip（始终跳过）；勾选后恢复显示。")
            holder.setToolTip(tip)
            cb.setToolTip(tip)
            badge.setToolTip(tip)
            layout.addWidget(badge)
            layout.addStretch(1)
            return holder

        if not has_mounted_children or not checked:
            layout.addStretch(1)
            layout.addWidget(cb)
            layout.addStretch(1)
            return holder

        dark = isDarkTheme()
        layout.addWidget(cb)
        badge = QLabel()
        badge.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        if controlling_child is not None:
            short_name = controlling_child.name
            if len(short_name) > 5:
                short_name = short_name[:4] + "…"
            badge.setText(f"→{short_name}")
            fg = "#A5B4FC" if dark else "#4338CA"
            bg = "rgba(99, 102, 241, 0.22)" if dark else "rgba(99, 102, 241, 0.13)"
            badge.setStyleSheet(
                f"QLabel {{ color: {fg}; background: {bg}; border-radius: 4px; "
                "padding: 1px 4px; font-size: 11px; }"
            )
            tip = _(
                "已交由子组「{child}」控制：本勾选仅作为候选来源，实际由子组档位决定显示，不会在父档重复输出。"
            ).format(child=controlling_child.name)
            holder.setToolTip(tip)
            cb.setToolTip(tip)
            badge.setToolTip(tip)
        else:
            badge.setText(_("常驻"))
            fg = "#86EFAC" if dark else "#15803D"
            bg = "rgba(34, 197, 94, 0.20)" if dark else "rgba(34, 197, 94, 0.13)"
            badge.setStyleSheet(
                f"QLabel {{ color: {fg}; background: {bg}; border-radius: 4px; "
                "padding: 1px 4px; font-size: 11px; }"
            )
            tip = _("本档常驻：未被子组接管，切到此父档时自动直接输出一次。")
            holder.setToolTip(tip)
            cb.setToolTip(tip)
            badge.setToolTip(tip)

        layout.addWidget(badge)
        layout.addStretch(1)
        return holder

    # ---- 渲染 ----
    def _refresh(self) -> None:
        self._refresh_slot_bar()
        g = self._state.current_group()
        slot = self._state.current_slot()
        if g is None or slot is None:
            self.hint.setVisible(True)
            self.hint.setText(_("从中栏选择一个切换组，或点击「新建分组」开始配置。"))
            self._show_empty_table([_("(无档位)")])
            self.btn_add_stage.setEnabled(False)
            self.btn_del_stage.setEnabled(False)
            self._last_root_group = None
            self._last_group_ref = None
            self._last_slot_idx = -1
            return

        self.btn_add_stage.setVisible(g.enable_switch)
        self.btn_del_stage.setVisible(g.enable_switch)
        self.btn_add_stage.setEnabled(g.enable_switch)
        self.btn_del_stage.setEnabled(g.enable_switch and bool(slot.stages))

        slot_idx = self._state.current_slot_index()
        cur_root = self._root_group_of(g)
        same_family = cur_root is not None and cur_root is self._last_root_group
        same_slot = g is self._last_group_ref and slot_idx == self._last_slot_idx

        # 刷新前记录可见行滚动锚点（同根组树内切组时保持常驻项与共享项的视觉接续）
        prev_scroll = self.table.verticalScrollBar().value()
        visible_member_anchors: list[tuple[tuple[str, ...], int]] = []
        anchor_section: str | None = None
        anchor_section_y = 0
        if same_family and self._rows and prev_scroll > 0:
            top_row = self.table.rowAt(2)
            if top_row < 0:
                top_row = 0
            vp_h = max(1, self.table.viewport().height())
            for r in range(top_row, len(self._rows)):
                ry = self.table.rowViewportPosition(r)
                if ry > vp_h:
                    break
                info = self._rows[r]
                if anchor_section is None:
                    anchor_section = info.section
                    anchor_section_y = ry
                if info.member is not None:
                    visible_member_anchors.append((member_identity(info.member), ry))

        buckets, passthrough_members = self._build_display_buckets(g, slot, slot_idx)
        parent = self._state.parent_of(g)
        is_child = parent is not None
        parent_name = parent[0].name if parent is not None else ""
        mount_lbl = self._state.slot_mount_short_label(g, slot_idx) if is_child else ""

        if not slot.members and not passthrough_members:
            self.hint.setVisible(True)
            if not g.enable_switch:
                if g.is_default_fixed:
                    self.hint.setText(
                        _("把左栏的部位拖到这里（或双击左栏部位）加入常显；普通部位默认勾选（常显），简单跳过 IB 默认不勾选（始终跳过）。")
                    )
                elif g.enable_condition:
                    self.hint.setText(
                        _("把左栏的部位拖到这里（或双击左栏部位）加入当前联动组；勾选的部位将在生效前提满足时显示。")
                    )
                else:
                    self.hint.setText(
                        _("把左栏的部位拖到这里（或双击左栏部位）加入当前固定组；勾选即显示，未勾选的简单跳过 IB 将始终跳过。")
                    )
                self._show_empty_table([_("显示")])
            elif is_child:
                self.hint.setText(
                    _(
                        "从左栏拖入（或双击）需要按 {key} 切换的部位；"
                        "未拖入的「{parent} › {mount}」部位会自动常驻显示，无需重复加入。"
                    ).format(
                        key=g.key or _("按键"),
                        parent=parent_name,
                        mount=mount_lbl,
                    )
                )
                headers = [
                    self._state.stage_display_label(slot, i)
                    for i in range(len(slot.stages))
                ]
                self._show_empty_table(headers or [_("(无档位)")])
            else:
                self.hint.setText(_("把左栏的部位拖到这里（或双击左栏部位）加入当前切换组。"))
                headers = [
                    self._state.stage_display_label(slot, i)
                    for i in range(len(slot.stages))
                ]
                self._show_empty_table(headers or [_("(无档位)")])
            self._last_root_group = cur_root
            self._last_group_ref = g
            self._last_slot_idx = slot_idx
            return

        if not slot.members and passthrough_members:
            self.hint.setVisible(True)
            self.hint.setText(
                _("下方灰色项为父档自动常驻；从左侧拖入或双击部位（或右键行头「纳入本表切换」）即可纳入本表切换。")
            )
        else:
            self.hint.setVisible(False)
        self.table.setVisible(True)

        has_passthrough = bool(passthrough_members)
        total_rows = sum(1 + len(v) for v in buckets.values())
        col_count = max(1, len(slot.stages))

        # 预计算每列挂有的子组，避免单元格循环中重复遍历
        col_children: list[list[tuple[Group, int]]] = [
            self._state.children_on_stage(g, slot_idx, c)
            for c in range(len(slot.stages))
        ]

        self.table.blockSignals(True)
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

        self.table.setRowCount(0)
        self.table.clearSpans()
        self.table.setColumnCount(col_count)
        self.table.setRowCount(total_rows)

        if not g.enable_switch:
            count = len(slot.stages[0]) if slot.stages else 0
            text = _("显示 ({n})").format(n=count) if slot.members else _("显示")
            self.table.setColumnWidth(0, 128)
            h_item = QTableWidgetItem(text)
            h_item.setToolTip(
                _("单列显示模式：勾选 = 显示；未勾选的普通部位隐藏，未勾选的简单跳过 IB 输出无条件 handling = skip（始终跳过）。")
            )
            self.table.setHorizontalHeaderItem(0, h_item)
        elif slot.stages:
            for c in range(len(slot.stages)):
                stage_lbl = self._state.stage_display_label(slot, c)
                count = len(slot.stages[c])
                mounted = col_children[c]
                if mounted:
                    text = f"{stage_lbl} ({count}) ↳{len(mounted)}"
                    width = max(116, len(text) * 9 + 18)
                elif count == 0:
                    text = _("{label} (空)").format(label=stage_lbl)
                    width = max(106 if has_passthrough else 84, len(text) * 9 + 14)
                else:
                    text = f"{stage_lbl} ({count})"
                    width = max(106 if has_passthrough else 78, len(text) * 9 + 14)
                self.table.setColumnWidth(c, min(width, 165))
                h_item = QTableWidgetItem(text)
                tip_lines = [
                    f"{stage_lbl} · {self._state.stage_summary_text(slot, c)}",
                ]
                if count == 0:
                    tip_lines.append(_("当前档位为空：切到此档时会隐藏本表全部部位。"))
                if has_passthrough:
                    tip_lines.append(
                        _("另含 {n} 项来自父档的自动常驻部位（灰色锁定行）。").format(
                            n=len(passthrough_members)
                        )
                    )
                if mounted:
                    tip_lines.append(
                        _("已挂子组：{names}").format(
                            names="、".join(ch.name for ch, _cs in mounted)
                        )
                    )
                tip_lines.append(_("右键可重命名、建子组、复制或删除此档"))
                h_item.setToolTip("\n".join(tip_lines))
                self.table.setHorizontalHeaderItem(c, h_item)
        else:
            self.table.setColumnWidth(0, 106 if has_passthrough else 80)
            self.table.setHorizontalHeaderLabels([_("(无档位)")])

        self._rows = []
        self._row_to_member = []
        self._row_to_section = []
        vh_items: list[tuple[str, str, bool]] = []
        dark = isDarkTheme()

        row = 0
        for (bucket_kind, section), bucket_rows in buckets.items():
            if bucket_kind == "bundle":
                short = _("打包部件")
                full_tip = _("打包部件（每个打包件占一行，写回时自动拆回各自原 Section）")
            elif bucket_kind == "simple_skip":
                short = _("简单跳过 IB")
                full_tip = _("简单跳过 IB 成员组（勾选即显示，未勾选档位自动输出 handling = skip）")
            else:
                short = _section_short(section)
                full_tip = f"[{section}]"
            self._rows.append(_MatrixRow(kind="title", section=section))
            self._row_to_member.append(-1)
            self._row_to_section.append(section)
            vh_items.append((short, full_tip, False))
            for c in range(col_count):
                item = QTableWidgetItem("")
                item.setFlags(Qt.ItemFlag.NoItemFlags)
                self.table.setItem(row, c, item)
            self.table.setRowHeight(row, 30)
            row += 1

            for r_info in bucket_rows:
                m = r_info.member
                if m is None:
                    continue
                if r_info.kind == "passthrough":
                    self._rows.append(r_info)
                    self._row_to_member.append(-1)
                    self._row_to_section.append(section)
                    if isinstance(m, BundleMember):
                        bundle = self._state.bundle_by_id(m.bundle_id)
                        if bundle is not None:
                            base_lbl = _("[打包] {name}（{n}）").format(
                                name=bundle.name, n=len(bundle.members)
                            )
                            raw_detail = "\n".join(
                                [f"{bundle.name} ({len(bundle.members)})"]
                                + [f"• [{bm.section}] {bm.label}" for bm in bundle.members]
                            )
                        else:
                            base_lbl = m.bundle_id
                            raw_detail = m.bundle_id
                    elif isinstance(m, SimpleSkipMember):
                        base_lbl = _("{name} · {hash}").format(name=m.name, hash=m.hash)
                        raw_detail = f"[{m.section}]\nhash = {m.hash}"
                    else:
                        base_lbl = m.label or _("<未命名>")
                        raw_detail = f"[{m.section}]\n{m.label}\ndrawindexed = {m.raw_args}"
                    lbl = _("{label}  [自动常驻]").format(label=base_lbl)
                    tip = _(
                        "{detail}\n\n"
                        "自动常驻（继承自「{parent} › {mount}」）：切到此分支时会在本表全部档位自动一起显示，不能直接修改。\n"
                        "右键行头选择「纳入本表切换」（或从左栏拖入）即可在本表各档位单独控制。"
                    ).format(detail=raw_detail, parent=parent_name, mount=mount_lbl)
                    vh_items.append((lbl, tip, True))
                    for c in range(col_count):
                        item = QTableWidgetItem("")
                        item.setFlags(Qt.ItemFlag.NoItemFlags)
                        self.table.setItem(row, c, item)
                    for c in range(len(slot.stages)):
                        cell_w = self._build_passthrough_cell_widget(parent_name, mount_lbl)
                        self.table.setCellWidget(row, c, cell_w)
                    self.table.setRowHeight(row, 34)
                    row += 1
                    continue

                mi = r_info.member_idx
                self._rows.append(r_info)
                self._row_to_member.append(mi)
                self._row_to_section.append(section)
                if isinstance(m, BundleMember):
                    bundle = self._state.bundle_by_id(m.bundle_id)
                    if bundle is not None:
                        lbl = _("[打包] {name}（{n}）").format(
                            name=bundle.name, n=len(bundle.members)
                        )
                        tip = "\n".join(
                            [f"{bundle.name} ({len(bundle.members)})"]
                            + [f"• [{bm.section}] {bm.label}" for bm in bundle.members]
                        )
                    else:
                        lbl = m.bundle_id
                        tip = m.bundle_id
                elif isinstance(m, SimpleSkipMember):
                    lbl = _("{name} · {hash}").format(name=m.name, hash=m.hash)
                    tip = f"[{m.section}]\nhash = {m.hash}"
                else:
                    lbl = m.label
                    tip = f"[{m.section}]\n{m.label}\ndrawindexed = {m.raw_args}"
                vh_items.append((lbl, tip, False))
                for c in range(len(slot.stages)):
                    checked = mi in slot.stages[c]
                    has_children = bool(col_children[c])
                    controller = (
                        self._state.child_controlling_member(g, slot_idx, c, m)
                        if (has_children and checked)
                        else None
                    )
                    cell_w = self._build_cell_widget(
                        mi,
                        c,
                        checked,
                        has_mounted_children=has_children,
                        controlling_child=controller,
                        always_skip_badge=(
                            not g.enable_switch
                            and isinstance(m, SimpleSkipMember)
                        ),
                    )
                    self.table.setCellWidget(row, c, cell_w)
                self.table.setRowHeight(row, 34)
                row += 1

        pt_fg = QBrush(QColor("#8C8C8C" if dark else "#787878"))
        pt_bg = QBrush(QColor(255, 255, 255, 11) if dark else QColor(0, 0, 0, 11))
        for r_idx, (lbl, tip, is_pt) in enumerate(vh_items):
            v_item = QTableWidgetItem(lbl)
            v_item.setToolTip(tip)
            if is_pt:
                v_item.setForeground(pt_fg)
                v_item.setBackground(pt_bg)
            self.table.setVerticalHeaderItem(r_idx, v_item)

        self.table.blockSignals(False)
        if not (0 <= self._current_member < len(slot.members)):
            self._current_member = -1

        # 同根组树内切组或原地编辑时恢复平滑滚动位置
        vbar = self.table.verticalScrollBar()
        if same_slot and prev_scroll > 0:
            vbar.setValue(min(prev_scroll, vbar.maximum()))
        elif same_family and prev_scroll > 0:
            target_row = -1
            target_vp_y = 0
            new_row_by_id: dict[tuple[str, ...], int] = {
                member_identity(info.member): idx
                for idx, info in enumerate(self._rows)
                if info.member is not None
            }
            for mid, ry in visible_member_anchors:
                if mid in new_row_by_id:
                    target_row = new_row_by_id[mid]
                    target_vp_y = ry
                    break
            if target_row < 0 and anchor_section is not None:
                for idx, info in enumerate(self._rows):
                    if info.kind == "title" and info.section == anchor_section:
                        target_row = idx
                        target_vp_y = anchor_section_y
                        break
            if target_row >= 0:
                target_y = sum(self.table.rowHeight(r) for r in range(target_row))
                vbar.setValue(max(0, min(target_y - target_vp_y, vbar.maximum())))

        self._last_root_group = cur_root
        self._last_group_ref = g
        self._last_slot_idx = slot_idx


def _lazy_info_bar():
    from app.ui.info_bar import InfoBar
    return InfoBar


class _RenameStageDialog(MessageBoxBase):
    """重命名档位显示名（可选元数据，不影响 INI 输出）。"""

    def __init__(self, parent: QWidget, stage_idx: int, current_name: str) -> None:
        super().__init__(parent)
        self.titleLabel = SubtitleLabel(
            _("重命名档 {n}").format(n=stage_idx)
        )
        self.viewLayout.addWidget(self.titleLabel)
        self.hintLabel = CaptionLabel(
            _("仅用于界面显示与嵌套分表识别，不影响 INI 写回；留空可恢复默认「档 {n}」。").format(
                n=stage_idx
            )
        )
        self.hintLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.hintLabel)
        self.edit = LineEdit(self)
        self.edit.setText(current_name)
        self.edit.setPlaceholderText(_("例如 穿鞋 / 裸足 / 白丝"))
        self.viewLayout.addWidget(self.edit)
        self.yesButton.setText(_("确定"))
        self.cancelButton.setText(_("取消"))
        self.widget.setMinimumWidth(380)

    def value(self) -> str:
        return self.edit.text().strip()


class _MountStageDialog(MessageBoxBase):
    """兼容旧名的单分表挂载选择对话框（已修复非连续档位索引错位缺陷）。"""

    def __init__(self, stages: list[int], parent_name: str, parent=None) -> None:
        super().__init__(parent)
        self._stages = list(stages)
        self._stage = self._stages[0] if self._stages else 0
        self.titleLabel = SubtitleLabel(
            _("选择挂载到「{name}」的哪个档位：").format(name=parent_name)
        )
        self.viewLayout.addWidget(self.titleLabel)
        self.contentLabel = BodyLabel(_("只有含未使用部位的档位可以挂载。"))
        self.viewLayout.addWidget(self.contentLabel)
        self.combo = ComboBox(self)
        for i in self._stages:
            self.combo.addItem(_("档 {n}").format(n=i))
        if self._stages:
            self.combo.setCurrentIndex(0)
        self.combo.currentIndexChanged.connect(self._on_index)
        self.viewLayout.addWidget(self.combo)
        self.yesButton.setText(_("确定"))
        self.cancelButton.setText(_("取消"))
        self.widget.setMinimumWidth(360)

    def _on_index(self, idx: int) -> None:
        if 0 <= idx < len(self._stages):
            self._stage = self._stages[idx]

    def selected_stage(self) -> int:
        return self._stage
