"""右栏：档位矩阵。

单表显示，行按 TextureOverride 节分组：每个节起始处插入一行"分组标题"
（整行合并，无 checkbox）。其余行 = 该节下被加入本组的成员。
列 = 档位（0..N-1），单元格 = qfw.CheckBox。
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    FluentIcon,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    TableWidget,
)

from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.models import DrawCall, GroupMember
from app.ui.parts_pool import DRAWCALL_MIME
from app.ui.state import AppState


def _section_short(name: str) -> str:
    """去掉 'TextureOverride' 前缀和角色名前缀，只保留 BodyA/B/... 这种短名。

    例如 'TextureOverrideHyacineBodyA' → 'BodyA'。
    找不到 'Body'/'Head'/'Hair' 之类关键字时退化为节名末段。
    """
    raw = name.removeprefix("TextureOverride")
    for kw in ("Body", "Head", "Hair", "Face", "Coat", "Dress", "Arm", "Leg", "Chest"):
        idx = raw.rfind(kw)
        if idx >= 0:
            return raw[idx:]
    return raw or name


class StageMatrix(QWidget, RetranslatableMixin):
    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self.setAcceptDrops(True)
        # 表格行 → 全局 member 索引（section 标题行存 -1）
        self._row_to_member: list[int] = []
        self._current_member: int = -1
        self._build_ui()
        self._state.current_group_changed.connect(lambda _i: self._refresh())
        self._state.groups_changed.connect(self._refresh)
        self._state.document_changed.connect(lambda _d: self._refresh())
        self._bind_i18n()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        self.title = StrongBodyLabel("")
        root.addWidget(self.title)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.btn_add_stage = PrimaryPushButton(FluentIcon.ADD, "")
        self.btn_add_stage.clicked.connect(self._on_add_stage)
        self.btn_del_stage = PushButton(FluentIcon.REMOVE, "")
        self.btn_del_stage.clicked.connect(self._on_del_stage)
        self.btn_del_member = PushButton(FluentIcon.DELETE, "")
        self.btn_del_member.clicked.connect(self._on_del_member)
        bar.addWidget(self.btn_add_stage)
        bar.addWidget(self.btn_del_stage)
        bar.addStretch(1)
        bar.addWidget(self.btn_del_member)
        root.addLayout(bar)

        self.hint = CaptionLabel("")
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.hint)

        self.table = TableWidget(self)
        self.table.setColumnCount(0)
        self.table.setRowCount(0)
        # 全部对齐 ZZZ-OneDragon 的 area_table 设置
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setWordWrap(True)
        self.table.verticalHeader().setVisible(True)
        self.table.setEditTriggers(TableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(TableWidget.SelectionMode.NoSelection)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # cellClicked: 点任意单元格（含 checkbox）都更新当前行
        self.table.cellClicked.connect(self._on_cell_clicked)
        root.addWidget(self.table, 1)

    def retranslate_ui(self) -> None:
        self.title.setText(_("档位矩阵"))
        self.btn_add_stage.setText(_("+ 档位"))
        self.btn_del_stage.setText(_("- 末档"))
        self.btn_del_member.setText(_("移除选中部位"))
        self._refresh()

    # ---- 拖入 ----
    def dragEnterEvent(self, ev: QDragEnterEvent) -> None:  # noqa: N802
        if ev.mimeData().hasFormat(DRAWCALL_MIME) and self._state.current_group() is not None:
            ev.acceptProposedAction()

    def dragMoveEvent(self, ev) -> None:  # noqa: N802
        if ev.mimeData().hasFormat(DRAWCALL_MIME):
            ev.acceptProposedAction()

    def dropEvent(self, ev: QDropEvent) -> None:  # noqa: N802
        group = self._state.current_group()
        doc = self._state.document()
        if group is None or doc is None:
            ev.ignore()
            return
        raw = ev.mimeData().data(DRAWCALL_MIME).data().decode("utf-8", errors="ignore")
        parts = raw.split("\t")
        if len(parts) != 3:
            ev.ignore()
            return
        sec, label, raw_args = parts

        # 在 doc 里找对应的 drawcall（按 section + raw_args）；label 仅用作 fallback
        dc: DrawCall | None = None
        for c in doc.sections.get(sec, []):
            if (c.raw_args or "") == raw_args:
                dc = c
                break
        if dc is None or dc.fixed:
            ev.ignore()
            return

        # 去重：组内已经有这条
        for m in group.members:
            if m.section == sec and m.raw_args == raw_args and m.label == label:
                ev.acceptProposedAction()
                return

        group.members.append(GroupMember(
            section=sec, label=label or dc.label or "", raw_args=raw_args,
        ))
        if not group.stages:
            group.stages.append([])
        self._state.notify_group_mutated()
        ev.acceptProposedAction()

    # ---- 增删档位 / 删成员 ----
    def _on_add_stage(self) -> None:
        g = self._state.current_group()
        if g is None:
            return
        g.stages.append([])
        self._state.notify_group_mutated()

    def _on_del_stage(self) -> None:
        g = self._state.current_group()
        if g is None or not g.stages:
            return
        g.stages.pop()
        self._state.notify_group_mutated()

    def _on_del_member(self) -> None:
        g = self._state.current_group()
        if g is None:
            return
        r = self._current_member
        if not (0 <= r < len(g.members)):
            return
        del g.members[r]
        for s_idx, stage in enumerate(g.stages):
            new_stage = []
            for mi in stage:
                if mi == r:
                    continue
                new_stage.append(mi - 1 if mi > r else mi)
            g.stages[s_idx] = new_stage
        self._current_member = -1
        self._state.notify_group_mutated()

    def _on_cell_toggled(self, member_idx: int, stage_idx: int, checked: bool) -> None:
        g = self._state.current_group()
        if g is None:
            return
        if stage_idx >= len(g.stages):
            return
        stage = g.stages[stage_idx]
        if checked and member_idx not in stage:
            stage.append(member_idx)
        elif not checked and member_idx in stage:
            stage.remove(member_idx)
        self._state.notify_group_mutated()

    def _on_cell_clicked(self, row: int, _col: int) -> None:
        if not (0 <= row < len(self._row_to_member)):
            return
        m_idx = self._row_to_member[row]
        # 标题行：忽略点击，不改变当前选中
        if m_idx < 0:
            self._current_member = -1
            self.btn_del_member.setEnabled(False)
            return
        self._current_member = m_idx
        self.btn_del_member.setEnabled(True)

    # ---- 渲染 ----
    def _refresh(self) -> None:
        g = self._state.current_group()
        if g is None:
            self.table.setVisible(False)
            self.hint.setVisible(True)
            self.hint.setText(_("从中栏选择一个组，或新建一个组开始编辑。"))
            self.btn_add_stage.setEnabled(False)
            self.btn_del_stage.setEnabled(False)
            self.btn_del_member.setEnabled(False)
            self._row_to_member = []
            return

        self.btn_add_stage.setEnabled(True)
        self.btn_del_stage.setEnabled(bool(g.stages))

        if not g.members:
            self.table.setVisible(False)
            self.hint.setVisible(True)
            self.hint.setText(_("把左栏的部位拖到这里加入本组。"))
            self.btn_del_member.setEnabled(False)
            self._row_to_member = []
            return

        self.hint.setVisible(False)
        self.table.setVisible(True)

        # 按 section 把全局成员索引分桶（保持原成员添加顺序）
        buckets: dict[str, list[int]] = {}
        for i, m in enumerate(g.members):
            buckets.setdefault(m.section, []).append(i)

        # 计算表格行数 = 每个 section 一个标题行 + 该 section 成员行
        total_rows = sum(1 + len(v) for v in buckets.values())
        col_count = max(1, len(g.stages))

        self.table.blockSignals(True)
        # setRowCount(0) 比 clearContents() 更彻底：会销毁所有 cellWidget，
        # 避免上一轮 CheckBox 残留覆盖新填的标题 item。
        self.table.setRowCount(0)
        self.table.clearSpans()
        # 必须先设列数再设行数，否则新行可能按旧列数（或 0）建格子，
        # 后续即便 setColumnCount 也无法挽回，导致多列 widget 显示在同一格里。
        self.table.setColumnCount(col_count)
        self.table.setRowCount(total_rows)
        # 每列固定宽度，参照 ZZZ-OneDragon 那个表格的做法
        for c in range(col_count):
            self.table.setColumnWidth(c, 56)

        if g.stages:
            self.table.setHorizontalHeaderLabels(
                [_("档 {n}").format(n=i) for i in range(len(g.stages))]
            )
        else:
            self.table.setHorizontalHeaderLabels([_("(无档位)")])

        # row → member_idx 映射；标题行 = -1
        self._row_to_member = []
        vh_labels: list[str] = []

        row = 0
        for sec, member_idxs in buckets.items():
            short = _section_short(sec)
            # ---- 分组标题行：section 名只放进行头，表格本体留空 ----
            self._row_to_member.append(-1)
            vh_labels.append(short)
            # 标题行也设一下高度，避免被压扁
            self.table.setRowHeight(row, 32)
            row += 1

            # ---- 成员行 ----
            for mi in member_idxs:
                m = g.members[mi]
                self._row_to_member.append(mi)
                vh_labels.append(m.label)
                for c in range(len(g.stages)):
                    cb = CheckBox()
                    cb.setChecked(mi in g.stages[c])
                    cb.setFixedSize(32, 32)
                    cb.setStyleSheet(cb.styleSheet() + 'CheckBox { margin-left: 8px; }')
                    cb.toggled.connect(
                        lambda checked, rr=mi, cc=c: self._on_cell_toggled(rr, cc, checked)
                    )
                    self.table.setCellWidget(row, c, cb)
                row += 1

        self.table.setVerticalHeaderLabels(vh_labels)
        self.table.blockSignals(False)
        self.table.resizeColumnsToContents()

        # 选中状态根据新表清理
        if not (0 <= self._current_member < len(g.members)):
            self._current_member = -1
        self.btn_del_member.setEnabled(self._current_member >= 0)