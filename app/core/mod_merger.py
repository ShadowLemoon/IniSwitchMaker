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
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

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
MERGE_MANIFEST_VERSION = 1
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
    if not isinstance(data, dict) or data.get("format_version") != MERGE_MANIFEST_VERSION:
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
        "format_version": MERGE_MANIFEST_VERSION,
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
