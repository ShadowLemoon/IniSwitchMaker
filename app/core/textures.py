"""四类贴图入口与可逆接管。恢复记录留在 INI 中，工程丢失也不丢原文。"""
from __future__ import annotations

import base64
import json
import hashlib
import re
from pathlib import PureWindowsPath

from app.models.texture import ColorGroup, TextureResource, TextureSlot, TextureSource

SECTION = re.compile(r"^\s*\[([^\]]+)\]\s*$")
ASSIGN = re.compile(
    r"^\s*(;\s*)?(this|Resource\\(?:ZZMI|GIMI)\\[\w]+|ps-t\d+)\s*=\s*(ref\s+)?(Resource[^\s;\[\]=]+)\s*(?:;.*)?$",
    re.I,
)
IMAGE_EXTENSIONS = {".dds", ".png", ".jpg", ".jpeg", ".bmp", ".tga", ".webp", ".tif", ".tiff"}
SOURCE_MARKER = "; ISWM TEXTURE SOURCE "
BEGIN = "; ISWM BEGIN TEXTURE "
END = "; ISWM END TEXTURE "


def section_ranges(lines: list[str]) -> list[tuple[str, int, int]]:
    headers = [(m.group(1).strip(), i) for i, line in enumerate(lines) if (m := SECTION.match(line))]
    return [(name, start, headers[n + 1][1] if n + 1 < len(headers) else len(lines)) for n, (name, start) in enumerate(headers)]


def restore_texture_sources(lines: list[str]) -> list[str]:
    out: list[str] = []
    skipping = False
    body = []
    identity = digest = ""
    for line in lines:
        text = line.strip()
        if text.startswith(BEGIN):
            if skipping:
                raise ValueError("贴图托管区嵌套，无法安全恢复")
            identity, _, digest = text[len(BEGIN):].rpartition(" ")
            if not identity or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("贴图托管区校验记录缺失")
            if identity == "RESOURCES" and out and out[-1] == "":
                out.pop()
            body = []
            skipping = True
        elif text.startswith(END):
            if not skipping or text != END + identity:
                raise ValueError("贴图托管区结束标记不匹配")
            if hashlib.sha256("\n".join(body).encode("utf-8")).hexdigest() != digest:
                raise ValueError("贴图托管输出已被外部修改，请先恢复回滚点或处理外部更改")
            skipping = False
        elif skipping:
            body.append(line)
        elif text.startswith(SOURCE_MARKER):
            try:
                source = json.loads(base64.b64decode(text[len(SOURCE_MARKER):], validate=True).decode("utf-8"))
                if not isinstance(source, list) or not all(isinstance(s, str) and "\n" not in s and "\r" not in s for s in source):
                    raise ValueError("invalid source")
            except (ValueError, UnicodeError) as exc:
                raise ValueError("贴图来源恢复记录损坏，请使用回滚点恢复") from exc
            out.extend(source)
        else:
            out.append(line)
    if skipping:
        raise ValueError("贴图托管区缺少结束标记")
    return out


def managed_texture_block(identity: str, body: list[str]) -> list[str]:
    digest = hashlib.sha256("\n".join(body).encode("utf-8")).hexdigest()
    return [BEGIN + identity + " " + digest, *body, END + identity]


def texture_source_records(raw_lines: list[str]) -> dict[str, list[str]]:
    lines = restore_texture_sources(raw_lines)
    slots, _ = scan_textures(lines)
    records = {}
    for slot in slots:
        records[slot.id] = []
        for source in slot.sources:
            end = source.end
            while end > source.start + 1 and (not lines[end - 1].strip() or lines[end - 1].lstrip().startswith(";")):
                end -= 1
            original = lines[source.start:end] if slot.kind == "hash" else [lines[source.line]]
            records[slot.id].append(json.dumps({"section": source.section, "target": source.target, "original": original}, ensure_ascii=False))
    return records


def source_marker(lines: list[str]) -> str:
    return SOURCE_MARKER + base64.b64encode(json.dumps(lines, ensure_ascii=False).encode("utf-8")).decode("ascii")


def without_managed(lines: list[str]) -> list[str]:
    out: list[str] = []
    skipping = False
    for line in lines:
        if line.strip().startswith("; ISWM BEGIN"):
            skipping = True
        elif line.strip().startswith("; ISWM END"):
            skipping = False
        elif not skipping:
            out.append(line)
    return out


def generated_texture_resources(raw_lines: list[str]) -> list[TextureResource]:
    """读取已校验的资源托管声明；没有工程归属时仅作为只读资源。"""
    restore_texture_sources(raw_lines)
    body = []
    in_resources = False
    for line in raw_lines:
        if line.startswith(BEGIN + "RESOURCES "):
            in_resources = True
        elif line == END + "RESOURCES":
            in_resources = False
        elif in_resources:
            body.append(line)
    return scan_textures(body)[1] if body else []


def scan_textures(raw_lines: list[str]) -> tuple[list[TextureSlot], list[TextureResource]]:
    lines = restore_texture_sources(raw_lines)
    resources: list[TextureResource] = []
    ranges = section_ranges(lines)
    for name, start, end in ranges:
        if not name.lower().startswith("resource"):
            continue
        fields = {}
        for line in lines[start + 1:end]:
            m = re.match(r"^\s*(\w+)\s*=\s*(.*?)\s*(?:;.*)?$", line)
            if m:
                fields[m[1].lower()] = m[2].strip()
        path = fields.get("filename", "")
        type_ = fields.get("type", "").casefold()
        if path and PureWindowsPath(path).suffix.lower() in IMAGE_EXTENSIONS and type_ not in {"buffer", "structuredbuffer", "byteaddressbuffer"} and "stride" not in fields:
            resources.append(TextureResource(name, path))
    if any(line.startswith(BEGIN + "RESOURCES ") for line in raw_lines):
        resources.extend(generated_texture_resources(raw_lines))
    by_name = {resource.name.casefold(): resource for resource in resources}
    slots: dict[str, TextureSlot] = {}
    for name, start, end in ranges:
        if not name.lower().startswith(("textureoverride", "commandlist", "shaderoverride")):
            continue
        commands = [line.strip() for line in lines[start + 1:end] if line.strip() and not line.lstrip().startswith(";")]
        hash_match = next((re.fullmatch(r"hash\s*=\s*([0-9a-f]+)", text, re.I) for text in commands if re.fullmatch(r"hash\s*=\s*([0-9a-f]+)", text, re.I)), None)
        matches = [(i, ASSIGN.match(lines[i])) for i in range(start + 1, end)]
        matches = [(i, m) for i, m in matches if m is not None]
        # 任何同槽的多次赋值都属于外部逻辑；不会只取第一行。
        counts: dict[str, int] = {}
        for line in lines[start + 1:end]:
            assignment = re.match(r"^\s*(?:;\s*)?(this|Resource\\(?:ZZMI|GIMI)\\[\w]+|ps-t\d+)\s*=", line, re.I)
            if assignment:
                target = assignment[1].casefold()
                counts[target] = counts.get(target, 0) + 1
        depth = 0
        depths = {}
        for i in range(start + 1, end):
            text = lines[i].strip().lower()
            if re.match(r"endif\b", text):
                depth = max(0, depth - 1)
            depths[i] = depth
            if re.match(r"if\b", text):
                depth += 1
        for i, m in matches:
            target, resource = m[2], m[4]
            is_hash = target.casefold() == "this"
            if is_hash and (hash_match is None or not name.lower().startswith("textureoverride") or any(re.match(r"drawindexed\s*=", text, re.I) for text in commands)):
                continue
            known = resource.casefold() in by_name
            if known:
                resource = by_name[resource.casefold()].name
            if is_hash and not known:
                continue  # this 指向 Buffer 绝不当作贴图。
            kind = "hash" if is_hash else ("sampler" if target.lower().startswith("ps-t") else "named")
            identity = "hash:" + hash_match[1].lower() if is_hash else name.casefold() + ":" + target.casefold()
            reason = ""
            if not known:
                reason = "资源类型不明或声明缺失"
            if counts[target.casefold()] > 1 or depths[i]:
                reason = "已有手写换色或条件赋值，只读"
            if is_hash and any(not re.fullmatch(r"hash\s*=\s*[0-9a-f]+", text, re.I) and not (ASSIGN.match(text) and ASSIGN.match(text)[2].casefold() == "this") for text in commands):
                reason = "来源含匹配限定或额外命令，只读"
            source = TextureSource(name, i, start, end, target, resource, bool(m[3]), bool(m[1]), reason)
            label = name.removeprefix("TextureOverride") if is_hash else f"{target} · {name.removeprefix('TextureOverride')}"
            slot = slots.setdefault(identity, TextureSlot(identity, label, kind))
            slot.sources.append(source)
            if len(label) < len(slot.name):
                slot.name = label
    return list(slots.values()), resources


def validate_registration(name: str, path: str, occupied: set[str]) -> tuple[str, str]:
    name, path = name.strip(), path.strip()
    if not name.lower().startswith("resource"):
        name = "Resource" + name
    if not re.fullmatch(r"Resource[^\s;\[\]=]+", name, re.I):
        raise ValueError("资源名须为 Resource 加名称，不能包含节边界、空白或换行")
    if name.casefold() in {item.casefold() for item in occupied}:
        raise ValueError("资源名与已有节重名")
    parsed = PureWindowsPath(path)
    if not path or "\n" in path or "\r" in path or parsed.drive or parsed.root or ".." in parsed.parts or ":" in path or ";" in path or "[" in path or "]" in path:
        raise ValueError("路径须相对 INI，不能包含盘符、绝对路径、上级目录或 INI 控制字符")
    if parsed.suffix.lower() not in IMAGE_EXTENSIONS:
        raise ValueError("请选择支持的图片路径")
    return name, path


def mesh_activation_sections(lines: list[str]) -> list[tuple[str, int, int]]:
    """只选择 writer 实际能注入激活赋值的有 hash 网格匹配节。"""
    return [
        (name, start, end)
        for name, start, end in section_ranges(lines)
        if name.startswith("TextureOverride")
        and any(re.fullmatch(r"\s*hash\s*=\s*[0-9a-f]+\s*(?:;.*)?", line, re.I) for line in lines[start + 1:end])
        and any(re.match(r"\s*(?:vb\d+|ib|drawindexed)\s*=", line, re.I) for line in lines[start + 1:end])
    ]


def activation_condition(raw_lines: list[str]) -> str:
    lines = without_managed(restore_texture_sources(raw_lines))
    declared = set()
    assigned = set()
    for line in lines:
        m = re.match(r"\s*global\s+(?:persist\s+)?(\$active\w*)\b", line, re.I)
        if m:
            declared.add(m[1].lower())
    for name, start, end in section_ranges(lines):
        if not name.lower().startswith(("textureoverride", "shaderoverride")) or not any(re.match(r"\s*hash\s*=\s*[0-9a-f]+", line, re.I) for line in lines[start + 1:end]):
            continue
        for line in lines[start + 1:end]:
            m = re.match(r"\s*(\$active\w*)\s*=\s*1\s*(?:;.*)?$", line, re.I)
            if m:
                assigned.add(m[1].lower())
    candidates = assigned & declared
    if candidates == {"$active"}:
        return "$active == 1"
    if len(candidates) == 1:
        return next(iter(candidates)) + " == 1"
    # 模板回退必须有真实可注入的 TextureOverride 网格匹配节。
    if not candidates and mesh_activation_sections(lines):
        return "$active == 1"
    raise ValueError("无法确定换色 Key 的激活来源：需要唯一声明并在匹配节赋值为 1 的 $active / $activeN 变量")


def render_slot_texture(
    slot: TextureSlot,
    group: ColorGroup,
    source: TextureSource | None = None,
    condition_result=None,
) -> list[str]:
    source = source or slot.sources[0]
    indent = ""  # 调用方按原位置缩进，绝不搬动外层上下文。
    target = source.target + " = " + ("ref " if source.ref else "")

    # 启用生效前提且条件非恒真时，前提不满足需回退原贴图
    if condition_result is not None and not condition_result.always_true:
        lines: list[str] = []
        if not source.commented:
            lines.append(indent + target + source.resource)
        if condition_result.always_false or not condition_result.show_condition:
            if not lines:
                lines.append(indent + "; " + target + source.resource)
            return lines
        from app.core.condition_solver import wrap_for_and

        cond = condition_result.show_condition
        if len(group.stages) <= 1:
            lines.append(f"if {cond}")
            lines.append("    " + target + group.stages[0][slot.id])
            lines.append("endif")
            return lines
        wrapped = wrap_for_and(cond)
        for stage_idx in range(len(group.stages)):
            keyword = "if" if stage_idx == 0 else "elif"
            lines.append(f"{keyword} {wrapped} && {group.var} == {stage_idx}")
            lines.append("    " + target + group.resource_at(slot.id, stage_idx))
        lines.append("endif")
        return lines

    lines = [indent + target + group.stages[0][slot.id]]
    explicit = [(n, stage[slot.id]) for n, stage in enumerate(group.stages[1:], 1) if slot.id in stage]
    for k, (stage, resource) in enumerate(explicit):
        lines.extend([f"{'if' if k == 0 else 'elif'} {group.var} == {stage}", "    " + target + resource])
    if explicit:
        lines.append("endif")
    return lines


def protect_external_resources(raw_lines: list[str], registered: list[TextureResource]) -> set[str]:
    """工具资源出现外部引用时保留原声明；改名、改路径和撤销登记均须先处理引用。"""
    old_resources = generated_texture_resources(raw_lines)
    unmanaged = without_managed(restore_texture_sources(raw_lines))
    statements = "\n".join(line for line in unmanaged if not line.lstrip().startswith((";", "[")))
    registered_by_name = {r.name.casefold(): r for r in registered}
    forced = set()
    for resource in old_resources:
        if re.search(r"(?<![^\s;=\[\],])" + re.escape(resource.name) + r"(?![^\s;=\[\],])", statements, re.I):
            current = registered_by_name.get(resource.name.casefold())
            if current is None or current.path != resource.path:
                raise ValueError("工具资源已有外部引用，不能更名、改路径或撤销声明：" + resource.name)
            forced.add(resource.name.casefold())
    return forced


def apply_texture_groups(
    lines: list[str],
    groups: list[ColorGroup],
    registered: list[TextureResource],
    forced_resources: set[str] | None = None,
    color_conditions: dict[int, object] | None = None,
) -> list[str]:
    slots, source_resources = scan_textures(lines)
    by_slot = {slot.id: slot for slot in slots}
    resources = {r.name.casefold(): r for r in source_resources}
    names = {name.casefold() for name, _, _ in section_ranges(without_managed(lines))}
    for resource in registered:
        validate_registration(resource.name, resource.path, names)
        if resource.name.casefold() in resources:
            raise ValueError("工具登记 Resource 与源声明冲突：" + resource.name)
        resources[resource.name.casefold()] = resource
        names.add(resource.name.casefold())
    replacements: dict[int, tuple[int, list[str]]] = {}
    used_slots: set[str] = set()
    used_resources: set[str] = set(forced_resources or ())
    used_resources.update(r.name.casefold() for r in registered if not r.registered)
    for group in groups:
        cond_res = (color_conditions or {}).get(id(group))
        if not re.fullmatch(r"\$\w+", group.var) or not group.key.strip() or any("\n" in value or "\r" in value or "[" in value or "]" in value for value in (group.key, group.back)):
            raise ValueError("换色组变量或按键格式无效：" + group.name)
        if not group.stages or set(group.stages[0]) != set(group.slots):
            raise ValueError("换色组默认档必须明确包含每个槽：" + group.name)
        for stage in group.stages:
            if not set(stage).issubset(group.slots):
                raise ValueError("换色组含失效槽引用：" + group.name)
            for name in stage.values():
                if name.casefold() not in resources:
                    raise ValueError("Resource 声明缺失：" + name)
                used_resources.add(name.casefold())
        for identity in group.slots:
            if identity in used_slots:
                raise ValueError("贴图槽归属冲突：" + identity)
            used_slots.add(identity)
            slot = by_slot.get(identity)
            if slot is None:
                raise ValueError("源贴图槽已消失，请移除或修复引用：" + identity)
            if slot.reason:
                raise ValueError(slot.name + "：" + slot.reason)
            for n, source in enumerate(slot.sources):
                if slot.kind == "hash":
                    # 只替换实际节内容，尾部注释/分段保持在原处。
                    end = source.end
                    while end > source.start + 1 and (not lines[end - 1].strip() or lines[end - 1].lstrip().startswith(";")):
                        end -= 1
                    original = lines[source.start:end]
                    block = [source_marker(original)]
                    if n == 0:
                        block += managed_texture_block(
                            identity,
                            [
                                lines[source.start],
                                "hash = " + identity.split(":", 1)[1],
                                *render_slot_texture(slot, group, condition_result=cond_res),
                            ],
                        )
                    replacements[source.start] = (end, block)
                else:
                    original = lines[source.line]
                    indent = original[:len(original) - len(original.lstrip())]
                    block = [
                        source_marker([original]),
                        *managed_texture_block(
                            identity,
                            [
                                indent + text
                                for text in render_slot_texture(slot, group, source, condition_result=cond_res)
                            ],
                        ),
                    ]
                    replacements[source.line] = (source.line + 1, block)
    out = []
    index = 0
    while index < len(lines):
        if index in replacements:
            index, block = replacements[index]
            out.extend(block)
        else:
            out.append(lines[index])
            index += 1
    emitted = [r for r in registered if r.name.casefold() in used_resources]
    if emitted:
        body = []
        for resource in emitted:
            body.extend([f"[{resource.name}]", "filename = " + resource.path, ""])
        out.extend(["", *managed_texture_block("RESOURCES", body)])
    return out
