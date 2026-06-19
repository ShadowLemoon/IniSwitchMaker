"""极简预览片段生成器。

仅用于 P1 UI 预览面板，给用户看大致格式。
完整的 ini 写回（含位置定位、Constants/Present 补全等）在 P2 ini_writer 中实现。
"""
from __future__ import annotations

from app.models import Group


def render_group_snippet(group: Group) -> str:
    """渲染一个切换组的预览片段：[KeyXxx] + 各 TextureOverride 中的 if/elif/endif 块。"""
    if not group.var or not group.var.startswith("$"):
        return "; 请先设置变量名（必须以 $ 开头）"
    if not group.key:
        return "; 请先设置按键"
    if not group.members:
        return "; 请先添加成员"
    if len(group.stages) < 1:
        return "; 请先添加至少一个档位"

    stage_count = len(group.stages)
    cycle_values = ",".join(str(i) for i in range(stage_count))

    out: list[str] = []
    out.append(f"[Key{_camel(group.name) or 'Switch'}]")
    out.append("condition = $active == 1")
    out.append(f"key = {group.key}")
    out.append("type = cycle")
    out.append(f"{group.var} = {cycle_values}")
    out.append("")

    # 按节分组：同一组的成员可能跨 BodyA/B/C
    sections: dict[str, list[int]] = {}
    for i, m in enumerate(group.members):
        sections.setdefault(m.section, []).append(i)

    for sec, member_indices in sections.items():
        out.append(f"; --- 在 [{sec}] 内的对应位置插入 ---")
        for stage_idx, stage in enumerate(group.stages):
            keyword = "if" if stage_idx == 0 else "elif"
            out.append(f"{keyword} {group.var} == {stage_idx}")
            for mi in stage:
                if mi in member_indices:
                    m = group.members[mi]
                    out.append(f"\t; {m.label_snapshot}")
                    out.append(f"\t; drawindexed = <{sec}#{m.index_in_section} 原参数>")
        out.append("endif")
        out.append("")

    return "\n".join(out)


def _camel(s: str) -> str:
    """简单驼峰化，用于变量节名。"""
    parts = [p for p in s.replace("-", " ").replace("_", " ").split() if p]
    if not parts:
        return ""
    # ASCII 才驼峰，中文照搬
    out = []
    for p in parts:
        if p.isascii():
            out.append(p.capitalize())
        else:
            out.append(p)
    return "".join(out)
