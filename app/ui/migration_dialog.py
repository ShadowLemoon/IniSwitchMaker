"""增量迁移的顶点数逐项映射对话框。"""
from __future__ import annotations

from collections.abc import Sequence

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
    isDarkTheme,
    qconfig,
)

from app.core.migrator import MemberKey, MigrationChange, member_key
from app.i18n.core import _, i18n
from app.i18n.retranslatable import RetranslatableMixin
from app.models import DrawIndexedMember, FixedGroup, Group
from app.ui.info_bar import InfoBar


def format_vertex_delta(old_count: int, new_count: int) -> str:
    """格式化旧→新顶点数及差值，例如 '351 → 368 (+17)'。"""
    delta = new_count - old_count
    sign = "+" if delta > 0 else ""
    return f"{old_count} → {new_count} ({sign}{delta})"


def _collect_affected_groups(
    groups: Sequence[Group] | None,
    fixed_group: FixedGroup | None,
) -> dict[MemberKey, list[str]]:
    affected: dict[MemberKey, list[str]] = {}

    def walk(group: Group) -> None:
        for slot in group.slots:
            for member in slot.members:
                if isinstance(member, DrawIndexedMember):
                    names = affected.setdefault(member_key(member), [])
                    if group.name not in names:
                        names.append(group.name)
        for child in group.children:
            walk(child)

    for group in groups or ():
        walk(group)
    if fixed_group is not None:
        fixed_label = _("常显")
        for member in fixed_group.members:
            if isinstance(member, DrawIndexedMember):
                names = affected.setdefault(member_key(member), [])
                if fixed_label not in names:
                    names.append(fixed_label)
    return affected


class MigrationMappingDialog(MessageBoxBase, RetranslatableMixin):
    """让用户逐项选择同名部位的新顶点数，未选择项会被移除。"""

    def __init__(
        self,
        changes: list[MigrationChange],
        unavailable: set[MemberKey] | None = None,
        parent: QWidget | None = None,
        cancel_text: str | None = None,
        *,
        affected_groups: dict[MemberKey, Sequence[str]] | None = None,
        groups: Sequence[Group] | None = None,
        fixed_group: FixedGroup | None = None,
    ) -> None:
        super().__init__(parent)
        self._changes = changes
        self._unavailable = tuple(sorted(unavailable or set()))
        self._cancel_text = cancel_text
        if affected_groups is not None:
            self._affected_groups: dict[MemberKey, tuple[str, ...]] = {
                key: tuple(names) for key, names in affected_groups.items()
            }
        elif groups is not None or fixed_group is not None:
            collected = _collect_affected_groups(groups, fixed_group)
            self._affected_groups = {key: tuple(names) for key, names in collected.items()}
        else:
            self._affected_groups = {}

        self._old_labels: list[BodyLabel] = []
        self._delta_labels: list[CaptionLabel] = []
        self._group_labels: list[CaptionLabel] = []
        self._combos: list[ComboBox] = []
        self._options: list[list[DrawIndexedMember | None]] = []
        self._choices: dict[MemberKey, DrawIndexedMember | None] = {}
        self._signals_disconnected = False
        self._build_view()
        self.widget.setMinimumWidth(880)
        qconfig.themeChanged.connect(self._on_theme_changed)
        self.finished.connect(self._disconnect_signals)
        self._bind_i18n()

    def _disconnect_signals(self, _result: int = 0) -> None:
        if self._signals_disconnected:
            return
        self._signals_disconnected = True
        for signal, slot in (
            (i18n.language_changed, self.retranslate_ui),
            (qconfig.themeChanged, self._on_theme_changed),
        ):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    def done(self, code: int) -> None:
        self._disconnect_signals()
        super().done(code)

    def closeEvent(self, event) -> None:
        self._disconnect_signals()
        super().closeEvent(event)

    def _on_theme_changed(self, _theme) -> None:
        self._refresh_delta_labels()
        self._refresh_group_label_styles()

    def _build_view(self) -> None:
        self.title = SubtitleLabel("")
        self.viewLayout.addWidget(self.title)

        self.hint = BodyLabel("")
        self.hint.setWordWrap(True)
        self.viewLayout.addWidget(self.hint)

        self.unavailable_scroll = ScrollArea(self)
        self.unavailable_scroll.setWidgetResizable(True)
        self.unavailable_scroll.setFrameShape(ScrollArea.Shape.NoFrame)
        self.unavailable_scroll.setMaximumHeight(140)
        self.unavailable_scroll.viewport().setAutoFillBackground(False)
        self.unavailable_scroll.viewport().setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        unavailable_holder = QWidget()
        unavailable_holder.setAutoFillBackground(False)
        unavailable_holder.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        unavailable_layout = QVBoxLayout(unavailable_holder)
        unavailable_layout.setContentsMargins(0, 2, 4, 2)
        unavailable_layout.setSpacing(0)
        self.unavailable_hint = BodyLabel("")
        self.unavailable_hint.setWordWrap(True)
        self.unavailable_hint.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        unavailable_layout.addWidget(self.unavailable_hint)
        unavailable_layout.addStretch(1)
        self.unavailable_scroll.setWidget(unavailable_holder)
        self.unavailable_scroll.enableTransparentBackground()
        self.viewLayout.addWidget(self.unavailable_scroll)

        scroll = ScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(ScrollArea.Shape.NoFrame)
        scroll.setFixedHeight(min(380, max(96, 16 + len(self._changes) * 84)))
        scroll.viewport().setAutoFillBackground(False)
        scroll.viewport().setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        holder = QWidget()
        holder.setAutoFillBackground(False)
        holder.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.rows_layout = QVBoxLayout(holder)
        self.rows_layout.setContentsMargins(0, 4, 0, 4)
        self.rows_layout.setSpacing(12)

        for idx, change in enumerate(self._changes):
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

            delta_label = CaptionLabel("")
            delta_label.setWordWrap(True)
            self._delta_labels.append(delta_label)
            old_layout.addWidget(delta_label)

            group_label = CaptionLabel("")
            group_label.setWordWrap(True)
            self._group_labels.append(group_label)
            old_layout.addWidget(group_label)

            row.addWidget(old_holder, 1)

            combo = ComboBox()
            combo.setMinimumWidth(380)
            options: list[DrawIndexedMember | None] = [None]
            combo.addItem("")
            for candidate in change.candidates:
                combo.addItem("")
                options.append(candidate.member)
            combo.setCurrentIndex(1 if len(change.candidates) == 1 else 0)
            combo.currentIndexChanged.connect(
                lambda _index, row_idx=idx: self._refresh_delta_label(row_idx)
            )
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

    def _refresh_delta_label(self, row_idx: int) -> None:
        if not (0 <= row_idx < len(self._changes)):
            return
        change = self._changes[row_idx]
        combo = self._combos[row_idx]
        label = self._delta_labels[row_idx]
        idx = combo.currentIndex()
        dark = isDarkTheme()
        if idx > 0 and idx - 1 < len(change.candidates):
            candidate = change.candidates[idx - 1]
            delta_text = format_vertex_delta(change.old_vertex_count, candidate.vertex_count)
            label.setText(_("顶点数变化：{delta}").format(delta=delta_text))
            color = "#FFB946" if dark else "#9D5D00"
            label.setStyleSheet(f"color: {color}; font-weight: 600;")
        else:
            label.setText(
                _("当前选择不迁移：将移除旧成员（原顶点数：{count}）").format(
                    count=change.old_vertex_count
                )
            )
            color = "#FF7A7A" if dark else "#C42B1C"
            label.setStyleSheet(f"color: {color};")

    def _refresh_delta_labels(self) -> None:
        for row_idx in range(len(self._changes)):
            self._refresh_delta_label(row_idx)

    def _refresh_group_label_styles(self) -> None:
        color = "#6CC4FF" if isDarkTheme() else "#0067C0"
        for label in self._group_labels:
            label.setStyleSheet(f"color: {color};")

    def retranslate_ui(self) -> None:
        self.title.setText(_("确认部位迁移"))
        self.hint.setText(
            _(
                "以下旧部位在同一 section 中找到了同名候选，但顶点数不同。"
                "请为每项选择新部位；选择「不迁移」会将旧成员从分组或常显列表移除。"
            )
        )

        if self._unavailable:
            lines: list[str] = []
            for key in self._unavailable:
                section, label, args = key
                base = _("• [{section}] {label}").format(
                    section=section,
                    label=label or _("（无标签，drawindexed = {args}）").format(args=args),
                )
                names = self._affected_groups.get(key)
                if names:
                    base += _("（受影响：{groups}）").format(groups="、".join(names))
                lines.append(base)
            self.unavailable_hint.setText(
                _(
                    "以下 {n} 个旧成员未找到同一 section 下的同名候选，将自动移除：\n{items}"
                ).format(n=len(self._unavailable), items="\n".join(lines))
            )
            self.unavailable_scroll.setFixedHeight(
                min(140, max(56, 36 + len(self._unavailable) * 22))
            )
            self.unavailable_hint.show()
            self.unavailable_scroll.show()
        else:
            self.unavailable_hint.hide()
            self.unavailable_scroll.hide()

        for old_label, group_label, combo, change in zip(
            self._old_labels, self._group_labels, self._combos, self._changes
        ):
            old_label.setText(
                _("旧部位：{label}").format(label=change.old_member.label)
            )
            names = self._affected_groups.get(member_key(change.old_member))
            if names:
                group_label.setText(
                    _("受影响分组：{groups}").format(groups="、".join(names))
                )
                group_label.show()
            else:
                group_label.hide()

            combo.setItemText(0, _("不迁移（移除旧成员）"))
            for index, candidate in enumerate(change.candidates, start=1):
                delta = format_vertex_delta(change.old_vertex_count, candidate.vertex_count)
                combo.setItemText(
                    index,
                    _("新部位：{label} · 顶点 {delta} · drawindexed = {args}").format(
                        label=candidate.member.label,
                        delta=delta,
                        args=candidate.member.raw_args,
                    ),
                )

        self._refresh_delta_labels()
        self._refresh_group_label_styles()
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
