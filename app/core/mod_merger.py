"""3DMigoto 多模组 namespace 合并核心。

功能迁移自 3dm_merge_mods.py，但将控制台交互拆成可测试的请求模型，
并用预检、原子写入和失败回滚避免留下半完成的批量修改。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import shutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.core.config import default_data_root

_OVERRIDE_PREFIXES = ("textureoverride", "shaderoverride")
_REMOVED_OVERRIDE_KEYS = {
    "hash",
    "match_first_index",
    "filter_index",
    "match_priority",
    "allow_duplicate_hash",
}
_INVALID_FILENAME_CHARS = set('<>:"/\\|?*')
_DISABLED_PREFIX = "DISABLED"
_DISABLED_RE = re.compile("disabled", re.IGNORECASE)
MERGE_MANIFEST_V1 = 1
MERGE_MANIFEST_VERSION = 2
MERGE_SELECTION_STATE_VERSION = 1
_MERGE_PROJECT_ROOT_DEFAULT = default_data_root()
ProgressCallback = Callable[[str], None]


class MergeError(RuntimeError):
    """合并或重新启用无法安全完成。"""


@dataclass(frozen=True)
class SourceIni:
    path: Path
    content: str
    encoding: str
    line_ending: str


@dataclass(frozen=True)
class OverrideRecord:
    namespace: int
    section_name: str
    hash_value: str
    index: str = "-1"
    index_type: str | None = None
    priority: str | None = None


@dataclass(frozen=True)
class MergeRequest:
    root: Path
    files: tuple[Path, ...]
    output_name: str
    character_name: str
    key: str
    back_key: str = ""
    keep_originals: bool = False
    active_only: bool = True


@dataclass(frozen=True)
class MergeReport:
    master_path: Path
    namespace_paths: tuple[Path, ...]
    disabled_paths: tuple[Path, ...]
    manifest_path: Path
    replaced_namespace_paths: tuple[Path, ...] = ()
    removed_legacy_namespace_paths: tuple[Path, ...] = ()


@dataclass(frozen=True)
class LegacyNamespacePlan:
    replaced_paths: tuple[Path, ...] = ()
    removed_paths: tuple[Path, ...] = ()


@dataclass(frozen=True)
class ManagedSource:
    source_path: Path
    disabled_path: Path | None


@dataclass(frozen=True)
class ManagedNamespace:
    path: Path
    sha256: str


@dataclass(frozen=True)
class MergeManifest:
    file_path: Path
    root: Path
    master_path: Path
    sources: tuple[ManagedSource, ...]
    namespaces: tuple[ManagedNamespace, ...]
    saved_at: str


@dataclass(frozen=True)
class MergeSelectionEntry:
    path: Path
    checked: bool


@dataclass(frozen=True)
class MergeSelectionState:
    file_path: Path
    root: Path
    entries: tuple[MergeSelectionEntry, ...]
    generated_master_paths: tuple[Path, ...]
    saved_at: str


@dataclass(frozen=True)
class EnableReport:
    renamed_paths: tuple[tuple[Path, Path], ...]
    deleted_namespace_paths: tuple[Path, ...] = ()
    managed: bool = False


@dataclass(frozen=True)
class DirectoryPrefixReport:
    renamed_paths: tuple[tuple[Path, Path], ...]


@dataclass(frozen=True)
class IniDisableReport:
    source_path: Path
    disabled_path: Path


def _emit(progress: ProgressCallback | None, message: str) -> None:
    if progress is not None:
        progress(message)


def _merge_project_root() -> Path:
    return _MERGE_PROJECT_ROOT_DEFAULT


def _merge_manifests_dir() -> Path:
    target = _merge_project_root() / "merges"
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MergeError(f"无法创建合并管理目录：{exc}") from exc
    return target


def _path_hash(value: Path) -> str:
    normalized = os.path.normcase(str(value.expanduser().resolve()))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]


def merge_manifest_path_for(root: str | Path) -> Path:
    base = Path(root).expanduser().resolve()
    stem = base.name or "root"
    return _merge_manifests_dir() / f"{stem}-{_path_hash(base)}.iswm.merge.json"


def merge_selection_state_path_for(root: str | Path) -> Path:
    base = Path(root).expanduser().resolve()
    stem = base.name or "root"
    return _merge_manifests_dir() / f"{stem}-{_path_hash(base)}.iswm.merge-state.json"


def _relative_path(root: Path, path: Path) -> str:
    try:
        return path.expanduser().resolve().relative_to(root).as_posix()
    except ValueError as exc:
        raise MergeError(f"管理路径超出所选目录：{path}") from exc


def _managed_path(root: Path, value: object, field_name: str) -> Path:
    if value is None:
        raise MergeError(f"合并管理文件中的 {field_name} 无效")
    text = str(value).strip()
    relative = Path(text)
    if not text or relative.is_absolute() or relative.drive:
        raise MergeError(f"合并管理文件中的 {field_name} 无效")
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise MergeError(f"合并管理文件中的 {field_name} 超出所选目录") from exc
    return candidate


def load_merge_manifest(root: str | Path) -> MergeManifest | None:
    """加载指定根目录的活动合并清单；损坏时拒绝猜测恢复。"""
    base = Path(root).expanduser().resolve()
    target = merge_manifest_path_for(base)
    if not target.exists():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MergeError(f"合并管理文件损坏：{target}") from exc
    if not isinstance(data, dict) or data.get("format_version") not in (
        MERGE_MANIFEST_V1,
        MERGE_MANIFEST_VERSION,
    ):
        raise MergeError(f"不支持的合并管理文件：{target}")
    recorded_root = Path(str(data.get("root_path", ""))).expanduser().resolve()
    if os.path.normcase(str(recorded_root)) != os.path.normcase(str(base)):
        raise MergeError(f"合并管理文件与当前目录不匹配：{target}")

    sources_raw = data.get("sources")
    namespaces_raw = data.get("namespaces")
    if not isinstance(sources_raw, list) or not isinstance(namespaces_raw, list):
        raise MergeError(f"合并管理文件缺少路径清单：{target}")
    sources: list[ManagedSource] = []
    for item in sources_raw:
        if not isinstance(item, dict):
            raise MergeError(f"合并管理文件中的源 INI 记录无效：{target}")
        source_path = _managed_path(base, item.get("source"), "source")
        disabled_value = item.get("disabled")
        disabled_path = (
            None
            if disabled_value is None
            else _managed_path(base, disabled_value, "disabled")
        )
        sources.append(ManagedSource(source_path, disabled_path))

    namespaces: list[ManagedNamespace] = []
    for item in namespaces_raw:
        if not isinstance(item, dict):
            raise MergeError(f"合并管理文件中的 namespace 记录无效：{target}")
        path = _managed_path(base, item.get("path"), "namespace")
        sha256 = str(item.get("sha256", "")).strip().casefold()
        if not re.fullmatch(r"[0-9a-f]{64}", sha256):
            raise MergeError(f"合并管理文件中的 namespace 校验值无效：{target}")
        namespaces.append(ManagedNamespace(path, sha256))

    return MergeManifest(
        file_path=target,
        root=base,
        master_path=_managed_path(base, data.get("master"), "master"),
        sources=tuple(sources),
        namespaces=tuple(namespaces),
        saved_at=str(data.get("saved_at", "")),
    )


def load_merge_selection_state(
    root: str | Path,
) -> MergeSelectionState | None:
    """加载目录级 INI 勾选、顺序和生成 master 记录。"""
    base = Path(root).expanduser().resolve()
    target = merge_selection_state_path_for(base)
    if not target.exists():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MergeError(f"合并列表状态文件损坏：{target}") from exc
    if (
        not isinstance(data, dict)
        or data.get("format_version") != MERGE_SELECTION_STATE_VERSION
    ):
        raise MergeError(f"不支持的合并列表状态文件：{target}")
    recorded_root = Path(str(data.get("root_path", ""))).expanduser().resolve()
    if os.path.normcase(str(recorded_root)) != os.path.normcase(str(base)):
        raise MergeError(f"合并列表状态文件与当前目录不匹配：{target}")

    entries_raw = data.get("entries")
    masters_raw = data.get("generated_masters", [])
    if not isinstance(entries_raw, list) or not isinstance(masters_raw, list):
        raise MergeError(f"合并列表状态文件缺少路径清单：{target}")

    entries: list[MergeSelectionEntry] = []
    seen: set[str] = set()
    for item in entries_raw:
        if not isinstance(item, dict) or not isinstance(item.get("checked"), bool):
            raise MergeError(f"合并列表状态文件中的 INI 记录无效：{target}")
        path = _managed_path(base, item.get("path"), "INI")
        key = os.path.normcase(str(path))
        if key in seen:
            raise MergeError(f"合并列表状态文件中存在重复 INI：{path}")
        seen.add(key)
        entries.append(MergeSelectionEntry(path, item["checked"]))

    generated_masters: list[Path] = []
    seen_masters: set[str] = set()
    for value in masters_raw:
        path = _managed_path(base, value, "generated_master")
        key = os.path.normcase(str(path))
        if key in seen_masters:
            continue
        seen_masters.add(key)
        generated_masters.append(path)

    return MergeSelectionState(
        file_path=target,
        root=base,
        entries=tuple(entries),
        generated_master_paths=tuple(generated_masters),
        saved_at=str(data.get("saved_at", "")),
    )


def read_ini_file(path: str | Path) -> SourceIni:
    """用项目一致的宽容编码策略读取 INI。"""
    target = Path(path)
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise MergeError(f"无法读取 {target}: {exc}") from exc

    encoding = "utf-8"
    if data.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
        text = data.decode(encoding)
    else:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            try:
                encoding = "gbk"
                text = data.decode(encoding)
            except UnicodeDecodeError:
                encoding = "utf-8-replace"
                text = data.decode("utf-8", errors="replace")

    line_ending = "\r\n" if b"\r\n" in data[:4096] else "\n"
    return SourceIni(target, text, encoding, line_ending)


def _looks_like_generated_master(path: Path) -> bool:
    try:
        content = read_ini_file(path).content
    except MergeError:
        return False
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    if len(lines) < 9:
        return False
    return (
        lines[0].startswith("; Merged Mod:")
        and "[Constants]" in lines
        and "global persist $swapvar = 0" in lines
        and "[KeySwap]" in lines
        and "type = cycle" in lines
        and "; Master Overrides" in lines
        and lines[-2:] == [
            "; .ini generated by 3Dmigoto mods merger script",
            "; If you have any issues or find any bugs, please open a ticket at "
            "https://github.com/Qian23333/3Dmigoto-mods-merger",
        ]
    )


def find_generated_master_paths(root: str | Path) -> tuple[Path, ...]:
    """查找根目录中仍启用且可明确识别的旧合并 master。"""
    base = Path(root).expanduser().resolve()
    if not base.is_dir():
        raise MergeError(f"目录不存在：{base}")
    try:
        candidates = [
            path.resolve()
            for path in base.iterdir()
            if path.is_file()
            and path.suffix.casefold() == ".ini"
            and path.name[: len(_DISABLED_PREFIX)].casefold()
            != _DISABLED_PREFIX.casefold()
            and _looks_like_generated_master(path)
        ]
    except OSError as exc:
        raise MergeError(f"无法读取目录：{exc}") from exc
    return tuple(sorted(candidates, key=lambda path: path.name.casefold()))


def scan_ini_files(root: str | Path) -> list[Path]:
    """递归收集所有源 INI，仅排除本工具生成的 master/namespace。"""
    base = Path(root).expanduser().resolve()
    if not base.is_dir():
        raise MergeError(f"目录不存在：{base}")

    excluded: set[str] = set()
    try:
        state = load_merge_selection_state(base)
    except MergeError:
        state = None
    if state is not None:
        excluded.update(
            os.path.normcase(str(path)) for path in state.generated_master_paths
        )
    manifest = load_merge_manifest(base)
    if manifest is not None:
        excluded.add(os.path.normcase(str(manifest.master_path)))
        excluded.update(
            os.path.normcase(str(item.path)) for item in manifest.namespaces
        )

    found: list[Path] = []
    try:
        for current, dirs, files in os.walk(base):
            dirs.sort(key=str.casefold)
            files.sort(key=str.casefold)
            current_path = Path(current)
            for filename in files:
                lower = filename.casefold()
                if not lower.endswith(".ini"):
                    continue
                path = (current_path / filename).resolve()
                if os.path.normcase(str(path)) in excluded:
                    continue
                if lower.endswith(".namespace.ini"):
                    continue
                if _looks_like_generated_master(path):
                    continue
                found.append(path)
    except OSError as exc:
        raise MergeError(f"扫描目录失败：{exc}") from exc

    return sorted(found, key=lambda p: p.relative_to(base).as_posix().casefold())


def extract_character_name(source: SourceIni | str) -> str:
    """从首个 TextureOverride 节名提取源脚本定义的首个大写单词。"""
    content = source.content if isinstance(source, SourceIni) else source
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.casefold().startswith("[textureoverride") and stripped.endswith("]"):
            suffix = stripped[len("[TextureOverride") : -1]
            match = re.search(r"[A-Z][a-z]*(?=[A-Z]|$)", suffix)
            return match.group(0) if match else ""
    return ""


def _line_ending(line: str, fallback: str) -> str:
    if line.endswith("\r\n"):
        return "\r\n"
    if line.endswith("\n"):
        return "\n"
    if line.endswith("\r"):
        return "\r"
    return fallback


def render_namespace_ini(
    source: SourceIni | str,
    character_name: str,
    namespace: int | str,
) -> str:
    """将源 INI 的 Override 节转换为 namespace CommandList。"""
    if isinstance(source, SourceIni):
        content = source.content
        fallback_eol = source.line_ending
    else:
        content = source
        fallback_eol = "\r\n" if "\r\n" in content[:4096] else "\n"

    output = [f"namespace = {character_name}\\{namespace}{fallback_eol}"]
    inside_override = False
    for line in content.splitlines(keepends=True):
        stripped = line.strip()
        lower = stripped.casefold()
        if lower.startswith("[") and stripped.endswith("]"):
            section_name = stripped[1:-1]
            inside_override = section_name.casefold().startswith(_OVERRIDE_PREFIXES)
            if inside_override:
                output.append(
                    f"[CommandList{section_name}]"
                    f"{_line_ending(line, fallback_eol)}"
                )
                continue

        if inside_override and "=" in stripped:
            key = stripped.split("=", 1)[0].strip().casefold()
            if key in _REMOVED_OVERRIDE_KEYS:
                continue
        output.append(line)
    return "".join(output)


def _parse_override_records(content: str, namespace: int) -> list[OverrideRecord]:
    records: list[OverrideRecord] = []
    section_name: str | None = None
    values: dict[str, str] = {}

    def finish_section() -> None:
        if section_name is None or "hash" not in values:
            return
        if "match_first_index" in values:
            index = values["match_first_index"]
            index_type = "match_first_index"
        elif "filter_index" in values:
            index = values["filter_index"]
            index_type = "filter_index"
        else:
            index = "-1"
            index_type = None
        records.append(
            OverrideRecord(
                namespace=namespace,
                section_name=section_name,
                hash_value=values["hash"],
                index=index,
                index_type=index_type,
                priority=values.get("match_priority"),
            )
        )

    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(";"):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            finish_section()
            candidate = stripped[1:-1]
            section_name = (
                candidate
                if candidate.casefold().startswith(_OVERRIDE_PREFIXES)
                else None
            )
            values = {}
            continue
        if section_name is not None and "=" in stripped:
            key, value = stripped.split("=", 1)
            normalized = key.strip().casefold()
            if normalized in {
                "hash",
                "match_first_index",
                "filter_index",
                "match_priority",
            }:
                values[normalized] = value.strip()
    finish_section()
    return records


def render_master_ini(
    sources: Iterable[SourceIni],
    character_name: str,
    key: str,
    back_key: str = "",
    active_only: bool = True,
) -> str:
    """按源脚本四元组规则聚合并渲染 master INI。"""
    source_list = list(sources)
    groups: dict[tuple[str, str, str | None, str | None], list[OverrideRecord]] = {}
    for namespace, source in enumerate(source_list):
        for record in _parse_override_records(source.content, namespace):
            group_key = (
                record.hash_value,
                record.index,
                record.index_type,
                record.priority,
            )
            groups.setdefault(group_key, []).append(record)

    lines: list[str] = []
    lines.append(f"; Merged Mod: {', '.join(str(s.path) for s in source_list)}\n\n")
    lines.extend(["[Constants]", "global persist $swapvar = 0"])
    if active_only:
        lines.append("global $active = 0")
    lines.extend(["", "[KeySwap]"])
    if active_only:
        lines.append("condition = $active == 1")
    lines.append(f"key = {key}")
    if back_key:
        lines.append(f"back = {back_key}")
    lines.extend(
        [
            "type = cycle",
            f"$swapvar = {','.join(str(i) for i in range(len(source_list)))}",
            "",
        ]
    )
    if active_only:
        lines.extend(["[Present]", "post $active = 0", "", ""])

    lines.append("; Master Overrides")
    lines.append("")
    for (hash_value, index, index_type, priority), records in groups.items():
        records = sorted(records, key=lambda item: item.namespace)
        section_name = records[0].section_name
        lines.extend([f"[{section_name}]", f"hash = {hash_value}"])
        if index != "-1" and index_type:
            lines.append(f"{index_type} = {index}")
        if priority:
            lines.append(f"match_priority = {priority}")
        if "shaderoverride" in section_name.casefold():
            lines.append("allow_duplicate_hash = overrule")

        for record_index, record in enumerate(records):
            condition = "if" if record_index == 0 else "else if"
            lines.append(f"{condition} $swapvar == {record.namespace}")
            lines.append(
                "\trun = "
                f"CommandList\\{character_name}\\{record.namespace}\\{record.section_name}"
            )
        lines.append("endif")
        if active_only and "position" in section_name.casefold():
            lines.append("$active = 1")
        lines.append("")

    lines.extend(
        [
            "; .ini generated by 3Dmigoto mods merger script",
            "; If you have any issues or find any bugs, please open a ticket at "
            "https://github.com/Qian23333/3Dmigoto-mods-merger",
            "",
        ]
    )
    return "\n".join(lines)


def _validate_filename(value: str, field_name: str, *, require_ini: bool) -> str:
    name = value.strip()
    if not name:
        raise MergeError(f"{field_name}不能为空")
    if name in {".", ".."} or Path(name).name != name:
        raise MergeError(f"{field_name}只能是文件名，不能包含目录")
    if any(char in _INVALID_FILENAME_CHARS for char in name):
        raise MergeError(f"{field_name}包含 Windows 文件名不允许的字符")
    if name.endswith((" ", ".")):
        raise MergeError(f"{field_name}不能以空格或句点结尾")
    if require_ini and not name.casefold().endswith(".ini"):
        raise MergeError(f"{field_name}必须以 .ini 结尾")
    return name


def validate_key(value: str, *, optional: bool = False) -> str:
    key = value.strip()
    if not key and optional:
        return ""
    if not key or not (len(key) == 1 or key.casefold().startswith("vk_")):
        raise MergeError("按键必须是单个字符或以 VK_ 开头的虚拟键名")
    return key


def _namespace_output_paths(files: tuple[Path, ...], character_name: str) -> tuple[Path, ...]:
    counts: dict[Path, int] = {}
    for path in files:
        counts[path.parent] = counts.get(path.parent, 0) + 1

    used: set[Path] = set()
    outputs: list[Path] = []
    for path in files:
        if counts[path.parent] == 1:
            filename = f"{character_name}.namespace.ini"
        else:
            filename = f"{character_name}.{path.stem}.namespace.ini"
        candidate = path.parent / filename
        suffix = 2
        while candidate in used:
            candidate = path.parent / (
                f"{character_name}.{path.stem}.{suffix}.namespace.ini"
            )
            suffix += 1
        used.add(candidate)
        outputs.append(candidate)
    return tuple(outputs)


def _generated_master_source_paths(master_path: Path) -> tuple[Path, ...]:
    try:
        content = read_ini_file(master_path).content
    except MergeError:
        return ()
    first_line = next(
        (line.strip() for line in content.splitlines() if line.strip()),
        "",
    )
    prefix = "; Merged Mod:"
    if not first_line.startswith(prefix):
        return ()
    payload = first_line[len(prefix) :].strip()
    if not payload:
        return ()

    sources: list[Path] = []
    for value in payload.split(", "):
        text = value.strip().replace("\\", "/")
        if not text:
            return ()
        path = Path(text).expanduser()
        if not path.is_absolute():
            path = master_path.parent / path
        sources.append(path.resolve())
    return tuple(sources)


def _generated_master_character(master_path: Path) -> str | None:
    try:
        content = read_ini_file(master_path).content
    except MergeError:
        return None
    names: dict[str, str] = {}
    for match in re.finditer(
        r"^\s*run\s*=\s*CommandList\\([^\\\r\n]+)\\[0-9]+",
        content,
        re.IGNORECASE | re.MULTILINE,
    ):
        name = match.group(1).strip()
        names.setdefault(name.casefold(), name)
    return next(iter(names.values())) if len(names) == 1 else None


def _namespace_header(path: Path) -> tuple[str, int] | None:
    try:
        content = read_ini_file(path).content
    except MergeError:
        return None
    first_line = next(
        (line.strip() for line in content.splitlines() if line.strip()),
        "",
    )
    match = re.fullmatch(r"namespace\s*=\s*(.+)\\([0-9]+)", first_line, re.IGNORECASE)
    if match is None:
        return None
    return match.group(1).strip(), int(match.group(2))


def _has_existing_namespace_files(root: Path) -> bool:
    for _current, _dirs, filenames in os.walk(root):
        if any(name.casefold().endswith(".namespace.ini") for name in filenames):
            return True
    return False


def _dir_has_namespace_file(folder: Path) -> bool:
    try:
        if not folder.is_dir():
            return False
        return any(
            entry.is_file() and entry.name.casefold().endswith(".namespace.ini")
            for entry in folder.iterdir()
        )
    except OSError:
        return True


def _legacy_namespace_plan(
    request: MergeRequest,
    master_path: Path,
    namespace_paths: tuple[Path, ...],
) -> LegacyNamespacePlan:
    existing_current = tuple(path for path in namespace_paths if path.exists())
    empty = LegacyNamespacePlan()
    if not master_path.is_file() or not _looks_like_generated_master(master_path):
        if existing_current:
            raise MergeError(
                f"namespace 输出已存在，无法安全纳入落盘管理：{existing_current[0]}"
            )
        return empty

    legacy_sources = _generated_master_source_paths(master_path)
    if not legacy_sources:
        if existing_current:
            raise MergeError(
                f"namespace 输出已存在，无法安全纳入落盘管理：{existing_current[0]}"
            )
        return empty
    outside_sources: list[Path] = []
    for source in legacy_sources:
        try:
            relative = source.relative_to(request.root)
        except ValueError:
            outside_sources.append(source)
            continue
        if not relative.parts:
            outside_sources.append(source)
    if outside_sources:
        # 模组目录整体移动后，旧 master 的 `; Merged Mod:` 可能残留旧绝对路径；
        # 若当前目录与旧路径下均不存在任何遗留 namespace 文件，可安全覆盖该旧 master。
        if (
            not existing_current
            and not _has_existing_namespace_files(request.root)
            and all(
                not src.exists() and not _dir_has_namespace_file(src.parent)
                for src in outside_sources
            )
        ):
            return empty
        raise MergeError(
            f"旧 master 记录的源 INI 不在所选目录内：{outside_sources[0]}"
        )
    legacy_character = _generated_master_character(master_path)
    if legacy_character is None:
        raise MergeError(
            f"无法从旧 master 唯一识别 namespace 角色名：{master_path}"
        )
    legacy_character = _validate_filename(
        legacy_character,
        "旧 master 中的角色名",
        require_ini=False,
    )
    legacy_outputs = _namespace_output_paths(legacy_sources, legacy_character)

    owned: dict[str, Path] = {}
    for index, output in enumerate(legacy_outputs):
        if not output.exists():
            continue
        header = _namespace_header(output)
        if (
            header is None
            or header[0].casefold() != legacy_character.casefold()
            or header[1] != index
        ):
            raise MergeError(
                f"namespace 输出已存在，无法安全纳入落盘管理：{output}"
            )
        key = _path_key(output)
        if key in owned:
            raise MergeError(f"旧 master 中的 namespace 输出路径重复：{output}")
        owned[key] = output

    current_keys = {_path_key(path) for path in namespace_paths}
    for output in existing_current:
        if _path_key(output) not in owned:
            raise MergeError(
                f"namespace 输出已存在，无法安全纳入落盘管理：{output}"
            )

    return LegacyNamespacePlan(
        replaced_paths=tuple(
            path for path in namespace_paths if _path_key(path) in owned
        ),
        removed_paths=tuple(
            path for path in legacy_outputs
            if _path_key(path) in owned and _path_key(path) not in current_keys
        ),
    )


def plan_legacy_namespace_update(
    request: MergeRequest,
) -> LegacyNamespacePlan:
    """预检旧 master 全部 namespace 的重建与移除范围。"""
    normalized = validate_merge_request(request)
    return _legacy_namespace_plan(
        normalized,
        normalized.root / normalized.output_name,
        _namespace_output_paths(normalized.files, normalized.character_name),
    )


def validate_merge_request(request: MergeRequest) -> MergeRequest:
    root = request.root.expanduser().resolve()
    if not root.is_dir():
        raise MergeError(f"目录不存在：{root}")
    output_name = _validate_filename(request.output_name, "输出文件名", require_ini=True)
    character_name = _validate_filename(
        request.character_name, "角色名", require_ini=False
    )
    key = validate_key(request.key)
    back_key = validate_key(request.back_key, optional=True)
    if not request.files:
        raise MergeError("没有选择参与合并的 INI 文件")

    normalized_files: list[Path] = []
    seen: set[Path] = set()
    for item in request.files:
        path = item.expanduser().resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise MergeError(f"文件不在所选目录内：{path}") from exc
        if path in seen:
            raise MergeError(f"参与文件重复：{path}")
        if not path.is_file():
            raise MergeError(f"文件不存在：{path}")
        if path.suffix.casefold() != ".ini":
            raise MergeError(f"不是 INI 文件：{path}")
        seen.add(path)
        normalized_files.append(path)

    return MergeRequest(
        root=root,
        files=tuple(normalized_files),
        output_name=output_name,
        character_name=character_name,
        key=key,
        back_key=back_key,
        keep_originals=request.keep_originals,
        active_only=request.active_only,
    )


def _atomic_write(path: Path, content: str) -> None:
    temp = path.with_name(f".{path.name}.iswm.tmp")
    try:
        with open(temp, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        os.replace(temp, path)
    except OSError as exc:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise MergeError(f"写入失败 {path}: {exc}") from exc


def _atomic_write_bytes(path: Path, content: bytes) -> None:
    temp = path.with_name(f".{path.name}.iswm.tmp")
    try:
        temp.write_bytes(content)
        os.replace(temp, path)
    except OSError as exc:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise MergeError(f"写入失败 {path}: {exc}") from exc


def save_merge_selection_state(
    root: str | Path,
    entries: Iterable[tuple[Path, bool]],
    generated_master_paths: Iterable[Path] = (),
) -> Path:
    """原子保存目录级 INI 勾选、顺序和生成 master 记录。"""
    base = Path(root).expanduser().resolve()
    normalized_entries: list[tuple[Path, bool]] = []
    seen: set[str] = set()
    for path, checked in entries:
        normalized = Path(path).expanduser().resolve()
        _relative_path(base, normalized)
        key = os.path.normcase(str(normalized))
        if key in seen:
            raise MergeError(f"合并列表状态中存在重复 INI：{normalized}")
        seen.add(key)
        normalized_entries.append((normalized, bool(checked)))

    masters: list[Path] = []
    seen_masters: set[str] = set()
    for path in generated_master_paths:
        normalized = Path(path).expanduser().resolve()
        _relative_path(base, normalized)
        key = os.path.normcase(str(normalized))
        if key in seen_masters:
            continue
        seen_masters.add(key)
        masters.append(normalized)

    target = merge_selection_state_path_for(base)
    payload = {
        "format_version": MERGE_SELECTION_STATE_VERSION,
        "root_path": str(base),
        "saved_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "entries": [
            {
                "path": _relative_path(base, path),
                "checked": checked,
            }
            for path, checked in normalized_entries
        ],
        "generated_masters": [
            _relative_path(base, path) for path in masters
        ],
    }
    _atomic_write(
        target,
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
    )
    return target


def _migrated_path(
    path: Path,
    rename_pairs: Iterable[tuple[Path, Path]],
) -> Path:
    for source, target in rename_pairs:
        if os.path.normcase(str(path)) == os.path.normcase(str(source)):
            return target
        try:
            relative = path.relative_to(source)
        except ValueError:
            continue
        return target / relative
    return path


def migrate_merge_selection_paths(
    root: str | Path,
    rename_pairs: Iterable[tuple[Path, Path]],
    *,
    generated_master_path: Path | None = None,
) -> Path:
    """迁移状态文件中的文件/目录路径，并可登记新的生成 master。"""
    base = Path(root).expanduser().resolve()
    pairs = tuple(
        (Path(source).expanduser().resolve(), Path(target).expanduser().resolve())
        for source, target in rename_pairs
    )
    for source, target in pairs:
        _relative_path(base, source)
        _relative_path(base, target)

    state = load_merge_selection_state(base)
    entries = state.entries if state is not None else ()
    masters = list(state.generated_master_paths if state is not None else ())
    migrated_entries = [
        (_migrated_path(entry.path, pairs), entry.checked) for entry in entries
    ]
    migrated_masters = [_migrated_path(path, pairs) for path in masters]
    if generated_master_path is not None:
        migrated_masters.append(Path(generated_master_path).expanduser().resolve())
    return save_merge_selection_state(base, migrated_entries, migrated_masters)


def _save_merge_manifest(
    root: Path,
    master_path: Path,
    sources: tuple[ManagedSource, ...],
    namespace_paths: tuple[Path, ...],
    namespace_contents: tuple[str, ...],
) -> Path:
    target = merge_manifest_path_for(root)
    payload = {
        "format_version": MERGE_MANIFEST_V1,
        "root_path": str(root),
        "saved_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "master": _relative_path(root, master_path),
        "sources": [
            {
                "source": _relative_path(root, source.source_path),
                "disabled": (
                    _relative_path(root, source.disabled_path)
                    if source.disabled_path is not None else None
                ),
            }
            for source in sources
        ],
        "namespaces": [
            {
                "path": _relative_path(root, path),
                "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            }
            for path, content in zip(namespace_paths, namespace_contents)
        ],
    }
    _atomic_write(
        target,
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
    )
    return target


def _restore_outputs(snapshots: dict[Path, bytes | None]) -> list[str]:
    failures: list[str] = []
    for path, previous in reversed(tuple(snapshots.items())):
        try:
            if previous is None:
                path.unlink(missing_ok=True)
            else:
                temp = path.with_name(f".{path.name}.iswm.rollback.tmp")
                temp.write_bytes(previous)
                os.replace(temp, path)
        except OSError as exc:
            failures.append(f"恢复 {path} 失败：{exc}")
    return failures


def _path_key(path: Path) -> str:
    return os.path.normcase(str(path))


def execute_merge(
    request: MergeRequest,
    progress: ProgressCallback | None = None,
) -> MergeReport:
    """执行完整合并；失败时回滚本次输出和已经完成的禁用重命名。"""
    normalized = validate_merge_request(request)
    active_manifest = load_merge_manifest(normalized.root)
    if active_manifest is not None:
        raise MergeError("存在尚未恢复的合并记录，请先重新启用对应 INI")
    # 在修改模组目录前先确认管理目录可用。
    merge_manifest_path_for(normalized.root)
    _emit(progress, "正在读取参与合并的 INI…")
    sources = tuple(read_ini_file(path) for path in normalized.files)
    for source in sources:
        if not source.content:
            raise MergeError(f"INI 文件为空：{source.path}")

    master_path = normalized.root / normalized.output_name
    namespace_paths = _namespace_output_paths(
        normalized.files, normalized.character_name
    )
    output_paths = (master_path, *namespace_paths)
    if len(set(output_paths)) != len(output_paths):
        raise MergeError("输出路径发生冲突")
    source_set = set(normalized.files)
    collision = next((path for path in output_paths if path in source_set), None)
    if collision is not None:
        raise MergeError(f"输出会覆盖参与合并的源文件：{collision}")
    legacy_namespace_plan = _legacy_namespace_plan(
        normalized,
        master_path,
        namespace_paths,
    )

    disabled_pairs: list[tuple[Path, Path]] = []
    managed_sources: list[ManagedSource] = []
    for path in normalized.files:
        if normalized.keep_originals:
            managed_sources.append(ManagedSource(path, None))
            continue
        if path.name[: len(_DISABLED_PREFIX)].casefold() == _DISABLED_PREFIX.casefold():
            enabled_name = path.name[len(_DISABLED_PREFIX) :]
            if not enabled_name or enabled_name == ".ini":
                raise MergeError(f"禁用 INI 缺少可恢复的原文件名：{path}")
            source = path.with_name(enabled_name)
            if source.exists():
                raise MergeError(f"源 INI 与禁用 INI 同时存在：{source}")
            managed_sources.append(ManagedSource(source, path))
            continue
        target = path.with_name(f"{_DISABLED_PREFIX}{path.name}")
        if target.exists():
            raise MergeError(f"禁用目标已存在：{target}")
        if target in output_paths:
            raise MergeError(f"禁用目标与输出路径冲突：{target}")
        disabled_pairs.append((path, target))
        managed_sources.append(ManagedSource(path, target))

    _emit(progress, "正在生成 master 与 namespace 内容…")
    master_content = render_master_ini(
        sources,
        normalized.character_name,
        normalized.key,
        normalized.back_key,
        normalized.active_only,
    )
    namespace_contents = tuple(
        render_namespace_ini(source, normalized.character_name, index)
        for index, source in enumerate(sources)
    )

    snapshots: dict[Path, bytes | None] = {}
    selection_state_path = merge_selection_state_path_for(normalized.root)
    try:
        selection_state_snapshot = (
            selection_state_path.read_bytes()
            if selection_state_path.exists() else None
        )
    except OSError as exc:
        raise MergeError(f"无法备份合并列表状态：{exc}") from exc
    completed_renames: list[tuple[Path, Path]] = []
    try:
        for path in legacy_namespace_plan.removed_paths:
            try:
                snapshots[path] = path.read_bytes()
            except OSError as exc:
                raise MergeError(f"无法备份旧 namespace {path}: {exc}") from exc
        for path, content in zip(output_paths, (master_content, *namespace_contents)):
            try:
                snapshots[path] = path.read_bytes() if path.exists() else None
            except OSError as exc:
                raise MergeError(f"无法备份既有输出 {path}: {exc}") from exc
            _emit(progress, f"正在写入：{path}")
            _atomic_write(path, content)
        for path in legacy_namespace_plan.removed_paths:
            _emit(progress, f"正在移除旧 namespace：{path}")
            try:
                path.unlink()
            except OSError as exc:
                raise MergeError(f"移除旧 namespace 失败 {path}: {exc}") from exc

        for source, target in disabled_pairs:
            _emit(progress, f"正在禁用：{source}")
            try:
                source.rename(target)
            except OSError as exc:
                raise MergeError(f"禁用失败 {source}: {exc}") from exc
            completed_renames.append((source, target))

        migrate_merge_selection_paths(
            normalized.root,
            completed_renames,
            generated_master_path=master_path,
        )
        manifest_path = _save_merge_manifest(
            normalized.root,
            master_path,
            tuple(managed_sources),
            namespace_paths,
            namespace_contents,
        )
    except Exception as exc:
        rollback_failures: list[str] = []
        for source, target in reversed(completed_renames):
            try:
                target.rename(source)
            except OSError as rollback_exc:
                rollback_failures.append(f"恢复 {source} 失败：{rollback_exc}")
        rollback_failures.extend(_restore_outputs(snapshots))
        rollback_failures.extend(
            _restore_outputs({selection_state_path: selection_state_snapshot})
        )
        detail = f"；回滚异常：{'；'.join(rollback_failures)}" if rollback_failures else ""
        if isinstance(exc, MergeError):
            raise MergeError(f"{exc}{detail}") from exc
        raise MergeError(f"合并失败：{exc}{detail}") from exc

    _emit(progress, "合并完成。")
    return MergeReport(
        master_path=master_path,
        namespace_paths=namespace_paths,
        disabled_paths=tuple(target for _source, target in disabled_pairs),
        manifest_path=manifest_path,
        replaced_namespace_paths=legacy_namespace_plan.replaced_paths,
        removed_legacy_namespace_paths=legacy_namespace_plan.removed_paths,
    )


def restore_managed_merge(
    manifest: MergeManifest,
    progress: ProgressCallback | None = None,
) -> EnableReport:
    """按落盘清单删除本次 namespace，并恢复对应源 INI。"""
    namespace_snapshots: dict[Path, bytes] = {}
    for managed in manifest.namespaces:
        path = managed.path
        if not path.exists():
            continue
        if not path.is_file():
            raise MergeError(f"受管 namespace 路径不是文件：{path}")
        try:
            content = path.read_bytes()
        except OSError as exc:
            raise MergeError(f"无法读取受管 namespace：{path}: {exc}") from exc
        if hashlib.sha256(content).hexdigest() != managed.sha256:
            raise MergeError(f"受管 namespace 已被外部修改，拒绝删除：{path}")
        namespace_snapshots[path] = content

    rename_pairs: list[tuple[Path, Path]] = []
    for managed in manifest.sources:
        source = managed.source_path
        disabled = managed.disabled_path
        if disabled is None:
            if not source.is_file():
                raise MergeError(f"对应源 INI 不存在：{source}")
            continue
        source_exists = source.exists()
        disabled_exists = disabled.exists()
        if source_exists and disabled_exists:
            raise MergeError(f"源 INI 与禁用 INI 同时存在：{source}")
        if source_exists:
            if not source.is_file():
                raise MergeError(f"对应源 INI 路径不是文件：{source}")
            continue
        if not disabled_exists:
            raise MergeError(f"对应禁用 INI 不存在：{disabled}")
        if not disabled.is_file():
            raise MergeError(f"对应禁用 INI 路径不是文件：{disabled}")
        rename_pairs.append((disabled, source))

    selection_state_path = merge_selection_state_path_for(manifest.root)
    try:
        selection_state_snapshot = (
            selection_state_path.read_bytes()
            if selection_state_path.exists() else None
        )
    except OSError as exc:
        raise MergeError(f"无法备份合并列表状态：{exc}") from exc

    deleted: list[Path] = []
    completed_renames: list[tuple[Path, Path]] = []
    try:
        for path in namespace_snapshots:
            _emit(progress, f"正在删除受管 namespace：{path}")
            try:
                path.unlink()
            except OSError as exc:
                raise MergeError(f"删除受管 namespace 失败 {path}: {exc}") from exc
            deleted.append(path)
        for disabled, source in rename_pairs:
            _emit(progress, f"正在重新启用：{disabled}")
            try:
                disabled.rename(source)
            except OSError as exc:
                raise MergeError(f"重新启用失败 {disabled}: {exc}") from exc
            completed_renames.append((disabled, source))
        migrate_merge_selection_paths(manifest.root, completed_renames)
        try:
            manifest.file_path.unlink()
        except OSError as exc:
            raise MergeError(f"删除合并管理文件失败：{exc}") from exc
    except MergeError as exc:
        failures: list[str] = []
        for disabled, source in reversed(completed_renames):
            try:
                source.rename(disabled)
            except OSError as rollback_exc:
                failures.append(f"恢复 {disabled} 失败：{rollback_exc}")
        for path in reversed(deleted):
            try:
                _atomic_write_bytes(path, namespace_snapshots[path])
            except MergeError as rollback_exc:
                failures.append(str(rollback_exc))
        failures.extend(
            _restore_outputs({selection_state_path: selection_state_snapshot})
        )
        detail = f"；回滚异常：{'；'.join(failures)}" if failures else ""
        raise MergeError(f"{exc}{detail}") from exc

    _emit(progress, "受管合并恢复完成。")
    return EnableReport(
        renamed_paths=tuple(completed_renames),
        deleted_namespace_paths=tuple(deleted),
        managed=True,
    )


def disable_ini_file(
    root: str | Path,
    path: str | Path,
) -> IniDisableReport:
    """给单个源 INI 精确添加 DISABLED 前缀，并同步持久化列表状态。"""
    base = Path(root).expanduser().resolve()
    source = Path(path).expanduser().resolve()
    if not base.is_dir():
        raise MergeError(f"目录不存在：{base}")
    _relative_path(base, source)
    if load_merge_manifest(base) is not None:
        raise MergeError("存在尚未恢复的合并记录，请先恢复对应 INI 再手动禁用")
    if not source.is_file() or source.suffix.casefold() != ".ini":
        raise MergeError(f"INI 文件不存在：{source}")
    if source.name[: len(_DISABLED_PREFIX)].casefold() == _DISABLED_PREFIX.casefold():
        raise MergeError(f"INI 已经处于禁用状态：{source}")
    target = source.with_name(f"{_DISABLED_PREFIX}{source.name}")
    if target.exists():
        raise MergeError(f"禁用目标已存在：{target}")

    selection_state_path = merge_selection_state_path_for(base)
    try:
        selection_state_snapshot = (
            selection_state_path.read_bytes()
            if selection_state_path.exists() else None
        )
    except OSError as exc:
        raise MergeError(f"无法备份合并列表状态：{exc}") from exc

    try:
        source.rename(target)
        migrate_merge_selection_paths(base, ((source, target),))
    except (OSError, MergeError) as exc:
        failures: list[str] = []
        if target.exists() and not source.exists():
            try:
                target.rename(source)
            except OSError as rollback_exc:
                failures.append(f"恢复 {source} 失败：{rollback_exc}")
        failures.extend(
            _restore_outputs({selection_state_path: selection_state_snapshot})
        )
        detail = f"；回滚异常：{'；'.join(failures)}" if failures else ""
        if isinstance(exc, MergeError):
            raise MergeError(f"{exc}{detail}") from exc
        raise MergeError(f"禁用 INI 失败 {source}: {exc}{detail}") from exc
    return IniDisableReport(source, target)


def plan_remove_directory_prefix(
    root: str | Path,
    prefix: str,
) -> list[tuple[Path, Path]]:
    """生成一级子目录的前缀移除计划，不递归处理更深目录。"""
    base = Path(root).expanduser().resolve()
    if not base.is_dir():
        raise MergeError(f"目录不存在：{base}")
    if load_merge_manifest(base) is not None:
        raise MergeError("存在尚未恢复的合并记录，请先恢复对应 INI 再重命名目录")
    normalized_prefix = prefix.strip()
    if not normalized_prefix:
        raise MergeError("目录前缀不能为空")

    try:
        subdirs = sorted(
            (item for item in base.iterdir() if item.is_dir()),
            key=lambda item: item.name.casefold(),
        )
    except OSError as exc:
        raise MergeError(f"无法读取目录：{exc}") from exc

    planned: list[tuple[Path, Path]] = []
    prefix_length = len(normalized_prefix)
    prefix_key = normalized_prefix.casefold()
    for source in subdirs:
        if source.name[:prefix_length].casefold() != prefix_key:
            continue
        new_name = source.name[prefix_length:]
        if not new_name:
            raise MergeError(f"移除前缀后目录名为空：{source}")
        planned.append((source, base / new_name))
    return planned


def remove_directory_prefix(
    root: str | Path,
    prefix: str,
    progress: ProgressCallback | None = None,
) -> DirectoryPrefixReport:
    """批量移除一级子目录前缀；冲突或失败时不留下部分重命名。"""
    base = Path(root).expanduser().resolve()
    planned = plan_remove_directory_prefix(base, prefix)
    destinations: set[Path] = set()
    for source, target in planned:
        if target in destinations:
            raise MergeError(f"多个目录会重命名到同一路径：{target}")
        if target.exists() and target != source:
            raise MergeError(f"目录重命名目标已存在：{target}")
        destinations.add(target)

    selection_state_path = merge_selection_state_path_for(base)
    try:
        selection_state_snapshot = (
            selection_state_path.read_bytes()
            if selection_state_path.exists() else None
        )
    except OSError as exc:
        raise MergeError(f"无法备份合并列表状态：{exc}") from exc

    completed: list[tuple[Path, Path]] = []
    try:
        for source, target in planned:
            _emit(progress, f"正在移除目录前缀：{source}")
            try:
                source.rename(target)
            except OSError as exc:
                raise MergeError(f"目录重命名失败 {source}: {exc}") from exc
            completed.append((source, target))
        migrate_merge_selection_paths(base, completed)
    except MergeError as exc:
        failures: list[str] = []
        for source, target in reversed(completed):
            try:
                target.rename(source)
            except OSError as rollback_exc:
                failures.append(f"恢复 {source} 失败：{rollback_exc}")
        failures.extend(
            _restore_outputs({selection_state_path: selection_state_snapshot})
        )
        detail = f"；回滚异常：{'；'.join(failures)}" if failures else ""
        raise MergeError(f"{exc}{detail}") from exc

    _emit(progress, "目录前缀移除完成。")
    return DirectoryPrefixReport(tuple(completed))


def plan_enable_ini(root: str | Path) -> list[tuple[Path, Path]]:
    """复刻源脚本的分支规则，生成重新启用重命名计划。"""
    base = Path(root).expanduser().resolve()
    if not base.is_dir():
        raise MergeError(f"目录不存在：{base}")
    try:
        subdirs = sorted(
            (item for item in base.iterdir() if item.is_dir()),
            key=lambda item: item.name.casefold(),
        )
    except OSError as exc:
        raise MergeError(f"无法读取目录：{exc}") from exc

    planned: list[tuple[Path, Path]] = []
    try:
        root_ini_files = sorted(
            (
                item
                for item in base.iterdir()
                if item.is_file() and item.suffix.casefold() == ".ini"
            ),
            key=lambda item: item.name.casefold(),
        )
    except OSError as exc:
        raise MergeError(f"无法读取目录：{exc}") from exc
    for source in root_ini_files:
        if "disabled" not in source.name.casefold():
            continue
        new_name = _DISABLED_RE.sub("", source.name)
        if not new_name:
            raise MergeError(f"无法为禁用文件生成有效名称：{source}")
        planned.append((source, base / new_name))

    for subdir in subdirs:
        for current, dirs, files in os.walk(subdir, topdown=True):
            dirs.sort(key=str.casefold)
            files.sort(key=str.casefold)
            ini_files = [name for name in files if name.casefold().endswith(".ini")]
            if not ini_files:
                continue
            current_path = Path(current)
            for filename in ini_files:
                if "disabled" not in filename.casefold():
                    continue
                source = current_path / filename
                new_name = _DISABLED_RE.sub("", filename)
                if not new_name:
                    raise MergeError(f"无法为禁用文件生成有效名称：{source}")
                planned.append((source, current_path / new_name))
            dirs[:] = []
    return planned


def enable_disabled_ini(
    root: str | Path,
    progress: ProgressCallback | None = None,
) -> EnableReport:
    """优先恢复落盘管理的合并；无清单时沿用旧版模糊启用规则。"""
    base = Path(root).expanduser().resolve()
    manifest = load_merge_manifest(base)
    if manifest is not None:
        return restore_managed_merge(manifest, progress)
    planned = plan_enable_ini(base)
    destinations: set[Path] = set()
    for source, target in planned:
        if target in destinations:
            raise MergeError(f"多个禁用文件会恢复到同一路径：{target}")
        if target.exists() and target != source:
            raise MergeError(f"重新启用目标已存在：{target}")
        destinations.add(target)

    selection_state_path = merge_selection_state_path_for(base)
    try:
        selection_state_snapshot = (
            selection_state_path.read_bytes()
            if selection_state_path.exists() else None
        )
    except OSError as exc:
        raise MergeError(f"无法备份合并列表状态：{exc}") from exc

    completed: list[tuple[Path, Path]] = []
    try:
        for source, target in planned:
            _emit(progress, f"正在重新启用：{source}")
            try:
                source.rename(target)
            except OSError as exc:
                raise MergeError(f"重新启用失败 {source}: {exc}") from exc
            completed.append((source, target))
        migrate_merge_selection_paths(base, completed)
    except MergeError as exc:
        failures: list[str] = []
        for source, target in reversed(completed):
            try:
                target.rename(source)
            except OSError as rollback_exc:
                failures.append(f"恢复 {source} 失败：{rollback_exc}")
        failures.extend(
            _restore_outputs({selection_state_path: selection_state_snapshot})
        )
        detail = f"；回滚异常：{'；'.join(failures)}" if failures else ""
        raise MergeError(f"{exc}{detail}") from exc

    _emit(progress, "重新启用完成。")
    return EnableReport(tuple(completed))


# ============================================================================
# Mod Merger v2 — 原子 Mod 单元收敛、接管快照、3 态处置与零重复多 INI 档位编译
# ============================================================================

Disposition = Literal["switch", "disable", "standalone"]
AddonMode = Literal["bundle", "disable", "standalone"]
UnitIntegrity = Literal["single", "compressed", "multi2d", "unpackable1d"]
UnitKind = Literal["outfit", "companion"]
DetectedMergeKind = Literal[
    "clean",
    "iswm_managed",
    "third_party_namespace",
    "third_party_inline",
    "disabled_inline",
]
DiskOpKind = Literal[
    "write_master",
    "write_namespace",
    "delete_namespace",
    "disable_source",
    "enable_source",
    "archive_legacy",
    "keep_standalone",
]

_RESOURCE_REPLACING_LINE_RE = re.compile(
    r"^(?:"
    r"vb[0-9]+\s*=|"
    r"ib\s*=|"
    r"draw(?:indexed)?\s*=|"
    r"this\s*=|"
    r"(?:ps|vs|cs)-t[0-9]+\s*=|"
    r"resource\\(?:zzmi|gimi|srmi|hi3)\\[^\s=]+\s*="
    r")",
    re.IGNORECASE,
)
_NS_DECLARATION_RE = re.compile(
    r"^\s*namespace\s*=\s*(.+?)\s*$",
    re.IGNORECASE,
)
_NS_INDEXED_VALUE_RE = re.compile(
    r"^(.+)\\([0-9]+)$",
)
_CMDLIST_RUN_RE = re.compile(
    r"^\s*run\s*=\s*CommandList\\([^\\\r\n]+)\\([0-9]+)\\([^\r\n;]+)",
    re.IGNORECASE,
)
_SWAP_CONDITION_RE = re.compile(
    r"^\s*(?:if|elif|else\s+if)\s+\$swap\w*\s*==\s*[0-9]+",
    re.IGNORECASE,
)
_PRESENT_MATH_RE = re.compile(
    r"^\s*\$[a-zA-Z_]\w*\s*=\s*.*\$[a-zA-Z_]\w*\s*[+\-*]",
)
_INDEXED_RESOURCE_SEC_RE = re.compile(r"^\[Resource[^\]]*\.[0-9]+\]$", re.IGNORECASE)
_TAKEOVER_SNAPSHOT_VERSION = 1


@dataclass(frozen=True)
class AssetCheckResult:
    """单个 INI 内全部 `[Resource*]` `filename =` 资产存在性检查结果。"""

    total_refs: int
    missing_refs: int
    missing_paths: tuple[str, ...]

    @property
    def intact(self) -> bool:
        return self.missing_refs == 0


@dataclass(frozen=True)
class ChildVariantInfo:
    """被内联合并包收敛的内部子变体 INI。"""

    path: Path
    rel_path: str
    name: str
    originally_disabled: bool
    assets: AssetCheckResult

    @property
    def is_intact(self) -> bool:
        return self.assets.intact


@dataclass(frozen=True)
class AddonItem:
    """隶属某个 Mod 单元子目录的附属插件/配件/图标 INI。"""

    id: str
    name: str
    ini_path: Path
    rel_path: str
    originally_disabled: bool
    absorbed: bool
    absorbed_reason: str
    shared_namespace: str | None
    is_merged_pack: bool
    internal_children: tuple[ChildVariantInfo, ...]
    assets: AssetCheckResult
    default_mode: AddonMode


@dataclass(frozen=True)
class ModUnit:
    """收敛后的原子 Mod 单元（单 INI、完整压缩包、多键 2D 包或可拆 1D 包）。"""

    id: str
    name: str
    folder: Path
    body_ini: Path
    rel_body_path: str
    kind: UnitKind
    cluster_id: int
    integrity: UnitIntegrity
    can_unpack: bool
    unpack_warning: str
    originally_disabled: bool
    custom_namespace: str | None
    key_count: int
    assets: AssetCheckResult
    internal_children: tuple[ChildVariantInfo, ...]
    addons: tuple[AddonItem, ...]
    resource_hashes: frozenset[str]
    default_disposition: Disposition
    source_namespace_sidecar: Path | None = None
    source_slot_index: int | None = None
    unpacked_from_unit_id: str | None = None


@dataclass(frozen=True)
class DetectedMergeInfo:
    """目录根部检测到的既有合并状态（ISWM 受管 / 第三方 namespace / 内联）。"""

    kind: DetectedMergeKind
    master_path: Path | None = None
    character_name: str = ""
    key: str = ""
    back_key: str = ""
    active_only: bool = True
    slot_count: int = 0
    namespace_files: tuple[Path, ...] = ()
    manifest_version: int = 0
    has_takeover_snapshot: bool = False
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class MergeSlotSpec:
    """全局 `$swapvar` 档位定义：支持单单元或多单元组合进同一档位。"""

    label: str
    unit_ids: tuple[str, ...]


@dataclass(frozen=True)
class MergeConfigV2:
    """v2 合并输出与按键配置。"""

    output_name: str = "merged.ini"
    character_name: str = ""
    key: str = "VK_RIGHT"
    back_key: str = ""
    keep_originals: bool = False
    active_only: bool = True


@dataclass(frozen=True)
class DirectoryInspection:
    """目录勘察快照：用于 UI 渲染与 v2 预演/执行。"""

    root: Path
    detected: DetectedMergeInfo
    units: tuple[ModUnit, ...]
    suggested_config: MergeConfigV2
    suggested_slots: tuple[MergeSlotSpec, ...]
    suggested_dispositions: dict[str, Disposition]
    suggested_addon_modes: dict[str, AddonMode]
    unpacked_unit_ids: tuple[str, ...] = ()
    ignored_artifacts: tuple[Path, ...] = ()
    unpacked_masters: tuple[Path, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class MergePlanV2:
    """用户确认前的完整 v2 合并计划。"""

    root: Path
    config: MergeConfigV2
    slots: tuple[MergeSlotSpec, ...]
    unit_dispositions: dict[str, Disposition]
    addon_modes: dict[str, AddonMode]
    unpacked_unit_ids: tuple[str, ...] = ()
    takeover_master: bool = True


@dataclass(frozen=True)
class DiskOperationPreview:
    """干跑预演中的单条磁盘变更说明。"""

    kind: DiskOpKind
    path: Path
    target_path: Path | None = None
    detail: str = ""


@dataclass(frozen=True)
class MergePreviewResult:
    """执行前的完整校验结果与磁盘操作预演。"""

    valid: bool
    errors: tuple[str, ...]
    warnings: tuple[str, ...]
    operations: tuple[DiskOperationPreview, ...]
    master_path: Path | None
    slot_summary: tuple[tuple[int, str, tuple[Path, ...]], ...]
    namespace_count: int
    disable_count: int
    enable_count: int
    standalone_count: int
    archive_count: int
    master_ini_snippet: str = ""


@dataclass(frozen=True)
class ManagedSourceV2:
    source_path: Path
    disabled_path: Path | None
    originally_disabled: bool
    role: Literal["switch", "disable", "standalone"]


@dataclass(frozen=True)
class MergeManifestV2:
    file_path: Path
    root: Path
    master_path: Path
    master_sha256: str
    config: MergeConfigV2
    slots: tuple[MergeSlotSpec, ...]
    unit_dispositions: dict[str, Disposition]
    addon_modes: dict[str, AddonMode]
    unpacked_unit_ids: tuple[str, ...]
    sources: tuple[ManagedSourceV2, ...]
    namespaces: tuple[ManagedNamespace, ...]
    saved_at: str
    takeover_snapshot_id: str | None = None
    format_version: int = MERGE_MANIFEST_VERSION


@dataclass(frozen=True)
class MergeV2Result:
    master_path: Path
    namespace_paths: tuple[Path, ...]
    disabled_paths: tuple[Path, ...]
    enabled_paths: tuple[Path, ...]
    removed_namespace_paths: tuple[Path, ...]
    archived_paths: tuple[Path, ...]
    manifest_path: Path
    takeover_snapshot_id: str | None = None


@dataclass(frozen=True)
class RestoreResult:
    mode: Literal["rollback_takeover", "split_enable_all"]
    deleted_files: tuple[Path, ...]
    restored_files: tuple[Path, ...]
    renamed_paths: tuple[tuple[Path, Path], ...]
    kept_disabled_paths: tuple[Path, ...]


# ---- 路径与名称辅助 ----

def _resolve_manifests_dir(project_root: Path | None = None) -> Path:
    root = (
        Path(project_root).expanduser().resolve()
        if project_root is not None
        else _merge_project_root()
    )
    target = root / "merges"
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MergeError(f"无法创建合并管理目录：{exc}") from exc
    return target


def _manifest_path_for(root: Path, project_root: Path | None = None) -> Path:
    base = root.expanduser().resolve()
    stem = base.name or "root"
    return _resolve_manifests_dir(project_root) / f"{stem}-{_path_hash(base)}.iswm.merge.json"


def _snapshot_id_for(root: Path) -> str:
    base = root.expanduser().resolve()
    stem = base.name or "root"
    return f"{stem}-{_path_hash(base)}"


def _snapshot_dir_for(
    root: Path,
    *,
    snapshot_id: str | None = None,
    project_root: Path | None = None,
) -> Path:
    sid = snapshot_id or _snapshot_id_for(root)
    return _resolve_manifests_dir(project_root) / "snapshots" / sid


def _is_disabled_filename(name: str) -> bool:
    return name[: len(_DISABLED_PREFIX)].casefold() == _DISABLED_PREFIX.casefold()


def _strip_disabled_prefix(name: str) -> str:
    if _is_disabled_filename(name):
        return name[len(_DISABLED_PREFIX) :]
    return name


def _ensure_disabled_name(name: str) -> str:
    return name if _is_disabled_filename(name) else f"{_DISABLED_PREFIX}{name}"


def _canonical_rel_key(rel_path: str) -> str:
    """忽略文件名 DISABLED 前缀与大小写的相对路径规范键，用于跨启用/禁用态匹配。"""
    p = Path(rel_path.replace("\\", "/"))
    stripped = _strip_disabled_prefix(p.name)
    parent = p.parent.as_posix()
    joined = stripped if parent in ("", ".") else f"{parent}/{stripped}"
    return joined.casefold()


def _is_within(path: Path, folder: Path) -> bool:
    try:
        path.resolve().relative_to(folder.resolve())
        return True
    except ValueError:
        return False


def _clean_filename_value(raw_value: str, base_dir: Path) -> str:
    text = raw_value.strip().strip('"').strip("'").strip()
    if not text:
        return ""
    norm = text.replace("\\", "/")
    if (base_dir / norm).exists():
        return text
    if ";" in text:
        before_comment = text.split(";", 1)[0].strip().strip('"').strip("'").strip()
        if before_comment:
            return before_comment
    return text


# ---- 1. 资产完整性、Override Hash 与 Namespace 辅助 ----

def _extract_resource_filenames(content: str, base_dir: Path) -> list[str]:
    refs: list[str] = []
    in_resource = False
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(";"):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            sec = stripped[1:-1].strip()
            in_resource = sec.casefold().startswith("resource")
            continue
        if in_resource and "=" in stripped:
            key, value = stripped.split("=", 1)
            if key.strip().casefold() == "filename":
                cleaned = _clean_filename_value(value, base_dir)
                if cleaned:
                    refs.append(cleaned)
    return refs


def check_ini_assets(
    ini_path: str | Path,
    *,
    content: str | None = None,
) -> AssetCheckResult:
    """检查 INI 内全部 `[Resource*]` `filename =` 相对资产文件是否存在于磁盘。"""
    target = Path(ini_path).expanduser().resolve()
    text = content if content is not None else read_ini_file(target).content
    base_dir = target.parent
    refs = _extract_resource_filenames(text, base_dir)
    missing: list[str] = []
    seen_missing: set[str] = set()
    missing_count = 0
    for ref in refs:
        rel_norm = ref.replace("\\", "/")
        candidate = base_dir / rel_norm
        if not candidate.exists():
            missing_count += 1
            key = rel_norm.casefold()
            if key not in seen_missing:
                seen_missing.add(key)
                missing.append(ref)
    return AssetCheckResult(
        total_refs=len(refs),
        missing_refs=missing_count,
        missing_paths=tuple(missing),
    )


def _resource_referenced_paths(ini_path: Path, content: str) -> tuple[Path, ...]:
    base_dir = ini_path.parent
    out: list[Path] = []
    for ref in _extract_resource_filenames(content, base_dir):
        try:
            out.append((base_dir / ref.replace("\\", "/")).resolve())
        except OSError:
            continue
    return tuple(out)


_GENERIC_PART_NAMES = frozenset(
    {
        "position",
        "blend",
        "texcoord",
        "head",
        "body",
        "dress",
        "extra",
        "hair",
        "face",
        "ib",
        "vb",
        "normal",
        "diffuse",
        "light",
        "lightmap",
        "shadow",
        "unknown",
        "component",
    }
)
_LOWER_PART_PREFIX_RE = re.compile(
    r"^\[TextureOverride([A-Za-z0-9_]+?)(?:Position|Blend|Texcoord|Head|Body|Dress|Extra|Hair|Face|IB)\b",
    re.IGNORECASE,
)


def _infer_character_name_v2(
    content: str,
    *,
    custom_namespace: str | None = None,
) -> str:
    """v2 角色名推导：优先有效 TextureOverride 角色名，遇到 Position/Body 等部件词时回退到自定义 namespace 或小写前缀。"""
    v1_name = extract_character_name(content)
    if v1_name and v1_name.casefold() not in _GENERIC_PART_NAMES:
        return v1_name
    if custom_namespace:
        root_seg = custom_namespace.split("\\", 1)[0].strip()
        cleaned = re.sub(r"[^A-Za-z0-9_\-]", "", root_seg)
        if cleaned and cleaned.casefold() not in _GENERIC_PART_NAMES:
            return cleaned
    for line in content.splitlines():
        m = _LOWER_PART_PREFIX_RE.match(line.strip())
        if m:
            prefix = m.group(1).strip("_")
            if prefix and prefix.casefold() not in _GENERIC_PART_NAMES:
                return prefix[:1].upper() + prefix[1:]
    return v1_name


def _extract_hashes_from_content(
    content: str,
    *,
    resource_replacing_only: bool,
) -> set[str]:
    hashes: set[str] = set()
    if not resource_replacing_only:
        in_override = False
        for line in content.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith(";"):
                continue
            if stripped.startswith("[") and stripped.endswith("]"):
                sec = stripped[1:-1].strip()
                in_override = sec.casefold().startswith(_OVERRIDE_PREFIXES)
                continue
            if not in_override or "=" not in stripped:
                continue
            key, value = stripped.split("=", 1)
            if key.strip().casefold() == "hash":
                hval = value.split(";", 1)[0].strip().casefold()
                if hval:
                    hashes.add(hval)
        return hashes

    # 资源替换型提取：同时追踪文件内本地 [CommandList*] 的间接资源替换（兼容经典内联合并包），
    # 而不把跨 namespace 的外部纯 FX 钩子（如 run = CommandList\RabbitFX\Run）误判为资源替换。
    overrides: list[tuple[list[str], bool, set[str]]] = []
    cmd_direct: dict[str, bool] = {}
    cmd_calls: dict[str, set[str]] = {}

    cur_kind = ""  # "override" | "cmd" | ""
    cur_sec_low = ""
    sec_hashes: list[str] = []
    sec_direct = False
    sec_calls: set[str] = set()

    def flush() -> None:
        if cur_kind == "override" and sec_hashes:
            overrides.append((list(sec_hashes), sec_direct, set(sec_calls)))
        elif cur_kind == "cmd" and cur_sec_low:
            cmd_direct[cur_sec_low] = cmd_direct.get(cur_sec_low, False) or sec_direct
            cmd_calls.setdefault(cur_sec_low, set()).update(sec_calls)

    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(";"):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            flush()
            sec = stripped[1:-1].strip()
            sec_low = sec.casefold()
            sec_hashes = []
            sec_direct = False
            sec_calls = set()
            if sec_low.startswith(_OVERRIDE_PREFIXES):
                cur_kind = "override"
                cur_sec_low = sec_low
            elif sec_low.startswith("commandlist"):
                cur_kind = "cmd"
                cur_sec_low = sec_low
            else:
                cur_kind = ""
                cur_sec_low = ""
            continue
        if not cur_kind:
            continue
        if "=" in stripped:
            key, value = stripped.split("=", 1)
            k_low = key.strip().casefold()
            if cur_kind == "override" and k_low == "hash":
                hval = value.split(";", 1)[0].strip().casefold()
                if hval:
                    sec_hashes.append(hval)
                continue
            if k_low == "run":
                target = value.split(";", 1)[0].strip().casefold()
                if target and "\\" not in target:
                    sec_calls.add(target)
                continue
        if not sec_direct and _RESOURCE_REPLACING_LINE_RE.match(stripped):
            sec_direct = True
    flush()

    replacing_cmds: set[str] = {name for name, flag in cmd_direct.items() if flag}
    changed = True
    while changed:
        changed = False
        for name, callees in cmd_calls.items():
            if name in replacing_cmds:
                continue
            if callees & replacing_cmds:
                replacing_cmds.add(name)
                changed = True

    for ov_hashes, direct, callees in overrides:
        if direct or (callees & replacing_cmds):
            hashes.update(ov_hashes)
    return hashes


def extract_resource_override_hashes(
    ini_path: str | Path,
    *,
    content: str | None = None,
) -> set[str]:
    """提取所有资源替换类 Override 节的 hash（忽略仅挂 run/RabbitFX 的纯 FX 钩子）。"""
    text = (
        content
        if content is not None
        else read_ini_file(Path(ini_path).expanduser().resolve()).content
    )
    return _extract_hashes_from_content(text, resource_replacing_only=True)


def extract_all_override_hashes(
    ini_path: str | Path,
    *,
    content: str | None = None,
) -> set[str]:
    """提取所有 `[TextureOverride*]` / `[ShaderOverride*]` 节的 hash。"""
    text = (
        content
        if content is not None
        else read_ini_file(Path(ini_path).expanduser().resolve()).content
    )
    return _extract_hashes_from_content(text, resource_replacing_only=False)


def extract_custom_namespace(
    ini_path: str | Path,
    *,
    content: str | None = None,
) -> str | None:
    """提取首个 `[Section]` 之前的顶层 `namespace = ...` 声明。"""
    text = (
        content
        if content is not None
        else read_ini_file(Path(ini_path).expanduser().resolve()).content
    )
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(";"):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            break
        match = _NS_DECLARATION_RE.match(stripped)
        if match:
            val = match.group(1).split(";", 1)[0].strip()
            return val or None
    return None


# ---- INI 结构解析内部辅助 ----

@dataclass(frozen=True)
class _ParsedMasterMeta:
    is_namespace_dispatcher: bool
    is_inline_merged: bool
    character_name: str
    key: str
    back_key: str
    active_only: bool
    key_count: int
    has_present_math: bool
    custom_namespace: str | None
    merged_mod_entries: tuple[str, ...]
    dispatch_indices: tuple[int, ...]
    dispatch_sections: dict[int, frozenset[str]]


def _parse_merged_mod_header(content: str) -> tuple[str, ...]:
    for line in content.splitlines()[:20]:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            break
        if stripped.casefold().startswith("; merged mod:"):
            payload = stripped.split(":", 1)[1].strip()
            if not payload:
                return ()
            parts = [p.strip() for p in payload.split(",") if p.strip()]
            return tuple(parts)
    return ()


def _inspect_ini_structure(content: str) -> _ParsedMasterMeta:
    custom_ns = extract_custom_namespace(Path("."), content=content)
    merged_entries = _parse_merged_mod_header(content)

    key_count = 0
    first_key = ""
    first_back = ""
    swap_key = ""
    swap_back = ""
    has_active_cond = False
    has_present_active = False
    has_present_math = False
    has_swap_cond = False
    has_indexed_resource = False

    dispatch_chars: dict[str, str] = {}
    dispatch_sections: dict[int, set[str]] = {}

    cur_sec_kind = ""
    cur_key_is_swap = False
    cur_key_val = ""
    cur_back_val = ""
    cur_cond_active = False

    def flush_key_sec() -> None:
        nonlocal first_key, first_back, swap_key, swap_back, has_active_cond
        if cur_sec_kind != "key":
            return
        if cur_key_val and not first_key:
            first_key = cur_key_val
            first_back = cur_back_val
        if cur_key_is_swap and cur_key_val and not swap_key:
            swap_key = cur_key_val
            swap_back = cur_back_val
        if cur_cond_active:
            has_active_cond = True

    for raw_line in content.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith(";"):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            flush_key_sec()
            sec = stripped[1:-1].strip()
            sec_low = sec.casefold()
            if _INDEXED_RESOURCE_SEC_RE.match(stripped):
                has_indexed_resource = True
            if sec_low.startswith("key"):
                key_count += 1
                cur_sec_kind = "key"
                cur_key_is_swap = "swap" in sec_low
                cur_key_val = ""
                cur_back_val = ""
                cur_cond_active = False
            elif sec_low == "present":
                cur_sec_kind = "present"
            elif sec_low.startswith(_OVERRIDE_PREFIXES):
                cur_sec_kind = "override"
            else:
                cur_sec_kind = "other"
            continue

        if cur_sec_kind == "key" and "=" in stripped:
            k, v = stripped.split("=", 1)
            k_low = k.strip().casefold()
            v_clean = v.split(";", 1)[0].strip()
            if k_low == "key":
                cur_key_val = v_clean
            elif k_low == "back":
                cur_back_val = v_clean
            elif k_low == "condition" and "$active" in v_clean.casefold():
                cur_cond_active = True
            elif k_low.startswith("$swap"):
                cur_key_is_swap = True
        elif cur_sec_kind == "present":
            low = stripped.casefold()
            if "post" in low and "$active" in low:
                has_present_active = True
            if _PRESENT_MATH_RE.match(stripped):
                has_present_math = True
        elif cur_sec_kind == "override":
            if _SWAP_CONDITION_RE.match(stripped):
                has_swap_cond = True
            m_run = _CMDLIST_RUN_RE.match(stripped)
            if m_run:
                ch = m_run.group(1).strip()
                idx = int(m_run.group(2))
                sec_target = m_run.group(3).strip()
                dispatch_chars.setdefault(ch.casefold(), ch)
                dispatch_sections.setdefault(idx, set()).add(sec_target.casefold())
    flush_key_sec()

    single_char = (
        next(iter(dispatch_chars.values())) if len(dispatch_chars) == 1 else ""
    )
    is_ns_dispatcher = bool(single_char and dispatch_sections and key_count >= 1)
    is_inline_merged = (not is_ns_dispatcher) and bool(
        (merged_entries and (has_swap_cond or key_count >= 1 or has_indexed_resource))
        or (has_swap_cond and has_indexed_resource and key_count >= 1)
    )
    chosen_key = swap_key or first_key
    chosen_back = swap_back if swap_key else first_back
    active_only = has_active_cond or has_present_active

    return _ParsedMasterMeta(
        is_namespace_dispatcher=is_ns_dispatcher,
        is_inline_merged=is_inline_merged,
        character_name=single_char
        or _infer_character_name_v2(content, custom_namespace=custom_ns),
        key=chosen_key,
        back_key=chosen_back,
        active_only=active_only,
        key_count=key_count,
        has_present_math=has_present_math,
        custom_namespace=custom_ns,
        merged_mod_entries=merged_entries,
        dispatch_indices=tuple(sorted(dispatch_sections.keys())),
        dispatch_sections={
            idx: frozenset(names) for idx, names in dispatch_sections.items()
        },
    )


def _override_section_names(content: str) -> set[str]:
    names: set[str] = set()
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            sec = stripped[1:-1].strip()
            if sec.casefold().startswith(_OVERRIDE_PREFIXES):
                names.add(sec.casefold())
    return names


def _commandlist_override_targets(content: str) -> set[str]:
    names: set[str] = set()
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            sec = stripped[1:-1].strip()
            if sec.casefold().startswith("commandlist"):
                suffix = sec[len("CommandList") :]
                if suffix.casefold().startswith(_OVERRIDE_PREFIXES):
                    names.add(suffix.casefold())
    return names


# ---- Manifest v2 读写与快照辅助 ----

def load_merge_manifest_v2(
    root: str | Path,
    *,
    project_root: Path | None = None,
) -> MergeManifestV2 | None:
    """加载活动合并清单（同时兼容 v1 与 v2 格式）。"""
    base = Path(root).expanduser().resolve()
    target = _manifest_path_for(base, project_root)
    if not target.exists():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MergeError(f"合并管理文件损坏：{target}") from exc
    if not isinstance(data, dict):
        raise MergeError(f"不支持的合并管理文件：{target}")
    ver = data.get("format_version")
    if ver not in (MERGE_MANIFEST_V1, MERGE_MANIFEST_VERSION):
        raise MergeError(f"不支持的合并管理文件：{target}")
    recorded_root = Path(str(data.get("root_path", ""))).expanduser().resolve()
    if os.path.normcase(str(recorded_root)) != os.path.normcase(str(base)):
        raise MergeError(f"合并管理文件与当前目录不匹配：{target}")

    master_path = _managed_path(base, data.get("master"), "master")
    sources_raw = data.get("sources")
    namespaces_raw = data.get("namespaces")
    if not isinstance(sources_raw, list) or not isinstance(namespaces_raw, list):
        raise MergeError(f"合并管理文件缺少路径清单：{target}")

    sources: list[ManagedSourceV2] = []
    for item in sources_raw:
        if not isinstance(item, dict):
            raise MergeError(f"合并管理文件中的源 INI 记录无效：{target}")
        source_path = _managed_path(base, item.get("source"), "source")
        disabled_value = item.get("disabled")
        disabled_path = (
            None
            if disabled_value is None
            else _managed_path(base, disabled_value, "disabled")
        )
        orig_dis = bool(item.get("originally_disabled", False))
        role_raw = item.get("role", "switch")
        role: Literal["switch", "disable", "standalone"] = (
            role_raw if role_raw in ("switch", "disable", "standalone") else "switch"
        )
        sources.append(ManagedSourceV2(source_path, disabled_path, orig_dis, role))

    namespaces: list[ManagedNamespace] = []
    for item in namespaces_raw:
        if not isinstance(item, dict):
            raise MergeError(f"合并管理文件中的 namespace 记录无效：{target}")
        path = _managed_path(base, item.get("path"), "namespace")
        sha256 = str(item.get("sha256", "")).strip().casefold()
        if not re.fullmatch(r"[0-9a-f]{64}", sha256):
            raise MergeError(f"合并管理文件中的 namespace 校验值无效：{target}")
        namespaces.append(ManagedNamespace(path, sha256))

    master_sha = str(data.get("master_sha256", "")).strip().casefold()
    if master_sha and not re.fullmatch(r"[0-9a-f]{64}", master_sha):
        raise MergeError(f"合并管理文件中的 master 校验值无效：{target}")

    cfg_raw = data.get("config")
    if isinstance(cfg_raw, dict):
        config = MergeConfigV2(
            output_name=str(cfg_raw.get("output_name", master_path.name)),
            character_name=str(cfg_raw.get("character_name", "")),
            key=str(cfg_raw.get("key", "VK_RIGHT")),
            back_key=str(cfg_raw.get("back_key", "")),
            keep_originals=bool(cfg_raw.get("keep_originals", False)),
            active_only=bool(cfg_raw.get("active_only", True)),
        )
    else:
        # 兼容 v1 清单：从 master 内容反推 config
        inferred_char = ""
        inferred_key = "VK_RIGHT"
        inferred_back = ""
        inferred_active = True
        if master_path.is_file():
            try:
                meta = _inspect_ini_structure(read_ini_file(master_path).content)
                inferred_char = meta.character_name
                inferred_key = meta.key or "VK_RIGHT"
                inferred_back = meta.back_key
                inferred_active = meta.active_only
            except MergeError:
                pass
        config = MergeConfigV2(
            output_name=master_path.name,
            character_name=inferred_char,
            key=inferred_key,
            back_key=inferred_back,
            keep_originals=all(s.disabled_path is None for s in sources) if sources else False,
            active_only=inferred_active,
        )

    slots: list[MergeSlotSpec] = []
    for raw_slot in data.get("slots", []):
        if not isinstance(raw_slot, dict):
            continue
        uids = raw_slot.get("unit_ids")
        if isinstance(uids, list) and all(isinstance(u, str) for u in uids):
            slots.append(
                MergeSlotSpec(
                    label=str(raw_slot.get("label", "")),
                    unit_ids=tuple(uids),
                )
            )

    disp_raw = data.get("unit_dispositions", {})
    unit_dispositions: dict[str, Disposition] = {}
    if isinstance(disp_raw, dict):
        for k, v in disp_raw.items():
            if isinstance(k, str) and v in ("switch", "disable", "standalone"):
                unit_dispositions[k] = v

    addon_raw = data.get("addon_modes", {})
    addon_modes: dict[str, AddonMode] = {}
    if isinstance(addon_raw, dict):
        for k, v in addon_raw.items():
            if isinstance(k, str) and v in ("bundle", "disable", "standalone"):
                addon_modes[k] = v

    unpacked_raw = data.get("unpacked_unit_ids", [])
    unpacked_ids = tuple(
        item for item in unpacked_raw if isinstance(item, str)
    ) if isinstance(unpacked_raw, list) else ()

    snapshot_id_raw = data.get("takeover_snapshot_id")
    snapshot_id = (
        str(snapshot_id_raw).strip()
        if isinstance(snapshot_id_raw, str) and snapshot_id_raw.strip()
        else None
    )

    return MergeManifestV2(
        file_path=target,
        root=base,
        master_path=master_path,
        master_sha256=master_sha,
        config=config,
        slots=tuple(slots),
        unit_dispositions=unit_dispositions,
        addon_modes=addon_modes,
        unpacked_unit_ids=unpacked_ids,
        sources=tuple(sources),
        namespaces=tuple(namespaces),
        saved_at=str(data.get("saved_at", "")),
        takeover_snapshot_id=snapshot_id,
        format_version=int(ver),
    )


def _save_merge_manifest_v2(
    root: Path,
    *,
    master_path: Path,
    master_content: str,
    config: MergeConfigV2,
    slots: tuple[MergeSlotSpec, ...],
    unit_dispositions: dict[str, Disposition],
    addon_modes: dict[str, AddonMode],
    unpacked_unit_ids: tuple[str, ...],
    sources: tuple[ManagedSourceV2, ...],
    namespace_paths: tuple[Path, ...],
    namespace_contents: tuple[str, ...],
    takeover_snapshot_id: str | None,
    project_root: Path | None = None,
) -> Path:
    target = _manifest_path_for(root, project_root)
    payload = {
        "format_version": MERGE_MANIFEST_VERSION,
        "root_path": str(root),
        "saved_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "master": _relative_path(root, master_path),
        "master_sha256": hashlib.sha256(master_content.encode("utf-8")).hexdigest(),
        "config": {
            "output_name": config.output_name,
            "character_name": config.character_name,
            "key": config.key,
            "back_key": config.back_key,
            "keep_originals": config.keep_originals,
            "active_only": config.active_only,
        },
        "slots": [
            {"label": slot.label, "unit_ids": list(slot.unit_ids)}
            for slot in slots
        ],
        "unit_dispositions": dict(unit_dispositions),
        "addon_modes": dict(addon_modes),
        "unpacked_unit_ids": list(unpacked_unit_ids),
        "sources": [
            {
                "source": _relative_path(root, s.source_path),
                "disabled": (
                    _relative_path(root, s.disabled_path)
                    if s.disabled_path is not None
                    else None
                ),
                "originally_disabled": s.originally_disabled,
                "role": s.role,
            }
            for s in sources
        ],
        "namespaces": [
            {
                "path": _relative_path(root, path),
                "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            }
            for path, content in zip(namespace_paths, namespace_contents)
        ],
        "takeover_snapshot_id": takeover_snapshot_id,
    }
    _atomic_write(
        target,
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
    )
    return target


def _snapshot_exists(
    root: Path,
    snapshot_id: str | None,
    *,
    project_root: Path | None = None,
) -> bool:
    if not snapshot_id:
        return False
    snap_dir = _snapshot_dir_for(root, snapshot_id=snapshot_id, project_root=project_root)
    return (snap_dir / "snapshot.json").is_file()


def _create_takeover_snapshot(
    root: Path,
    archive_paths: Iterable[Path],
    *,
    project_root: Path | None = None,
) -> str | None:
    unique_paths: list[Path] = []
    seen: set[str] = set()
    for p in archive_paths:
        resolved = p.expanduser().resolve()
        key = _path_key(resolved)
        if key in seen or not resolved.is_file():
            continue
        seen.add(key)
        unique_paths.append(resolved)
    if not unique_paths:
        return None

    sid = _snapshot_id_for(root)
    snap_dir = _snapshot_dir_for(root, snapshot_id=sid, project_root=project_root)
    blobs_dir = snap_dir / "blobs"
    try:
        if snap_dir.exists():
            shutil.rmtree(snap_dir)
        blobs_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MergeError(f"无法创建接管备份快照目录：{exc}") from exc

    records: list[dict[str, str]] = []
    for idx, path in enumerate(unique_paths):
        rel = _relative_path(root, path)
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise MergeError(f"无法读取待归档文件 {path}: {exc}") from exc
        blob_name = f"{idx:04d}.bin"
        _atomic_write_bytes(blobs_dir / blob_name, raw)
        records.append(
            {
                "rel_path": rel,
                "blob_name": blob_name,
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        )

    meta = {
        "format_version": _TAKEOVER_SNAPSHOT_VERSION,
        "root_path": str(root),
        "created_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "archived_files": records,
    }
    _atomic_write(
        snap_dir / "snapshot.json",
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
    )
    return sid


def _load_takeover_snapshot(
    root: Path,
    snapshot_id: str,
    *,
    project_root: Path | None = None,
) -> tuple[Path, list[tuple[Path, bytes]]]:
    snap_dir = _snapshot_dir_for(root, snapshot_id=snapshot_id, project_root=project_root)
    meta_path = snap_dir / "snapshot.json"
    if not meta_path.is_file():
        raise MergeError(f"找不到接管备份快照：{meta_path}")
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MergeError(f"接管备份快照已损坏：{meta_path}") from exc
    if not isinstance(data, dict) or data.get("format_version") != _TAKEOVER_SNAPSHOT_VERSION:
        raise MergeError(f"不支持的接管备份快照：{meta_path}")
    recorded_root = Path(str(data.get("root_path", ""))).expanduser().resolve()
    if os.path.normcase(str(recorded_root)) != os.path.normcase(str(root)):
        raise MergeError(f"接管备份快照与当前目录不匹配：{meta_path}")

    items_raw = data.get("archived_files")
    if not isinstance(items_raw, list):
        raise MergeError(f"接管备份快照缺少文件清单：{meta_path}")

    restored: list[tuple[Path, bytes]] = []
    blobs_dir = snap_dir / "blobs"
    for item in items_raw:
        if not isinstance(item, dict):
            raise MergeError(f"接管备份快照条目无效：{meta_path}")
        dest = _managed_path(root, item.get("rel_path"), "archived_file")
        blob_name = _validate_filename(
            str(item.get("blob_name", "")), "快照文件名", require_ini=False
        )
        blob_path = blobs_dir / blob_name
        if not blob_path.is_file():
            raise MergeError(f"接管备份文件缺失：{blob_path}")
        try:
            raw = blob_path.read_bytes()
        except OSError as exc:
            raise MergeError(f"无法读取接管备份文件 {blob_path}: {exc}") from exc
        expected_sha = str(item.get("sha256", "")).strip().casefold()
        if expected_sha and hashlib.sha256(raw).hexdigest() != expected_sha:
            raise MergeError(f"接管备份文件校验失败：{blob_path}")
        restored.append((dest, raw))
    return snap_dir, restored


# ---- 2. 目录勘察、原子单元收敛与 Hash 聚类 ----

def _collect_all_inis(root: Path) -> list[Path]:
    found: list[Path] = []
    try:
        for current, dirs, files in os.walk(root):
            dirs.sort(key=str.casefold)
            files.sort(key=str.casefold)
            cur = Path(current)
            for name in files:
                if name.casefold().endswith(".ini"):
                    found.append((cur / name).resolve())
    except OSError as exc:
        raise MergeError(f"扫描目录失败：{exc}") from exc
    return sorted(found, key=lambda p: p.relative_to(root).as_posix().casefold())


def _match_merged_mod_descendants(
    master_dir: Path,
    merged_entries: tuple[str, ...],
    descendants: list[Path],
) -> list[Path]:
    """将 `; Merged Mod:` 中的路径条目按顺序匹配到 `master_dir` 下的真实子 INI。"""
    by_rel_canon: dict[str, Path] = {}
    by_folder_and_stem: dict[tuple[str, str], Path] = {}
    for p in descendants:
        rel = p.relative_to(master_dir).as_posix()
        by_rel_canon[_canonical_rel_key(rel)] = p
        folder_key = p.parent.name.casefold()
        stem_key = _strip_disabled_prefix(p.name).casefold()
        by_folder_and_stem.setdefault((folder_key, stem_key), p)

    matched: list[Path] = []
    seen: set[str] = set()
    for raw in merged_entries:
        norm = raw.replace("\\", "/").lstrip("./")
        cand = by_rel_canon.get(_canonical_rel_key(norm))
        if cand is None:
            p_raw = Path(norm)
            if p_raw.parent.name:
                cand = by_folder_and_stem.get(
                    (p_raw.parent.name.casefold(), _strip_disabled_prefix(p_raw.name).casefold())
                )
        if cand is not None:
            k = _path_key(cand)
            if k not in seen:
                seen.add(k)
                matched.append(cand)
    return matched


def _evaluate_inline_master(
    master_ini: Path,
    master_meta: _ParsedMasterMeta,
    master_content: str,
    folder: Path,
    descendants: list[Path],
    root: Path,
    content_cache: dict[Path, str],
) -> tuple[
    UnitIntegrity,
    bool,
    str,
    AssetCheckResult,
    tuple[ChildVariantInfo, ...],
    list[Path],
]:
    """评估内联合并包本体：划分内部子变体与剩余独立子目录 INI，并判定资产完整性。"""
    master_assets = check_ini_assets(master_ini, content=master_content)
    master_ref_paths = _resource_referenced_paths(master_ini, master_content)
    master_all_hashes = extract_all_override_hashes(master_ini, content=master_content)

    # 1. 先按 `; Merged Mod:` 顺序收集显式子变体
    ordered_children = _match_merged_mod_descendants(
        folder, master_meta.merged_mod_entries, descendants
    )
    child_keys = {_path_key(p) for p in ordered_children}

    # 2. 补充被旧阶段合并进来的禁用子变体（例如 L露西/Bikini/Luxi-swimsuit-*）：
    #    条件：位于子目录、已禁用、且与主 Mod 共享 override hash 或其目录被主 Mod 资源引用
    for cand in descendants:
        ck = _path_key(cand)
        if ck in child_keys or cand.parent == folder:
            continue
        if not _is_disabled_filename(cand.name):
            continue
        cand_content = content_cache[cand]
        cand_hashes = extract_all_override_hashes(cand, content=cand_content)
        shares_hash = bool(cand_hashes and (cand_hashes & master_all_hashes))
        folder_referenced = any(
            _is_within(ref, cand.parent) for ref in master_ref_paths
        )
        if shares_hash or folder_referenced:
            child_keys.add(ck)
            ordered_children.append(cand)

    # 构建 ChildVariantInfo 列表
    child_infos: list[ChildVariantInfo] = []
    for child in ordered_children:
        c_content = content_cache[child]
        c_assets = check_ini_assets(child, content=c_content)
        c_rel = child.relative_to(root).as_posix()
        c_name = (
            child.parent.name
            if child.parent != folder
            else _strip_disabled_prefix(child.stem)
        )
        child_infos.append(
            ChildVariantInfo(
                path=child,
                rel_path=c_rel,
                name=c_name,
                originally_disabled=_is_disabled_filename(child.name),
                assets=c_assets,
            )
        )

    remaining = [p for p in descendants if _path_key(p) not in child_keys]

    broken_children = [c for c in child_infos if not c.is_intact]
    total_missing = sum(c.assets.missing_refs for c in broken_children)
    if not child_infos:
        integrity: UnitIntegrity = "compressed"
        can_unpack = False
        warning = f"仅含内联本体（无子变体 INI），不可拆分；本体为 {master_ini.name}"
    elif broken_children:
        integrity = "compressed"
        can_unpack = False
        warning = (
            f"内联压缩合并包（{len(broken_children)}/{len(child_infos)} 个子 INI "
            f"缺失 {total_missing} 项资产），不可拆分；本体为 {master_ini.name}"
        )
    elif (
        master_meta.key_count >= 2
        or master_meta.has_present_math
        or master_meta.custom_namespace is not None
    ):
        integrity = "multi2d"
        can_unpack = True
        reasons: list[str] = []
        if master_meta.key_count >= 2:
            reasons.append(f"{master_meta.key_count} 组快捷键")
        if master_meta.has_present_math:
            reasons.append("[Present] 组合逻辑")
        if master_meta.custom_namespace:
            reasons.append(f"自定义 namespace ({master_meta.custom_namespace})")
        warning = f"多维/复合合并包（含{'、'.join(reasons)}），拆分将丢失原有内部切换逻辑"
    else:
        integrity = "unpackable1d"
        can_unpack = True
        warning = ""

    return (
        integrity,
        can_unpack,
        warning,
        master_assets,
        tuple(child_infos),
        remaining,
    )


def _build_addons_for_unit(
    unit_folder: Path,
    body_ini: Path,
    body_content: str,
    body_custom_ns: str | None,
    remaining_inis: list[Path],
    root: Path,
    content_cache: dict[Path, str],
    meta_cache: dict[Path, _ParsedMasterMeta],
) -> tuple[AddonItem, ...]:
    """将单元子目录下的剩余 INI 收敛为 AddonItem（支持嵌套合并附属包与已吸收判定）。"""
    if not remaining_inis:
        return ()

    body_all_hashes = extract_all_override_hashes(body_ini, content=body_content)
    body_ref_paths = _resource_referenced_paths(body_ini, body_content)

    # 先按目录深度由浅入深处理，便于嵌套合并附属包（如 NaviaUmbrellaMerge/merged.ini）先折叠其子变体
    sorted_rem = sorted(
        remaining_inis,
        key=lambda p: (len(p.relative_to(unit_folder).parts), p.relative_to(unit_folder).as_posix().casefold()),
    )
    consumed: set[str] = set()
    addons: list[AddonItem] = []

    for ini in sorted_rem:
        key = _path_key(ini)
        if key in consumed:
            continue
        meta = meta_cache[ini]
        content = content_cache[ini]
        internal_children: tuple[ChildVariantInfo, ...] = ()
        is_merged_pack = False

        if meta.is_inline_merged and ini.parent != unit_folder:
            sub_desc = [
                other
                for other in sorted_rem
                if _path_key(other) != key
                and _path_key(other) not in consumed
                and _is_within(other, ini.parent)
            ]
            (
                _integ,
                _can,
                _warn,
                assets,
                children_tuple,
                _leftover,
            ) = _evaluate_inline_master(
                ini, meta, content, ini.parent, sub_desc, root, content_cache
            )
            internal_children = children_tuple
            is_merged_pack = True
            for c in children_tuple:
                consumed.add(_path_key(c.path))
        else:
            assets = check_ini_assets(ini, content=content)

        consumed.add(key)
        orig_disabled = _is_disabled_filename(ini.name)
        addon_all_hashes = extract_all_override_hashes(ini, content=content)
        absorbed = False
        absorbed_reason = ""
        if orig_disabled:
            if addon_all_hashes and body_all_hashes and addon_all_hashes.issubset(body_all_hashes):
                absorbed = True
                absorbed_reason = "Override Hash 已被主 Mod 包含（疑似已手动合入）"
            elif ini.parent != unit_folder and any(
                _is_within(ref, ini.parent) for ref in body_ref_paths
            ):
                absorbed = True
                absorbed_reason = "主 Mod 已直接引用该附属目录资产（疑似已手动合入）"

        shared_ns: str | None = None
        if (
            body_custom_ns
            and meta.custom_namespace
            and body_custom_ns.casefold() == meta.custom_namespace.casefold()
        ):
            shared_ns = meta.custom_namespace

        default_mode: AddonMode = (
            "disable" if (absorbed or orig_disabled) else "bundle"
        )
        rel = ini.relative_to(root).as_posix()
        rel_in_unit = ini.relative_to(unit_folder)
        addon_name = (
            rel_in_unit.parts[0]
            if len(rel_in_unit.parts) >= 2
            else _strip_disabled_prefix(ini.stem)
        )
        addons.append(
            AddonItem(
                id=rel,
                name=addon_name,
                ini_path=ini,
                rel_path=rel,
                originally_disabled=orig_disabled,
                absorbed=absorbed,
                absorbed_reason=absorbed_reason,
                shared_namespace=shared_ns,
                is_merged_pack=is_merged_pack,
                internal_children=internal_children,
                assets=assets,
                default_mode=default_mode,
            )
        )
    return tuple(addons)


def _detect_root_merge(
    root: Path,
    all_inis: list[Path],
    content_cache: dict[Path, str],
    meta_cache: dict[Path, _ParsedMasterMeta],
    manifest_v2: MergeManifestV2 | None,
    *,
    project_root: Path | None = None,
) -> tuple[
    DetectedMergeInfo,
    set[str],
    dict[str, tuple[int, Path | None]],
]:
    """检测根目录的既有合并状态，并返回：
    - DetectedMergeInfo
    - ignored_artifact_keys: 需从源 Mod 列表排除的 master/sidecar 规范路径键
    - slot_map_by_source_key: 既有合并槽位映射 {source_ini_path_key: (slot_idx, sidecar_path)}
    """
    ignored_keys: set[str] = set()
    slot_map: dict[str, tuple[int, Path | None]] = {}

    if manifest_v2 is not None:
        ignored_keys.add(_path_key(manifest_v2.master_path))
        ns_paths = tuple(ns.path for ns in manifest_v2.namespaces)
        for p in ns_paths:
            ignored_keys.add(_path_key(p))
        has_snap = _snapshot_exists(
            root, manifest_v2.takeover_snapshot_id, project_root=project_root
        )
        slot_count = len(manifest_v2.slots) or len(manifest_v2.namespaces)
        return (
            DetectedMergeInfo(
                kind="iswm_managed",
                master_path=manifest_v2.master_path,
                character_name=manifest_v2.config.character_name,
                key=manifest_v2.config.key,
                back_key=manifest_v2.config.back_key,
                active_only=manifest_v2.config.active_only,
                slot_count=slot_count,
                namespace_files=ns_paths,
                manifest_version=manifest_v2.format_version,
                has_takeover_snapshot=has_snap,
            ),
            ignored_keys,
            slot_map,
        )

    root_inis = [p for p in all_inis if p.parent == root]
    ns_masters: list[tuple[Path, _ParsedMasterMeta]] = []
    inline_masters: list[tuple[Path, _ParsedMasterMeta]] = []
    for p in root_inis:
        m = meta_cache[p]
        if m.is_namespace_dispatcher:
            ns_masters.append((p, m))
        elif m.is_inline_merged:
            inline_masters.append((p, m))

    # 优先：根目录存在第三方 namespace 调度 master（优先启用的，再看禁用的）
    if ns_masters:
        ns_masters.sort(
            key=lambda item: (
                _is_disabled_filename(item[0].name),
                item[0].name.casefold() != "merged.ini",
                item[0].name.casefold(),
            )
        )
        master_path, master_meta = ns_masters[0]
        ignored_keys.add(_path_key(master_path))
        char_low = master_meta.character_name.casefold()

        # 精确扫描与该 master 关联的 namespace 伴生文件（免疫外机 ; Merged Mod: 绝对路径！）
        sidecars_by_idx: dict[int, Path] = {}
        sidecar_paths: list[Path] = []
        for p in all_inis:
            if _path_key(p) == _path_key(master_path):
                continue
            c_ns = meta_cache[p].custom_namespace
            if not c_ns:
                continue
            m_idx = _NS_INDEXED_VALUE_RE.match(c_ns)
            if not m_idx:
                continue
            ns_char, idx_str = m_idx.group(1).strip(), m_idx.group(2)
            idx = int(idx_str)
            if ns_char.casefold() != char_low:
                continue
            is_sidecar_name = p.name.casefold().endswith(".namespace.ini")
            cmd_targets = _commandlist_override_targets(content_cache[p])
            expected_secs = master_meta.dispatch_sections.get(idx, frozenset())
            has_cmd_link = bool(expected_secs and cmd_targets and (cmd_targets & expected_secs))
            if is_sidecar_name or has_cmd_link:
                sidecar_paths.append(p)
                ignored_keys.add(_path_key(p))
                sidecars_by_idx.setdefault(idx, p)

        # 同时把任何其余 .namespace.ini（如旧残留）计入 ignored（但绝不误判非 merger 的 namespace = 独立 mod）
        for p in all_inis:
            if p.name.casefold().endswith(".namespace.ini") and _path_key(p) not in ignored_keys:
                ignored_keys.add(_path_key(p))
                sidecar_paths.append(p)

        # 为每个 sidecar 匹配其同目录的源 INI（支持兄弟 DISABLEDmerged.ini / DISABLED*.ini）
        for idx, sidecar in sorted(sidecars_by_idx.items()):
            siblings = [
                p
                for p in all_inis
                if p.parent == sidecar.parent and _path_key(p) not in ignored_keys
            ]
            chosen_src: Path | None = None
            if len(siblings) == 1:
                chosen_src = siblings[0]
            elif len(siblings) > 1:
                # 1) 尝试用 ; Merged Mod: 第 idx 条目的文件名匹配
                if idx < len(master_meta.merged_mod_entries):
                    wanted = _strip_disabled_prefix(
                        Path(master_meta.merged_mod_entries[idx].replace("\\", "/")).name
                    ).casefold()
                    chosen_src = next(
                        (s for s in siblings if _strip_disabled_prefix(s.name).casefold() == wanted),
                        None,
                    )
                # 2) 尝试用 <char>.<stem>.namespace.ini 里的 <stem> 匹配
                if chosen_src is None and sidecar.name.casefold().endswith(".namespace.ini"):
                    parts = sidecar.name[: -len(".namespace.ini")].split(".")
                    if len(parts) >= 2:
                        stem_hint = parts[1].casefold()
                        chosen_src = next(
                            (
                                s
                                for s in siblings
                                if _strip_disabled_prefix(s.stem).casefold() == stem_hint
                            ),
                            None,
                        )
                # 3) 尝试用 CommandList 覆盖节名重合度匹配
                if chosen_src is None:
                    sc_targets = _commandlist_override_targets(content_cache[sidecar])
                    best_score = -1
                    for s in siblings:
                        score = len(sc_targets & _override_section_names(content_cache[s]))
                        if score > best_score:
                            best_score = score
                            chosen_src = s
            if chosen_src is not None:
                slot_map[_path_key(chosen_src)] = (idx, sidecar)

        warnings: list[str] = []
        if _is_disabled_filename(master_path.name):
            warnings.append(f"检测到的旧主控 {master_path.name} 当前处于禁用状态")
        if len(ns_masters) > 1:
            warnings.append(
                f"根目录存在多个合并主控（已选用 {master_path.name}，其余请人工核对）"
            )
        return (
            DetectedMergeInfo(
                kind="third_party_namespace",
                master_path=master_path,
                character_name=master_meta.character_name,
                key=master_meta.key,
                back_key=master_meta.back_key,
                active_only=master_meta.active_only,
                slot_count=max(len(master_meta.dispatch_indices), len(sidecars_by_idx)),
                namespace_files=tuple(sorted(set(sidecar_paths), key=lambda p: p.as_posix().casefold())),
                warnings=tuple(warnings),
            ),
            ignored_keys,
            slot_map,
        )

    # 根目录存在经典内联合并包（如直接打开 Navia/# NaviaSteampunk 或 YelanQipao）
    if inline_masters:
        inline_masters.sort(
            key=lambda item: (
                _is_disabled_filename(item[0].name),
                item[0].name.casefold() != "merged.ini",
                item[0].name.casefold(),
            )
        )
        master_path, master_meta = inline_masters[0]
        kind: DetectedMergeKind = (
            "disabled_inline"
            if _is_disabled_filename(master_path.name)
            else "third_party_inline"
        )
        return (
            DetectedMergeInfo(
                kind=kind,
                master_path=master_path,
                character_name=master_meta.character_name,
                key=master_meta.key,
                back_key=master_meta.back_key,
                active_only=master_meta.active_only,
                slot_count=len(master_meta.merged_mod_entries),
            ),
            ignored_keys,
            slot_map,
        )

    # 清理任何散落的 .namespace.ini（非独立 mod）
    stray_ns = tuple(
        p for p in all_inis if p.name.casefold().endswith(".namespace.ini")
    )
    for p in stray_ns:
        ignored_keys.add(_path_key(p))

    return (
        DetectedMergeInfo(
            kind="clean",
            namespace_files=stray_ns,
        ),
        ignored_keys,
        slot_map,
    )


def _discover_folder_units(
    folder: Path,
    folder_inis: list[Path],
    root: Path,
    content_cache: dict[Path, str],
    meta_cache: dict[Path, _ParsedMasterMeta],
    slot_map: dict[str, tuple[int, Path | None]],
    *,
    display_name_override: str | None = None,
) -> list[ModUnit]:
    """将单个子目录树收敛为一个或多个原子 ModUnit。"""
    if not folder_inis:
        return []

    direct_inis = [p for p in folder_inis if p.parent == folder]

    # 如果当前目录自身没有直接 INI，沿单子目录链下钻，或多子目录分别收敛
    if not direct_inis:
        by_sub: dict[Path, list[Path]] = {}
        for p in folder_inis:
            rel_parts = p.relative_to(folder).parts
            sub_dir = folder / rel_parts[0]
            by_sub.setdefault(sub_dir, []).append(p)
        if len(by_sub) == 1:
            sub_dir, sub_inis = next(iter(by_sub.items()))
            # 保留外层有意义的 Mod 文件夹名（如 Firefly/FireflyoverLumineMod -> Firefly）
            name_hint = display_name_override or folder.name
            return _discover_folder_units(
                sub_dir,
                sub_inis,
                root,
                content_cache,
                meta_cache,
                slot_map,
                display_name_override=name_hint,
            )
        units: list[ModUnit] = []
        for sub_dir in sorted(by_sub.keys(), key=lambda p: p.name.casefold()):
            units.extend(
                _discover_folder_units(
                    sub_dir,
                    by_sub[sub_dir],
                    root,
                    content_cache,
                    meta_cache,
                    slot_map,
                )
            )
        return units

    descendants = [p for p in folder_inis if p.parent != folder]

    # 优先检查当前目录是否有内联合并包本体
    inline_direct = [p for p in direct_inis if meta_cache[p].is_inline_merged]
    if inline_direct:
        inline_direct.sort(
            key=lambda p: (
                _path_key(p) not in slot_map,
                _is_disabled_filename(p.name),
                p.name.casefold() != "merged.ini",
                p.name.casefold(),
            )
        )
        master_ini = inline_direct[0]
        master_meta = meta_cache[master_ini]
        master_content = content_cache[master_ini]
        other_in_folder = [p for p in folder_inis if _path_key(p) != _path_key(master_ini)]
        (
            integrity,
            can_unpack,
            warning,
            assets,
            internal_children,
            remaining,
        ) = _evaluate_inline_master(
            master_ini,
            master_meta,
            master_content,
            folder,
            other_in_folder,
            root,
            content_cache,
        )
        addons = _build_addons_for_unit(
            folder,
            master_ini,
            master_content,
            master_meta.custom_namespace,
            remaining,
            root,
            content_cache,
            meta_cache,
        )
        slot_info = slot_map.get(_path_key(master_ini))
        rel = master_ini.relative_to(root).as_posix()
        res_hashes = frozenset(
            extract_resource_override_hashes(master_ini, content=master_content)
        )
        return [
            ModUnit(
                id=rel,
                name=display_name_override or folder.name,
                folder=folder,
                body_ini=master_ini,
                rel_body_path=rel,
                kind="outfit",
                cluster_id=-1,
                integrity=integrity,
                can_unpack=can_unpack,
                unpack_warning=warning,
                originally_disabled=_is_disabled_filename(master_ini.name),
                custom_namespace=master_meta.custom_namespace,
                key_count=master_meta.key_count,
                assets=assets,
                internal_children=internal_children,
                addons=addons,
                resource_hashes=res_hashes,
                default_disposition="switch",
                source_namespace_sidecar=slot_info[1] if slot_info else None,
                source_slot_index=slot_info[0] if slot_info else None,
            )
        ]

    # 非内联目录：单直接 INI（可能带附属子目录），或多直接 INI
    if len(direct_inis) == 1:
        body_ini = direct_inis[0]
        body_meta = meta_cache[body_ini]
        body_content = content_cache[body_ini]
        body_res_hashes = frozenset(
            extract_resource_override_hashes(body_ini, content=body_content)
        )
        # 区分同目录竞争变体子目录 vs 附属插件子目录
        addon_candidates: list[Path] = []
        competing_sub_by_dir: dict[Path, list[Path]] = {}
        for d_ini in descendants:
            d_disabled = _is_disabled_filename(d_ini.name)
            d_res_hashes = extract_resource_override_hashes(
                d_ini, content=content_cache[d_ini]
            )
            d_custom_ns = meta_cache[d_ini].custom_namespace
            shares_parent_ns = (
                bool(body_meta.custom_namespace)
                and bool(d_custom_ns)
                and d_custom_ns.casefold() == body_meta.custom_namespace.casefold()
            )
            is_competing = (
                (not d_disabled)
                and (not shares_parent_ns)
                and bool(body_res_hashes)
                and bool(d_res_hashes & body_res_hashes)
            )
            if is_competing:
                sub = folder / d_ini.relative_to(folder).parts[0]
                competing_sub_by_dir.setdefault(sub, []).append(d_ini)
            else:
                addon_candidates.append(d_ini)

        # 若某子目录已判定为竞争变体，则该子目录所有 INI 归入该竞争变体分支
        if competing_sub_by_dir:
            comp_dirs = set(competing_sub_by_dir.keys())
            still_addons: list[Path] = []
            for cand in addon_candidates:
                matched_dir = next((cd for cd in comp_dirs if _is_within(cand, cd)), None)
                if matched_dir is not None:
                    competing_sub_by_dir[matched_dir].append(cand)
                else:
                    still_addons.append(cand)
            addon_candidates = still_addons

        addons = _build_addons_for_unit(
            folder,
            body_ini,
            body_content,
            body_meta.custom_namespace,
            addon_candidates,
            root,
            content_cache,
            meta_cache,
        )
        slot_info = slot_map.get(_path_key(body_ini))
        rel = body_ini.relative_to(root).as_posix()
        unit = ModUnit(
            id=rel,
            name=display_name_override or folder.name,
            folder=folder,
            body_ini=body_ini,
            rel_body_path=rel,
            kind="outfit",
            cluster_id=-1,
            integrity="single",
            can_unpack=False,
            unpack_warning="",
            originally_disabled=_is_disabled_filename(body_ini.name),
            custom_namespace=body_meta.custom_namespace,
            key_count=body_meta.key_count,
            assets=check_ini_assets(body_ini, content=body_content),
            internal_children=(),
            addons=addons,
            resource_hashes=body_res_hashes,
            default_disposition="switch",
            source_namespace_sidecar=slot_info[1] if slot_info else None,
            source_slot_index=slot_info[0] if slot_info else None,
        )
        out = [unit]
        for sub_dir in sorted(competing_sub_by_dir.keys(), key=lambda p: p.name.casefold()):
            out.extend(
                _discover_folder_units(
                    sub_dir,
                    competing_sub_by_dir[sub_dir],
                    root,
                    content_cache,
                    meta_cache,
                    slot_map,
                )
            )
        return out

    # 同目录多个直接 INI（如多个独立模组文件放在同一文件夹）
    units = []
    for body_ini in direct_inis:
        body_meta = meta_cache[body_ini]
        body_content = content_cache[body_ini]
        slot_info = slot_map.get(_path_key(body_ini))
        rel = body_ini.relative_to(root).as_posix()
        units.append(
            ModUnit(
                id=rel,
                name=f"{display_name_override or folder.name} / {_strip_disabled_prefix(body_ini.stem)}",
                folder=folder,
                body_ini=body_ini,
                rel_body_path=rel,
                kind="outfit",
                cluster_id=-1,
                integrity="single",
                can_unpack=False,
                unpack_warning="",
                originally_disabled=_is_disabled_filename(body_ini.name),
                custom_namespace=body_meta.custom_namespace,
                key_count=body_meta.key_count,
                assets=check_ini_assets(body_ini, content=body_content),
                internal_children=(),
                addons=(),
                resource_hashes=frozenset(
                    extract_resource_override_hashes(body_ini, content=body_content)
                ),
                default_disposition="switch",
                source_namespace_sidecar=slot_info[1] if slot_info else None,
                source_slot_index=slot_info[0] if slot_info else None,
            )
        )
    if descendants:
        by_sub: dict[Path, list[Path]] = {}
        for d_ini in descendants:
            sub = folder / d_ini.relative_to(folder).parts[0]
            by_sub.setdefault(sub, []).append(d_ini)
        for sub_dir in sorted(by_sub.keys(), key=lambda p: p.name.casefold()):
            units.extend(
                _discover_folder_units(
                    sub_dir,
                    by_sub[sub_dir],
                    root,
                    content_cache,
                    meta_cache,
                    slot_map,
                )
            )
    return units


def _cluster_units_by_hashes(
    units: list[ModUnit],
    *,
    root_master_unit_id: str | None = None,
) -> list[ModUnit]:
    """基于资源替换型 Override Hash 连通分量聚类，区分竞争外观（outfit）与独立伴生（companion）。"""
    if not units:
        return []

    n = len(units)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    hash_to_first: dict[str, int] = {}
    for idx, u in enumerate(units):
        for h in u.resource_hashes:
            if h in hash_to_first:
                union(hash_to_first[h], idx)
            else:
                hash_to_first[h] = idx

    groups: dict[int, list[int]] = {}
    for idx, u in enumerate(units):
        if not u.resource_hashes:
            continue
        groups.setdefault(find(idx), []).append(idx)

    # 确定稳定 cluster_id 编号（按规模降序、总 hash 数降序、首项名称排序）
    sorted_clusters = sorted(
        groups.values(),
        key=lambda members: (
            -len(members),
            -len(set().union(*(units[i].resource_hashes for i in members))),
            units[members[0]].name.casefold(),
        ),
    )
    index_to_cluster: dict[int, int] = {}
    for cid, members in enumerate(sorted_clusters):
        for i in members:
            index_to_cluster[i] = cid

    referenced_clusters = {
        index_to_cluster[i]
        for i, u in enumerate(units)
        if u.source_slot_index is not None and i in index_to_cluster
    }
    root_master_cluster: int | None = None
    if root_master_unit_id is not None:
        for i, u in enumerate(units):
            if u.id == root_master_unit_id and i in index_to_cluster:
                root_master_cluster = index_to_cluster[i]
                break

    max_cluster_size = len(sorted_clusters[0]) if sorted_clusters else 0
    outfit_clusters: set[int] = set()
    if referenced_clusters:
        outfit_clusters.update(referenced_clusters)
    elif root_master_cluster is not None:
        outfit_clusters.add(root_master_cluster)
    elif max_cluster_size >= 2:
        outfit_clusters.add(0)
    else:
        # 所有单元 hash 互不相交且无既有主控：全部保持 outfit（避免误判双文件新目录）
        outfit_clusters.update(range(len(sorted_clusters)))

    has_active_selection = any(u.source_slot_index is not None for u in units)
    result: list[ModUnit] = []
    for i, u in enumerate(units):
        cid = index_to_cluster.get(i, -1)
        is_unpacked_child = u.unpacked_from_unit_id is not None and u.kind == "outfit"
        is_outfit = (
            is_unpacked_child
            or u.source_slot_index is not None
            or u.id == root_master_unit_id
            or (cid in outfit_clusters)
            or (cid == -1 and not referenced_clusters and root_master_cluster is None and max_cluster_size < 2)
        )
        kind: UnitKind = "outfit" if is_outfit else "companion"
        if is_unpacked_child:
            disp: Disposition = u.default_disposition
        elif u.source_slot_index is not None:
            disp = "switch"
        elif kind == "companion":
            disp = "disable" if u.originally_disabled else "standalone"
        else:
            if has_active_selection and u.originally_disabled:
                disp = "disable"
            else:
                disp = "switch"

        result.append(
            ModUnit(
                id=u.id,
                name=u.name,
                folder=u.folder,
                body_ini=u.body_ini,
                rel_body_path=u.rel_body_path,
                kind=kind,
                cluster_id=cid,
                integrity=u.integrity,
                can_unpack=u.can_unpack,
                unpack_warning=u.unpack_warning,
                originally_disabled=u.originally_disabled,
                custom_namespace=u.custom_namespace,
                key_count=u.key_count,
                assets=u.assets,
                internal_children=u.internal_children,
                addons=u.addons,
                resource_hashes=u.resource_hashes,
                default_disposition=disp,
                source_namespace_sidecar=u.source_namespace_sidecar,
                source_slot_index=u.source_slot_index,
                unpacked_from_unit_id=u.unpacked_from_unit_id,
            )
        )
    return result


def _expand_unpacked_units_in_list(
    units: list[ModUnit],
    unpacked_ids: set[str],
    root: Path,
    content_cache: dict[Path, str],
    meta_cache: dict[Path, _ParsedMasterMeta],
) -> tuple[list[ModUnit], list[Path], list[str]]:
    """将用户显式要求拆分的 `unpackable1d`/`multi2d` 单元展开为子变体 ModUnit 列表。"""
    if not unpacked_ids:
        return units, [], []
    canon_unpacked = {_canonical_rel_key(uid) for uid in unpacked_ids}
    expanded: list[ModUnit] = []
    unpacked_masters: list[Path] = []
    applied_ids: list[str] = []

    for u in units:
        want = u.id in unpacked_ids or _canonical_rel_key(u.id) in canon_unpacked
        if not want or not u.can_unpack or not u.internal_children:
            expanded.append(u)
            continue
        unpacked_masters.append(u.body_ini)
        applied_ids.append(u.id)
        for child in u.internal_children:
            c_content = content_cache[child.path]
            c_meta = meta_cache[child.path]
            expanded.append(
                ModUnit(
                    id=child.rel_path,
                    name=f"{u.name} / {child.name}",
                    folder=child.path.parent,
                    body_ini=child.path,
                    rel_body_path=child.rel_path,
                    kind="outfit",
                    cluster_id=u.cluster_id,
                    integrity="single",
                    can_unpack=False,
                    unpack_warning="",
                    originally_disabled=child.originally_disabled,
                    custom_namespace=c_meta.custom_namespace,
                    key_count=c_meta.key_count,
                    assets=child.assets,
                    internal_children=(),
                    addons=(),
                    resource_hashes=frozenset(
                        extract_resource_override_hashes(child.path, content=c_content)
                    ),
                    default_disposition=(
                        "switch" if u.default_disposition == "switch" else u.default_disposition
                    ),
                    source_slot_index=u.source_slot_index,
                    unpacked_from_unit_id=u.id,
                )
            )
        # 原单元挂载的独立附属插件作为伴生单元保留，避免拆分后丢失
        for addon in u.addons:
            a_content = content_cache[addon.ini_path]
            a_meta = meta_cache[addon.ini_path]
            expanded.append(
                ModUnit(
                    id=addon.id,
                    name=addon.name,
                    folder=addon.ini_path.parent,
                    body_ini=addon.ini_path,
                    rel_body_path=addon.rel_path,
                    kind="companion",
                    cluster_id=-1,
                    integrity="compressed" if addon.is_merged_pack else "single",
                    can_unpack=False,
                    unpack_warning="",
                    originally_disabled=addon.originally_disabled,
                    custom_namespace=a_meta.custom_namespace,
                    key_count=a_meta.key_count,
                    assets=addon.assets,
                    internal_children=addon.internal_children,
                    addons=(),
                    resource_hashes=frozenset(
                        extract_resource_override_hashes(addon.ini_path, content=a_content)
                    ),
                    default_disposition=(
                        "disable" if (addon.absorbed or addon.originally_disabled) else "standalone"
                    ),
                    unpacked_from_unit_id=u.id,
                )
            )
    return expanded, unpacked_masters, applied_ids


def _resolve_id_against_units(
    wanted_id: str,
    units_by_id: dict[str, ModUnit],
    units_by_canon: dict[str, ModUnit],
) -> ModUnit | None:
    if wanted_id in units_by_id:
        return units_by_id[wanted_id]
    return units_by_canon.get(_canonical_rel_key(wanted_id))


def inspect_merge_directory(
    root: str | Path,
    *,
    project_root: Path | None = None,
    unpacked_units: Iterable[str] | None = None,
) -> DirectoryInspection:
    """只读勘察模组目录：检测既有合并、收敛原子 Mod 单元、聚类外观/伴生并生成默认方案。"""
    base = Path(root).expanduser().resolve()
    if not base.is_dir():
        raise MergeError(f"目录不存在：{base}")

    manifest_v2 = load_merge_manifest_v2(base, project_root=project_root)
    all_inis = _collect_all_inis(base)
    content_cache: dict[Path, str] = {}
    meta_cache: dict[Path, _ParsedMasterMeta] = {}
    warnings: list[str] = []

    readable_inis: list[Path] = []
    for p in all_inis:
        try:
            src = read_ini_file(p)
        except MergeError as exc:
            warnings.append(str(exc))
            continue
        content_cache[p] = src.content
        meta_cache[p] = _inspect_ini_structure(src.content)
        readable_inis.append(p)

    detected, ignored_keys, slot_map = _detect_root_merge(
        base,
        readable_inis,
        content_cache,
        meta_cache,
        manifest_v2,
        project_root=project_root,
    )
    warnings.extend(detected.warnings)

    source_inis = [p for p in readable_inis if _path_key(p) not in ignored_keys]
    raw_units: list[ModUnit] = []
    root_master_unit_id: str | None = None

    # 情况 A：根目录本身就是单套经典内联合并包（如直接打开 # NaviaSteampunk 或 YelanQipao）
    if detected.kind in ("third_party_inline", "disabled_inline") and detected.master_path is not None:
        master_ini = detected.master_path
        master_meta = meta_cache[master_ini]
        master_content = content_cache[master_ini]
        descendants = [p for p in source_inis if _path_key(p) != _path_key(master_ini)]
        (
            integrity,
            can_unpack,
            unpack_warn,
            m_assets,
            internal_children,
            remaining,
        ) = _evaluate_inline_master(
            master_ini,
            master_meta,
            master_content,
            base,
            descendants,
            base,
            content_cache,
        )
        rel = master_ini.relative_to(base).as_posix()
        root_master_unit_id = rel
        raw_units.append(
            ModUnit(
                id=rel,
                name=base.name,
                folder=base,
                body_ini=master_ini,
                rel_body_path=rel,
                kind="outfit",
                cluster_id=-1,
                integrity=integrity,
                can_unpack=can_unpack,
                unpack_warning=unpack_warn,
                originally_disabled=_is_disabled_filename(master_ini.name),
                custom_namespace=master_meta.custom_namespace,
                key_count=master_meta.key_count,
                assets=m_assets,
                internal_children=internal_children,
                addons=(),
                resource_hashes=frozenset(
                    extract_resource_override_hashes(master_ini, content=master_content)
                ),
                default_disposition="switch",
            )
        )
        # 其余非变体子目录（如 Icons / Umbrella / UOMMS）作为顶层单元，由 Hash 聚类自动识别为 companion
        by_top: dict[Path | None, list[Path]] = {}
        for rem in remaining:
            rel_parts = rem.relative_to(base).parts
            top = base / rel_parts[0] if len(rel_parts) >= 2 else None
            by_top.setdefault(top, []).append(rem)
        for p in by_top.get(None, []):
            p_content = content_cache[p]
            p_meta = meta_cache[p]
            p_rel = p.relative_to(base).as_posix()
            raw_units.append(
                ModUnit(
                    id=p_rel,
                    name=_strip_disabled_prefix(p.stem),
                    folder=base,
                    body_ini=p,
                    rel_body_path=p_rel,
                    kind="outfit",
                    cluster_id=-1,
                    integrity="single",
                    can_unpack=False,
                    unpack_warning="",
                    originally_disabled=_is_disabled_filename(p.name),
                    custom_namespace=p_meta.custom_namespace,
                    key_count=p_meta.key_count,
                    assets=check_ini_assets(p, content=p_content),
                    internal_children=(),
                    addons=(),
                    resource_hashes=frozenset(
                        extract_resource_override_hashes(p, content=p_content)
                    ),
                    default_disposition="switch",
                )
            )
        for sub_dir in sorted(
            (k for k in by_top if k is not None), key=lambda d: d.name.casefold()
        ):
            raw_units.extend(
                _discover_folder_units(
                    sub_dir,
                    by_top[sub_dir],
                    base,
                    content_cache,
                    meta_cache,
                    slot_map,
                )
            )
    else:
        # 情况 B：多模组根目录（干净目录 / 第三方 namespace 合并 / ISWM 受管）
        root_direct = [p for p in source_inis if p.parent == base]
        for p in root_direct:
            p_content = content_cache[p]
            p_meta = meta_cache[p]
            p_rel = p.relative_to(base).as_posix()
            s_info = slot_map.get(_path_key(p))
            raw_units.append(
                ModUnit(
                    id=p_rel,
                    name=_strip_disabled_prefix(p.stem),
                    folder=base,
                    body_ini=p,
                    rel_body_path=p_rel,
                    kind="outfit",
                    cluster_id=-1,
                    integrity="single",
                    can_unpack=False,
                    unpack_warning="",
                    originally_disabled=_is_disabled_filename(p.name),
                    custom_namespace=p_meta.custom_namespace,
                    key_count=p_meta.key_count,
                    assets=check_ini_assets(p, content=p_content),
                    internal_children=(),
                    addons=(),
                    resource_hashes=frozenset(
                        extract_resource_override_hashes(p, content=p_content)
                    ),
                    default_disposition="switch",
                    source_namespace_sidecar=s_info[1] if s_info else None,
                    source_slot_index=s_info[0] if s_info else None,
                )
            )

        by_top_dir: dict[Path, list[Path]] = {}
        for p in source_inis:
            if p.parent == base:
                continue
            top = base / p.relative_to(base).parts[0]
            by_top_dir.setdefault(top, []).append(p)
        for sub_dir in sorted(by_top_dir.keys(), key=lambda d: d.name.casefold()):
            raw_units.extend(
                _discover_folder_units(
                    sub_dir,
                    by_top_dir[sub_dir],
                    base,
                    content_cache,
                    meta_cache,
                    slot_map,
                )
            )

    # 先对未拆分单元做一次聚类，再按 unpacked_units（优先显式参数，否则沿用 Manifest v2）展开
    effective_unpacked: set[str] = (
        set(unpacked_units)
        if unpacked_units is not None
        else set(manifest_v2.unpacked_unit_ids if manifest_v2 is not None else ())
    )
    clustered_base = _cluster_units_by_hashes(
        raw_units, root_master_unit_id=root_master_unit_id
    )
    expanded_units, unpacked_masters, applied_unpacked = _expand_unpacked_units_in_list(
        clustered_base, effective_unpacked, base, content_cache, meta_cache
    )
    if unpacked_masters:
        units = _cluster_units_by_hashes(expanded_units)
    else:
        units = expanded_units

    units_by_id = {u.id: u for u in units}
    units_by_canon = {_canonical_rel_key(u.id): u for u in units}

    # 汇总默认 3 态处置与附属模式
    suggested_dispositions: dict[str, Disposition] = {
        u.id: u.default_disposition for u in units
    }
    suggested_addon_modes: dict[str, AddonMode] = {
        addon.id: addon.default_mode
        for u in units
        for addon in u.addons
    }

    # 构建默认配置与档位队列
    if manifest_v2 is not None:
        suggested_config = manifest_v2.config
        # 恢复 Manifest v2 中持久化的处置与附属模式
        for saved_uid, disp in manifest_v2.unit_dispositions.items():
            matched_u = _resolve_id_against_units(saved_uid, units_by_id, units_by_canon)
            if matched_u is not None:
                suggested_dispositions[matched_u.id] = disp
        addon_by_id = {a.id: a for u in units for a in u.addons}
        addon_by_canon = {_canonical_rel_key(a.id): a for u in units for a in u.addons}
        for saved_aid, mode in manifest_v2.addon_modes.items():
            matched_a = addon_by_id.get(saved_aid) or addon_by_canon.get(
                _canonical_rel_key(saved_aid)
            )
            if matched_a is not None:
                suggested_addon_modes[matched_a.id] = mode

        applied_unpacked_canon = {_canonical_rel_key(x) for x in applied_unpacked}
        restored_slots: list[MergeSlotSpec] = []
        for s in manifest_v2.slots:
            mapped_ids: list[str] = []
            expanded_children_for_slot: list[ModUnit] = []
            for uid in s.unit_ids:
                mu = _resolve_id_against_units(uid, units_by_id, units_by_canon)
                if mu is not None:
                    if mu.id not in mapped_ids:
                        mapped_ids.append(mu.id)
                elif _canonical_rel_key(uid) in applied_unpacked_canon:
                    ck = _canonical_rel_key(uid)
                    expanded_children_for_slot.extend(
                        u
                        for u in units
                        if u.unpacked_from_unit_id is not None
                        and _canonical_rel_key(u.unpacked_from_unit_id) == ck
                        and u.kind == "outfit"
                    )
            if mapped_ids:
                restored_slots.append(
                    MergeSlotSpec(label=s.label or units_by_id[mapped_ids[0]].name, unit_ids=tuple(mapped_ids))
                )
            for child_u in expanded_children_for_slot:
                restored_slots.append(
                    MergeSlotSpec(label=child_u.name, unit_ids=(child_u.id,))
                )
                suggested_dispositions[child_u.id] = "switch"
        if not restored_slots:
            # v1 清单回退：按 manifest.sources 顺序重建 1:1 档位
            for ms in manifest_v2.sources:
                actual = ms.disabled_path if ms.disabled_path and ms.disabled_path.exists() else ms.source_path
                try:
                    rel_s = actual.relative_to(base).as_posix()
                except ValueError:
                    continue
                mu = _resolve_id_against_units(rel_s, units_by_id, units_by_canon)
                if mu is not None:
                    restored_slots.append(MergeSlotSpec(label=mu.name, unit_ids=(mu.id,)))
                    suggested_dispositions[mu.id] = "switch"
        suggested_slots = tuple(restored_slots)
    else:
        # 从检测结果或首个外观单元推导默认配置
        out_name = (
            detected.master_path.name
            if detected.kind == "third_party_namespace"
            and detected.master_path is not None
            and not _is_disabled_filename(detected.master_path.name)
            else "merged.ini"
        )
        # 避免默认输出名与根目录参与合并的源 INI 重名（例如直接打开含未拆 merged.ini 的单包目录）
        unit_body_keys = {_path_key(u.body_ini) for u in units}
        if _path_key(base / out_name) in unit_body_keys:
            for alt_name in ("master.ini", "iswm_merged.ini"):
                if _path_key(base / alt_name) not in unit_body_keys:
                    out_name = alt_name
                    break

        inferred_char = detected.character_name
        if not inferred_char:
            for u in units:
                if u.kind == "outfit":
                    inferred_char = _infer_character_name_v2(
                        content_cache[u.body_ini],
                        custom_namespace=u.custom_namespace,
                    )
                    if inferred_char:
                        break
        if not inferred_char and units:
            inferred_char = _infer_character_name_v2(
                content_cache[units[0].body_ini],
                custom_namespace=units[0].custom_namespace,
            )

        suggested_config = MergeConfigV2(
            output_name=out_name,
            character_name=inferred_char,
            key=detected.key or "VK_RIGHT",
            back_key=detected.back_key,
            keep_originals=False,
            active_only=detected.active_only if detected.kind != "clean" else True,
        )
        switch_units = [u for u in units if suggested_dispositions[u.id] == "switch"]
        # 若检测到既有 namespace 槽位顺序，严格按原槽位序号排序！
        switch_units.sort(
            key=lambda u: (
                u.source_slot_index is None,
                u.source_slot_index if u.source_slot_index is not None else 0,
                u.name.casefold(),
            )
        )
        suggested_slots = tuple(
            MergeSlotSpec(label=u.name, unit_ids=(u.id,)) for u in switch_units
        )

    ignored_artifacts = tuple(
        sorted(
            (p for p in readable_inis if _path_key(p) in ignored_keys),
            key=lambda p: p.relative_to(base).as_posix().casefold(),
        )
    )

    return DirectoryInspection(
        root=base,
        detected=detected,
        units=tuple(units),
        suggested_config=suggested_config,
        suggested_slots=suggested_slots,
        suggested_dispositions=suggested_dispositions,
        suggested_addon_modes=suggested_addon_modes,
        unpacked_unit_ids=tuple(applied_unpacked),
        ignored_artifacts=ignored_artifacts,
        unpacked_masters=tuple(unpacked_masters),
        warnings=tuple(warnings),
    )


def expand_unpacked_units(
    inspection: DirectoryInspection,
    unpacked_unit_ids: Iterable[str],
    *,
    project_root: Path | None = None,
) -> DirectoryInspection:
    """快捷助手：按新的拆分集合重新勘察目录。"""
    return inspect_merge_directory(
        inspection.root,
        project_root=project_root,
        unpacked_units=tuple(unpacked_unit_ids),
    )


# ---- 3. 零重复多 INI 编译、共享 Namespace 保留与干跑预演 ----

def render_namespace_ini_v2(
    source: SourceIni | str,
    character_name: str,
    namespace: int | str,
    *,
    section_renames: dict[str, str] | None = None,
) -> str:
    """将源 INI 转换为 namespace CommandList；已有顶层 `namespace =` 原地替换而不重复叠加。"""
    if isinstance(source, SourceIni):
        content = source.content
        fallback_eol = source.line_ending
    else:
        content = source
        fallback_eol = "\r\n" if "\r\n" in content[:4096] else "\n"

    renames_folded = {
        k.casefold(): v for k, v in (section_renames or {}).items()
    }
    ns_line = f"namespace = {character_name}\\{namespace}{fallback_eol}"

    output: list[str] = []
    seen_first_section = False
    replaced_ns = False
    inside_override = False

    for line in content.splitlines(keepends=True):
        stripped = line.strip()
        lower = stripped.casefold()
        if not seen_first_section:
            if lower.startswith("[") and stripped.endswith("]"):
                seen_first_section = True
                if not replaced_ns:
                    output.insert(0, ns_line)
                    replaced_ns = True
            elif stripped and not stripped.startswith(";") and _NS_DECLARATION_RE.match(stripped):
                if not replaced_ns:
                    output.append(f"namespace = {character_name}\\{namespace}{_line_ending(line, fallback_eol)}")
                    replaced_ns = True
                # 丢弃任何重复的顶层 namespace 声明
                continue

        if lower.startswith("[") and stripped.endswith("]"):
            section_name = stripped[1:-1].strip()
            inside_override = section_name.casefold().startswith(_OVERRIDE_PREFIXES)
            if inside_override:
                target_name = renames_folded.get(section_name.casefold(), section_name)
                output.append(
                    f"[CommandList{target_name}]"
                    f"{_line_ending(line, fallback_eol)}"
                )
                continue

        if inside_override and "=" in stripped:
            key = stripped.split("=", 1)[0].strip().casefold()
            if key in _REMOVED_OVERRIDE_KEYS:
                continue
        output.append(line)

    if not replaced_ns:
        output.insert(0, ns_line)
    return "".join(output)


def render_master_ini_v2(
    slot_entries: Iterable[
        tuple[int, str, tuple[tuple[SourceIni, int, dict[str, str]], ...]]
    ],
    character_name: str,
    key: str,
    back_key: str = "",
    active_only: bool = True,
) -> str:
    """按多 INI 档位聚合渲染 master INI；支持多文件同档及同文件跨档共享。"""
    slot_list = list(slot_entries)

    # 收集唯一源文件路径用于 `; Merged Mod:` 头部
    unique_paths: list[Path] = []
    seen_p: set[str] = set()
    for _sidx, _label, files_in_slot in slot_list:
        for src, _ns_idx, _renames in files_in_slot:
            pk = _path_key(src.path)
            if pk not in seen_p:
                seen_p.add(pk)
                unique_paths.append(src.path)

    # 四元组 -> {slot_idx: [(ns_idx, cmd_section_name, orig_section_name), ...]}
    groups: dict[
        tuple[str, str, str | None, str | None],
        dict[int, list[tuple[int, str, str]]],
    ] = {}
    first_section_name: dict[tuple[str, str, str | None, str | None], str] = {}

    for slot_idx, _label, files_in_slot in slot_list:
        for src, ns_idx, renames in files_in_slot:
            renames_folded = {k.casefold(): v for k, v in renames.items()}
            for rec in _parse_override_records(src.content, ns_idx):
                gkey = (
                    rec.hash_value.casefold(),
                    rec.index,
                    rec.index_type,
                    rec.priority,
                )
                first_section_name.setdefault(gkey, rec.section_name)
                cmd_sec = renames_folded.get(rec.section_name.casefold(), rec.section_name)
                bucket = groups.setdefault(gkey, {}).setdefault(slot_idx, [])
                entry = (ns_idx, cmd_sec, rec.hash_value)
                if not any(e[0] == ns_idx and e[1].casefold() == cmd_sec.casefold() for e in bucket):
                    bucket.append(entry)

    lines: list[str] = []
    lines.append(f"; Merged Mod: {', '.join(str(p) for p in unique_paths)}\n\n")
    lines.extend(["[Constants]", "global persist $swapvar = 0"])
    if active_only:
        lines.append("global $active = 0")
    lines.extend(["", "[KeySwap]"])
    if active_only:
        lines.append("condition = $active == 1")
    lines.append(f"key = {key}")
    if back_key:
        lines.append(f"back = {back_key}")
    lines.extend(
        [
            "type = cycle",
            f"$swapvar = {','.join(str(slot_idx) for slot_idx, _lbl, _fs in slot_list)}",
            "",
        ]
    )
    if active_only:
        lines.extend(["[Present]", "post $active = 0", "", ""])

    lines.append("; Master Overrides")
    lines.append("")
    for gkey, by_slot in groups.items():
        _h_low, index, index_type, priority = gkey
        section_name = first_section_name[gkey]
        first_slot_entries = next(iter(by_slot.values()))
        orig_hash = first_slot_entries[0][2]
        lines.extend([f"[{section_name}]", f"hash = {orig_hash}"])
        if index != "-1" and index_type:
            lines.append(f"{index_type} = {index}")
        if priority:
            lines.append(f"match_priority = {priority}")
        if "shaderoverride" in section_name.casefold():
            lines.append("allow_duplicate_hash = overrule")

        for branch_i, slot_idx in enumerate(sorted(by_slot.keys())):
            condition = "if" if branch_i == 0 else "else if"
            lines.append(f"{condition} $swapvar == {slot_idx}")
            for ns_idx, cmd_sec, _h in by_slot[slot_idx]:
                lines.append(
                    f"\trun = CommandList\\{character_name}\\{ns_idx}\\{cmd_sec}"
                )
        lines.append("endif")
        if active_only and "position" in section_name.casefold():
            lines.append("$active = 1")
        lines.append("")

    lines.extend(
        [
            "; .ini generated by 3Dmigoto mods merger script",
            "; If you have any issues or find any bugs, please open a ticket at "
            "https://github.com/Qian23333/3Dmigoto-mods-merger",
            "",
        ]
    )
    return "\n".join(lines)


@dataclass(frozen=True)
class _CompiledPlanV2:
    root: Path
    config: MergeConfigV2
    master_path: Path
    master_content: str
    namespace_paths: tuple[Path, ...]
    namespace_contents: tuple[str, ...]
    removed_namespace_paths: tuple[Path, ...]
    removed_legacy_master_paths: tuple[Path, ...]
    archive_paths: tuple[Path, ...]
    rename_pairs: tuple[tuple[Path, Path], ...]  # (src, dst) for both disable & enable
    disable_targets: tuple[Path, ...]
    enable_targets: tuple[Path, ...]
    standalone_paths: tuple[Path, ...]
    managed_sources: tuple[ManagedSourceV2, ...]
    normalized_slots: tuple[MergeSlotSpec, ...]
    normalized_dispositions: dict[str, Disposition]
    normalized_addon_modes: dict[str, AddonMode]
    unpacked_unit_ids: tuple[str, ...]
    slot_summary: tuple[tuple[int, str, tuple[Path, ...]], ...]
    operations: tuple[DiskOperationPreview, ...]
    warnings: tuple[str, ...]
    existing_manifest: MergeManifestV2 | None


def _compile_plan_v2(
    plan: MergePlanV2,
    inspection: DirectoryInspection | None = None,
    *,
    project_root: Path | None = None,
) -> tuple[_CompiledPlanV2 | None, tuple[str, ...]]:
    """校验并编译 v2 计划为可执行/可预演的完整磁盘操作集合（零磁盘写入）。"""
    errors: list[str] = []
    warnings: list[str] = []

    root = plan.root.expanduser().resolve()
    if not root.is_dir():
        return None, (f"目录不存在：{root}",)

    if (
        inspection is None
        or os.path.normcase(str(inspection.root)) != os.path.normcase(str(root))
        or (
            plan.unpacked_unit_ids
            and {_canonical_rel_key(x) for x in plan.unpacked_unit_ids}
            != {_canonical_rel_key(x) for x in inspection.unpacked_unit_ids}
        )
    ):
        inspection = inspect_merge_directory(
            root,
            project_root=project_root,
            unpacked_units=plan.unpacked_unit_ids,
        )

    # 基础字段校验
    try:
        output_name = _validate_filename(plan.config.output_name, "输出文件名", require_ini=True)
    except MergeError as exc:
        errors.append(str(exc))
        output_name = plan.config.output_name.strip() or "merged.ini"

    try:
        character_name = _validate_filename(plan.config.character_name, "角色名", require_ini=False)
    except MergeError as exc:
        errors.append(str(exc))
        character_name = plan.config.character_name.strip()

    try:
        key = validate_key(plan.config.key)
    except MergeError as exc:
        errors.append(str(exc))
        key = plan.config.key.strip()

    try:
        back_key = validate_key(plan.config.back_key, optional=True)
    except MergeError as exc:
        errors.append(str(exc))
        back_key = plan.config.back_key.strip()

    if not plan.slots:
        errors.append("至少需要配置 1 个参与切换的档位")

    units_by_id = {u.id: u for u in inspection.units}
    units_by_canon = {_canonical_rel_key(u.id): u for u in inspection.units}

    # 检查既有受管清单是否存在外部篡改
    existing_manifest = load_merge_manifest_v2(root, project_root=project_root)
    if existing_manifest is not None:
        for ns in existing_manifest.namespaces:
            if ns.path.is_file():
                try:
                    raw = ns.path.read_bytes()
                except OSError as exc:
                    errors.append(f"无法读取既有受管 namespace：{ns.path}: {exc}")
                    continue
                if hashlib.sha256(raw).hexdigest() != ns.sha256:
                    errors.append(f"受管 namespace 已被外部修改，拒绝覆盖：{ns.path}")
        if (
            existing_manifest.master_sha256
            and existing_manifest.master_path.is_file()
        ):
            try:
                m_raw = existing_manifest.master_path.read_bytes()
                if hashlib.sha256(m_raw).hexdigest() != existing_manifest.master_sha256:
                    warnings.append(
                        f"现有受管 master ({existing_manifest.master_path.name}) 曾被手动修改，本次应用将覆盖它"
                    )
            except OSError as exc:
                errors.append(f"无法读取现有受管 master：{exc}")

    # 解析每个档位包含的唯一文件与共享 namespace 关系
    resolved_slots: list[tuple[int, str, list[tuple[Path, ModUnit, AddonItem | None]]]] = []
    normalized_slots: list[MergeSlotSpec] = []
    switch_unit_ids: set[str] = set()
    all_participating_files: list[Path] = []
    seen_part_keys: set[str] = set()
    shared_ns_parent_map: dict[str, Path] = {}  # addon_path_key -> parent_body_path

    for slot_idx, spec in enumerate(plan.slots):
        if not spec.unit_ids:
            errors.append(f"档位 #{slot_idx}「{spec.label or slot_idx}」为空，不能生成空档位")
            continue
        slot_files: list[tuple[Path, ModUnit, AddonItem | None]] = []
        slot_seen: set[str] = set()
        resolved_uids: list[str] = []
        slot_ns_first_body: dict[str, Path] = {}
        for uid in spec.unit_ids:
            unit = _resolve_id_against_units(uid, units_by_id, units_by_canon)
            if unit is None:
                errors.append(f"档位 #{slot_idx} 引用了不存在的 Mod 单元：{uid}")
                continue
            resolved_uids.append(unit.id)
            switch_unit_ids.add(unit.id)
            body_key = _path_key(unit.body_ini)
            if body_key not in slot_seen:
                slot_seen.add(body_key)
                slot_files.append((unit.body_ini, unit, None))
            if body_key not in seen_part_keys:
                seen_part_keys.add(body_key)
                all_participating_files.append(unit.body_ini)
            if unit.custom_namespace:
                ns_low = unit.custom_namespace.casefold()
                if ns_low in slot_ns_first_body and _path_key(slot_ns_first_body[ns_low]) != body_key:
                    shared_ns_parent_map.setdefault(body_key, slot_ns_first_body[ns_low])
                else:
                    slot_ns_first_body.setdefault(ns_low, unit.body_ini)

            for addon in unit.addons:
                mode = plan.addon_modes.get(addon.id, addon.default_mode)
                if mode != "bundle":
                    continue
                akey = _path_key(addon.ini_path)
                if akey not in slot_seen:
                    slot_seen.add(akey)
                    slot_files.append((addon.ini_path, unit, addon))
                if akey not in seen_part_keys:
                    seen_part_keys.add(akey)
                    all_participating_files.append(addon.ini_path)
                if (
                    addon.shared_namespace
                    and unit.custom_namespace
                    and addon.shared_namespace.casefold() == unit.custom_namespace.casefold()
                ):
                    shared_ns_parent_map.setdefault(akey, unit.body_ini)

        if slot_files:
            label = spec.label.strip() or " + ".join(
                units_by_id[u].name for u in resolved_uids if u in units_by_id
            )
            resolved_slots.append((len(resolved_slots), label, slot_files))
            normalized_slots.append(MergeSlotSpec(label=label, unit_ids=tuple(resolved_uids)))

    if not resolved_slots and not errors:
        errors.append("没有可参与合并的有效档位")

    if errors:
        return None, tuple(errors)

    # 读取参与合并的源 INI
    source_cache: dict[str, SourceIni] = {}
    for fpath in all_participating_files:
        try:
            src = read_ini_file(fpath)
        except MergeError as exc:
            errors.append(str(exc))
            continue
        if not src.content.strip():
            errors.append(f"参与合并的 INI 文件为空：{fpath}")
            continue
        source_cache[_path_key(fpath)] = src

    if errors:
        return None, tuple(errors)

    # 分配 namespace 索引：共享 custom_namespace 的随档附属复用父单元 ns_idx！
    ns_idx_by_file: dict[str, int] = {}
    next_ns_idx = 0
    for fpath in all_participating_files:
        fk = _path_key(fpath)
        if fk in shared_ns_parent_map:
            continue
        ns_idx_by_file[fk] = next_ns_idx
        next_ns_idx += 1
    for fpath in all_participating_files:
        fk = _path_key(fpath)
        if fk in ns_idx_by_file:
            continue
        parent_body = shared_ns_parent_map[fk]
        pk = _path_key(parent_body)
        if pk in ns_idx_by_file:
            ns_idx_by_file[fk] = ns_idx_by_file[pk]
        else:
            ns_idx_by_file[fk] = next_ns_idx
            next_ns_idx += 1

    # 检测同一 ns_idx 内的 Override 节名冲突并自动去重改名
    used_sec_in_ns: dict[int, set[str]] = {}
    renames_by_file: dict[str, dict[str, str]] = {}
    addon_seq = 1
    for fpath in all_participating_files:
        fk = _path_key(fpath)
        ns_idx = ns_idx_by_file[fk]
        used_secs = used_sec_in_ns.setdefault(ns_idx, set())
        renames: dict[str, str] = {}
        for rec in _parse_override_records(source_cache[fk].content, ns_idx):
            s_low = rec.section_name.casefold()
            if s_low in used_secs and s_low not in {k.casefold() for k in renames}:
                candidate = f"{rec.section_name}__addon{addon_seq}"
                while candidate.casefold() in used_secs:
                    addon_seq += 1
                    candidate = f"{rec.section_name}__addon{addon_seq}"
                addon_seq += 1
                renames[rec.section_name] = candidate
                used_secs.add(candidate.casefold())
            else:
                used_secs.add(s_low)
        renames_by_file[fk] = renames

    # 计算输出路径
    master_path = (root / output_name).resolve()
    namespace_paths = _namespace_output_paths(
        tuple(all_participating_files), character_name
    )
    output_paths = (master_path, *namespace_paths)
    if len({_path_key(p) for p in output_paths}) != len(output_paths):
        return None, ("输出路径发生冲突",)

    part_key_set = {_path_key(p) for p in all_participating_files}
    for out_p in output_paths:
        if _path_key(out_p) in part_key_set:
            return None, (f"输出路径会覆盖参与合并的源文件：{out_p}",)

    # 检查既存的未知 namespace 冲突（仅允许覆盖：现有 ISWM 受管、或检测到的第三方接管 sidecar）
    managed_ns_keys = (
        {_path_key(n.path) for n in existing_manifest.namespaces}
        if existing_manifest is not None
        else set()
    )
    takeover_sidecar_keys = (
        {_path_key(p) for p in inspection.detected.namespace_files}
        if plan.takeover_master and inspection.detected.kind == "third_party_namespace"
        else set()
    )
    allowed_existing_ns_keys = managed_ns_keys | takeover_sidecar_keys
    for ns_p in namespace_paths:
        if ns_p.exists() and _path_key(ns_p) not in allowed_existing_ns_keys:
            return None, (f"namespace 输出已存在且不属于可安全接管的合并产物：{ns_p}",)

    new_ns_key_set = {_path_key(p) for p in namespace_paths}
    removed_ns_paths: list[Path] = []
    seen_rm: set[str] = set()
    candidate_rm_ns: list[Path] = []
    if existing_manifest is not None:
        candidate_rm_ns.extend(n.path for n in existing_manifest.namespaces)
    if plan.takeover_master:
        candidate_rm_ns.extend(inspection.detected.namespace_files)
    for p in candidate_rm_ns:
        pk = _path_key(p)
        if pk not in new_ns_key_set and pk not in seen_rm and p.is_file():
            seen_rm.add(pk)
            removed_ns_paths.append(p)

    # 需要归档进接管快照的第三方旧产物（仅在首次接管时；已在 ISWM 受管态下保留初始快照）
    archive_paths: list[Path] = []
    removed_legacy_master_paths: list[Path] = []
    if existing_manifest is None:
        if (
            plan.takeover_master
            and inspection.detected.kind == "third_party_namespace"
            and inspection.detected.master_path is not None
        ):
            old_m = inspection.detected.master_path
            if old_m.is_file():
                archive_paths.append(old_m)
                if _path_key(old_m) != _path_key(master_path):
                    removed_legacy_master_paths.append(old_m)
            for sc in inspection.detected.namespace_files:
                if sc.is_file():
                    archive_paths.append(sc)
        elif inspection.unpacked_masters:
            for um in inspection.unpacked_masters:
                if um.is_file():
                    archive_paths.append(um)
                    if (
                        not _is_disabled_filename(um.name)
                        and _path_key(um) != _path_key(master_path)
                    ):
                        removed_legacy_master_paths.append(um)
    else:
        # 已受管态且改了 output_name：移除旧的受管 master
        if (
            _path_key(existing_manifest.master_path) != _path_key(master_path)
            and existing_manifest.master_path.is_file()
        ):
            removed_legacy_master_paths.append(existing_manifest.master_path)

    # 汇总先前记录的 originally_disabled 标志，防止多次原地重应用遗失初始状态
    prev_orig_disabled: dict[str, bool] = {}
    if existing_manifest is not None:
        for ms in existing_manifest.sources:
            for cand_p in (ms.source_path, ms.disabled_path):
                if cand_p is not None:
                    try:
                        prev_orig_disabled[
                            _canonical_rel_key(cand_p.relative_to(root).as_posix())
                        ] = ms.originally_disabled
                    except ValueError:
                        pass

    def orig_disabled_for(p: Path) -> bool:
        try:
            ck = _canonical_rel_key(p.relative_to(root).as_posix())
            if ck in prev_orig_disabled:
                return prev_orig_disabled[ck]
        except ValueError:
            pass
        return _is_disabled_filename(p.name)

    # 规划全部源文件的 3 态重命名（switch / disable / standalone）
    rename_pairs: list[tuple[Path, Path]] = []
    disable_targets: list[Path] = []
    enable_targets: list[Path] = []
    standalone_paths: list[Path] = []
    managed_sources: list[ManagedSourceV2] = []
    handled_file_keys: set[str] = set()
    output_key_set = {_path_key(p) for p in output_paths}

    def schedule_disable(path: Path, role: Literal["switch", "disable"]) -> None:
        pk = _path_key(path)
        if pk in handled_file_keys:
            return
        handled_file_keys.add(pk)
        orig_dis = orig_disabled_for(path)
        if role == "switch" and plan.config.keep_originals:
            managed_sources.append(
                ManagedSourceV2(
                    source_path=path,
                    disabled_path=None,
                    originally_disabled=orig_dis,
                    role="switch",
                )
            )
            return
        if _is_disabled_filename(path.name):
            enabled_name = _strip_disabled_prefix(path.name)
            if not enabled_name or enabled_name.casefold() == ".ini":
                errors.append(f"禁用 INI 缺少可恢复的原文件名：{path}")
                return
            enabled_path = path.with_name(enabled_name)
            if enabled_path.exists():
                errors.append(f"源 INI 与禁用 INI 同时存在：{enabled_path}")
                return
            managed_sources.append(
                ManagedSourceV2(
                    source_path=enabled_path,
                    disabled_path=path,
                    originally_disabled=orig_dis,
                    role=role,
                )
            )
            return
        target = path.with_name(_ensure_disabled_name(path.name))
        if target.exists():
            errors.append(f"禁用目标已存在：{target}")
            return
        if _path_key(target) in output_key_set:
            errors.append(f"禁用目标与输出路径冲突：{target}")
            return
        rename_pairs.append((path, target))
        disable_targets.append(target)
        managed_sources.append(
            ManagedSourceV2(
                source_path=path,
                disabled_path=target,
                originally_disabled=orig_dis,
                role=role,
            )
        )

    def schedule_standalone(path: Path) -> None:
        pk = _path_key(path)
        if pk in handled_file_keys:
            return
        handled_file_keys.add(pk)
        orig_dis = orig_disabled_for(path)
        if _is_disabled_filename(path.name):
            # 用户明确设为「独立常驻」：若当前是 DISABLED*，启用它并记入管理
            enabled_name = _strip_disabled_prefix(path.name)
            if not enabled_name or enabled_name.casefold() == ".ini":
                errors.append(f"禁用 INI 缺少可恢复的原文件名：{path}")
                return
            enabled_path = path.with_name(enabled_name)
            if enabled_path.exists():
                errors.append(f"启用目标已存在：{enabled_path}")
                return
            if _path_key(enabled_path) in output_key_set:
                errors.append(f"启用目标与输出路径冲突：{enabled_path}")
                return
            rename_pairs.append((path, enabled_path))
            enable_targets.append(enabled_path)
            standalone_paths.append(enabled_path)
            managed_sources.append(
                ManagedSourceV2(
                    source_path=enabled_path,
                    disabled_path=None,
                    originally_disabled=orig_dis,
                    role="standalone",
                )
            )
        else:
            standalone_paths.append(path)
            managed_sources.append(
                ManagedSourceV2(
                    source_path=path,
                    disabled_path=None,
                    originally_disabled=orig_dis,
                    role="standalone",
                )
            )

    # 1) 参与切换的文件
    for fpath in all_participating_files:
        schedule_disable(fpath, "switch")

    # 2) 未进入槽位的其余 ModUnit 与 AddonItem，严格执行 3 态处置
    normalized_dispositions: dict[str, Disposition] = {}
    normalized_addon_modes: dict[str, AddonMode] = {}
    for unit in inspection.units:
        if unit.id in switch_unit_ids:
            disp: Disposition = "switch"
        else:
            raw_d = plan.unit_dispositions.get(unit.id, unit.default_disposition)
            # 若不在任何槽位里却标了 switch，回落为 disable（避免静默重叠）
            disp = "disable" if raw_d == "switch" else raw_d
        normalized_dispositions[unit.id] = disp

        if disp == "disable":
            schedule_disable(unit.body_ini, "disable")
        elif disp == "standalone":
            schedule_standalone(unit.body_ini)

        for addon in unit.addons:
            raw_m = plan.addon_modes.get(addon.id, addon.default_mode)
            if disp != "switch" and raw_m == "bundle":
                # 宿主单元未参与切换时，随档附属跟随宿主状态
                eff_mode: AddonMode = "standalone" if disp == "standalone" else "disable"
            else:
                eff_mode = raw_m
            normalized_addon_modes[addon.id] = eff_mode
            if eff_mode == "disable":
                schedule_disable(addon.ini_path, "disable")
            elif eff_mode == "standalone":
                schedule_standalone(addon.ini_path)

    removed_legacy_keys = {_path_key(p) for p in removed_legacy_master_paths}
    # 若展开了内联主控且原主控为启用态且非本次 master_path，则将其禁用或归档移除
    for um in inspection.unpacked_masters:
        if (
            um.is_file()
            and _path_key(um) != _path_key(master_path)
            and _path_key(um) not in handled_file_keys
            and _path_key(um) not in removed_legacy_keys
        ):
            schedule_disable(um, "disable")

    # 检查重命名目标之间无碰撞
    rename_dst_keys: set[str] = set()
    for _src, dst in rename_pairs:
        dk = _path_key(dst)
        if dk in rename_dst_keys:
            errors.append(f"多个文件将重命名到同一目标：{dst}")
        rename_dst_keys.add(dk)

    if errors:
        return None, tuple(errors)

    # 渲染最终 master 与各 namespace 文件内容
    normalized_cfg = MergeConfigV2(
        output_name=output_name,
        character_name=character_name,
        key=key,
        back_key=back_key,
        keep_originals=plan.config.keep_originals,
        active_only=plan.config.active_only,
    )
    render_slots = tuple(
        (
            s_idx,
            s_label,
            tuple(
                (
                    source_cache[_path_key(fp)],
                    ns_idx_by_file[_path_key(fp)],
                    renames_by_file[_path_key(fp)],
                )
                for fp, _u, _a in s_files
            ),
        )
        for s_idx, s_label, s_files in resolved_slots
    )
    master_content = render_master_ini_v2(
        render_slots,
        character_name=character_name,
        key=key,
        back_key=back_key,
        active_only=plan.config.active_only,
    )
    namespace_contents = tuple(
        render_namespace_ini_v2(
            source_cache[_path_key(fp)],
            character_name=character_name,
            namespace=ns_idx_by_file[_path_key(fp)],
            section_renames=renames_by_file[_path_key(fp)],
        )
        for fp in all_participating_files
    )

    # 构建清晰的干跑操作列表
    ops: list[DiskOperationPreview] = []
    for ap in archive_paths:
        ops.append(DiskOperationPreview("archive_legacy", ap, detail="归档至可回滚接管快照"))
    ops.append(DiskOperationPreview("write_master", master_path, detail=f"生成 {len(resolved_slots)} 档位主控"))
    for fp, ns_p in zip(all_participating_files, namespace_paths):
        ns_idx = ns_idx_by_file[_path_key(fp)]
        ops.append(
            DiskOperationPreview(
                "write_namespace",
                ns_p,
                detail=f"namespace = {character_name}\\{ns_idx}",
            )
        )
    for rm_p in removed_ns_paths:
        ops.append(DiskOperationPreview("delete_namespace", rm_p, detail="移除不再参与的旧 namespace"))
    for rm_master_p in removed_legacy_master_paths:
        ops.append(
            DiskOperationPreview("delete_namespace", rm_master_p, detail="移除旧主控（已备份）")
        )
    disable_target_keys = {_path_key(p) for p in disable_targets}
    for src, dst in rename_pairs:
        if _path_key(dst) in disable_target_keys:
            ops.append(DiskOperationPreview("disable_source", src, dst, detail="添加 DISABLED 避免重叠"))
        else:
            ops.append(DiskOperationPreview("enable_source", src, dst, detail="移除 DISABLED 启用"))
    for sp in standalone_paths:
        ops.append(DiskOperationPreview("keep_standalone", sp, detail="独立常驻（保持启用）"))

    slot_summary = tuple(
        (s_idx, s_label, tuple(fp for fp, _u, _a in s_files))
        for s_idx, s_label, s_files in resolved_slots
    )

    return (
        _CompiledPlanV2(
            root=root,
            config=normalized_cfg,
            master_path=master_path,
            master_content=master_content,
            namespace_paths=namespace_paths,
            namespace_contents=namespace_contents,
            removed_namespace_paths=tuple(removed_ns_paths),
            removed_legacy_master_paths=tuple(removed_legacy_master_paths),
            archive_paths=tuple(archive_paths),
            rename_pairs=tuple(rename_pairs),
            disable_targets=tuple(disable_targets),
            enable_targets=tuple(enable_targets),
            standalone_paths=tuple(standalone_paths),
            managed_sources=tuple(managed_sources),
            normalized_slots=tuple(normalized_slots),
            normalized_dispositions=normalized_dispositions,
            normalized_addon_modes=normalized_addon_modes,
            unpacked_unit_ids=inspection.unpacked_unit_ids,
            slot_summary=slot_summary,
            operations=tuple(ops),
            warnings=tuple(warnings),
            existing_manifest=existing_manifest,
        ),
        (),
    )


def build_merge_preview(
    plan: MergePlanV2,
    inspection: DirectoryInspection | None = None,
    *,
    project_root: Path | None = None,
) -> MergePreviewResult:
    """干跑预演 v2 合并计划：返回校验错误、警告、磁盘操作明细与主控头部预览。"""
    compiled, errors = _compile_plan_v2(
        plan, inspection, project_root=project_root
    )
    if compiled is None:
        return MergePreviewResult(
            valid=False,
            errors=errors,
            warnings=(),
            operations=(),
            master_path=None,
            slot_summary=(),
            namespace_count=0,
            disable_count=0,
            enable_count=0,
            standalone_count=0,
            archive_count=0,
            master_ini_snippet="",
        )
    snippet_lines = compiled.master_content.splitlines()[:40]
    return MergePreviewResult(
        valid=True,
        errors=(),
        warnings=compiled.warnings,
        operations=compiled.operations,
        master_path=compiled.master_path,
        slot_summary=compiled.slot_summary,
        namespace_count=len(compiled.namespace_paths),
        disable_count=len(compiled.disable_targets),
        enable_count=len(compiled.enable_targets),
        standalone_count=len(compiled.standalone_paths),
        archive_count=len(compiled.archive_paths),
        master_ini_snippet="\n".join(snippet_lines),
    )


# ---- 4. 原子执行、持久化接管快照与双模式恢复 ----

def _migrate_id_after_renames(
    rel_id: str,
    root: Path,
    rename_pairs: Iterable[tuple[Path, Path]],
) -> str:
    try:
        full = (root / rel_id).resolve()
        migrated = _migrated_path(full, rename_pairs)
        return migrated.relative_to(root).as_posix()
    except ValueError:
        return rel_id


def execute_merge_v2(
    plan: MergePlanV2,
    *,
    inspection: DirectoryInspection | None = None,
    project_root: Path | None = None,
    progress_cb: ProgressCallback | None = None,
) -> MergeV2Result:
    """原子执行 v2 合并：支持第三方接管快照归档、原地增量重应用与全量失败回滚。"""
    compiled, errors = _compile_plan_v2(
        plan, inspection, project_root=project_root
    )
    if compiled is None:
        raise MergeError("；".join(errors))

    root = compiled.root
    existing_manifest = compiled.existing_manifest

    # 1. 首次接管存在第三方旧产物时，先落盘持久化接管快照
    created_new_snapshot = False
    if existing_manifest is not None:
        snapshot_id = existing_manifest.takeover_snapshot_id
    else:
        snapshot_id = _create_takeover_snapshot(
            root, compiled.archive_paths, project_root=project_root
        )
        created_new_snapshot = snapshot_id is not None

    manifest_path = _manifest_path_for(root, project_root)
    try:
        manifest_snapshot = manifest_path.read_bytes() if manifest_path.exists() else None
    except OSError as exc:
        raise MergeError(f"无法备份现有合并清单：{exc}") from exc

    snapshots: dict[Path, bytes | None] = {}
    completed_renames: list[tuple[Path, Path]] = []

    to_unlink = list(compiled.removed_namespace_paths)
    to_unlink.extend(compiled.removed_legacy_master_paths)

    output_pairs = (
        (compiled.master_path, compiled.master_content),
        *zip(compiled.namespace_paths, compiled.namespace_contents),
    )

    try:
        for path in to_unlink:
            try:
                snapshots[path] = path.read_bytes() if path.exists() else None
            except OSError as exc:
                raise MergeError(f"无法备份待移除文件 {path}: {exc}") from exc

        for path, content in output_pairs:
            try:
                snapshots[path] = path.read_bytes() if path.exists() else None
            except OSError as exc:
                raise MergeError(f"无法备份输出目标 {path}: {exc}") from exc
            _emit(progress_cb, f"正在写入：{path}")
            _atomic_write(path, content)

        for path in to_unlink:
            if path.exists():
                _emit(progress_cb, f"正在移除旧产物：{path}")
                try:
                    path.unlink()
                except OSError as exc:
                    raise MergeError(f"移除旧产物失败 {path}: {exc}") from exc

        for src, dst in compiled.rename_pairs:
            _emit(progress_cb, f"正在更新源文件状态：{src.name} → {dst.name}")
            try:
                src.rename(dst)
            except OSError as exc:
                raise MergeError(f"重命名失败 {src}: {exc}") from exc
            completed_renames.append((src, dst))

        # 同步重命名后的相对路径 ID，确保下次打开目录精确对齐
        migrated_slots = tuple(
            MergeSlotSpec(
                label=s.label,
                unit_ids=tuple(
                    _migrate_id_after_renames(uid, root, completed_renames)
                    for uid in s.unit_ids
                ),
            )
            for s in compiled.normalized_slots
        )
        migrated_disps: dict[str, Disposition] = {
            _migrate_id_after_renames(uid, root, completed_renames): disp
            for uid, disp in compiled.normalized_dispositions.items()
        }
        migrated_addons: dict[str, AddonMode] = {
            _migrate_id_after_renames(aid, root, completed_renames): mode
            for aid, mode in compiled.normalized_addon_modes.items()
        }
        migrated_unpacked = tuple(
            _migrate_id_after_renames(uid, root, completed_renames)
            for uid in compiled.unpacked_unit_ids
        )

        saved_manifest = _save_merge_manifest_v2(
            root,
            master_path=compiled.master_path,
            master_content=compiled.master_content,
            config=compiled.config,
            slots=migrated_slots,
            unit_dispositions=migrated_disps,
            addon_modes=migrated_addons,
            unpacked_unit_ids=migrated_unpacked,
            sources=compiled.managed_sources,
            namespace_paths=compiled.namespace_paths,
            namespace_contents=compiled.namespace_contents,
            takeover_snapshot_id=snapshot_id,
            project_root=project_root,
        )
    except Exception as exc:
        rollback_failures: list[str] = []
        for src, dst in reversed(completed_renames):
            try:
                dst.rename(src)
            except OSError as r_exc:
                rollback_failures.append(f"恢复 {src} 失败：{r_exc}")
        rollback_failures.extend(_restore_outputs(snapshots))
        rollback_failures.extend(_restore_outputs({manifest_path: manifest_snapshot}))
        if created_new_snapshot and snapshot_id:
            snap_dir = _snapshot_dir_for(
                root, snapshot_id=snapshot_id, project_root=project_root
            )
            try:
                if snap_dir.exists():
                    shutil.rmtree(snap_dir)
            except OSError as r_exc:
                rollback_failures.append(f"清理临时接管快照失败：{r_exc}")
        detail = f"；回滚异常：{'；'.join(rollback_failures)}" if rollback_failures else ""
        if isinstance(exc, MergeError):
            raise MergeError(f"{exc}{detail}") from exc
        raise MergeError(f"合并执行失败：{exc}{detail}") from exc

    _emit(progress_cb, "合并完成。")
    return MergeV2Result(
        master_path=compiled.master_path,
        namespace_paths=compiled.namespace_paths,
        disabled_paths=compiled.disable_targets,
        enabled_paths=compiled.enable_targets,
        removed_namespace_paths=compiled.removed_namespace_paths,
        archived_paths=compiled.archive_paths,
        manifest_path=saved_manifest,
        takeover_snapshot_id=snapshot_id,
    )


def _verify_iswm_artifacts_for_removal(
    manifest: MergeManifestV2,
) -> dict[Path, bytes]:
    """校验所有待移除的 ISWM namespace 与 master 未被外部篡改，并返回字节快照。"""
    verified: dict[Path, bytes] = {}
    for ns in manifest.namespaces:
        p = ns.path
        if not p.exists():
            continue
        if not p.is_file():
            raise MergeError(f"受管 namespace 路径不是文件：{p}")
        try:
            raw = p.read_bytes()
        except OSError as exc:
            raise MergeError(f"无法读取受管 namespace：{p}: {exc}") from exc
        if hashlib.sha256(raw).hexdigest() != ns.sha256:
            raise MergeError(f"受管 namespace 已被外部修改，拒绝删除：{p}")
        verified[p] = raw

    if manifest.master_path.exists():
        if not manifest.master_path.is_file():
            raise MergeError(f"受管 master 路径不是文件：{manifest.master_path}")
        try:
            m_raw = manifest.master_path.read_bytes()
        except OSError as exc:
            raise MergeError(f"无法读取受管 master：{manifest.master_path}: {exc}") from exc
        if manifest.master_sha256 and hashlib.sha256(m_raw).hexdigest() != manifest.master_sha256:
            raise MergeError(f"受管 master 已被外部修改，拒绝自动删除：{manifest.master_path}")
        verified[manifest.master_path] = m_raw
    return verified


def rollback_takeover_snapshot(
    root: str | Path,
    *,
    project_root: Path | None = None,
    progress_cb: ProgressCallback | None = None,
) -> RestoreResult:
    """完整回滚到接管前原状：移除 ISWM 产物、恢复源文件名并原字节还原第三方旧 master/namespace。"""
    base = Path(root).expanduser().resolve()
    manifest = load_merge_manifest_v2(base, project_root=project_root)
    if manifest is None:
        raise MergeError("当前目录不存在活动合并记录，无法回滚接管")
    if not manifest.takeover_snapshot_id:
        raise MergeError("当前合并不是从既有第三方合并接管而来，没有接管前快照可回滚")

    snap_dir, archived_blobs = _load_takeover_snapshot(
        base, manifest.takeover_snapshot_id, project_root=project_root
    )
    verified_iswm = _verify_iswm_artifacts_for_removal(manifest)

    # 规划源文件名恢复到接管前的 exact originally_disabled 状态
    rename_pairs: list[tuple[Path, Path]] = []
    kept_disabled: list[Path] = []
    for ms in manifest.sources:
        enabled_p = ms.source_path
        disabled_p = ms.disabled_path or enabled_p.with_name(_ensure_disabled_name(enabled_p.name))
        if ms.originally_disabled:
            # 接管前本就处于 DISABLED*
            if disabled_p.is_file():
                kept_disabled.append(disabled_p)
            elif enabled_p.is_file():
                rename_pairs.append((enabled_p, disabled_p))
        else:
            # 接管前原本处于启用态
            if enabled_p.is_file():
                continue
            if disabled_p.is_file():
                rename_pairs.append((disabled_p, enabled_p))

    deleted: list[Path] = []
    restored: list[Path] = []
    completed_renames: list[tuple[Path, Path]] = []
    pre_restore_snapshots: dict[Path, bytes | None] = {}
    manifest_bytes = manifest.file_path.read_bytes()

    try:
        for path in verified_iswm:
            _emit(progress_cb, f"正在移除 ISWM 产物：{path}")
            try:
                path.unlink()
            except OSError as exc:
                raise MergeError(f"移除 ISWM 产物失败 {path}: {exc}") from exc
            deleted.append(path)

        for src, dst in rename_pairs:
            _emit(progress_cb, f"正在恢复源文件名：{src.name} → {dst.name}")
            try:
                src.rename(dst)
            except OSError as exc:
                raise MergeError(f"恢复源文件名失败 {src}: {exc}") from exc
            completed_renames.append((src, dst))

        for dest, raw in archived_blobs:
            pre_restore_snapshots[dest] = dest.read_bytes() if dest.exists() else None
            _emit(progress_cb, f"正在还原接管前文件：{dest}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write_bytes(dest, raw)
            restored.append(dest)

        manifest.file_path.unlink()
        if snap_dir.exists():
            shutil.rmtree(snap_dir)
    except Exception as exc:
        failures: list[str] = []
        failures.extend(_restore_outputs(pre_restore_snapshots))
        for src, dst in reversed(completed_renames):
            try:
                dst.rename(src)
            except OSError as r_exc:
                failures.append(f"回滚重命名 {src} 失败：{r_exc}")
        for path in reversed(deleted):
            try:
                _atomic_write_bytes(path, verified_iswm[path])
            except MergeError as r_exc:
                failures.append(str(r_exc))
        if not manifest.file_path.exists():
            try:
                _atomic_write_bytes(manifest.file_path, manifest_bytes)
            except MergeError as r_exc:
                failures.append(str(r_exc))
        detail = f"；回滚异常：{'；'.join(failures)}" if failures else ""
        if isinstance(exc, MergeError):
            raise MergeError(f"{exc}{detail}") from exc
        raise MergeError(f"回滚接管失败：{exc}{detail}") from exc

    _emit(progress_cb, "已回滚到接管前状态。")
    return RestoreResult(
        mode="rollback_takeover",
        deleted_files=tuple(deleted),
        restored_files=tuple(restored),
        renamed_paths=tuple(completed_renames),
        kept_disabled_paths=tuple(kept_disabled),
    )


def split_and_enable_all(
    root: str | Path,
    *,
    project_root: Path | None = None,
    progress_cb: ProgressCallback | None = None,
) -> RestoreResult:
    """完全拆分为独立源 Mod：删除 ISWM master/namespace，启用参与切换与被 ISWM 禁用的源 INI，保留原本已禁用项。"""
    base = Path(root).expanduser().resolve()
    manifest = load_merge_manifest_v2(base, project_root=project_root)
    if manifest is None:
        raise MergeError("当前目录不存在活动合并记录，无法执行拆分恢复")

    verified_iswm = _verify_iswm_artifacts_for_removal(manifest)

    rename_pairs: list[tuple[Path, Path]] = []
    kept_disabled: list[Path] = []
    for ms in manifest.sources:
        enabled_p = ms.source_path
        disabled_p = ms.disabled_path
        if ms.role == "disable" and ms.originally_disabled:
            # 原本就处于禁用/已吸收/被排除状态：绝不误启用！
            if disabled_p is not None and disabled_p.is_file():
                kept_disabled.append(disabled_p)
            continue
        if disabled_p is None:
            continue
        if enabled_p.exists() and disabled_p.exists():
            raise MergeError(f"源 INI 与禁用 INI 同时存在：{enabled_p}")
        if enabled_p.is_file():
            continue
        if not disabled_p.is_file():
            raise MergeError(f"对应禁用 INI 不存在：{disabled_p}")
        rename_pairs.append((disabled_p, enabled_p))

    deleted: list[Path] = []
    completed_renames: list[tuple[Path, Path]] = []
    manifest_bytes = manifest.file_path.read_bytes()

    try:
        for path in verified_iswm:
            _emit(progress_cb, f"正在删除受管文件：{path}")
            try:
                path.unlink()
            except OSError as exc:
                raise MergeError(f"删除受管文件失败 {path}: {exc}") from exc
            deleted.append(path)

        for src, dst in rename_pairs:
            _emit(progress_cb, f"正在重新启用：{src}")
            try:
                src.rename(dst)
            except OSError as exc:
                raise MergeError(f"重新启用失败 {src}: {exc}") from exc
            completed_renames.append((src, dst))

        manifest.file_path.unlink()
        if manifest.takeover_snapshot_id:
            snap_dir = _snapshot_dir_for(
                base,
                snapshot_id=manifest.takeover_snapshot_id,
                project_root=project_root,
            )
            if snap_dir.exists():
                shutil.rmtree(snap_dir, ignore_errors=True)
    except Exception as exc:
        failures: list[str] = []
        for src, dst in reversed(completed_renames):
            try:
                dst.rename(src)
            except OSError as r_exc:
                failures.append(f"恢复 {src} 失败：{r_exc}")
        for path in reversed(deleted):
            try:
                _atomic_write_bytes(path, verified_iswm[path])
            except MergeError as r_exc:
                failures.append(str(r_exc))
        if not manifest.file_path.exists():
            try:
                _atomic_write_bytes(manifest.file_path, manifest_bytes)
            except MergeError as r_exc:
                failures.append(str(r_exc))
        detail = f"；回滚异常：{'；'.join(failures)}" if failures else ""
        if isinstance(exc, MergeError):
            raise MergeError(f"{exc}{detail}") from exc
        raise MergeError(f"拆分恢复失败：{exc}{detail}") from exc

    _emit(progress_cb, "拆分并启用独立源 Mod 完成。")
    return RestoreResult(
        mode="split_enable_all",
        deleted_files=tuple(deleted),
        restored_files=(),
        renamed_paths=tuple(completed_renames),
        kept_disabled_paths=tuple(kept_disabled),
    )
