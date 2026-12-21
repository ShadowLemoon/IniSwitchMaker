"""预览片段与生效组合摘要生成器。

提供两类预览：
1. INI 片段预览（`render_group_snippet` / `render_slot_at_path` / `render_color_group_snippet`），
   与 `ini_writer.py` 保持相同语义（统一组模型 2×2 组合、生效前提、Key Section 名、路径条件）。
2. 生效组合摘要（`render_effective_summary` / `render_color_group_summary`），
   以自然语言逐档展示“常驻 / 本档 / 交由子组 / 跳过”或换色资源的实际生效结果。
"""
from __future__ import annotations

from typing import Sequence

from app.core.condition_solver import (
    ConditionResult,
    solve_condition_spec,
    solve_group_condition,
    wrap_for_and,
)
from app.core.ini_writer import (
    _safe_var_name,
    slot_key_section_name,
    slot_path_conditions,
)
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
    bundles_map,
    expand_member,
    member_identity,
)
from app.models.texture import ColorGroup, TextureResource

_CONDITION_MODE_LABELS: dict[str, str] = {
    "any": "任一显示（OR）",
    "all": "全部显示（AND）",
    "none": "全不显示（NOR）",
}


def _join_and(*parts: str) -> str:
    cleaned = [wrap_for_and(p) for p in parts if p and p.strip()]
    return " && ".join(cleaned)


def _solve_effective_group_cond(
    group: Group,
    root_groups: Sequence[Group] | None,
    part_bundles: Sequence[PartBundle] | None,
) -> ConditionResult:
    if not group.enable_condition:
        return ConditionResult("", "", True, False)
    roots = list(root_groups) if root_groups is not None else [group]
    return solve_group_condition(group, roots, part_bundles)


def render_group_snippet(
    group: Group,
    group_index: int = 0,
    part_bundles: Sequence[PartBundle] | None = None,
    root_groups: Sequence[Group] | None = None,
) -> str:
    """渲染顶层组的预览片段（支持启用切换与无切换单列两种模式）。"""
    del group_index
    if not group.slots:
        return "; 请先为分组添加挂载点"
    root_slot = group.slots[0]
    if not group.enable_switch:
        return _render_non_switch_snippet(group, root_slot, root_groups, part_bundles)
    if not root_slot.var or not root_slot.var.startswith("$"):
        return "; 请先设置变量名（必须以 $ 开头）"
    if not group.key:
        return "; 请先设置按键"
    if not root_slot.members:
        return "; 请先添加成员"
    if not root_slot.stages:
        return "; 请先添加至少一个档位"

    out: list[str] = []
    _render_slot_snippet(
        group, root_slot, "", out, bundles_map(part_bundles), root_groups, part_bundles
    )
    return "\n".join(out)


def render_slot_at_path(
    group: Group,
    slot: StageSlot,
    path_cond: str,
    part_bundles: Sequence[PartBundle] | None = None,
    root_groups: Sequence[Group] | None = None,
) -> str:
    """渲染树中任意挂载点（含子组）的预览片段。"""
    if not group.enable_switch:
        return _render_non_switch_snippet(group, slot, root_groups, part_bundles)
    if not slot.var or not slot.var.startswith("$"):
        return "; 请先设置变量名（必须以 $ 开头）"
    if not group.key:
        return "; 请先设置按键"
    if not slot.members:
        return "; 请先添加成员"
    if not slot.stages:
        return "; 请先添加至少一个档位"
    out: list[str] = []
    _render_slot_snippet(
        group, slot, path_cond, out, bundles_map(part_bundles), root_groups, part_bundles
    )
    return "\n".join(out)


def _render_non_switch_snippet(
    group: Group,
    slot: StageSlot,
    root_groups: Sequence[Group] | None,
    part_bundles: Sequence[PartBundle] | None,
) -> str:
    """渲染无按键切换组（常显组、固定组、纯条件联动组）的 INI 片段预览。"""
    if not slot.members:
        return "; 请先添加成员"

    bundles_list = list(part_bundles) if part_bundles else []
    bundles_by_id = bundles_map(bundles_list)
    solved = _solve_effective_group_cond(group, root_groups, bundles_list)

    lines: list[str] = []
    if group.enable_condition:
        if solved.has_cycle:
            lines.append("; ⚠ 生效前提存在循环依赖，无法生成有效条件")
        if solved.missing_triggers:
            names = "、".join(_member_display(m, bundles_by_id) for m in solved.missing_triggers)
            lines.append(f"; ⚠ 存在失效依赖：{names}")
        if not group.condition_triggers:
            lines.append("; 请先选择至少一个前提触发源")
        elif solved.always_false and not solved.has_cycle:
            lines.append("; 当前前提条件恒为假：已勾选普通部件不会输出")

    checked = set(slot.stages[0]) if slot.stages else set()
    sections: dict[str, list[DrawIndexedMember]] = {}
    checked_skips: list[SimpleSkipMember] = []
    unchecked_skips: list[SimpleSkipMember] = []
    unchecked_draws: list[DrawIndexedMember] = []

    for idx, member in enumerate(slot.members):
        is_checked = idx in checked
        for raw in expand_member(member, bundles_by_id):
            if isinstance(raw, SimpleSkipMember):
                if is_checked:
                    checked_skips.append(raw)
                else:
                    unchecked_skips.append(raw)
            else:
                if is_checked:
                    sections.setdefault(raw.section, []).append(raw)
                else:
                    unchecked_draws.append(raw)

    for sec, draws in sections.items():
        if solved.always_false:
            continue
        lines.append(f"; --- 在 [{sec}] 内的对应位置插入 ---")
        if not group.is_default_fixed:
            lines.append(f"; --- 切换组 {group.name} ---")
        if solved.always_true:
            for d in draws:
                lines.append(f"; {d.label}")
                lines.append(f"drawindexed = {d.raw_args}")
        elif solved.show_condition:
            lines.append(f"if {solved.show_condition}")
            for d in draws:
                lines.append(f"    ; {d.label}")
                lines.append(f"    drawindexed = {d.raw_args}")
            lines.append("endif")
        lines.append("")

    for sk in unchecked_skips:
        lines.append(f"[{sk.section}]")
        lines.append(f"hash = {sk.hash}")
        lines.append("handling = skip")
        lines.append("")

    for sk in checked_skips:
        if solved.always_true:
            continue
        lines.append(f"[{sk.section}]")
        lines.append(f"hash = {sk.hash}")
        if solved.always_false:
            lines.append("handling = skip")
        elif solved.hide_condition:
            lines.append(f"if {solved.hide_condition}")
            lines.append("    handling = skip")
            lines.append("endif")
        lines.append("")

    if unchecked_draws and not lines:
        lines.append("; 当前所有普通部件均未勾选（已隐藏）")

    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines) if lines else "; 所有已勾选成员均保持始终显示（无需额外条件块）"


def _slot_index_in(group: Group, slot: StageSlot) -> int:
    for idx, s in enumerate(group.slots):
        if s is slot:
            return idx
    return 0


def _mounted_taken_by_stage(
    group: Group,
    slot_index: int,
) -> dict[int, set[tuple[str, ...]]]:
    taken_by_stage: dict[int, set[tuple[str, ...]]] = {}
    for child in group.children:
        for child_slot in child.slots:
            if child_slot.parent_slot != slot_index:
                continue
            taken = {
                member_identity(child_slot.members[member_index])
                for stage in child_slot.stages
                for member_index in stage
                if 0 <= member_index < len(child_slot.members)
            }
            taken_by_stage.setdefault(child_slot.parent_stage, set()).update(taken)
    return taken_by_stage


def _render_slot_snippet(
    group: Group,
    slot: StageSlot,
    path_cond: str,
    out: list[str],
    bundles_by_id: dict[str, PartBundle] | None = None,
    root_groups: Sequence[Group] | None = None,
    part_bundles: Sequence[PartBundle] | None = None,
) -> None:
    """渲染一个启用按键切换的挂载点预览片段（递归子组）。"""
    slot_index = _slot_index_in(group, slot)
    solved = _solve_effective_group_cond(group, root_groups, part_bundles)

    if group.enable_condition:
        if solved.has_cycle:
            out.append("; ⚠ 生效前提存在循环依赖")
        if solved.missing_triggers:
            names = "、".join(_member_display(m, bundles_by_id) for m in solved.missing_triggers)
            out.append(f"; ⚠ 存在失效依赖：{names}")
        if solved.always_false:
            out.append("; 当前生效前提恒为假：按键与部件均不生效")
            return

    precond = solved.show_condition if not solved.always_true else ""
    cycle_values = ",".join(str(i) for i in range(len(slot.stages)))
    out.append(f"[{slot_key_section_name(slot)}]")
    out.append(f"condition = {_join_and('$active == 1', path_cond, precond)}")
    out.append(f"key = {group.key}")
    if group.back.strip():
        out.append(f"back = {group.back.strip()}")
    out.append("type = cycle")
    out.append(f"{slot.var} = {cycle_values}")
    out.append("")

    def slot_cond(stage_idx: int) -> str:
        return _join_and(precond, path_cond, f"{slot.var} == {stage_idx}")

    taken_by_stage = _mounted_taken_by_stage(group, slot_index)

    sections: dict[str, list[tuple[int, DrawIndexedMember | SimpleSkipMember]]] = {}
    for i, m in enumerate(slot.members):
        for raw in expand_member(m, bundles_by_id):
            sections.setdefault(raw.section, []).append((i, raw))

    for sec, entries in sections.items():
        first_member = entries[0][1]
        if isinstance(first_member, SimpleSkipMember):
            member_indices = [idx for idx, _raw in entries]
            skipped_stages = [
                stage_idx
                for stage_idx, stage in enumerate(slot.stages)
                if not any(slot.members[mi] is first_member and mi in stage for mi in member_indices)
            ]
            if solved.always_true:
                if not skipped_stages:
                    continue
                out.append(f"[{first_member.section}]")
                out.append(f"hash = {first_member.hash}")
                for branch_idx, stage_idx in enumerate(skipped_stages):
                    keyword = "if" if branch_idx == 0 else "elif"
                    out.append(f"{keyword} {slot_cond(stage_idx)}")
                    out.append("    handling = skip")
                out.append("endif")
                out.append("")
                continue
            if len(skipped_stages) == len(slot.stages):
                out.append(f"[{first_member.section}]")
                out.append(f"hash = {first_member.hash}")
                out.append("handling = skip")
                out.append("")
                continue
            branches: list[str] = []
            if solved.hide_condition:
                branches.append(solved.hide_condition)
            for stage_idx in skipped_stages:
                branches.append(slot_cond(stage_idx))
            if branches:
                out.append(f"[{first_member.section}]")
                out.append(f"hash = {first_member.hash}")
                for branch_idx, cond in enumerate(branches):
                    keyword = "if" if branch_idx == 0 else "elif"
                    out.append(f"{keyword} {cond}")
                    out.append("    handling = skip")
                out.append("endif")
                out.append("")
            continue

        has_block = False
        for stage_idx, stage in enumerate(slot.stages):
            taken = taken_by_stage.get(stage_idx, set())
            stage_set = set(stage)
            direct_members: list[DrawIndexedMember] = []
            seen_keys: set[tuple[str, str]] = set()
            for mi, raw in entries:
                if mi not in stage_set or not isinstance(raw, DrawIndexedMember):
                    continue
                if member_identity(slot.members[mi]) in taken or member_identity(raw) in taken:
                    continue
                key = (raw.label, raw.raw_args)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                direct_members.append(raw)
            if not direct_members:
                continue
            if not has_block:
                out.append(f"; --- 在 [{sec}] 内的对应位置插入 ---")
                has_block = True
            out.append(f"if {slot_cond(stage_idx)}")
            for member in direct_members:
                out.append(f"    ; {member.label}")
                out.append(f"    drawindexed = {member.raw_args}")
            out.append("endif")
        if has_block:
            out.append("")

    for child in group.children:
        for child_slot in child.slots:
            if child_slot.parent_slot != slot_index:
                continue
            out.append(f"; --- 子组 {child.name} ---")
            _render_slot_snippet(
                child,
                child_slot,
                slot_cond(child_slot.parent_stage),
                out,
                bundles_by_id,
                root_groups,
                part_bundles,
            )


def _stage_title(slot: StageSlot, stage_idx: int) -> str:
    names = getattr(slot, "stage_names", None) or []
    if 0 <= stage_idx < len(names):
        custom = str(names[stage_idx]).strip()
        if custom:
            return f"档 {stage_idx} ({custom})"
    return f"档 {stage_idx}"


def _member_display(
    member: SwitchMember,
    bundles_by_id: dict[str, PartBundle] | None = None,
) -> str:
    if isinstance(member, SimpleSkipMember):
        return f"{member.name} [简单跳过]"
    if isinstance(member, BundleMember):
        bundle = (bundles_by_id or {}).get(member.bundle_id)
        if bundle is not None:
            return f"{bundle.name} [打包·{len(bundle.members)}件]"
        return f"未知打包件 ({member.bundle_id})"
    return member.label or f"drawindexed({member.raw_args})"


def _find_group_ancestry(
    root_groups: Sequence[Group],
    target: Group,
    target_slot_idx: int,
) -> list[tuple[Group, int]]:
    def find_path(node: Group) -> list[Group] | None:
        if node is target:
            return [node]
        for child in node.children:
            sub = find_path(child)
            if sub is not None:
                return [node, *sub]
        return None

    group_path: list[Group] | None = None
    for root in root_groups:
        group_path = find_path(root)
        if group_path is not None:
            break
    if not group_path or len(group_path) < 2:
        return []

    chain_rev: list[tuple[Group, int]] = []
    cur_slot_idx = target_slot_idx
    for idx in range(len(group_path) - 1, 0, -1):
        child = group_path[idx]
        parent = group_path[idx - 1]
        if not (0 <= cur_slot_idx < len(child.slots)):
            break
        p_slot_idx = child.slots[cur_slot_idx].parent_slot
        if p_slot_idx is None or not (0 <= p_slot_idx < len(parent.slots)):
            break
        chain_rev.append((parent, p_slot_idx))
        cur_slot_idx = p_slot_idx
    chain_rev.reverse()
    return chain_rev


def _ancestor_passthrough_members(
    ancestry: list[tuple[Group, int]],
    target: Group,
    target_slot_idx: int,
) -> list[SwitchMember]:
    if not ancestry or not (0 <= target_slot_idx < len(target.slots)):
        return []

    passthrough: list[SwitchMember] = []
    seen_ids: set[tuple[str, ...]] = set()
    chain_with_target = [*ancestry, (target, target_slot_idx)]

    for idx in range(len(ancestry)):
        anc_group, anc_slot_idx = ancestry[idx]
        next_group, next_slot_idx = chain_with_target[idx + 1]
        anc_slot = anc_group.slots[anc_slot_idx]
        parent_stage = next_group.slots[next_slot_idx].parent_stage
        if parent_stage is None or not (0 <= parent_stage < len(anc_slot.stages)):
            continue
        taken = _mounted_taken_by_stage(anc_group, anc_slot_idx).get(parent_stage, set())
        for mi in anc_slot.stages[parent_stage]:
            if not (0 <= mi < len(anc_slot.members)):
                continue
            member = anc_slot.members[mi]
            ident = member_identity(member)
            if ident in taken or ident in seen_ids:
                continue
            seen_ids.add(ident)
            passthrough.append(member)
    return passthrough


def render_effective_summary(
    doc: IniDocument | None,
    group: Group,
    slot_idx: int = 0,
    fixed_group: FixedGroup | None = None,
    root_groups: list[Group] | None = None,
    part_bundles: Sequence[PartBundle] | None = None,
) -> str:
    """以自然语言生成当前组的逐档/单列生效组合摘要。"""
    del doc
    if not group.slots or not (0 <= slot_idx < len(group.slots)):
        return "; 请先为分组添加挂载点"

    bundles_by_id = bundles_map(part_bundles)
    slot = group.slots[slot_idx]
    roots = list(root_groups) if root_groups is not None else [group]
    solved = _solve_effective_group_cond(group, roots, part_bundles)

    if not group.enable_switch:
        lines: list[str] = []
        if group.is_default_fixed:
            lines.append(f"内置默认常显组：{group.name}（固定显示 / 始终跳过）")
        elif group.enable_condition:
            mode_text = _CONDITION_MODE_LABELS.get(group.condition_mode, group.condition_mode)
            lines.append(f"条件联动组：{group.name}（无按键 · 前提模式：{mode_text}）")
        else:
            lines.append(f"固定组：{group.name}（无按键 · 无前提）")

        if group.enable_condition:
            if solved.has_cycle:
                lines.append("⚠ 生效前提存在循环依赖")
            if solved.missing_triggers:
                missing_names = "、".join(_member_display(m, bundles_by_id) for m in solved.missing_triggers)
                lines.append(f"⚠ 失效依赖：{missing_names}")
            if solved.always_true:
                lines.append("生效前提：恒成立")
            elif solved.always_false:
                lines.append("生效前提：恒不成立")
            else:
                lines.append(f"生效前提：{solved.show_condition}")
            if group.condition_triggers:
                trig_names = [_member_display(t, bundles_by_id) for t in group.condition_triggers]
                lines.append("监听目标：" + "、".join(trig_names))

        checked = set(slot.stages[0]) if slot.stages else set()
        shown = [_member_display(m, bundles_by_id) for i, m in enumerate(slot.members) if i in checked]
        hidden_draws = [
            _member_display(m, bundles_by_id)
            for i, m in enumerate(slot.members)
            if i not in checked and not isinstance(m, SimpleSkipMember)
        ]
        skipped = [
            m.name
            for i, m in enumerate(slot.members)
            if i not in checked and isinstance(m, SimpleSkipMember)
        ]
        lines.append("")
        if shown:
            lines.append("【显示】" + "、".join(shown))
        if hidden_draws:
            lines.append("【隐藏（不输出）】" + "、".join(hidden_draws))
        if skipped:
            lines.append("【始终跳过（handling = skip）】" + "、".join(skipped))
        if not slot.members:
            lines.append("（尚未添加成员）")
        return "\n".join(lines)

    path_cond = slot_path_conditions(roots).get((id(group), slot_idx), "")
    precond = solved.show_condition if group.enable_condition and not solved.always_true else ""
    full_cond = _join_and("$active == 1", path_cond, precond)

    ancestry = _find_group_ancestry(roots, group, slot_idx)
    passthrough = _ancestor_passthrough_members(ancestry, group, slot_idx)

    lines = []
    if ancestry:
        crumbs: list[str] = []
        chain_with_target = [*ancestry, (group, slot_idx)]
        for idx in range(len(ancestry)):
            anc_group, anc_slot_idx = ancestry[idx]
            next_group, next_slot_idx = chain_with_target[idx + 1]
            p_stage = next_group.slots[next_slot_idx].parent_stage
            stage_desc = (
                _stage_title(anc_group.slots[anc_slot_idx], p_stage)
                if p_stage is not None
                else "未知档"
            )
            crumbs.append(f"{anc_group.name} › {stage_desc}")
        crumbs.append(group.name)
        lines.append("路径：" + " › ".join(crumbs))
    else:
        lines.append(f"切换组：{group.name}")

    key_part = group.key.strip() or "未设置"
    if group.back.strip():
        key_part = f"{key_part} / 反向：{group.back.strip()}"
    var_part = slot.var.strip() or "未设置"
    lines.append(f"按键：{key_part}    变量：{var_part}")
    if group.enable_condition:
        mode_text = _CONDITION_MODE_LABELS.get(group.condition_mode, group.condition_mode)
        lines.append(f"生效前提（{mode_text}）：{solved.show_condition or ('恒成立' if solved.always_true else '恒不成立')}")
    lines.append(f"生效条件：{full_cond}")

    if ancestry:
        parent_group, parent_slot_idx = ancestry[-1]
        siblings: list[str] = []
        for sib in parent_group.children:
            if sib is group:
                continue
            for sib_slot in sib.slots:
                if (
                    sib_slot.parent_slot == parent_slot_idx
                    and sib_slot.parent_stage == slot.parent_stage
                ):
                    sib_key = sib.key.strip() or "未设按键"
                    siblings.append(
                        f"{sib.name}（按键 {sib_key} · {sib_slot.var or '未设变量'} · {len(sib_slot.stages)} 档）"
                    )
        if siblings:
            lines.append("同级并列子组：" + "、".join(siblings))

    if fixed_group and fixed_group.members:
        fixed_names = [_member_display(m, bundles_by_id) for m in fixed_group.members]
        preview_fixed = "、".join(fixed_names[:5])
        if len(fixed_names) > 5:
            preview_fixed += f" 等共 {len(fixed_names)} 项"
        lines.append(f"全局常显：{preview_fixed}")

    if not slot.stages:
        lines.extend(["", "; 尚未添加档位"])
        return "\n".join(lines)

    taken_by_stage = _mounted_taken_by_stage(group, slot_idx)
    passthrough_names = [_member_display(m, bundles_by_id) for m in passthrough]

    lines.append("")
    for stage_idx, stage in enumerate(slot.stages):
        stage_label = _stage_title(slot, stage_idx)
        cond_expr = f"{slot.var} == {stage_idx}" if slot.var else f"档 {stage_idx}"
        lines.append(f"【{stage_label}】({cond_expr})")

        taken_ids = taken_by_stage.get(stage_idx, set())
        direct_parts: list[str] = []
        for mi in stage:
            if not (0 <= mi < len(slot.members)):
                continue
            member = slot.members[mi]
            if isinstance(member, (DrawIndexedMember, BundleMember)) and member_identity(member) in taken_ids:
                continue
            direct_parts.append(_member_display(member, bundles_by_id))

        stage_children: list[tuple[str, list[str]]] = []
        for child in group.children:
            for child_slot in child.slots:
                if (
                    child_slot.parent_slot == slot_idx
                    and child_slot.parent_stage == stage_idx
                ):
                    child_taken_names: list[str] = []
                    seen_child: set[tuple[str, ...]] = set()
                    for c_stage in child_slot.stages:
                        for cmi in c_stage:
                            if 0 <= cmi < len(child_slot.members):
                                cm = child_slot.members[cmi]
                                cid = member_identity(cm)
                                if cid not in seen_child:
                                    seen_child.add(cid)
                                    child_taken_names.append(_member_display(cm, bundles_by_id))
                    stage_children.append((child.name, child_taken_names))

        skipped_skips = [
            member.name
            for mi, member in enumerate(slot.members)
            if isinstance(member, SimpleSkipMember) and mi not in stage
        ]

        if passthrough_names:
            lines.append("  常驻（继承自上级）：" + "、".join(passthrough_names))

        if stage_children:
            if direct_parts:
                lines.append("  常驻（本档直出）：" + "、".join(direct_parts))
            for child_name, child_parts in stage_children:
                if child_parts:
                    lines.append(f"  交由子组「{child_name}」：" + "、".join(child_parts))
                else:
                    lines.append(f"  交由子组「{child_name}」：（尚未勾选部件）")
        else:
            if direct_parts:
                lines.append("  本档：" + "、".join(direct_parts))
            elif not skipped_skips:
                lines.append("  本档：（空档）")

        if skipped_skips:
            lines.append("  跳过（handling = skip）：" + "、".join(skipped_skips))

    return "\n".join(lines)


def _color_activation_display(doc: IniDocument | None, color_group: ColorGroup) -> tuple[str, str]:
    if not color_group.slots or len(color_group.stages) < 2:
        return "", ""
    if doc is None:
        return "$active == 1", ""
    from app.core.textures import activation_condition

    try:
        return activation_condition(doc.raw_lines), ""
    except ValueError as exc:
        return "", str(exc)


def _solve_color_condition(
    color_group: ColorGroup,
    root_groups: Sequence[Group] | None,
    part_bundles: Sequence[PartBundle] | None,
) -> ConditionResult | None:
    if not getattr(color_group, "enable_condition", False):
        return None
    return solve_condition_spec(
        color_group.condition_mode,
        color_group.condition_triggers,
        root_groups or (),
        part_bundles,
    )


def render_color_group_snippet(
    doc: IniDocument | None,
    color_group: ColorGroup,
    registered_resources: Sequence[TextureResource] | None = None,
    root_groups: Sequence[Group] | None = None,
    part_bundles: Sequence[PartBundle] | None = None,
) -> str:
    """渲染换色组的 INI 片段预览（含可选生效前提、[Key*] 头部与各贴图槽切换逻辑）。"""
    del registered_resources
    if not color_group.slots:
        return "; 尚未加入贴图槽"

    from app.core.textures import render_slot_texture

    slots_by_id = {s.id: s for s in doc.texture_slots} if doc else {}
    lines: list[str] = []
    solved = _solve_color_condition(color_group, root_groups, part_bundles)

    if solved is not None:
        bundles_by_id = bundles_map(part_bundles)
        if solved.missing_triggers:
            names = "、".join(_member_display(m, bundles_by_id) for m in solved.missing_triggers)
            lines.append(f"; ⚠ 存在失效依赖：{names}")
        if solved.always_false:
            lines.append("; 当前生效前提恒为假：换色按键与贴图替换均不生效")

    if (
        len(color_group.stages) >= 2
        and color_group.var.startswith("$")
        and color_group.key.strip()
        and (solved is None or not solved.always_false)
    ):
        cond, cond_err = _color_activation_display(doc, color_group)
        if cond_err:
            lines.append(f"; 激活条件异常：{cond_err}")
        precond = solved.show_condition if solved is not None and not solved.always_true else ""
        full_cond = _join_and(cond or "$active == 1", precond)
        lines.append(f"[Key{_safe_var_name(color_group.var.lstrip('$'))}]")
        lines.append(f"condition = {full_cond}")
        lines.append(f"key = {color_group.key}")
        if color_group.back.strip():
            lines.append(f"back = {color_group.back.strip()}")
        lines.append("type = cycle")
        lines.append(
            f"{color_group.var} = " + ",".join(str(i) for i in range(len(color_group.stages)))
        )
        lines.append("")

    for identity in color_group.slots:
        slot = slots_by_id.get(identity)
        if slot is None:
            raise ValueError(f"源贴图槽已消失：{identity}")
        if slot.kind == "hash" and slot.sources:
            lines.append(f"[{slot.sources[0].section}]")
            lines.append(f"hash = {identity.split(':', 1)[1]}")
        else:
            lines.append(f"; {slot.name}")
        lines.extend(render_slot_texture(slot, color_group, condition_result=solved))
        lines.append("")

    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def render_color_group_summary(
    doc: IniDocument | None,
    color_group: ColorGroup,
    registered_resources: Sequence[TextureResource] | None = None,
    root_groups: Sequence[Group] | None = None,
    part_bundles: Sequence[PartBundle] | None = None,
) -> str:
    """以自然语言生成换色组的逐档生效资源摘要（含可选生效前提）。"""
    lines: list[str] = [f"换色组：{color_group.name}"]
    key_part = color_group.key.strip() or "未设置"
    if color_group.back.strip():
        key_part = f"{key_part} / 反向：{color_group.back.strip()}"
    var_part = color_group.var.strip() or "未设置"
    lines.append(f"按键：{key_part}    变量：{var_part}")

    solved = _solve_color_condition(color_group, root_groups, part_bundles)
    if solved is not None:
        mode_text = _CONDITION_MODE_LABELS.get(color_group.condition_mode, color_group.condition_mode)
        cond_text = solved.show_condition or ("恒成立" if solved.always_true else "恒不成立")
        lines.append(f"生效前提（{mode_text}）：{cond_text}")

    if len(color_group.stages) < 2:
        lines.append("生效条件：单档默认（仅覆写默认贴图，不生成按键切换）")
    else:
        cond, cond_err = _color_activation_display(doc, color_group)
        if cond_err:
            lines.append(f"生效条件：异常（{cond_err}）")
        else:
            precond = solved.show_condition if solved is not None and not solved.always_true else ""
            lines.append(f"生效条件：{_join_and(cond, precond)}")

    if not color_group.slots:
        lines.extend(["", "; 尚未加入贴图槽"])
        return "\n".join(lines)

    slots_by_id = {s.id: s for s in doc.texture_slots} if doc else {}
    res_map: dict[str, TextureResource] = {}
    if doc:
        for r in doc.texture_resources:
            res_map[r.name.casefold()] = r
    for r in registered_resources or ():
        res_map[r.name.casefold()] = r

    lines.append("")
    default_stage = color_group.stages[0] if color_group.stages else {}
    for stage_idx, stage in enumerate(color_group.stages):
        suffix = "（默认）" if stage_idx == 0 else ""
        cond_expr = (
            f" ({color_group.var} == {stage_idx})"
            if len(color_group.stages) > 1 and color_group.var
            else ""
        )
        lines.append(f"【档 {stage_idx}{suffix}】{cond_expr}")
        for slot_id in color_group.slots:
            slot = slots_by_id.get(slot_id)
            slot_name = slot.name if slot is not None else f"{slot_id}（源槽已消失）"
            if stage_idx == 0:
                res_name = stage.get(slot_id, "")
                origin = "默认"
            elif slot_id in stage:
                res_name = stage[slot_id]
                origin = "指定"
            else:
                res_name = default_stage.get(slot_id, "")
                origin = "沿用默认"

            if not res_name:
                lines.append(f"  {slot_name}：（未设置）")
            else:
                res_obj = res_map.get(res_name.casefold())
                path_hint = f" -> {res_obj.path}" if res_obj is not None else " [⚠ 声明缺失]"
                lines.append(f"  {slot_name}：{res_name}（{origin}）{path_hint}")

    return "\n".join(lines)