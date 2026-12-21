"""工程部位增量迁移。

迁移只在同一 section 内进行：
- 注释名字和顶点数相同的成员自动更新到新 raw_args；
- 同名但顶点数变化的成员交给 UI 逐项选择。

递归处理嵌套切换组与统一组模型的生效前提触发源，以及换色组的生效前提触发源：
成员迁移与档位重排在每个挂载点（slot）上独立进行，子组的 parent_stage 与 var 保持不变。

本模块不依赖 Qt，负责生成候选并在成员被移除后重排档位矩阵。
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from app.models import (
    BundleMember,
    DrawIndexedMember,
    FixedGroup,
    Group,
    IniDocument,
    PartBundle,
    SimpleSkipMember,
    StageSlot,
    SwitchMember,
)
from app.models.texture import ColorGroup

_LABEL_SIGNATURE_RE = re.compile(r"^\s*(?P<name>.+?)\s*\((?P<count>\d+)\)\s*$")

MemberKey = tuple[str, str, str]


@dataclass(frozen=True)
class LabelSignature:
    name: str
    vertex_count: int


@dataclass(frozen=True)
class MigrationCandidate:
    member: DrawIndexedMember
    vertex_count: int


@dataclass(frozen=True)
class MigrationChange:
    old_member: DrawIndexedMember
    old_vertex_count: int
    candidates: tuple[MigrationCandidate, ...]


@dataclass
class MigrationPreparation:
    resolved: dict[MemberKey, DrawIndexedMember]
    changes: list[MigrationChange]
    unavailable: set[MemberKey]


@dataclass(frozen=True)
class MigrationResult:
    groups: list[Group]
    fixed_group: FixedGroup
    kept_count: int
    removed_count: int
    part_bundles: list[PartBundle] = field(default_factory=list)
    color_groups: list[ColorGroup] = field(default_factory=list)


def member_key(member: DrawIndexedMember) -> MemberKey:
    return member.section, member.label, member.raw_args


def parse_label_signature(label: str) -> LabelSignature | None:
    """解析标签末尾的 ``名字 (顶点数)``。"""
    match = _LABEL_SIGNATURE_RE.match(label)
    if not match:
        return None
    name = match.group("name").strip()
    if not name:
        return None
    return LabelSignature(name=name, vertex_count=int(match.group("count")))


def _normalized_name(signature: LabelSignature) -> str:
    return signature.name.casefold()


def _document_members(doc: IniDocument) -> dict[str, list[DrawIndexedMember]]:
    return {
        section: [
            DrawIndexedMember(section=call.section, label=call.label, raw_args=call.raw_args)
            for call in calls
        ]
        for section, calls in doc.sections.items()
    }


def _referenced_members(
    groups: list[Group],
    fixed_group: FixedGroup,
    part_bundles: Sequence[PartBundle] | None = None,
    color_groups: Sequence[ColorGroup] | None = None,
) -> dict[MemberKey, DrawIndexedMember]:
    referenced: dict[MemberKey, DrawIndexedMember] = {}
    for group in groups:
        _collect_referenced(group, referenced)
    for member in fixed_group.members:
        if isinstance(member, DrawIndexedMember):
            referenced.setdefault(member_key(member), member)
    for bundle in part_bundles or ():
        for member in bundle.members:
            referenced.setdefault(member_key(member), member)
    for cg in color_groups or ():
        for member in cg.condition_triggers:
            if isinstance(member, DrawIndexedMember):
                referenced.setdefault(member_key(member), member)
    return referenced


def _collect_referenced(
    group: Group, referenced: dict[MemberKey, DrawIndexedMember]
) -> None:
    for slot in group.slots:
        for member in slot.members:
            if isinstance(member, DrawIndexedMember):
                referenced.setdefault(member_key(member), member)
    for member in group.condition_triggers:
        if isinstance(member, DrawIndexedMember):
            referenced.setdefault(member_key(member), member)
    for child in group.children:
        _collect_referenced(child, referenced)


def prepare_migration(
    doc: IniDocument,
    groups: list[Group],
    fixed_group: FixedGroup,
    part_bundles: Sequence[PartBundle] | None = None,
    color_groups: Sequence[ColorGroup] | None = None,
) -> MigrationPreparation:
    """分析迁移：同 section、同名同顶点数自动命中，顶点数变化交给 UI。"""
    section_members = _document_members(doc)
    referenced = _referenced_members(groups, fixed_group, part_bundles, color_groups)
    resolved: dict[MemberKey, DrawIndexedMember] = {}
    changes: list[MigrationChange] = []
    unavailable: set[MemberKey] = set()

    # 先恢复完整三元组，确保精确命中优先占用目标成员。
    for key, old_member in referenced.items():
        exact = [
            member
            for member in section_members.get(old_member.section, [])
            if member_key(member) == key
        ]
        if exact:
            resolved[key] = exact[0]

    used_targets = {member_key(member) for member in resolved.values()}
    for key, old_member in referenced.items():
        if key in resolved:
            continue

        old_signature = parse_label_signature(old_member.label)
        if old_signature is None:
            unavailable.add(key)
            continue

        same_name: list[MigrationCandidate] = []
        for member in section_members.get(old_member.section, []):
            if member_key(member) in used_targets:
                continue
            signature = parse_label_signature(member.label)
            if signature is None:
                continue
            if _normalized_name(signature) == _normalized_name(old_signature):
                same_name.append(
                    MigrationCandidate(member=member, vertex_count=signature.vertex_count)
                )

        same_count = [
            candidate
            for candidate in same_name
            if candidate.vertex_count == old_signature.vertex_count
        ]
        if len(same_count) == 1:
            resolved[key] = same_count[0].member
            used_targets.add(member_key(same_count[0].member))
            continue
        if len(same_count) > 1:
            unavailable.add(key)
            continue
        if same_name:
            changes.append(
                MigrationChange(
                    old_member=old_member,
                    old_vertex_count=old_signature.vertex_count,
                    candidates=tuple(same_name),
                )
            )
            continue
        unavailable.add(key)

    # 前面的自动命中可能占用了早先收集的人工候选，再过滤一次。
    filtered_changes: list[MigrationChange] = []
    for change in changes:
        candidates = tuple(
            candidate
            for candidate in change.candidates
            if member_key(candidate.member) not in used_targets
        )
        if candidates:
            filtered_changes.append(
                MigrationChange(
                    old_member=change.old_member,
                    old_vertex_count=change.old_vertex_count,
                    candidates=candidates,
                )
            )
        else:
            unavailable.add(member_key(change.old_member))

    return MigrationPreparation(
        resolved=resolved,
        changes=filtered_changes,
        unavailable=unavailable,
    )


def _migrate_member(
    old_member: SwitchMember,
    resolved: dict[MemberKey, DrawIndexedMember],
    surviving_bundle_ids: set[str] | None,
) -> SwitchMember | None:
    if isinstance(old_member, SimpleSkipMember):
        return old_member
    if isinstance(old_member, BundleMember):
        if surviving_bundle_ids is None or old_member.bundle_id in surviving_bundle_ids:
            return BundleMember(bundle_id=old_member.bundle_id)
        return None
    return resolved.get(member_key(old_member))


def _migrate_group(
    group: Group,
    resolved: dict[MemberKey, DrawIndexedMember],
    surviving_bundle_ids: set[str] | None = None,
) -> tuple[Group, int, int]:
    """迁移一个组（递归 children 及 condition_triggers），返回 (新组, kept_count, removed_count)。"""
    kept_count = 0
    removed_count = 0

    migrated_slots: list[StageSlot] = []
    for slot in group.slots:
        migrated_members: list[SwitchMember] = []
        old_to_new: dict[int, int] = {}
        for old_index, old_member in enumerate(slot.members):
            migrated = _migrate_member(old_member, resolved, surviving_bundle_ids)
            if migrated is None:
                removed_count += 1
                continue
            old_to_new[old_index] = len(migrated_members)
            migrated_members.append(migrated)
            kept_count += 1

        migrated_stages = [
            [old_to_new[index] for index in stage if index in old_to_new]
            for stage in slot.stages
        ]
        migrated_slot = StageSlot(
            parent_slot=slot.parent_slot,
            parent_stage=slot.parent_stage,
            var=slot.var,
            members=migrated_members,
            stages=migrated_stages,
            stage_names=list(slot.stage_names),
        )
        if migrated_slot.stage_names:
            migrated_slot.sync_stage_names()
        migrated_slots.append(migrated_slot)

    migrated_triggers: list[SwitchMember] = []
    for trig in group.condition_triggers:
        mapped = _migrate_member(trig, resolved, surviving_bundle_ids)
        if mapped is not None:
            migrated_triggers.append(mapped)
        else:
            removed_count += 1

    migrated_children: list[Group] = []
    for child in group.children:
        migrated_child, child_kept, child_removed = _migrate_group(
            child, resolved, surviving_bundle_ids
        )
        migrated_children.append(migrated_child)
        kept_count += child_kept
        removed_count += child_removed

    return (
        Group(
            name=group.name,
            key=group.key,
            back=group.back,
            slots=migrated_slots,
            children=migrated_children,
            enable_switch=group.enable_switch,
            enable_condition=group.enable_condition,
            condition_mode=group.condition_mode,
            condition_triggers=migrated_triggers,
            is_default_fixed=group.is_default_fixed,
        ),
        kept_count,
        removed_count,
    )


def apply_migration(
    groups: list[Group],
    fixed_group: FixedGroup,
    resolved: dict[MemberKey, DrawIndexedMember],
    part_bundles: Sequence[PartBundle] | None = None,
    color_groups: Sequence[ColorGroup] | None = None,
) -> MigrationResult:
    """应用迁移映射；未映射成员会被移除，并重排每个档位的成员索引。"""
    kept_count = 0
    removed_count = 0

    migrated_bundles: list[PartBundle] = []
    surviving_bundle_ids: set[str] | None = None
    if part_bundles is not None:
        surviving_bundle_ids = set()
        for bundle in part_bundles:
            new_bundle_members: list[DrawIndexedMember] = []
            for raw in bundle.members:
                mapped = resolved.get(member_key(raw))
                if mapped is not None:
                    new_bundle_members.append(mapped)
                    kept_count += 1
                else:
                    removed_count += 1
            if new_bundle_members:
                migrated_bundles.append(
                    PartBundle(id=bundle.id, name=bundle.name, members=new_bundle_members)
                )
                surviving_bundle_ids.add(bundle.id)

    migrated_groups: list[Group] = []
    for group in groups:
        migrated_group, group_kept, group_removed = _migrate_group(
            group, resolved, surviving_bundle_ids
        )
        migrated_groups.append(migrated_group)
        kept_count += group_kept
        removed_count += group_removed

    migrated_fixed_group_members: list[SwitchMember] = []
    for old_member in fixed_group.members:
        migrated = _migrate_member(old_member, resolved, surviving_bundle_ids)
        if migrated is None:
            removed_count += 1
            continue
        migrated_fixed_group_members.append(migrated)
        kept_count += 1

    migrated_color_groups: list[ColorGroup] = []
    for cg in color_groups or ():
        new_triggers: list[SwitchMember] = []
        changed = False
        for trig in cg.condition_triggers:
            mapped = _migrate_member(trig, resolved, surviving_bundle_ids)
            if mapped is not None:
                if mapped != trig:
                    changed = True
                new_triggers.append(mapped)
            else:
                changed = True
                removed_count += 1
        if not changed:
            migrated_color_groups.append(cg)
        else:
            migrated_color_groups.append(
                ColorGroup(
                    name=cg.name,
                    key=cg.key,
                    var=cg.var,
                    back=cg.back,
                    slots=list(cg.slots),
                    stages=[dict(s) for s in cg.stages],
                    enable_condition=cg.enable_condition,
                    condition_mode=cg.condition_mode,
                    condition_triggers=new_triggers,
                )
            )

    return MigrationResult(
        groups=migrated_groups,
        fixed_group=FixedGroup(members=migrated_fixed_group_members),
        kept_count=kept_count,
        removed_count=removed_count,
        part_bundles=migrated_bundles,
        color_groups=migrated_color_groups,
    )