"""贴图槽池；普通部位池与此组件经 AppState 选择整栏切换。"""
from __future__ import annotations

from PySide6.QtCore import QMimeData, Qt, Signal
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import QHBoxLayout, QTreeWidgetItem, QVBoxLayout, QWidget
from qfluentwidgets import Action, CaptionLabel, ComboBox, FluentIcon, LineEdit, MessageBox, MessageBoxBase, PushButton, RoundMenu, StrongBodyLabel, SubtitleLabel, TreeWidget

from app.i18n.core import _
from app.ui.info_bar import InfoBar
from app.ui.resource_manager import ResourceManager

TEXTURE_MIME = "application/x-iswm-texture-slot"


def request_add_texture(state, identity, parent):
    doc = state.document()
    slot = next((s for s in doc.texture_slots if s.id == identity), None) if doc else None
    if slot is None:
        return
    owner = state.texture_owner(identity)
    if owner or slot.reason or state.current_color_group() is None:
        InfoBar.warning(title=_("不能加入"), content=slot.reason or (_("已属于换色组：") + owner.name if owner else _("请先选择换色组")), parent=parent)
        return
    if any(s.commented for s in slot.sources):
        if not MessageBox(_("启用贴图槽"), _("此槽目前被注释；加入并保存后将启用。取消不改变原文。"), parent).exec():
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
        box.yesButton.setEnabled(False)
        combo.currentIndexChanged.connect(lambda index: box.yesButton.setEnabled(index >= 0))
        if not box.exec():
            return
        default = slot.sources[combo.currentIndex()].resource
    try:
        state.add_texture_slot(identity, default)
    except ValueError as exc:
        InfoBar.warning(title=_("不能加入"), content=str(exc), parent=parent)


class _TextureTree(TreeWidget):
    def startDrag(self, supported):
        item = self.currentItem()
        identity = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if not identity or not item.flags() & Qt.ItemFlag.ItemIsDragEnabled:
            return
        data = QMimeData()
        data.setData(TEXTURE_MIME, identity.encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(data)
        drag.exec(Qt.DropAction.CopyAction)


class TexturePool(QWidget):
    refresh_requested = Signal()

    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state
        self._path = None
        self._expanded: dict[str, bool] = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.addWidget(StrongBodyLabel(_("贴图池")))
        manage = PushButton(_("管理资源"))
        manage.clicked.connect(self._manage_resources)
        root.addWidget(manage)
        refresh = PushButton(_("重新读取来源"))
        refresh.clicked.connect(self.refresh_requested.emit)
        root.addWidget(refresh)
        self.search = LineEdit()
        self.search.setPlaceholderText(_("搜索槽名、来源、hash 或资源"))
        self.search.textChanged.connect(self._refresh)
        root.addWidget(self.search)
        bar = QHBoxLayout()
        for text, expanded in [(_("全部展开"), True), (_("全部收起"), False)]:
            button = PushButton(text)
            button.clicked.connect(lambda checked=False, value=expanded: self.tree.expandAll() if value else self.tree.collapseAll())
            bar.addWidget(button)
        root.addLayout(bar)
        self.hint = CaptionLabel(_("拖入右侧换色矩阵，或右键加入。来源不是部件绑定。"))
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)
        self.tree = _TextureTree()
        self.tree.setHeaderHidden(True)
        self.tree.setDragEnabled(True)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.tree.itemDoubleClicked.connect(lambda item, col: self._add(item))
        root.addWidget(self.tree, 1)
        state.document_changed.connect(self._document)
        state.groups_changed.connect(self._refresh)
        self._refresh()

    def _manage_resources(self):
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
        self._expanded.update({self.tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole + 1): self.tree.topLevelItem(i).isExpanded() for i in range(self.tree.topLevelItemCount())})
        scroll = self.tree.verticalScrollBar().value()
        self.tree.clear()
        doc = self.state.document()
        parents = {}
        query = self.search.text().casefold()
        slots = doc.texture_slots if doc else []
        for slot in slots:
            source_text = "\n".join(s.section + " → " + s.resource for s in slot.sources)
            if query not in (slot.name + " " + slot.id + " " + source_text).casefold():
                continue
            category = _("独立 hash 槽") if slot.kind == "hash" else slot.sources[0].section
            if category not in parents:
                parent = QTreeWidgetItem([category])
                parent.setData(0, Qt.ItemDataRole.UserRole + 1, category)
                self.tree.addTopLevelItem(parent)
                parent.setExpanded(self._expanded.get(category, True))
                parents[category] = parent
            owner = self.state.texture_owner(slot.id)
            status = slot.reason or (_("已加入：") + owner.name if owner else _("默认冲突") if len(slot.defaults) > 1 else _("未生效") if any(s.commented for s in slot.sources) else _("未接管"))
            item = QTreeWidgetItem([slot.name + "\n" + " / ".join(slot.defaults) + " · " + status])
            item.setData(0, Qt.ItemDataRole.UserRole, slot.id)
            item.setToolTip(0, slot.id + "\n" + source_text + ("\n" + slot.reason if slot.reason else ""))
            flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            if not slot.reason and owner is None:
                flags |= Qt.ItemFlag.ItemIsDragEnabled
            item.setFlags(flags)
            if slot.reason or owner:
                from PySide6.QtGui import QColor
                item.setForeground(0, QColor("#888888"))
            parents[category].addChild(item)
            if len(slot.sources) > 1:
                for source in slot.sources:
                    alias = QTreeWidgetItem([source.section + " → " + source.resource])
                    alias.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                    item.addChild(alias)
        for category, item in parents.items():
            item.setText(0, _("{name}（{count}）").format(name=category, count=item.childCount()))
        self.hint.setText(_("拖入右侧换色矩阵，或右键加入。来源不是部件绑定。") if slots else _("未发现可识别的贴图槽；可打开资源管理。登记资源不会自动新造槽。"))
        self.tree.verticalScrollBar().setValue(scroll)

    def _add(self, item):
        identity = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if identity:
            request_add_texture(self.state, identity, self.window())

    def _menu(self, position):
        item = self.tree.itemAt(position)
        if not item or not item.data(0, Qt.ItemDataRole.UserRole):
            return
        menu = RoundMenu(parent=self.tree)
        action = Action(FluentIcon.ADD, _("加入当前换色组"))
        identity = item.data(0, Qt.ItemDataRole.UserRole)
        slot = next(s for s in self.state.document().texture_slots if s.id == identity)
        action.setEnabled(not slot.reason and self.state.texture_owner(identity) is None and self.state.current_color_group() is not None)
        action.triggered.connect(lambda: self._add(item))
        menu.addAction(action)
        menu.exec(self.tree.viewport().mapToGlobal(position))
