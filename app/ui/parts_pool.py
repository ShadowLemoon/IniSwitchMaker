"""左栏：部位池。

按 TextureOverride 节折叠展示所有 DrawCall，并在顶部管理可拖入档位矩阵的简单 IB 跳过项。
ini 的打开/拖入由主窗口统一接管。
"""
from __future__ import annotations

from PySide6.QtCore import QMimeData, Qt
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import (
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
    CaptionLabel,
    FluentIcon,
    InfoBarPosition,
    ListWidget,
    MessageBox,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    ScrollArea,
    StrongBodyLabel,
    isDarkTheme,
    qconfig,
)

from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.models import (
    SIMPLE_SKIP_SECTION_PREFIX,
    DrawCall,
    DrawIndexedMember,
    IniDocument,
    SimpleSkipMember,
    member_identity,
)
from app.ui.info_bar import InfoBar
from app.ui.simple_skip_dialog import SimpleSkipEditDialog
from app.ui.state import AppState

DRAWCALL_MIME = "application/x-iniswitchmaker-drawcall"
SIMPLE_SKIP_MIME = "application/x-iniswitchmaker-simple-skip"
MAX_VISIBLE_PART_ROWS = 6


class _DrawCallList(ListWidget):
    """单个 TextureOverride 节内的 drawcall 列表，支持拖出。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setSelectionMode(ListWidget.SingleSelection)
        self.setSizeAdjustPolicy(ListWidget.AdjustToContents)
        self.setVerticalScrollMode(ListWidget.ScrollPerPixel)

    def startDrag(self, _supportedActions) -> None:  # noqa: N802
        item = self.currentItem()
        if item is None or not (item.flags() & Qt.ItemIsDragEnabled):
            return
        dc: DrawCall | None = item.data(Qt.UserRole)
        if dc is None:
            return
        mime = QMimeData()
        payload = f"{dc.section}\t{dc.label or ''}\t{dc.raw_args or ''}"
        mime.setData(DRAWCALL_MIME, payload.encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.CopyAction)


class _SimpleSkipList(ListWidget):
    """简单跳过项列表，拖拽载荷为 section + hash。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setSelectionMode(ListWidget.SingleSelection)
        self.setSizeAdjustPolicy(ListWidget.AdjustToContents)
        self.setVerticalScrollMode(ListWidget.ScrollPerPixel)

    def startDrag(self, _supportedActions) -> None:
        item = self.currentItem()
        if item is None or not (item.flags() & Qt.ItemIsDragEnabled):
            return
        member: SimpleSkipMember | None = item.data(Qt.UserRole)
        if member is None:
            return
        mime = QMimeData()
        mime.setData(
            SIMPLE_SKIP_MIME,
            f"{member.section}\t{member.hash}".encode(),
        )
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.CopyAction)


class PartsPool(QWidget, RetranslatableMixin):
    """左栏入口。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self._section_lists: dict[str, _DrawCallList] = {}
        self._section_headers: dict[str, QToolButton] = {}
        self._section_expanded: dict[str, bool] = {}
        self._simple_skip_expanded = True
        self._fold_state_source: str | None = None
        self._sections_container: QWidget | None = None
        self._filter_active: bool = False
        self._build_ui()
        self._state.document_changed.connect(self._on_document_changed)
        self._state.groups_changed.connect(self._refresh_all_states)
        self._state.current_group_changed.connect(lambda _i: self._refresh_all_states())
        self._state.current_slot_changed.connect(lambda _i: self._refresh_all_states())
        qconfig.themeChanged.connect(self._on_theme_changed)
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        title_bar = QHBoxLayout()
        self.title = StrongBodyLabel("")
        title_bar.addWidget(self.title)
        title_bar.addStretch(1)
        self.btn_add_skip = PrimaryPushButton(FluentIcon.ADD, "")
        self.btn_add_skip.setEnabled(False)
        self.btn_add_skip.clicked.connect(self._add_simple_skip)
        title_bar.addWidget(self.btn_add_skip)
        root.addLayout(title_bar)

        fold_bar = QHBoxLayout()
        fold_bar.setSpacing(8)
        self.btn_collapse_all = PushButton(FluentIcon.UP, "")
        self.btn_collapse_all.setEnabled(False)
        self.btn_collapse_all.clicked.connect(self._collapse_all_sections)
        fold_bar.addWidget(self.btn_collapse_all, 1)
        self.btn_expand_all = PushButton(FluentIcon.DOWN, "")
        self.btn_expand_all.setEnabled(False)
        self.btn_expand_all.clicked.connect(self._expand_all_sections)
        fold_bar.addWidget(self.btn_expand_all, 1)
        root.addLayout(fold_bar)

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
        self.simple_skip_list.itemDoubleClicked.connect(self._edit_simple_skip_item)
        root.addWidget(self.simple_skip_list)

        self.empty_hint = CaptionLabel("")
        self.empty_hint.setAlignment(Qt.AlignCenter)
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

    def retranslate_ui(self) -> None:
        self.title.setText(_("部位池"))
        self.btn_add_skip.setText(_("添加简单跳过 IB"))
        self.btn_collapse_all.setText(_("全部收起"))
        self.btn_expand_all.setText(_("全部展开"))
        self._refresh_simple_skip_header()
        self.empty_hint.setText(_("（尚未加载 ini，可拖入或用左上角按钮选择）"))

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
        for header in self._section_headers.values():
            self._apply_section_header_style(header)

    @staticmethod
    def _update_section_list_height(section_list: _DrawCallList) -> None:
        # 只统计可见行：候选过滤隐藏的行不计入高度，避免留下大段空白。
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

    def _refresh_simple_skip_header(self) -> None:
        count = len(self._state.simple_skips())
        self.simple_skip_header.setText(
            _("简单跳过 IB · {count}").format(count=count)
        )

    def _refresh_fold_buttons(self) -> None:
        has_groups = bool(self._section_headers) or self.simple_skip_header.isVisible()
        self.btn_collapse_all.setEnabled(has_groups)
        self.btn_expand_all.setEnabled(has_groups)

    def _set_simple_skip_expanded(self, expanded: bool) -> None:
        self._simple_skip_expanded = expanded
        has_members = (
            self._state.document() is not None
            and bool(self._state.simple_skips())
        )
        self.simple_skip_list.setVisible(has_members and expanded)
        self.simple_skip_header.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )

    def _set_section_expanded(self, section_name: str, expanded: bool) -> None:
        self._section_expanded[section_name] = expanded
        section_list = self._section_lists.get(section_name)
        if section_list is not None:
            section_list.setVisible(expanded)
        header = self._section_headers.get(section_name)
        if header is not None:
            header.setArrowType(
                Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
            )

    def _collapse_all_sections(self) -> None:
        if self.simple_skip_header.isVisible():
            self.simple_skip_header.setChecked(False)
        for header in self._section_headers.values():
            header.setChecked(False)

    def _expand_all_sections(self) -> None:
        if self.simple_skip_header.isVisible():
            self.simple_skip_header.setChecked(True)
        for header in self._section_headers.values():
            header.setChecked(True)

    def _on_theme_changed(self, _theme) -> None:
        self._refresh_section_header_styles()
        self._refresh_section_list_heights()
        self._refresh_all_states()

    def _apply_item_state(
        self,
        item: QListWidgetItem,
        call: DrawCall,
    ) -> None:
        disabled_color = Qt.lightGray if isDarkTheme() else Qt.gray
        member = DrawIndexedMember(
            section=call.section,
            label=call.label or "",
            raw_args=call.raw_args or "",
        )
        is_managed = self._state.is_managed_in_current_mount(member)
        is_candidate = self._state.is_candidate_member(member)
        lock = "✓ " if is_managed else ""
        item.setText(f"{lock}{call.label or _('<未命名>')}")
        if is_managed:
            item.setFlags(item.flags() & ~Qt.ItemIsDragEnabled)
            item.setForeground(disabled_color)
            item.setToolTip("")
        elif not is_candidate:
            # 子挂载点下非候选成员：置灰禁拖，提示父档未勾选
            item.setFlags(item.flags() & ~Qt.ItemIsDragEnabled)
            item.setForeground(disabled_color)
            item.setToolTip(_("该部位不在当前挂载点的候选池中。\n请先在父档勾选后再加入子组。"))
        else:
            item.setFlags(item.flags() | Qt.ItemIsDragEnabled)
            item.setData(Qt.ForegroundRole, None)
            item.setToolTip("")

    def _apply_simple_skip_state(
        self,
        item: QListWidgetItem,
        member: SimpleSkipMember,
    ) -> None:
        is_managed = self._state.is_managed_in_current_mount(member)
        is_candidate = self._state.is_candidate_member(member)
        lock = "✓ " if is_managed else ""
        item.setText(f"{lock}{member.name}\nhash = {member.hash}")
        if is_managed:
            item.setFlags(item.flags() & ~Qt.ItemIsDragEnabled)
            item.setForeground(Qt.lightGray if isDarkTheme() else Qt.gray)
            item.setToolTip("")
        elif not is_candidate:
            item.setFlags(item.flags() & ~Qt.ItemIsDragEnabled)
            item.setForeground(Qt.lightGray if isDarkTheme() else Qt.gray)
            item.setToolTip(_("该跳过项不在当前挂载点的候选池中。\n请先在父档勾选后再加入子组。"))
        else:
            item.setFlags(item.flags() | Qt.ItemIsDragEnabled)
            item.setData(Qt.ForegroundRole, None)
            item.setToolTip("")

    def _refresh_all_states(self) -> None:
        for section_list in self._section_lists.values():
            for row in range(section_list.count()):
                item = section_list.item(row)
                call = item.data(Qt.UserRole)
                if call is not None:
                    self._apply_item_state(item, call)
        self._refresh_simple_skips()
        self._apply_candidate_filter()

    def _apply_candidate_filter(self) -> None:
        """按当前挂载点的候选池过滤左栏普通部位节。

        根组挂载点显示全部部位；子挂载点只显示对应父档已勾选的成员——
        非候选行用 setRowHidden 从布局移除（不是置灰），某节无任何候选行时
        标题与列表一并隐藏。

        用 _filter_active 记录「当前是否处于子组过滤状态」：根组首次显示
        不做任何 setVisible（避免无谓布局请求）；只有从子组过滤切回根组时才
        恢复之前被隐藏的节与行。
        """
        group = self._state.current_group()
        parent = self._state.parent_of(group) if group is not None else None
        if group is None or parent is None:
            if not self._filter_active:
                return
            # 恢复全部显示（展开状态跟随折叠按钮）
            self._filter_active = False
            for section_name, header in self._section_headers.items():
                header.setVisible(True)
                section_list = self._section_lists.get(section_name)
                if section_list is not None:
                    for row in range(section_list.count()):
                        if section_list.isRowHidden(row):
                            section_list.setRowHidden(row, False)
                    self._update_section_list_height(section_list)
                    target = self._section_expanded.get(section_name, True)
                    if section_list.isVisible() != target:
                        section_list.setVisible(target)
            return

        self._filter_active = True
        candidates = self._state.candidate_members()
        candidate_ids = {member_identity(m) for m in candidates}
        for section_name, header in self._section_headers.items():
            section_list = self._section_lists.get(section_name)
            has_candidate = False
            if section_list is not None:
                for row in range(section_list.count()):
                    item = section_list.item(row)
                    call = item.data(Qt.UserRole)
                    if call is None:
                        continue
                    member = DrawIndexedMember(
                        section=call.section,
                        label=call.label or "",
                        raw_args=call.raw_args or "",
                    )
                    is_candidate = member_identity(member) in candidate_ids
                    section_list.setRowHidden(row, not is_candidate)
                    if is_candidate:
                        has_candidate = True
                self._update_section_list_height(section_list)
            if has_candidate != header.isVisible():
                header.setVisible(has_candidate)
            if section_list is None:
                continue
            target = has_candidate and self._section_expanded.get(section_name, True)
            if section_list.isVisible() != target:
                section_list.setVisible(target)

    def _refresh_simple_skips(self) -> None:
        self.simple_skip_list.clear()
        has_doc = self._state.document() is not None
        members = self._state.simple_skips()
        has_members = has_doc and bool(members)
        self._refresh_simple_skip_header()
        self.simple_skip_header.setVisible(has_members)
        for member in members:
            item = QListWidgetItem("")
            item.setData(Qt.UserRole, member)
            self._apply_simple_skip_state(item, member)
            self.simple_skip_list.addItem(item)
        if members:
            self.simple_skip_list.setMaximumHeight(min(180, 52 * len(members) + 8))
        self.simple_skip_list.setVisible(has_members and self._simple_skip_expanded)
        self.simple_skip_header.setArrowType(
            Qt.ArrowType.DownArrow
            if self._simple_skip_expanded
            else Qt.ArrowType.RightArrow
        )
        self._refresh_fold_buttons()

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
        while True:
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
        member: SimpleSkipMember | None = item.data(Qt.UserRole)
        if member is None:
            return
        section = member.section
        hash_value = member.hash
        while True:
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
        member: SimpleSkipMember | None = item.data(Qt.UserRole)
        if member is None:
            return
        menu = RoundMenu(parent=self.simple_skip_list)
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
        call: DrawCall | None = item.data(Qt.UserRole)
        if call is None:
            return
        member = DrawIndexedMember(
            section=call.section,
            label=call.label or "",
            raw_args=call.raw_args or "",
        )
        is_fixed = self._state.is_fixed_member(member)
        owner = self._state.member_owner(member)
        menu = RoundMenu(parent=section_list)
        icon = FluentIcon.UNPIN if is_fixed else FluentIcon.PIN
        action_text = _("移出常显") if is_fixed else _("加入常显")
        action = Action(icon, action_text)
        action.setEnabled(is_fixed or owner is None)
        action.triggered.connect(lambda: self._state.toggle_fixed_member(member))
        menu.addAction(action)
        menu.exec(section_list.viewport().mapToGlobal(pos), ani=True)

    def _on_document_changed(self, doc: IniDocument | None) -> None:
        source_key = str(doc.path.resolve()).casefold() if doc is not None else None
        if source_key != self._fold_state_source:
            self._section_expanded.clear()
            self._simple_skip_expanded = True
            self.simple_skip_header.setChecked(True)
            self._filter_active = False
        self._fold_state_source = source_key

        self._section_lists.clear()
        self._section_headers.clear()
        while self._sections_layout.count() > 1:
            item = self._sections_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()

        self.btn_add_skip.setEnabled(doc is not None)
        self._refresh_simple_skips()
        if doc is None:
            self.empty_hint.setVisible(True)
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
            for call in calls:
                item = QListWidgetItem("")
                item.setData(Qt.UserRole, call)
                self._apply_item_state(item, call)
                section_list.addItem(item)
            self._update_section_list_height(section_list)

            expanded = self._section_expanded[section_name]
            header = QToolButton()
            header.setText(f"[{section_name}] · {len(calls)}")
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
        self._refresh_fold_buttons()
        # 同路径文档刷新（如保存后重新解析）会重建所有行；当前仍选中子组时，
        # 必须把候选池过滤重放到新控件，不能只保留 _filter_active 标志。
        self._apply_candidate_filter()
