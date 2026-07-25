"""增量迁移的顶点数逐项映射对话框。"""
from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QScrollArea, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    ComboBox,
    InfoBar,
    InfoBarPosition,
    MessageBoxBase,
    SubtitleLabel,
)

from app.core.migrator import MemberKey, MigrationChange, member_key
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.models import DrawIndexedMember


class MigrationMappingDialog(MessageBoxBase, RetranslatableMixin):
    """让用户逐项选择同名部位的新顶点数，未选择项会被移除。"""

    def __init__(
        self,
        changes: list[MigrationChange],
        unavailable_count: int = 0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._changes = changes
        self._unavailable_count = unavailable_count
        self._combos: list[ComboBox] = []
        self._options: list[list[DrawIndexedMember | None]] = []
        self._choices: dict[MemberKey, DrawIndexedMember | None] = {}
        self._build_view()
        self.widget.setMinimumWidth(760)
        self._bind_i18n()

    def _build_view(self) -> None:
        self.title = SubtitleLabel("")
        self.viewLayout.addWidget(self.title)

        self.hint = BodyLabel("")
        self.hint.setWordWrap(True)
        self.viewLayout.addWidget(self.hint)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setMinimumHeight(min(520, 96 + len(self._changes) * 58))
        holder = QWidget()
        self.rows_layout = QVBoxLayout(holder)
        self.rows_layout.setContentsMargins(0, 4, 0, 4)
        self.rows_layout.setSpacing(8)

        for change in self._changes:
            row = QHBoxLayout()
            row.setSpacing(12)
            old = BodyLabel(
                _("[{section}] {name}：顶点数 {count}").format(
                    section=change.old_member.section,
                    name=change.old_member.label,
                    count=change.old_vertex_count,
                )
            )
            old.setWordWrap(True)
            row.addWidget(old, 1)

            combo = ComboBox()
            options: list[DrawIndexedMember | None] = [None]
            combo.addItem("")
            for candidate in change.candidates:
                combo.addItem(
                    _("迁移到顶点数 {count}（{args}）").format(
                        count=candidate.vertex_count,
                        args=candidate.member.raw_args,
                    )
                )
                options.append(candidate.member)
            combo.setCurrentIndex(0)
            self._combos.append(combo)
            self._options.append(options)
            row.addWidget(combo, 1)
            self.rows_layout.addLayout(row)

        self.rows_layout.addStretch(1)
        scroll.setWidget(holder)
        self.viewLayout.addWidget(scroll, 1)

        self.yesButton.clicked.disconnect()
        self.yesButton.clicked.connect(self._try_accept)

    def retranslate_ui(self) -> None:
        self.title.setText(_("选择顶点数迁移"))
        if self._unavailable_count:
            self.hint.setText(
                _(
                    "以下项目名字相同但顶点数发生变化，请逐项选择。未选择的项目会从原分组或常显列表移除。"
                    "另有 {n} 个项目无法按同一 section、同一名字匹配，也会被移除。"
                ).format(n=self._unavailable_count)
            )
        else:
            self.hint.setText(
                _(
                    "以下项目名字相同但顶点数发生变化，请逐项选择。"
                    "未选择的项目会从原分组或常显列表移除。"
                )
            )
        for combo, change in zip(self._combos, self._changes):
            combo.setItemText(0, _("不迁移（移除该成员）"))
            for index, candidate in enumerate(change.candidates, start=1):
                combo.setItemText(
                    index,
                    _("迁移到顶点数 {count}（{args}）").format(
                        count=candidate.vertex_count,
                        args=candidate.member.raw_args,
                    ),
                )
        self.yesButton.setText(_("应用迁移"))
        self.cancelButton.setText(_("取消"))

    def choices(self) -> dict[MemberKey, DrawIndexedMember | None]:
        return dict(self._choices)

    def _try_accept(self) -> None:
        choices: dict[MemberKey, DrawIndexedMember | None] = {}
        selected_targets: dict[MemberKey, MemberKey] = {}
        for change, combo, options in zip(self._changes, self._combos, self._options):
            target = options[combo.currentIndex()]
            old_key = member_key(change.old_member)
            choices[old_key] = target
            if target is None:
                continue
            target_key = member_key(target)
            previous = selected_targets.get(target_key)
            if previous is not None and previous != old_key:
                InfoBar.warning(
                    title=_("迁移目标重复"),
                    content=_("同一个新部位不能同时对应多个旧部位，请重新选择。"),
                    parent=self,
                    position=InfoBarPosition.TOP,
                    duration=3500,
                )
                return
            selected_targets[target_key] = old_key

        self._choices = choices
        self.accept()
