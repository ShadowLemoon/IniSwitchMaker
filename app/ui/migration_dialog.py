"""增量迁移的顶点数逐项映射对话框。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    InfoBarPosition,
    MessageBoxBase,
    ScrollArea,
    SubtitleLabel,
)

from app.core.migrator import MemberKey, MigrationChange, member_key
from app.i18n.core import _
from app.i18n.retranslatable import RetranslatableMixin
from app.models import DrawIndexedMember
from app.ui.info_bar import InfoBar


class MigrationMappingDialog(MessageBoxBase, RetranslatableMixin):
    """让用户逐项选择同名部位的新顶点数，未选择项会被移除。"""

    def __init__(
        self,
        changes: list[MigrationChange],
        unavailable: set[MemberKey] | None = None,
        parent: QWidget | None = None,
        cancel_text: str | None = None,
    ) -> None:
        super().__init__(parent)
        self._changes = changes
        self._unavailable = tuple(sorted(unavailable or set()))
        self._cancel_text = cancel_text
        self._old_labels: list[BodyLabel] = []
        self._combos: list[ComboBox] = []
        self._options: list[list[DrawIndexedMember | None]] = []
        self._choices: dict[MemberKey, DrawIndexedMember | None] = {}
        self._build_view()
        self.widget.setMinimumWidth(860)
        self._bind_i18n()

    def _build_view(self) -> None:
        self.title = SubtitleLabel("")
        self.viewLayout.addWidget(self.title)

        self.hint = BodyLabel("")
        self.hint.setWordWrap(True)
        self.viewLayout.addWidget(self.hint)

        self.unavailable_hint = BodyLabel("")
        self.unavailable_hint.setWordWrap(True)
        self.viewLayout.addWidget(self.unavailable_hint)

        scroll = ScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(ScrollArea.Shape.NoFrame)
        scroll.setFixedHeight(min(360, max(88, 16 + len(self._changes) * 72)))
        scroll.viewport().setAutoFillBackground(False)
        scroll.viewport().setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        holder = QWidget()
        holder.setAutoFillBackground(False)
        holder.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.rows_layout = QVBoxLayout(holder)
        self.rows_layout.setContentsMargins(0, 4, 0, 4)
        self.rows_layout.setSpacing(10)

        for change in self._changes:
            row = QHBoxLayout()
            row.setSpacing(16)

            old_holder = QWidget()
            old_holder.setAutoFillBackground(False)
            old_holder.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            old_layout = QVBoxLayout(old_holder)
            old_layout.setContentsMargins(0, 0, 0, 0)
            old_layout.setSpacing(2)
            old_layout.addWidget(CaptionLabel(f"[{change.old_member.section}]"))
            old_label = BodyLabel("")
            old_label.setWordWrap(True)
            self._old_labels.append(old_label)
            old_layout.addWidget(old_label)
            row.addWidget(old_holder, 1)

            combo = ComboBox()
            combo.setMinimumWidth(360)
            options: list[DrawIndexedMember | None] = [None]
            combo.addItem("")
            for candidate in change.candidates:
                combo.addItem("")
                options.append(candidate.member)
            combo.setCurrentIndex(1 if len(change.candidates) == 1 else 0)
            self._combos.append(combo)
            self._options.append(options)
            row.addWidget(combo, 1)
            self.rows_layout.addLayout(row)

        self.rows_layout.addStretch(1)
        scroll.setWidget(holder)
        scroll.enableTransparentBackground()
        self.viewLayout.addWidget(scroll)

        self.yesButton.clicked.disconnect()
        self.yesButton.clicked.connect(self._try_accept)

    def retranslate_ui(self) -> None:
        self.title.setText(_("确认部位迁移"))
        self.hint.setText(
            _(
                "以下旧部位在同一 section 中找到了同名候选，但顶点数不同。"
                "请为每项选择新部位；选择「不迁移」会将旧成员从分组或常显列表移除。"
            )
        )

        if self._unavailable:
            items = "\n".join(
                _("• [{section}] {label}").format(
                    section=section,
                    label=label or _("（无标签，drawindexed = {args}）").format(args=args),
                )
                for section, label, args in self._unavailable
            )
            self.unavailable_hint.setText(
                _(
                    "以下 {n} 个旧成员未找到同一 section 下的同名候选，将自动移除：\n{items}"
                ).format(n=len(self._unavailable), items=items)
            )
            self.unavailable_hint.show()
        else:
            self.unavailable_hint.hide()

        for old_label, combo, change in zip(
            self._old_labels, self._combos, self._changes
        ):
            old_label.setText(
                _("旧部位：{label}").format(label=change.old_member.label)
            )
            combo.setItemText(0, _("不迁移（移除旧成员）"))
            for index, candidate in enumerate(change.candidates, start=1):
                combo.setItemText(
                    index,
                    _("新部位：{label} · drawindexed = {args}").format(
                        label=candidate.member.label,
                        args=candidate.member.raw_args,
                    ),
                )

        self.yesButton.setText(_("应用选择"))
        self.cancelButton.setText(self._cancel_text or _("取消打开"))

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
