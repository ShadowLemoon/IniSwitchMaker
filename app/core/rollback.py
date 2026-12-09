"""ini 回滚点模块。

回滚点只在覆盖源 ini 前创建，用于把当前磁盘文件恢复到某个历史版本。
不在打开 ini 时自动创建。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.core.config import default_data_root

FORMAT_VERSION = 1
MAX_ROLLBACK_POINTS = 30
_PROJECT_ROOT_DEFAULT = default_data_root()


class RollbackError(RuntimeError):
    """回滚点创建或恢复失败。"""


@dataclass(frozen=True)
class RollbackEntry:
    """单个回滚点。"""
    ini_path: Path
    meta_path: Path
    source_ini_path: Path
    created_at: str
    reason: str
    source_sha256: str
    size_bytes: int


def _project_root() -> Path:
    return _PROJECT_ROOT_DEFAULT


def _path_hash6(ini_path: Path) -> str:
    abs_str = str(ini_path.resolve()).lower()
    return hashlib.sha256(abs_str.encode("utf-8")).hexdigest()[:6]


def _rollback_dir(ini_path: Path) -> Path:
    return _project_root() / "rollbacks" / f"{ini_path.stem}-{_path_hash6(ini_path)}"


def _sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _same_path(a: Path, b: Path) -> bool:
    return str(a.resolve()).lower() == str(b.resolve()).lower()


def _snapshot_from_meta(meta_path: Path) -> Path | None:
    current = meta_path.with_suffix(".ini.bak")
    if current.is_file():
        return current
    legacy = meta_path.with_suffix(".ini")
    if legacy.is_file():
        return legacy
    return None


def _entry_from_meta(meta_path: Path, source_ini_path: Path) -> RollbackEntry | None:
    ini_path = _snapshot_from_meta(meta_path)
    if ini_path is None:
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("format_version") != FORMAT_VERSION:
        return None
    try:
        recorded_source = Path(str(data.get("source_ini_path", "")))
        if not _same_path(recorded_source, source_ini_path):
            return None
        created_at = str(data.get("created_at", ""))
        reason = str(data.get("reason", ""))
        source_sha256 = str(data.get("source_sha256", ""))
        size_bytes = int(data.get("size_bytes", 0))
    except (OSError, TypeError, ValueError):
        return None
    if not created_at or not reason or not source_sha256:
        return None
    return RollbackEntry(
        ini_path=ini_path,
        meta_path=meta_path,
        source_ini_path=recorded_source,
        created_at=created_at,
        reason=reason,
        source_sha256=source_sha256,
        size_bytes=size_bytes,
    )


def list_rollback_points(ini_path: str | Path) -> list[RollbackEntry]:
    """列出某个源 ini 的回滚点，最新在前。"""
    src = Path(ini_path)
    rdir = _rollback_dir(src)
    if not rdir.is_dir():
        return []
    entries = [
        entry for entry in (_entry_from_meta(p, src) for p in rdir.glob("*.json"))
        if entry is not None
    ]
    entries.sort(key=lambda e: (e.created_at, e.ini_path.name), reverse=True)
    return entries


def _prune_old_points(ini_path: Path) -> None:
    entries = list_rollback_points(ini_path)
    for entry in entries[MAX_ROLLBACK_POINTS:]:
        for p in (entry.ini_path, entry.meta_path):
            try:
                p.unlink()
            except OSError:
                pass


def create_rollback_point(ini_path: str | Path, reason: str) -> RollbackEntry:
    """复制当前磁盘源 ini，创建一个可恢复的回滚点。"""
    src = Path(ini_path)
    if not src.is_file():
        raise RollbackError(f"源文件不存在：{src}")
    if not reason:
        raise RollbackError("回滚原因不能为空")

    try:
        source_sha256 = _sha256_of(src)
        size_bytes = src.stat().st_size
    except OSError as e:
        raise RollbackError(f"读取源文件失败：{e}") from e

    rdir = _rollback_dir(src)
    try:
        rdir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise RollbackError(f"创建回滚目录失败：{e}") from e

    now = datetime.now().astimezone()
    name = now.strftime("%Y%m%d-%H%M%S-%f")
    dst = rdir / f"{name}.ini.bak"
    meta = rdir / f"{name}.json"
    tmp_meta = meta.with_suffix(meta.suffix + ".tmp")
    payload = {
        "format_version": FORMAT_VERSION,
        "source_ini_path": str(src.resolve()),
        "created_at": now.isoformat(timespec="seconds"),
        "reason": reason,
        "source_sha256": source_sha256,
        "size_bytes": size_bytes,
    }

    try:
        shutil.copy2(src, dst)
        tmp_meta.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_meta, meta)
    except OSError as e:
        for p in (dst, tmp_meta, meta):
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass
        raise RollbackError(f"创建回滚点失败：{e}") from e

    entry = RollbackEntry(
        ini_path=dst,
        meta_path=meta,
        source_ini_path=src.resolve(),
        created_at=payload["created_at"],
        reason=reason,
        source_sha256=source_sha256,
        size_bytes=size_bytes,
    )
    if reason != "before_restore":
        _prune_old_points(src)
    return entry


def relocate_rollback_points(old_ini_path: str | Path, new_ini_path: str | Path) -> int:
    """把旧路径的回滚点移到新路径目录，并改写元数据中的源路径。返回移动数量。"""
    old, new = Path(old_ini_path), Path(new_ini_path)
    old_dir, new_dir = _rollback_dir(old), _rollback_dir(new)
    if not old_dir.is_dir() or old_dir == new_dir:
        return 0
    new_dir.mkdir(parents=True, exist_ok=True)
    moved = 0
    for meta in sorted(old_dir.glob("*.json")):
        snapshot = _snapshot_from_meta(meta)
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if snapshot is None or not isinstance(data, dict):
            continue
        dst_meta, dst_snap = new_dir / meta.name, new_dir / snapshot.name
        if dst_meta.exists() or dst_snap.exists():
            continue
        data["source_ini_path"] = str(new.resolve())
        tmp = dst_meta.with_suffix(dst_meta.suffix + ".tmp")
        shutil.move(str(snapshot), dst_snap)
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, dst_meta)
        meta.unlink()
        moved += 1
    try:
        old_dir.rmdir()
    except OSError:
        pass
    return moved


def restore_rollback_point(entry: RollbackEntry) -> None:
    """用回滚点原子覆盖它记录的源 ini。"""
    if not entry.ini_path.is_file():
        raise RollbackError(f"回滚文件不存在：{entry.ini_path}")
    target = entry.source_ini_path
    tmp = target.with_suffix(target.suffix + ".rollback-tmp")
    try:
        shutil.copy2(entry.ini_path, tmp)
        os.replace(tmp, target)
    except OSError as e:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise RollbackError(f"恢复回滚点失败：{e}") from e
