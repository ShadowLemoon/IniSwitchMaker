"""编辑器主页面：顶部"打开 ini" + 路径显示，下方三栏 splitter。

剥离自原 MainWindow，作为 FluentWindow 的子界面注册。
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QDragEnterEvent, QDropEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QSizePolicy,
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
    SubtitleLabel,
    isDarkTheme,
    qconfig,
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
    load_part_bundles,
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


class _PreviewPopoutWindow(QWidget):
    """独立可调整大小的非模态 INI 预览窗口，关闭时自动将 PreviewPanel 收回主界面。"""

    def __init__(self, on_dock) -> None:
        super().__init__(None, Qt.WindowType.Window)
        self._on_dock = on_dock
        self._preview: PreviewPanel | None = None
        self.resize(760, 640)
        self.setMinimumSize(460, 360)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(6, 6, 6, 6)
        self._layout.setSpacing(0)
        self._apply_theme()
        qconfig.themeChanged.connect(self._apply_theme)
        self.destroyed.connect(self._disconnect_theme)

    def _disconnect_theme(self) -> None:
        try:
            qconfig.themeChanged.disconnect(self._apply_theme)
        except (RuntimeError, TypeError):
            pass

    def _apply_theme(self, _theme=None) -> None:
        bg = "#202020" if isDarkTheme() else "#F9F9F9"
        self.setStyleSheet(f"_PreviewPopoutWindow {{ background-color: {bg}; }}")

    def attach_preview(self, preview: PreviewPanel) -> None:
        self._preview = preview
        self._layout.addWidget(preview, 1)

    def detach_preview(self) -> PreviewPanel | None:
        preview = self._preview
        if preview is not None:
            self._layout.removeWidget(preview)
            self._preview = None
        return preview

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self._preview is not None:
            self._on_dock()
        event.accept()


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
        self._preview_window: _PreviewPopoutWindow | None = None
        self._preview_popped_out: bool = False
        self._saved_splitter_sizes: list[int] | None = None
        self._watched_host_window: QWidget | None = None
        self._build_ui()
        self._state.document_changed.connect(self._on_document_changed)
        self._state.groups_changed.connect(self._schedule_persist)
        self._state.groups_changed.connect(self._update_popout_window_title)
        self._state.current_group_changed.connect(lambda _i: self._update_popout_window_title())
        self._state.game_changed.connect(lambda _g: self._schedule_persist())
        self._state.dirty_changed.connect(self._on_dirty_changed)
        qconfig.themeChanged.connect(self._apply_welcome_style)
        self.destroyed.connect(self._disconnect_theme)
        self._bind_i18n()
        # 若构造 EditorPage 前 state 已加载了文档，立即同步界面状态（绕过空态欢迎页）
        self._on_document_changed(self._state.document())

    def _disconnect_theme(self) -> None:
        try:
            qconfig.themeChanged.disconnect(self._apply_welcome_style)
        except (RuntimeError, TypeError):
            pass

    def open_ini_path(self, path: str | Path) -> None:
        """公开入口：供 MainWindow / MergePage 直接打开指定 INI 文件。"""
        self.load_ini(str(path))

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
                part_bundles=self._state.part_bundles(),
            )
        except OSError:
            pass

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(8)

        # 顶部条：工具按钮 + 省略路径 + 资源管理（全屏收敛为单一主按钮：保存）
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.btn_open = PushButton(FluentIcon.FOLDER, "")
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
        self.lbl_path.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_path.setMinimumWidth(80)
        bar.addWidget(self.lbl_path, 1)

        self.btn_resources = PushButton(FluentIcon.PHOTO, "")
        self.btn_resources.setEnabled(False)
        self.btn_resources.clicked.connect(self._open_resources)
        bar.addWidget(self.btn_resources)
        root.addLayout(bar)

        # 快捷键：Ctrl+O / Ctrl+S
        self._shortcut_open = QShortcut(QKeySequence.StandardKey.Open, self)
        self._shortcut_open.activated.connect(self._on_open)
        self._shortcut_save = QShortcut(QKeySequence.StandardKey.Save, self)
        self._shortcut_save.activated.connect(self._on_save_shortcut)

        # 内容区：空态欢迎引导页 vs 三栏编辑区
        self.content_stack = QStackedWidget()

        self.welcome_page = QWidget()
        welcome_outer = QVBoxLayout(self.welcome_page)
        welcome_outer.addStretch(1)
        self.welcome_card = QFrame()
        self.welcome_card.setObjectName("welcomeCard")
        self.welcome_card.setMaximumWidth(560)
        card_layout = QVBoxLayout(self.welcome_card)
        card_layout.setContentsMargins(32, 28, 32, 28)
        card_layout.setSpacing(14)
        self.welcome_title = SubtitleLabel("")
        self.welcome_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        card_layout.addWidget(self.welcome_title)
        self.welcome_desc = BodyLabel("")
        self.welcome_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.welcome_desc.setWordWrap(True)
        card_layout.addWidget(self.welcome_desc)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(12)
        btn_row.addStretch(1)
        self.btn_welcome_open = PrimaryPushButton(FluentIcon.FOLDER, "")
        self.btn_welcome_open.clicked.connect(self._on_open)
        btn_row.addWidget(self.btn_welcome_open)
        self.btn_welcome_history = PushButton(FluentIcon.HISTORY, "")
        self.btn_welcome_history.clicked.connect(self._on_history)
        btn_row.addWidget(self.btn_welcome_history)
        btn_row.addStretch(1)
        card_layout.addLayout(btn_row)
        self.welcome_tip = CaptionLabel("")
        self.welcome_tip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.welcome_tip.setWordWrap(True)
        card_layout.addWidget(self.welcome_tip)
        center_row = QHBoxLayout()
        center_row.addStretch(1)
        center_row.addWidget(self.welcome_card, 1)
        center_row.addStretch(1)
        welcome_outer.addLayout(center_row)
        welcome_outer.addStretch(1)
        self.content_stack.addWidget(self.welcome_page)

        # 三栏（显式锁定各栏最小宽度与水平 Ignored 策略，防止切组/切分表时子控件撑动分界线）
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(6)
        self.splitter.setStyleSheet("QSplitter::handle { background: transparent; }")

        self.parts_pool = PartsPool(self._state)
        self.texture_pool = TexturePool(self._state)
        self.texture_pool.refresh_requested.connect(self._refresh_texture_sources)
        self.pool_stack = QStackedWidget()
        self.pool_stack.setMinimumWidth(240)
        self.pool_stack.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding
        )
        self.pool_stack.addWidget(self.parts_pool)
        self.pool_stack.addWidget(self.texture_pool)
        self.splitter.addWidget(self.pool_stack)

        self.group_list = GroupList(self._state)
        self.group_list.setMinimumWidth(220)
        self.group_list.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding
        )
        self.splitter.addWidget(self.group_list)

        self.right_container = QWidget()
        self.right_container.setMinimumWidth(420)
        self.right_container.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding
        )
        right_layout = QVBoxLayout(self.right_container)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        self.group_meta_bar = GroupMetaBar(self._state)
        right_layout.addWidget(self.group_meta_bar)

        self.right_splitter = QSplitter(Qt.Vertical)
        self.right_splitter.setChildrenCollapsible(False)
        self.right_splitter.setHandleWidth(6)
        self.right_splitter.setStyleSheet("QSplitter::handle { background: transparent; }")
        self.stage_matrix = StageMatrix(self._state)
        self.color_matrix = ColorMatrix(self._state)
        self.matrix_stack = QStackedWidget()
        self.matrix_stack.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding
        )
        self.matrix_stack.addWidget(self.stage_matrix)
        self.matrix_stack.addWidget(self.color_matrix)
        self._state.current_group_changed.connect(self._switch_group_type)

        self.preview_slot = QWidget()
        self.preview_slot.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding
        )
        self.preview_slot_layout = QVBoxLayout(self.preview_slot)
        self.preview_slot_layout.setContentsMargins(0, 0, 0, 0)
        self.preview_slot_layout.setSpacing(0)

        self.preview_docked_bar = QFrame(self.preview_slot)
        self.preview_docked_bar.setObjectName("previewDockedBar")
        docked_layout = QHBoxLayout(self.preview_docked_bar)
        docked_layout.setContentsMargins(10, 4, 10, 4)
        docked_layout.setSpacing(8)
        self.lbl_preview_docked = CaptionLabel("")
        self.lbl_preview_docked.setMinimumWidth(0)
        self.lbl_preview_docked.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        docked_layout.addWidget(self.lbl_preview_docked, 1)
        self.btn_show_preview_win = PushButton(FluentIcon.VIEW, "")
        self.btn_show_preview_win.clicked.connect(self.show_preview_window)
        docked_layout.addWidget(self.btn_show_preview_win)
        self.btn_dock_preview = PushButton(FluentIcon.BACK_TO_WINDOW, "")
        self.btn_dock_preview.clicked.connect(self.dock_preview)
        docked_layout.addWidget(self.btn_dock_preview)
        self.preview_docked_bar.hide()
        self.preview_slot_layout.addWidget(self.preview_docked_bar)

        self.preview = PreviewPanel(self._state)
        self.preview.popout_requested.connect(self._on_preview_popout_requested)
        self.preview_slot_layout.addWidget(self.preview, 1)

        self.right_splitter.addWidget(self.matrix_stack)
        self.right_splitter.addWidget(self.preview_slot)
        self.right_splitter.setStretchFactor(0, 3)
        self.right_splitter.setStretchFactor(1, 1)
        self.right_splitter.setSizes([560, 180])
        right_layout.addWidget(self.right_splitter, 1)

        self.splitter.addWidget(self.right_container)

        self.splitter.setSizes([340, 320, 700])
        self.content_stack.addWidget(self.splitter)
        root.addWidget(self.content_stack, 1)
        self._apply_welcome_style()

    def _apply_welcome_style(self, _theme=None) -> None:
        dark = isDarkTheme()
        bg = "rgba(255, 255, 255, 0.04)" if dark else "rgba(0, 0, 0, 0.03)"
        bd = "rgba(255, 255, 255, 0.14)" if dark else "rgba(0, 0, 0, 0.14)"
        self.welcome_card.setStyleSheet(
            f"QFrame#welcomeCard {{ background: {bg}; border: 1.5px dashed {bd}; border-radius: 12px; }}"
        )
        bar_bg = "rgba(255, 255, 255, 0.05)" if dark else "rgba(0, 0, 0, 0.04)"
        bar_bd = "rgba(255, 255, 255, 0.12)" if dark else "rgba(0, 0, 0, 0.10)"
        self.preview_docked_bar.setStyleSheet(
            f"QFrame#previewDockedBar {{ background: {bar_bg}; border: 1px solid {bar_bd}; border-radius: 6px; margin: 2px 8px 6px 8px; }}"
        )

    # ---- 预览独立弹出与收回 ----
    def is_preview_popped_out(self) -> bool:
        return self._preview_popped_out

    def _on_preview_popout_requested(self, want_popout: bool) -> None:
        if want_popout:
            self.popout_preview()
        else:
            self.dock_preview()

    def _update_popout_window_title(self) -> None:
        if self._preview_window is None:
            return
        doc = self._state.document()
        g = self._state.selected_group()
        parts: list[str] = []
        if doc is not None:
            parts.append(doc.path.name)
        if g is not None and getattr(g, "name", ""):
            parts.append(g.name)
        suffix = " · ".join(parts)
        self._preview_window.setWindowTitle(
            _("INI 预览 - {suffix}").format(suffix=suffix) if suffix else _("INI 预览")
        )

    def popout_preview(self) -> None:
        """将 PreviewPanel 弹出到独立可缩放窗口，释放主界面档位矩阵高度。"""
        if self._preview_popped_out:
            self.show_preview_window()
            return
        sizes = self.right_splitter.sizes()
        if len(sizes) == 2 and sizes[1] > 48:
            self._saved_splitter_sizes = list(sizes)
        win = _PreviewPopoutWindow(on_dock=self.dock_preview)
        self._preview_window = win
        self._preview_popped_out = True

        self.preview.hide()
        self.preview_slot_layout.removeWidget(self.preview)
        win.attach_preview(self.preview)
        self.preview.set_popped_out(True)
        self.preview.show()

        self.preview_docked_bar.show()
        strip_h = max(40, self.preview_docked_bar.sizeHint().height() + 8)
        self.preview_slot.setMaximumHeight(strip_h)
        total_h = sum(sizes) if sizes else 740
        self.right_splitter.setSizes([max(200, total_h - strip_h), strip_h])

        self._update_popout_window_title()
        host = self.window()
        if host is not None and host is not self:
            host.installEventFilter(self)
            self._watched_host_window = host
        win.show()
        win.raise_()
        win.activateWindow()

    def show_preview_window(self) -> None:
        """激活并前置当前弹出的独立预览窗口。"""
        if self._preview_window is None:
            return
        if self._preview_window.isMinimized():
            self._preview_window.showNormal()
        else:
            self._preview_window.show()
        self._preview_window.raise_()
        self._preview_window.activateWindow()

    def dock_preview(self) -> None:
        """将独立窗口中的 PreviewPanel 收回主界面下方。"""
        if not self._preview_popped_out:
            return
        self._preview_popped_out = False
        win = self._preview_window
        self._preview_window = None

        self.preview.hide()
        if win is not None:
            win.detach_preview()
        self.preview_slot_layout.addWidget(self.preview, 1)
        self.preview.set_popped_out(False)
        self.preview.show()
        self.preview_docked_bar.hide()

        self.preview_slot.setMaximumHeight(16777215)
        self.right_splitter.setSizes(self._saved_splitter_sizes or [560, 180])

        if self._watched_host_window is not None:
            try:
                self._watched_host_window.removeEventFilter(self)
            except RuntimeError:
                pass
            self._watched_host_window = None
        if win is not None:
            win.hide()
            win.deleteLater()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self._watched_host_window and event.type() == QEvent.Type.Close:
            self.dock_preview()
        return super().eventFilter(watched, event)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self.dock_preview()
        super().closeEvent(event)

    def _on_save_shortcut(self) -> None:
        if self.btn_save.isEnabled():
            self._on_save()

    def _on_dirty_changed(self, dirty: bool) -> None:
        if dirty:
            self.btn_save.setText(_("● 保存"))
            self.btn_save.setToolTip(_("有尚未写回源 INI 的更改（工程已自动暂存）；按 Ctrl+S 保存写回"))
        else:
            self.btn_save.setText(_("保存"))
            self.btn_save.setToolTip(_("将当前配置写回源 INI 并自动创建回滚点（Ctrl+S）"))

    def _update_path_label(self) -> None:
        doc = self._state.document()
        if doc is None:
            self.lbl_path.setText(_("（未加载 ini）"))
            self.lbl_path.setToolTip("")
            return
        full = str(doc.path)
        self.lbl_path.setToolTip(full)
        parent_name = doc.path.parent.name
        display = f"{parent_name}/{doc.path.name}" if parent_name else doc.path.name
        self.lbl_path.setText(display)

    def retranslate_ui(self) -> None:
        self.btn_open.setText(_("打开 ini"))
        self.btn_open.setToolTip(_("打开 3DMigoto INI 文件（Ctrl+O）"))
        self._on_dirty_changed(self._state.unsaved_ini_changes)
        self.btn_history.setText(_("工程历史"))
        self.btn_rollback.setText(_("回滚历史"))
        self.btn_resources.setText(_("资源管理"))
        self.lbl_game.setText(_("游戏："))
        self._suppress_game_signal = True
        for i, k in enumerate(self._game_kinds):
            self.cb_game.setItemText(i, _(GAME_DISPLAY_NAMES.get(k, k.value)))
        self._suppress_game_signal = False
        self.welcome_title.setText(_("开始编辑 3DMigoto INI 切换组"))
        self.welcome_desc.setText(_("将 .ini 文件拖入此窗口，或点击下方按钮选择要编辑的模组 INI。"))
        self.btn_welcome_open.setText(_("打开 INI 文件"))
        self.btn_welcome_history.setText(_("工程历史"))
        self.welcome_tip.setText(_("支持多层嵌套子组与分表、简单跳过 IB、独立贴图换色，保存前自动创建回滚点。"))
        self.lbl_preview_docked.setText(_("INI 预览已弹出到独立窗口"))
        self.btn_show_preview_win.setText(_("显示窗口"))
        self.btn_dock_preview.setText(_("收回主界面"))
        self._update_popout_window_title()
        self._update_path_label()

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
        migration = self._run_migration(
            refreshed,
            self._state.groups(),
            self._state.fixed_group(),
            part_bundles=self._state.part_bundles(),
            color_groups=self._state.color_groups(),
            cancel_text=_("取消刷新"),
        )
        if migration is None:
            return
        project = self._state.texture_project()
        color = self._state.current_color_group()
        color_idx = (
            self._state.color_groups().index(color)
            if color is not None and color in self._state.color_groups()
            else -1
        )
        project.color_groups = migration.color_groups
        group_path = self._group_index_path(self._state.groups(), self._state.current_group())
        slot_index = self._state.current_slot_index()
        self._loading = True
        try:
            self._state.replace_document(refreshed)
            self._state.restore_project_configuration(
                migration.groups,
                migration.fixed_group,
                self._state.simple_skips(),
                part_bundles=migration.part_bundles,
            )
            self._state.restore_textures(project)
            if 0 <= color_idx < len(migration.color_groups):
                self._state.select_color_group(migration.color_groups[color_idx])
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
        self.btn_resources.setEnabled(has_doc)
        self.content_stack.setCurrentIndex(1 if has_doc else 0)
        self._update_popout_window_title()
        self._update_path_label()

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
        part_bundles=None,
        color_groups=None,
        cancel_text: str,
    ):
        """运行与打开工程相同的迁移选择流程；取消时返回 None。"""
        preparation = prepare_migration(
            doc,
            groups,
            fixed_group,
            part_bundles=part_bundles,
            color_groups=color_groups,
        )
        resolved = dict(preparation.resolved)
        if preparation.changes:
            mapping_dialog = MigrationMappingDialog(
                preparation.changes,
                unavailable=preparation.unavailable,
                parent=self.window(),
                cancel_text=cancel_text,
                groups=groups,
                fixed_group=fixed_group,
            )
            if not mapping_dialog.exec():
                return None
            for old_key, target in mapping_dialog.choices().items():
                if target is not None:
                    resolved[old_key] = target
        return apply_migration(
            groups,
            fixed_group,
            resolved,
            part_bundles=part_bundles,
            color_groups=color_groups,
        )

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
        current_color_index = (
            self._state.color_groups().index(current_color_group)
            if current_color_group is not None
            and current_color_group in self._state.color_groups()
            else -1
        )
        texture_project = self._state.texture_project()
        groups_for_save = self._state.groups()
        fixed_group_for_save = self._state.fixed_group()
        simple_skips_for_save = list(self._state.simple_skips())
        part_bundles_for_save = self._state.part_bundles()
        color_groups_for_save = list(self._state.color_groups())
        if disk_doc.source_sha256 != doc.source_sha256:
            migration = self._run_migration(
                disk_doc,
                groups_for_save,
                fixed_group_for_save,
                part_bundles=part_bundles_for_save,
                color_groups=color_groups_for_save,
                cancel_text=_("取消保存"),
            )
            if migration is None:
                return

            doc = disk_doc
            groups_for_save = migration.groups
            fixed_group_for_save = migration.fixed_group
            part_bundles_for_save = migration.part_bundles
            color_groups_for_save = migration.color_groups
            texture_project.color_groups = migration.color_groups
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
                color_groups=color_groups_for_save,
                texture_resources=texture_project.resources,
                texture_sources=texture_project.source_records,
                part_bundles=part_bundles_for_save,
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

        # atomic 写：先按原编码写 .tmp 原始字节再 os.replace，保留编码与行尾（避免 \r\r\n）
        enc = doc.encoding or "utf-8"
        try:
            payload = text.encode(enc)
        except (LookupError, UnicodeEncodeError):
            payload = text.encode("utf-8")
        tmp = target.with_suffix(target.suffix + ".tmp")
        try:
            tmp.write_bytes(payload)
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
                    part_bundles=migration.part_bundles,
                )
                self._state.restore_textures(texture_project)
                restored_group = self._group_at_index_path(
                    migration.groups,
                    current_group_path,
                )
                if 0 <= current_color_index < len(migration.color_groups):
                    self._state.select_color_group(
                        migration.color_groups[current_color_index]
                    )
                elif restored_group is None:
                    self._state.set_current_group(-1)
                else:
                    self._state.set_current_group_ref(restored_group)
                    self._state.set_current_slot(current_slot_index)
            finally:
                self._loading = False
        self._persist_project()
        self._state.set_dirty(False)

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
            self._state.set_dirty(False)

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
        try:
            saved_bundles = load_part_bundles(doc.path)
        except Exception as exc:
            InfoBar.error(
                title=_("工程读取失败"),
                content=str(exc),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=6000,
            )
            return False
        proj = load_project(doc.path)
        project_matches = (
            proj is not None
            and bool(proj[4])
            and proj[4] == doc.parts_fingerprint
        )
        restored_groups = None
        restored_fixed_group = None
        restored_simple_skips = None
        restored_bundles = None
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
                restored_bundles = saved_bundles
            else:
                migration = self._run_migration(
                    doc,
                    saved_groups,
                    saved_fixed_group,
                    part_bundles=saved_bundles,
                    color_groups=texture_project.color_groups,
                    cancel_text=_("取消打开"),
                )
                if migration is None:
                    return False
                restored_groups = migration.groups
                restored_fixed_group = migration.fixed_group
                restored_bundles = migration.part_bundles
                texture_project.color_groups = migration.color_groups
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
        self._update_path_label()

        if (
            restored_groups is not None
            and restored_fixed_group is not None
            and restored_simple_skips is not None
        ):
            self._state.restore_project_configuration(
                restored_groups,
                restored_fixed_group,
                restored_simple_skips,
                part_bundles=restored_bundles,
            )
            try:
                gk = GameKind(restored_game)
            except (TypeError, ValueError):
                gk = GameKind.AUTO
            if gk != GameKind.AUTO:
                self._state.set_game(gk)
                self._sync_game_combo(gk)

        self._state.restore_textures(texture_project)
        non_fixed_roots = [
            g for g in self._state.root_groups()
            if not (isinstance(g, Group) and g.is_default_fixed)
        ]
        if non_fixed_roots and non_fixed_roots[0] in self._state.color_groups():
            self._state.select_color_group(non_fixed_roots[0])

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
