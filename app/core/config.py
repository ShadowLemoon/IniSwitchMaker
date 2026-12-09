"""应用路径与持久化配置（语言 / 主题）。

路径规则：
    - PyInstaller 打包运行（sys.frozen）时以可执行文件所在目录为基准，
      绝不使用临时解压目录 sys._MEIPASS 存放持久化数据。
    - 源码运行时以仓库根目录为基准，不依赖当前工作目录（CWD）。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Final

VALID_LOCALES: Final[tuple[str, ...]] = ("system", "zh_CN", "en_US")
VALID_THEMES: Final[tuple[str, ...]] = ("auto", "light", "dark")

DEFAULT_LOCALE: Final = "system"
DEFAULT_THEME: Final = "auto"


def app_base_dir() -> Path:
    """返回应用持久化数据基准目录（兼容 PyInstaller 打包与任意 CWD）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def default_data_root() -> Path:
    """返回默认数据根目录：`<app_base_dir>/projects/ini-switch-maker`。"""
    return app_base_dir() / "projects" / "ini-switch-maker"


_CONFIG_ROOT_DEFAULT: Path = default_data_root()


def _config_root() -> Path:
    return _CONFIG_ROOT_DEFAULT


def config_path() -> Path:
    """返回应用配置文件路径。"""
    return _config_root() / "config.json"


@dataclass(frozen=True)
class AppConfig:
    locale: str = DEFAULT_LOCALE
    theme: str = DEFAULT_THEME


def _normalize_locale(value: object) -> str:
    if isinstance(value, str) and value in VALID_LOCALES:
        return value
    return DEFAULT_LOCALE


def _normalize_theme(value: object) -> str:
    if isinstance(value, str) and value in VALID_THEMES:
        return value
    return DEFAULT_THEME


def load_app_config() -> AppConfig:
    """读取应用配置；文件缺失、损坏或字段非法时安全回退默认值。"""
    path = config_path()
    if not path.is_file():
        return AppConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return AppConfig()
    if not isinstance(raw, dict):
        return AppConfig()
    return AppConfig(
        locale=_normalize_locale(raw.get("locale")),
        theme=_normalize_theme(raw.get("theme")),
    )


def save_app_config(
    config: AppConfig | None = None,
    *,
    locale: str | None = None,
    theme: str | None = None,
) -> AppConfig:
    """原子保存应用配置到 `config.json`。"""
    base = config if config is not None else load_app_config()
    normalized = AppConfig(
        locale=_normalize_locale(base.locale if locale is None else locale),
        theme=_normalize_theme(base.theme if theme is None else theme),
    )
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {"locale": normalized.locale, "theme": normalized.theme},
        ensure_ascii=False,
        indent=2,
    ) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        prefix=".config.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return normalized
