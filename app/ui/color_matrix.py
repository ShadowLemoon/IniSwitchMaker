"""独立换色矩阵：行是槽、列是档，默认列不可移动或删除。"""
from __future__ import annotations

from pathlib import PureWindowsPath

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QSizePolicy,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    CaptionLabel,
    FluentIcon,
    MessageBox,
    PushButton,
    RoundMenu,
    TableWidget,
    isDarkTheme,
    qconfig,
    setCustomStyleSheet,
)

from app.core.textures import texture_source_records
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.ui.resource_manager import ResourceManager
from app.ui.texture_pool import TEXTURE_MIME, request_add_texture


def _resource_short_name(name: str) -> str:
    """去掉标准 Resource 前缀，供继承单元紧凑展示。"""
    if name.lower().startswith("resource") and len(name) > len("resource"):
        return name[len("resource"):]
    return name


def _semantic_palette() -> dict[str, tuple[QColor, QColor | None]]:
    dark = isDarkTheme()
    return {
        "error": (
            QColor("#FF7A7A") if dark else QColor("#C42B1C"),
            QColor(232, 17, 35, 36) if dark else QColor(196, 43, 28, 22),
        ),
        "warning": (
            QColor("#FFB946") if dark else QColor("#9D5D00"),
            QColor(255, 185, 70, 32) if dark else QColor(157, 93, 0, 22),
        ),
        "inherit": (
            QColor("#8E8E8E") if dark else QColor("#757575"),
            None,
        ),
    }


class ColorMatrix(QWidget, RetranslatableMixin):
    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state
        self._refreshing = False
        self.setAcceptDrops(True)
        self._build_ui()
        state.groups_changed.connect(self._refresh)
        state.current_group_changed.connect(lambda _: self._refresh())
        state.document_changed.connect(lambda _: self._refresh())
        state.resource_previews_changed.connect(self._refresh)
        qconfig.themeChanged.connect(self._on_theme_changed)
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.hint = CaptionLabel("")
        self.hint.setWordWrap(True)
        self.hint.setMinimumWidth(0)
        self.hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        bar.addWidget(self.hint, 1)
        self.add_button = PushButton(FluentIcon.ADD, "")
        self.add_button.clicked.connect(self._add_stage)
        bar.addWidget(self.add_button)
        root.addLayout(bar)

        self.empty = CaptionLabel("")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.empty.setMinimumWidth(0)
        self.empty.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        root.addWidget(self.empty)

        self.table = TableWidget(self)
        self.table.setBorderVisible(True)
        self.table.setShowGrid(True)
        setCustomStyleSheet(
            self.table,
            "QTableView { gridline-color: rgba(0, 0, 0, 15); border-radius: 8px; }",
            "QTableView { gridline-color: rgba(255, 255, 255, 21); border-radius: 8px; }",
        )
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

        vheader = self.table.verticalHeader()
        vheader.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        vheader.customContextMenuRequested.connect(self._row_menu)
        root.addWidget(self.table, 1)

    def retranslate_ui(self) -> None:
        self.hint.setText(_("默认档可改图；其他档未单独选图时沿用默认。"))
        self.add_button.setText(_("添加档位"))
        self.empty.setText(_("从左侧拖入贴图槽，或右键加入。"))
        self._refresh()

    def _on_theme_changed(self, _theme) -> None:
        self._refresh()

    def _refresh(self):
        group = self.state.current_color_group()
        self._refreshing = True
        try:
            header = self.table.horizontalHeader()
            header.blockSignals(True)
            self.table.setColumnCount(0)
            self.table.setRowCount(0)
            self.add_button.setEnabled(group is not None)
            if group is None:
                self.empty.setVisible(False)
                self.table.setVisible(False)
                return

            self.table.setColumnCount(len(group.stages))
            self.table.setHorizontalHeaderLabels(
                [_("默认"), *[_("档 {n}").format(n=n) for n in range(1, len(group.stages))]]
            )
            self.table.setRowCount(len(group.slots))

            doc = self.state.document()
            slots = {slot.id: slot for slot in (doc.texture_slots if doc else [])}
            resources = {r.name.casefold(): r for r in self.state.resources()}
            records: dict[str, list[str]] = {}
            if doc is not None:
                try:
                    records = texture_source_records(doc.raw_lines)
                except ValueError:
                    records = {}
            saved_records = self.state.texture_sources()
            preview_errors = self.state.resource_preview_errors()
            palette = _semantic_palette()

            for row, identity in enumerate(group.slots):
                if identity not in slots:
                    v_item = QTableWidgetItem(_("失效槽：") + identity)
                    v_item.setForeground(palette["error"][0])
                    v_item.setToolTip(
                        _("源 INI 中已找不到该贴图槽：{id}\n可右键移出本组，或在源 INI 恢复该槽后重新读取来源。").format(
                            id=identity
                        )
                    )
                else:
                    changed = identity in saved_records and saved_records[identity] != records.get(identity)
                    label = slots[identity].name + (_(" · 来源变化（移出重加确认）") if changed else "")
                    v_item = QTableWidgetItem(label)
                    if changed:
                        v_item.setForeground(palette["warning"][0])
                        v_item.setToolTip(
                            _("该贴图槽在源 INI 中的原始来源已变化。\n请右键移出本组后重新加入，以确认最新来源。")
                        )
                    else:
                        v_item.setToolTip(identity)
                self.table.setVerticalHeaderItem(row, v_item)

            for row, identity in enumerate(group.slots):
                for col in range(len(group.stages)):
                    explicit = identity in group.stages[col]
                    effective = group.stages[col].get(identity, group.stages[0].get(identity, ""))
                    resource = resources.get(effective.casefold())
                    short_name = _resource_short_name(effective)
                    if explicit:
                        text = effective
                    else:
                        text = _("沿用默认 ({name})").format(name=short_name) if short_name else _("沿用默认")

                    mode_tip = _("显式选择") if explicit else _("沿用当前默认")
                    severity = ""
                    tooltip_lines = [mode_tip, _("生效资源：{name}").format(name=effective or _("（空）"))]

                    if resource is None:
                        text += _(" · 声明缺失")
                        severity = "error"
                        tooltip_lines.append(_("状态：资源声明缺失（源 INI 与工程资源库均未定义该 Resource）"))
                        tooltip_lines.append(_("提示：点击重新选图，或在资源管理中补登记。"))
                    else:
                        tooltip_lines.append(_("相对路径：{path}").format(path=resource.path))
                        path = (
                            doc.path.parent.joinpath(*PureWindowsPath(resource.path).parts)
                            if doc is not None
                            else PureWindowsPath(resource.path)
                        )
                        if doc is not None and not path.is_file():
                            text += _(" · 文件未见")
                            severity = "warning"
                            tooltip_lines.append(_("状态：文件未见（磁盘路径不存在，但仍可保留配置）"))
                        elif doc is not None and path in preview_errors:
                            err = preview_errors[path]
                            text += " · " + err
                            severity = "warning" if _("暂不能预览") in err or "暂不能预览" in err else "error"
                            tooltip_lines.append(_("预览异常：{error}").format(error=err))
                            tooltip_lines.append(_("提示：无法预览不影响引用与写回。"))
                        elif not explicit:
                            tooltip_lines.append(_("提示：随第 0 列默认档同步变化；点击可为本档单独选图。"))

                    item = QTableWidgetItem(text)
                    item.setToolTip("\n".join(tooltip_lines))

                    if severity:
                        fg, bg = palette[severity]
                        item.setForeground(fg)
                        if bg is not None:
                            item.setBackground(bg)
                    elif not explicit:
                        fg, _bg = palette["inherit"]
                        item.setForeground(fg)
                        font = item.font()
                        font.setItalic(True)
                        item.setFont(font)

                    self.table.setItem(row, col, item)

            for col in range(len(group.stages)):
                self.table.setColumnWidth(col, 200)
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
        dialog = ResourceManager(
            self.state,
            self.window(),
            choose=True,
            current=current,
            allow_inherit=column > 0,
            context=group.name + " / " + identity + " / " + (_("默认") if column == 0 else _("档 {n}").format(n=column)),
        )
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
            inherit.triggered.connect(
                lambda: self.state.set_texture_resource(
                    self.state.current_color_group().slots[index.row()], index.column(), None
                )
            )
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
            box = MessageBox(
                _("移出贴图槽"),
                _("将移除该槽所有档位配置，保存后恢复接管前来源。不删除图片或源资源。"),
                self.window(),
            )
            box.yesButton.setText(_("移出"))
            box.cancelButton.setText(_("取消"))
            if box.exec():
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
        for icon, text, delta, enabled in [
            (FluentIcon.LEFT_ARROW, _("左移"), -1, column > 1),
            (FluentIcon.RIGHT_ARROW, _("右移"), 1, column < len(group.stages) - 1),
        ]:
            action = Action(icon, text)
            action.setEnabled(enabled)
            action.triggered.connect(lambda checked=False, d=delta: self.move_stage(column, column + d))
            menu.addAction(action)
        action = Action(FluentIcon.DELETE, _("删除此档"))

        def delete():
            box = MessageBox(
                _("删除档位"),
                _("将删除档 {n} 的全部换色选择。").format(n=column),
                self.window(),
            )
            box.yesButton.setText(_("删除"))
            box.cancelButton.setText(_("取消"))
            if box.exec():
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
