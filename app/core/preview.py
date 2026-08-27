"""极简预览片段生成器。

仅用于 P1 UI 预览面板，给用户看大致格式。
完整的 ini 写回（含位置定位、Constants/Present 补全等）在 P2 ini_writer 中实现。

嵌套切换组：渲染一个挂载点的直出块 + 子组块，条件为根到叶路径合并。
"""
from __future__ import annotations

from app.core.ini_writer import slot_key_section_name
from app.models import (
    DrawIndexedMember,
    Group,
    SimpleSkipMember,
    StageSlot,
    member_identity,
)


def render_group_snippet(group: Group, group_index: int = 0) -> str:
    """渲染顶层组的预览片段；根挂载点（单 slot）路径条件为空。

    group_index 仅保留用于兼容旧签名，实际路径由 group.slots 自身决定。
    """
    if not group.slots:
        return "; 请先为分组添加挂载点"
    root_slot = group.slots[0]
    if not root_slot.var or not root_slot.var.startswith("$"):
        return "; 请先设置变量名（必须以 $ 开头）"
    if not group.key:
        return "; 请先设置按键"
    if not root_slot.members:
        return "; 请先添加成员"
    if not root_slot.stages:
        return "; 请先添加至少一个档位"

    out: list[str] = []
    _render_slot_snippet(group, root_slot, "", out)
    return "\n".join(out)


def render_slot_at_path(group: Group, slot: StageSlot, path_cond: str) -> str:
    """渲染树中任意挂载点（含子组）的预览片段。

    path_cond 是从根到该挂载点的条件（不含 `$active`，根为空串）。
    """
    if not slot.var or not slot.var.startswith("$"):
        return "; 请先设置变量名（必须以 $ 开头）"
    if not group.key:
        return "; 请先设置按键"
    if not slot.members:
        return "; 请先添加成员"
    if not slot.stages:
        return "; 请先添加至少一个档位"
    out: list[str] = []
    _render_slot_snippet(group, slot, path_cond, out)
    return "\n".join(out)


def _join_cond(path_cond: str, own: str) -> str:
    return f"{path_cond} && {own}" if path_cond else own


def _slot_index_in(group: Group, slot: StageSlot) -> int:
    for idx, s in enumerate(group.slots):
        if s is slot:
            return idx
    return 0


def _mounted_taken(group: Group, slot_index: int) -> set[tuple[str, ...]]:
    """挂在本挂载点下所有子组的所有勾选成员（任何档位），用于判定接管。"""
    taken: set[tuple[str, ...]] = set()
    for child in group.children:
        for child_slot in child.slots:
            if child_slot.parent_slot != slot_index:
                continue
            for stage in child_slot.stages:
                for member_index in stage:
                    if 0 <= member_index < len(child_slot.members):
                        taken.add(member_identity(child_slot.members[member_index]))
    return taken


def _render_slot_snippet(
    group: Group,
    slot: StageSlot,
    path_cond: str,
    out: list[str],
) -> None:
    """渲染一个挂载点的预览片段（递归子组）。"""
    slot_index = _slot_index_in(group, slot)

    cycle_values = ",".join(str(i) for i in range(len(slot.stages)))
    out.append(f"[{slot_key_section_name(slot)}]")
    if not path_cond:
        out.append("condition = $active == 1")
    else:
        out.append(f"condition = $active == 1 && {path_cond}")
    out.append(f"key = {group.key}")
    if group.back.strip():
        out.append(f"back = {group.back.strip()}")
    out.append("type = cycle")
    out.append(f"{slot.var} = {cycle_values}")
    out.append("")

    def slot_cond(stage_idx: int) -> str:
        return _join_cond(path_cond, f"{slot.var} == {stage_idx}")

    taken = _mounted_taken(group, slot_index)

    # 按节分组：同一组的成员可能跨 BodyA/B/C
    sections: dict[str, list[int]] = {}
    for i, m in enumerate(slot.members):
        sections.setdefault(m.section, []).append(i)

    for sec, member_indices in sections.items():
        members_in_sec = [slot.members[i] for i in member_indices]
        first_member = members_in_sec[0]
        if isinstance(first_member, SimpleSkipMember):
            skipped_stages = [
                stage_idx
                for stage_idx, stage in enumerate(slot.stages)
                if not any(slot.members[mi] is first_member and mi in stage for mi in member_indices)
            ]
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

        has_block = False
        for stage_idx, stage in enumerate(slot.stages):
            direct_members = []
            for mi in stage:
                if mi not in member_indices:
                    continue
                member = slot.members[mi]
                if not isinstance(member, DrawIndexedMember):
                    continue
                if member_identity(member) in taken:
                    continue
                direct_members.append(member)
            if not direct_members:
                continue
            if not has_block:
                out.append(f"; --- 在 [{sec}] 内的对应位置插入 ---")
                has_block = True
            # 与 writer 一致：每个档位独立 if 块（条件互斥）
            out.append(f"if {slot_cond(stage_idx)}")
            for member in direct_members:
                out.append(f"    ; {member.label}")
                out.append(f"    drawindexed = {member.raw_args}")
            out.append("endif")
        if has_block:
            out.append("")

    # 挂在本挂载点下的子组挂载点（递归）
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
            )