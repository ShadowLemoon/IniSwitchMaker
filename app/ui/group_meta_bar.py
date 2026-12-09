"""组元数据面板：清晰区分组级共享属性与变量，内置实时校验与按键快选/录制。

- 根普通组 / 换色组：分组名、变量、按键、反向按键。
- 子切换组：仅编辑全组共享的分组名、共享按键、反向按键；分表变量置于下方 StageMatrix 分表条中。
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QWidget
from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    FluentIcon,
    LineEdit,
    MessageBoxBase,
    PushButton,
    RoundMenu,
    SubtitleLabel,
    ToolButton,
)

from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.models import Group
from app.ui.state import AppState


_QT_KEY_TO_3DM: dict[int, str] = {
    int(Qt.Key.Key_Up): "VK_UP",
    int(Qt.Key.Key_Down): "VK_DOWN",
    int(Qt.Key.Key_Left): "VK_LEFT",
    int(Qt.Key.Key_Right): "VK_RIGHT",
    int(Qt.Key.Key_Home): "VK_HOME",
    int(Qt.Key.Key_End): "VK_END",
    int(Qt.Key.Key_PageUp): "VK_PRIOR",
    int(Qt.Key.Key_PageDown): "VK_NEXT",
    int(Qt.Key.Key_Insert): "VK_INSERT",
    int(Qt.Key.Key_Delete): "VK_DELETE",
    int(Qt.Key.Key_Space): "VK_SPACE",
    int(Qt.Key.Key_Tab): "VK_TAB",
    int(Qt.Key.Key_Backspace): "VK_BACK",
    int(Qt.Key.Key_Minus): "VK_OEM_MINUS",
    int(Qt.Key.Key_Equal): "VK_OEM_PLUS",
    int(Qt.Key.Key_BracketLeft): "VK_OEM_4",
    int(Qt.Key.Key_BracketRight): "VK_OEM_6",
    int(Qt.Key.Key_Semicolon): "VK_OEM_1",
    int(Qt.Key.Key_Comma): "VK_OEM_COMMA",
    int(Qt.Key.Key_Period): "VK_OEM_PERIOD",
    int(Qt.Key.Key_Slash): "VK_OEM_2",
    int(Qt.Key.Key_QuoteLeft): "VK_OEM_3",
}
for _fn in range(1, 13):
    _QT_KEY_TO_3DM[int(getattr(Qt.Key, f"Key_F{_fn}"))] = f"VK_F{_fn}"


def qt_key_event_to_3dm(event: QKeyEvent) -> str | None:
    """将 Qt 键盘事件转为 3DMigoto 按键表达式（支持可选修饰键）。"""
    key = int(event.key())
    if key in (
        int(Qt.Key.Key_Control),
        int(Qt.Key.Key_Shift),
        int(Qt.Key.Key_Alt),
        int(Qt.Key.Key_Meta),
        int(Qt.Key.Key_Escape),
        int(Qt.Key.Key_Return),
        int(Qt.Key.Key_Enter),
    ):
        return None
    base: str | None = _QT_KEY_TO_3DM.get(key)
    if base is None:
        if int(Qt.Key.Key_A) <= key <= int(Qt.Key.Key_Z):
            base = chr(key)
        elif int(Qt.Key.Key_0) <= key <= int(Qt.Key.Key_9):
            base = chr(key)
        else:
            return None
    mods = event.modifiers()
    prefix: list[str] = []
    if mods & Qt.KeyboardModifier.ControlModifier:
        prefix.append("ctrl")
    if mods & Qt.KeyboardModifier.AltModifier:
        prefix.append("alt")
    if mods & Qt.KeyboardModifier.ShiftModifier:
        prefix.append("shift")
    return " ".join([*prefix, base])


class KeyCaptureDialog(MessageBoxBase):
    """轻量按键录制弹窗：直接按下目标按键（或鼠标中/右键）即填充 3DMigoto 按键名。"""

    def __init__(self, parent: QWidget, current_key: str = "") -> None:
        super().__init__(parent)
        self._captured: str = current_key
        self.titleLabel = SubtitleLabel(_("录制切换按键"))
        self.viewLayout.addWidget(self.titleLabel)
        self.hintLabel = CaptionLabel(
            _("请直接按下键盘按键（支持 Ctrl / Alt / Shift 组合），或点击下方区域按鼠标中/右键。")
        )
        self.hintLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.hintLabel)
        self.preview = BodyLabel(current_key or _("等待按键输入…"))
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumHeight(44)
        self.preview.setStyleSheet(
            "QLabel { border: 1px dashed rgba(128, 128, 128, 0.5); border-radius: 6px; font-weight: 600; }"
        )
        self.viewLayout.addWidget(self.preview)
        self.yesButton.setText(_("使用此按键"))
        self.yesButton.setEnabled(bool(current_key))
        self.cancelButton.setText(_("取消"))
        self.widget.setMinimumWidth(380)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            return
        captured = qt_key_event_to_3dm(event)
        if captured:
            self._captured = captured
            self.preview.setText(captured)
            self.yesButton.setEnabled(True)
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.MiddleButton:
            self._captured = "VK_MBUTTON"
            self.preview.setText(self._captured)
            self.yesButton.setEnabled(True)
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._captured = "VK_RBUTTON"
            self.preview.setText(self._captured)
            self.yesButton.setEnabled(True)
            event.accept()
            return
        super().mousePressEvent(event)

    def captured_key(self) -> str:
        return self._captured


def show_key_picker_menu(
    anchor: QWidget,
    current_value: str,
    on_pick,
    *,
    allow_clear: bool = False,
) -> None:
    """弹出常用 3DMigoto 按键快选与录制菜单。"""
    menu = RoundMenu(parent=anchor)
    act_capture = Action(FluentIcon.EDIT, _("按下键盘录制…"))

    def do_capture() -> None:
        dlg = KeyCaptureDialog(anchor.window(), current_value)
        if dlg.exec() and dlg.captured_key():
            on_pick(dlg.captured_key())

    act_capture.triggered.connect(do_capture)
    menu.addAction(act_capture)
    menu.addSeparator()

    groups: list[tuple[str, list[str]]] = [
        (_("方向键"), ["VK_UP", "VK_DOWN", "VK_LEFT", "VK_RIGHT"]),
        (_("功能键 F1-F12"), [f"VK_F{i}" for i in range(1, 13)]),
        (_("导航与翻页"), ["VK_HOME", "VK_END", "VK_PRIOR", "VK_NEXT", "VK_INSERT", "VK_DELETE"]),
        (_("鼠标按键"), ["VK_RBUTTON", "VK_MBUTTON"]),
    ]
    for title, keys in groups:
        sub = RoundMenu(title, parent=menu)
        for k in keys:
            act = Action(k)
            act.triggered.connect(lambda _c=False, key=k: on_pick(key))
            sub.addAction(act)
        menu.addMenu(sub)

    if allow_clear:
        menu.addSeparator()
        act_clear = Action(FluentIcon.DELETE, _("清空反向按键"))
        act_clear.triggered.connect(lambda: on_pick(""))
        menu.addAction(act_clear)

    menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height())))


class GroupMetaBar(QWidget, RetranslatableMixin):
    """组元数据条；没有选中组时禁用输入框。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self._suspend_emit = False
        self._build_ui()
        self._state.current_group_changed.connect(lambda _i: self._refresh())
        self._state.current_slot_changed.connect(lambda _i: self._refresh())
        self._state.groups_changed.connect(self._refresh)
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QGridLayout(self)
        root.setContentsMargins(12, 8, 12, 6)
        root.setHorizontalSpacing(10)
        root.setVerticalSpacing(6)

        # Row 0: 分组名 + (根组/换色组显示变量)
        self.lbl_name = BodyLabel("")
        self.edit_name = LineEdit()
        self.edit_name.setMinimumWidth(140)
        self.edit_name.editingFinished.connect(self._on_name_done)
        root.addWidget(self.lbl_name, 0, 0)
        root.addWidget(self.edit_name, 0, 1)

        self.lbl_var = BodyLabel("")
        self.edit_var = LineEdit()
        self.edit_var.setMinimumWidth(120)
        self.edit_var.editingFinished.connect(self._on_var_done)
        root.addWidget(self.lbl_var, 0, 2)
        root.addWidget(self.edit_var, 0, 3)

        # Row 1: 按键(+录制) + 反向按键(+录制)
        self.lbl_key = BodyLabel("")
        key_holder = QWidget()
        key_layout = QHBoxLayout(key_holder)
        key_layout.setContentsMargins(0, 0, 0, 0)
        key_layout.setSpacing(4)
        self.edit_key = LineEdit()
        self.edit_key.setMinimumWidth(110)
        self.edit_key.editingFinished.connect(self._on_key_done)
        self.btn_pick_key = ToolButton(FluentIcon.CHEVRON_DOWN_MED)
        self.btn_pick_key.setFixedWidth(32)
        self.btn_pick_key.clicked.connect(self._on_pick_key)
        key_layout.addWidget(self.edit_key, 1)
        key_layout.addWidget(self.btn_pick_key)
        root.addWidget(self.lbl_key, 1, 0)
        root.addWidget(key_holder, 1, 1)

        self.lbl_back = BodyLabel("")
        back_holder = QWidget()
        back_layout = QHBoxLayout(back_holder)
        back_layout.setContentsMargins(0, 0, 0, 0)
        back_layout.setSpacing(4)
        self.edit_back = LineEdit()
        self.edit_back.setMinimumWidth(110)
        self.edit_back.editingFinished.connect(self._on_back_done)
        self.btn_pick_back = ToolButton(FluentIcon.CHEVRON_DOWN_MED)
        self.btn_pick_back.setFixedWidth(32)
        self.btn_pick_back.clicked.connect(self._on_pick_back)
        back_layout.addWidget(self.edit_back, 1)
        back_layout.addWidget(self.btn_pick_back)
        root.addWidget(self.lbl_back, 1, 2)
        root.addWidget(back_holder, 1, 3)

        # Row 2: 整行横向语义提示条（不再挤压在最右列竖排换行）
        self.slot_hint = CaptionLabel("")
        self.slot_hint.setWordWrap(True)
        root.addWidget(self.slot_hint, 2, 0, 1, 4)

        # Row 3: 整行内联校验告警条
        self.name_warning = CaptionLabel("")
        self.name_warning.setWordWrap(True)
        self.name_warning.hide()
        root.addWidget(self.name_warning, 3, 0, 1, 4)

        root.setColumnStretch(1, 3)
        root.setColumnStretch(3, 2)

    def retranslate_ui(self) -> None:
        self.lbl_name.setText(_("分组名："))
        self.lbl_back.setText(_("反向按键："))
        self.lbl_var.setText(_("变量："))
        self.edit_name.setPlaceholderText(_("分组名"))
        self.edit_key.setPlaceholderText(_("VK_RIGHT 等"))
        self.edit_back.setPlaceholderText(_("可选，例如 VK_LEFT"))
        self.edit_var.setPlaceholderText(_("不含 $，如 switch1"))
        self.btn_pick_key.setToolTip(_("选择常用按键或直接录制"))
        self.btn_pick_back.setToolTip(_("选择或录制反向按键"))
        self._refresh()

    def _on_pick_key(self) -> None:
        g = self._state.selected_group()
        if g is None:
            return
        show_key_picker_menu(
            self.btn_pick_key,
            g.key,
            self._apply_picked_key,
            allow_clear=False,
        )

    def _apply_picked_key(self, value: str) -> None:
        g = self._state.selected_group()
        if g is None or not value:
            return
        self.edit_key.setText(value)
        if value != g.key:
            g.key = value
            self._state.notify_group_mutated()

    def _on_pick_back(self) -> None:
        g = self._state.selected_group()
        if g is None:
            return
        show_key_picker_menu(
            self.btn_pick_back,
            g.back,
            self._apply_picked_back,
            allow_clear=True,
        )

    def _apply_picked_back(self, value: str) -> None:
        g = self._state.selected_group()
        if g is None:
            return
        self.edit_back.setText(value)
        if value != g.back:
            g.back = value
            self._state.notify_group_mutated()

    def _refresh(self) -> None:
        g = self._state.selected_group()
        color = self._state.current_color_group()
        slot = color or self._state.current_slot()
        is_child = isinstance(g, Group) and self._state.parent_of(g) is not None
        enabled = g is not None and slot is not None

        for w in (
            self.edit_name,
            self.edit_key,
            self.edit_back,
            self.edit_var,
            self.btn_pick_key,
            self.btn_pick_back,
        ):
            w.setEnabled(enabled)

        # 子组变量收拢到下方 StageMatrix 分表条，顶部仅保留组级共享属性
        show_var = not is_child
        self.lbl_var.setVisible(show_var)
        self.edit_var.setVisible(show_var)
        self.lbl_key.setText(_("共享按键：") if is_child else _("按键："))
        self.lbl_var.setText(_("变量："))

        self._suspend_emit = True
        try:
            self.edit_name.setText(g.name if g else "")
            self.edit_key.setText(g.key if g else "")
            self.edit_back.setText(g.back if g else "")
            self.edit_var.setText(slot.var.lstrip("$") if slot else "")
        finally:
            self._suspend_emit = False

        # 语义提示条：普通组显示，换色组隐藏（保持与既有界面约定和单测一致）
        self.slot_hint.setVisible(color is None and g is not None)
        if color is None and isinstance(g, Group) and slot is not None:
            if not is_child:
                self.slot_hint.setText(_("普通切换组 · 生效条件：$active == 1"))
            elif len(g.slots) > 1:
                self.slot_hint.setText(
                    _("ⓘ 按键为「{name}」全部 {n} 个分表共享；各分表的变量与档位相互独立，在下方分表条切换编辑。").format(
                        name=g.name,
                        n=len(g.slots),
                    )
                )
            else:
                self.slot_hint.setText(
                    _("ⓘ 子切换组 · 变量、生效条件与扩展到其他上级档位均在下方分表条中管理。")
                )
        else:
            self.slot_hint.clear()

        # 实时校验（精确针对当前分表变量 + 当前组按键）
        errors: list[str] = []
        warnings: list[str] = []
        if g is not None and slot is not None:
            s_idx = 0 if color is not None else self._state.current_slot_index()
            var_err = self._state.validate_slot_var(g, s_idx, slot.var)
            if var_err:
                errors.append(var_err)
            key_warn = self._state.key_conflict_warning(g)
            if key_warn:
                if not g.key.strip():
                    errors.append(key_warn)
                else:
                    warnings.append(key_warn)

        if errors:
            msg = "⚠ " + "  |  ".join(errors)
            self.name_warning.setStyleSheet("color: #e81123;")
            self.name_warning.setText(msg)
            self.name_warning.show()
            self.edit_var.setToolTip(msg)
        elif warnings:
            msg = "⚠ " + "  |  ".join(warnings)
            self.name_warning.setStyleSheet("color: #d97706;")
            self.name_warning.setText(msg)
            self.name_warning.show()
            self.edit_var.setToolTip("")
        else:
            self.name_warning.clear()
            self.name_warning.hide()
            self.edit_var.setToolTip("")

    def _on_name_done(self) -> None:
        if self._suspend_emit:
            return
        g = self._state.selected_group()
        if g is None:
            return
        value = self.edit_name.text().strip()
        if not value:
            self._suspend_emit = True
            self.edit_name.setText(g.name)
            self._suspend_emit = False
            return
        if value == g.name:
            return
        g.name = value
        self._state.notify_group_mutated()

    def _on_key_done(self) -> None:
        if self._suspend_emit:
            return
        g = self._state.selected_group()
        if g is None:
            return
        value = self.edit_key.text().strip()
        if not value:
            self._suspend_emit = True
            self.edit_key.setText(g.key)
            self._suspend_emit = False
            return
        if value == g.key:
            return
        g.key = value
        self._state.notify_group_mutated()

    def _on_back_done(self) -> None:
        if self._suspend_emit:
            return
        g = self._state.selected_group()
        if g is None:
            return
        value = self.edit_back.text().strip()
        if value == g.back:
            return
        g.back = value
        self._state.notify_group_mutated()

    def _on_var_done(self) -> None:
        if self._suspend_emit:
            return
        slot = self._state.current_color_group() or self._state.current_slot()
        if slot is None:
            return
        raw = self.edit_var.text().strip()
        if not raw:
            self._suspend_emit = True
            self.edit_var.setText(slot.var.lstrip("$"))
            self._suspend_emit = False
            return
        new = "$" + raw.lstrip("$")
        if new == slot.var:
            return
        slot.var = new
        self._state.notify_group_mutated()
