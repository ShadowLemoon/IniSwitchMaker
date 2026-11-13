"""编辑器主页面：顶部"打开 ini" + 路径显示，下方三栏 splitter。

剥离自原 MainWindow，作为 FluentWindow 的子界面注册。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    FluentIcon,
    InfoBarPosition,
    MessageBox,
    PrimaryPushButton,
    PushButton,
)

from app.core.game_template import GAME_DISPLAY_NAMES, GameKind, detect_game
from app.core.ini_parser import parse_ini
from app.core.ini_writer import render_full_ini
from app.core.migrator import (
    apply_migration,
    prepare_migration,
)
from app.core.project import (
    find_relocation_candidates,
    load_project,
    load_texture_project,
    relocate_project,
    save_project,
)
from app.ui.color_matrix import ColorMatrix
from app.ui.texture_pool import TexturePool
from app.ui.resource_manager import ResourceManager
from app.core.rollback import (
    RollbackError,
    create_rollback_point,
    restore_rollback_point,
)
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.models import Group
from app.ui.group_list import GroupList
from app.ui.group_meta_bar import GroupMetaBar
from app.ui.info_bar import InfoBar
from app.ui.migration_dialog import MigrationMappingDialog
from app.ui.parts_pool import PartsPool
from app.ui.preview_panel import PreviewPanel
from app.ui.project_history_dialog import ProjectHistoryDialog
from app.ui.rollback_history_dialog import RollbackHistoryDialog
from app.ui.stage_matrix import StageMatrix
from app.ui.state import AppState


class EditorPage(QWidget, RetranslatableMixin):
    """编辑器三栏页。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("editorPage")  # FluentWindow 要求每个子页面有 objectName
        self.setAcceptDrops(True)
        self._state = state
        # 加载期间挂起持久化，避免 set_document/set_groups 在 load_ini 流程里触发的
        # groups_changed 信号被当成"用户编辑"落盘成空工程文件
        self._loading: bool = False
        # 防抖 timer：groups 变化时延迟 100ms 才落盘，合并连续编辑
        self._persist_timer = QTimer(self)
        self._persist_timer.setSingleShot(True)
        self._persist_timer.setInterval(100)
        self._persist_timer.timeout.connect(self._persist_project)
        self._build_ui()
        self._state.document_changed.connect(self._on_document_changed)
        self._state.groups_changed.connect(self._schedule_persist)
        self._state.game_changed.connect(lambda _g: self._schedule_persist())
        self._bind_i18n()

    def _schedule_persist(self) -> None:
        """groups_changed 信号入口：100ms 内合并多次变化。"""
        if self._loading:
            return
        if self._state.document() is None:
            return
        self._persist_timer.start()

    def _persist_project(self) -> None:
        """真正写工程文件。失败静默（避免在频繁编辑期间不停弹错）。"""
        doc = self._state.document()
        if doc is None:
            return
        try:
            save_project(
                doc.path, doc.parts_fingerprint, self._state.groups(),
                game=self._state.game().value,
                fixed_group=self._state.fixed_group(),
                simple_skips=self._state.simple_skips(),
                texture_project=self._state.texture_project(),
            )
        except OSError:
            pass

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(8)

        # 顶部条：打开按钮 + 当前路径
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.btn_open = PrimaryPushButton(FluentIcon.FOLDER, "")
        self.btn_open.clicked.connect(self._on_open)
        bar.addWidget(self.btn_open)

        self.btn_save = PrimaryPushButton(FluentIcon.SAVE, "")
        self.btn_save.clicked.connect(self._on_save)
        self.btn_save.setEnabled(False)
        bar.addWidget(self.btn_save)

        self.btn_history = PushButton(FluentIcon.HISTORY, "")
        self.btn_history.clicked.connect(self._on_history)
        bar.addWidget(self.btn_history)

        self.btn_rollback = PushButton(FluentIcon.RETURN, "")
        self.btn_rollback.clicked.connect(self._on_rollback_history)
        self.btn_rollback.setEnabled(False)
        bar.addWidget(self.btn_rollback)

        self.lbl_game = BodyLabel("")
        bar.addWidget(self.lbl_game)
        self.cb_game = ComboBox()
        # 第 0 项 AUTO，其余按 GameKind 顺序
        self._game_kinds: list[GameKind] = [
            GameKind.AUTO, GameKind.HSR, GameKind.GI,
            GameKind.HI3, GameKind.HI3P2, GameKind.ZZZ,
        ]
        for k in self._game_kinds:
            self.cb_game.addItem(GAME_DISPLAY_NAMES.get(k, k.value))
        self.cb_game.currentIndexChanged.connect(self._on_game_changed)
        bar.addWidget(self.cb_game)
        self._suppress_game_signal = False

        self.lbl_path = CaptionLabel("")
        self.lbl_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        bar.addWidget(self.lbl_path, 1)
        self.btn_resources = PushButton(FluentIcon.PHOTO, _("资源管理"))
        self.btn_resources.clicked.connect(self._open_resources)
        bar.addWidget(self.btn_resources)
        root.addLayout(bar)

        # 三栏
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(6)
        splitter.setStyleSheet("QSplitter::handle { background: transparent; }")

        self.parts_pool = PartsPool(self._state)
        self.texture_pool = TexturePool(self._state)
        self.texture_pool.refresh_requested.connect(self._refresh_texture_sources)
        self.pool_stack = QStackedWidget()
        self.pool_stack.addWidget(self.parts_pool)
        self.pool_stack.addWidget(self.texture_pool)
        splitter.addWidget(self.pool_stack)

        self.group_list = GroupList(self._state)
        splitter.addWidget(self.group_list)

        right_container = QWidget()
        right_layout = QVBoxLayout(right_container)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        self.group_meta_bar = GroupMetaBar(self._state)
        right_layout.addWidget(self.group_meta_bar)

        right_splitter = QSplitter(Qt.Vertical)
        right_splitter.setChildrenCollapsible(False)
        right_splitter.setHandleWidth(6)
        right_splitter.setStyleSheet("QSplitter::handle { background: transparent; }")
        self.stage_matrix = StageMatrix(self._state)
        self.color_matrix = ColorMatrix(self._state)
        self.matrix_stack = QStackedWidget()
        self.matrix_stack.addWidget(self.stage_matrix)
        self.matrix_stack.addWidget(self.color_matrix)
        self._state.current_group_changed.connect(self._switch_group_type)
        self.preview = PreviewPanel(self._state)
        right_splitter.addWidget(self.matrix_stack)
        right_splitter.addWidget(self.preview)
        right_splitter.setSizes([520, 320])
        right_layout.addWidget(right_splitter, 1)

        splitter.addWidget(right_container)

        splitter.setSizes([360, 360, 680])
        root.addWidget(splitter, 1)

    def retranslate_ui(self) -> None:
        self.btn_open.setText(_("打开 ini"))
        self.btn_save.setText(_("保存"))
        self.btn_history.setText(_("工程历史"))
        self.btn_rollback.setText(_("回滚历史"))
        self.lbl_game.setText(_("游戏："))
        self._suppress_game_signal = True
        for i, k in enumerate(self._game_kinds):
            self.cb_game.setItemText(i, _(GAME_DISPLAY_NAMES.get(k, k.value)))
        self._suppress_game_signal = False
        if not self.lbl_path.text() or self.lbl_path.text() == _("（未加载 ini）"):
            self.lbl_path.setText(_("（未加载 ini）"))

    def _switch_group_type(self, index) -> None:
        color = self._state.current_color_group() is not None
        self.pool_stack.setCurrentIndex(1 if color else 0)
        self.matrix_stack.setCurrentIndex(1 if color else 0)

    def _open_resources(self) -> None:
        if self._state.document() is not None:
            dialog = ResourceManager(self._state, self.window())
            dialog.exec()
            dialog.deleteLater()

    def _refresh_texture_sources(self) -> None:
        doc = self._state.document()
        if doc is None:
            return
        try:
            refreshed = parse_ini(doc.path)
        except Exception as exc:
            InfoBar.error(title=_("读取来源失败"), content=str(exc), parent=self, duration=5000)
            return
        if refreshed.source_sha256 == doc.source_sha256:
            return
        if not MessageBox(_("重新读取来源"), _("读取磁盘最新 INI，不写回文件。保留换色配置；来源变化的槽须移出重加确认，失效槽须修复或移出。普通部位变化将执行迁移。"), self.window()).exec():
            return
        migration = self._run_migration(refreshed, self._state.groups(), self._state.fixed_group(), cancel_text=_("取消刷新"))
        if migration is None:
            return
        project = self._state.texture_project()
        color = self._state.current_color_group()
        group_path = self._group_index_path(self._state.groups(), self._state.current_group())
        slot_index = self._state.current_slot_index()
        self._loading = True
        try:
            self._state.replace_document(refreshed)
            self._state.restore_project_configuration(migration.groups, migration.fixed_group, self._state.simple_skips())
            self._state.restore_textures(project)
            if color is not None:
                self._state.select_color_group(color)
            else:
                group = self._group_at_index_path(migration.groups, group_path)
                if group is None:
                    self._state.set_current_group(-1)
                else:
                    self._state.set_current_group_ref(group)
                    self._state.set_current_slot(slot_index)
        finally:
            self._loading = False
        self._schedule_persist()

    # ---- 行为 ----
    def _on_open(self) -> None:
        path, _f = QFileDialog.getOpenFileName(
            self, _("选择 ini 文件"), "", _("ini 文件 (*.ini);;所有文件 (*.*)")
        )
        if path:
            self.load_ini(path)

    def _on_history(self) -> None:
        dlg = ProjectHistoryDialog(self.window())
        if dlg.exec():
            src = dlg.selected_source_path()
            if src:
                self.load_ini(src)

    def _on_rollback_history(self) -> None:
        doc = self._state.document()
        if doc is None:
            InfoBar.warning(
                title=_("未加载 ini"),
                content=_("请先打开一个 ini。"),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=2500,
            )
            return

        dlg = RollbackHistoryDialog(doc.path, self.window())
        if not dlg.exec():
            return
        entry = dlg.selected_entry()
        if entry is None:
            return

        mb = MessageBox(
            _("确认恢复"),
            _("将用选中的历史版本覆盖当前 ini。\n恢复前会自动保存当前版本，因此可以撤销。"),
            self.window(),
        )
        mb.yesButton.setText(_("恢复"))
        mb.cancelButton.setText(_("取消"))
        if not mb.exec():
            return

        try:
            create_rollback_point(doc.path, "before_restore")
            restore_rollback_point(entry)
        except RollbackError as e:
            InfoBar.error(
                title=_("恢复失败"),
                content=str(e),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=5000,
            )
            return
        self.load_ini(str(doc.path))

    def dragEnterEvent(self, ev: QDragEnterEvent) -> None:  # noqa: N802
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()

    def dropEvent(self, ev: QDropEvent) -> None:  # noqa: N802
        for u in ev.mimeData().urls():
            p = Path(u.toLocalFile())
            if p.suffix.lower() == ".ini":
                self.load_ini(str(p))
                return
        ev.ignore()

    def _on_document_changed(self, doc: object) -> None:
        has_doc = doc is not None
        self.btn_save.setEnabled(has_doc)
        self.btn_rollback.setEnabled(has_doc)

    def _on_game_changed(self, idx: int) -> None:
        if self._suppress_game_signal:
            return
        if 0 <= idx < len(self._game_kinds):
            self._state.set_game(self._game_kinds[idx])

    def _sync_game_combo(self, kind: GameKind) -> None:
        """根据外部设置同步下拉位置，不触发回调。"""
        self._suppress_game_signal = True
        try:
            self.cb_game.setCurrentIndex(self._game_kinds.index(kind))
        except ValueError:
            self.cb_game.setCurrentIndex(0)
        self._suppress_game_signal = False

    @staticmethod
    def _group_index_path(
        groups: list[Group],
        target: Group | None,
    ) -> tuple[int, ...] | None:
        """返回目标组在树中的索引路径，用于对象树替换后恢复选中。"""
        if target is None:
            return None

        def find(nodes: list[Group], prefix: tuple[int, ...]) -> tuple[int, ...] | None:
            for index, node in enumerate(nodes):
                path = (*prefix, index)
                if node is target:
                    return path
                found = find(node.children, path)
                if found is not None:
                    return found
            return None

        return find(groups, ())

    @staticmethod
    def _group_at_index_path(
        groups: list[Group],
        path: tuple[int, ...] | None,
    ) -> Group | None:
        """在结构相同的新组树中按索引路径定位节点。"""
        if path is None:
            return None
        nodes = groups
        current = None
        for index in path:
            if not (0 <= index < len(nodes)):
                return None
            current = nodes[index]
            nodes = current.children
        return current

    def _run_migration(
        self,
        doc,
        groups,
        fixed_group,
        *,
        cancel_text: str,
    ):
        """运行与打开工程相同的迁移选择流程；取消时返回 None。"""
        preparation = prepare_migration(doc, groups, fixed_group)
        resolved = dict(preparation.resolved)
        if preparation.changes:
            mapping_dialog = MigrationMappingDialog(
                preparation.changes,
                unavailable=preparation.unavailable,
                parent=self.window(),
                cancel_text=cancel_text,
            )
            if not mapping_dialog.exec():
                return None
            for old_key, target in mapping_dialog.choices().items():
                if target is not None:
                    resolved[old_key] = target
        return apply_migration(groups, fixed_group, resolved)

    def _on_save(self) -> None:
        doc = self._state.document()
        if doc is None:
            return

        target = Path(doc.path)
        try:
            disk_doc = parse_ini(target)
        except Exception as e:  # noqa: BLE001
            InfoBar.error(
                title=_("保存前校验失败"),
                content=str(e),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=5000,
            )
            return

        migration = None
        migration_summary = None
        current_group_path = self._group_index_path(
            self._state.groups(),
            self._state.current_group(),
        )
        current_slot_index = self._state.current_slot_index()
        current_color_group = self._state.current_color_group()
        texture_project = self._state.texture_project()
        groups_for_save = self._state.groups()
        fixed_group_for_save = self._state.fixed_group()
        simple_skips_for_save = list(self._state.simple_skips())
        if disk_doc.source_sha256 != doc.source_sha256:
            migration = self._run_migration(
                disk_doc,
                groups_for_save,
                fixed_group_for_save,
                cancel_text=_("取消保存"),
            )
            if migration is None:
                return

            doc = disk_doc
            groups_for_save = migration.groups
            fixed_group_for_save = migration.fixed_group
            migration_summary = (
                migration.kept_count,
                migration.removed_count,
            )

        try:
            text = render_full_ini(
                doc,
                groups_for_save,
                self._state.game(),
                simple_skips=simple_skips_for_save,
                fixed_group=fixed_group_for_save,
                color_groups=self._state.color_groups(),
                texture_resources=texture_project.resources,
                texture_sources=texture_project.source_records,
            )
        except Exception as e:  # noqa: BLE001
            InfoBar.error(
                title=_("生成失败"),
                content=str(e),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=4000,
            )
            return

        # 覆盖源 ini 前先创建回滚点；失败则中止保存。
        try:
            rollback = create_rollback_point(target, "before_save")
        except RollbackError as e:
            InfoBar.error(
                title=_("创建回滚点失败"),
                content=str(e),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=5000,
            )
            return

        # atomic 写：先写 .tmp 再 os.replace
        tmp = target.with_suffix(target.suffix + ".tmp")
        try:
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            import os as _os
            _os.replace(tmp, target)
        except OSError as e:
            # 失败时尽量清理 tmp
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            InfoBar.error(
                title=_("保存失败"),
                content=str(e),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=4000,
            )
            return

        # 更新内存中的精确源快照，避免下一次保存把本次写回误判为外部修改。
        try:
            refreshed_doc = parse_ini(target)
        except Exception as e:  # noqa: BLE001
            InfoBar.warning(
                title=_("已保存，但刷新内存快照失败"),
                content=_("文件已写入且回滚点已创建，请重新打开 ini。\n{error}").format(
                    error=str(e)
                ),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=6000,
            )
            return
        if migration is None:
            self._state.replace_document(refreshed_doc)
        else:
            self._loading = True
            try:
                self._state.replace_document(refreshed_doc)
                self._state.restore_project_configuration(
                    migration.groups,
                    migration.fixed_group,
                    simple_skips_for_save,
                )
                self._state.restore_textures(texture_project)
                restored_group = self._group_at_index_path(
                    migration.groups,
                    current_group_path,
                )
                if current_color_group is not None:
                    self._state.select_color_group(current_color_group)
                elif restored_group is None:
                    self._state.set_current_group(-1)
                else:
                    self._state.set_current_group_ref(restored_group)
                    self._state.set_current_slot(current_slot_index)
            finally:
                self._loading = False
        self._persist_project()

        content = _("{name}（回滚点：{rollback}）").format(
            name=str(target.name), rollback=rollback.ini_path.name,
        )
        if migration_summary is not None:
            kept_count, removed_count = migration_summary
            content += _("\n保存前已迁移：保留 {kept} 个成员，移除 {removed} 个成员。").format(
                kept=kept_count,
                removed=removed_count,
            )
        InfoBar.success(
            title=_("已保存"),
            content=content,
            parent=self,
            position=InfoBarPosition.TOP,
            duration=3500 if migration_summary is not None else 2500,
        )

    def load_ini(self, path: str) -> None:
        # 整个加载流程期间挂起自动持久化，避免 set_document/set_groups 的副作用
        # 把 .iswm.json 落盘为空 groups。只有完整加载成功后才主动落盘最终状态。
        loaded = False
        self._loading = True
        try:
            loaded = self._load_ini_inner(path)
        finally:
            self._loading = False
        if loaded and self._state.document() is not None:
            self._persist_project()

    def _offer_follow_moved_project(self, doc) -> None:
        """新路径没有工程时，询问是否让指纹一致、源文件已不存在的旧工程跟随过来。"""
        candidates = find_relocation_candidates(doc.path, doc.parts_fingerprint)
        if not candidates:
            return
        mb = MessageBox(
            _("检测到 ini 已移动"),
            _("以下工程的源 ini 已不存在，但部位指纹与当前文件一致。选择要迁移到当前路径的工程，配置和回滚点都会保留；"
              "迁移完成后旧路径下的工程记录会清理。\n\n当前：{p}").format(p=str(doc.path)),
            self.window(),
        )
        combo = ComboBox(mb)
        for e in candidates:
            combo.addItem(f"{e.ini_stem}  ←  {e.source_ini_path}  ({e.saved_at})")
        mb.textLayout.addWidget(combo)
        mb.yesButton.setText(_("迁移"))
        mb.cancelButton.setText(_("不迁移"))
        if not mb.exec():
            return
        entry = candidates[max(combo.currentIndex(), 0)]
        try:
            relocate_project(entry.file_path, doc.path)
        except Exception as exc:  # noqa: BLE001
            InfoBar.error(
                title=_("工程迁移失败"), content=str(exc),
                parent=self, position=InfoBarPosition.TOP, duration=5000,
            )
            return
        InfoBar.success(
            title=_("工程已迁移"), content=str(doc.path.name),
            parent=self, position=InfoBarPosition.TOP, duration=3000,
        )

    def _load_ini_inner(self, path: str) -> bool:
        # 1. 解析
        try:
            doc = parse_ini(path)
        except Exception as e:  # noqa: BLE001
            InfoBar.error(
                title=_("打开失败"),
                content=str(e),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=4000,
            )
            return False

        # 2. 读取工程。指纹一致时直接恢复；不一致时先完成迁移选择，
        #    再注入 state，避免用户取消映射后污染当前状态或覆盖旧工程。
        try:
            texture_project = load_texture_project(doc.path)
        except Exception as exc:
            InfoBar.error(title=_("贴图工程读取失败"), content=str(exc), parent=self, duration=6000)
            return False
        self._offer_follow_moved_project(doc)
        proj = load_project(doc.path)
        project_matches = (
            proj is not None
            and bool(proj[4])
            and proj[4] == doc.parts_fingerprint
        )
        restored_groups = None
        restored_fixed_group = None
        restored_simple_skips = None
        restored_game = None
        migration_summary = None

        if proj is not None:
            (
                saved_groups,
                saved_fixed_group,
                saved_simple_skips,
                saved_game,
                _saved_fp,
            ) = proj
            restored_game = saved_game
            restored_simple_skips = saved_simple_skips
            if project_matches:
                restored_groups = saved_groups
                restored_fixed_group = saved_fixed_group
            else:
                migration = self._run_migration(
                    doc,
                    saved_groups,
                    saved_fixed_group,
                    cancel_text=_("取消打开"),
                )
                if migration is None:
                    return False
                restored_groups = migration.groups
                restored_fixed_group = migration.fixed_group
                migration_summary = (
                    migration.kept_count,
                    migration.removed_count,
                )

        # 3. 只有完全没有工程文件时，才对已有外部切换块继续使用原确认流程。
        if doc.has_user_switch_block and proj is None:
            n_keys = len(doc.key_bindings)
            n_vars = len({kb.var for kb in doc.key_bindings})
            mb = MessageBox(
                _("检测到切换逻辑"),
                _(
                    "此 ini 似乎已含切换逻辑：{kn} 个 [Key*] 节、{vn} 个用户变量。\n\n"
                    "继续打开会以「原始视角」展示——if 分支内的部位已按 (section, raw_args) 去重，"
                    "每个 drawindexed 只显示一次。"
                ).format(kn=n_keys, vn=n_vars),
                self.window(),
            )
            mb.yesButton.setText(_("继续打开"))
            mb.cancelButton.setText(_("取消"))
            if not mb.exec():
                return False

        # 4. 注入 state
        self._state.set_document(doc)
        detected = detect_game(doc.raw_lines)
        if detected != GameKind.UNKNOWN:
            self._state.set_game(detected)
            self._sync_game_combo(detected)
        else:
            self._state.set_game(GameKind.AUTO)
            self._sync_game_combo(GameKind.AUTO)
        self.lbl_path.setText(str(doc.path))

        if (
            restored_groups is not None
            and restored_fixed_group is not None
            and restored_simple_skips is not None
        ):
            self._state.restore_project_configuration(
                restored_groups,
                restored_fixed_group,
                restored_simple_skips,
            )
            try:
                gk = GameKind(restored_game)
            except (TypeError, ValueError):
                gk = GameKind.AUTO
            if gk != GameKind.AUTO:
                self._state.set_game(gk)
                self._sync_game_combo(gk)

        self._state.restore_textures(texture_project)
        roots = self._state.root_groups()
        if roots and roots[0] in self._state.color_groups():
            self._state.select_color_group(roots[0])

        # 5. 已有工程（包括本次已迁移）不重复弹解析警告。
        if doc.warnings and proj is None:
            extra = (
                _("\n...还有 {n} 条").format(n=len(doc.warnings) - 3)
                if len(doc.warnings) > 3 else ""
            )
            InfoBar.warning(
                title=_("解析警告"),
                content="\n".join(doc.warnings[:3]) + extra,
                parent=self,
                position=InfoBarPosition.TOP,
                duration=6000,
            )
        elif migration_summary is not None:
            kept_count, removed_count = migration_summary
            InfoBar.success(
                title=_("迁移完成"),
                content=_("保留 {kept} 个成员，移除 {removed} 个成员。").format(
                    kept=kept_count,
                    removed=removed_count,
                ),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=5000,
            )
        else:
            InfoBar.success(
                title=_("已加载"),
                content=str(doc.path.name),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=2500,
            )
        return True
