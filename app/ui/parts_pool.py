"""左栏：部位池（搜索、状态筛选、子组候选横幅、4 态清晰徽标与双击快速加入）。

按 TextureOverride 节折叠展示所有 DrawCall，并在顶部管理可拖入/双击加入档位矩阵的简单 IB 跳过项。
"""
from __future__ import annotations

from PySide6.QtCore import QMimeData, Qt
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLayout,
    QListWidgetItem,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    FluentIcon,
    InfoBarPosition,
    LineEdit,
    ListWidget,
    MessageBox,
    MessageBoxBase,
    PushButton,
    RoundMenu,
    ScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    TogglePushButton,
    isDarkTheme,
    qconfig,
)

from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.models import (
    SIMPLE_SKIP_SECTION_PREFIX,
    BundleMember,
    DrawCall,
    DrawIndexedMember,
    IniDocument,
    PartBundle,
    SimpleSkipMember,
    SwitchMember,
    member_identity,
)
from app.ui.info_bar import InfoBar
from app.ui.simple_skip_dialog import SimpleSkipEditDialog
from app.ui.state import AppState

DRAWCALL_MIME = "application/x-iniswitchmaker-drawcall"
SIMPLE_SKIP_MIME = "application/x-iniswitchmaker-simple-skip"
BUNDLE_MIME = "application/x-iniswitchmaker-bundle"
MAX_VISIBLE_PART_ROWS = 6


class _DrawCallList(ListWidget):
    """单个 TextureOverride 节内的 drawcall 列表，支持拖出与多选。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setSelectionMode(ListWidget.ExtendedSelection)
        self.setSizeAdjustPolicy(ListWidget.AdjustToContents)
        self.setVerticalScrollMode(ListWidget.ScrollPerPixel)

    def startDrag(self, _supportedActions) -> None:  # noqa: N802
        item = self.currentItem()
        if item is None or not (item.flags() & Qt.ItemFlag.ItemIsDragEnabled):
            return
        dc: DrawCall | None = item.data(Qt.ItemDataRole.UserRole)
        if dc is None:
            return
        mime = QMimeData()
        payload = f"{dc.section}\t{dc.label or ''}\t{dc.raw_args or ''}"
        mime.setData(DRAWCALL_MIME, payload.encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)


class _SimpleSkipList(ListWidget):
    """简单跳过项列表，拖拽载荷为 section + hash。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setSelectionMode(ListWidget.SingleSelection)
        self.setSizeAdjustPolicy(ListWidget.AdjustToContents)
        self.setVerticalScrollMode(ListWidget.ScrollPerPixel)

    def startDrag(self, _supportedActions) -> None:  # noqa: N802
        item = self.currentItem()
        if item is None or not (item.flags() & Qt.ItemFlag.ItemIsDragEnabled):
            return
        member: SimpleSkipMember | None = item.data(Qt.ItemDataRole.UserRole)
        if member is None:
            return
        mime = QMimeData()
        mime.setData(
            SIMPLE_SKIP_MIME,
            f"{member.section}\t{member.hash}".encode(),
        )
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)


class _BundleList(ListWidget):
    """打包部件列表，拖拽载荷为 bundle_id。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setSelectionMode(ListWidget.SingleSelection)
        self.setSizeAdjustPolicy(ListWidget.AdjustToContents)
        self.setVerticalScrollMode(ListWidget.ScrollPerPixel)

    def startDrag(self, _supportedActions) -> None:  # noqa: N802
        item = self.currentItem()
        if item is None or not (item.flags() & Qt.ItemFlag.ItemIsDragEnabled):
            return
        bundle: PartBundle | None = item.data(Qt.ItemDataRole.UserRole)
        if bundle is None:
            return
        mime = QMimeData()
        mime.setData(BUNDLE_MIME, bundle.id.encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)


class CheckableListWidget(ListWidget):
    """支持点击条目任意位置（含非复选框区域）切换勾选状态的 ListWidget。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pressed_row: int = -1
        self._tracking_release: bool = False
        self._toggled_in_release: bool = False
        self.itemChanged.connect(self._on_item_changed_track)

    def _on_item_changed_track(self, _item: QListWidgetItem) -> None:
        if self._tracking_release:
            self._toggled_in_release = True

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            item = self.itemAt(event.position().toPoint())
            self._pressed_row = self.row(item) if item is not None else -1
        else:
            self._pressed_row = -1
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        pressed_row = self._pressed_row
        self._pressed_row = -1
        if event.button() != Qt.MouseButton.LeftButton or pressed_row < 0:
            super().mouseReleaseEvent(event)
            return

        item = self.itemAt(event.position().toPoint())
        if item is None or self.row(item) != pressed_row:
            super().mouseReleaseEvent(event)
            return

        flags = item.flags()
        can_check = bool(
            (flags & Qt.ItemFlag.ItemIsUserCheckable)
            and (flags & Qt.ItemFlag.ItemIsEnabled)
        )
        before = item.checkState() if can_check else None

        self._tracking_release = True
        self._toggled_in_release = False
        try:
            super().mouseReleaseEvent(event)
        finally:
            self._tracking_release = False

        if not can_check or self._toggled_in_release:
            return
        current = self.item(pressed_row)
        if current is None or current.checkState() != before:
            return
        current.setCheckState(
            Qt.CheckState.Unchecked
            if before == Qt.CheckState.Checked
            else Qt.CheckState.Checked
        )


class _BundleCreateDialog(MessageBoxBase):
    """跨节多选原始部件打包对话框。"""

    def __init__(
        self,
        parent: QWidget,
        candidates: list[DrawIndexedMember],
        preselected: set[tuple[str, ...]] | None = None,
        default_name: str = "",
    ) -> None:
        super().__init__(parent)
        self._candidates = candidates
        pre = preselected or set()
        self.titleLabel = SubtitleLabel(_("打包为组合件"))
        self.viewLayout.addWidget(self.titleLabel)
        self.hintLabel = CaptionLabel(
            _("把跨节且永远同显同隐的部件（如 BodyA/BodyB 的上衣）绑死为一个整体，在档位矩阵中只占一行。")
        )
        self.hintLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.hintLabel)

        name_row = QHBoxLayout()
        name_row.addWidget(BodyLabel(_("打包件名称：")))
        self.edit_name = LineEdit()
        self.edit_name.setPlaceholderText(_("例如：上衣、后摆"))
        if default_name:
            self.edit_name.setText(default_name)
        self.edit_name.textChanged.connect(self._sync_yes_enabled)
        name_row.addWidget(self.edit_name, 1)
        self.viewLayout.addLayout(name_row)

        self.search_edit = LineEdit()
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setPlaceholderText(_("搜索部件名或 Section…"))
        self.search_edit.textChanged.connect(self._apply_filter)
        self.viewLayout.addWidget(self.search_edit)

        self.list_widget = CheckableListWidget(self)
        self.list_widget.setMinimumHeight(220)
        self.list_widget.setMaximumHeight(340)
        for m in candidates:
            short_sec = m.section.removeprefix("TextureOverride")
            text = f"[{short_sec}] {m.label or _('<未命名>')}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, m)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked
                if member_identity(m) in pre
                else Qt.CheckState.Unchecked
            )
            item.setToolTip(f"[{m.section}]\n{m.label}\ndrawindexed = {m.raw_args}")
            self.list_widget.addItem(item)
        self.list_widget.itemChanged.connect(lambda _it: self._sync_yes_enabled())
        self.viewLayout.addWidget(self.list_widget)

        self.count_label = CaptionLabel("")
        self.viewLayout.addWidget(self.count_label)

        self.yesButton.setText(_("创建打包件"))
        self.cancelButton.setText(_("取消"))
        self.widget.setMinimumWidth(440)
        self._sync_yes_enabled()

    def _apply_filter(self, text: str) -> None:
        q = text.strip().casefold()
        for row in range(self.list_widget.count()):
            item = self.list_widget.item(row)
            if not q:
                self.list_widget.setRowHidden(row, False)
            else:
                hay = f"{item.text()} {item.toolTip()}".casefold()
                self.list_widget.setRowHidden(row, q not in hay)

    def _selected_members(self) -> list[DrawIndexedMember]:
        result: list[DrawIndexedMember] = []
        for row in range(self.list_widget.count()):
            item = self.list_widget.item(row)
            if item.checkState() == Qt.CheckState.Checked:
                m = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(m, DrawIndexedMember):
                    result.append(m)
        return result

    def _sync_yes_enabled(self) -> None:
        sel = self._selected_members()
        self.count_label.setText(
            _("已勾选 {n} 个部位（至少需要 2 个）").format(n=len(sel))
        )
        self.yesButton.setEnabled(bool(self.edit_name.text().strip()) and len(sel) >= 2)

    def values(self) -> tuple[str, list[DrawIndexedMember]]:
        return self.edit_name.text().strip(), self._selected_members()


class _RenameBundleDialog(MessageBoxBase):
    """重命名打包件对话框。"""

    def __init__(self, parent: QWidget, current_name: str) -> None:
        super().__init__(parent)
        self.titleLabel = SubtitleLabel(_("重命名打包件"))
        self.viewLayout.addWidget(self.titleLabel)
        self.edit = LineEdit()
        self.edit.setText(current_name)
        self.edit.selectAll()
        self.edit.textChanged.connect(
            lambda t: self.yesButton.setEnabled(bool(t.strip()))
        )
        self.viewLayout.addWidget(self.edit)
        self.yesButton.setText(_("确定"))
        self.cancelButton.setText(_("取消"))
        self.yesButton.setEnabled(bool(current_name.strip()))
        self.widget.setMinimumWidth(340)

    def value(self) -> str:
        return self.edit.text().strip()


class PartsPool(QWidget, RetranslatableMixin):
    """左栏入口。"""

    FILTER_ALL = "all"
    FILTER_FREE = "free"
    FILTER_FIXED = "fixed"

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self._section_lists: dict[str, _DrawCallList] = {}
        self._section_headers: dict[str, QToolButton] = {}
        self._section_expanded: dict[str, bool] = {}
        self._simple_skip_expanded = True
        self._bundle_expanded = True
        self._fold_state_source: str | None = None
        self._sections_container: QWidget | None = None
        self._filter_mode: str = self.FILTER_ALL
        self._build_ui()
        self._state.document_changed.connect(self._on_document_changed)
        self._state.groups_changed.connect(self._refresh_all_states)
        self._state.current_group_changed.connect(lambda _i: self._refresh_all_states())
        self._state.current_slot_changed.connect(lambda _i: self._refresh_all_states())
        qconfig.themeChanged.connect(self._on_theme_changed)
        self.destroyed.connect(self._disconnect_theme)
        self._bind_i18n()
        if self._state.document() is not None:
            self._on_document_changed(self._state.document())

    def _disconnect_theme(self) -> None:
        try:
            qconfig.themeChanged.disconnect(self._on_theme_changed)
        except (RuntimeError, TypeError):
            pass

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        title_bar = QHBoxLayout()
        title_bar.setSpacing(4)
        self.title = StrongBodyLabel("")
        title_bar.addWidget(self.title)
        title_bar.addStretch(1)
        root.addLayout(title_bar)

        action_bar = QHBoxLayout()
        action_bar.setSpacing(6)
        self.btn_add_bundle = PushButton(FluentIcon.TILES, "")
        self.btn_add_bundle.setMinimumWidth(0)
        self.btn_add_bundle.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
        )
        self.btn_add_bundle.setEnabled(False)
        self.btn_add_bundle.clicked.connect(self._create_bundle_dialog)
        action_bar.addWidget(self.btn_add_bundle, 1)
        self.btn_add_skip = PushButton(FluentIcon.ADD, "")
        self.btn_add_skip.setMinimumWidth(0)
        self.btn_add_skip.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
        )
        self.btn_add_skip.setEnabled(False)
        self.btn_add_skip.clicked.connect(self._add_simple_skip)
        action_bar.addWidget(self.btn_add_skip, 1)
        root.addLayout(action_bar)

        # 搜索框
        self.search_edit = LineEdit()
        self.search_edit.setMinimumWidth(0)
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(lambda _t: self._apply_filters())
        root.addWidget(self.search_edit)

        # 状态筛选胶囊行（全部 / 未分配 / 常显）
        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(4)
        self._filter_btn_group = QButtonGroup(self)
        self._filter_btn_group.setExclusive(True)
        self.btn_filter_all = TogglePushButton("")
        self.btn_filter_all.setChecked(True)
        self.btn_filter_all.clicked.connect(lambda: self._set_filter_mode(self.FILTER_ALL))
        self.btn_filter_free = TogglePushButton("")
        self.btn_filter_free.clicked.connect(lambda: self._set_filter_mode(self.FILTER_FREE))
        self.btn_filter_fixed = TogglePushButton("")
        self.btn_filter_fixed.clicked.connect(lambda: self._set_filter_mode(self.FILTER_FIXED))
        for btn in (self.btn_filter_all, self.btn_filter_free, self.btn_filter_fixed):
            btn.setMinimumWidth(0)
            btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            self._filter_btn_group.addButton(btn)
        filter_bar.addWidget(self.btn_filter_all, 1)
        filter_bar.addWidget(self.btn_filter_free, 1)
        filter_bar.addWidget(self.btn_filter_fixed, 1)
        root.addLayout(filter_bar)

        # 折叠控制行
        fold_bar = QHBoxLayout()
        fold_bar.setSpacing(6)
        self.btn_collapse_all = PushButton(FluentIcon.UP, "")
        self.btn_collapse_all.setMinimumWidth(0)
        self.btn_collapse_all.setEnabled(False)
        self.btn_collapse_all.clicked.connect(self._collapse_all_sections)
        fold_bar.addWidget(self.btn_collapse_all, 1)
        self.btn_expand_all = PushButton(FluentIcon.DOWN, "")
        self.btn_expand_all.setMinimumWidth(0)
        self.btn_expand_all.setEnabled(False)
        self.btn_expand_all.clicked.connect(self._expand_all_sections)
        fold_bar.addWidget(self.btn_expand_all, 1)
        root.addLayout(fold_bar)

        # 子组上下文过滤提示横幅（仅选中子组时显示）
        self.child_filter_banner = QFrame(self)
        self.child_filter_banner.setObjectName("childFilterBanner")
        cfb_layout = QVBoxLayout(self.child_filter_banner)
        cfb_layout.setContentsMargins(8, 6, 8, 6)
        cfb_layout.setSpacing(4)
        cfb_top = QHBoxLayout()
        cfb_top.setSpacing(6)
        self.lbl_child_filter_title = CaptionLabel("")
        self.lbl_child_filter_title.setWordWrap(True)
        self.lbl_child_filter_title.setMinimumWidth(0)
        self.lbl_child_filter_title.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        cfb_top.addWidget(self.lbl_child_filter_title, 1)
        self.btn_back_parent = PushButton("")
        self.btn_back_parent.clicked.connect(self._on_back_to_parent)
        cfb_top.addWidget(self.btn_back_parent)
        cfb_layout.addLayout(cfb_top)
        self.lbl_child_filter_desc = CaptionLabel("")
        self.lbl_child_filter_desc.setWordWrap(True)
        self.lbl_child_filter_desc.setMinimumWidth(0)
        self.lbl_child_filter_desc.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        cfb_layout.addWidget(self.lbl_child_filter_desc)
        self.child_filter_banner.hide()
        root.addWidget(self.child_filter_banner)

        # 简单跳过 IB 折叠组
        self.simple_skip_header = QToolButton()
        self.simple_skip_header.setVisible(False)
        self.simple_skip_header.setCheckable(True)
        self.simple_skip_header.setChecked(True)
        self.simple_skip_header.setArrowType(Qt.ArrowType.DownArrow)
        self.simple_skip_header.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.simple_skip_header.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        self._apply_section_header_style(self.simple_skip_header)
        self.simple_skip_header.toggled.connect(self._set_simple_skip_expanded)
        root.addWidget(self.simple_skip_header)

        self.simple_skip_list = _SimpleSkipList()
        self.simple_skip_list.setVisible(False)
        self.simple_skip_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.simple_skip_list.customContextMenuRequested.connect(
            self._show_simple_skip_context_menu
        )
        self.simple_skip_list.itemDoubleClicked.connect(self._on_simple_skip_double_clicked)
        root.addWidget(self.simple_skip_list)

        # 打包部件折叠组
        self.bundle_header = QToolButton()
        self.bundle_header.setVisible(False)
        self.bundle_header.setCheckable(True)
        self.bundle_header.setChecked(True)
        self.bundle_header.setArrowType(Qt.ArrowType.DownArrow)
        self.bundle_header.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.bundle_header.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        self._apply_section_header_style(self.bundle_header)
        self.bundle_header.toggled.connect(self._set_bundle_expanded)
        root.addWidget(self.bundle_header)

        self.bundle_list = _BundleList()
        self.bundle_list.setVisible(False)
        self.bundle_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.bundle_list.customContextMenuRequested.connect(
            self._show_bundle_context_menu
        )
        self.bundle_list.itemDoubleClicked.connect(self._on_bundle_double_clicked)
        root.addWidget(self.bundle_list)

        self.empty_hint = CaptionLabel("")
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setMinimumWidth(0)
        self.empty_hint.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        root.addWidget(self.empty_hint)

        self.scroll = ScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet(
            "QScrollArea { background-color: transparent; border: none; }"
        )

        self._sections_container = QWidget()
        self._sections_container.setStyleSheet(
            "QWidget { background-color: transparent; }"
        )
        self._sections_layout = QVBoxLayout(self._sections_container)
        self._sections_layout.setContentsMargins(0, 0, 0, 0)
        self._sections_layout.setSpacing(8)
        self._sections_layout.setSizeConstraint(
            QLayout.SizeConstraint.SetMinAndMaxSize
        )
        self._sections_layout.addStretch(1)

        self.scroll.setWidget(self._sections_container)
        root.addWidget(self.scroll, 1)

        self._apply_banner_style()

    def _apply_banner_style(self) -> None:
        dark = isDarkTheme()
        bg = "rgba(56, 189, 248, 0.12)" if dark else "rgba(14, 165, 233, 0.09)"
        bd = "rgba(56, 189, 248, 0.34)" if dark else "rgba(14, 165, 233, 0.28)"
        self.child_filter_banner.setStyleSheet(
            f"QFrame#childFilterBanner {{ background: {bg}; border: 1px solid {bd}; border-radius: 6px; }}"
        )

    def retranslate_ui(self) -> None:
        self.title.setText(_("部位池"))
        self.btn_add_bundle.setText(_("打包部位"))
        self.btn_add_bundle.setToolTip(_("将多个跨节同显同隐的部件绑死为一个组合件"))
        self.btn_add_skip.setText(_("添加简单跳过 IB"))
        self.search_edit.setPlaceholderText(_("搜索部位名或 Section…"))
        self.btn_filter_all.setText(_("全部"))
        self.btn_filter_free.setText(_("未分配"))
        self.btn_collapse_all.setText(_("全部收起"))
        self.btn_expand_all.setText(_("全部展开"))
        self.btn_back_parent.setText(_("返回父组"))
        self.empty_hint.setText(_("（尚未加载 ini，可拖入或用左上角按钮选择）"))
        self._refresh_filter_chip_labels()
        self._refresh_all_states()

    def _set_filter_mode(self, mode: str) -> None:
        self._filter_mode = mode
        self.btn_filter_all.setChecked(mode == self.FILTER_ALL)
        self.btn_filter_free.setChecked(mode == self.FILTER_FREE)
        self.btn_filter_fixed.setChecked(mode == self.FILTER_FIXED)
        self._apply_filters()

    def _refresh_filter_chip_labels(self) -> None:
        dfg = self._state.default_fixed_group()
        fixed_count = len(dfg.slots[0].members) if (dfg is not None and dfg.slots) else 0
        self.btn_filter_fixed.setText(
            _("常显 ({n})").format(n=fixed_count) if fixed_count else _("常显")
        )

    def _on_back_to_parent(self) -> None:
        g = self._state.current_group()
        slot = self._state.current_slot()
        if g is None or slot is None:
            return
        parent = self._state.parent_of(g)
        if parent is None:
            return
        self._state.set_current_group_ref(parent[0], slot.parent_slot)

    @staticmethod
    def _apply_section_header_style(header: QToolButton) -> None:
        if isDarkTheme():
            text_color = "#F5F5F5"
            background = "rgba(255, 255, 255, 0.08)"
            hover_background = "rgba(255, 255, 255, 0.16)"
            border_color = "rgba(255, 255, 255, 0.12)"
        else:
            text_color = "#202020"
            background = "rgba(0, 0, 0, 0.05)"
            hover_background = "rgba(0, 0, 0, 0.11)"
            border_color = "rgba(0, 0, 0, 0.10)"
        header.setStyleSheet(
            "QToolButton {"
            f" color: {text_color};"
            f" background-color: {background};"
            f" border: 1px solid {border_color};"
            " border-radius: 6px; padding: 6px; text-align: left;"
            " font-weight: 600;"
            "}"
            "QToolButton:hover {"
            f" background-color: {hover_background};"
            "}"
        )

    def _refresh_section_header_styles(self) -> None:
        self._apply_section_header_style(self.simple_skip_header)
        self._apply_section_header_style(self.bundle_header)
        for header in self._section_headers.values():
            self._apply_section_header_style(header)

    @staticmethod
    def _update_section_list_height(section_list: ListWidget) -> None:
        visible_rows = [
            row
            for row in range(section_list.count())
            if not section_list.isRowHidden(row)
        ][:MAX_VISIBLE_PART_ROWS]
        content_height = sum(
            max(1, section_list.sizeHintForRow(row))
            for row in visible_rows
        )
        target_height = content_height + section_list.frameWidth() * 2 + 2
        section_list.setFixedHeight(target_height)

    def _refresh_section_list_heights(self) -> None:
        for section_list in self._section_lists.values():
            self._update_section_list_height(section_list)
        if self.simple_skip_list.count():
            self._update_section_list_height(self.simple_skip_list)
        if self.bundle_list.count():
            self._update_section_list_height(self.bundle_list)

    def _refresh_fold_buttons(self) -> None:
        has_visible_headers = (
            any(not header.isHidden() for header in self._section_headers.values())
            or not self.simple_skip_header.isHidden()
            or not self.bundle_header.isHidden()
        )
        self.btn_collapse_all.setEnabled(has_visible_headers)
        self.btn_expand_all.setEnabled(has_visible_headers)

    def _set_simple_skip_expanded(self, expanded: bool) -> None:
        self._simple_skip_expanded = expanded
        self.simple_skip_list.setVisible(
            not self.simple_skip_header.isHidden() and expanded
        )
        self.simple_skip_header.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )

    def _set_bundle_expanded(self, expanded: bool) -> None:
        self._bundle_expanded = expanded
        self.bundle_list.setVisible(not self.bundle_header.isHidden() and expanded)
        self.bundle_header.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )

    def _set_section_expanded(self, section_name: str, expanded: bool) -> None:
        self._section_expanded[section_name] = expanded
        section_list = self._section_lists.get(section_name)
        header = self._section_headers.get(section_name)
        if section_list is not None and header is not None:
            section_list.setVisible(not header.isHidden() and expanded)
        if header is not None:
            header.setArrowType(
                Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
            )
        if self._sections_container is not None:
            self._sections_layout.activate()
            self._sections_container.adjustSize()

    def _collapse_all_sections(self) -> None:
        if not self.simple_skip_header.isHidden():
            self.simple_skip_header.setChecked(False)
        if not self.bundle_header.isHidden():
            self.bundle_header.setChecked(False)
        for header in self._section_headers.values():
            if not header.isHidden():
                header.setChecked(False)

    def _expand_all_sections(self) -> None:
        if not self.simple_skip_header.isHidden():
            self.simple_skip_header.setChecked(True)
        if not self.bundle_header.isHidden():
            self.bundle_header.setChecked(True)
        for header in self._section_headers.values():
            if not header.isHidden():
                header.setChecked(True)

    def _on_theme_changed(self, _theme) -> None:
        self._apply_banner_style()
        self._refresh_section_header_styles()
        self._refresh_section_list_heights()
        self._refresh_all_states()

    # ---- 4 态展示（常显 / 本表 / 跨链锁定 / 可拖入候选） ----
    def _is_in_current_slot(self, member: SwitchMember) -> bool:
        slot = self._state.current_slot()
        if slot is None:
            return False
        target = member_identity(member)
        return any(member_identity(existing) == target for existing in slot.members)

    def _is_child_context(self) -> bool:
        g = self._state.current_group()
        return g is not None and self._state.parent_of(g) is not None

    def _apply_member_presentation(
        self,
        item: QListWidgetItem,
        member: SwitchMember,
        base_label: str,
    ) -> None:
        disabled_color = Qt.GlobalColor.lightGray if isDarkTheme() else Qt.GlobalColor.gray
        bundle_owner = self._state.bundle_owner(member)
        is_fixed = self._state.is_fixed_member(member)
        in_current = self._is_in_current_slot(member)
        cross_owner = self._state.member_cross_chain_owner(member)
        is_managed = self._state.is_managed_in_current_mount(member)
        is_candidate = self._state.is_candidate_member(member)
        in_child = self._is_child_context()

        if bundle_owner is not None:
            item.setText(f"✓ {base_label}  [{_('已打包')}:{bundle_owner.name}]")
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
            item.setForeground(disabled_color)
            item.setToolTip(
                _("已打包到「{name}」中，请通过顶部「打包部件」区拖入或管理。").format(
                    name=bundle_owner.name
                )
            )
        elif is_fixed:
            item.setText(f"✓ {base_label}  [{_('常显')}]")
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
            item.setForeground(disabled_color)
            item.setToolTip(_("已加入内置「常显」组，无法拖入其他组；右键可移出常显。"))
        elif in_current:
            item.setText(f"✓ {base_label}  [{_('本表')}]")
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
            item.setForeground(disabled_color)
            item.setToolTip(_("已加入当前切换表。"))
        elif cross_owner is not None or is_managed:
            owner_name = cross_owner.name if cross_owner is not None else _("其他分组")
            item.setText(f"✓ {base_label}  [→{owner_name}]")
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
            item.setForeground(disabled_color)
            item.setToolTip(
                _("已被「{name}」占用，跨分支不可重复使用。").format(name=owner_name)
            )
        elif not is_candidate:
            item.setText(base_label)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
            item.setForeground(disabled_color)
            item.setToolTip(_("该部位不在当前分表的上级已勾选范围内。\n请先在父档勾选后再加入子组。"))
        else:
            if in_child:
                item.setText(f"{base_label}  [{_('父档常驻')}]")
                item.setToolTip(
                    _(
                        "当前在上级档位下自动常驻显示。\n"
                        "只有当你想在本子组不同档位里单独开关它时，才需要拖入或双击加入右侧表格。"
                    )
                )
            else:
                item.setText(base_label)
                item.setToolTip(_("拖入右侧档位矩阵或双击加入当前分组；右键可加入常显。"))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsDragEnabled)
            item.setData(Qt.ItemDataRole.ForegroundRole, None)

    def _apply_item_state(self, item: QListWidgetItem, call: DrawCall) -> None:
        member = DrawIndexedMember(
            section=call.section,
            label=call.label or "",
            raw_args=call.raw_args or "",
        )
        base_label = call.label or _("<未命名>")
        self._apply_member_presentation(item, member, base_label)

    def _apply_simple_skip_state(
        self,
        item: QListWidgetItem,
        member: SimpleSkipMember,
    ) -> None:
        base_label = f"{member.name} · {member.hash}"
        self._apply_member_presentation(item, member, base_label)

    def _apply_bundle_state(
        self,
        item: QListWidgetItem,
        bundle: PartBundle,
    ) -> None:
        member = BundleMember(bundle_id=bundle.id)
        base_label = _("{name}（{n} 部位）").format(
            name=bundle.name, n=len(bundle.members)
        )
        self._apply_member_presentation(item, member, base_label)
        parts_tip = "\n".join(f"• [{m.section}] {m.label}" for m in bundle.members)
        if parts_tip:
            item.setToolTip(f"{item.toolTip()}\n\n{_('包含部位：')}\n{parts_tip}")

    def _refresh_all_states(self) -> None:
        self._refresh_filter_chip_labels()
        for section_list in self._section_lists.values():
            for row in range(section_list.count()):
                item = section_list.item(row)
                call = item.data(Qt.ItemDataRole.UserRole)
                if call is not None:
                    self._apply_item_state(item, call)
        self._refresh_simple_skips()
        self._refresh_bundles()
        self._apply_filters()

    def _matches_status_filter(self, member: SwitchMember) -> bool:
        if self._filter_mode == self.FILTER_FIXED:
            return self._state.is_fixed_member(member)
        if self._filter_mode == self.FILTER_FREE:
            return (
                not self._state.is_managed_in_current_mount(member)
                and self._state.is_candidate_member(member)
            )
        return True

    def _apply_filters(self) -> None:
        """统一应用子组候选过滤、搜索词过滤与状态胶囊筛选（涵盖普通部位与简单跳过）。"""
        group = self._state.current_group()
        parent = self._state.parent_of(group) if group is not None else None
        in_child = group is not None and parent is not None
        query = self.search_edit.text().strip().casefold()
        any_filter_active = in_child or bool(query) or self._filter_mode != self.FILTER_ALL

        candidate_ids: set[tuple[str, ...]] = set()
        if in_child:
            candidates = self._state.candidate_members()
            candidate_ids = {member_identity(m) for m in candidates}
            parent_group, _child_idx = parent
            mount_lbl = self._state.slot_mount_short_label(
                group, self._state.current_slot_index()
            )
            self.lbl_child_filter_title.setText(
                _("仅显示「{parent} › {mount}」已勾选的 {n} 个部位").format(
                    parent=parent_group.name,
                    mount=mount_lbl,
                    n=len(candidates),
                )
            )
            self.lbl_child_filter_desc.setText(
                _("拖入或双击即可由「{child}」控制；留在这里则自动常驻显示。").format(
                    child=group.name
                )
            )
            self.child_filter_banner.show()
        else:
            self.child_filter_banner.hide()

        # 1. 过滤普通部位节
        for section_name, header in self._section_headers.items():
            section_list = self._section_lists.get(section_name)
            total_count = section_list.count() if section_list is not None else 0
            shown_count = 0
            if section_list is not None:
                section_matches_query = bool(query) and (query in section_name.casefold())
                for row in range(total_count):
                    item = section_list.item(row)
                    call: DrawCall | None = item.data(Qt.ItemDataRole.UserRole)
                    if call is None:
                        continue
                    member = DrawIndexedMember(
                        section=call.section,
                        label=call.label or "",
                        raw_args=call.raw_args or "",
                    )
                    visible = True
                    if in_child and member_identity(member) not in candidate_ids:
                        visible = False
                    if visible and not self._matches_status_filter(member):
                        visible = False
                    if visible and query and not section_matches_query:
                        haystack = f"{call.label or ''} {call.raw_args or ''}".casefold()
                        if query not in haystack:
                            visible = False
                    section_list.setRowHidden(row, not visible)
                    if visible:
                        shown_count += 1
                self._update_section_list_height(section_list)

            if any_filter_active:
                header.setText(f"[{section_name}] · {shown_count}/{total_count}")
            else:
                header.setText(f"[{section_name}] · {total_count}")
            header.setToolTip(f"[{section_name}]")
            has_visible = shown_count > 0
            if has_visible != (not header.isHidden()):
                header.setVisible(has_visible)
            if section_list is not None:
                target = has_visible and self._section_expanded.get(section_name, True)
                if (not section_list.isHidden()) != target:
                    section_list.setVisible(target)

        # 2. 同步过滤简单跳过 IB 组
        has_doc = self._state.document() is not None
        skip_total = self.simple_skip_list.count()
        skip_shown = 0
        if has_doc and skip_total > 0:
            for row in range(skip_total):
                item = self.simple_skip_list.item(row)
                member: SimpleSkipMember | None = item.data(Qt.ItemDataRole.UserRole)
                if member is None:
                    continue
                visible = True
                if in_child and member_identity(member) not in candidate_ids:
                    visible = False
                if visible and not self._matches_status_filter(member):
                    visible = False
                if visible and query:
                    haystack = f"{member.section} {member.name} {member.hash}".casefold()
                    if query not in haystack:
                        visible = False
                self.simple_skip_list.setRowHidden(row, not visible)
                if visible:
                    skip_shown += 1
            if skip_shown > 0:
                self._update_section_list_height(self.simple_skip_list)

        if any_filter_active:
            self.simple_skip_header.setText(
                _("简单跳过 IB · {shown}/{total}").format(
                    shown=skip_shown, total=skip_total
                )
            )
        else:
            self.simple_skip_header.setText(
                _("简单跳过 IB · {count}").format(count=skip_total)
            )
        show_skip_group = has_doc and skip_shown > 0
        self.simple_skip_header.setVisible(show_skip_group)
        self.simple_skip_list.setVisible(show_skip_group and self._simple_skip_expanded)
        self.simple_skip_header.setArrowType(
            Qt.ArrowType.DownArrow
            if self._simple_skip_expanded
            else Qt.ArrowType.RightArrow
        )

        # 3. 同步过滤打包部件组
        bundle_total = self.bundle_list.count()
        bundle_shown = 0
        if has_doc and bundle_total > 0:
            for row in range(bundle_total):
                item = self.bundle_list.item(row)
                bundle: PartBundle | None = item.data(Qt.ItemDataRole.UserRole)
                if bundle is None:
                    continue
                bm = BundleMember(bundle_id=bundle.id)
                visible = True
                if in_child and member_identity(bm) not in candidate_ids:
                    visible = False
                if visible and not self._matches_status_filter(bm):
                    visible = False
                if visible and query:
                    member_text = " ".join(f"{m.section} {m.label}" for m in bundle.members)
                    haystack = f"{bundle.name} {member_text}".casefold()
                    if query not in haystack:
                        visible = False
                self.bundle_list.setRowHidden(row, not visible)
                if visible:
                    bundle_shown += 1
            if bundle_shown > 0:
                self._update_section_list_height(self.bundle_list)

        if any_filter_active:
            self.bundle_header.setText(
                _("打包部件 · {shown}/{total}").format(
                    shown=bundle_shown, total=bundle_total
                )
            )
        else:
            self.bundle_header.setText(
                _("打包部件 · {count}").format(count=bundle_total)
            )
        show_bundle_group = has_doc and bundle_shown > 0
        self.bundle_header.setVisible(show_bundle_group)
        self.bundle_list.setVisible(show_bundle_group and self._bundle_expanded)
        self.bundle_header.setArrowType(
            Qt.ArrowType.DownArrow
            if self._bundle_expanded
            else Qt.ArrowType.RightArrow
        )

        self._refresh_fold_buttons()
        if self._sections_container is not None:
            self._sections_layout.activate()
            self._sections_container.adjustSize()

    def _refresh_simple_skips(self) -> None:
        self.simple_skip_list.clear()
        members = self._state.simple_skips()
        for member in members:
            item = QListWidgetItem("")
            item.setData(Qt.ItemDataRole.UserRole, member)
            self._apply_simple_skip_state(item, member)
            self.simple_skip_list.addItem(item)

    def _refresh_bundles(self) -> None:
        self.bundle_list.clear()
        for bundle in self._state.part_bundles():
            item = QListWidgetItem("")
            item.setData(Qt.ItemDataRole.UserRole, bundle)
            self._apply_bundle_state(item, bundle)
            self.bundle_list.addItem(item)

    # ---- 双击与右键快速加入 ----
    def _has_active_target(self) -> bool:
        return self._state.current_group() is not None

    def _add_target_label(self) -> str:
        return _("加入当前切换表")

    def _try_add_member_to_current(self, member: SwitchMember) -> None:
        if not self._has_active_target():
            InfoBar.info(
                title=_("尚未选择分组"),
                content=_("请先在中栏新建或选择一个部件组，再双击或拖入部位。"),
                parent=self.window(),
                position=InfoBarPosition.TOP,
                duration=3000,
            )
            return
        self._state.add_member_to_current_group(member)

    def _on_part_double_clicked(self, item: QListWidgetItem) -> None:
        if not (item.flags() & Qt.ItemFlag.ItemIsDragEnabled):
            return
        call: DrawCall | None = item.data(Qt.ItemDataRole.UserRole)
        if call is None:
            return
        member = DrawIndexedMember(
            section=call.section,
            label=call.label or "",
            raw_args=call.raw_args or "",
        )
        self._try_add_member_to_current(member)

    def _on_simple_skip_double_clicked(self, item: QListWidgetItem) -> None:
        member: SimpleSkipMember | None = item.data(Qt.ItemDataRole.UserRole)
        if member is None:
            return
        if item.flags() & Qt.ItemFlag.ItemIsDragEnabled and self._has_active_target():
            self._try_add_member_to_current(member)
        else:
            self._edit_simple_skip_item(item)

    def _on_bundle_double_clicked(self, item: QListWidgetItem) -> None:
        bundle: PartBundle | None = item.data(Qt.ItemDataRole.UserRole)
        if bundle is None:
            return
        if item.flags() & Qt.ItemFlag.ItemIsDragEnabled and self._has_active_target():
            self._try_add_member_to_current(BundleMember(bundle_id=bundle.id))

    # ---- 打包部件增删改 ----
    def _all_bundleable_members(self) -> list[DrawIndexedMember]:
        doc = self._state.document()
        if doc is None:
            return []
        result: list[DrawIndexedMember] = []
        for section_name, calls in doc.sections.items():
            for call in calls:
                m = DrawIndexedMember(
                    section=section_name,
                    label=call.label or "",
                    raw_args=call.raw_args or "",
                )
                if self._state.bundle_owner(m) is not None:
                    continue
                result.append(m)
        return result

    def _create_bundle_dialog(
        self,
        preselected: list[DrawIndexedMember] | None = None,
    ) -> None:
        if self._state.document() is None:
            return
        candidates = self._all_bundleable_members()
        if len(candidates) < 2:
            InfoBar.warning(
                title=_("无法打包"),
                content=_("当前可用原始部位不足 2 个（已打包的部位不能重复打包）。"),
                parent=self.window(),
                position=InfoBarPosition.TOP,
                duration=3500,
            )
            return
        pre_ids = {member_identity(m) for m in (preselected or ())}
        default_name = ""
        if preselected:
            first_lbl = (preselected[0].label or "").split("(")[0].strip()
            default_name = first_lbl
        dlg = _BundleCreateDialog(
            self.window(),
            candidates,
            preselected=pre_ids,
            default_name=default_name,
        )
        if not dlg.exec():
            return
        name, selected = dlg.values()
        bundle, err = self._state.create_part_bundle(name, selected)
        if bundle is None:
            InfoBar.warning(
                title=_("打包失败"),
                content=err,
                parent=self.window(),
                position=InfoBarPosition.TOP,
                duration=4000,
            )

    def _rename_bundle(self, bundle: PartBundle) -> None:
        dlg = _RenameBundleDialog(self.window(), bundle.name)
        if dlg.exec():
            self._state.rename_part_bundle(bundle.id, dlg.value())

    def _dissolve_bundle(self, bundle: PartBundle) -> None:
        mb = MessageBox(
            _("确认解散打包件"),
            _("将解散打包件「{name}」（含 {n} 个原始部位），并把它在切换组、常显组和联动组中的所有引用原地还原为原始部位，原有勾选状态会保留。").format(
                name=bundle.name,
                n=len(bundle.members),
            ),
            self.window(),
        )
        mb.yesButton.setText(_("解散并还原"))
        mb.cancelButton.setText(_("取消"))
        if mb.exec():
            self._state.dissolve_part_bundle(bundle.id)

    def _show_bundle_context_menu(self, pos) -> None:
        item = self.bundle_list.itemAt(pos)
        if item is None:
            return
        bundle: PartBundle | None = item.data(Qt.ItemDataRole.UserRole)
        if bundle is None:
            return
        bm = BundleMember(bundle_id=bundle.id)
        menu = RoundMenu(parent=self.bundle_list)
        can_add = bool(item.flags() & Qt.ItemFlag.ItemIsDragEnabled) and self._has_active_target()
        add_action = Action(FluentIcon.ADD, self._add_target_label())
        add_action.setEnabled(can_add)
        add_action.triggered.connect(lambda: self._try_add_member_to_current(bm))
        menu.addAction(add_action)

        is_fixed = self._state.is_fixed_member(bm)
        owner = self._state.member_owner(bm)
        pin_icon = FluentIcon.UNPIN if is_fixed else FluentIcon.PIN
        pin_text = _("移出常显") if is_fixed else _("加入常显")
        pin_action = Action(pin_icon, pin_text)
        pin_action.setEnabled(is_fixed or owner is None)
        pin_action.triggered.connect(lambda: self._state.toggle_fixed_member(bm))
        menu.addAction(pin_action)

        rename_action = Action(FluentIcon.EDIT, _("重命名打包件…"))
        rename_action.triggered.connect(lambda: self._rename_bundle(bundle))
        menu.addAction(rename_action)

        menu.addSeparator()
        dissolve_action = Action(FluentIcon.DELETE, _("解散并还原原始部位"))
        dissolve_action.triggered.connect(lambda: self._dissolve_bundle(bundle))
        menu.addAction(dissolve_action)
        menu.exec(self.bundle_list.viewport().mapToGlobal(pos), ani=True)

    # ---- 简单跳过增删改 ----
    def _validate_simple_skip(
        self,
        section: str,
        hash_value: str,
        editing: SimpleSkipMember | None = None,
    ) -> str | None:
        if not section:
            return _("Section 名不能为空。")
        if not section.startswith(SIMPLE_SKIP_SECTION_PREFIX):
            return _("Section 名前缀必须是 TextureOverride。")
        if section == SIMPLE_SKIP_SECTION_PREFIX:
            return _("Section 名必须包含 TextureOverride 后缀。")
        if not hash_value:
            return _("Hash 不能为空。")
        if any(ch in section for ch in "[]\t\r\n"):
            return _("Section 名不能包含方括号、制表符或换行。")
        if any(ch in hash_value for ch in "\r\n"):
            return _("Hash 不能包含换行。")

        folded = section.casefold()
        doc = self._state.document()
        if doc is not None and folded in {name.casefold() for name in doc.source_section_names}:
            return _("Section 名与原 ini 中已有 Section 重复。")
        for member in self._state.simple_skips():
            if member is editing:
                continue
            if member.section.casefold() == folded:
                return _("Section 名与另一个简单跳过项重复。")
        return None

    def _show_validation_error(self, content: str) -> None:
        InfoBar.warning(
            title=_("无法保存简单跳过项"),
            content=content,
            parent=self,
            position=InfoBarPosition.TOP,
            duration=3500,
        )

    def _add_simple_skip(self) -> None:
        if self._state.document() is None:
            return
        section = self._state.next_simple_skip_section()
        hash_value = ""
        validator = lambda sec, hv: self._validate_simple_skip(sec, hv)
        while True:
            try:
                dialog = SimpleSkipEditDialog(
                    self.window(), section, hash_value, validator=validator
                )
            except TypeError:
                dialog = SimpleSkipEditDialog(self.window(), section, hash_value)
            if not dialog.exec():
                return
            section, hash_value = dialog.values()
            error = self._validate_simple_skip(section, hash_value)
            if error is None:
                self._state.add_simple_skip(
                    SimpleSkipMember(section=section, hash=hash_value)
                )
                return
            self._show_validation_error(error)

    def _edit_simple_skip_item(self, item: QListWidgetItem) -> None:
        member: SimpleSkipMember | None = item.data(Qt.ItemDataRole.UserRole)
        if member is None:
            return
        section = member.section
        hash_value = member.hash
        validator = lambda sec, hv: self._validate_simple_skip(sec, hv, editing=member)
        while True:
            try:
                dialog = SimpleSkipEditDialog(
                    self.window(), section, hash_value, editing=True, validator=validator
                )
            except TypeError:
                dialog = SimpleSkipEditDialog(
                    self.window(), section, hash_value, editing=True
                )
            if not dialog.exec():
                return
            section, hash_value = dialog.values()
            error = self._validate_simple_skip(section, hash_value, editing=member)
            if error is None:
                self._state.update_simple_skip(member, section, hash_value)
                return
            self._show_validation_error(error)

    def _delete_simple_skip(self, member: SimpleSkipMember) -> None:
        managed = self._state.is_simple_skip_managed(member)
        content = _("将删除 {name} · {hash}。").format(
            name=member.name,
            hash=member.hash,
        )
        if managed:
            content += _("\n它也会从常显或当前接管它的切换组中移除。")
        dialog = MessageBox(_("确认删除简单跳过项"), content, self.window())
        dialog.yesButton.setText(_("删除"))
        dialog.cancelButton.setText(_("取消"))
        if dialog.exec():
            self._state.remove_simple_skip(member)

    def _show_simple_skip_context_menu(self, pos) -> None:
        item = self.simple_skip_list.itemAt(pos)
        if item is None:
            return
        member: SimpleSkipMember | None = item.data(Qt.ItemDataRole.UserRole)
        if member is None:
            return
        menu = RoundMenu(parent=self.simple_skip_list)
        can_add = bool(item.flags() & Qt.ItemFlag.ItemIsDragEnabled) and (
            self._has_active_target()
        )
        add_action = Action(FluentIcon.ADD, self._add_target_label())
        add_action.setEnabled(can_add)
        add_action.triggered.connect(lambda: self._try_add_member_to_current(member))
        menu.addAction(add_action)

        is_fixed = self._state.is_fixed_member(member)
        owner = self._state.member_owner(member)
        pin_icon = FluentIcon.UNPIN if is_fixed else FluentIcon.PIN
        pin_text = _("移出常显") if is_fixed else _("加入常显")
        pin_action = Action(pin_icon, pin_text)
        pin_action.setEnabled(is_fixed or owner is None)
        pin_action.triggered.connect(
            lambda: self._state.toggle_fixed_member(member)
        )
        edit_action = Action(FluentIcon.EDIT, _("编辑 Section / Hash"))
        edit_action.triggered.connect(lambda: self._edit_simple_skip_item(item))
        delete_action = Action(FluentIcon.DELETE, _("删除"))
        delete_action.triggered.connect(lambda: self._delete_simple_skip(member))
        menu.addAction(pin_action)
        menu.addAction(edit_action)
        menu.addSeparator()
        menu.addAction(delete_action)
        menu.exec(self.simple_skip_list.viewport().mapToGlobal(pos), ani=True)

    def _show_part_context_menu(self, section_list: _DrawCallList, pos) -> None:
        item = section_list.itemAt(pos)
        if item is None:
            return
        call: DrawCall | None = item.data(Qt.ItemDataRole.UserRole)
        if call is None:
            return
        member = DrawIndexedMember(
            section=call.section,
            label=call.label or "",
            raw_args=call.raw_args or "",
        )
        menu = RoundMenu(parent=section_list)
        can_add = bool(item.flags() & Qt.ItemFlag.ItemIsDragEnabled) and (
            self._has_active_target()
        )
        add_action = Action(FluentIcon.ADD, self._add_target_label())
        add_action.setEnabled(can_add)
        add_action.triggered.connect(lambda: self._try_add_member_to_current(member))
        menu.addAction(add_action)

        is_fixed = self._state.is_fixed_member(member)
        owner = self._state.member_owner(member)
        is_bundled = self._state.bundle_owner(member) is not None
        icon = FluentIcon.UNPIN if is_fixed else FluentIcon.PIN
        action_text = _("移出常显") if is_fixed else _("加入常显")
        action = Action(icon, action_text)
        action.setEnabled(not is_bundled and (is_fixed or owner is None))
        action.triggered.connect(lambda: self._state.toggle_fixed_member(member))
        menu.addAction(action)

        # 打包入口：支持单选预勾选或同节多选直接带入
        selected_members: list[DrawIndexedMember] = []
        for sel_item in section_list.selectedItems():
            sel_call: DrawCall | None = sel_item.data(Qt.ItemDataRole.UserRole)
            if sel_call is None:
                continue
            sm = DrawIndexedMember(
                section=sel_call.section,
                label=sel_call.label or "",
                raw_args=sel_call.raw_args or "",
            )
            if self._state.bundle_owner(sm) is None:
                selected_members.append(sm)
        if not any(member_identity(sm) == member_identity(member) for sm in selected_members):
            if not is_bundled:
                selected_members = [member]
        if selected_members:
            menu.addSeparator()
            bundle_label = (
                _("将选中的 {n} 项打包为组合件…").format(n=len(selected_members))
                if len(selected_members) >= 2
                else _("以此部位创建打包件…")
            )
            bundle_action = Action(FluentIcon.TILES, bundle_label)
            bundle_action.triggered.connect(
                lambda _c=False, pre=list(selected_members): self._create_bundle_dialog(pre)
            )
            menu.addAction(bundle_action)
        menu.exec(section_list.viewport().mapToGlobal(pos), ani=True)

    def _on_document_changed(self, doc: IniDocument | None) -> None:
        source_key = str(doc.path.resolve()).casefold() if doc is not None else None
        if source_key != self._fold_state_source:
            self._section_expanded.clear()
            self._simple_skip_expanded = True
            self.simple_skip_header.setChecked(True)
            self._bundle_expanded = True
            self.bundle_header.setChecked(True)
            self.search_edit.clear()
            self._filter_mode = self.FILTER_ALL
            self.btn_filter_all.setChecked(True)
            self.btn_filter_free.setChecked(False)
            self.btn_filter_fixed.setChecked(False)
        self._fold_state_source = source_key

        self._section_lists.clear()
        self._section_headers.clear()
        while self._sections_layout.count() > 1:
            item = self._sections_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()

        self.btn_add_bundle.setEnabled(doc is not None)
        self.btn_add_skip.setEnabled(doc is not None)
        self._refresh_filter_chip_labels()
        self._refresh_simple_skips()
        self._refresh_bundles()
        if doc is None:
            self.empty_hint.setVisible(True)
            self._apply_filters()
            return
        self.empty_hint.setVisible(False)
        self._section_expanded = {
            name: self._section_expanded.get(name, True)
            for name in doc.sections
        }

        insert_at = 0
        for section_name, calls in doc.sections.items():
            section_list = _DrawCallList()
            section_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            section_list.customContextMenuRequested.connect(
                lambda pos, list_widget=section_list: self._show_part_context_menu(
                    list_widget, pos
                )
            )
            section_list.itemDoubleClicked.connect(self._on_part_double_clicked)
            for call in calls:
                item = QListWidgetItem("")
                item.setData(Qt.ItemDataRole.UserRole, call)
                self._apply_item_state(item, call)
                section_list.addItem(item)
            self._update_section_list_height(section_list)

            expanded = self._section_expanded[section_name]
            header = QToolButton()
            header.setText(f"[{section_name}] · {len(calls)}")
            header.setToolTip(f"[{section_name}]")
            header.setCheckable(True)
            header.setChecked(expanded)
            header.setArrowType(
                Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
            )
            header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            header.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Fixed,
            )
            self._apply_section_header_style(header)

            header.toggled.connect(
                lambda is_expanded, name=section_name: self._set_section_expanded(
                    name, is_expanded
                )
            )
            section_list.setVisible(expanded)
            self._sections_layout.insertWidget(insert_at, header)
            insert_at += 1
            self._sections_layout.insertWidget(insert_at, section_list)
            insert_at += 1
            self._section_lists[section_name] = section_list
            self._section_headers[section_name] = header

        self._apply_filters()
