"""目录模组合并页面。"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, Qt, QThread, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QSplitter,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    CheckBox,
    FluentIcon,
    IndeterminateProgressBar,
    InfoBarPosition,
    LineEdit,
    MessageBox,
    MessageBoxBase,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    StrongBodyLabel,
    SubtitleLabel,
    TreeWidget,
)

from app.core.mod_merger import (
    DirectoryPrefixReport,
    EnableReport,
    MergeError,
    MergeReport,
    MergeRequest,
    disable_ini_file,
    enable_disabled_ini,
    execute_merge,
    extract_character_name,
    find_generated_master_paths,
    load_merge_manifest,
    load_merge_selection_state,
    plan_legacy_namespace_update,
    plan_remove_directory_prefix,
    read_ini_file,
    remove_directory_prefix,
    save_merge_selection_state,
    scan_ini_files,
    validate_merge_request,
)
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.ui.info_bar import InfoBar


_PATH_ROLE = int(Qt.ItemDataRole.UserRole)
_DISABLED_PREFIX = "DISABLED"


class _TaskWorker(QObject):
    progress = Signal(str)
    succeeded = Signal(object)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, task: Callable[[Callable[[str], None]], object]) -> None:
        super().__init__()
        self._task = task

    @Slot()
    def run(self) -> None:
        try:
            result = self._task(self.progress.emit)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))
        else:
            self.succeeded.emit(result)
        finally:
            self.finished.emit()


class _DirectoryPrefixDialog(MessageBoxBase):
    """输入要批量移除的一级目录前缀。"""

    def __init__(self, initial_prefix: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.titleLabel = SubtitleLabel(_("批量移除目录前缀"), self)
        self.hintLabel = BodyLabel(
            _("输入要从下一级文件夹名开头移除的前缀："), self
        )
        self.edit_prefix = LineEdit(self)
        self.edit_prefix.setText(initial_prefix)
        self.edit_prefix.setPlaceholderText(_("默认 DISABLED，可自定义"))
        self.edit_prefix.selectAll()

        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.hintLabel)
        self.viewLayout.addWidget(self.edit_prefix)

        self.yesButton.setText(_("下一步"))
        self.cancelButton.setText(_("取消"))
        self.widget.setMinimumWidth(380)

    def prefix(self) -> str:
        return self.edit_prefix.text().strip()


class MergePage(QWidget, RetranslatableMixin):
    """选择目录、配置顺序并执行 namespace 合并。"""

    open_in_editor_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("mergePage")
        self.setAcceptDrops(True)
        self._root: Path | None = None
        self._auto_character_name = ""
        self._last_dir_prefix = "DISABLED"
        self._last_master_path: Path | None = None
        self._generated_master_paths: set[Path] = set()
        self._syncing_checks = False
        self._thread: QThread | None = None
        self._worker: _TaskWorker | None = None
        self._build_ui()
        self._update_move_buttons()
        self._bind_i18n()

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 16, 16, 16)
        root_layout.setSpacing(8)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.btn_folder = PrimaryPushButton(FluentIcon.FOLDER, "")
        self.btn_folder.clicked.connect(self._on_choose_directory)
        toolbar.addWidget(self.btn_folder)

        self.btn_scan = PushButton(FluentIcon.SYNC, "")
        self.btn_scan.clicked.connect(self._on_scan)
        self.btn_scan.setEnabled(False)
        toolbar.addWidget(self.btn_scan)

        self.btn_enable = PushButton(FluentIcon.POWER_BUTTON, "")
        self.btn_enable.clicked.connect(self._on_enable_disabled)
        self.btn_enable.setEnabled(False)
        toolbar.addWidget(self.btn_enable)

        self.btn_remove_dir_prefix = PushButton(FluentIcon.REMOVE, "")
        self.btn_remove_dir_prefix.clicked.connect(self._on_remove_directory_prefix)
        self.btn_remove_dir_prefix.setEnabled(False)
        toolbar.addWidget(self.btn_remove_dir_prefix)

        self.lbl_path = CaptionLabel("")
        self.lbl_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        toolbar.addWidget(self.lbl_path, 1)
        root_layout.addLayout(toolbar)

        self.progress = IndeterminateProgressBar()
        self.progress.setVisible(False)
        root_layout.addWidget(self.progress)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(6)
        splitter.setStyleSheet("QSplitter::handle { background: transparent; }")

        list_container = QWidget()
        list_layout = QVBoxLayout(list_container)
        list_layout.setContentsMargins(8, 8, 8, 8)
        list_layout.setSpacing(8)
        self.lbl_files = StrongBodyLabel("")
        list_layout.addWidget(self.lbl_files)

        selection_bar = QHBoxLayout()
        selection_bar.setSpacing(6)
        self.btn_select_all = PushButton(FluentIcon.CHECKBOX, "")
        self.btn_select_all.clicked.connect(lambda: self._set_all_checked(True))
        selection_bar.addWidget(self.btn_select_all)
        self.btn_select_none = PushButton(FluentIcon.REMOVE, "")
        self.btn_select_none.clicked.connect(lambda: self._set_all_checked(False))
        selection_bar.addWidget(self.btn_select_none)
        self.btn_up = PushButton(FluentIcon.UP, "")
        self.btn_up.clicked.connect(lambda: self._move_current(-1))
        selection_bar.addWidget(self.btn_up)
        self.btn_down = PushButton(FluentIcon.DOWN, "")
        self.btn_down.clicked.connect(lambda: self._move_current(1))
        selection_bar.addWidget(self.btn_down)
        list_layout.addLayout(selection_bar)

        self.file_tree = TreeWidget()
        self.file_tree.setHeaderHidden(True)
        self.file_tree.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.file_tree.setDragDropMode(
            QAbstractItemView.DragDropMode.NoDragDrop
        )
        self.file_tree.itemChanged.connect(self._on_item_changed)
        self.file_tree.currentItemChanged.connect(
            lambda _cur, _prev: self._update_move_buttons()
        )
        self.file_tree.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.file_tree.customContextMenuRequested.connect(
            self._on_file_context_menu
        )
        list_layout.addWidget(self.file_tree, 1)
        splitter.addWidget(list_container)

        config_container = QWidget()
        config_layout = QVBoxLayout(config_container)
        config_layout.setContentsMargins(8, 8, 8, 8)
        config_layout.setSpacing(10)
        self.lbl_config = StrongBodyLabel("")
        config_layout.addWidget(self.lbl_config)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignLeft)
        form.setSpacing(10)
        self.lbl_output = BodyLabel("")
        self.edit_output = LineEdit()
        self.edit_output.setText("merged.ini")
        form.addRow(self.lbl_output, self.edit_output)

        self.lbl_character = BodyLabel("")
        self.edit_character = LineEdit()
        form.addRow(self.lbl_character, self.edit_character)

        self.lbl_key = BodyLabel("")
        self.edit_key = LineEdit()
        self.edit_key.setText("VK_RIGHT")
        form.addRow(self.lbl_key, self.edit_key)

        self.lbl_back = BodyLabel("")
        self.edit_back = LineEdit()
        form.addRow(self.lbl_back, self.edit_back)
        config_layout.addLayout(form)

        self.check_keep = CheckBox("")
        config_layout.addWidget(self.check_keep)
        self.check_active = CheckBox("")
        self.check_active.setChecked(True)
        config_layout.addWidget(self.check_active)

        self.btn_merge = PrimaryPushButton(FluentIcon.PLAY, "")
        self.btn_merge.clicked.connect(self._on_merge)
        self.btn_merge.setEnabled(False)
        config_layout.addWidget(self.btn_merge)

        self.post_merge_bar = QWidget(config_container)
        post_layout = QHBoxLayout(self.post_merge_bar)
        post_layout.setContentsMargins(0, 0, 0, 0)
        post_layout.setSpacing(8)
        self.btn_open_dir = PushButton(FluentIcon.FOLDER, "")
        self.btn_open_dir.clicked.connect(self._on_open_directory)
        post_layout.addWidget(self.btn_open_dir)
        self.btn_open_in_editor = PushButton(FluentIcon.EDIT, "")
        self.btn_open_in_editor.clicked.connect(self._on_open_master_in_editor)
        post_layout.addWidget(self.btn_open_in_editor)
        post_layout.addStretch(1)
        self.post_merge_bar.setVisible(False)
        config_layout.addWidget(self.post_merge_bar)

        self.lbl_log = StrongBodyLabel("")
        config_layout.addWidget(self.lbl_log)
        self.log = PlainTextEdit()
        self.log.setReadOnly(True)
        config_layout.addWidget(self.log, 1)
        splitter.addWidget(config_container)
        splitter.setSizes([620, 620])
        root_layout.addWidget(splitter, 1)

        self._busy_widgets = (
            self.btn_folder,
            self.btn_scan,
            self.btn_enable,
            self.btn_remove_dir_prefix,
            self.btn_select_all,
            self.btn_select_none,
            self.btn_up,
            self.btn_down,
            self.file_tree,
            self.edit_output,
            self.edit_character,
            self.edit_key,
            self.edit_back,
            self.check_keep,
            self.check_active,
            self.btn_merge,
            self.btn_open_dir,
            self.btn_open_in_editor,
        )

    def retranslate_ui(self) -> None:
        self.btn_folder.setText(_("选择目录"))
        self.btn_scan.setText(_("重新扫描"))
        self.btn_enable.setText(_("重新启用禁用 INI"))
        self.btn_remove_dir_prefix.setText(_("批量移除目录前缀"))
        self.btn_select_all.setText(_("全选"))
        self.btn_select_none.setText(_("全不选"))
        self.btn_up.setText(_("上移"))
        self.btn_down.setText(_("下移"))
        self.lbl_config.setText(_("合并配置"))
        self.lbl_output.setText(_("输出文件名"))
        self.lbl_character.setText(_("角色名"))
        self.lbl_key.setText(_("循环按键"))
        self.lbl_back.setText(_("反向按键"))
        self.edit_output.setPlaceholderText(_("例如 merged.ini"))
        self.edit_character.setPlaceholderText(_("从首个 TextureOverride 自动识别"))
        self.edit_key.setPlaceholderText(_("单个字符或 VK_ 开头"))
        self.edit_back.setPlaceholderText(_("可留空"))
        self.check_keep.setText(_("保留原 INI（不添加 DISABLED 前缀）"))
        self.check_active.setText(_("仅当前角色可切换"))
        self.btn_merge.setText(_("开始合并"))
        self.btn_open_dir.setText(_("打开目录"))
        self.btn_open_in_editor.setText(_("在编辑器中打开"))
        self.lbl_log.setText(_("执行日志"))
        self.lbl_path.setText(str(self._root) if self._root else _("（未选择目录）"))
        self._refresh_leaf_labels()
        self._update_file_count()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if any(Path(url.toLocalFile()).is_dir() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        for url in event.mimeData().urls():
            path = Path(url.toLocalFile())
            if path.is_dir():
                self.set_directory(path)
                event.acceptProposedAction()
                return
        event.ignore()

    def _on_choose_directory(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self,
            _("选择模组根目录"),
            str(self._root) if self._root else "",
        )
        if path:
            self.set_directory(path)

    def set_directory(self, path: str | Path) -> None:
        self._root = Path(path).expanduser().resolve()
        self._last_master_path = None
        self.post_merge_bar.setVisible(False)
        self.lbl_path.setText(str(self._root))
        try:
            generated_masters = find_generated_master_paths(self._root)
        except MergeError:
            generated_masters = ()
        self.edit_output.setText(
            generated_masters[0].name
            if len(generated_masters) == 1
            else "merged.ini"
        )
        self.btn_scan.setEnabled(True)
        self.btn_enable.setEnabled(True)
        self.btn_remove_dir_prefix.setEnabled(True)
        self._scan(show_feedback=True)

    def _on_scan(self) -> None:
        self._scan(show_feedback=True)

    def _scan(self, *, show_feedback: bool) -> None:
        if self._root is None:
            return
        state_error: MergeError | None = None
        try:
            state = load_merge_selection_state(self._root)
        except MergeError as exc:
            state = None
            state_error = exc
        try:
            files = scan_ini_files(self._root)
        except MergeError as exc:
            InfoBar.error(
                title=_("扫描失败"),
                content=str(exc),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=5000,
            )
            return

        state_entries = state.entries if state is not None else ()
        checked_by_path = {entry.path: entry.checked for entry in state_entries}
        order_by_path = {
            entry.path: index for index, entry in enumerate(state_entries)
        }
        self._generated_master_paths = set(
            state.generated_master_paths if state is not None else ()
        )

        self._rebuild_tree(files, checked_by_path, order_by_path)
        self._update_file_count()
        self._update_default_character(list(self.selected_files()) or files)
        state_saved = self._persist_selection_state(show_error=True)
        if state_error is not None and state_saved:
            InfoBar.warning(
                title=_("INI 管理状态已重建"),
                content=_(
                    "原状态无法读取，已按当前扫描结果重建；旧勾选和顺序未保留。\n{error}"
                ).format(error=state_error),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=6000,
            )
        self._append_log(
            _("扫描完成：找到 {count} 个源 INI。").format(count=len(files))
        )
        if show_feedback and not files:
            InfoBar.warning(
                title=_("没有源 INI"),
                content=_("所选目录中没有可管理的源 INI。"),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=3500,
            )

    @staticmethod
    def _item_path(item: QTreeWidgetItem) -> Path | None:
        value = item.data(0, _PATH_ROLE)
        return Path(value) if value else None

    def _leaf_items(self) -> list[QTreeWidgetItem]:
        """按树展开顺序（目录排序 + 持久化顺序）返回所有 INI 叶子节点。"""
        leaves: list[QTreeWidgetItem] = []

        def walk(item: QTreeWidgetItem) -> None:
            if self._item_path(item) is not None:
                leaves.append(item)
                return
            for index in range(item.childCount()):
                walk(item.child(index))

        for index in range(self.file_tree.topLevelItemCount()):
            walk(self.file_tree.topLevelItem(index))
        return leaves

    def item_for_path(self, path: Path) -> QTreeWidgetItem | None:
        """按绝对路径查找树中的叶子节点（供测试与内部使用）。"""
        for item in self._leaf_items():
            if self._item_path(item) == path:
                return item
        return None

    def _rebuild_tree(
        self,
        files: list[Path],
        checked_by_path: dict[Path, bool],
        order_by_path: dict[Path, int],
    ) -> None:
        """按相对目录树重建文件树，并恢复勾选与组内顺序。"""
        assert self._root is not None
        base = self._root
        structure: dict = {}

        for path in files:
            node = structure
            for part in path.relative_to(base).parts[:-1]:
                node = node.setdefault(part, {})
            node.setdefault("__files__", []).append(path)

        def leaf_count(node: dict) -> int:
            total = len(node.get("__files__", ()))
            for name, child in node.items():
                if name != "__files__":
                    total += leaf_count(child)
            return total

        def make_leaf_item(path: Path) -> QTreeWidgetItem:
            leaf = QTreeWidgetItem([path.name])
            leaf.setData(0, _PATH_ROLE, str(path))
            leaf.setFlags(
                leaf.flags()
                | Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsUserCheckable
            )
            leaf.setCheckState(
                0,
                Qt.CheckState.Checked
                if checked_by_path.get(path, True)
                else Qt.CheckState.Unchecked,
            )
            return leaf

        def make_dir_item(name: str, node: dict) -> QTreeWidgetItem:
            item = QTreeWidgetItem([f"{name} ({leaf_count(node)})"])
            item.setFlags(
                item.flags()
                | Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsUserCheckable
            )
            files_in_dir = sorted(
                node.get("__files__", ()),
                key=lambda p: (
                    order_by_path.get(p, len(order_by_path)),
                    p.name.casefold(),
                ),
            )
            for path in files_in_dir:
                item.addChild(make_leaf_item(path))
            for sub_name in sorted(
                (key for key in node if key != "__files__"),
                key=str.casefold,
            ):
                item.addChild(make_dir_item(sub_name, node[sub_name]))
            return item

        self._syncing_checks = True
        try:
            self.file_tree.blockSignals(True)
            self.file_tree.clear()
            for path in sorted(
                structure.get("__files__", ()),
                key=lambda p: (
                    order_by_path.get(p, len(order_by_path)),
                    p.name.casefold(),
                ),
            ):
                self.file_tree.addTopLevelItem(make_leaf_item(path))
            for name in sorted(
                (key for key in structure if key != "__files__"),
                key=str.casefold,
            ):
                self.file_tree.addTopLevelItem(
                    make_dir_item(name, structure[name])
                )
            self._refresh_all_dir_states()
            self._refresh_leaf_labels()
            self.file_tree.expandAll()
        finally:
            self.file_tree.blockSignals(False)
            self._syncing_checks = False
        self._update_move_buttons()

    @staticmethod
    def _is_disabled_name(path: Path) -> bool:
        return (
            path.name[: len(_DISABLED_PREFIX)].casefold()
            == _DISABLED_PREFIX.casefold()
        )

    def _format_leaf_text(self, path: Path, order_index: int | None) -> str:
        prefix = f"[#{order_index}] " if order_index is not None else ""
        suffix = f"  {_('[已禁用]')}" if self._is_disabled_name(path) else ""
        return f"{prefix}{path.name}{suffix}"

    def _refresh_leaf_labels(self) -> None:
        """按当前勾选顺序刷新叶子节点的 [#N] 合并序号与 [已禁用] 徽章。"""
        self._syncing_checks = True
        try:
            order = 0
            for item in self._leaf_items():
                path = self._item_path(item)
                if path is None:
                    continue
                checked = item.checkState(0) == Qt.CheckState.Checked
                label = self._format_leaf_text(path, order if checked else None)
                if checked:
                    order += 1
                if item.text(0) != label:
                    item.setText(0, label)
        finally:
            self._syncing_checks = False

    def _refresh_dir_state(self, item: QTreeWidgetItem) -> None:
        """根据直接子项重算目录节点三态。"""
        if self._item_path(item) is not None or item.childCount() == 0:
            return
        states = [
            item.child(index).checkState(0)
            for index in range(item.childCount())
        ]
        if all(state == Qt.CheckState.Checked for state in states):
            new_state = Qt.CheckState.Checked
        elif all(state == Qt.CheckState.Unchecked for state in states):
            new_state = Qt.CheckState.Unchecked
        else:
            new_state = Qt.CheckState.PartiallyChecked
        if item.checkState(0) != new_state:
            item.setCheckState(0, new_state)

    def _refresh_ancestors(self, item: QTreeWidgetItem) -> None:
        """从父节点向上重算目录三态；程序性设置期间抑制递归。"""
        self._syncing_checks = True
        try:
            node = item.parent()
            while node is not None:
                self._refresh_dir_state(node)
                node = node.parent()
        finally:
            self._syncing_checks = False

    def _refresh_dir_tree_bottom_up(self, item: QTreeWidgetItem) -> None:
        """先刷新后代目录，再刷新自身，保证父节点读到最新子状态。"""
        if self._item_path(item) is not None:
            return
        for index in range(item.childCount()):
            self._refresh_dir_tree_bottom_up(item.child(index))
        self._refresh_dir_state(item)

    def _refresh_all_dir_states(self) -> None:
        self._syncing_checks = True
        try:
            for index in range(self.file_tree.topLevelItemCount()):
                self._refresh_dir_tree_bottom_up(
                    self.file_tree.topLevelItem(index)
                )
        finally:
            self._syncing_checks = False

    def _apply_check_state(
        self,
        item: QTreeWidgetItem,
        state: Qt.CheckState,
    ) -> None:
        """递归设置整棵子树叶子的勾选状态（目录自身由三态推导）。"""
        if self._item_path(item) is None:
            for index in range(item.childCount()):
                self._apply_check_state(item.child(index), state)
        else:
            item.setCheckState(0, state)

    def _on_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if column != 0 or self._syncing_checks:
            return
        path = self._item_path(item)
        if path is None:
            state = item.checkState(0)
            if state == Qt.CheckState.PartiallyChecked:
                return
            self._syncing_checks = True
            try:
                self._apply_check_state(item, state)
                self._refresh_dir_tree_bottom_up(item)
            finally:
                self._syncing_checks = False
        self._refresh_ancestors(item)
        self._refresh_leaf_labels()
        self._update_file_count()
        self._persist_selection_state(show_error=True)

    def _persist_selection_state(self, *, show_error: bool) -> bool:
        if self._root is None:
            return False
        entries = [
            (path, item.checkState(0) == Qt.CheckState.Checked)
            for item in self._leaf_items()
            if (path := self._item_path(item)) is not None
        ]
        try:
            save_merge_selection_state(
                self._root,
                entries,
                self._generated_master_paths,
            )
        except MergeError as exc:
            if show_error:
                InfoBar.error(
                    title=_("保存 INI 管理状态失败"),
                    content=str(exc),
                    parent=self,
                    position=InfoBarPosition.TOP,
                    duration=5000,
                )
            return False
        return True

    def _on_file_context_menu(self, pos: QPoint) -> None:
        item = self.file_tree.itemAt(pos)
        if item is None:
            return
        path = self._item_path(item)
        if path is None:
            return
        menu = RoundMenu(parent=self.file_tree)
        action = Action(FluentIcon.POWER_BUTTON, _("禁用此 INI（添加 DISABLED）"))
        action.setEnabled(
            path.name[: len(_DISABLED_PREFIX)].casefold()
            != _DISABLED_PREFIX.casefold()
        )
        action.triggered.connect(lambda: self._on_disable_ini(path))
        menu.addAction(action)
        menu.exec(self.file_tree.viewport().mapToGlobal(pos), ani=True)

    def _on_disable_ini(self, path: Path) -> None:
        if self._root is None:
            return
        target = path.with_name(f"{_DISABLED_PREFIX}{path.name}")
        dialog = MessageBox(
            _("确认禁用 INI"),
            _("将把“{source}”重命名为“{target}”。复选状态和组内顺序会保留。").format(
                source=path.name,
                target=target.name,
            ),
            self.window(),
        )
        dialog.yesButton.setText(_("添加 DISABLED"))
        dialog.cancelButton.setText(_("取消"))
        if not dialog.exec():
            return
        try:
            report = disable_ini_file(self._root, path)
        except MergeError as exc:
            InfoBar.error(
                title=_("禁用 INI 失败"),
                content=str(exc),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=5000,
            )
            return
        self._append_log(
            _("已禁用：{source} → {target}").format(
                source=report.source_path,
                target=report.disabled_path,
            )
        )
        InfoBar.success(
            title=_("INI 已禁用"),
            content=_("已添加 DISABLED 前缀：{name}").format(
                name=report.disabled_path.name
            ),
            parent=self,
            position=InfoBarPosition.TOP,
            duration=3000,
        )
        self._scan(show_feedback=False)

    def _update_default_character(self, files: list[Path]) -> None:
        current = self.edit_character.text().strip()
        if current and current != self._auto_character_name:
            return
        inferred = ""
        if files:
            try:
                inferred = extract_character_name(read_ini_file(files[0]))
            except MergeError:
                inferred = ""
        self._auto_character_name = inferred
        self.edit_character.setText(inferred)

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self._syncing_checks = True
        try:
            for index in range(self.file_tree.topLevelItemCount()):
                self._apply_check_state(self.file_tree.topLevelItem(index), state)
        finally:
            self._syncing_checks = False
        self._refresh_all_dir_states()
        self._refresh_leaf_labels()
        self._update_file_count()
        self._persist_selection_state(show_error=True)

    def _can_move_item(self, item: QTreeWidgetItem | None, delta: int) -> bool:
        if item is None or self._item_path(item) is None:
            return False
        parent = item.parent()
        if parent is None:
            leaves = [
                self.file_tree.topLevelItem(i)
                for i in range(self.file_tree.topLevelItemCount())
                if self._item_path(self.file_tree.topLevelItem(i)) is not None
            ]
            if item not in leaves:
                return False
            target = leaves.index(item) + delta
            return 0 <= target < len(leaves)
        target = parent.indexOfChild(item) + delta
        if not (0 <= target < parent.childCount()):
            return False
        return self._item_path(parent.child(target)) is not None

    def _update_move_buttons(self) -> None:
        if self._thread is not None:
            self.btn_up.setEnabled(False)
            self.btn_down.setEnabled(False)
            return
        current = self.file_tree.currentItem()
        self.btn_up.setEnabled(self._can_move_item(current, -1))
        self.btn_down.setEnabled(self._can_move_item(current, 1))

    def _move_current(self, delta: int) -> None:
        current = self.file_tree.currentItem()
        if current is None or self._item_path(current) is None:
            return
        parent = current.parent()
        if parent is None:
            count = self.file_tree.topLevelItemCount()
            items = [
                self.file_tree.takeTopLevelItem(0) for _ in range(count)
            ]
            leaves = [item for item in items if self._item_path(item) is not None]
            index = leaves.index(current)
            target = index + delta
            if not (0 <= target < len(leaves)):
                for item in items:
                    self.file_tree.addTopLevelItem(item)
                return
            first = items.index(leaves[index])
            second = items.index(leaves[target])
            items[first], items[second] = items[second], items[first]
            for item in items:
                self.file_tree.addTopLevelItem(item)
            self.file_tree.setCurrentItem(current)
        else:
            index = parent.indexOfChild(current)
            target = index + delta
            if not (0 <= target < parent.childCount()):
                return
            if self._item_path(parent.child(target)) is None:
                return
            child = parent.takeChild(index)
            parent.insertChild(target, child)
            self.file_tree.setCurrentItem(child)
        self._refresh_leaf_labels()
        self._update_move_buttons()
        self._update_file_count()
        self._persist_selection_state(show_error=True)

    def selected_files(self) -> tuple[Path, ...]:
        files: list[Path] = []
        for item in self._leaf_items():
            path = self._item_path(item)
            if path is not None and item.checkState(0) == Qt.CheckState.Checked:
                files.append(path)
        return tuple(files)

    def _update_file_count(self) -> None:
        selected = len(self.selected_files())
        total = len(self._leaf_items())
        self.lbl_files.setText(
            _("参与合并的 INI · {selected}/{total}").format(
                selected=selected, total=total
            )
        )
        if self._thread is None:
            self.btn_merge.setEnabled(self._root is not None and selected > 0)

    def build_request(self) -> MergeRequest:
        if self._root is None:
            raise MergeError(_("请先选择模组根目录"))
        return MergeRequest(
            root=self._root,
            files=self.selected_files(),
            output_name=self.edit_output.text(),
            character_name=self.edit_character.text(),
            key=self.edit_key.text(),
            back_key=self.edit_back.text(),
            keep_originals=self.check_keep.isChecked(),
            active_only=self.check_active.isChecked(),
        )

    def _on_merge(self) -> None:
        try:
            request = validate_merge_request(self.build_request())
            active_manifest = load_merge_manifest(request.root)
            if active_manifest is not None:
                raise MergeError(_("存在尚未恢复的合并记录，请先重新启用对应 INI"))
            legacy_namespace_plan = plan_legacy_namespace_update(request)
        except MergeError as exc:
            InfoBar.warning(
                title=_("无法开始合并"),
                content=str(exc),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=4000,
            )
            return

        if request.keep_originals:
            detail = _("将生成 master 和 namespace INI，源 INI 保持当前文件名与启用状态。")
        else:
            to_disable = sum(
                path.name[: len(_DISABLED_PREFIX)].casefold()
                != _DISABLED_PREFIX.casefold()
                for path in request.files
            )
            detail = _("将生成 master 和 namespace INI，并给 {count} 个当前启用的源 INI 添加 DISABLED 前缀；已禁用的源 INI 保持原名并纳入恢复管理。").format(
                count=to_disable
            )
        if (
            legacy_namespace_plan.replaced_paths
            or legacy_namespace_plan.removed_paths
        ):
            detail += "\n" + _("检测到当前旧 master 管理的 namespace：将重建 {replaced} 个，并移除不再参与本次合并的 {removed} 个。确认后会先备份原内容；任何步骤失败都会恢复原文件。").format(
                replaced=len(legacy_namespace_plan.replaced_paths),
                removed=len(legacy_namespace_plan.removed_paths),
            )
        dialog = MessageBox(_("确认开始合并"), detail, self.window())
        dialog.yesButton.setText(_("开始合并"))
        dialog.cancelButton.setText(_("取消"))
        if not dialog.exec():
            return

        self.log.clear()
        self._append_log(_("开始合并 {count} 个 INI…").format(count=len(request.files)))
        self._start_task(
            lambda progress: execute_merge(request, progress),
            task_kind="merge",
        )

    def _on_enable_disabled(self) -> None:
        if self._root is None:
            return
        try:
            manifest = load_merge_manifest(self._root)
        except MergeError as exc:
            InfoBar.warning(
                title=_("无法重新启用"),
                content=str(exc),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=5000,
            )
            return

        if manifest is None:
            detail = _("将按源脚本规则移除禁用 INI 文件名中的 DISABLED。若目标文件已存在，操作会在修改前停止。")
            start_message = _("开始查找禁用 INI…")
        else:
            disabled_count = sum(
                source.disabled_path is not None for source in manifest.sources
            )
            detail = _("将删除 {namespaces} 个本次合并生成的 namespace 文件，并重新启用 {sources} 个对应源 INI。若 namespace 已被外部修改，操作会停止且不会删除。master INI 将保留。").format(
                namespaces=len(manifest.namespaces),
                sources=disabled_count,
            )
            start_message = _("开始恢复受管合并…")

        dialog = MessageBox(_("确认重新启用"), detail, self.window())
        dialog.yesButton.setText(_("重新启用"))
        dialog.cancelButton.setText(_("取消"))
        if not dialog.exec():
            return
        self.log.clear()
        self._append_log(start_message)
        root = self._root
        self._start_task(
            lambda progress: enable_disabled_ini(root, progress),
            task_kind="enable",
        )

    def _prompt_directory_prefix(self) -> str | None:
        dialog = _DirectoryPrefixDialog(self._last_dir_prefix, self.window())
        if not dialog.exec():
            return None
        return dialog.prefix()

    def _on_remove_directory_prefix(self) -> None:
        if self._root is None:
            return
        prefix = self._prompt_directory_prefix()
        if prefix is None:
            return
        if prefix:
            self._last_dir_prefix = prefix
        try:
            planned = plan_remove_directory_prefix(self._root, prefix)
        except MergeError as exc:
            InfoBar.warning(
                title=_("无法移除目录前缀"),
                content=str(exc),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=4000,
            )
            return
        if not planned:
            InfoBar.info(
                title=_("没有匹配的文件夹"),
                content=_("所选目录的下一级文件夹中，没有名称以“{prefix}”开头的项目。").format(
                    prefix=prefix
                ),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=3500,
            )
            return

        dialog = MessageBox(
            _("确认批量移除目录前缀"),
            _("将移除 {count} 个下一级文件夹开头的“{prefix}”。文件夹内部内容不会修改。若目标名称已存在，操作会在修改前停止。").format(
                count=len(planned), prefix=prefix
            ),
            self.window(),
        )
        dialog.yesButton.setText(_("移除前缀"))
        dialog.cancelButton.setText(_("取消"))
        if not dialog.exec():
            return

        self.log.clear()
        self._append_log(
            _("开始移除 {count} 个文件夹的“{prefix}”前缀…").format(
                count=len(planned), prefix=prefix
            )
        )
        root = self._root
        self._start_task(
            lambda progress: remove_directory_prefix(root, prefix, progress),
            task_kind="directory_prefix",
        )

    def _start_task(
        self,
        task: Callable[[Callable[[str], None]], object],
        *,
        task_kind: str,
    ) -> None:
        if self._thread is not None:
            return
        self._task_kind = task_kind
        self._set_busy(True)
        thread = QThread(self)
        worker = _TaskWorker(task)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_progress)
        worker.succeeded.connect(self._on_task_succeeded)
        worker.failed.connect(self._on_task_failed)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_thread_finished)
        thread.finished.connect(thread.deleteLater)
        self._thread = thread
        self._worker = worker
        thread.start()

    def _translated_progress(self, message: str) -> str:
        prefixes = (
            ("正在写入：", _("正在写入：{path}")),
            ("正在移除旧 namespace：", _("正在移除旧 namespace：{path}")),
            ("正在禁用：", _("正在禁用：{path}")),
            ("正在重新启用：", _("正在重新启用：{path}")),
            ("正在删除受管 namespace：", _("正在删除受管 namespace：{path}")),
            ("正在移除目录前缀：", _("正在移除目录前缀：{path}")),
        )
        for prefix, template in prefixes:
            if message.startswith(prefix):
                return template.format(path=message[len(prefix) :])
        fixed = {
            "正在读取参与合并的 INI…": _("正在读取参与合并的 INI…"),
            "正在生成 master 与 namespace 内容…": _("正在生成 master 与 namespace 内容…"),
            "合并完成。": _("合并完成。"),
            "重新启用完成。": _("重新启用完成。"),
            "受管合并恢复完成。": _("受管合并恢复完成。"),
            "目录前缀移除完成。": _("目录前缀移除完成。"),
        }
        return fixed.get(message, message)

    @Slot(str)
    def _on_progress(self, message: str) -> None:
        self._append_log(self._translated_progress(message))

    @Slot(object)
    def _on_task_succeeded(self, result: object) -> None:
        if isinstance(result, MergeReport):
            self._append_log(
                _("已生成：{master}").format(master=result.master_path)
            )
            self._append_log(
                _("namespace 文件：{count} 个；禁用原文件：{disabled} 个。").format(
                    count=len(result.namespace_paths),
                    disabled=len(result.disabled_paths),
                )
            )
            if (
                result.replaced_namespace_paths
                or result.removed_legacy_namespace_paths
            ):
                self._append_log(
                    _("旧 namespace 已处理：重建 {replaced} 个，移除 {removed} 个。").format(
                        replaced=len(result.replaced_namespace_paths),
                        removed=len(result.removed_legacy_namespace_paths),
                    )
                )
            self._append_log(
                _("管理记录：{path}").format(path=result.manifest_path)
            )
            self._last_master_path = result.master_path
            self.btn_open_in_editor.setToolTip(str(result.master_path))
            self.post_merge_bar.setVisible(True)
            self.btn_open_dir.setEnabled(self._root is not None)
            self.btn_open_in_editor.setEnabled(result.master_path.is_file())
            InfoBar.success(
                title=_("合并完成"),
                content=_("已生成 {name} 和 {count} 个 namespace INI。").format(
                    name=result.master_path.name,
                    count=len(result.namespace_paths),
                ),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=4000,
            )
        elif isinstance(result, EnableReport):
            if result.managed:
                message = _("已删除 {namespaces} 个 namespace 文件，并重新启用 {sources} 个源 INI。").format(
                    namespaces=len(result.deleted_namespace_paths),
                    sources=len(result.renamed_paths),
                )
            else:
                message = _("已重新启用 {count} 个 INI。").format(
                    count=len(result.renamed_paths)
                )
            self._append_log(message)
            InfoBar.success(
                title=_("重新启用完成"),
                content=message,
                parent=self,
                position=InfoBarPosition.TOP,
                duration=3500,
            )
        elif isinstance(result, DirectoryPrefixReport):
            self._append_log(
                _("已移除 {count} 个文件夹的目录前缀。").format(
                    count=len(result.renamed_paths)
                )
            )
            InfoBar.success(
                title=_("目录前缀移除完成"),
                content=_("已重命名 {count} 个下一级文件夹。").format(
                    count=len(result.renamed_paths)
                ),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=3500,
            )
        self._scan(show_feedback=False)

    @Slot(str)
    def _on_task_failed(self, message: str) -> None:
        self._append_log(_("失败：{error}").format(error=message))
        InfoBar.error(
            title=_("操作失败"),
            content=message,
            parent=self,
            position=InfoBarPosition.TOP,
            duration=6000,
        )

    @Slot()
    def _on_thread_finished(self) -> None:
        self._thread = None
        self._worker = None
        self._set_busy(False)

    def _set_busy(self, busy: bool) -> None:
        for widget in self._busy_widgets:
            widget.setEnabled(not busy)
        if not busy:
            self.btn_scan.setEnabled(self._root is not None)
            self.btn_enable.setEnabled(self._root is not None)
            self.btn_remove_dir_prefix.setEnabled(self._root is not None)
            self.btn_merge.setEnabled(
                self._root is not None and bool(self.selected_files())
            )
            self.btn_open_dir.setEnabled(self._root is not None)
            self.btn_open_in_editor.setEnabled(
                self._last_master_path is not None
                and self._last_master_path.is_file()
            )
            self._update_move_buttons()
        self.progress.setVisible(busy)

    def _on_open_directory(self) -> None:
        if self._root is None:
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._root)))

    def _on_open_master_in_editor(self) -> None:
        if self._last_master_path is None or not self._last_master_path.is_file():
            return
        self.open_in_editor_requested.emit(str(self._last_master_path))

    def wait_for_task(self) -> None:
        """窗口退出前等待批处理结束，避免运行中的 QThread 被销毁。"""
        thread = self._thread
        if thread is not None and thread.isRunning():
            thread.quit()
            thread.wait()

    def _append_log(self, message: str) -> None:
        self.log.appendPlainText(message)
