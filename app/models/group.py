"""切换组方案数据模型。"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class GroupMember:
    """组成员 = 一个 DrawCall 的稳定引用（用于跨版本迁移）。"""

    section: str
    """所属 TextureOverride 节名。"""

    index_in_section: int
    """该节内第几个 drawindexed（0-based）。"""

    label_snapshot: str
    """创建时的部位名快照，用于增量迁移的标签匹配。"""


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


@dataclass
class SwitchProject:
    """一个工程文件 = 一份源 ini + 一套切换组方案。"""

    source_ini_name: str
    """源 ini 文件名（不含路径），用于跨机器迁移时的人类标识。"""

    source_sha256: str
    """打开时的源 ini 内容 sha256，迁移触发依据。"""

    backup_path: str
    """工具备份目录里的副本绝对路径。"""

    groups: list[Group] = field(default_factory=list)
