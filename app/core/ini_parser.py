"""原始 ini 解析器。

识别原始 / 已手改 / 已由 ISWM 回写过的 ini，按"原始视角"统一展现：
    - [TextureOverride*] 内的 drawindexed（含部位名）
    - [Constants] 中所有 global [persist] $var [= initial] 声明，多个 [Constants] 节合并
    - [Key*] 中的切换绑定（condition / key / type / $var = a,b,c）

部位名（与 XXMITools 输出对齐）：
    紧贴 drawindexed 上一行的注释，且匹配 "; <名字> (数字)" 模式 → 部位名。
    不匹配的注释（孤立 collection 标题等）一律忽略。

部位身份：
    UI / 工程文件 / writer 使用 (section, label, raw_args)，不使用 index_in_section。
    index_in_section 只保留为解析期辅助信息。

警告策略：
    if/elif 条件含 $var 时警告，提示"已被手改"；
    DRAW_TYPE 等 3DMigoto 内建关键字不报。
    一旦触发，按 (section, label, raw_args) 去重——多分支重复 drawindexed 只保留首次。
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from app.models.ini_doc import (
    ConstantVar,
    DrawCall,
    IniDocument,
    KeyBinding,
)

# ; <任意内容> (整数)
_LABEL_RE = re.compile(r"^\s*;\s*(.+?\(\d+\))\s*$")
# [SectionName]
_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
# 任意键值对   key = value
_KV_RE = re.compile(r"^\s*([A-Za-z_$][\w\\/$]*)\s*=\s*(.*?)\s*$")
# global [persist] $var [= value]
_GLOBAL_VAR_RE = re.compile(
    r"^\s*global\s+(?P<persist>persist\s+)?(?P<name>\$\w+)\s*(?:=\s*(?P<value>.*?))?\s*$",
    re.IGNORECASE,
)
# drawindexed = a, b, c
_DRAWINDEXED_RE = re.compile(r"^\s*drawindexed\s*=\s*(.+?)\s*$", re.IGNORECASE)
# 流控关键字（支持 elif 与 3DMigoto 常见的 else if）
_CONTROL_RE = re.compile(r"^\s*(?:if|elif|else\s+if|else|endif)\b", re.IGNORECASE)
# if/elif/else if 条件里包含 $var → 真"切换逻辑"
_IF_USER_VAR_RE = re.compile(r"^\s*(?:if|elif|else\s+if)\b.*\$\w+", re.IGNORECASE)


def _read_text(path: Path) -> tuple[str, str, str, str]:
    raw = path.read_bytes()
    source_sha256 = hashlib.sha256(raw).hexdigest()
    line_ending = "\r\n" if b"\r\n" in raw[:4096] else "\n"
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-sig", line_ending, source_sha256
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc), enc, line_ending, source_sha256
        except UnicodeDecodeError:
            continue
    return (
        raw.decode("utf-8", errors="replace"),
        "utf-8",
        line_ending,
        source_sha256,
    )


def _classify_section(name: str) -> str:
    """返回 'constants' / 'present' / 'key' / 'override' / 'other'。"""
    n = name.lower()
    if n == "constants":
        return "constants"
    if n == "present":
        return "present"
    if n.startswith("key"):
        return "key"
    if n.startswith("textureoverride"):
        return "override"
    return "other"


def parse_ini(path: str | Path) -> IniDocument:
    """解析 ini 文件为 IniDocument。"""
    path = Path(path)
    text, encoding, line_ending, source_sha256 = _read_text(path)
    lines = text.splitlines()

    doc = IniDocument(
        path=path,
        encoding=encoding,
        line_ending=line_ending,
        raw_lines=lines,
        source_sha256=source_sha256,
    )

    current_section: str | None = None
    current_kind: str = "other"
    index_in_section = 0
    pending_label: str | None = None
    # 仅在 [Key*] 块内部聚合一个 KeyBinding
    current_kb: KeyBinding | None = None
    in_iswm_range = False
    in_iswm_section_range = False
    skip_iswm_range = False
    has_external_key_binding = False
    has_external_switch_if = False
    iswm_dedup_sections: set[str] = set()

    def _flush_kb() -> None:
        nonlocal current_kb
        if current_kb is not None:
            doc.key_bindings.append(current_kb)
            current_kb = None

    for lineno, raw in enumerate(lines, start=1):
        line = raw.strip()

        if line.startswith("; ISWM BEGIN"):
            in_iswm_range = True
            in_iswm_section_range = line.startswith("; ISWM BEGIN SECTION")
            skip_iswm_range = "SIMPLE SKIP" in line
            if skip_iswm_range:
                _flush_kb()
                current_section = None
                current_kind = "other"
            pending_label = None
            continue
        if line.startswith("; ISWM END"):
            in_iswm_range = False
            in_iswm_section_range = False
            skip_iswm_range = False
            pending_label = None
            continue
        if skip_iswm_range:
            continue

        if not line:
            pending_label = None
            continue

        # 节切换
        m = _SECTION_RE.match(raw)
        if m:
            _flush_kb()
            current_section = m.group(1).strip()
            current_kind = _classify_section(current_section)
            if not in_iswm_range:
                doc.source_section_names.append(current_section)
            index_in_section = 0
            pending_label = None

            if current_kind == "constants":
                doc.has_constants = True
            elif current_kind == "present":
                doc.has_present = True
            elif current_kind == "key":
                if not in_iswm_range:
                    has_external_key_binding = True
                    if not any("Key 节" in w for w in doc.warnings):
                        doc.warnings.append(
                            f"line {lineno}: 检测到 [{current_section}]，文件可能已含 Key 节切换逻辑"
                        )
                current_kb = KeyBinding(
                    section=current_section,
                    condition=None,
                    key=None,
                    back=None,
                    type_=None,
                    var=None,
                    values=[],
                    line_no=lineno,
                )
            continue

        # 注释 → 部位名候选
        if line.startswith(";"):
            mlabel = _LABEL_RE.match(raw)
            pending_label = mlabel.group(1).strip() if mlabel else None
            continue

        # if/elif/else if/else/endif：仅 TextureOverride 内的外部 $var 切换块触发警告；
        # ISWM 托管 SECTION 内的切换块只标记该节需去重，不误报"文件已被手改"；
        # 非 TextureOverride（如 [CommandListCreditInfo] 的 $creditinfo）不误报。
        if _CONTROL_RE.match(raw):
            if _IF_USER_VAR_RE.match(raw) and current_kind == "override":
                if in_iswm_range:
                    if in_iswm_section_range and current_section is not None:
                        iswm_dedup_sections.add(current_section)
                else:
                    has_external_switch_if = True
                    if not any("用户切换条件块" in w for w in doc.warnings):
                        doc.warnings.append(
                            f"line {lineno}: 检测到 if $var 用户切换条件块，文件可能已被手改；"
                            f"按 (section, raw_args) 自动去重以避免重复部位"
                        )
            continue

        # global [persist] $var [= ...]   通常出现在 [Constants] 内，但宽容收集
        mglobal = _GLOBAL_VAR_RE.match(raw)
        if mglobal:
            name = mglobal.group("name")
            persist = bool(mglobal.group("persist"))
            value = mglobal.group("value")
            doc.existing_vars.add(name)
            if name.lower() == "$active":
                doc.has_active = True
            doc.constants.append(
                ConstantVar(
                    name=name,
                    persist=persist,
                    initial=value if value not in (None, "") else None,
                    line_no=lineno,
                )
            )
            pending_label = None
            continue

        # [Key*] 节内部的字段
        if current_kind == "key" and current_kb is not None:
            mkv = _KV_RE.match(raw)
            if mkv:
                k = mkv.group(1).lower()
                v = mkv.group(2).strip()
                if k == "condition":
                    current_kb.condition = v
                elif k == "key":
                    current_kb.key = v
                elif k == "back":
                    current_kb.back = v
                elif k == "type":
                    current_kb.type_ = v
                elif k.startswith("$"):
                    # 形如 "$coat = 0,1,2"
                    current_kb.var = mkv.group(1)
                    current_kb.values = [
                        x.strip() for x in v.split(",") if x.strip()
                    ]
                    doc.existing_vars.add(mkv.group(1))
                    if mkv.group(1).lower() == "$active":
                        doc.has_active = True
                pending_label = None
                continue

        # drawindexed = ...（仅收录 writer 可重建的 [TextureOverride*] 节，
        # 避免把 [CommandList*]/[CustomShader*] 等不可回写节暴露为可选部位导致静默丢配置）
        mdraw = _DRAWINDEXED_RE.match(raw)
        if mdraw and current_section is not None and current_kind == "override":
            args = mdraw.group(1)
            dc = DrawCall(
                section=current_section,
                index_in_section=index_in_section,
                label=pending_label or "",
                raw_args=args,
                line_no=lineno,
                fixed=(index_in_section == 0),
            )
            doc.sections.setdefault(current_section, []).append(dc)
            index_in_section += 1
            pending_label = None
            continue

        # 其它键值对（hash / vb0 / handling 等）→ 不进模型，扫一下 $active 赋值
        mkv = _KV_RE.match(raw)
        if mkv:
            key = mkv.group(1)
            if key.lower() == "$active":
                doc.has_active = True
                doc.existing_vars.add("$active")
            pending_label = None
            continue

        pending_label = None

    _flush_kb()

    # 移除没有 drawindexed 的空节键
    doc.sections = {k: v for k, v in doc.sections.items() if v}

    # 触发外部 "用户切换条件块"（全部节）或 ISWM 托管 SECTION 内条件块（仅该节）时，按 (section, raw_args) 去重
    dedup_targets = set(doc.sections.keys()) if has_external_switch_if else iswm_dedup_sections
    for sec in dedup_targets:
        calls = doc.sections.get(sec)
        if not calls:
            continue
        seen_args: set[str] = set()
        deduped: list[DrawCall] = []
        for c in calls:
            if c.raw_args in seen_args:
                continue
            seen_args.add(c.raw_args)
            deduped.append(c)
        for new_idx, c in enumerate(deduped):
            c.index_in_section = new_idx
            c.fixed = new_idx == 0
        doc.sections[sec] = deduped

    # has_user_switch_block：仅检测到外部用户切换块（非 ISWM 的 [KeyXxx] 或 TextureOverride 内 if $var）才置 True
    doc.has_user_switch_block = has_external_key_binding or has_external_switch_if

    # parts_fingerprint：业务指纹，基于部位列表
    doc.parts_fingerprint = _compute_parts_fingerprint(doc)

    from app.core.textures import scan_textures
    doc.texture_slots, doc.texture_resources = scan_textures(lines)
    return doc


def _compute_parts_fingerprint(doc: IniDocument) -> str:
    """对 (section_name, {(label, raw_args), ...}) 计算稳定的 sha256。

    指纹只关心"该 section 里有哪些部位"这个集合，不关心：
        - 部位在节内的顺序
        - parser 分配的 index_in_section（不同 parse 路径下可能不同）
        - 注释、空行、if/elif 块结构

    实现：section 名字典序；每个 section 内 calls 按 (归一化 label, 归一化 args)
    字典序排，然后逐条 hash。
    """
    h = hashlib.sha256()
    for sec_name in sorted(doc.sections.keys()):
        h.update(b"[")
        h.update(sec_name.encode("utf-8"))
        h.update(b"]\n")
        normalized = sorted(
            (
                (c.label or "").strip().casefold(),
                (c.raw_args or "").strip().casefold(),
            )
            for c in doc.sections[sec_name]
        )
        for label, args in normalized:
            h.update(label.encode("utf-8"))
            h.update(b"\t")
            h.update(args.encode("utf-8"))
            h.update(b"\n")
    return h.hexdigest()
