"""多 Mod 聚合切换（Namespace 合并）页面 — v2 双栏工作台。

- 自动识别既有合并（ISWM 托管 / 第三方 Namespace / 经典内联）并提供可回滚的一键接管。
- 左侧以「Mod 单元」卡片收敛压缩合并包与子目录附件，提供显式 3 态控制（切换 / 禁用 / 常驻；附件：随档 / 常驻 / 禁用）。
- 右侧提供紧凑配置表单、跨目录全局切换顺序队列（支持同档组合与拆出），以及实时磁盘变更 / 主 INI / 执行日志预览。
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QDragEnterEvent, QDropEvent, QFont
from PySide6.QtWidgets import (
    QButtonGroup,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    CheckBox,
    DropDownPushButton,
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
    ScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    TogglePushButton,
    ToolButton,
    isDarkTheme,
    qconfig,
    setCustomStyleSheet,
)

from app.core.mod_merger import (
    AddonItem,
    AddonMode,
    DirectoryInspection,
    DirectoryPrefixReport,
    DiskOperationPreview,
    Disposition,
    EnableReport,
    MergeConfigV2,
    MergeError,
    MergePlanV2,
    MergePreviewResult,
    MergeSlotSpec,
    MergeV2Result,
    ModUnit,
    RestoreResult,
    build_merge_preview,
    enable_disabled_ini,
    execute_merge_v2,
    expand_unpacked_units,
    inspect_merge_directory,
    plan_remove_directory_prefix,
    remove_directory_prefix,
    rollback_takeover_snapshot,
    split_and_enable_all,
)
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.ui.group_meta_bar import show_key_picker_menu
from app.ui.info_bar import InfoBar


def _theme_tokens(dark: bool | None = None) -> dict[str, str]:
    if dark is None:
        dark = isDarkTheme()
    if dark:
        return {
            "text_fg": "#F3F3F5",
            "card_bg": "rgba(255, 255, 255, 0.04)",
            "card_bd": "rgba(255, 255, 255, 0.09)",
            "inner_bg": "rgba(255, 255, 255, 0.03)",
            "inner_bd": "rgba(255, 255, 255, 0.08)",
            "divider": "rgba(255, 255, 255, 0.08)",
            "muted_fg": "#A8A8B2",
            "subtle_fg": "#8E8E98",
            "primary_fg": "#60CDFF",
            "primary_bg": "rgba(96, 205, 255, 0.16)",
            "primary_bd": "rgba(96, 205, 255, 0.42)",
            "success_fg": "#6CCB5F",
            "success_bg": "rgba(108, 203, 95, 0.16)",
            "success_bd": "rgba(108, 203, 95, 0.42)",
            "warning_fg": "#F5B942",
            "warning_bg": "rgba(245, 185, 66, 0.16)",
            "warning_bd": "rgba(245, 185, 66, 0.42)",
            "error_fg": "#FF99A4",
            "error_bg": "rgba(255, 153, 164, 0.16)",
            "error_bd": "rgba(255, 153, 164, 0.40)",
            "muted_bg": "rgba(255, 255, 255, 0.06)",
            "muted_bd": "rgba(255, 255, 255, 0.13)",
            "seg_bg": "rgba(0, 0, 0, 0.24)",
            "seg_bd": "rgba(255, 255, 255, 0.11)",
            "seg_fg": "#C8C8D2",
            "seg_hover": "rgba(255, 255, 255, 0.08)",
            "btn_bg": "rgba(255, 255, 255, 0.055)",
            "btn_bd": "rgba(255, 255, 255, 0.11)",
            "btn_hover": "rgba(255, 255, 255, 0.10)",
            "btn_dis_fg": "rgba(255, 255, 255, 0.32)",
        }
    return {
        "text_fg": "#1B1B1F",
        "card_bg": "rgba(255, 255, 255, 0.78)",
        "card_bd": "rgba(0, 0, 0, 0.08)",
        "inner_bg": "rgba(0, 0, 0, 0.025)",
        "inner_bd": "rgba(0, 0, 0, 0.075)",
        "divider": "rgba(0, 0, 0, 0.08)",
        "muted_fg": "#5F6368",
        "subtle_fg": "#70757A",
        "primary_fg": "#005FB8",
        "primary_bg": "rgba(0, 95, 184, 0.11)",
        "primary_bd": "rgba(0, 95, 184, 0.34)",
        "success_fg": "#0F7B0F",
        "success_bg": "rgba(15, 123, 15, 0.11)",
        "success_bd": "rgba(15, 123, 15, 0.34)",
        "warning_fg": "#9D5D00",
        "warning_bg": "rgba(157, 93, 0, 0.12)",
        "warning_bd": "rgba(157, 93, 0, 0.36)",
        "error_fg": "#C42B1C",
        "error_bg": "rgba(196, 43, 28, 0.10)",
        "error_bd": "rgba(196, 43, 28, 0.32)",
        "muted_bg": "rgba(0, 0, 0, 0.045)",
        "muted_bd": "rgba(0, 0, 0, 0.10)",
        "seg_bg": "rgba(0, 0, 0, 0.04)",
        "seg_bd": "rgba(0, 0, 0, 0.10)",
        "seg_fg": "#3F4348",
        "seg_hover": "rgba(0, 0, 0, 0.06)",
        "btn_bg": "rgba(255, 255, 255, 0.85)",
        "btn_bd": "rgba(0, 0, 0, 0.11)",
        "btn_hover": "rgba(0, 0, 0, 0.05)",
        "btn_dis_fg": "rgba(0, 0, 0, 0.32)",
    }


def _mono_font(point_size: int = 9) -> QFont:
    font = QFont("Cascadia Mono")
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setPointSize(point_size)
    return font


def _make_badge(
    text: str,
    tone: str = "muted",
    *,
    mono: bool = False,
    bold: bool = False,
    parent: QWidget | None = None,
) -> QLabel:
    t = _theme_tokens()
    fg = t.get(f"{tone}_fg", t["muted_fg"])
    bg = t.get(f"{tone}_bg", t["muted_bg"])
    bd = t.get(f"{tone}_bd", t["muted_bd"])
    lbl = QLabel(text, parent)
    lbl.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
    if mono:
        lbl.setFont(_mono_font(9))
    weight = "font-weight: 600;" if bold else ""
    lbl.setStyleSheet(
        f"QLabel {{ color: {fg}; background: {bg}; border: 1px solid {bd}; "
        f"border-radius: 4px; padding: 1px 6px; font-size: 11px; {weight} }}"
    )
    return lbl


def _make_link_button(
    text: str,
    tone: str = "primary",
    parent: QWidget | None = None,
) -> PushButton:
    t_light = _theme_tokens(False)
    t_dark = _theme_tokens(True)
    fg_l = t_light.get(f"{tone}_fg", t_light["primary_fg"])
    fg_d = t_dark.get(f"{tone}_fg", t_dark["primary_fg"])
    btn = PushButton(text, parent)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
    btn.setFixedHeight(20)
    setCustomStyleSheet(
        btn,
        f"PushButton, QPushButton {{ border: none; background: transparent; color: {fg_l}; "
        "padding: 0px 2px; font-size: 11px; }"
        f"PushButton:hover, QPushButton:hover {{ text-decoration: underline; color: {fg_l}; background: transparent; }}",
        f"PushButton, QPushButton {{ border: none; background: transparent; color: {fg_d}; "
        "padding: 0px 2px; font-size: 11px; }"
        f"PushButton:hover, QPushButton:hover {{ text-decoration: underline; color: {fg_d}; background: transparent; }}",
    )
    return btn


def _make_compact_action_button(
    text: str,
    parent: QWidget | None = None,
) -> PushButton:
    """槽位卡片内紧凑动作按钮（上移/下移/并入上档），避免 Fluent 默认大内边距截断文字。"""
    t_l = _theme_tokens(False)
    t_d = _theme_tokens(True)
    btn = PushButton(text, parent)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setFixedHeight(25)
    setCustomStyleSheet(
        btn,
        f"PushButton, QPushButton {{ background: {t_l['btn_bg']}; color: {t_l['text_fg']}; "
        f"border: 1px solid {t_l['btn_bd']}; border-radius: 5px; padding: 1px 8px; font-size: 11px; }}"
        f"PushButton:hover, QPushButton:hover {{ background: {t_l['btn_hover']}; }}"
        f"PushButton:disabled, QPushButton:disabled {{ color: {t_l['btn_dis_fg']}; background: transparent; }}",
        f"PushButton, QPushButton {{ background: {t_d['btn_bg']}; color: {t_d['text_fg']}; "
        f"border: 1px solid {t_d['btn_bd']}; border-radius: 5px; padding: 1px 8px; font-size: 11px; }}"
        f"PushButton:hover, QPushButton:hover {{ background: {t_d['btn_hover']}; }}"
        f"PushButton:disabled, QPushButton:disabled {{ color: {t_d['btn_dis_fg']}; background: transparent; }}",
    )
    return btn


def _clear_layout_widgets(layout: QVBoxLayout) -> None:
    """安全清理动态子控件：先 hide() 再 deleteLater()，避免晋升为空白顶层窗口。"""
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            break
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.deleteLater()
        else:
            child_layout = item.layout()
            if child_layout is not None:
                _clear_nested_layout(child_layout)


def _clear_nested_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            break
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.deleteLater()
        elif item.layout() is not None:
            _clear_nested_layout(item.layout())


class _SegmentedControl(QFrame):
    """紧凑 3 态分段按钮组（基于 TogglePushButton，带语义色激活反馈）。"""

    value_changed = Signal(str)

    def __init__(
        self,
        options: tuple[tuple[str, str, str], ...],
        current: str,
        *,
        height: int = 25,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("segGroup")
        self._buttons: dict[str, TogglePushButton] = {}
        self._tones: dict[str, str] = {}
        self._current = current
        self._height = height

        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)

        self._btn_group = QButtonGroup(self)
        self._btn_group.setExclusive(True)
        for value, label, tone in options:
            btn = TogglePushButton(label, self)
            btn.setFixedHeight(height)
            btn.setMinimumWidth(46 if height >= 25 else 42)
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._btn_group.addButton(btn)
            btn.setChecked(value == current)
            btn.clicked.connect(lambda _c=False, v=value: self._on_clicked(v))
            self._buttons[value] = btn
            self._tones[value] = tone
            lay.addWidget(btn)

        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.apply_theme()

    def button(self, value: str) -> TogglePushButton | None:
        return self._buttons.get(value)

    def _on_clicked(self, value: str) -> None:
        if value == self._current:
            self._sync_checked()
            return
        self._current = value
        self._sync_checked()
        self.value_changed.emit(value)

    def _sync_checked(self) -> None:
        for val, btn in self._buttons.items():
            btn.blockSignals(True)
            btn.setChecked(val == self._current)
            btn.blockSignals(False)

    def apply_theme(self) -> None:
        t = _theme_tokens()
        t_l = _theme_tokens(False)
        t_d = _theme_tokens(True)
        self.setStyleSheet(
            f"QFrame#segGroup {{ background: {t['seg_bg']}; "
            f"border: 1px solid {t['seg_bd']}; border-radius: 6px; }}"
        )
        font_px = 11 if self._height < 25 else 12
        for val, btn in self._buttons.items():
            tone = self._tones[val]
            qss_l = (
                f"PushButton, QPushButton {{ background: transparent; border: 1px solid transparent; "
                f"border-radius: 4px; padding: 1px 8px; font-size: {font_px}px; color: {t_l['seg_fg']}; }}"
                f"PushButton:hover, QPushButton:hover {{ background: {t_l['seg_hover']}; color: {t_l['text_fg']}; }}"
                f"PushButton:checked, QPushButton:checked {{ background: {t_l[f'{tone}_bg']}; "
                f"color: {t_l[f'{tone}_fg']}; border: 1px solid {t_l[f'{tone}_bd']}; font-weight: 600; }}"
            )
            qss_d = (
                f"PushButton, QPushButton {{ background: transparent; border: 1px solid transparent; "
                f"border-radius: 4px; padding: 1px 8px; font-size: {font_px}px; color: {t_d['seg_fg']}; }}"
                f"PushButton:hover, QPushButton:hover {{ background: {t_d['seg_hover']}; color: {t_d['text_fg']}; }}"
                f"PushButton:checked, QPushButton:checked {{ background: {t_d[f'{tone}_bg']}; "
                f"color: {t_d[f'{tone}_fg']}; border: 1px solid {t_d[f'{tone}_bd']}; font-weight: 600; }}"
            )
            setCustomStyleSheet(btn, qss_l, qss_d)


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
    """目录模组合并 v2 工作台：自动勘察、一键接管、3 态处置、跨目录排档与实时预演。"""

    open_in_editor_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("mergePage")
        self.setAcceptDrops(True)

        self._root: Path | None = None
        self._inspection: DirectoryInspection | None = None
        self._unit_dispositions: dict[str, Disposition] = {}
        self._addon_modes: dict[str, AddonMode] = {}
        self._slots: list[MergeSlotSpec] = []
        self._unpacked_unit_ids: list[str] = []
        self._takeover_accepted: bool = False

        self._filter_mode: str = "all"
        self._expanded_units: set[str] = set()
        self._preview_tab: str = "plan"
        self._preview_visible: bool = True
        self._last_preview: MergePreviewResult | None = None
        self._last_master_path: Path | None = None
        self._last_dir_prefix: str = "DISABLED"
        self._suspend_config_events: bool = False
        self._busy: bool = False

        self._thread: QThread | None = None
        self._worker: _TaskWorker | None = None
        self._unit_cards: dict[str, QFrame] = {}
        self._unit_controls: dict[str, _SegmentedControl] = {}
        self._addon_controls: dict[str, _SegmentedControl] = {}
        self._slot_cards: list[QFrame] = []

        self._build_ui()
        qconfig.themeChanged.connect(self._on_theme_changed)
        self.destroyed.connect(self._disconnect_theme)
        self._bind_i18n()

    def _disconnect_theme(self) -> None:
        try:
            qconfig.themeChanged.disconnect(self._on_theme_changed)
        except (RuntimeError, TypeError):
            pass

    def _on_theme_changed(self, _theme) -> None:
        self._apply_styles()
        if self._inspection is not None:
            self._render_all()

    # ---- UI 构建 ----
    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 12, 16, 14)
        root_layout.setSpacing(8)

        # 1. 顶部目录栏与维护下拉菜单
        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)

        self.btn_folder = PushButton(FluentIcon.FOLDER, "")
        self.btn_folder.clicked.connect(self._on_choose_directory)
        top_bar.addWidget(self.btn_folder)

        self.lbl_path = CaptionLabel("")
        self.lbl_path.setFont(_mono_font(9))
        self.lbl_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_path.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top_bar.addWidget(self.lbl_path, 1)

        self.btn_scan = PushButton(FluentIcon.SYNC, "")
        self.btn_scan.clicked.connect(self._on_refresh_clicked)
        self.btn_scan.setEnabled(False)
        top_bar.addWidget(self.btn_scan)

        self.maintenance_menu = RoundMenu(parent=self)
        self.act_rollback_snapshot = Action(FluentIcon.HISTORY, "")
        self.act_rollback_snapshot.triggered.connect(self._on_rollback_takeover)
        self.act_split_restore = Action(FluentIcon.POWER_BUTTON, "")
        self.act_split_restore.triggered.connect(self._on_split_restore)
        self.act_remove_prefix = Action(FluentIcon.REMOVE, "")
        self.act_remove_prefix.triggered.connect(self._on_remove_directory_prefix)
        self.maintenance_menu.addAction(self.act_rollback_snapshot)
        self.maintenance_menu.addAction(self.act_split_restore)
        self.maintenance_menu.addSeparator()
        self.maintenance_menu.addAction(self.act_remove_prefix)

        self.btn_maintenance = DropDownPushButton(FluentIcon.SETTING, "")
        self.btn_maintenance.setMenu(self.maintenance_menu)
        self.btn_maintenance.setEnabled(False)
        top_bar.addWidget(self.btn_maintenance)

        root_layout.addLayout(top_bar)

        self.progress = IndeterminateProgressBar(self)
        self.progress.setVisible(False)
        root_layout.addWidget(self.progress)

        # 2. 接管 / 托管状态条（clean 目录自动隐藏）
        self.status_banner = QFrame(self)
        self.status_banner.setObjectName("mergeStatusBanner")
        sb_layout = QHBoxLayout(self.status_banner)
        sb_layout.setContentsMargins(10, 6, 10, 6)
        sb_layout.setSpacing(8)
        self.lbl_status_badge = QLabel("", self.status_banner)
        self.lbl_status_badge.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        sb_layout.addWidget(self.lbl_status_badge)
        self.lbl_status_text = CaptionLabel("", self.status_banner)
        self.lbl_status_text.setWordWrap(True)
        sb_layout.addWidget(self.lbl_status_text, 1)
        self.btn_takeover = PrimaryPushButton("", self.status_banner)
        self.btn_takeover.setFixedHeight(28)
        self.btn_takeover.clicked.connect(self._on_takeover_clicked)
        sb_layout.addWidget(self.btn_takeover)
        self.btn_rollback_banner = PushButton(FluentIcon.HISTORY, "", self.status_banner)
        self.btn_rollback_banner.setFixedHeight(28)
        self.btn_rollback_banner.clicked.connect(self._on_rollback_takeover)
        sb_layout.addWidget(self.btn_rollback_banner)
        self.status_banner.hide()
        root_layout.addWidget(self.status_banner)

        # 3. 勘察告警条（无警告时隐藏）
        self.warning_banner = QFrame(self)
        self.warning_banner.setObjectName("mergeWarningBanner")
        wb_layout = QHBoxLayout(self.warning_banner)
        wb_layout.setContentsMargins(10, 5, 10, 5)
        wb_layout.setSpacing(8)
        self.lbl_warning_badge = QLabel("", self.warning_banner)
        self.lbl_warning_badge.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        wb_layout.addWidget(self.lbl_warning_badge)
        self.lbl_warning_text = CaptionLabel("", self.warning_banner)
        self.lbl_warning_text.setWordWrap(True)
        wb_layout.addWidget(self.lbl_warning_text, 1)
        self.warning_banner.hide()
        root_layout.addWidget(self.warning_banner)

        # 4. 主内容区：欢迎空态 vs 双栏工作台
        self.content_stack = QStackedWidget(self)
        root_layout.addWidget(self.content_stack, 1)

        # 4a. 未选目录空态
        empty_page = QWidget(self.content_stack)
        empty_outer = QVBoxLayout(empty_page)
        empty_outer.addStretch(1)
        self.empty_card = QFrame(empty_page)
        self.empty_card.setObjectName("mergeEmptyCard")
        self.empty_card.setMaximumWidth(460)
        ec_layout = QVBoxLayout(self.empty_card)
        ec_layout.setContentsMargins(28, 28, 28, 28)
        ec_layout.setSpacing(12)
        ec_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_empty_title = SubtitleLabel("", self.empty_card)
        self.lbl_empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_empty_desc = CaptionLabel("", self.empty_card)
        self.lbl_empty_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_empty_desc.setWordWrap(True)
        self.btn_empty_folder = PrimaryPushButton(FluentIcon.FOLDER, "", self.empty_card)
        self.btn_empty_folder.clicked.connect(self._on_choose_directory)
        ec_layout.addWidget(self.lbl_empty_title)
        ec_layout.addWidget(self.lbl_empty_desc)
        ec_layout.addWidget(self.btn_empty_folder, 0, Qt.AlignmentFlag.AlignCenter)
        empty_outer.addWidget(self.empty_card, 0, Qt.AlignmentFlag.AlignCenter)
        empty_outer.addStretch(1)
        self.content_stack.addWidget(empty_page)

        # 4b. 双栏工作台（约 7:5）
        self.main_splitter = QSplitter(Qt.Orientation.Horizontal, self.content_stack)
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.setHandleWidth(8)
        self.main_splitter.setStyleSheet("QSplitter::handle { background: transparent; }")

        # ---- 左栏：Mod 单元卡片列表 ----
        self.units_pane = QFrame(self.main_splitter)
        self.units_pane.setObjectName("mergePaneCard")
        units_pane_lay = QVBoxLayout(self.units_pane)
        units_pane_lay.setContentsMargins(12, 10, 12, 10)
        units_pane_lay.setSpacing(8)

        units_header = QHBoxLayout()
        units_header.setSpacing(8)
        self.lbl_units_title = StrongBodyLabel("", self.units_pane)
        units_header.addWidget(self.lbl_units_title)
        self.lbl_units_summary = CaptionLabel("", self.units_pane)
        units_header.addWidget(self.lbl_units_summary)
        units_header.addStretch(1)

        self.btn_filter_all = TogglePushButton("", self.units_pane)
        self.btn_filter_switch = TogglePushButton("", self.units_pane)
        self.btn_filter_disable = TogglePushButton("", self.units_pane)
        self.btn_filter_standalone = TogglePushButton("", self.units_pane)
        self._filter_buttons: dict[str, TogglePushButton] = {
            "all": self.btn_filter_all,
            "switch": self.btn_filter_switch,
            "disable": self.btn_filter_disable,
            "standalone": self.btn_filter_standalone,
        }
        self._filter_btn_group = QButtonGroup(self)
        self._filter_btn_group.setExclusive(True)
        for mode_key, btn in self._filter_buttons.items():
            btn.setFixedHeight(26)
            self._filter_btn_group.addButton(btn)
            btn.setChecked(mode_key == "all")
            btn.clicked.connect(lambda _c=False, m=mode_key: self.set_filter_mode(m))
            units_header.addWidget(btn)
        units_pane_lay.addLayout(units_header)

        self.units_scroll = ScrollArea(self.units_pane)
        self.units_scroll.setWidgetResizable(True)
        self.units_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.units_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.units_container = QWidget()
        self.units_container.setStyleSheet("QWidget { background: transparent; }")
        self.units_layout = QVBoxLayout(self.units_container)
        self.units_layout.setContentsMargins(0, 0, 4, 0)
        self.units_layout.setSpacing(8)
        self.units_layout.addStretch(1)
        self.units_scroll.setWidget(self.units_container)
        units_pane_lay.addWidget(self.units_scroll, 1)

        self.main_splitter.addWidget(self.units_pane)

        # ---- 右栏：紧凑配置 + 切换顺序队列 + 可折叠预览/日志 ----
        right_pane = QWidget(self.main_splitter)
        right_lay = QVBoxLayout(right_pane)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(8)

        # 右上：紧凑 2x2 配置卡片
        self.config_card = QFrame(right_pane)
        self.config_card.setObjectName("mergeConfigCard")
        cfg_lay = QVBoxLayout(self.config_card)
        cfg_lay.setContentsMargins(12, 10, 12, 10)
        cfg_lay.setSpacing(8)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)

        self.lbl_character = CaptionLabel("", self.config_card)
        self.edit_character = LineEdit(self.config_card)
        self.edit_character.setFont(_mono_font(9))
        self.edit_character.textChanged.connect(self._on_config_edited)

        self.lbl_output = CaptionLabel("", self.config_card)
        self.edit_output = LineEdit(self.config_card)
        self.edit_output.setFont(_mono_font(9))
        self.edit_output.setText("merged.ini")
        self.edit_output.textChanged.connect(self._on_config_edited)

        self.lbl_key = CaptionLabel("", self.config_card)
        key_wrap = QWidget(self.config_card)
        key_lay = QHBoxLayout(key_wrap)
        key_lay.setContentsMargins(0, 0, 0, 0)
        key_lay.setSpacing(4)
        self.edit_key = LineEdit(key_wrap)
        self.edit_key.setFont(_mono_font(9))
        self.edit_key.setText("VK_RIGHT")
        self.edit_key.textChanged.connect(self._on_config_edited)
        self.btn_pick_key = ToolButton(FluentIcon.CHEVRON_DOWN_MED, key_wrap)
        self.btn_pick_key.setFixedWidth(30)
        self.btn_pick_key.clicked.connect(self._on_pick_key)
        key_lay.addWidget(self.edit_key, 1)
        key_lay.addWidget(self.btn_pick_key)

        self.lbl_back = CaptionLabel("", self.config_card)
        back_wrap = QWidget(self.config_card)
        back_lay = QHBoxLayout(back_wrap)
        back_lay.setContentsMargins(0, 0, 0, 0)
        back_lay.setSpacing(4)
        self.edit_back = LineEdit(back_wrap)
        self.edit_back.setFont(_mono_font(9))
        self.edit_back.textChanged.connect(self._on_config_edited)
        self.btn_pick_back = ToolButton(FluentIcon.CHEVRON_DOWN_MED, back_wrap)
        self.btn_pick_back.setFixedWidth(30)
        self.btn_pick_back.clicked.connect(self._on_pick_back)
        back_lay.addWidget(self.edit_back, 1)
        back_lay.addWidget(self.btn_pick_back)

        grid.addWidget(self.lbl_character, 0, 0)
        grid.addWidget(self.lbl_output, 0, 1)
        grid.addWidget(self.edit_character, 1, 0)
        grid.addWidget(self.edit_output, 1, 1)
        grid.addWidget(self.lbl_key, 2, 0)
        grid.addWidget(self.lbl_back, 2, 1)
        grid.addWidget(key_wrap, 3, 0)
        grid.addWidget(back_wrap, 3, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        cfg_lay.addLayout(grid)

        check_row = QHBoxLayout()
        check_row.setSpacing(16)
        self.check_active = CheckBox("", self.config_card)
        self.check_active.setChecked(True)
        self.check_active.toggled.connect(self._on_config_edited)
        self.check_keep = CheckBox("", self.config_card)
        self.check_keep.toggled.connect(self._on_config_edited)
        check_row.addWidget(self.check_active)
        check_row.addWidget(self.check_keep)
        check_row.addStretch(1)
        cfg_lay.addLayout(check_row)

        right_lay.addWidget(self.config_card)

        # 右中 + 右下：纵向可调分割（切换顺序队列 + 折叠式变更预览/日志）
        self.right_splitter = QSplitter(Qt.Orientation.Vertical, right_pane)
        self.right_splitter.setChildrenCollapsible(False)
        self.right_splitter.setHandleWidth(6)
        self.right_splitter.setStyleSheet("QSplitter::handle { background: transparent; }")

        # 切换顺序卡片
        self.slots_card = QFrame(self.right_splitter)
        self.slots_card.setObjectName("mergeSlotsCard")
        slots_card_lay = QVBoxLayout(self.slots_card)
        slots_card_lay.setContentsMargins(12, 10, 12, 10)
        slots_card_lay.setSpacing(8)

        slots_hdr = QHBoxLayout()
        slots_hdr.setSpacing(8)
        self.lbl_slots_title = StrongBodyLabel("", self.slots_card)
        slots_hdr.addWidget(self.lbl_slots_title)
        slots_hdr.addStretch(1)
        self.lbl_swapvar_preview = CaptionLabel("", self.slots_card)
        self.lbl_swapvar_preview.setFont(_mono_font(9))
        slots_hdr.addWidget(self.lbl_swapvar_preview)
        slots_card_lay.addLayout(slots_hdr)

        self.slots_scroll = ScrollArea(self.slots_card)
        self.slots_scroll.setWidgetResizable(True)
        self.slots_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.slots_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.slots_container = QWidget()
        self.slots_container.setStyleSheet("QWidget { background: transparent; }")
        self.slots_layout = QVBoxLayout(self.slots_container)
        self.slots_layout.setContentsMargins(0, 0, 4, 0)
        self.slots_layout.setSpacing(6)
        self.slots_layout.addStretch(1)
        self.slots_scroll.setWidget(self.slots_container)
        slots_card_lay.addWidget(self.slots_scroll, 1)

        footer_row = QHBoxLayout()
        footer_row.setSpacing(8)
        self.btn_toggle_preview = TogglePushButton(FluentIcon.VIEW, "", self.slots_card)
        self.btn_toggle_preview.setChecked(True)
        self.btn_toggle_preview.clicked.connect(self._on_toggle_preview_card)
        t_l = _theme_tokens(False)
        t_d = _theme_tokens(True)
        setCustomStyleSheet(
            self.btn_toggle_preview,
            f"PushButton:checked, QPushButton:checked {{ background: {t_l['primary_bg']}; "
            f"color: {t_l['primary_fg']}; border: 1px solid {t_l['primary_bd']}; }}",
            f"PushButton:checked, QPushButton:checked {{ background: {t_d['primary_bg']}; "
            f"color: {t_d['primary_fg']}; border: 1px solid {t_d['primary_bd']}; }}",
        )
        footer_row.addWidget(self.btn_toggle_preview)
        footer_row.addStretch(1)
        self.btn_apply = PrimaryPushButton(FluentIcon.PLAY, "", self.slots_card)
        self.btn_apply.clicked.connect(self._on_apply_merge)
        self.btn_apply.setEnabled(False)
        footer_row.addWidget(self.btn_apply)
        slots_card_lay.addLayout(footer_row)

        # 合并成功后的快捷条
        self.post_merge_bar = QFrame(self.slots_card)
        self.post_merge_bar.setObjectName("mergePostBar")
        pm_lay = QHBoxLayout(self.post_merge_bar)
        pm_lay.setContentsMargins(8, 5, 8, 5)
        pm_lay.setSpacing(6)
        self.lbl_post_merge = CaptionLabel("", self.post_merge_bar)
        pm_lay.addWidget(self.lbl_post_merge, 1)
        self.btn_open_dir = PushButton(FluentIcon.FOLDER, "", self.post_merge_bar)
        self.btn_open_dir.setFixedHeight(26)
        self.btn_open_dir.clicked.connect(self._on_open_directory)
        pm_lay.addWidget(self.btn_open_dir)
        self.btn_open_in_editor = PushButton(FluentIcon.EDIT, "", self.post_merge_bar)
        self.btn_open_in_editor.setFixedHeight(26)
        self.btn_open_in_editor.clicked.connect(self._on_open_master_in_editor)
        pm_lay.addWidget(self.btn_open_in_editor)
        self.post_merge_bar.hide()
        slots_card_lay.addWidget(self.post_merge_bar)

        self.right_splitter.addWidget(self.slots_card)

        # 可折叠变更预览 / 主 INI / 执行日志卡片
        self.preview_card = QFrame(self.right_splitter)
        self.preview_card.setObjectName("mergePreviewCard")
        prev_lay = QVBoxLayout(self.preview_card)
        prev_lay.setContentsMargins(12, 8, 12, 10)
        prev_lay.setSpacing(6)

        tab_row = QHBoxLayout()
        tab_row.setSpacing(6)
        self.btn_tab_plan = TogglePushButton("", self.preview_card)
        self.btn_tab_ini = TogglePushButton("", self.preview_card)
        self.btn_tab_log = TogglePushButton("", self.preview_card)
        self._preview_tab_buttons: dict[str, TogglePushButton] = {
            "plan": self.btn_tab_plan,
            "ini": self.btn_tab_ini,
            "log": self.btn_tab_log,
        }
        self._preview_tab_group = QButtonGroup(self)
        self._preview_tab_group.setExclusive(True)
        for key, btn in self._preview_tab_buttons.items():
            btn.setFixedHeight(26)
            self._preview_tab_group.addButton(btn)
            btn.setChecked(key == "plan")
            btn.clicked.connect(lambda _c=False, t=key: self.set_preview_tab(t))
            tab_row.addWidget(btn)
        tab_row.addStretch(1)
        self.lbl_preview_status = QLabel("", self.preview_card)
        self.lbl_preview_status.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        tab_row.addWidget(self.lbl_preview_status)
        prev_lay.addLayout(tab_row)

        self.preview_stack = QStackedWidget(self.preview_card)

        # Tab 0: 磁盘变更
        self.plan_scroll = ScrollArea(self.preview_stack)
        self.plan_scroll.setWidgetResizable(True)
        self.plan_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.plan_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.plan_container = QWidget()
        self.plan_container.setStyleSheet("QWidget { background: transparent; }")
        self.plan_layout = QVBoxLayout(self.plan_container)
        self.plan_layout.setContentsMargins(0, 0, 4, 0)
        self.plan_layout.setSpacing(6)
        self.plan_layout.addStretch(1)
        self.plan_scroll.setWidget(self.plan_container)
        self.preview_stack.addWidget(self.plan_scroll)

        # Tab 1: 主 INI 预览
        self.preview_ini_edit = PlainTextEdit(self.preview_stack)
        self.preview_ini_edit.setReadOnly(True)
        self.preview_ini_edit.setFont(_mono_font(9))
        self.preview_stack.addWidget(self.preview_ini_edit)

        # Tab 2: 执行日志
        self.log = PlainTextEdit(self.preview_stack)
        self.log.setReadOnly(True)
        self.log.setFont(_mono_font(9))
        self.preview_stack.addWidget(self.log)

        prev_lay.addWidget(self.preview_stack, 1)
        self.right_splitter.addWidget(self.preview_card)
        self.right_splitter.setStretchFactor(0, 5)
        self.right_splitter.setStretchFactor(1, 4)
        self.right_splitter.setSizes([310, 230])

        right_lay.addWidget(self.right_splitter, 1)

        self.main_splitter.addWidget(right_pane)
        self.main_splitter.setStretchFactor(0, 7)
        self.main_splitter.setStretchFactor(1, 5)
        self.main_splitter.setSizes([760, 540])

        self.content_stack.addWidget(self.main_splitter)
        self.content_stack.setCurrentIndex(0)

        self._apply_styles()

    def _apply_styles(self) -> None:
        t = _theme_tokens()
        card_css = (
            f"background: {t['card_bg']}; border: 1px solid {t['card_bd']}; "
            "border-radius: 10px;"
        )
        self.empty_card.setStyleSheet(f"QFrame#mergeEmptyCard {{ {card_css} }}")
        self.units_pane.setStyleSheet(f"QFrame#mergePaneCard {{ {card_css} }}")
        self.config_card.setStyleSheet(f"QFrame#mergeConfigCard {{ {card_css} }}")
        self.slots_card.setStyleSheet(f"QFrame#mergeSlotsCard {{ {card_css} }}")
        self.preview_card.setStyleSheet(f"QFrame#mergePreviewCard {{ {card_css} }}")
        self.post_merge_bar.setStyleSheet(
            f"QFrame#mergePostBar {{ background: {t['success_bg']}; "
            f"border: 1px solid {t['success_bd']}; border-radius: 6px; }}"
        )
        self.warning_banner.setStyleSheet(
            f"QFrame#mergeWarningBanner {{ background: {t['warning_bg']}; "
            f"border: 1px solid {t['warning_bd']}; border-radius: 8px; }}"
        )
        self.lbl_warning_badge.setStyleSheet(
            f"QLabel {{ color: {t['warning_fg']}; background: {t['warning_bg']}; "
            f"border: 1px solid {t['warning_bd']}; border-radius: 4px; "
            "padding: 1px 6px; font-size: 11px; font-weight: 600; }"
        )
        self.lbl_path.setStyleSheet(f"color: {t['muted_fg']};")
        self.lbl_units_summary.setStyleSheet(f"color: {t['muted_fg']};")
        self.lbl_swapvar_preview.setStyleSheet(f"color: {t['muted_fg']};")
        self.lbl_empty_desc.setStyleSheet(f"color: {t['muted_fg']};")

    def retranslate_ui(self) -> None:
        self.btn_folder.setText(_("选择目录"))
        self.btn_scan.setText(_("刷新"))
        self.btn_maintenance.setText(_("维护"))
        self.act_rollback_snapshot.setText(_("回滚接管前快照"))
        self.act_split_restore.setText(_("拆分并恢复独立 Mod"))
        self.act_remove_prefix.setText(_("批量移除目录前缀…"))

        self.btn_takeover.setText(_("一键接管"))
        self.btn_rollback_banner.setText(_("回滚快照"))
        self.lbl_warning_badge.setText(_("注意"))

        self.lbl_empty_title.setText(_("多 Mod 聚合切换"))
        self.lbl_empty_desc.setText(
            _("选择或直接拖入模组根目录，自动识别压缩合并包、附件与既有合并。")
        )
        self.btn_empty_folder.setText(_("选择模组目录"))

        self.lbl_units_title.setText(_("Mod 单元"))
        self.btn_filter_all.setText(_("全部"))
        self.btn_filter_switch.setText(_("切换"))
        self.btn_filter_disable.setText(_("禁用"))
        self.btn_filter_standalone.setText(_("常驻"))

        self.lbl_character.setText(_("角色 / Namespace"))
        self.lbl_output.setText(_("主文件名"))
        self.lbl_key.setText(_("切换键"))
        self.lbl_back.setText(_("反向键"))
        self.edit_character.setPlaceholderText(_("例如 Navia / Lucy"))
        self.edit_output.setPlaceholderText(_("merged.ini"))
        self.edit_key.setPlaceholderText(_("VK_RIGHT"))
        self.edit_back.setPlaceholderText(_("可选"))
        self.btn_pick_key.setToolTip(_("选择常用按键或直接录制"))
        self.btn_pick_back.setToolTip(_("选择或录制反向按键"))
        self.check_active.setText(_("仅当前角色生效"))
        self.check_keep.setText(_("保留原 INI"))

        self.btn_apply.setText(_("应用合并"))
        self.btn_open_dir.setText(_("打开目录"))
        self.btn_open_in_editor.setText(_("在编辑器中打开"))

        self.btn_tab_plan.setText(_("磁盘变更"))
        self.btn_tab_ini.setText(_("主 INI"))
        self.btn_tab_log.setText(_("执行日志"))

        if self._root is None:
            self.lbl_path.setText(_("未选择目录"))
            self.lbl_path.setToolTip("")
            self.lbl_slots_title.setText(_("切换顺序（0 档）"))
            self.btn_toggle_preview.setText(_("变更预览（0）"))
        else:
            self._update_path_label()
            self._render_all()

    # ---- 拖放目录 ----
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._directory_from_urls(event.mimeData().urls()) is not None:
            event.acceptProposedAction()
            return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        directory = self._directory_from_urls(event.mimeData().urls())
        if directory is None:
            event.ignore()
            return
        event.acceptProposedAction()
        self.set_directory(directory)

    @staticmethod
    def _directory_from_urls(urls: list[QUrl]) -> Path | None:
        for url in urls:
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            if path.is_dir():
                return path
        return None

    # ---- 公开状态查询与目录加载 ----
    def inspection(self) -> DirectoryInspection | None:
        return self._inspection

    def current_preview(self) -> MergePreviewResult | None:
        return self._last_preview

    def current_slots(self) -> tuple[MergeSlotSpec, ...]:
        return tuple(self._slots)

    def unit_dispositions(self) -> dict[str, Disposition]:
        return dict(self._unit_dispositions)

    def addon_modes(self) -> dict[str, AddonMode]:
        return dict(self._addon_modes)

    def _on_choose_directory(self) -> None:
        start = str(self._root) if self._root is not None else ""
        chosen = QFileDialog.getExistingDirectory(
            self,
            _("选择模组根目录"),
            start,
        )
        if chosen:
            self.set_directory(Path(chosen))

    def _on_refresh_clicked(self) -> None:
        if self._root is not None:
            self._inspect_current(preserve_post_merge=False, show_feedback=True)

    def set_directory(self, root: Path) -> None:
        resolved = Path(root).expanduser().resolve()
        self._root = resolved
        self._unpacked_unit_ids = []
        self._expanded_units.clear()
        self._filter_mode = "all"
        self._sync_filter_buttons()
        self._last_master_path = None
        self.post_merge_bar.hide()
        self._update_path_label()
        self._inspect_current(preserve_post_merge=False, show_feedback=False)

    def _update_path_label(self) -> None:
        if self._root is None:
            self.lbl_path.setText(_("未选择目录"))
            self.lbl_path.setToolTip("")
            return
        full = str(self._root)
        self.lbl_path.setToolTip(full)
        fm = self.lbl_path.fontMetrics()
        max_w = max(240, self.lbl_path.width() - 8)
        self.lbl_path.setText(fm.elidedText(full, Qt.TextElideMode.ElideMiddle, max_w))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._root is not None:
            self._update_path_label()

    def _inspect_current(
        self,
        *,
        preserve_post_merge: bool = False,
        show_feedback: bool = False,
    ) -> None:
        if self._root is None:
            return
        try:
            insp = inspect_merge_directory(
                self._root,
                unpacked_units=tuple(self._unpacked_unit_ids) or None,
            )
        except Exception as exc:  # noqa: BLE001
            InfoBar.error(
                title=_("目录扫描失败"),
                content=str(exc),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=5000,
            )
            return

        self._inspection = insp
        self._unpacked_unit_ids = list(insp.unpacked_unit_ids)
        self._takeover_accepted = insp.detected.kind in ("clean", "iswm_managed")
        self._apply_inspection_defaults(insp)

        if not preserve_post_merge:
            self.post_merge_bar.hide()
            self._last_master_path = None

        self.content_stack.setCurrentIndex(1)
        self._update_action_states()
        self._render_all()

        if show_feedback:
            InfoBar.info(
                title=_("已刷新目录"),
                content=_("识别到 {n} 个 Mod 单元。").format(n=len(insp.units)),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=2500,
            )

    def _apply_inspection_defaults(self, insp: DirectoryInspection) -> None:
        self._unit_dispositions = dict(insp.suggested_dispositions)
        self._addon_modes = dict(insp.suggested_addon_modes)
        self._slots = list(insp.suggested_slots)
        self._write_config_inputs(insp.suggested_config)

    def _write_config_inputs(self, cfg: MergeConfigV2) -> None:
        self._suspend_config_events = True
        try:
            self.edit_character.setText(cfg.character_name)
            self.edit_output.setText(cfg.output_name or "merged.ini")
            self.edit_key.setText(cfg.key or "VK_RIGHT")
            self.edit_back.setText(cfg.back_key)
            self.check_active.setChecked(cfg.active_only)
            self.check_keep.setChecked(cfg.keep_originals)
        finally:
            self._suspend_config_events = False

    def _read_config_inputs(self) -> MergeConfigV2:
        return MergeConfigV2(
            output_name=self.edit_output.text().strip(),
            character_name=self.edit_character.text().strip(),
            key=self.edit_key.text().strip(),
            back_key=self.edit_back.text().strip(),
            keep_originals=self.check_keep.isChecked(),
            active_only=self.check_active.isChecked(),
        )

    def build_plan(self) -> MergePlanV2:
        if self._root is None:
            raise MergeError(_("请先选择目录"))
        return MergePlanV2(
            root=self._root,
            config=self._read_config_inputs(),
            slots=tuple(self._slots),
            unit_dispositions=dict(self._unit_dispositions),
            addon_modes=dict(self._addon_modes),
            unpacked_unit_ids=tuple(self._unpacked_unit_ids),
            takeover_master=True,
        )

    # ---- 交互控制 ----
    def _on_config_edited(self) -> None:
        if self._suspend_config_events or self._inspection is None:
            return
        self._refresh_preview()

    def _on_pick_key(self) -> None:
        show_key_picker_menu(
            self.btn_pick_key,
            self.edit_key.text().strip(),
            lambda val: self.edit_key.setText(val) if val else None,
            allow_clear=False,
        )

    def _on_pick_back(self) -> None:
        show_key_picker_menu(
            self.btn_pick_back,
            self.edit_back.text().strip(),
            self.edit_back.setText,
            allow_clear=True,
        )

    def _on_takeover_clicked(self) -> None:
        if self._inspection is None:
            return
        self._takeover_accepted = True
        self._apply_inspection_defaults(self._inspection)
        self._render_all()
        master_name = (
            self._inspection.detected.master_path.name
            if self._inspection.detected.master_path is not None
            else self._inspection.suggested_config.output_name
        )
        InfoBar.success(
            title=_("已载入既有合并"),
            content=_("已按 {name} 的档位与按键初始化；应用合并时将自动归档可回滚快照。").format(
                name=master_name
            ),
            parent=self,
            position=InfoBarPosition.TOP,
            duration=3500,
        )

    def set_filter_mode(self, mode: str) -> None:
        if mode not in self._filter_buttons:
            return
        self._filter_mode = mode
        self._sync_filter_buttons()
        self._rebuild_unit_cards()

    def _sync_filter_buttons(self) -> None:
        for key, btn in self._filter_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(key == self._filter_mode)
            btn.blockSignals(False)

    def set_preview_tab(self, tab: str) -> None:
        if tab not in self._preview_tab_buttons:
            return
        self._preview_tab = tab
        for key, btn in self._preview_tab_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(key == tab)
            btn.blockSignals(False)
        order = {"plan": 0, "ini": 1, "log": 2}
        self.preview_stack.setCurrentIndex(order[tab])

    def _on_toggle_preview_card(self) -> None:
        self._preview_visible = self.btn_toggle_preview.isChecked()
        self.preview_card.setVisible(self._preview_visible)

    def _unit_by_id(self, unit_id: str) -> ModUnit | None:
        if self._inspection is None:
            return None
        for u in self._inspection.units:
            if u.id == unit_id:
                return u
        return None

    def _slot_indices_for_unit(self, unit_id: str) -> list[int]:
        return [i for i, slot in enumerate(self._slots) if unit_id in slot.unit_ids]

    def set_unit_disposition(self, unit_id: str, disp: Disposition) -> None:
        if self._inspection is None or self._unit_by_id(unit_id) is None:
            return
        if self._unit_dispositions.get(unit_id) == disp:
            return
        self._unit_dispositions[unit_id] = disp
        if disp == "switch":
            if not self._slot_indices_for_unit(unit_id):
                unit = self._unit_by_id(unit_id)
                label = unit.name if unit is not None else unit_id
                self._slots.append(MergeSlotSpec(label=label, unit_ids=(unit_id,)))
        else:
            updated_slots: list[MergeSlotSpec] = []
            for s in self._slots:
                remaining = tuple(uid for uid in s.unit_ids if uid != unit_id)
                if remaining:
                    updated_slots.append(self._relabeled_slot(remaining))
            self._slots = updated_slots
        self._render_all()

    def set_addon_mode(self, addon_id: str, mode: AddonMode) -> None:
        if self._inspection is None:
            return
        if self._addon_modes.get(addon_id) == mode:
            return
        self._addon_modes[addon_id] = mode
        self._render_all()

    def _toggle_unit_children(self, unit_id: str) -> None:
        if unit_id in self._expanded_units:
            self._expanded_units.remove(unit_id)
        else:
            self._expanded_units.add(unit_id)
        self._rebuild_unit_cards()

    def _on_unpack_unit(self, unit: ModUnit) -> None:
        if self._inspection is None or not unit.can_unpack:
            return
        if unit.unpack_warning:
            mb = MessageBox(
                _("确认拆包为独立变体"),
                _("{warning}\n\n确认将「{name}」拆包为独立变体吗？").format(
                    warning=unit.unpack_warning,
                    name=unit.name,
                ),
                self.window(),
            )
            mb.yesButton.setText(_("确认拆包"))
            mb.cancelButton.setText(_("取消"))
            if not mb.exec():
                return

        old_disp = self._unit_dispositions.get(unit.id, unit.default_disposition)
        old_config = self._read_config_inputs()
        old_disps = dict(self._unit_dispositions)
        old_addons = dict(self._addon_modes)
        old_slots = list(self._slots)

        next_unpacked = list(dict.fromkeys([*self._unpacked_unit_ids, unit.id]))
        try:
            new_insp = expand_unpacked_units(self._inspection, next_unpacked)
        except Exception as exc:  # noqa: BLE001
            InfoBar.error(
                title=_("拆包失败"),
                content=str(exc),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=4500,
            )
            return

        self._inspection = new_insp
        self._unpacked_unit_ids = list(new_insp.unpacked_unit_ids)
        expanded_units = [u for u in new_insp.units if u.unpacked_from_unit_id == unit.id]
        valid_ids = {u.id for u in new_insp.units}

        # 合并新旧处置与附件模式，保留用户此前改动
        new_disps: dict[str, Disposition] = {}
        new_addons: dict[str, AddonMode] = {}
        for u in new_insp.units:
            if u.unpacked_from_unit_id == unit.id:
                new_disps[u.id] = old_disp
            elif u.id in old_disps:
                new_disps[u.id] = old_disps[u.id]
            else:
                new_disps[u.id] = new_insp.suggested_dispositions.get(u.id, u.default_disposition)
            for addon in u.addons:
                if addon.id in old_addons:
                    new_addons[addon.id] = old_addons[addon.id]
                else:
                    new_addons[addon.id] = new_insp.suggested_addon_modes.get(
                        addon.id, addon.default_mode
                    )

        # 将原槽位中的 unit.id 替换为拆出的子变体槽位
        new_slots: list[MergeSlotSpec] = []
        replaced = False
        for s in old_slots:
            if unit.id not in s.unit_ids:
                kept = tuple(uid for uid in s.unit_ids if uid in valid_ids)
                if kept:
                    new_slots.append(self._relabeled_slot(kept))
                continue
            replaced = True
            rest = tuple(uid for uid in s.unit_ids if uid != unit.id and uid in valid_ids)
            if rest:
                new_slots.append(self._relabeled_slot(rest))
            if old_disp == "switch":
                for eu in expanded_units:
                    new_slots.append(MergeSlotSpec(label=eu.name, unit_ids=(eu.id,)))

        if not replaced and old_disp == "switch":
            for eu in expanded_units:
                new_slots.append(MergeSlotSpec(label=eu.name, unit_ids=(eu.id,)))

        self._unit_dispositions = new_disps
        self._addon_modes = new_addons
        self._slots = new_slots
        self._write_config_inputs(old_config)
        self._render_all()

        InfoBar.success(
            title=_("已拆包"),
            content=_("已将「{name}」拆包为 {count} 个独立变体。").format(
                name=unit.name,
                count=len(expanded_units),
            ),
            parent=self,
            position=InfoBarPosition.TOP,
            duration=3500,
        )

    def _relabeled_slot(self, unit_ids: tuple[str, ...]) -> MergeSlotSpec:
        names: list[str] = []
        for uid in unit_ids:
            u = self._unit_by_id(uid)
            names.append(u.name if u is not None else uid)
        return MergeSlotSpec(label=" + ".join(names), unit_ids=unit_ids)

    def move_slot(self, idx: int, delta: int) -> None:
        target = idx + delta
        if not (0 <= idx < len(self._slots) and 0 <= target < len(self._slots)):
            return
        self._slots[idx], self._slots[target] = self._slots[target], self._slots[idx]
        self._render_all()

    def merge_slot_up(self, idx: int) -> None:
        if not (1 <= idx < len(self._slots)):
            return
        prev = self._slots[idx - 1]
        cur = self._slots[idx]
        merged_ids = tuple(dict.fromkeys([*prev.unit_ids, *cur.unit_ids]))
        self._slots[idx - 1] = self._relabeled_slot(merged_ids)
        del self._slots[idx]
        self._render_all()

    def split_unit_from_slot(self, slot_idx: int, unit_id: str) -> None:
        if not (0 <= slot_idx < len(self._slots)):
            return
        slot = self._slots[slot_idx]
        if len(slot.unit_ids) <= 1 or unit_id not in slot.unit_ids:
            return
        remaining = tuple(uid for uid in slot.unit_ids if uid != unit_id)
        self._slots[slot_idx] = self._relabeled_slot(remaining)
        self._slots.insert(slot_idx + 1, self._relabeled_slot((unit_id,)))
        self._render_all()

    # ---- 全视图渲染 ----
    def _render_all(self) -> None:
        self._render_banners()
        self._rebuild_unit_cards()
        self._rebuild_slot_cards()
        self._refresh_preview()
        self._update_action_states()

    def _render_banners(self) -> None:
        insp = self._inspection
        if insp is None:
            self.status_banner.hide()
            self.warning_banner.hide()
            return

        t = _theme_tokens()
        det = insp.detected

        if det.kind == "clean":
            self.status_banner.hide()
        elif det.kind == "iswm_managed":
            self.status_banner.setStyleSheet(
                f"QFrame#mergeStatusBanner {{ background: {t['success_bg']}; "
                f"border: 1px solid {t['success_bd']}; border-radius: 8px; }}"
            )
            self.lbl_status_badge.setText(_("已托管"))
            self.lbl_status_badge.setStyleSheet(
                f"QLabel {{ color: {t['success_fg']}; background: {t['success_bg']}; "
                f"border: 1px solid {t['success_bd']}; border-radius: 4px; "
                "padding: 1px 6px; font-size: 11px; font-weight: 600; }"
            )
            master_name = det.master_path.name if det.master_path is not None else self.edit_output.text()
            if det.has_takeover_snapshot:
                summary = _("{master} · 快照已就绪 · {slots} 档").format(
                    master=master_name,
                    slots=det.slot_count or len(self._slots),
                )
            else:
                summary = _("{master} · {slots} 档").format(
                    master=master_name,
                    slots=det.slot_count or len(self._slots),
                )
            self.lbl_status_text.setText(summary)
            self.btn_takeover.hide()
            self.btn_rollback_banner.setVisible(det.has_takeover_snapshot)
            self.status_banner.show()
        else:
            master_name = det.master_path.name if det.master_path is not None else "merged.ini"
            key_text = f"{det.key} / {det.back_key}" if det.back_key else (det.key or "VK_RIGHT")
            if self._takeover_accepted:
                self.status_banner.setStyleSheet(
                    f"QFrame#mergeStatusBanner {{ background: {t['primary_bg']}; "
                    f"border: 1px solid {t['primary_bd']}; border-radius: 8px; }}"
                )
                self.lbl_status_badge.setText(_("接管就绪"))
                self.lbl_status_badge.setStyleSheet(
                    f"QLabel {{ color: {t['primary_fg']}; background: {t['primary_bg']}; "
                    f"border: 1px solid {t['primary_bd']}; border-radius: 4px; "
                    "padding: 1px 6px; font-size: 11px; font-weight: 600; }"
                )
                sidecar_n = len(det.namespace_files)
                self.lbl_status_text.setText(
                    _("{master} · 已载入配置，应用合并时将自动归档 {count} 个旧产物快照").format(
                        master=master_name,
                        count=1 + sidecar_n,
                    )
                )
                self.btn_takeover.hide()
                self.btn_rollback_banner.hide()
            else:
                self.status_banner.setStyleSheet(
                    f"QFrame#mergeStatusBanner {{ background: {t['warning_bg']}; "
                    f"border: 1px solid {t['warning_bd']}; border-radius: 8px; }}"
                )
                self.lbl_status_badge.setText(_("已有合并"))
                self.lbl_status_badge.setStyleSheet(
                    f"QLabel {{ color: {t['warning_fg']}; background: {t['warning_bg']}; "
                    f"border: 1px solid {t['warning_bd']}; border-radius: 4px; "
                    "padding: 1px 6px; font-size: 11px; font-weight: 600; }"
                )
                if det.kind == "third_party_namespace":
                    summary = _("{master} · {char} · {slots} 档 · {key}").format(
                        master=master_name,
                        char=det.character_name or insp.suggested_config.character_name,
                        slots=det.slot_count,
                        key=key_text,
                    )
                elif det.kind == "third_party_inline":
                    summary = _("内联合并 · {master} · {slots} 档 · {key}").format(
                        master=master_name,
                        slots=det.slot_count,
                        key=key_text,
                    )
                else:
                    summary = _("已禁用内联合并 · {master}").format(master=master_name)
                self.lbl_status_text.setText(summary)
                self.btn_takeover.show()
                self.btn_rollback_banner.hide()
            self.status_banner.show()

        # 合并所有不重复勘察告警
        all_warnings = list(dict.fromkeys([*det.warnings, *insp.warnings]))
        if all_warnings:
            self.lbl_warning_text.setText(" · ".join(all_warnings))
            self.warning_banner.show()
        else:
            self.warning_banner.hide()

    def _unit_integrity_badge(self, unit: ModUnit) -> tuple[str, str]:
        total = unit.assets.total_refs
        missing = unit.assets.missing_refs
        ok = max(0, total - missing)

        if unit.integrity == "compressed":
            if unit.internal_children:
                broken = sum(1 for c in unit.internal_children if not c.is_intact)
                if broken > 0:
                    return (
                        _("压缩合并包 · {ok}/{total} 完整（{broken} 子项缺失已锁定）").format(
                            ok=ok, total=total, broken=broken
                        ),
                        "warning",
                    )
                return (
                    _("压缩合并包 · {ok}/{total} 完整（已锁定）").format(ok=ok, total=total),
                    "warning",
                )
            return (
                _("纯内联合并包 · {ok}/{total} 完整").format(ok=ok, total=total),
                "warning",
            )
        if unit.integrity == "multi2d":
            return (
                _("2D 复合包 · {ok}/{total} 完整（含 {keys} 键）").format(
                    ok=ok, total=total, keys=max(1, unit.key_count)
                ),
                "muted",
            )
        if unit.integrity == "unpackable1d":
            return (
                _("1D 合并包 · {ok}/{total} 完整（可拆包）").format(ok=ok, total=total),
                "success",
            )
        # single
        if missing > 0:
            return (
                _("单文件 · 缺 {missing}/{total} 资源").format(missing=missing, total=total),
                "warning",
            )
        if unit.kind == "companion":
            if total > 0:
                return (_("独立组件 · {ok}/{total} 完整").format(ok=ok, total=total), "muted")
            return (_("独立组件 · Hash 无冲突"), "muted")
        if total > 0:
            return (_("单文件 · {ok}/{total} 完整").format(ok=ok, total=total), "muted")
        return (_("单文件"), "muted")

    def _addon_badge(self, addon: AddonItem) -> tuple[str, str]:
        total = addon.assets.total_refs
        ok = max(0, total - addon.assets.missing_refs)
        if addon.absorbed:
            return (_("已并入主 INI"), "warning")
        if addon.shared_namespace:
            if addon.is_merged_pack and total > 0:
                return (
                    _("共享 {ns} · 压缩包 {ok}/{total}").format(
                        ns=addon.shared_namespace, ok=ok, total=total
                    ),
                    "primary",
                )
            return (_("共享 {ns}").format(ns=addon.shared_namespace), "primary")
        if addon.is_merged_pack:
            if total > 0:
                return (_("压缩合并 · {ok}/{total}").format(ok=ok, total=total), "muted")
            return (_("压缩合并"), "muted")
        return (_("附件"), "muted")

    def _rebuild_unit_cards(self) -> None:
        vbar = self.units_scroll.verticalScrollBar()
        saved_scroll = vbar.value()

        _clear_layout_widgets(self.units_layout)
        self._unit_cards.clear()
        self._unit_controls.clear()
        self._addon_controls.clear()

        insp = self._inspection
        if insp is None:
            self.units_layout.addStretch(1)
            return

        sw = sum(1 for u in insp.units if self._unit_dispositions.get(u.id, u.default_disposition) == "switch")
        dis = sum(1 for u in insp.units if self._unit_dispositions.get(u.id, u.default_disposition) == "disable")
        std = sum(1 for u in insp.units if self._unit_dispositions.get(u.id, u.default_disposition) == "standalone")
        self.lbl_units_summary.setText(
            _("{sw} 切换 · {dis} 禁用 · {std} 常驻").format(sw=sw, dis=dis, std=std)
        )

        visible_units = [
            u
            for u in insp.units
            if self._filter_mode == "all"
            or self._unit_dispositions.get(u.id, u.default_disposition) == self._filter_mode
        ]
        t = _theme_tokens()

        if not visible_units:
            empty_lbl = CaptionLabel(
                _("当前目录未找到可合并的 INI")
                if not insp.units
                else _("当前筛选无项目")
            )
            empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_lbl.setMinimumHeight(72)
            empty_lbl.setStyleSheet(
                f"QLabel {{ color: {t['muted_fg']}; border: 1px dashed {t['card_bd']}; "
                "border-radius: 8px; padding: 12px; }"
            )
            self.units_layout.addWidget(empty_lbl)
            self.units_layout.addStretch(1)
            return

        for unit in visible_units:
            card = self._build_unit_card(unit)
            self._unit_cards[unit.id] = card
            self.units_layout.addWidget(card)

        self.units_layout.addStretch(1)
        vbar.setValue(min(saved_scroll, vbar.maximum()))

    def _build_unit_card(self, unit: ModUnit) -> QFrame:
        t = _theme_tokens()
        disp = self._unit_dispositions.get(unit.id, unit.default_disposition)
        card = QFrame(self.units_container)
        card.setObjectName("mergeUnitCard")
        card.setProperty("unit_id", unit.id)
        card.setStyleSheet(
            f"QFrame#mergeUnitCard {{ background: {t['inner_bg']}; "
            f"border: 1px solid {t['inner_bd']}; border-radius: 8px; }}"
        )

        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)

        # 主行：左侧标题/标签/路径，右侧 3 态分段控制
        top_row = QHBoxLayout()
        top_row.setSpacing(8)

        info_col = QVBoxLayout()
        info_col.setContentsMargins(0, 0, 0, 0)
        info_col.setSpacing(3)

        # 第一行：档位徽章 + 单元名 + 完整性标签
        title_line = QHBoxLayout()
        title_line.setContentsMargins(0, 0, 0, 0)
        title_line.setSpacing(6)

        slot_indices = self._slot_indices_for_unit(unit.id)
        if slot_indices:
            slot_text = ", ".join(_("档 {n}").format(n=i) for i in slot_indices)
            title_line.addWidget(_make_badge(slot_text, "primary", mono=True, bold=True, parent=card))

        lbl_name = BodyLabel(unit.name, card)
        lbl_name.setStyleSheet(f"color: {t['text_fg']}; font-weight: 600;")
        title_line.addWidget(lbl_name)

        int_text, int_tone = self._unit_integrity_badge(unit)
        int_badge = _make_badge(int_text, int_tone, parent=card)
        if unit.assets.missing_paths:
            int_badge.setToolTip(
                _("缺失资源：\n") + "\n".join(unit.assets.missing_paths[:10])
            )
        title_line.addWidget(int_badge)
        title_line.addStretch(1)
        info_col.addLayout(title_line)

        # 第二行：相对路径 + 可选 namespace + 内部子项折叠 + 拆包按钮
        sub_line = QHBoxLayout()
        sub_line.setContentsMargins(0, 0, 0, 0)
        sub_line.setSpacing(8)

        lbl_rel = CaptionLabel(unit.rel_body_path, card)
        lbl_rel.setFont(_mono_font(8))
        lbl_rel.setStyleSheet(f"color: {t['muted_fg']};")
        lbl_rel.setToolTip(str(unit.body_ini))
        lbl_rel.setMinimumWidth(0)
        lbl_rel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        sub_line.addWidget(lbl_rel)

        if unit.custom_namespace:
            lbl_ns = CaptionLabel(f"· {unit.custom_namespace}", card)
            lbl_ns.setFont(_mono_font(8))
            lbl_ns.setStyleSheet(f"color: {t['subtle_fg']};")
            lbl_ns.setToolTip(f"namespace = {unit.custom_namespace}")
            lbl_ns.setMinimumWidth(0)
            lbl_ns.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            sub_line.addWidget(lbl_ns)

        if unit.internal_children:
            expanded = unit.id in self._expanded_units
            child_btn_text = (
                _("收起子项")
                if expanded
                else _("查看 {n} 个内部子项").format(n=len(unit.internal_children))
            )
            btn_children = _make_link_button(child_btn_text, "primary", parent=card)
            btn_children.setProperty("action_kind", "toggle_children")
            btn_children.clicked.connect(
                lambda _c=False, uid=unit.id: self._toggle_unit_children(uid)
            )
            sub_line.addWidget(btn_children)

        if unit.can_unpack:
            btn_unpack = _make_link_button(_("拆包为独立变体"), "primary", parent=card)
            btn_unpack.setProperty("action_kind", "unpack_unit")
            if unit.unpack_warning:
                btn_unpack.setToolTip(unit.unpack_warning)
            btn_unpack.clicked.connect(lambda _c=False, u=unit: self._on_unpack_unit(u))
            sub_line.addWidget(btn_unpack)

        sub_line.addStretch(1)
        info_col.addLayout(sub_line)
        top_row.addLayout(info_col, 1)

        seg = _SegmentedControl(
            (
                ("switch", _("切换"), "primary"),
                ("disable", _("禁用"), "warning"),
                ("standalone", _("常驻"), "success"),
            ),
            disp,
            height=25,
            parent=card,
        )
        seg.setEnabled(not self._busy)
        seg.value_changed.connect(
            lambda val, uid=unit.id: self.set_unit_disposition(uid, val)  # type: ignore[arg-type]
        )
        self._unit_controls[unit.id] = seg
        top_row.addWidget(seg, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(top_row)

        # 展开的内部子项列表
        if unit.internal_children and unit.id in self._expanded_units:
            child_box = QFrame(card)
            child_box.setObjectName("mergeChildrenBox")
            child_box.setStyleSheet(
                f"QFrame#mergeChildrenBox {{ border-top: 1px solid {t['divider']}; background: transparent; }}"
            )
            cb_lay = QVBoxLayout(child_box)
            cb_lay.setContentsMargins(10, 6, 0, 0)
            cb_lay.setSpacing(3)
            for child in unit.internal_children:
                c_row = QHBoxLayout()
                c_row.setContentsMargins(0, 0, 0, 0)
                c_row.setSpacing(6)
                c_text = f"└ {child.rel_path}"
                if child.assets.missing_refs > 0:
                    c_text += _("（缺 {m}/{t}）").format(
                        m=child.assets.missing_refs,
                        t=child.assets.total_refs,
                    )
                lbl_c = CaptionLabel(c_text, child_box)
                lbl_c.setFont(_mono_font(8))
                lbl_c.setStyleSheet(f"color: {t['muted_fg']};")
                if child.assets.missing_paths:
                    lbl_c.setToolTip("\n".join(child.assets.missing_paths[:10]))
                c_row.addWidget(lbl_c, 1)
                if not child.is_intact:
                    c_row.addWidget(_make_badge(_("残缺锁定"), "warning", parent=child_box))
                else:
                    c_row.addWidget(_make_badge(_("内部源"), "muted", parent=child_box))
                cb_lay.addLayout(c_row)
            lay.addWidget(child_box)

        # 子目录附件列表
        if unit.addons:
            addons_box = QFrame(card)
            addons_box.setObjectName("mergeAddonsBox")
            addons_box.setStyleSheet(
                f"QFrame#mergeAddonsBox {{ border-top: 1px solid {t['divider']}; background: transparent; }}"
            )
            ab_lay = QVBoxLayout(addons_box)
            ab_lay.setContentsMargins(10, 6, 0, 0)
            ab_lay.setSpacing(4)

            bundled_cnt = sum(
                1
                for a in unit.addons
                if not a.absorbed and self._addon_modes.get(a.id, a.default_mode) == "bundle"
            )
            a_hdr = QHBoxLayout()
            a_hdr.setContentsMargins(0, 0, 0, 0)
            lbl_ah = CaptionLabel(
                _("子目录附件（{n}）").format(n=len(unit.addons)),
                addons_box,
            )
            lbl_ah.setStyleSheet(f"color: {t['muted_fg']};")
            a_hdr.addWidget(lbl_ah)
            a_hdr.addStretch(1)
            if bundled_cnt > 0 and disp == "switch":
                lbl_bc = CaptionLabel(
                    _("{n} 项随本档联动").format(n=bundled_cnt),
                    addons_box,
                )
                lbl_bc.setStyleSheet(f"color: {t['primary_fg']};")
                a_hdr.addWidget(lbl_bc)
            ab_lay.addLayout(a_hdr)

            for addon in unit.addons:
                ab_lay.addWidget(self._build_addon_row(addon, addons_box))

            lay.addWidget(addons_box)

        return card

    def _build_addon_row(self, addon: AddonItem, parent: QWidget) -> QFrame:
        t = _theme_tokens()
        row_frame = QFrame(parent)
        row_frame.setObjectName("mergeAddonRow")
        row_frame.setProperty("addon_id", addon.id)
        row_frame.setStyleSheet(
            f"QFrame#mergeAddonRow {{ background: {t['card_bg']}; "
            f"border: 1px solid {t['inner_bd']}; border-radius: 6px; }}"
        )

        lay = QHBoxLayout(row_frame)
        lay.setContentsMargins(8, 5, 8, 5)
        lay.setSpacing(8)

        left_col = QVBoxLayout()
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(2)

        line1 = QHBoxLayout()
        line1.setContentsMargins(0, 0, 0, 0)
        line1.setSpacing(6)
        lbl_name = CaptionLabel(addon.name, row_frame)
        lbl_name.setStyleSheet(f"color: {t['text_fg']}; font-weight: 600;")
        line1.addWidget(lbl_name)
        tag_text, tag_tone = self._addon_badge(addon)
        tag_lbl = _make_badge(tag_text, tag_tone, parent=row_frame)
        if addon.absorbed and addon.absorbed_reason:
            tag_lbl.setToolTip(addon.absorbed_reason)
        line1.addWidget(tag_lbl)
        line1.addStretch(1)
        left_col.addLayout(line1)

        lbl_path = CaptionLabel(addon.rel_path, row_frame)
        lbl_path.setFont(_mono_font(8))
        lbl_path.setStyleSheet(f"color: {t['muted_fg']};")
        lbl_path.setToolTip(str(addon.ini_path))
        left_col.addWidget(lbl_path)
        lay.addLayout(left_col, 1)

        if addon.absorbed:
            lock_badge = _make_badge(_("保持禁用"), "warning", parent=row_frame)
            if addon.absorbed_reason:
                lock_badge.setToolTip(addon.absorbed_reason)
            lay.addWidget(lock_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            mode = self._addon_modes.get(addon.id, addon.default_mode)
            seg = _SegmentedControl(
                (
                    ("bundle", _("随档"), "primary"),
                    ("standalone", _("常驻"), "success"),
                    ("disable", _("禁用"), "warning"),
                ),
                mode,
                height=22,
                parent=row_frame,
            )
            seg.setEnabled(not self._busy)
            seg.value_changed.connect(
                lambda val, aid=addon.id: self.set_addon_mode(aid, val)  # type: ignore[arg-type]
            )
            self._addon_controls[addon.id] = seg
            lay.addWidget(seg, 0, Qt.AlignmentFlag.AlignVCenter)

        return row_frame

    # ---- 右栏：切换顺序队列 ----
    def _rebuild_slot_cards(self) -> None:
        vbar = self.slots_scroll.verticalScrollBar()
        saved_scroll = vbar.value()

        _clear_layout_widgets(self.slots_layout)
        self._slot_cards.clear()

        count = len(self._slots)
        self.lbl_slots_title.setText(_("切换顺序（{n} 档）").format(n=count))
        self.lbl_swapvar_preview.setText(
            f"$swapvar = {','.join(str(i) for i in range(count))}" if count else ""
        )

        t = _theme_tokens()
        if not self._slots:
            empty_lbl = CaptionLabel(_("在左侧将 Mod 切为「切换」加入队列"))
            empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_lbl.setMinimumHeight(64)
            empty_lbl.setStyleSheet(
                f"QLabel {{ color: {t['muted_fg']}; border: 1px dashed {t['card_bd']}; "
                "border-radius: 8px; padding: 10px; }"
            )
            self.slots_layout.addWidget(empty_lbl)
            self.slots_layout.addStretch(1)
            return

        for idx, slot in enumerate(self._slots):
            card = self._build_slot_card(idx, slot)
            self._slot_cards.append(card)
            self.slots_layout.addWidget(card)

        self.slots_layout.addStretch(1)
        vbar.setValue(min(saved_scroll, vbar.maximum()))

    def _build_slot_card(self, idx: int, slot: MergeSlotSpec) -> QFrame:
        t = _theme_tokens()
        units = [u for uid in slot.unit_ids if (u := self._unit_by_id(uid)) is not None]
        is_multi = len(units) > 1
        bundled_addons: list[AddonItem] = [
            a
            for u in units
            for a in u.addons
            if not a.absorbed and self._addon_modes.get(a.id, a.default_mode) == "bundle"
        ]

        card = QFrame(self.slots_container)
        card.setObjectName("mergeSlotCard")
        card.setProperty("slot_index", idx)
        card.setStyleSheet(
            f"QFrame#mergeSlotCard {{ background: {t['inner_bg']}; "
            f"border: 1px solid {t['inner_bd']}; border-radius: 8px; }}"
        )

        lay = QVBoxLayout(card)
        lay.setContentsMargins(9, 7, 9, 7)
        lay.setSpacing(4)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(6)
        hdr.addWidget(_make_badge(_("档 {n}").format(n=idx), "primary", mono=True, bold=True, parent=card))

        title_text = " + ".join(u.name for u in units) if units else slot.label
        lbl_title = CaptionLabel(title_text, card)
        lbl_title.setStyleSheet(f"color: {t['text_fg']}; font-weight: 600;")
        hdr.addWidget(lbl_title)

        if bundled_addons:
            hdr.addWidget(
                _make_badge(
                    _("+{n} 附件").format(n=len(bundled_addons)),
                    "muted",
                    parent=card,
                )
            )
        hdr.addStretch(1)

        if idx > 0:
            btn_merge_up = _make_compact_action_button(_("并入上档"), card)
            btn_merge_up.setProperty("slot_action", "merge_up")
            btn_merge_up.setEnabled(not self._busy)
            btn_merge_up.clicked.connect(lambda _c=False, i=idx: self.merge_slot_up(i))
            hdr.addWidget(btn_merge_up)

        btn_up = _make_compact_action_button(_("上移"), card)
        btn_up.setProperty("slot_action", "move_up")
        btn_up.setEnabled(not self._busy and idx > 0)
        btn_up.clicked.connect(lambda _c=False, i=idx: self.move_slot(i, -1))
        hdr.addWidget(btn_up)

        btn_down = _make_compact_action_button(_("下移"), card)
        btn_down.setProperty("slot_action", "move_down")
        btn_down.setEnabled(not self._busy and idx < len(self._slots) - 1)
        btn_down.clicked.connect(lambda _c=False, i=idx: self.move_slot(i, 1))
        hdr.addWidget(btn_down)

        lay.addLayout(hdr)

        # 档位内包含的 Mod 主文件与随档联动附件
        for u in units:
            u_row = QHBoxLayout()
            u_row.setContentsMargins(4, 0, 0, 0)
            u_row.setSpacing(6)
            lbl_u = CaptionLabel(u.rel_body_path, card)
            lbl_u.setFont(_mono_font(8))
            lbl_u.setStyleSheet(f"color: {t['muted_fg']};")
            u_row.addWidget(lbl_u, 1)
            if is_multi:
                btn_split = _make_link_button(_("拆出"), "primary", parent=card)
                btn_split.setProperty("slot_action", "split_unit")
                btn_split.setProperty("unit_id", u.id)
                btn_split.setEnabled(not self._busy)
                btn_split.clicked.connect(
                    lambda _c=False, si=idx, uid=u.id: self.split_unit_from_slot(si, uid)
                )
                u_row.addWidget(btn_split)
            lay.addLayout(u_row)

            for a in u.addons:
                if a.absorbed or self._addon_modes.get(a.id, a.default_mode) != "bundle":
                    continue
                a_row = QHBoxLayout()
                a_row.setContentsMargins(14, 0, 0, 0)
                a_row.setSpacing(6)
                lbl_a = CaptionLabel(f"↳ {a.rel_path}", card)
                lbl_a.setFont(_mono_font(8))
                lbl_a.setStyleSheet(f"color: {t['subtle_fg']};")
                a_row.addWidget(lbl_a, 1)
                if a.shared_namespace:
                    lbl_note = CaptionLabel(
                        _("共用 {ns}").format(ns=a.shared_namespace),
                        card,
                    )
                    lbl_note.setStyleSheet(f"color: {t['primary_fg']}; font-size: 11px;")
                else:
                    lbl_note = CaptionLabel(_("随档联动"), card)
                    lbl_note.setStyleSheet(f"color: {t['subtle_fg']}; font-size: 11px;")
                a_row.addWidget(lbl_note)
                lay.addLayout(a_row)

        return card

    # ---- 实时干跑预演 ----
    def _refresh_preview(self) -> None:
        _clear_layout_widgets(self.plan_layout)
        if self._root is None or self._inspection is None:
            self._last_preview = None
            self.btn_toggle_preview.setText(_("变更预览（0）"))
            self.preview_ini_edit.clear()
            self.lbl_preview_status.setText("")
            self.plan_layout.addStretch(1)
            self._update_action_states()
            return

        plan = self.build_plan()
        preview = build_merge_preview(plan, inspection=self._inspection)
        self._last_preview = preview

        t = _theme_tokens()
        self.btn_toggle_preview.setText(
            _("变更预览（{n}）").format(n=len(preview.operations))
        )

        if not preview.valid:
            self.lbl_preview_status.setText(_("{n} 项错误").format(n=len(preview.errors)))
            self.lbl_preview_status.setStyleSheet(
                f"QLabel {{ color: {t['error_fg']}; background: {t['error_bg']}; "
                f"border: 1px solid {t['error_bd']}; border-radius: 4px; "
                "padding: 1px 6px; font-size: 11px; font-weight: 600; }"
            )
            err_box = self._make_preview_group(
                _("配置校验未通过"),
                "error",
                list(preview.errors),
            )
            self.plan_layout.addWidget(err_box)
            self.preview_ini_edit.setPlainText("\n".join(preview.errors))
            self.plan_layout.addStretch(1)
            self._update_action_states()
            return

        if preview.warnings:
            self.lbl_preview_status.setText(_("{n} 项提示").format(n=len(preview.warnings)))
            self.lbl_preview_status.setStyleSheet(
                f"QLabel {{ color: {t['warning_fg']}; background: {t['warning_bg']}; "
                f"border: 1px solid {t['warning_bd']}; border-radius: 4px; "
                "padding: 1px 6px; font-size: 11px; font-weight: 600; }"
            )
            self.plan_layout.addWidget(
                self._make_preview_group(_("预演提示"), "warning", list(preview.warnings))
            )
        else:
            self.lbl_preview_status.setText(_("可执行"))
            self.lbl_preview_status.setStyleSheet(
                f"QLabel {{ color: {t['success_fg']}; background: {t['success_bg']}; "
                f"border: 1px solid {t['success_bd']}; border-radius: 4px; "
                "padding: 1px 6px; font-size: 11px; font-weight: 600; }"
            )

        grouped: dict[str, list[DiskOperationPreview]] = {}
        for op in preview.operations:
            grouped.setdefault(op.kind, []).append(op)

        def rel(path: Path) -> str:
            if self._root is None:
                return path.name
            try:
                return str(path.relative_to(self._root))
            except ValueError:
                return str(path)

        archives = grouped.get("archive_legacy", [])
        if archives:
            self.plan_layout.addWidget(
                self._make_preview_group(
                    _("快照归档（{n}）").format(n=len(archives)),
                    "warning",
                    [rel(op.path) for op in archives],
                    mono=True,
                )
            )

        writes = [
            *grouped.get("write_master", []),
            *grouped.get("write_namespace", []),
            *grouped.get("delete_namespace", []),
        ]
        if writes:
            lines: list[str] = []
            for op in writes:
                if op.kind == "write_master":
                    lines.append(_("主文件：{p}").format(p=rel(op.path)))
                elif op.kind == "write_namespace":
                    detail = op.detail.replace("namespace = ", "")
                    lines.append(f"{detail}  <-  {rel(op.path)}")
                else:
                    lines.append(_("移除旧产物：{p}").format(p=rel(op.path)))
            self.plan_layout.addWidget(
                self._make_preview_group(
                    _("写入主文件与侧车（{n}）").format(n=len(writes)),
                    "primary",
                    lines,
                    mono=True,
                )
            )

        disables = grouped.get("disable_source", [])
        if disables:
            self.plan_layout.addWidget(
                self._make_preview_group(
                    _("禁用隔离（{n}）").format(n=len(disables)),
                    "warning",
                    [
                        f"{rel(op.path)}  ->  {op.target_path.name}"
                        if op.target_path is not None
                        else rel(op.path)
                        for op in disables
                    ],
                    mono=True,
                )
            )

        enables = grouped.get("enable_source", [])
        if enables:
            self.plan_layout.addWidget(
                self._make_preview_group(
                    _("重新启用（{n}）").format(n=len(enables)),
                    "primary",
                    [
                        f"{rel(op.path)}  ->  {op.target_path.name}"
                        if op.target_path is not None
                        else rel(op.path)
                        for op in enables
                    ],
                    mono=True,
                )
            )

        standalones = grouped.get("keep_standalone", [])
        if standalones:
            self.plan_layout.addWidget(
                self._make_preview_group(
                    _("独立常驻（{n}）").format(n=len(standalones)),
                    "success",
                    [rel(op.path) for op in standalones],
                    mono=True,
                )
            )

        self.plan_layout.addStretch(1)
        self.preview_ini_edit.setPlainText(preview.master_ini_snippet)
        self._update_action_states()

    def _make_preview_group(
        self,
        title: str,
        tone: str,
        lines: list[str],
        *,
        mono: bool = False,
    ) -> QFrame:
        t = _theme_tokens()
        box = QFrame(self.plan_container)
        box.setObjectName("mergePlanGroup")
        box.setStyleSheet(
            f"QFrame#mergePlanGroup {{ background: {t['inner_bg']}; "
            f"border: 1px solid {t['inner_bd']}; border-radius: 6px; }}"
        )
        lay = QVBoxLayout(box)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(2)

        hdr = CaptionLabel(title, box)
        fg = t.get(f"{tone}_fg", t["primary_fg"])
        hdr.setStyleSheet(f"color: {fg}; font-weight: 600;")
        lay.addWidget(hdr)

        for text in lines:
            lbl = CaptionLabel(text, box)
            lbl.setWordWrap(True)
            if mono:
                lbl.setFont(_mono_font(8))
            lbl.setStyleSheet(f"color: {t['muted_fg']};")
            lay.addWidget(lbl)
        return box

    # ---- 执行操作：合并、回滚快照、拆分恢复、移除目录前缀 ----
    def _on_apply_merge(self) -> None:
        if self._root is None or self._inspection is None or self._busy:
            return
        plan = self.build_plan()
        preview = build_merge_preview(plan, inspection=self._inspection)
        self._last_preview = preview
        if not preview.valid:
            if not self._preview_visible:
                self._preview_visible = True
                self.btn_toggle_preview.setChecked(True)
                self.preview_card.show()
            self.set_preview_tab("plan")
            InfoBar.warning(
                title=_("无法应用合并"),
                content="；".join(preview.errors),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=4500,
            )
            return

        master_name = preview.master_path.name if preview.master_path is not None else plan.config.output_name
        lines = [
            _("将生成主文件 {master}（{slots} 档）与 {ns} 份 namespace 侧车。").format(
                master=master_name,
                slots=len(preview.slot_summary),
                ns=preview.namespace_count,
            ),
            _("禁用隔离：{dis} 项；独立常驻：{std} 项。").format(
                dis=preview.disable_count,
                std=preview.standalone_count,
            ),
        ]
        if preview.archive_count > 0:
            lines.append(
                _("将归档 {n} 个既有合并产物到可回滚接管快照。").format(
                    n=preview.archive_count
                )
            )
        if preview.warnings:
            lines.append(_("提示：{msg}").format(msg="；".join(preview.warnings)))

        dialog = MessageBox(_("确认应用合并"), "\n".join(lines), self.window())
        dialog.yesButton.setText(_("应用合并"))
        dialog.cancelButton.setText(_("取消"))
        if not dialog.exec():
            return

        self._show_log_for_task()
        self.log.clear()
        self._append_log(
            _("开始应用合并：{master}（{slots} 档）…").format(
                master=master_name,
                slots=len(preview.slot_summary),
            )
        )
        insp = self._inspection
        self._start_task(
            lambda progress: execute_merge_v2(plan, inspection=insp, progress_cb=progress),
            task_kind="merge_v2",
        )

    def _on_rollback_takeover(self) -> None:
        if self._root is None or self._inspection is None or self._busy:
            return
        if not self._inspection.detected.has_takeover_snapshot:
            return

        dialog = MessageBox(
            _("确认回滚接管前快照"),
            _(
                "将删除当前受管主文件与 namespace 侧车，还原源文件禁用状态，并原字节恢复接管前的既有合并文件。"
            ),
            self.window(),
        )
        dialog.yesButton.setText(_("回滚快照"))
        dialog.cancelButton.setText(_("取消"))
        if not dialog.exec():
            return

        self._show_log_for_task()
        self.log.clear()
        self._append_log(_("开始回滚接管前快照…"))
        root = self._root
        self._start_task(
            lambda progress: rollback_takeover_snapshot(root, progress_cb=progress),
            task_kind="rollback_takeover",
        )

    def _on_split_restore(self) -> None:
        if self._root is None or self._inspection is None or self._busy:
            return
        is_managed = self._inspection.detected.kind == "iswm_managed"
        if is_managed:
            detail = _(
                "将删除受管主文件与 namespace 侧车，并重新启用参与合并的独立源 INI（原本已禁用或已并入的项保持禁用）。"
            )
            start_msg = _("开始拆分并恢复独立 Mod…")
            root = self._root
            task_fn: Callable[[Callable[[str], None]], object] = (
                lambda progress: split_and_enable_all(root, progress_cb=progress)
            )
        else:
            detail = _(
                "当前目录尚未由本工具托管；将按源脚本规则移除禁用 INI 文件名中的 DISABLED 前缀。若目标文件已存在，操作会在修改前停止。"
            )
            start_msg = _("开始查找并重新启用禁用 INI…")
            root = self._root
            task_fn = lambda progress: enable_disabled_ini(root, progress)

        dialog = MessageBox(_("确认拆分并恢复独立 Mod"), detail, self.window())
        dialog.yesButton.setText(_("确认恢复"))
        dialog.cancelButton.setText(_("取消"))
        if not dialog.exec():
            return

        self._show_log_for_task()
        self.log.clear()
        self._append_log(start_msg)
        self._start_task(task_fn, task_kind="split_restore")

    def _prompt_directory_prefix(self) -> str | None:
        dialog = _DirectoryPrefixDialog(self._last_dir_prefix, self.window())
        if not dialog.exec():
            return None
        return dialog.prefix()

    def _on_remove_directory_prefix(self) -> None:
        if self._root is None or self._busy:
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
            _(
                "将移除 {count} 个下一级文件夹开头的“{prefix}”。文件夹内部内容不会修改。若目标名称已存在，操作会在修改前停止。"
            ).format(count=len(planned), prefix=prefix),
            self.window(),
        )
        dialog.yesButton.setText(_("移除前缀"))
        dialog.cancelButton.setText(_("取消"))
        if not dialog.exec():
            return

        self._show_log_for_task()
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

    def _show_log_for_task(self) -> None:
        if not self._preview_visible:
            self._preview_visible = True
            self.btn_toggle_preview.setChecked(True)
            self.preview_card.show()
        self.set_preview_tab("log")

    # ---- 后台任务调度 ----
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
            ("正在移除旧产物：", _("正在移除旧产物：{path}")),
            ("正在移除 ISWM 产物：", _("正在移除 ISWM 产物：{path}")),
            ("正在还原接管前文件：", _("正在还原接管前文件：{path}")),
            ("正在删除受管文件：", _("正在删除受管文件：{path}")),
            ("正在重新启用：", _("正在重新启用：{path}")),
            ("正在移除目录前缀：", _("正在移除目录前缀：{path}")),
            ("正在更新源文件状态：", _("正在更新源文件状态：{path}")),
            ("正在恢复源文件名：", _("正在恢复源文件名：{path}")),
        )
        for prefix, template in prefixes:
            if message.startswith(prefix):
                return template.format(path=message[len(prefix) :])
        fixed = {
            "合并完成。": _("合并完成。"),
            "已回滚到接管前状态。": _("已回滚到接管前状态。"),
            "拆分并启用独立源 Mod 完成。": _("拆分并启用独立源 Mod 完成。"),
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
        preserve_post = False
        if isinstance(result, MergeV2Result):
            preserve_post = True
            self._append_log(_("已生成：{master}").format(master=result.master_path))
            self._append_log(
                _("namespace 侧车：{ns} 个；禁用原文件：{dis} 个；启用：{en} 个。").format(
                    ns=len(result.namespace_paths),
                    dis=len(result.disabled_paths),
                    en=len(result.enabled_paths),
                )
            )
            if result.archived_paths:
                self._append_log(
                    _("已归档接管前快照：{count} 个文件。").format(
                        count=len(result.archived_paths)
                    )
                )
            self._last_master_path = result.master_path
            self.lbl_post_merge.setText(
                _("已生成 {name}").format(name=result.master_path.name)
            )
            self.btn_open_in_editor.setToolTip(str(result.master_path))
            self.post_merge_bar.show()
            InfoBar.success(
                title=_("合并完成"),
                content=_("已生成 {name} 和 {count} 个 namespace 侧车。").format(
                    name=result.master_path.name,
                    count=len(result.namespace_paths),
                ),
                parent=self,
                position=InfoBarPosition.TOP,
                duration=4000,
            )
        elif isinstance(result, RestoreResult):
            if result.mode == "rollback_takeover":
                msg = _("已恢复 {restored} 个接管前文件，移除 {deleted} 个受管产物。").format(
                    restored=len(result.restored_files),
                    deleted=len(result.deleted_files),
                )
                title = _("已回滚接管快照")
            else:
                msg = _("已移除 {deleted} 个受管产物，重新启用 {renamed} 个源 INI。").format(
                    deleted=len(result.deleted_files),
                    renamed=len(result.renamed_paths),
                )
                title = _("拆分恢复完成")
            self._append_log(msg)
            InfoBar.success(
                title=title,
                content=msg,
                parent=self,
                position=InfoBarPosition.TOP,
                duration=4000,
            )
        elif isinstance(result, EnableReport):
            msg = _("已重新启用 {count} 个 INI。").format(count=len(result.renamed_paths))
            self._append_log(msg)
            InfoBar.success(
                title=_("重新启用完成"),
                content=msg,
                parent=self,
                position=InfoBarPosition.TOP,
                duration=3500,
            )
        elif isinstance(result, DirectoryPrefixReport):
            msg = _("已移除 {count} 个文件夹的目录前缀。").format(
                count=len(result.renamed_paths)
            )
            self._append_log(msg)
            InfoBar.success(
                title=_("目录前缀移除完成"),
                content=msg,
                parent=self,
                position=InfoBarPosition.TOP,
                duration=3500,
            )

        self._unpacked_unit_ids = []
        self._inspect_current(preserve_post_merge=preserve_post, show_feedback=False)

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
        self._busy = busy
        self.progress.setVisible(busy)
        self._update_action_states()

    def _update_action_states(self) -> None:
        busy = self._busy
        has_root = self._root is not None
        insp = self._inspection
        det = insp.detected if insp is not None else None

        self.btn_folder.setEnabled(not busy)
        self.btn_empty_folder.setEnabled(not busy)
        self.btn_scan.setEnabled(not busy and has_root)
        self.btn_maintenance.setEnabled(not busy and has_root)
        self.btn_takeover.setEnabled(not busy)
        self.btn_rollback_banner.setEnabled(not busy)

        has_snapshot = bool(det and det.has_takeover_snapshot)
        has_disabled_or_managed = bool(
            insp is not None
            and (
                (det is not None and det.kind == "iswm_managed")
                or any(u.originally_disabled for u in insp.units)
                or any(
                    a.originally_disabled
                    for u in insp.units
                    for a in u.addons
                )
            )
        )
        self.act_rollback_snapshot.setEnabled(not busy and has_snapshot)
        self.act_split_restore.setEnabled(not busy and has_root and has_disabled_or_managed)
        self.act_remove_prefix.setEnabled(not busy and has_root)

        for w in (
            self.edit_character,
            self.edit_output,
            self.edit_key,
            self.edit_back,
            self.btn_pick_key,
            self.btn_pick_back,
            self.check_active,
            self.check_keep,
        ):
            w.setEnabled(not busy and has_root)

        for seg in self._unit_controls.values():
            seg.setEnabled(not busy)
        for seg in self._addon_controls.values():
            seg.setEnabled(not busy)

        can_apply = (
            not busy
            and has_root
            and self._last_preview is not None
            and self._last_preview.valid
        )
        self.btn_apply.setEnabled(can_apply)
        self.btn_open_dir.setEnabled(not busy and has_root)
        self.btn_open_in_editor.setEnabled(
            not busy
            and self._last_master_path is not None
            and self._last_master_path.is_file()
        )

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
