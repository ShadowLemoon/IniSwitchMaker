"""游戏模板：对齐 XXMITools 各游戏 ini 模板的 $active = 1 位置。

参考：https://github.com/leotorrez/XXMITools/tree/main/templates

| 游戏  | 有 blend_vb       | 无 blend_vb |
|-------|-------------------|-------------|
| HSR   | [Blend] 节末尾    | [Position] 节末尾 |
| ZZZ   | [Blend] 节末尾    | [Position] 节末尾 |
| GI    | [Position] 节末尾 | [Position] 节末尾 |
| HI3   | [Position] 节末尾 | [Position] 节末尾 |
| HI3P2 | [Position] 节末尾 | [Position] 节末尾 |

判定游戏类型：从 ini 的资源命名空间猜（ `SRMI` / `GIMI` / `HIMI` / `ZZMI` 等）。
"""
from __future__ import annotations

import re
from enum import Enum


class GameKind(str, Enum):
    AUTO = "auto"     # UI 上让 ini 自动判定
    HSR = "hsr"
    GI = "gi"
    HI3 = "hi3"
    HI3P2 = "hi3p2"
    ZZZ = "zzz"
    UNKNOWN = "unknown"


# 资源命名空间 -> 游戏类型
_NAMESPACE_MAP = {
    "SRMI": GameKind.HSR,
    "GIMI": GameKind.GI,
    "HIMI": GameKind.HI3,
    "ZZMI": GameKind.ZZZ,
    # HI3 Part2 用 HI2MI 命名空间（参考模板里的写法）
    "HI2MI": GameKind.HI3P2,
}

_GI_BLEND_VB1_RE = re.compile(r"^\s*vb1\s*=\s*.*blend", re.IGNORECASE)


def detect_game(raw_lines: list[str]) -> GameKind:
    """从 ini 内容猜测游戏类型。猜不到返回 UNKNOWN。

    两阶段判定：
    1. 强信号：显式资源/变量/命令列表命名空间（SRMI/GIMI/ZZMI/HIMI/HI2MI）。
    2. 兜底信号（仅在无显式命名空间时使用，均为高纯度游戏特征）：
       - ORFix（CommandList\\global\\ORFix\\）或 vb1 = ...Blend → GI
       - RabbitFX 命名空间或 CommandListSkinTexture → ZZZ
    """
    # 1. 强信号：显式命名空间（忽略大小写）
    for line in raw_lines:
        stripped = line.lstrip()
        if stripped.startswith(";"):
            continue
        low = stripped.lower()
        for ns, kind in _NAMESPACE_MAP.items():
            ns_low = ns.lower()
            if (
                f"resource\\{ns_low}\\" in low
                or f"$\\{ns_low}\\" in low
                or f"commandlist\\{ns_low}\\" in low
            ):
                return kind

    # 2. 高纯度生态/管线特征兜底
    fallback: GameKind | None = None
    for line in raw_lines:
        stripped = line.lstrip()
        if stripped.startswith(";"):
            continue
        low = stripped.lower()
        if "commandlist\\global\\orfix\\" in low:
            return GameKind.GI
        if "resource\\rabbitfx\\" in low or "$\\rabbitfx\\" in low or "commandlistskintexture" in low:
            return GameKind.ZZZ
        if fallback is None and _GI_BLEND_VB1_RE.match(stripped):
            fallback = GameKind.GI

    return fallback or GameKind.UNKNOWN


def _section_has_blend_resource(raw_lines: list[str], start: int, end: int) -> bool:
    """节内是否有 Resource*Blend 引用——判断该节属于 'blend_vb component'。"""
    for i in range(start + 1, end):
        s = raw_lines[i]
        if "Blend" in s and ("Resource" in s or "vb" in s.lower()):
            return True
    return False


def active_target_section(
    game: GameKind,
    raw_lines: list[str],
    texture_sections: list[tuple[str, int, int]],
) -> str | None:
    """根据游戏类型决定 $active = 1 写在哪个 TextureOverride 节末尾。

    返回节名；找不到则返回 None。
    """
    if not texture_sections:
        return None

    # HSR / ZZZ：优先放在 [TextureOverride*Blend]
    if game in (GameKind.HSR, GameKind.ZZZ):
        for name, _s, _e in texture_sections:
            if name.endswith("Blend"):
                return name

    # GI / HI3 / HI3P2 / 兜底：放在 [TextureOverride*Position]
    for name, _s, _e in texture_sections:
        if name.endswith("Position"):
            return name

    # 都没有：取第一个不含 match_first_index 的节（避免落到部位节）
    for name, s, e in texture_sections:
        is_part = False
        for i in range(s + 1, e):
            if raw_lines[i].strip().lower().startswith("match_first_index"):
                is_part = True
                break
        if not is_part:
            return name

    # 最后兜底：第一个节
    return texture_sections[0][0]


# UI 下拉用的展示名
GAME_DISPLAY_NAMES: dict[GameKind, str] = {
    GameKind.AUTO: "自动识别",
    GameKind.HSR: "崩坏：星穹铁道",
    GameKind.GI: "原神",
    GameKind.HI3: "崩坏 3",
    GameKind.HI3P2: "崩坏 3 Part 2",
    GameKind.ZZZ: "绝区零",
    GameKind.UNKNOWN: "未知",
}
