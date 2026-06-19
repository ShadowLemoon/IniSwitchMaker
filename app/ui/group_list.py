"""中栏：分组列表。

每个组一张卡：组名、按键、变量、档位数、删除。点击切到当前组。
"""
from __future__ import annotations

from PySide6.QtWidgets import (
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    FluentIcon,
    ListWidget,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
)

from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.models import Group
from app.ui.state import AppState


class GroupList(QWidget, RetranslatableMixin):
    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self._build_ui()
        self._state.groups_changed.connect(self._refresh)
        self._state.current_group_changed.connect(self._refresh_selection)
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        self.title = StrongBodyLabel("")
        root.addWidget(self.title)

        self.btn_new = PrimaryPushButton(FluentIcon.ADD, "")
        self.btn_new.clicked.connect(self._on_new)
        root.addWidget(self.btn_new)

        self.list = ListWidget()
        self.list.setSelectionMode(ListWidget.SingleSelection)
        self.list.currentRowChanged.connect(self._on_row_changed)
        root.addWidget(self.list, 1)

        self.btn_delete = PushButton(FluentIcon.DELETE, "")
        self.btn_delete.clicked.connect(self._on_delete)
        root.addWidget(self.btn_delete)

    def retranslate_ui(self) -> None:
        self.title.setText(_("切换组"))
        self.btn_new.setText(_("新建分组"))
        self.btn_delete.setText(_("删除当前组"))
        self._refresh()

    # ------ 行为 ------
    def _on_new(self) -> None:
        idx = len(self._state.groups()) + 1
        g = Group(name=_("分组 {n}").format(n=idx), key="VK_RIGHT", var=f"$switch{idx}")
        self._state.add_group(g)

    def _on_delete(self) -> None:
        cur = self._state.current_index()
        if cur >= 0:
            self._state.remove_group(cur)

    def _on_row_changed(self, row: int) -> None:
        self._state.set_current_group(row)

    def _refresh(self) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        for g in self._state.groups():
            stage_n = len(g.stages)
            member_n = len(g.members)
            text = _("{name} · {key} · {var} · {n} 档 · {m} 成员").format(
                name=g.name, key=g.key, var=g.var, n=stage_n, m=member_n
            )
            self.list.addItem(QListWidgetItem(text))
        self.list.blockSignals(False)
        self._refresh_selection(self._state.current_index())

    def _refresh_selection(self, idx: int) -> None:
        if 0 <= idx < self.list.count():
            self.list.setCurrentRow(idx)
        else:
            self.list.setCurrentRow(-1)
