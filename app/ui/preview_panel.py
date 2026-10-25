"""右下：预览面板。

支持两种模式：
- 切换部分：展示当前组导出的 ini 片段。
- 全文件：按当前 IniDocument + 全部 Group + 游戏模板渲染完整 ini。
"""
from __future__ import annotations

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import ComboBox, PlainTextEdit, StrongBodyLabel

from app.core.ini_writer import render_full_ini
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.ui.state import AppState


class PreviewPanel(QWidget, RetranslatableMixin):
    MODE_GROUP = "group"
    MODE_FULL = "full"

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self._build_ui()
        self._state.groups_changed.connect(self._refresh)
        self._state.current_group_changed.connect(lambda _i: self._refresh())
        self._state.current_slot_changed.connect(lambda _i: self._refresh())
        self._state.document_changed.connect(lambda _d: self._refresh())
        self._state.game_changed.connect(lambda _g: self._refresh())
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(8)
        self.title = StrongBodyLabel("")
        header.addWidget(self.title)
        header.addStretch(1)

        self.mode_combo = ComboBox()
        # qfluentwidgets 当前版本的 ComboBox userData/currentData 不可靠，
        # 这里用固定 index 映射：0=切换部分，1=全文件。
        self.mode_combo.addItem("")
        self.mode_combo.addItem("")
        self.mode_combo.currentIndexChanged.connect(lambda _i: self._refresh())
        header.addWidget(self.mode_combo)
        root.addLayout(header)

        self.edit = PlainTextEdit()
        self.edit.setReadOnly(True)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.Monospace)
        mono.setPointSize(9)
        self.edit.setFont(mono)
        root.addWidget(self.edit, 1)

    def retranslate_ui(self) -> None:
        self.title.setText(_("预览"))
        self.mode_combo.setItemText(0, _("切换部分"))
        self.mode_combo.setItemText(1, _("全文件"))
        self._refresh()

    def _mode(self) -> str:
        return self.MODE_FULL if self.mode_combo.currentIndex() == 1 else self.MODE_GROUP

    def _refresh(self) -> None:
        try:
            if self._mode() == self.MODE_FULL:
                self._refresh_full_file()
            else:
                self._refresh_group_snippet()
        except Exception as e:
            self.edit.setPlainText(_("; 预览生成失败：{err}").format(err=e))

    def _refresh_group_snippet(self) -> None:
        color = self._state.current_color_group()
        if color is not None:
            from app.core.textures import render_slot_texture
            doc = self._state.document()
            slots = {s.id: s for s in doc.texture_slots} if doc else {}
            lines = []
            for identity in color.slots:
                if identity not in slots:
                    raise ValueError(_("源贴图槽已消失：") + identity)
                slot = slots[identity]
                lines.extend(["; " + slot.name, *render_slot_texture(slot, color), ""])
            self.edit.setPlainText("\n".join(lines) or _("; 尚未加入贴图槽"))
            return
        g = self._state.current_group()
        slot = self._state.current_slot()
        if g is None or slot is None:
            self.edit.setPlainText(_("; 尚未选择切换组"))
            return
        path_cond = self._slot_path_condition(g, slot)
        from app.core.preview import render_slot_at_path
        self.edit.setPlainText(render_slot_at_path(g, slot, path_cond))

    def _slot_path_condition(self, group, slot) -> str:
        """从根到 (group, slot) 的路径条件（不含 $active）。"""
        groups = self._state.groups()
        for idx, own_slot in enumerate(group.slots):
            if own_slot is slot:
                slot_index = idx
                break
        else:
            return ""
        from app.core.ini_writer import slot_path_conditions
        paths = slot_path_conditions(groups)
        return paths.get((id(group), slot_index), "")

    def _refresh_full_file(self) -> None:
        doc = self._state.document()
        if doc is None:
            self.edit.setPlainText(_("; 尚未加载 ini"))
            return
        self.edit.setPlainText(
            render_full_ini(
                doc,
                self._state.groups(),
                self._state.game(),
                simple_skips=self._state.simple_skips(),
                fixed_group=self._state.fixed_group(),
                color_groups=self._state.color_groups(),
                texture_resources=self._state.texture_project().resources,
                texture_sources=self._state.texture_project().source_records,
            )
        )
