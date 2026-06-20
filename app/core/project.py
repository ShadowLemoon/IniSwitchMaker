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

from app.models import Group, GroupMember

FORMAT_VERSION = 1


_PROJECT_ROOT_DEFAULT = Path("projects/ini-switch-maker").resolve()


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


def _group_to_dict(g: Group) -> dict:
    return {
        "name": g.name,
        "var": g.var,
        "key": g.key,
        "stages": list(g.stages),
        "members": [dataclasses.asdict(m) for m in g.members],
    }


def _dict_to_group(d: dict) -> Group:
    members = [
        GroupMember(
            section=m.get("section", ""),
            label=m.get("label", ""),
            raw_args=m.get("raw_args", ""),
        )
        for m in d.get("members", [])
        if isinstance(m, dict) and m.get("section") and m.get("raw_args")
    ]
    return Group(
        name=d.get("name", ""),
        var=d.get("var", ""),
        key=d.get("key", ""),
        stages=[list(stage) for stage in d.get("stages", [])],
        members=members,
    )


def save_project(
    ini_path: Path,
    parts_fingerprint: str,
    groups: list[Group],
    game: str = "auto",
) -> Path:
    """atomic 写工程文件。"""
    target = project_path_for(ini_path)
    payload = {
        "format_version": FORMAT_VERSION,
        "source_ini_path": str(ini_path.resolve()),
        "parts_fingerprint": parts_fingerprint,
        "saved_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "game": game,
        "groups": [_group_to_dict(g) for g in groups],
    }
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)
    return target


def load_project(ini_path: Path) -> tuple[list[Group], str, str] | None:
    """加载工程文件。返回 (groups, game, parts_fingerprint) 或 None（无文件）。

    JSON 损坏：把原文件改名 .broken-<timestamp>，返回 None。
    """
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
    except (TypeError, ValueError, KeyError):
        return None
    game = str(data.get("game", "auto"))
    fp = str(data.get("parts_fingerprint", ""))
    return groups, game, fp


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
        ))
    entries.sort(key=lambda e: e.saved_at, reverse=True)
    return entries


def delete_project_file(file_path: Path) -> None:
    """删除工程文件。"""
    try:
        file_path.unlink()
    except FileNotFoundError:
        pass
