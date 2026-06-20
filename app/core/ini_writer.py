"""ini 整文件回写。

新策略（v2）：把"模板头部"重组到文件最前面，对齐社区主流 mod 的 ini 模板：

```
; Constants -------------------------
[Constants]
global persist $var1 = 1
...
global $active

[KeyXxx]
...

[Present]
post $active = 0

; TextureOverrides -------------------
[TextureOverride...]    ← 被接管的节末尾会自动追加 `$active = 1`
...
```

模板头部（Constants/Key/Present）从 raw_lines 中抽出后，与新增的 group 内容合并，
然后整体放到文件最前面。原文件中这些节会从"原位"删除避免重复。

被接管的 TextureOverride 节：保留段首 fixed drawcall，其余 drawindexed 按 if/elif/endif
重组；节末尾追加 `$active = 1` 以便 [KeyXxx] 的 `condition = $active == 1` 生效。
"""
from __future__ import annotations

from app.core.game_template import GameKind, active_target_section, detect_game
from app.models import Group, IniDocument


CONSTANTS_HEADER_COMMENT = "; Constants ---------------------------"
OVERRIDES_HEADER_COMMENT = "; Overrides ---------------------------"


def _safe_var_name(s: str, fallback: str = "Group") -> str:
    """把任意字符串转为可作为 ini var 后缀的安全 ASCII 名。"""
    out = []
    for ch in s:
        if ch.isascii() and (ch.isalnum() or ch == "_"):
            out.append(ch)
        else:
            out.append("_")
    name = "".join(out).strip("_")
    return name or fallback


def _find_section_ranges(raw_lines: list[str]) -> list[tuple[str, int, int]]:
    """返回 [(section_name, start, end_exclusive)]。开头到第一个节的内容作为 name="" 伪节。"""
    ranges: list[tuple[str, int, int]] = []
    cur_name = ""
    cur_start = 0
    for i, line in enumerate(raw_lines):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            if i > cur_start:
                ranges.append((cur_name, cur_start, i))
            cur_name = s[1:-1]
            cur_start = i
    ranges.append((cur_name, cur_start, len(raw_lines)))
    return ranges


def _is_part_section(raw_lines: list[str], start: int, end: int) -> bool:
    """节内含 `match_first_index =` 行 → 是"部位节"，受切换组管理。"""
    for i in range(start + 1, end):
        s = raw_lines[i].strip().lower()
        if s.startswith("match_first_index"):
            return True
    return False


def _append_with_single_blank(new_lines: list[str], block: list[str]) -> None:
    """把 block 追加进 new_lines，并确保块间只有 1 个空行。

    会 trim block 末尾的空行，然后追加一个空行。
    """
    # trim block 尾部空行
    bb = list(block)
    while bb and bb[-1].strip() == "":
        bb.pop()
    new_lines.extend(bb)
    new_lines.append("")


def _build_textureoverride_section(
    section_name: str,
    raw_lines: list[str],
    start: int,
    end: int,
    section_calls: list,  # list[DrawCall]
    managed: dict[tuple[str, str], tuple[Group, int]],
) -> list[str]:
    """重建一个被接管的 [TextureOverride*] 节。

    section_calls 来自 parser 的 doc.sections[section_name]，含每条 drawcall 的 raw_args。
    managed 的 key 是 (label, raw_args)，由调用方根据 GroupMember 构建。
    raw_lines/start/end 只用于：
        - 节标题行（raw_lines[start]）
        - 段首 fixed drawcall 之前的预备内容（节标题到第一个 drawindexed 之间）
    其余 drawindexed 都从 section_calls 拿（带 raw_args，权威）。
    """
    out: list[str] = []
    out.append(raw_lines[start])  # 节标题

    if not section_calls:
        # 没 drawindexed：节内容原样保留
        for i in range(start + 1, end):
            out.append(raw_lines[i])
        return out

    # 找到第一个 drawindexed 行在 raw_lines 中的位置（用于保留段首前的元数据：hash/match_priority/...）
    first_di_raw_line: int | None = None
    for i in range(start + 1, end):
        s = raw_lines[i].strip().lower()
        if s.startswith("drawindexed"):
            first_di_raw_line = i
            break

    # 段首预备区：节标题 之后 到 第一个 drawindexed（不含），
    # 并跳过紧贴 drawindexed 上方的部位名注释（fixed_call 写出时会自己加）
    if first_di_raw_line is not None:
        upper_bound = first_di_raw_line
        if upper_bound - 1 > start:
            prev = raw_lines[upper_bound - 1].strip()
            # 匹配 "; xxx (123)" 形式视为部位名注释
            if prev.startswith(";") and prev.endswith(")"):
                upper_bound -= 1
        for i in range(start + 1, upper_bound):
            out.append(raw_lines[i])

    # 段首 fixed drawcall（section_calls[0]，去重后第一个）
    fixed_call = section_calls[0]
    if fixed_call.label:
        out.append(f"; {fixed_call.label}")
    out.append(f"drawindexed = {fixed_call.raw_args}")

    # 未被接管的非 fixed drawcall（按 section_calls 顺序）
    def call_key(c) -> tuple[str, str]:
        return (c.label or "", c.raw_args or "")

    unmanaged_calls = [
        c for c in section_calls[1:]
        if call_key(c) not in managed
    ]

    if unmanaged_calls:
        out.append("")
        out.append("; --- 未被任何切换组接管的 drawindexed ---")
        for c in unmanaged_calls:
            if c.label:
                out.append(f"; {c.label}")
            out.append(f"drawindexed = {c.raw_args}")

    # 按 Group 渲染 if/elif/endif 块
    # managed: (label, raw_args) -> (group, member_idx_in_group_members)
    # 把同一 group 的所有成员聚一起
    by_group: dict[int, list[tuple[tuple[str, str], Group, int]]] = {}
    for key, (group, member_idx) in managed.items():
        by_group.setdefault(id(group), []).append((key, group, member_idx))

    # 用 (label, raw_args) -> DrawCall 的快查表
    calls_by_key: dict[tuple[str, str], object] = {call_key(c): c for c in section_calls}

    written_groups: set[int] = set()
    for items in by_group.values():
        group = items[0][1]
        if id(group) in written_groups:
            continue
        written_groups.add(id(group))
        # 该 group 在本节里的成员：member_idx -> (label, raw_args)
        member_to_key = {m_idx: key for (key, _g, m_idx) in items}

        out.append("")
        out.append(f"; --- 切换组 {group.name} ---")
        for stage_idx, stage in enumerate(group.stages):
            keyword = "if" if stage_idx == 0 else "elif"
            out.append(f"{keyword} {group.var} == {stage_idx}")
            for member_idx in stage:
                if member_idx not in member_to_key:
                    continue
                k = member_to_key[member_idx]
                c = calls_by_key.get(k)
                if c is None:
                    continue
                m = group.members[member_idx]
                out.append(f"    ; {m.label}")
                out.append(f"    drawindexed = {c.raw_args}")
        out.append("endif")

    return out


def _build_header_block(
    doc: IniDocument,
    groups: list[Group],
    existing_constants_lines: list[str],
    existing_key_blocks: list[list[str]],
    existing_present_lines: list[str],
) -> list[str]:
    """生成放在文件最前面的"模板头部块"：Constants + Key* + Present。"""
    out: list[str] = []
    out.append(CONSTANTS_HEADER_COMMENT)
    out.append("")
    out.append("[Constants]")

    # 1. 合并已有 Constants 节内容（global persist 等）
    existing_vars_in_text: set[str] = set()
    for line in existing_constants_lines:
        s = line.strip()
        if not s or s.startswith(";"):
            out.append(line)
            continue
        # 提取变量名（兼容 global / global persist / global $x = 1）
        out.append(line)
        # 抓 $var
        if "$" in s:
            tok = s.split("$", 1)[1]
            name = "$" + "".join(c for c in tok if c.isalnum() or c == "_")
            if len(name) > 1:
                existing_vars_in_text.add(name)

    # 2. 补齐 group 的变量声明
    for group in groups:
        if not group.var or not group.var.startswith("$"):
            continue
        if group.var in existing_vars_in_text or group.var in doc.existing_vars:
            continue
        out.append(f"global persist {group.var} = 0")
        existing_vars_in_text.add(group.var)

    # 3. 补齐 $active
    if "$active" not in existing_vars_in_text and not doc.has_active:
        out.append("global $active")

    out.append("")

    # ---- Key* 节：原有的 + 新 group 的 ----
    # 新 group 优先；如果某个原有 [KeyXxx] 节与新 group 的 [Key safe_name] 同名则原有的丢弃
    new_key_names: set[str] = set()
    new_key_blocks: list[list[str]] = []
    for idx, group in enumerate(groups):
        if not group.var or not group.var.startswith("$") or not group.key or not group.stages:
            continue
        safe_name = _safe_var_name(group.name, fallback=f"Group{idx}")
        block_name = f"Key{safe_name}"
        new_key_names.add(block_name)
        cycle_values = ",".join(str(i) for i in range(len(group.stages)))
        new_key_blocks.append([
            f"[{block_name}]",
            "condition = $active == 1",
            f"key = {group.key}",
            "type = cycle",
            f"{group.var} = {cycle_values}",
        ])

    for block in new_key_blocks:
        out.extend(block)
        out.append("")

    for kb in existing_key_blocks:
        # 跳过名字与新 key 冲突的旧块
        first_line = kb[0].strip() if kb else ""
        name = first_line[1:-1] if first_line.startswith("[") and first_line.endswith("]") else ""
        if name in new_key_names:
            continue
        out.extend(kb)
        out.append("")

    # ---- Present ----
    out.append("[Present]")
    if existing_present_lines:
        has_post_active = False
        for line in existing_present_lines:
            out.append(line)
            if "post" in line and "$active" in line:
                has_post_active = True
        if not has_post_active:
            out.append("post $active = 0")
    else:
        out.append("post $active = 0")

    out.append("")
    out.append(OVERRIDES_HEADER_COMMENT)
    out.append("")

    return out


def _extract_section_content(raw_lines: list[str], start: int, end: int) -> list[str]:
    """从节范围里抽出"标题行之后的内容"（不含末尾连续空行）。"""
    body: list[str] = []
    for i in range(start + 1, end):
        body.append(raw_lines[i])
    # 去掉末尾空行
    while body and body[-1].strip() == "":
        body.pop()
    return body


def _extract_key_block(raw_lines: list[str], start: int, end: int) -> list[str]:
    """抽 [Key*] 节的完整行（含标题），不含末尾空行。"""
    block: list[str] = [raw_lines[start]]
    for i in range(start + 1, end):
        block.append(raw_lines[i])
    while len(block) > 1 and block[-1].strip() == "":
        block.pop()
    return block


def render_full_ini(
    doc: IniDocument,
    groups: list[Group],
    game: GameKind = GameKind.AUTO,
) -> str:
    """根据 IniDocument、Group 列表、游戏类型生成完整 ini 文本。

    game=AUTO 时根据 ini 内容自动判定。
    """
    raw_lines = list(doc.raw_lines)
    ranges = _find_section_ranges(raw_lines)

    # 1. 构建 (section_name) -> {(label, raw_args): (group, member_idx)}
    managed_by_section: dict[str, dict[tuple[str, str], tuple[Group, int]]] = {}
    for group in groups:
        if not group.var or not group.var.startswith("$"):
            continue
        if not group.members or not group.stages:
            continue
        for member_idx, m in enumerate(group.members):
            managed_by_section.setdefault(m.section, {})[(m.label, m.raw_args)] = (
                group, member_idx,
            )

    # 2. 分类抽取
    file_head_lines: list[str] = []  # 第一个节标题之前的内容（保留 ; Hyacine 等注释）
    constants_content: list[str] = []
    present_content: list[str] = []
    key_blocks: list[list[str]] = []
    other_sections: list[tuple[str, int, int]] = []  # 非 Constants/Present/Key/TextureOverride
    texture_sections: list[tuple[str, int, int]] = []

    for name, s, e in ranges:
        if name == "":
            # 文件开头注释行：保留到遇到"模板分隔条"为止（避免重复 ; Constants/Overrides 注释）
            for i in range(s, e):
                line = raw_lines[i]
                stripped = line.strip()
                if stripped.startswith(";") and "---" in stripped:
                    break  # 这是 XXMITools 模板的分隔条，不要带过来
                file_head_lines.append(line)
            continue
        if name == "Constants":
            constants_content.extend(_extract_section_content(raw_lines, s, e))
        elif name == "Present":
            present_content.extend(_extract_section_content(raw_lines, s, e))
        elif name.startswith("Key"):
            key_blocks.append(_extract_key_block(raw_lines, s, e))
        elif name.startswith("TextureOverride"):
            texture_sections.append((name, s, e))
        else:
            other_sections.append((name, s, e))

    # 3. 头部组装
    new_lines: list[str] = []

    # 3a. 文件头注释（; Hyacine 等）
    if file_head_lines:
        _append_with_single_blank(new_lines, file_head_lines)

    # 3b. Constants/Key/Present + ; Overrides 注释
    _append_with_single_blank(new_lines, _build_header_block(
        doc, groups,
        existing_constants_lines=constants_content,
        existing_key_blocks=key_blocks,
        existing_present_lines=present_content,
    ))

    # 4. TextureOverride 节
    # 按游戏模板决定 $active = 1 写在哪个节末尾
    actual_game = detect_game(raw_lines) if game == GameKind.AUTO else game
    target_section = active_target_section(actual_game, raw_lines, texture_sections)

    for name, s, e in texture_sections:
        if name in managed_by_section:
            block = _build_textureoverride_section(
                name, raw_lines, s, e,
                doc.sections.get(name, []),
                managed_by_section[name],
            )
        else:
            block = [raw_lines[i] for i in range(s, e)]

        # 给 target_section 末尾加 $active = 1
        if name == target_section:
            # trim 末尾空行后追加
            while block and block[-1].strip() == "":
                block.pop()
            block.append("$active = 1")

        _append_with_single_blank(new_lines, block)

    # 5. 其他节
    for name, s, e in other_sections:
        block = [raw_lines[i] for i in range(s, e)]
        _append_with_single_blank(new_lines, block)

    # 6. 收尾：去掉文件末尾多余的空行（最多保留 1 个）
    while len(new_lines) > 1 and new_lines[-1].strip() == "" and new_lines[-2].strip() == "":
        new_lines.pop()

    eol = doc.line_ending
    return eol.join(new_lines) + eol
