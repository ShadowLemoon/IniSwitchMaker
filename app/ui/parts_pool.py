"""左栏：部位池。

按 TextureOverride 节折叠展示所有 DrawCall，并在顶部管理可拖入档位矩阵的简单 IB 跳过项。
ini 的打开/拖入由主窗口统一接管。
"""
from __future__ import annotations

from PySide6.QtCore import QMimeData, Qt
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import QHBoxLayout, QListWidgetItem, QVBoxLayout, QWidget
from qfluentwidgets import (
    Action,
    CaptionLabel,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    ListWidget,
    MessageBox,
    PrimaryPushButton,
    RoundMenu,
    ScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    isDarkTheme,
)

from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.models import (
    SIMPLE_SKIP_SECTION_PREFIX,
    DrawCall,
    DrawIndexedMember,
    IniDocument,
    SimpleSkipMember,
)
from app.ui.simple_skip_dialog import SimpleSkipEditDialog
from app.ui.state import AppState

DRAWCALL_MIME = "application/x-iniswitchmaker-drawcall"
SIMPLE_SKIP_MIME = "application/x-iniswitchmaker-simple-skip"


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
        self._sections_container: QWidget | None = None
        self._build_ui()
        self._state.document_changed.connect(self._on_document_changed)
        self._state.groups_changed.connect(self._refresh_all_states)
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

        self.skip_title = SubtitleLabel("")
        self.skip_title.setVisible(False)
        root.addWidget(self.skip_title)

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
        self._sections_layout.addStretch(1)

        self.scroll.setWidget(self._sections_container)
        root.addWidget(self.scroll, 1)

    def retranslate_ui(self) -> None:
        self.title.setText(_("部位池"))
        self.btn_add_skip.setText(_("添加简单跳过 IB"))
        self.skip_title.setText(_("简单跳过 IB"))
        self.empty_hint.setText(_("（尚未加载 ini，可拖入或用左上角按钮选择）"))

    def _managed_set(self) -> set[tuple[str, str, str]]:
        managed: set[tuple[str, str, str]] = set()
        for group in self._state.groups():
            for member in group.members:
                if isinstance(member, DrawIndexedMember):
                    managed.add((member.section, member.label, member.raw_args))
        for member in self._state.fixed_members():
            if isinstance(member, DrawIndexedMember):
                managed.add((member.section, member.label, member.raw_args))
        return managed

    def _apply_item_state(
        self,
        item: QListWidgetItem,
        call: DrawCall,
        managed: set[tuple[str, str, str]],
    ) -> None:
        disabled_color = Qt.lightGray if isDarkTheme() else Qt.gray
        is_managed = (call.section, call.label or "", call.raw_args or "") in managed
        lock = "✓ " if is_managed else ""
        item.setText(f"{lock}{call.label or _('<未命名>')}")
        if is_managed:
            item.setFlags(item.flags() & ~Qt.ItemIsDragEnabled)
            item.setForeground(disabled_color)
        else:
            item.setFlags(item.flags() | Qt.ItemIsDragEnabled)
            item.setData(Qt.ForegroundRole, None)

    def _apply_simple_skip_state(
        self,
        item: QListWidgetItem,
        member: SimpleSkipMember,
    ) -> None:
        is_managed = self._state.is_simple_skip_managed(member)
        lock = "✓ " if is_managed else ""
        item.setText(f"{lock}{member.name}\nhash = {member.hash}")
        if is_managed:
            item.setFlags(item.flags() & ~Qt.ItemIsDragEnabled)
            item.setForeground(Qt.lightGray if isDarkTheme() else Qt.gray)
        else:
            item.setFlags(item.flags() | Qt.ItemIsDragEnabled)
            item.setData(Qt.ForegroundRole, None)

    def _refresh_all_states(self) -> None:
        managed = self._managed_set()
        for section_list in self._section_lists.values():
            for row in range(section_list.count()):
                item = section_list.item(row)
                call = item.data(Qt.UserRole)
                if call is not None:
                    self._apply_item_state(item, call, managed)
        self._refresh_simple_skips()

    def _refresh_simple_skips(self) -> None:
        self.simple_skip_list.clear()
        has_doc = self._state.document() is not None
        members = self._state.simple_skips()
        self.skip_title.setVisible(has_doc)
        self.simple_skip_list.setVisible(has_doc and bool(members))
        for member in members:
            item = QListWidgetItem("")
            item.setData(Qt.UserRole, member)
            self._apply_simple_skip_state(item, member)
            self.simple_skip_list.addItem(item)
        if members:
            self.simple_skip_list.setMaximumHeight(min(180, 52 * len(members) + 8))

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
        pin_icon = FluentIcon.UNPIN if is_fixed else FluentIcon.PIN
        pin_text = _("移出常显") if is_fixed else _("加入常显")
        pin_action = Action(pin_icon, pin_text)
        pin_action.setEnabled(
            is_fixed or not self._state.is_simple_skip_in_group(member)
        )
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
        menu = RoundMenu(parent=section_list)
        icon = FluentIcon.UNPIN if is_fixed else FluentIcon.PIN
        action_text = _("移出常显") if is_fixed else _("加入常显")
        action = Action(icon, action_text)
        action.triggered.connect(lambda: self._state.toggle_fixed_member(member))
        menu.addAction(action)
        menu.exec(section_list.viewport().mapToGlobal(pos), ani=True)

    def _on_document_changed(self, doc: IniDocument | None) -> None:
        for section_list in self._section_lists.values():
            section_list.setParent(None)
            section_list.deleteLater()
        self._section_lists.clear()
        while self._sections_layout.count() > 1:
            item = self._sections_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        self.btn_add_skip.setEnabled(doc is not None)
        self._refresh_simple_skips()
        if doc is None:
            self.empty_hint.setVisible(True)
            return
        self.empty_hint.setVisible(False)

        managed = self._managed_set()
        insert_at = 0
        for section_name, calls in doc.sections.items():
            head = SubtitleLabel(f"[{section_name}]")
            self._sections_layout.insertWidget(insert_at, head)
            insert_at += 1

            section_list = _DrawCallList()
            section_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            section_list.customContextMenuRequested.connect(
                lambda pos, list_widget=section_list: self._show_part_context_menu(
                    list_widget, pos
                )
            )
            section_list.setMaximumHeight(min(220, 28 * len(calls) + 8))
            for call in calls:
                item = QListWidgetItem("")
                item.setData(Qt.UserRole, call)
                self._apply_item_state(item, call, managed)
                section_list.addItem(item)
            self._sections_layout.insertWidget(insert_at, section_list)
            insert_at += 1
            self._section_lists[section_name] = section_list
