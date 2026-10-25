"""独立换色矩阵：行是槽、列是档，默认列不可移动或删除。"""
from __future__ import annotations

from pathlib import PureWindowsPath

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QHBoxLayout, QTableWidgetItem, QVBoxLayout, QWidget
from qfluentwidgets import Action, CaptionLabel, FluentIcon, MessageBox, PushButton, RoundMenu, TableWidget

from app.i18n.core import _
from app.ui.resource_manager import ResourceManager
from app.ui.texture_pool import TEXTURE_MIME, request_add_texture


class ColorMatrix(QWidget):
    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state
        self._refreshing = False
        self.setAcceptDrops(True)
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        bar = QHBoxLayout()
        self.hint = CaptionLabel(_("默认档可改图；其他档未单独选图时沿用默认。"))
        self.hint.setWordWrap(True)
        bar.addWidget(self.hint, 1)
        self.add_button = PushButton(_("添加档位"))
        self.add_button.clicked.connect(self._add_stage)
        bar.addWidget(self.add_button)
        root.addLayout(bar)
        self.empty = CaptionLabel(_("从左侧拖入贴图槽，或右键加入。"))
        root.addWidget(self.empty)
        self.table = TableWidget()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setWordWrap(False)
        self.table.cellClicked.connect(self._choose)
        self.table.activated.connect(lambda index: self._choose(index.row(), index.column()))
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._cell_menu)
        header = self.table.horizontalHeader()
        header.setSectionsMovable(True)
        header.sectionMoved.connect(self._column_moved)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._stage_menu)
        self.table.verticalHeader().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.verticalHeader().customContextMenuRequested.connect(self._row_menu)
        root.addWidget(self.table, 1)
        state.groups_changed.connect(self._refresh)
        state.current_group_changed.connect(lambda _: self._refresh())
        state.document_changed.connect(lambda _: self._refresh())
        state.resource_previews_changed.connect(self._refresh)
        self._refresh()

    def _refresh(self):
        group = self.state.current_color_group()
        self._refreshing = True
        try:
            header = self.table.horizontalHeader()
            header.blockSignals(True)
            self.table.setColumnCount(0)
            self.table.setRowCount(0)
            if group is None:
                return
            self.table.setColumnCount(len(group.stages))
            self.table.setHorizontalHeaderLabels([_("默认"), *[_("档 {n}").format(n=n) for n in range(1, len(group.stages))]])
            self.table.setRowCount(len(group.slots))
            slots = {slot.id: slot for slot in (self.state.document().texture_slots if self.state.document() else [])}
            resources = {r.name.casefold(): r for r in self.state.resources()}
            from app.core.textures import texture_source_records
            records = texture_source_records(self.state.document().raw_lines)
            saved_records = self.state.texture_sources()
            labels = []
            for identity in group.slots:
                if identity not in slots:
                    labels.append(_("失效槽：") + identity)
                else:
                    changed = identity in saved_records and saved_records[identity] != records.get(identity)
                    labels.append(slots[identity].name + (_(" · 来源变化（移出重加确认）") if changed else ""))
            self.table.setVerticalHeaderLabels(labels)
            for row, identity in enumerate(group.slots):
                for col in range(len(group.stages)):
                    explicit = identity in group.stages[col]
                    effective = group.stages[col].get(identity, group.stages[0].get(identity, ""))
                    resource = resources.get(effective.casefold())
                    text = effective if explicit else _("沿用默认")
                    if resource is None:
                        text += _(" · 声明缺失")
                    else:
                        path = self.state.document().path.parent.joinpath(*PureWindowsPath(resource.path).parts)
                        if not path.is_file():
                            text += _(" · 文件未见")
                        elif path in self.state.resource_preview_errors():
                            text += " · " + self.state.resource_preview_errors()[path]
                    item = QTableWidgetItem(text)
                    item.setToolTip((_("显式选择") if explicit else _("沿用当前默认")) + "\n" + effective + "\n" + (resource.path if resource else _("资源声明缺失")))
                    self.table.setItem(row, col, item)
            for col in range(len(group.stages)):
                self.table.setColumnWidth(col, 180)
            self.empty.setVisible(not group.slots)
            self.table.setVisible(bool(group.slots))
        finally:
            self.table.horizontalHeader().blockSignals(False)
            self._refreshing = False

    def _add_stage(self):
        group = self.state.current_color_group()
        if group:
            group.stages.append({})
            self.state.notify_group_mutated()

    def _choose(self, row, column):
        group = self.state.current_color_group()
        if group is None or not (0 <= row < len(group.slots) and 0 <= column < len(group.stages)):
            return
        identity = group.slots[row]
        current = group.stages[column].get(identity, group.stages[0].get(identity, ""))
        dialog = ResourceManager(self.state, self.window(), choose=True, current=current, allow_inherit=column > 0, context=group.name + " / " + identity + " / " + (_("默认") if column == 0 else _("档 {n}").format(n=column)))
        if dialog.exec():
            self.state.set_texture_resource(identity, column, None if dialog.inherit else dialog.selection)
        dialog.deleteLater()

    def _cell_menu(self, position):
        index = self.table.indexAt(position)
        if not index.isValid():
            return
        menu = RoundMenu(parent=self.table)
        select = Action(FluentIcon.EDIT, _("改默认图") if index.column() == 0 else _("选择资源"))
        select.triggered.connect(lambda: self._choose(index.row(), index.column()))
        menu.addAction(select)
        if index.column() > 0:
            inherit = Action(FluentIcon.RETURN, _("改为沿用默认"))
            inherit.triggered.connect(lambda: self.state.set_texture_resource(self.state.current_color_group().slots[index.row()], index.column(), None))
            menu.addAction(inherit)
        menu.exec(self.table.viewport().mapToGlobal(position))

    def _row_menu(self, position):
        row = self.table.verticalHeader().logicalIndexAt(position)
        group = self.state.current_color_group()
        if group is None or not (0 <= row < len(group.slots)):
            return
        menu = RoundMenu(parent=self.table)
        action = Action(FluentIcon.REMOVE, _("移出本组"))
        def remove():
            if MessageBox(_("移出贴图槽"), _("将移除该槽所有档位配置，保存后恢复接管前来源。不删除图片或源资源。"), self.window()).exec():
                self.state.remove_texture_slot(group.slots[row])
        action.triggered.connect(remove)
        menu.addAction(action)
        menu.exec(self.table.verticalHeader().mapToGlobal(position))

    def move_stage(self, source, target):
        group = self.state.current_color_group()
        if group is None or source <= 0 or target <= 0 or source >= len(group.stages) or target >= len(group.stages):
            return
        group.stages.insert(target, group.stages.pop(source))
        self.state.notify_group_mutated()

    def _column_moved(self, logical, old, new):
        if self._refreshing:
            return
        if old == 0 or new == 0:
            self._refresh()
            return
        self.move_stage(old, new)

    def _stage_menu(self, position):
        column = self.table.horizontalHeader().logicalIndexAt(position)
        group = self.state.current_color_group()
        if group is None or column <= 0:
            return
        menu = RoundMenu(parent=self.table)
        for text, delta, enabled in [(_("左移"), -1, column > 1), (_("右移"), 1, column < len(group.stages) - 1)]:
            action = Action(FluentIcon.MOVE, text)
            action.setEnabled(enabled)
            action.triggered.connect(lambda checked=False, d=delta: self.move_stage(column, column + d))
            menu.addAction(action)
        action = Action(FluentIcon.DELETE, _("删除此档"))
        def delete():
            if MessageBox(_("删除档位"), _("将删除档 {n} 的全部换色选择。").format(n=column), self.window()).exec():
                del group.stages[column]
                self.state.notify_group_mutated()
        action.triggered.connect(delete)
        menu.addAction(action)
        menu.exec(self.table.horizontalHeader().mapToGlobal(position))

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(TEXTURE_MIME) and self.state.current_color_group() is not None:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasFormat(TEXTURE_MIME):
            try:
                identity = bytes(event.mimeData().data(TEXTURE_MIME)).decode("utf-8")
            except UnicodeError:
                event.ignore()
                return
            request_add_texture(self.state, identity, self.window())
            event.acceptProposedAction()
