"""ini 备份模块。

策略：
- 工程目录 `projects/ini-switch-maker/`（相对项目根的 cwd）。
- 备份文件路径 `projects/ini-switch-maker/backups/<stem>/<YYYYMMDD-HHMMSS>.ini`。
- 同一 ini 内容 sha256 已经存在过备份，则跳过，避免反复打开同一文件产生大量重复。
- 备份失败抛 BackupError，调用方决定如何告知用户。
"""
from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


class BackupError(RuntimeError):
    """备份失败。"""


@dataclass(frozen=True)
class BackupResult:
    """单次备份的结果。"""
    backed_up: bool  # True=新写了一份；False=已有相同内容备份，跳过
    backup_path: Path  # 本次（新）写入或匹配上的现有备份的路径
    source_sha256: str  # 源文件内容的完整 sha256（hex 小写）


def _project_root() -> Path:
    """工程根：当前进程 cwd 下的 projects/ini-switch-maker。

    放 cwd 是为了让开发期把工程目录随项目目录走，部署后再考虑切到用户目录。
    """
    return Path.cwd() / "projects" / "ini-switch-maker"


def _backup_dir(ini_path: Path) -> Path:
    return _project_root() / "backups" / ini_path.stem


def _sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _find_existing_backup_with_same_content(
    backup_dir: Path, target_sha: str
) -> Path | None:
    """如果 backup_dir 下已有某 .ini 内容 sha 等于 target_sha，返回它。"""
    if not backup_dir.is_dir():
        return None
    for p in backup_dir.glob("*.ini"):
        try:
            if _sha256_of(p) == target_sha:
                return p
        except OSError:
            continue
    return None


def backup_ini(ini_path: str | Path) -> BackupResult:
    """对 ini_path 做一次备份。已有相同内容备份则跳过。"""
    src = Path(ini_path)
    if not src.is_file():
        raise BackupError(f"源文件不存在：{src}")

    try:
        sha = _sha256_of(src)
    except OSError as e:
        raise BackupError(f"读取源文件失败：{e}") from e

    bdir = _backup_dir(src)
    existing = _find_existing_backup_with_same_content(bdir, sha)
    if existing is not None:
        return BackupResult(backed_up=False, backup_path=existing, source_sha256=sha)

    try:
        bdir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise BackupError(f"创建备份目录失败：{e}") from e

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    dst = bdir / f"{ts}.ini"
    try:
        shutil.copy2(src, dst)
    except OSError as e:
        raise BackupError(f"复制备份失败：{e}") from e

    return BackupResult(backed_up=True, backup_path=dst, source_sha256=sha)
