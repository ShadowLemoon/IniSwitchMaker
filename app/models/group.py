"""切换组方案数据模型。"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class GroupMember:
    """组成员 = 一个 DrawCall 的稳定引用。

    用 (section, label, raw_args) 作部位身份；不依赖 parser 分配的 index——
    那个会随节内出现顺序变（用户加 if/elif 后再 parse，顺序就变了）。
    """

    section: str
    """所属 TextureOverride 节名。"""

    label: str
    """部位名（含 "(顶点数)" 后缀）。"""

    raw_args: str
    """drawindexed 的参数原文，如 "846, 2400, 0"。与 label 一起构成部位身份。"""


@dataclass
class Group:
    """一个切换组：一个变量、一个按键、若干成员、若干档位。"""

    name: str
    """组名，用户自取，例如 "胸甲"。"""

    key: str
    """按键，例如 "VK_UP"。"""

    var: str
    """变量名（带 $ 前缀），例如 "$chest"。"""

    members: list[GroupMember] = field(default_factory=list)
    """组成员列表。"""

    stages: list[list[int]] = field(default_factory=list)
    """档位矩阵。stages[档位N] = members 中索引的列表。档 0 通常为空。"""
