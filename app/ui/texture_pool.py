"""贴图槽池；普通部位池与此组件经 AppState 选择整栏切换。"""
from __future__ import annotations

import hashlib

from PySide6.QtCore import QMimeData, Qt, Signal
from PySide6.QtGui import QColor, QDrag
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QTreeWidgetItem, QVBoxLayout, QWidget
from qfluentwidgets import (
    Action,
    CaptionLabel,
    ComboBox,
    FluentIcon,
    InfoBarPosition,
    MessageBox,
    MessageBoxBase,
    PushButton,
    RoundMenu,
    SearchLineEdit,
    StrongBodyLabel,
    SubtitleLabel,
    TreeWidget,
    isDarkTheme,
    qconfig,
)

from app.core.textures import texture_source_records
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.ui.info_bar import InfoBar
from app.ui.resource_manager import ResourceManager

TEXTURE_MIME = "application/x-iswm-texture-slot"
_HASH_CATEGORY_KEY = "__hash__"


def request_add_texture(state, identity, parent):
    doc = state.document()
    slot = next((s for s in doc.texture_slots if s.id == identity), None) if doc else None
    if slot is None:
        return
    owner = state.texture_owner(identity)
    if owner or slot.reason or state.current_color_group() is None:
        InfoBar.warning(
            title=_("不能加入"),
            content=slot.reason or (_("已属于换色组：") + owner.name if owner else _("请先选择换色组")),
            parent=parent,
        )
        return
    if any(s.commented for s in slot.sources):
        confirm = MessageBox(
            _("启用贴图槽"),
            _("此槽目前被注释；加入并保存后将启用。取消不改变原文。"),
            parent,
        )
        confirm.yesButton.setText(_("启用并加入"))
        confirm.cancelButton.setText(_("取消"))
        if not confirm.exec():
            return
    default = None
    if len(slot.defaults) > 1:
        box = MessageBoxBase(parent)
        box.viewLayout.addWidget(SubtitleLabel(_("选择默认图")))
        label = CaptionLabel(_("同一 hash 的来源指向不同资源，必须明确选择，不会自动采用第一张。"))
        label.setWordWrap(True)
        box.viewLayout.addWidget(label)
        combo = ComboBox()
        for source in slot.sources:
            combo.addItem(source.section + " → " + source.resource)
        combo.setCurrentIndex(-1)
        box.viewLayout.addWidget(combo)
        box.yesButton.setText(_("确定"))
        box.cancelButton.setText(_("取消"))
        box.yesButton.setEnabled(False)
        combo.currentIndexChanged.connect(lambda index: box.yesButton.setEnabled(index >= 0))
        if not box.exec():
            return
        default = slot.sources[combo.currentIndex()].resource
    try:
        state.add_texture_slot(identity, default)
    except ValueError as exc:
        InfoBar.warning(title=_("不能加入"), content=str(exc), parent=parent)


def _status_color(kind: str) -> QColor | None:
    dark = isDarkTheme()
    palette = {
        "readonly": QColor("#F48771") if dark else QColor("#C42B1C"),
        "changed": QColor("#FFB946") if dark else QColor("#9D5D00"),
        "conflict": QColor("#FFB946") if dark else QColor("#9D5D00"),
        "commented": QColor("#D7A86E") if dark else QColor("#8A5A19"),
        "merged": QColor("#6CC4FF") if dark else QColor("#0067C0"),
        "owned": QColor("#8E8E8E") if dark else QColor("#767676"),
        "alias": QColor("#9A9A9A") if dark else QColor("#666666"),
    }
    return palette.get(kind)


class _TextureTree(TreeWidget):
    def startDrag(self, supported):
        item = self.currentItem()
        identity = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if not identity or not (item.flags() & Qt.ItemFlag.ItemIsDragEnabled):
            return
        data = QMimeData()
        data.setData(TEXTURE_MIME, identity.encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(data)
        drag.exec(Qt.DropAction.CopyAction)


class TexturePool(QWidget, RetranslatableMixin):
    refresh_requested = Signal()

    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state
        self._path = None
        self._expanded: dict[str, bool] = {}
        self._build_ui()
        state.document_changed.connect(self._document)
        state.groups_changed.connect(self._refresh)
        qconfig.themeChanged.connect(self._on_theme_changed)
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        self.title = StrongBodyLabel("")
        root.addWidget(self.title)

        action_bar = QHBoxLayout()
        action_bar.setSpacing(6)
        self.btn_manage = PushButton(FluentIcon.PHOTO, "")
        self.btn_manage.setMinimumWidth(0)
        self.btn_manage.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.btn_manage.clicked.connect(self._manage_resources)
        action_bar.addWidget(self.btn_manage, 1)
        self.btn_refresh = PushButton(FluentIcon.SYNC, "")
        self.btn_refresh.setMinimumWidth(0)
        self.btn_refresh.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.btn_refresh.clicked.connect(self._on_refresh_clicked)
        action_bar.addWidget(self.btn_refresh, 1)
        root.addLayout(action_bar)

        self.search = SearchLineEdit()
        self.search.setMinimumWidth(0)
        self.search.textChanged.connect(self._refresh)
        root.addWidget(self.search)

        fold_bar = QHBoxLayout()
        fold_bar.setSpacing(6)
        self.btn_collapse_all = PushButton(FluentIcon.UP, "")
        self.btn_collapse_all.setMinimumWidth(0)
        self.btn_collapse_all.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.btn_collapse_all.clicked.connect(self.tree_collapse_all)
        fold_bar.addWidget(self.btn_collapse_all, 1)
        self.btn_expand_all = PushButton(FluentIcon.DOWN, "")
        self.btn_expand_all.setMinimumWidth(0)
        self.btn_expand_all.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.btn_expand_all.clicked.connect(self.tree_expand_all)
        fold_bar.addWidget(self.btn_expand_all, 1)
        root.addLayout(fold_bar)

        self.hint = CaptionLabel("")
        self.hint.setWordWrap(True)
        self.hint.setMinimumWidth(0)
        self.hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        root.addWidget(self.hint)

        self.tree = _TextureTree()
        self.tree.setHeaderHidden(True)
        self.tree.setDragEnabled(True)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.tree.itemDoubleClicked.connect(lambda item, col: self._add(item))
        root.addWidget(self.tree, 1)

    def retranslate_ui(self) -> None:
        self.title.setText(_("贴图池"))
        self.btn_manage.setText(_("管理资源"))
        self.btn_refresh.setText(_("重新读取来源"))
        self.search.setPlaceholderText(_("搜索槽名、来源、hash 或资源"))
        self.btn_collapse_all.setText(_("全部收起"))
        self.btn_expand_all.setText(_("全部展开"))
        self._refresh()

    def tree_collapse_all(self) -> None:
        self.tree.collapseAll()

    def tree_expand_all(self) -> None:
        self.tree.expandAll()

    def _on_theme_changed(self, _theme) -> None:
        self._refresh()

    def _on_refresh_clicked(self) -> None:
        doc = self.state.document()
        unchanged = False
        if doc is not None and doc.path.is_file():
            try:
                disk_sha = hashlib.sha256(doc.path.read_bytes()).hexdigest()
                unchanged = disk_sha == doc.source_sha256
            except OSError:
                unchanged = False
        self.refresh_requested.emit()
        if unchanged and self.state.document() is doc:
            InfoBar.info(
                title=_("已是最新"),
                content=_("源 INI 文件自上次读取以来没有变化。"),
                parent=self.window(),
                position=InfoBarPosition.TOP,
                duration=2500,
            )

    def _manage_resources(self):
        if self.state.document() is None:
            return
        dialog = ResourceManager(self.state, self.window())
        dialog.exec()
        dialog.deleteLater()

    def _document(self, doc):
        path = str(doc.path.resolve()) if doc else None
        if path != self._path:
            self._path = path
            self._expanded.clear()
            self.tree.clear()
            self.search.clear()
        self._refresh()

    def _refresh(self):
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            key = top.data(0, Qt.ItemDataRole.UserRole + 1)
            if key is not None:
                self._expanded[key] = top.isExpanded()
        scroll = self.tree.verticalScrollBar().value()
        self.tree.clear()
        doc = self.state.document()
        has_doc = doc is not None
        self.btn_manage.setEnabled(has_doc)
        self.btn_refresh.setEnabled(has_doc)

        parents: dict[str, tuple[str, QTreeWidgetItem]] = {}
        query = self.search.text().casefold()
        slots = doc.texture_slots if doc else []
        records: dict[str, list[str]] = {}
        if doc is not None:
            try:
                records = texture_source_records(doc.raw_lines)
            except ValueError:
                records = {}
        saved_records = self.state.texture_sources()

        for slot in slots:
            source_text = "\n".join(s.section + " → " + s.resource for s in slot.sources)
            if query not in (slot.name + " " + slot.id + " " + source_text).casefold():
                continue
            cat_key = _HASH_CATEGORY_KEY if slot.kind == "hash" else slot.sources[0].section
            cat_label = _("独立 hash 槽") if slot.kind == "hash" else slot.sources[0].section
            if cat_key not in parents:
                parent = QTreeWidgetItem([cat_label])
                parent.setData(0, Qt.ItemDataRole.UserRole + 1, cat_key)
                self.tree.addTopLevelItem(parent)
                parent.setExpanded(self._expanded.get(cat_key, True))
                parents[cat_key] = (cat_label, parent)

            owner = self.state.texture_owner(slot.id)
            merged = len(slot.sources) > 1
            conflict = len(slot.defaults) > 1
            commented = any(s.commented for s in slot.sources)
            changed = slot.id in saved_records and saved_records[slot.id] != records.get(slot.id)

            tags: list[str] = []
            if merged:
                tags.append(_("合并 {n} 来源").format(n=len(slot.sources)))
            if slot.reason:
                tags.append(_("只读"))
            elif owner is not None:
                tags.append(_("已加入：{name}").format(name=owner.name))
            elif conflict:
                tags.append(_("默认冲突"))
            elif commented:
                tags.append(_("未生效"))
            else:
                tags.append(_("未接管"))
            if changed:
                tags.append(_("来源变化"))

            badge_text = " ".join(f"[{tag}]" for tag in tags)
            second_line = " / ".join(slot.defaults) + " · " + badge_text
            if slot.reason:
                second_line += " · " + slot.reason
            item = QTreeWidgetItem([slot.name + "\n" + second_line])
            item.setData(0, Qt.ItemDataRole.UserRole, slot.id)

            tooltip_lines = [slot.id, source_text]
            if merged:
                tooltip_lines.append(_("共 {n} 处同 hash 来源合并为此槽").format(n=len(slot.sources)))
            if conflict:
                tooltip_lines.append(_("存在默认图冲突：加入时须明确选择默认资源"))
            if commented:
                tooltip_lines.append(_("包含已注释来源：加入并保存后将启用"))
            if changed:
                tooltip_lines.append(_("来源已发生变化：请在矩阵中移出后重新加入以确认"))
            if slot.reason:
                tooltip_lines.append(_("只读原因：{reason}").format(reason=slot.reason))
            item.setToolTip(0, "\n".join(tooltip_lines))

            flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            if not slot.reason and owner is None:
                flags |= Qt.ItemFlag.ItemIsDragEnabled
            item.setFlags(flags)

            color_kind = ""
            if slot.reason:
                color_kind = "readonly"
            elif changed:
                color_kind = "changed"
            elif owner is not None:
                color_kind = "owned"
            elif conflict:
                color_kind = "conflict"
            elif commented:
                color_kind = "commented"
            elif merged:
                color_kind = "merged"
            color = _status_color(color_kind)
            if color is not None:
                item.setForeground(0, color)

            parents[cat_key][1].addChild(item)
            if merged:
                alias_color = _status_color("alias")
                for source in slot.sources:
                    suffix = _("（已注释）") if source.commented else ""
                    alias = QTreeWidgetItem([f"↳ {source.section} → {source.resource}{suffix}"])
                    alias.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                    if alias_color is not None:
                        alias.setForeground(0, alias_color)
                    item.addChild(alias)

        for cat_label, item in parents.values():
            item.setText(0, _("{name}（{count}）").format(name=cat_label, count=item.childCount()))

        has_items = self.tree.topLevelItemCount() > 0
        self.btn_collapse_all.setEnabled(has_items)
        self.btn_expand_all.setEnabled(has_items)
        self.hint.setText(
            _("拖入右侧换色矩阵，或右键加入。来源不是部件绑定。")
            if slots
            else _("未发现可识别的贴图槽；可打开资源管理。登记资源不会自动新造槽。")
        )
        self.tree.verticalScrollBar().setValue(scroll)

    def _add(self, item):
        identity = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if identity:
            request_add_texture(self.state, identity, self.window())

    def _menu(self, position):
        item = self.tree.itemAt(position)
        if not item or not item.data(0, Qt.ItemDataRole.UserRole):
            return
        doc = self.state.document()
        if doc is None:
            return
        menu = RoundMenu(parent=self.tree)
        action = Action(FluentIcon.ADD, _("加入当前换色组"))
        identity = item.data(0, Qt.ItemDataRole.UserRole)
        slot = next((s for s in doc.texture_slots if s.id == identity), None)
        if slot is None:
            return
        action.setEnabled(
            not slot.reason
            and self.state.texture_owner(identity) is None
            and self.state.current_color_group() is not None
        )
        action.triggered.connect(lambda: self._add(item))
        menu.addAction(action)
        menu.exec(self.tree.viewport().mapToGlobal(position))
