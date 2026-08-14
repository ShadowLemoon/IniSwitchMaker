"""切换组方案数据模型。"""
from __future__ import annotations

from dataclasses import dataclass, field

SIMPLE_SKIP_SECTION_PREFIX = "TextureOverride"


@dataclass
class DrawIndexedMember:
    """引用原 INI 中一条 drawindexed 的组成员。"""

    section: str
    """所属 TextureOverride 节名。"""

    label: str
    """部位名（含 "(顶点数)" 后缀）。"""

    raw_args: str
    """drawindexed 的参数原文，如 "846, 2400, 0"。"""


@dataclass
class SimpleSkipMember:
    """由工具创建的简单 IB 跳过成员。"""

    section: str
    """新建的 TextureOverride 节名。"""

    hash: str
    """IB hash 原文。"""

    @property
    def name(self) -> str:
        """用于界面展示的名称，即去掉固定前缀后的 Section 后缀。"""
        return self.section.removeprefix(SIMPLE_SKIP_SECTION_PREFIX)


type SwitchMember = DrawIndexedMember | SimpleSkipMember


def same_member(left: SwitchMember, right: SwitchMember) -> bool:
    """判断两个成员是否表示同一业务成员。"""
    if isinstance(left, DrawIndexedMember) and isinstance(right, DrawIndexedMember):
        return (
            left.section == right.section
            and left.label == right.label
            and left.raw_args == right.raw_args
        )
    if isinstance(left, SimpleSkipMember) and isinstance(right, SimpleSkipMember):
        return (
            left.section.casefold() == right.section.casefold()
            and left.hash == right.hash
        )
    return False


@dataclass
class FixedGroup:
    """常显成员组；不生成变量、按键或档位。"""

    members: list[SwitchMember] = field(default_factory=list)


@dataclass
class Group:
    """一个切换组：一个变量、一个按键、若干成员、若干档位。"""

    name: str
    """组名，用户自取，例如 "胸甲"。"""

    key: str
    """按键，例如 "VK_UP"。"""

    var: str
    """变量名（带 $ 前缀），例如 "$chest"。"""

    members: list[SwitchMember] = field(default_factory=list)
    """普通 drawindexed 成员或简单 IB 跳过成员。"""

    stages: list[list[int]] = field(default_factory=list)
    """档位矩阵。stages[档位N] = members 中索引的列表。档 0 通常为空。"""

    back: str = ""
    """可选的反向循环按键，例如 "VK_LEFT"；为空时不生成 back 行。"""
