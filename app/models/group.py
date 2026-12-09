"""切换组方案数据模型。"""
from __future__ import annotations

from collections.abc import Iterator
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


def member_identity(member: SwitchMember) -> tuple[str, ...]:
    """返回成员的稳定身份键，用于跨挂载点匹配（与 same_member 同语义）。"""
    if isinstance(member, DrawIndexedMember):
        return ("drawindexed", member.section, member.label, member.raw_args)
    return ("simple_skip", member.section.casefold(), member.hash)


@dataclass
class FixedGroup:
    """常显成员组；不生成变量、按键或档位。"""

    members: list[SwitchMember] = field(default_factory=list)


@dataclass
class StageSlot:
    """一个挂载点：子组挂在父组某档位上的一份独立数据。

    parent_slot / parent_stage 共同定位挂载位置（父组的 slots 索引与该
    slot 下的档位）。根组恒有且仅有一个 slot，其 parent_slot / parent_stage
    无意义（固定为 0）。
    """

    parent_slot: int = 0
    """挂载的父组 slots 索引；根组固定为 0。"""

    parent_stage: int = 0
    """挂载的父组档位；根组固定为 0。"""

    var: str = ""
    """本挂载点独立的变量名（带 $ 前缀），例如 "$leg1"。"""

    members: list[SwitchMember] = field(default_factory=list)
    """本挂载点的成员；子组仅能包含父档已勾选的成员。"""

    stages: list[list[int]] = field(default_factory=list)
    """本挂载点档位矩阵。stages[档位N] = members 中索引的列表。档 0 通常为空。"""

    stage_names: list[str] = field(default_factory=list)
    """可选的档位显示名称（纯 UI/工程元数据，不影响 INI 输出）。"""

    def sync_stage_names(self) -> None:
        """使 stage_names 长度与 stages 保持一致。"""
        n = len(self.stages)
        if len(self.stage_names) < n:
            self.stage_names.extend("" for _ in range(n - len(self.stage_names)))
        elif len(self.stage_names) > n:
            del self.stage_names[n:]

    def stage_short_name(self, idx: int) -> str:
        """返回第 idx 档的自定义名称（去首尾空白），未命名时返回空串。"""
        if 0 <= idx < len(self.stage_names):
            return self.stage_names[idx].strip()
        return ""

    def stage_label(self, idx: int, *, fallback_prefix: str = "档") -> str:
        """返回第 idx 档的可读标签：有自定义名时为 '0 · 穿鞋'，否则为 '档 0'。"""
        name = self.stage_short_name(idx)
        if name:
            return f"{idx} · {name}"
        return f"{fallback_prefix} {idx}"


@dataclass
class Group:
    """一个切换组：共享按键，多个挂载点，若干子组。"""

    name: str
    """组名，用户自取，例如 "腿部"。"""

    key: str
    """按键，例如 "VK_DOWN"。"""

    back: str = ""
    """可选的反向循环按键，例如 "VK_LEFT"；为空时不生成 back 行。"""

    slots: list[StageSlot] = field(default_factory=list)
    """本组的挂载点列表。根组恒 1 个；子组每挂一个父档就有一个。"""

    children: list[Group] = field(default_factory=list)
    """本组下的子组；子组通过自己的 slots 记录挂在本组哪个档位。"""


# ---- 递归辅助 ----

def iter_groups(root: Group) -> Iterator[Group]:
    """前序遍历整棵组子树（含 root 自身）。"""
    yield root
    for child in root.children:
        yield from iter_groups(child)


def iter_slots(root: Group) -> Iterator[tuple[Group, int, StageSlot]]:
    """遍历组子树的所有挂载点，产出 (所属组, slots 索引, slot)。"""
    for slot_index, slot in enumerate(root.slots):
        yield root, slot_index, slot
    for child in root.children:
        yield from iter_slots(child)


def find_group_parent(root: Group, target: Group) -> tuple[Group, int] | None:
    """返回 target 的直接父组及其在父组 children 中的索引。

    target 是 root 自身时返回 None（root 没有父组）。
    """
    for index, child in enumerate(root.children):
        if child is target:
            return root, index
        found = find_group_parent(child, target)
        if found is not None:
            return found
    return None