"""切换组方案数据模型。"""
from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Literal

SIMPLE_SKIP_SECTION_PREFIX = "TextureOverride"
DEFAULT_FIXED_GROUP_NAME = "常显"
LINK_MODES: tuple[str, ...] = ("any", "all", "none")
LinkMode = Literal["any", "all", "none"]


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


@dataclass
class BundleMember:
    """引用工程级 PartBundle 的虚拟成员。"""

    bundle_id: str
    """对应的 PartBundle.id。"""


@dataclass
class PartBundle:
    """部件打包件：将多个永远同显同隐的 DrawIndexedMember 捆绑为一个逻辑整体。"""

    id: str
    """工程内唯一标识，如 "b1"。"""

    name: str
    """用户自定义的打包件显示名，如 "上衣"。"""

    members: list[DrawIndexedMember] = field(default_factory=list)
    """打包包含的原始 DrawIndexedMember（可跨不同 TextureOverride 节）。"""


type SwitchMember = DrawIndexedMember | SimpleSkipMember | BundleMember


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
    if isinstance(left, BundleMember) and isinstance(right, BundleMember):
        return left.bundle_id == right.bundle_id
    return False


def member_identity(member: SwitchMember) -> tuple[str, ...]:
    """返回成员的稳定身份键，用于跨挂载点匹配（与 same_member 同语义）。"""
    if isinstance(member, DrawIndexedMember):
        return ("drawindexed", member.section, member.label, member.raw_args)
    if isinstance(member, BundleMember):
        return ("bundle", member.bundle_id)
    return ("simple_skip", member.section.casefold(), member.hash)


def bundles_map(
    part_bundles: Sequence[PartBundle] | None,
) -> dict[str, PartBundle]:
    """按 bundle.id 构建快查表。"""
    if not part_bundles:
        return {}
    return {bundle.id: bundle for bundle in part_bundles}


def expand_member(
    member: SwitchMember,
    bundles_by_id: dict[str, PartBundle] | None = None,
) -> list[DrawIndexedMember | SimpleSkipMember]:
    """将虚拟打包件展开为底层原子成员；普通与简单跳过成员原样返回。"""
    if isinstance(member, BundleMember):
        if not bundles_by_id:
            return []
        bundle = bundles_by_id.get(member.bundle_id)
        return list(bundle.members) if bundle is not None else []
    return [member]


@dataclass
class FixedGroup:
    """兼容过渡期的常显成员容器；运行时已统一收拢至内置默认常显组。"""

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
    """本挂载点独立的变量名（带 $ 前缀），例如 "$leg1"。无切换组为空串。"""

    members: list[SwitchMember] = field(default_factory=list)
    """本挂载点的成员；子组仅能包含父档已勾选的成员。"""

    stages: list[list[int]] = field(default_factory=list)
    """本挂载点档位矩阵。stages[档位N] = members 中索引的列表。"""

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
    """统一部件组模型：通过 enable_switch 与 enable_condition 覆盖全部 4 种形态。"""

    name: str
    """组名，用户自取，例如 "腿部"。"""

    key: str = ""
    """按键，例如 "VK_DOWN"；enable_switch=False 时为空串。"""

    back: str = ""
    """可选的反向循环按键，例如 "VK_LEFT"；为空时不生成 back 行。"""

    slots: list[StageSlot] = field(default_factory=list)
    """本组的挂载点列表。根组与无切换组恒 1 个；子组每挂一个父档就有一个。"""

    children: list[Group] = field(default_factory=list)
    """本组下的子组；仅 enable_switch=True 的组允许挂载子组。"""

    enable_switch: bool = True
    """是否启用按键切换（False 时为单列「显示」勾选模式，无按键/变量）。"""

    enable_condition: bool = False
    """是否启用生效前提（True 时按 condition_mode 与 condition_triggers 推导门控条件）。"""

    condition_mode: LinkMode = "any"
    """前提触发模式："any"（任一显示）| "all"（全部显示）| "none"（全不显示）。"""

    condition_triggers: list[SwitchMember] = field(default_factory=list)
    """前提监听的目标成员列表。"""

    is_default_fixed: bool = False
    """是否为内置不可删除的默认「常显」组。"""


def make_default_fixed_group(name: str = DEFAULT_FIXED_GROUP_NAME) -> Group:
    """创建内置不可删除的默认「常显」组（无切换、无前提、单列勾选模式）。"""
    return Group(
        name=name,
        key="",
        back="",
        slots=[StageSlot(parent_slot=0, parent_stage=0, var="", members=[], stages=[[]])],
        children=[],
        enable_switch=False,
        enable_condition=False,
        condition_mode="any",
        condition_triggers=[],
        is_default_fixed=True,
    )


def find_default_fixed_group(groups: Sequence[Group]) -> Group | None:
    """在顶层组列表中查找内置默认常显组。"""
    for group in groups:
        if group.is_default_fixed:
            return group
    return None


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