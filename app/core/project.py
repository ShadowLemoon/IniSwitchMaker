"""工程文件 .iswm.json：持久化 Group 配置，自动恢复。

设计：
- 路径：`<project_root>/projects/<ini-stem>-<hash6>.iswm.json`
  - hash6 = sha256(绝对路径)[:6]，避免不同位置同名 ini 互覆盖
- 内容：source_ini_path, parts_fingerprint, saved_at, format_version, game, groups
- 损坏（JSON 解析失败）时把原文件改名 .broken-<timestamp> 兜底

parts_fingerprint 来自 IniDocument，基于部位列表 (label, raw_args) 计算，
能在用户多次保存（加 if/elif 块）后仍匹配同一份 mod。
"""
from __future__ import annotations

import dataclasses
import datetime as _dt
import hashlib
import json
import os
from pathlib import Path

from app.core.config import default_data_root
from app.models import (
    DrawIndexedMember,
    FixedGroup,
    Group,
    SimpleSkipMember,
    StageSlot,
    SwitchMember,
)

FORMAT_VERSION = 2


_PROJECT_ROOT_DEFAULT = default_data_root()


def _project_root() -> Path:
    return _PROJECT_ROOT_DEFAULT


class ProjectFileError(RuntimeError):
    pass


def _projects_dir() -> Path:
    p = _project_root() / "projects"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _path_hash6(ini_path: Path) -> str:
    abs_str = str(ini_path.resolve()).lower()
    return hashlib.sha256(abs_str.encode("utf-8")).hexdigest()[:6]


def project_path_for(ini_path: Path) -> Path:
    """返回某个 ini 对应的工程文件路径。"""
    stem = ini_path.stem
    return _projects_dir() / f"{stem}-{_path_hash6(ini_path)}.iswm.json"


def _member_to_dict(member: SwitchMember) -> dict:
    if isinstance(member, DrawIndexedMember):
        return {
            "kind": "drawindexed",
            "section": member.section,
            "label": member.label,
            "raw_args": member.raw_args,
        }
    return {
        "kind": "simple_skip",
        "section": member.section,
        "hash": member.hash,
    }


def _group_to_dict(g: Group) -> dict:
    """按统一的 slots / children 结构递归序列化组。"""
    return {
        "name": g.name,
        "key": g.key,
        "back": g.back,
        "slots": [_slot_to_dict(s) for s in g.slots],
        "children": [_group_to_dict(c) for c in g.children],
    }


def _slot_to_dict(slot: StageSlot) -> dict:
    data = {
        "parent_slot": slot.parent_slot,
        "parent_stage": slot.parent_stage,
        "var": slot.var,
        "stages": list(slot.stages),
        "members": [_member_to_dict(m) for m in slot.members],
    }
    if any(isinstance(name, str) and name.strip() for name in slot.stage_names):
        names = [
            name.strip() if isinstance(name, str) else ""
            for name in slot.stage_names[: len(slot.stages)]
        ]
        if len(names) < len(slot.stages):
            names.extend("" for _ in range(len(slot.stages) - len(names)))
        if any(names):
            data["stage_names"] = names
    return data


def _dict_to_member(data: dict) -> SwitchMember | None:
    if not isinstance(data, dict):
        return None
    section = str(data.get("section", "")).strip()
    kind = data.get("kind")
    hash_value = str(data.get("hash", "")).strip()

    # 兼容本功能落地期间产生的无 kind + hash 格式。
    if kind == "simple_skip" or (kind is None and hash_value):
        if not section or not hash_value:
            return None
        return SimpleSkipMember(section=section, hash=hash_value)

    # 兼容旧工程中没有 kind 的普通成员。
    if kind not in (None, "drawindexed"):
        return None
    raw_args = str(data.get("raw_args", "")).strip()
    if not section or not raw_args:
        return None
    return DrawIndexedMember(
        section=section,
        label=str(data.get("label", "")),
        raw_args=raw_args,
    )


def _dict_to_slot(d: dict) -> StageSlot | None:
    if not isinstance(d, dict):
        return None
    members = [
        member for member in (_dict_to_member(m) for m in d.get("members", []))
        if member is not None
    ]
    try:
        parent_slot = int(d.get("parent_slot", 0))
        parent_stage = int(d.get("parent_stage", 0))
    except (TypeError, ValueError):
        parent_slot, parent_stage = 0, 0
    raw_stage_names = d.get("stage_names")
    stage_names: list[str] = []
    if isinstance(raw_stage_names, list):
        stage_names = [
            item.strip() if isinstance(item, str) else ""
            for item in raw_stage_names
        ]
    slot = StageSlot(
        parent_slot=max(parent_slot, 0),
        parent_stage=max(parent_stage, 0),
        var=d.get("var", ""),
        members=members,
        stages=[list(stage) for stage in d.get("stages", [])],
        stage_names=stage_names,
    )
    if stage_names:
        slot.sync_stage_names()
    return slot


def _dict_to_group(d: dict, parent_slot_count: int = 0) -> Group | None:
    """递归加载一个组。

    旧格式（顶层 var/members/stages）构造单个 slot（parent_slot=0, parent_stage=0）。
    新格式读取 slots / children。
    子组的非法 parent_slot（越界、重复）在加载时丢弃该 slot；
    子组全部 slot 非法时丢弃该子组。根组（parent_slot_count=0）不校验 parent_slot。
    缺失或重复的 var 按序号补齐，保证唯一。
    """
    if not isinstance(d, dict):
        return None
    name = d.get("name", "")
    key = d.get("key", "")
    back = d.get("back", "")
    group = Group(name=name, key=key, back=back)
    is_root = parent_slot_count == 0

    if "slots" in d:
        slots_raw = d.get("slots", [])
        if isinstance(slots_raw, list):
            if is_root:
                for raw in slots_raw:
                    slot = _dict_to_slot(raw)
                    if slot is not None:
                        group.slots.append(slot)
            else:
                used_mounts: set[tuple[int, int]] = set()
                for raw in slots_raw:
                    if not isinstance(raw, dict):
                        continue
                    slot = _dict_to_slot(raw)
                    if slot is None:
                        continue
                    if slot.parent_slot >= parent_slot_count:
                        continue
                    mount = (slot.parent_slot, slot.parent_stage)
                    if mount in used_mounts:
                        continue
                    used_mounts.add(mount)
                    group.slots.append(slot)
    else:
        # 旧格式：顶层 var/members/stages 构造根 slot
        members = [
            member for member in (_dict_to_member(m) for m in d.get("members", []))
            if member is not None
        ]
        group.slots.append(StageSlot(
            parent_slot=0,
            parent_stage=0,
            var=d.get("var", ""),
            members=members,
            stages=[list(stage) for stage in d.get("stages", [])],
        ))

    children_raw = d.get("children", [])
    if isinstance(children_raw, list):
        child_parent_slot_count = max(len(group.slots), 1)
        for raw in children_raw:
            child = _dict_to_group(raw, parent_slot_count=child_parent_slot_count)
            if child is not None and child.slots:
                group.children.append(child)

    if not group.slots:
        return None
    _ensure_unique_vars(group)
    return group


def _ensure_unique_vars(group: Group) -> None:
    """同一组内 slot var 缺失或重复时按序号补齐（如 $switch1、$switch2）。

    第一个出现的合法 var 保留；空值与重复值补齐新名。
    """
    seen: set[str] = set()
    counter = 1
    for slot in group.slots:
        var = slot.var if isinstance(slot.var, str) else ""
        if var.startswith("$") and var not in seen:
            seen.add(var)
            continue
        candidate = f"$switch{counter}"
        counter += 1
        while candidate in seen:
            candidate = f"$switch{counter}"
            counter += 1
        slot.var = candidate
        seen.add(candidate)
    for child in group.children:
        _ensure_unique_vars(child)


def save_project(
    ini_path: Path,
    parts_fingerprint: str,
    groups: list[Group],
    game: str = "auto",
    fixed_group: FixedGroup | None = None,
    simple_skips: list[SimpleSkipMember] | None = None,
    texture_project=None,
) -> Path:
    """atomic 写工程文件。"""
    target = project_path_for(ini_path)
    payload = {
        "format_version": FORMAT_VERSION,
        "source_ini_path": str(ini_path.resolve()),
        "parts_fingerprint": parts_fingerprint,
        "saved_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "game": game,
        "fixed_members": [
            _member_to_dict(member)
            for member in (fixed_group.members if fixed_group is not None else [])
        ],
        "simple_skips": [_member_to_dict(m) for m in (simple_skips or [])],
        "groups": [_group_to_dict(g) for g in groups],
    }
    if texture_project is not None:
        payload["color_groups"] = [dataclasses.asdict(g) for g in texture_project.color_groups]
        payload["texture_resources"] = [dataclasses.asdict(r) for r in texture_project.resources]
        payload["group_order"] = list(texture_project.group_order)
        payload["texture_sources"] = texture_project.source_records
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)
    return target


def load_texture_project(ini_path: Path):
    """独立加载可选字段；格式错误明确阻止打开，不丢弃用户贴图配置。"""
    from app.models.texture import ColorGroup, TextureProject, TextureResource
    target = project_path_for(ini_path)
    if not target.exists():
        return TextureProject()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        groups = []
        for item in data.get("color_groups", []):
            if not isinstance(item, dict):
                raise ValueError("换色组格式错误")
            g = ColorGroup(**item)
            if not all(isinstance(v, str) for v in (g.name, g.key, g.back, g.var)) or not isinstance(g.slots, list) or not all(isinstance(s, str) for s in g.slots) or not isinstance(g.stages, list) or not g.stages or not all(isinstance(s, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in s.items()) for s in g.stages):
                raise ValueError("换色组格式错误")
            groups.append(g)
        resources = [TextureResource(**item) for item in data.get("texture_resources", [])]
        if not all(isinstance(r.name, str) and isinstance(r.path, str) for r in resources):
            raise ValueError("贴图资源格式错误")
        order = data.get("group_order", [])
        if not isinstance(order, list) or not all(isinstance(s, str) for s in order):
            raise ValueError("组顺序格式错误")
        records = data.get("texture_sources", {})
        if not isinstance(records, dict) or not all(isinstance(k, str) and isinstance(v, list) and all(isinstance(line, str) for line in v) for k, v in records.items()):
            raise ValueError("贴图来源记录格式错误")
        return TextureProject(groups, resources, order, records)
    except (TypeError, ValueError, AttributeError, OSError) as exc:
        raise ProjectFileError("贴图工程无法读取，请检查工程或恢复历史：" + str(exc)) from exc


def _dict_to_simple_skip(data: dict) -> SimpleSkipMember | None:
    member = _dict_to_member(data)
    return member if isinstance(member, SimpleSkipMember) else None


def load_project(
    ini_path: Path,
) -> tuple[
    list[Group],
    FixedGroup,
    list[SimpleSkipMember],
    str,
    str,
] | None:
    """加载工程文件。返回 groups、fixed_group、simple_skips、game、fingerprint。"""
    target = project_path_for(ini_path)
    if not target.exists():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        ts = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        broken = target.with_suffix(target.suffix + f".broken-{ts}")
        try:
            target.rename(broken)
        except OSError:
            pass
        return None

    if not isinstance(data, dict):
        return None
    groups_raw = data.get("groups", [])
    if not isinstance(groups_raw, list):
        return None
    try:
        groups = [_dict_to_group(d) for d in groups_raw if isinstance(d, dict)]
        fixed_raw = data.get("fixed_members", [])
        fixed_group = FixedGroup(members=[
            member
            for member in (_dict_to_member(m) for m in fixed_raw)
            if member is not None
        ] if isinstance(fixed_raw, list) else [])
        simple_raw = data.get("simple_skips", [])
        simple_skips = [
            member
            for member in (_dict_to_simple_skip(m) for m in simple_raw)
            if member is not None
        ] if isinstance(simple_raw, list) else []
        by_section = {member.section.casefold(): member for member in simple_skips}
        for member in fixed_group.members:
            if isinstance(member, SimpleSkipMember):
                by_section.setdefault(member.section.casefold(), member)
        for group in groups:
            for slot in group.slots:
                for member in slot.members:
                    if isinstance(member, SimpleSkipMember):
                        by_section.setdefault(member.section.casefold(), member)
            _collect_slot_simple_skips(group, by_section)
        simple_skips = list(by_section.values())
    except (TypeError, ValueError, KeyError):
        return None
    game = str(data.get("game", "auto"))
    fp = str(data.get("parts_fingerprint", ""))
    return groups, fixed_group, simple_skips, game, fp


def _collect_slot_simple_skips(
    group: Group,
    by_section: dict[str, SimpleSkipMember],
) -> None:
    for child in group.children:
        for slot in child.slots:
            for member in slot.members:
                if isinstance(member, SimpleSkipMember):
                    by_section.setdefault(member.section.casefold(), member)
        _collect_slot_simple_skips(child, by_section)


@dataclasses.dataclass(frozen=True)
class ProjectEntry:
    """工程文件的轻量摘要，供"工程历史"列表使用。"""
    file_path: Path        # .iswm.json 自身路径
    source_ini_path: Path  # 源 ini 路径（可能已不存在）
    source_exists: bool    # 源 ini 当前是否存在
    saved_at: str          # ISO8601 时间，原样
    game: str              # GameKind.value
    group_count: int       # 组数量
    ini_stem: str          # 源 ini 文件名（不含后缀），UI 主标识
    parts_fingerprint: str = ""  # 工程保存时的部位指纹，供移动 ini 后匹配


def list_projects() -> list[ProjectEntry]:
    """枚举工程目录下所有 .iswm.json，按 saved_at 倒序返回（最新在前）。

    损坏文件直接跳过；不显示给用户。
    """
    pdir = _projects_dir()
    entries: list[ProjectEntry] = []
    if not pdir.is_dir():
        return entries
    for fp in pdir.glob("*.iswm.json"):
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(data, dict):
            continue
        source_str = str(data.get("source_ini_path", ""))
        if not source_str:
            continue
        source_p = Path(source_str)
        entries.append(ProjectEntry(
            file_path=fp,
            source_ini_path=source_p,
            source_exists=source_p.is_file(),
            saved_at=str(data.get("saved_at", "")),
            game=str(data.get("game", "auto")),
            group_count=len(data.get("groups", []) or []),
            ini_stem=source_p.stem,
            parts_fingerprint=str(data.get("parts_fingerprint", "")),
        ))
    entries.sort(key=lambda e: e.saved_at, reverse=True)
    return entries


def delete_project_file(file_path: Path) -> None:
    """删除工程文件。"""
    try:
        file_path.unlink()
    except FileNotFoundError:
        pass


def find_relocation_candidates(
    ini_path: Path, parts_fingerprint: str
) -> list[ProjectEntry]:
    """查找可跟随到 ini_path 的旧工程：源 ini 已不存在且部位指纹一致。

    新路径已有工程、或指纹为空时不返回候选；沿用 list_projects 的最新在前顺序。
    """
    if not parts_fingerprint or project_path_for(ini_path).exists():
        return []
    return [
        e for e in list_projects()
        if not e.source_exists and e.parts_fingerprint == parts_fingerprint
    ]


def relocate_project(old_file: Path, new_ini_path: Path) -> Path:
    """让旧工程跟随 ini 的移动或重命名：写入新路径对应的工程文件并删除旧文件。

    同时迁移旧路径下的回滚点。新路径已有工程时拒绝，不覆盖。
    """
    from app.core.rollback import relocate_rollback_points

    new_ini_path = Path(new_ini_path)
    target = project_path_for(new_ini_path)
    if target.exists():
        raise ProjectFileError(f"目标路径已有工程：{target.name}")
    try:
        data = json.loads(old_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ProjectFileError(f"旧工程无法读取：{exc}") from exc
    if not isinstance(data, dict):
        raise ProjectFileError("旧工程格式错误")
    old_ini = str(data.get("source_ini_path", ""))
    data["source_ini_path"] = str(new_ini_path.resolve())
    tmp = target.with_suffix(target.suffix + ".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise ProjectFileError(f"写入新工程失败：{exc}") from exc
    # 新工程已落盘；回滚点迁移失败不影响工程跟随，旧工程在此之后才删除。
    if old_ini:
        try:
            relocate_rollback_points(Path(old_ini), new_ini_path)
        except OSError:
            pass
    if old_file != target:
        delete_project_file(old_file)
    return target
