"""嵌套切换组专项测试。

覆盖计划「应有测试」中与嵌套相关的核心项：
- 2×2 树 Writer 输出（Key condition、独立变量、直出块与子组块）
- 直出成员判定（未接管直出一次、被接管不输出）
- 不同挂载点不同档位数
- condition 追加而非替换、三层路径
- 混合深度
- Key 命名由变量生成与原 INI 冲突
- JSON slots/children 递归、旧格式兼容、非法挂载丢弃、var 补齐
- 迁移递归
- 归属：同链可重复、跨链互斥、候选池
- 联动：删档解除/拦截、删父组拦截、级联清理、档位重排同步
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.core import project
from app.core.ini_parser import parse_ini
from app.core.ini_writer import (
    group_key_section_conflicts,
    render_full_ini,
    slot_key_section_name,
    slot_path_conditions,
)
from app.core.migrator import apply_migration, member_key, prepare_migration
from app.core.preview import render_slot_at_path
from app.models import (
    DrawCall,
    DrawIndexedMember,
    FixedGroup,
    Group,
    IniDocument,
    StageSlot,
    SwitchMember,
)


def draw(section: str, label: str, raw_args: str) -> DrawIndexedMember:
    return DrawIndexedMember(section=section, label=label, raw_args=raw_args)


def make_doc(raw_lines: list[str], sections=None) -> IniDocument:
    """与 parse_ini 等价：真实解析原始行，生成含 sections 的文档。"""
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "sample.ini"
        p.write_text("\n".join(raw_lines), encoding="utf-8")
        doc = parse_ini(p)
        if sections is not None:
            doc.sections = dict(sections)
        return doc


def two_by_two_tree() -> tuple[Group, list[DrawIndexedMember]]:
    """计划驱动场景 2×2 树：鞋(根) + 腿部(子组，两个挂载点)。"""
    body = draw("TextureOverrideBody", "穿鞋身体 (10)", "1, 0, 0")
    white = draw("TextureOverrideBody", "穿鞋身体-白丝 (11)", "2, 0, 0")
    bare_leg = draw("TextureOverrideBody", "穿鞋身体-裸腿 (12)", "3, 0, 0")
    bare = draw("TextureOverrideBody", "裸足身体 (13)", "4, 0, 0")
    white2 = draw("TextureOverrideBody", "裸足身体-白丝 (14)", "5, 0, 0")
    bare2 = draw("TextureOverrideBody", "裸足身体-裸腿 (15)", "6, 0, 0")

    shoes = Group("鞋", "VK_UP")
    shoes.slots = [
        StageSlot(
            var="$shoes",
            members=[body, white, bare_leg, bare, white2, bare2],
            stages=[[0, 1, 2], [3, 4, 5]],
        )
    ]
    leg = Group("腿部", "VK_DOWN")
    leg.slots = [
        StageSlot(parent_slot=0, parent_stage=0, var="$leg1",
                  members=[white, bare_leg], stages=[[0], [1]]),
        StageSlot(parent_slot=0, parent_stage=1, var="$leg2",
                  members=[white2, bare2], stages=[[0], [1]]),
    ]
    shoes.children = [leg]
    return shoes, [body, white, bare_leg, bare, white2, bare2]


BODY_INI = [
    "[TextureOverrideBody]",
    "hash = abcdef12",
    "match_first_index = 0",
    "; 穿鞋身体 (10)",
    "drawindexed = 1, 0, 0",
    "; 穿鞋身体-白丝 (11)",
    "drawindexed = 2, 0, 0",
    "; 穿鞋身体-裸腿 (12)",
    "drawindexed = 3, 0, 0",
    "; 裸足身体 (13)",
    "drawindexed = 4, 0, 0",
    "; 裸足身体-白丝 (14)",
    "drawindexed = 5, 0, 0",
    "; 裸足身体-裸腿 (15)",
    "drawindexed = 6, 0, 0",
    "",
]


class NestedWriterTests(unittest.TestCase):
    def test_two_by_two_tree_renders_conditions_and_blocks(self) -> None:
        shoes, _members = two_by_two_tree()
        text = render_full_ini(make_doc(BODY_INI), [shoes])
        normalized = text.replace("\r\n", "\n")

        # 3 个 Key section：根无路径条件，子挂载点追加路径条件
        self.assertIn("[Keyshoes]\ncondition = $active == 1", normalized)
        self.assertIn("[Keyleg1]\ncondition = $active == 1 && $shoes == 0", normalized)
        self.assertIn("[Keyleg2]\ncondition = $active == 1 && $shoes == 1", normalized)
        # 变量声明全部存在
        self.assertIn("global persist $shoes = 0", normalized)
        self.assertIn("global persist $leg1 = 0", normalized)
        self.assertIn("global persist $leg2 = 0", normalized)

        # 直出成员：穿鞋身体 / 裸足身体 只在父档条件下输出一次
        self.assertEqual(normalized.count("    ; 穿鞋身体 (10)"), 1)
        self.assertEqual(normalized.count("    ; 裸足身体 (13)"), 1)
        self.assertIn("if $shoes == 0\n    ; 穿鞋身体 (10)", normalized)
        self.assertIn("if $shoes == 1\n    ; 裸足身体 (13)", normalized)

        # 子组块：条件为路径 + 自身变量
        self.assertIn(
            "if $shoes == 0 && $leg1 == 0\n    ; 穿鞋身体-白丝 (11)\n"
            "    drawindexed = 2, 0, 0\n"
            "elif $shoes == 0 && $leg1 == 1\n    ; 穿鞋身体-裸腿 (12)\n"
            "    drawindexed = 3, 0, 0\n"
            "endif",
            normalized,
        )
        self.assertIn(
            "if $shoes == 1 && $leg2 == 0\n    ; 裸足身体-白丝 (14)\n"
            "    drawindexed = 5, 0, 0\n"
            "elif $shoes == 1 && $leg2 == 1\n    ; 裸足身体-裸腿 (15)\n"
            "    drawindexed = 6, 0, 0\n"
            "endif",
            normalized,
        )
        # 被接管的成员不会在父档重复输出
        self.assertNotIn("if $shoes == 0\n    ; 穿鞋身体-白丝 (11)", normalized)
        self.assertNotIn("if $shoes == 0\n    ; 穿鞋身体-裸腿 (12)", normalized)

    def test_direct_members_only_once_when_not_taken_over(self) -> None:
        body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        hat = draw("TextureOverrideBody", "帽子 (20)", "7, 0, 0")
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [StageSlot(var="$shoes", members=[body, hat], stages=[[0, 1], []])]
        leg = Group("腿", "VK_DOWN")
        leg.slots = [StageSlot(parent_slot=0, parent_stage=0, var="$leg1",
                               members=[body], stages=[[0]])]
        shoes.children = [leg]
        raw = [
            "[TextureOverrideBody]", "hash = abc",
            "; 身体 (10)", "drawindexed = 1, 0, 0",
            "; 帽子 (20)", "drawindexed = 7, 0, 0", "",
        ]
        text = render_full_ini(make_doc(raw), [shoes])
        normalized = text.replace("\r\n", "\n")
        # hat 未被子组接管 → 直出一次；body 被接管 → 由子组输出
        self.assertEqual(normalized.count("    ; 帽子 (20)"), 1)
        self.assertIn("if $shoes == 0\n    ; 帽子 (20)", normalized)
        self.assertEqual(normalized.count("    ; 身体 (10)"), 1)
        self.assertIn("if $shoes == 0 && $leg1 == 0\n    ; 身体 (10)", normalized)
        self.assertNotIn("if $shoes == 0\n    ; 身体 (10)", normalized)

    def test_parallel_children_split_one_parent_stage(self) -> None:
        body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        hat = draw("TextureOverrideBody", "帽子 (20)", "2, 0, 0")
        coat = draw("TextureOverrideBody", "外套 (30)", "3, 0, 0")
        root = Group("根", "VK_UP")
        root.slots = [
            StageSlot(var="$root", members=[body, hat, coat], stages=[[0, 1, 2]])
        ]
        first = Group("身体", "VK_LEFT")
        first.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$bodyChild",
                      members=[body], stages=[[0]])
        ]
        second = Group("帽子", "VK_RIGHT")
        second.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$hatChild",
                      members=[hat], stages=[[0]])
        ]
        root.children = [first, second]
        raw = [
            "[TextureOverrideBody]", "hash = abc",
            "; 身体 (10)", "drawindexed = 1, 0, 0",
            "; 帽子 (20)", "drawindexed = 2, 0, 0",
            "; 外套 (30)", "drawindexed = 3, 0, 0", "",
        ]

        normalized = render_full_ini(make_doc(raw), [root]).replace("\r\n", "\n")

        self.assertIn(
            "[KeybodyChild]\ncondition = $active == 1 && $root == 0",
            normalized,
        )
        self.assertIn(
            "[KeyhatChild]\ncondition = $active == 1 && $root == 0",
            normalized,
        )
        self.assertIn("if $root == 0\n    ; 外套 (30)", normalized)
        self.assertIn("if $root == 0 && $bodyChild == 0\n    ; 身体 (10)", normalized)
        self.assertIn("if $root == 0 && $hatChild == 0\n    ; 帽子 (20)", normalized)
        self.assertNotIn("if $root == 0\n    ; 身体 (10)", normalized)
        self.assertNotIn("if $root == 0\n    ; 帽子 (20)", normalized)

    def test_mount_points_may_have_different_stage_counts(self) -> None:
        body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        a = draw("TextureOverrideBody", "A (11)", "2, 0, 0")
        b = draw("TextureOverrideBody", "B (12)", "3, 0, 0")
        c = draw("TextureOverrideBody", "C (13)", "4, 0, 0")
        d = draw("TextureOverrideBody", "D (14)", "5, 0, 0")
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [StageSlot(var="$shoes", members=[body, a, b, c, d],
                                 stages=[[0, 1, 2, 3, 4], []] )]
        leg = Group("腿", "VK_DOWN")
        # 穿鞋档 4 档、裸足档 3 档
        leg.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$legShoes",
                      members=[a, b, c, d], stages=[[0], [1], [2], [3]]),
            StageSlot(parent_slot=0, parent_stage=1, var="$legBare",
                      members=[a, b, c], stages=[[0], [1], [2]]),
        ]
        shoes.children = [leg]
        raw = [
            "[TextureOverrideBody]", "hash = abc",
            "; 身体 (10)", "drawindexed = 1, 0, 0",
            "; A (11)", "drawindexed = 2, 0, 0",
            "; B (12)", "drawindexed = 3, 0, 0",
            "; C (13)", "drawindexed = 4, 0, 0",
            "; D (14)", "drawindexed = 5, 0, 0", "",
        ]
        text = render_full_ini(make_doc(raw), [shoes])
        normalized = text.replace("\r\n", "\n")
        self.assertIn("$legShoes = 0,1,2,3", normalized)
        self.assertIn("$legBare = 0,1,2", normalized)
        self.assertIn("if $shoes == 0 && $legShoes == 3", normalized)
        # 裸足挂载点没有第 4 档
        self.assertNotIn("if $shoes == 0 && $legBare == 3", normalized)

    def test_three_level_nesting_accumulates_path_condition(self) -> None:
        body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        leg = draw("TextureOverrideBody", "腿 (11)", "2, 0, 0")
        sock = draw("TextureOverrideBody", "袜 (12)", "3, 0, 0")
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [StageSlot(var="$shoes", members=[body, leg, sock],
                                 stages=[[0, 1, 2], []])]
        leg_group = Group("腿", "VK_DOWN")
        leg_group.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$leg1",
                      members=[leg, sock], stages=[[0, 1], []]),
        ]
        sock_group = Group("袜", "VK_LEFT")
        sock_group.slots = [
            StageSlot(parent_slot=0, parent_stage=1, var="$sock1",
                      members=[sock], stages=[[0]]),
        ]
        leg_group.children = [sock_group]
        shoes.children = [leg_group]
        raw = [
            "[TextureOverrideBody]", "hash = abc",
            "; 身体 (10)", "drawindexed = 1, 0, 0",
            "; 腿 (11)", "drawindexed = 2, 0, 0",
            "; 袜 (12)", "drawindexed = 3, 0, 0", "",
        ]
        text = render_full_ini(make_doc(raw), [shoes])
        normalized = text.replace("\r\n", "\n")
        self.assertIn(
            "[Keysock1]\ncondition = $active == 1 && $shoes == 0 && $leg1 == 1",
            normalized,
        )
        self.assertIn(
            "if $shoes == 0 && $leg1 == 1 && $sock1 == 0\n    ; 袜 (12)",
            normalized,
        )

    def test_mixed_depth_unmounted_stage_keeps_single_condition(self) -> None:
        body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        white = draw("TextureOverrideBody", "白丝 (11)", "2, 0, 0")
        bare = draw("TextureOverrideBody", "裸足 (12)", "3, 0, 0")
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [StageSlot(var="$shoes", members=[body, white, bare],
                                 stages=[[0, 1], [2]])]
        leg = Group("腿", "VK_DOWN")
        leg.slots = [StageSlot(parent_slot=0, parent_stage=0, var="$leg1",
                               members=[white], stages=[[0]])]
        shoes.children = [leg]
        raw = [
            "[TextureOverrideBody]", "hash = abc",
            "; 身体 (10)", "drawindexed = 1, 0, 0",
            "; 白丝 (11)", "drawindexed = 2, 0, 0",
            "; 裸足 (12)", "drawindexed = 3, 0, 0", "",
        ]
        text = render_full_ini(make_doc(raw), [shoes])
        normalized = text.replace("\r\n", "\n")
        # 档 0 有子组（直出 + 子组块），档 1 无子组（单条件直出）
        self.assertIn("if $shoes == 0\n    ; 身体 (10)", normalized)
        self.assertIn("if $shoes == 0 && $leg1 == 0\n    ; 白丝 (11)", normalized)
        self.assertIn("if $shoes == 1\n    ; 裸足 (12)", normalized)

    def test_key_section_conflict_with_source_ini_at_slot_granularity(self) -> None:
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [StageSlot(var="$shoes", stages=[[]])]
        leg = Group("腿", "VK_DOWN")
        leg.slots = [StageSlot(parent_slot=0, parent_stage=0, var="$leg1", stages=[[]])]
        shoes.children = [leg]
        self.assertEqual(slot_key_section_name(leg.slots[0]), "Keyleg1")
        doc = make_doc(["[Keyleg1]", "key = VK_F1"])
        self.assertEqual(
            group_key_section_conflicts([shoes], ("Keyleg1",)),
            {(id(leg), 0): "Keyleg1"},
        )
        with self.assertRaisesRegex(ValueError, r"\[Keyleg1\]"):
            render_full_ini(doc, [shoes])

    def test_two_slots_same_var_conflict_reported(self) -> None:
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [StageSlot(var="$shoes", stages=[[]])]
        leg = Group("腿", "VK_DOWN")
        leg.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$leg1", stages=[[]]),
            StageSlot(parent_slot=0, parent_stage=1, var="$leg1", stages=[[]]),
        ]
        shoes.children = [leg]
        conflicts = group_key_section_conflicts([shoes])
        # 两个挂载点同名 Key → 冲突（同组内也会被检出）
        self.assertEqual(
            conflicts,
            {(id(leg), 0): "Keyleg1", (id(leg), 1): "Keyleg1"},
        )

    def test_simple_skip_in_nested_mount_uses_path_condition(self) -> None:
        from app.models import SimpleSkipMember
        body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        skip = SimpleSkipMember(section="TextureOverrideSkipIB", hash="12345678")
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [StageSlot(var="$shoes", members=[body, skip],
                                 stages=[[0, 1], [0, 1]])]
        leg = Group("腿", "VK_DOWN")
        leg.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$leg1",
                      members=[skip], stages=[[0], [0], []]),
        ]
        shoes.children = [leg]
        raw = [
            "[TextureOverrideBody]", "hash = abc",
            "; 身体 (10)", "drawindexed = 1, 0, 0", "",
        ]
        text = render_full_ini(make_doc(raw), [shoes],
                               simple_skips=[skip])
        normalized = text.replace("\r\n", "\n")
        # 简单跳过块条件必须带路径前缀：挂在鞋档 0 下，skip 在 leg1 档 2 未勾选
        self.assertIn("if $shoes == 0 && $leg1 == 2\n    handling = skip", normalized)
        # 只有一个简单跳过块（父档所有档位都勾选了 skip，不生成块）
        self.assertEqual(normalized.count("; ISWM BEGIN SIMPLE SKIP"), 1)

    def test_slot_path_conditions_map(self) -> None:
        shoes, _members = two_by_two_tree()
        paths = slot_path_conditions([shoes])
        self.assertEqual(paths[(id(shoes), 0)], "")
        leg = shoes.children[0]
        self.assertEqual(paths[(id(leg), 0)], "$shoes == 0")
        self.assertEqual(paths[(id(leg), 1)], "$shoes == 1")


class NestedProjectTests(unittest.TestCase):
    def test_project_round_trip_preserves_slots_and_children(self) -> None:
        shoes, _members = two_by_two_tree()
        old_root = project._PROJECT_ROOT_DEFAULT
        try:
            with tempfile.TemporaryDirectory() as td:
                project._PROJECT_ROOT_DEFAULT = Path(td) / "projects"
                ini_path = Path(td) / "sample.ini"
                project.save_project(ini_path, "fp", [shoes])
                loaded = project.load_project(ini_path)
        finally:
            project._PROJECT_ROOT_DEFAULT = old_root
        self.assertIsNotNone(loaded)
        groups, *_ = loaded
        self.assertEqual(len(groups), 1)
        root = groups[0]
        self.assertEqual(root.name, "鞋")
        self.assertEqual(len(root.slots), 1)
        self.assertEqual(root.slots[0].var, "$shoes")
        self.assertEqual(len(root.children), 1)
        leg = root.children[0]
        self.assertEqual(leg.name, "腿部")
        self.assertEqual(len(leg.slots), 2)
        self.assertEqual(leg.slots[0].parent_stage, 0)
        self.assertEqual(leg.slots[1].parent_stage, 1)
        self.assertEqual(leg.slots[0].var, "$leg1")
        self.assertEqual(leg.slots[1].var, "$leg2")

    def test_leaf_children_preserve_mount_when_saved(self) -> None:
        body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        hat = draw("TextureOverrideBody", "帽子 (20)", "2, 0, 0")
        root = Group("根组", "VK_UP")
        root.slots = [StageSlot(var="$root", members=[body, hat], stages=[[0], [1]])]
        first = Group("子组 1", "VK_LEFT")
        first.slots = [StageSlot(parent_slot=0, parent_stage=0, var="$first")]
        second = Group("子组 2", "VK_RIGHT")
        second.slots = [StageSlot(parent_slot=0, parent_stage=1, var="$second")]
        root.children = [first, second]

        old_root = project._PROJECT_ROOT_DEFAULT
        try:
            with tempfile.TemporaryDirectory() as td:
                project._PROJECT_ROOT_DEFAULT = Path(td) / "projects"
                ini_path = Path(td) / "sample.ini"
                target = project.save_project(ini_path, "fp", [root])
                payload = json.loads(target.read_text(encoding="utf-8"))
                loaded = project.load_project(ini_path)
        finally:
            project._PROJECT_ROOT_DEFAULT = old_root

        child_payloads = payload["groups"][0]["children"]
        self.assertIn("slots", child_payloads[0])
        self.assertIn("slots", child_payloads[1])
        self.assertEqual(child_payloads[1]["slots"][0]["parent_stage"], 1)
        self.assertIsNotNone(loaded)
        groups, *_ = loaded
        self.assertEqual(groups[0].children[0].slots[0].parent_stage, 0)
        self.assertEqual(groups[0].children[1].slots[0].parent_stage, 1)

    def test_parallel_children_same_mount_round_trip(self) -> None:
        body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        hat = draw("TextureOverrideBody", "帽子 (20)", "2, 0, 0")
        root = Group("根组", "VK_UP")
        root.slots = [StageSlot(var="$root", members=[body, hat], stages=[[0, 1]])]
        first = Group("子组 1", "VK_LEFT")
        first.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$first",
                      members=[body], stages=[[0]])
        ]
        second = Group("子组 2", "VK_RIGHT")
        second.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$second",
                      members=[hat], stages=[[0]])
        ]
        root.children = [first, second]

        old_root = project._PROJECT_ROOT_DEFAULT
        try:
            with tempfile.TemporaryDirectory() as td:
                project._PROJECT_ROOT_DEFAULT = Path(td) / "projects"
                ini_path = Path(td) / "sample.ini"
                project.save_project(ini_path, "fp", [root])
                loaded = project.load_project(ini_path)
        finally:
            project._PROJECT_ROOT_DEFAULT = old_root

        self.assertIsNotNone(loaded)
        groups, *_ = loaded
        children = groups[0].children
        self.assertEqual(len(children), 2)
        self.assertEqual(
            [(child.slots[0].parent_slot, child.slots[0].parent_stage)
             for child in children],
            [(0, 0), (0, 0)],
        )
        self.assertEqual(children[0].slots[0].members[0].label, "身体 (10)")
        self.assertEqual(children[1].slots[0].members[0].label, "帽子 (20)")

    def test_legacy_flat_format_loads_as_single_slot(self) -> None:
        old_root = project._PROJECT_ROOT_DEFAULT
        target = None
        try:
            with tempfile.TemporaryDirectory() as td:
                project._PROJECT_ROOT_DEFAULT = Path(td) / "data"
                ini_path = Path(td) / "mod.ini"
                target = project.project_path_for(ini_path)
                target.write_text(
                    """{
  "groups": [{
    "name": "Body",
    "var": "$body",
    "key": "VK_RIGHT",
    "stages": [[0]],
    "members": [{
      "kind": "drawindexed",
      "section": "TextureOverrideBody",
      "label": "Body (10)",
      "raw_args": "1, 0, 0"
    }]
  }],
  "fixed_members": [],
  "game": "auto",
  "parts_fingerprint": "fp"
}""",
                    encoding="utf-8",
                )
                loaded = project.load_project(ini_path)
        finally:
            project._PROJECT_ROOT_DEFAULT = old_root
        self.assertIsNotNone(loaded)
        groups, *_ = loaded
        self.assertEqual(len(groups[0].slots), 1)
        self.assertEqual(groups[0].slots[0].var, "$body")
        self.assertEqual(groups[0].slots[0].members[0].label, "Body (10)")

    def test_flat_single_slot_is_written_in_slots_shape(self) -> None:
        group = Group("Body", "VK_RIGHT")
        group.slots = [StageSlot(var="$body", members=[], stages=[[]])]
        old_root = project._PROJECT_ROOT_DEFAULT
        try:
            with tempfile.TemporaryDirectory() as td:
                project._PROJECT_ROOT_DEFAULT = Path(td) / "data"
                ini_path = Path(td) / "mod.ini"
                target = project.save_project(ini_path, "fp", [group])
                payload = json.loads(target.read_text(encoding="utf-8"))
        finally:
            project._PROJECT_ROOT_DEFAULT = old_root
        saved = payload["groups"][0]
        self.assertNotIn("var", saved)
        self.assertEqual(saved["slots"][0]["var"], "$body")
        self.assertEqual(saved["children"], [])

    def test_invalid_parent_stage_is_dropped_on_load(self) -> None:
        old_root = project._PROJECT_ROOT_DEFAULT
        try:
            with tempfile.TemporaryDirectory() as td:
                project._PROJECT_ROOT_DEFAULT = Path(td) / "data"
                ini_path = Path(td) / "mod.ini"
                target = project.project_path_for(ini_path)
                target.write_text(
                    """{
  "groups": [{
    "name": "Root",
    "key": "VK_UP",
    "slots": [{"var": "$shoes", "stages": [[0]], "members": []}],
    "children": [{
      "name": "Leg",
      "key": "VK_DOWN",
      "slots": [
        {"parent_slot": 0, "parent_stage": 0, "var": "$leg1", "stages": [[0]], "members": []},
        {"parent_slot": 9, "parent_stage": 1, "var": "$leg2", "stages": [[0]], "members": []},
        {"parent_slot": 0, "parent_stage": 0, "var": "$legdup", "stages": [[0]], "members": []}
      ]
    }]
  }],
  "fixed_members": [],
  "game": "auto",
  "parts_fingerprint": "fp"
}""",
                    encoding="utf-8",
                )
                loaded = project.load_project(ini_path)
        finally:
            project._PROJECT_ROOT_DEFAULT = old_root
        self.assertIsNotNone(loaded)
        groups, *_ = loaded
        leg = groups[0].children[0]
        # 越界的 parent_slot=9 被丢弃；重复挂载 (0,0) 的 $legdup 被丢弃
        self.assertEqual(len(leg.slots), 1)
        self.assertEqual(leg.slots[0].var, "$leg1")

    def test_missing_duplicated_var_filled_with_unique_names(self) -> None:
        old_root = project._PROJECT_ROOT_DEFAULT
        try:
            with tempfile.TemporaryDirectory() as td:
                project._PROJECT_ROOT_DEFAULT = Path(td) / "data"
                ini_path = Path(td) / "mod.ini"
                target = project.project_path_for(ini_path)
                target.write_text(
                    """{
  "groups": [{
    "name": "Root",
    "key": "VK_UP",
    "slots": [{"var": "$shoes", "stages": [[0]], "members": []}],
    "children": [{
      "name": "Leg",
      "key": "VK_DOWN",
      "slots": [
        {"parent_slot": 0, "parent_stage": 0, "var": "$leg1", "stages": [[0]], "members": []},
        {"parent_slot": 0, "parent_stage": 1, "var": "$leg1", "stages": [[0]], "members": []},
        {"parent_slot": 0, "parent_stage": 2, "var": "", "stages": [[0]], "members": []}
      ]
    }]
  }],
  "fixed_members": [],
  "game": "auto",
  "parts_fingerprint": "fp"
}""",
                    encoding="utf-8",
                )
                loaded = project.load_project(ini_path)
        finally:
            project._PROJECT_ROOT_DEFAULT = old_root
        self.assertIsNotNone(loaded)
        groups, *_ = loaded
        leg = groups[0].children[0]
        vars_ = [s.var for s in leg.slots]
        self.assertEqual(len(set(vars_)), len(vars_))
        self.assertEqual(vars_[0], "$leg1")
        self.assertIn("$leg1", vars_)
        self.assertTrue(all(v.startswith("$") for v in vars_))


class NestedMigrationTests(unittest.TestCase):
    def test_migration_applies_recursively_to_slots_and_children(self) -> None:
        old = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        new = draw("TextureOverrideBody", "身体 (10)", "9, 0, 0")
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [StageSlot(var="$shoes", members=[old], stages=[[0]])]
        leg = Group("腿", "VK_DOWN")
        leg.slots = [StageSlot(parent_slot=0, parent_stage=0, var="$leg1",
                               members=[old], stages=[[0]])]
        shoes.children = [leg]
        result = apply_migration([shoes], FixedGroup(), {member_key(old): new})
        root = result.groups[0]
        self.assertEqual(root.slots[0].members[0].raw_args, "9, 0, 0")
        self.assertEqual(root.slots[0].stages, [[0]])
        child = root.children[0]
        self.assertEqual(child.slots[0].members[0].raw_args, "9, 0, 0")
        self.assertEqual(child.slots[0].parent_stage, 0)
        self.assertEqual(child.slots[0].var, "$leg1")

    def test_migration_preparation_covers_nested_members(self) -> None:
        old = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        new = draw("TextureOverrideBody", "身体 (10)", "9, 0, 0")
        leg = Group("腿", "VK_DOWN")
        leg.slots = [StageSlot(parent_slot=0, parent_stage=0, var="$leg1",
                               members=[old], stages=[[0]])]
        prep = prepare_migration(
            make_doc([], {"TextureOverrideBody": [
                DrawCall("TextureOverrideBody", 0, new.label, new.raw_args, 1, False),
            ]}),
            [leg], FixedGroup(),
        )
        self.assertIn(member_key(old), prep.resolved)


class NestedStateTests(unittest.TestCase):
    def setUp(self) -> None:
        from app.ui.state import AppState
        self.state = AppState()
        self.body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        self.hat = draw("TextureOverrideBody", "帽子 (20)", "2, 0, 0")
        self.shoes = Group("鞋", "VK_UP")
        self.shoes.slots = [
            StageSlot(var="$shoes", members=[self.body, self.hat], stages=[[0, 1], []])
        ]
        self.state.set_groups([self.shoes])

    def test_same_chain_member_can_repeat_and_cross_chain_rejected(self) -> None:
        # 鞋组根挂载点：档 0 和档 1 都勾选了 body（候选池）
        self.shoes.slots[0].members = [self.body]
        self.shoes.slots[0].stages = [[0], [0]]
        leg = Group("腿", "VK_DOWN")
        leg.slots = [StageSlot(parent_slot=0, parent_stage=0, var="$leg1")]
        self.shoes.children.append(leg)
        # 同链：父档勾选后，子组（挂档 0）可再次加入同一成员
        self.state.set_current_group_ref(leg)
        self.assertTrue(self.state.add_member_to_current_group(self.body))
        # 跨链：另一子组挂档 1，候选池同样有 body，但跨链必须拒绝
        leg2 = Group("腿2", "VK_LEFT")
        leg2.slots = [StageSlot(parent_slot=0, parent_stage=1, var="$leg2")]
        self.shoes.children.append(leg2)
        self.state.set_current_group_ref(leg2)
        self.assertFalse(self.state.add_member_to_current_group(self.body))

    def test_candidate_pool_restricts_child_mount_members(self) -> None:
        # 父档 0 只勾选 body，hat 未勾选 → 子组候选池只有 body
        self.shoes.slots[0].members = [self.body, self.hat]
        self.shoes.slots[0].stages = [[0], [1]]
        leg = Group("腿", "VK_DOWN")
        leg.slots = [StageSlot(parent_slot=0, parent_stage=0, var="$leg1")]
        self.shoes.children.append(leg)
        self.state.set_current_group_ref(leg)
        candidates = self.state.candidate_members()
        self.assertEqual([m.label for m in candidates], ["身体 (10)"])
        self.assertTrue(self.state.add_member_to_current_group(self.body))
        self.assertFalse(self.state.add_member_to_current_group(self.hat))

    def test_second_sibling_candidates_use_slot_mount_not_child_index(self) -> None:
        self.shoes.slots[0].members = [self.body, self.hat]
        self.shoes.slots[0].stages = [[0], [1]]
        first = Group("子组 1", "VK_LEFT")
        first.slots = [StageSlot(parent_slot=0, parent_stage=0, var="$first")]
        second = Group("子组 2", "VK_RIGHT")
        second.slots = [StageSlot(parent_slot=0, parent_stage=1, var="$second")]
        self.shoes.children = [first, second]

        self.state.set_current_group_ref(second)

        self.assertEqual(
            [member.label for member in self.state.candidate_members()],
            ["帽子 (20)"],
        )
        self.assertTrue(self.state.add_member_to_current_group(self.hat))

    def test_add_child_group_targets_explicit_parent_mount(self) -> None:
        self.shoes.slots[0].stages = [[0], [1]]
        leg = Group("腿", "VK_DOWN")
        leg.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$leg1",
                      members=[self.body], stages=[[0]]),
            StageSlot(parent_slot=0, parent_stage=1, var="$leg2",
                      members=[self.hat], stages=[[0]]),
        ]
        self.shoes.children = [leg]

        child = self.state.add_child_group(leg, 1, 0)

        self.assertIsNotNone(child)
        self.assertEqual(child.slots[0].parent_slot, 1)
        self.assertEqual(child.slots[0].parent_stage, 0)
        self.assertIs(self.state.current_group(), child)
        self.assertEqual(
            [member.label for member in self.state.candidate_members()],
            ["帽子 (20)"],
        )
        self.assertIsNotNone(self.state.add_child_group(leg, 1, 0))

    def test_parallel_children_use_only_unclaimed_parent_members(self) -> None:
        self.shoes.slots[0].stages = [[0, 1]]

        first = self.state.add_child_group(self.shoes, 0, 0)
        self.assertIsNotNone(first)
        self.assertTrue(self.state.add_member_to_current_group(self.body))
        self.assertEqual(self.state.available_child_stages(self.shoes, 0), [0])

        second = self.state.add_child_group(self.shoes, 0, 0)
        self.assertIsNotNone(second)
        self.assertEqual(
            [member.label for member in self.state.candidate_members()],
            ["身体 (10)", "帽子 (20)"],
        )
        self.assertTrue(self.state.is_managed_in_current_mount(self.body))
        self.assertFalse(self.state.add_member_to_current_group(self.body))
        self.assertFalse(self.state.is_managed_in_current_mount(self.hat))
        self.assertTrue(self.state.add_member_to_current_group(self.hat))

        self.assertEqual(self.state.available_child_stages(self.shoes, 0), [])
        self.assertIsNone(self.state.add_child_group(self.shoes, 0, 0))

    def test_empty_stage_cannot_create_mount_point(self) -> None:
        leg = Group("腿", "VK_DOWN")
        leg.slots = [StageSlot(parent_slot=0, parent_stage=0, var="$leg1", members=[],
                               stages=[[]])]
        self.shoes.children.append(leg)
        self.state.set_current_group_ref(leg)
        # 档位 1 是空档（stages[1] = []）→ 不能挂载
        self.assertFalse(self.state.add_slot_to_current_group(1))

    def test_delete_parent_stage_detaches_or_blocks_per_rules(self) -> None:
        leg = Group("腿", "VK_DOWN")
        leg.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$leg1", members=[], stages=[[]]),
            StageSlot(parent_slot=0, parent_stage=1, var="$leg2", members=[], stages=[[]]),
        ]
        self.shoes.children.append(leg)
        self.state.set_current_group_ref(self.shoes)
        self.state._current_slot = 0
        # 删除档 0：子组还有其他挂载点 → 允许，解除挂载
        ok, _msg = self.state.delete_stage_with_rules(0)
        self.assertTrue(ok)
        # 现在 leg 只剩 parent_stage=1 的挂载点，且已平移
        self.assertEqual(len(leg.slots), 1)
        self.assertEqual(leg.slots[0].parent_stage, 0)
        # 删除最后挂载点的档 0：子组最后一个挂载点 → 禁止
        ok, msg = self.state.delete_stage_with_rules(0)
        self.assertFalse(ok)
        self.assertIn("最后一个挂载点", msg)

    def test_delete_parent_group_with_children_is_blocked(self) -> None:
        leg = Group("腿", "VK_DOWN")
        self.shoes.children.append(leg)
        ok, msg = self.state.remove_group_with_rules(0)
        self.assertFalse(ok)
        self.assertIn("请先删除子组", msg)

    def test_remove_selected_root_selects_replacement_before_groups_changed(self) -> None:
        head = Group("头", "VK_RIGHT")
        head.slots = [StageSlot(var="$head", members=[], stages=[[]])]
        coat = Group("外套", "VK_LEFT")
        coat.slots = [StageSlot(var="$coat", members=[], stages=[[]])]
        self.state.set_groups([self.shoes, head, coat])
        self.state.set_current_group(1)
        observed = []
        self.state.groups_changed.connect(
            lambda: observed.append(
                (
                    self.state.current_group(),
                    self.state.current_index(),
                    self.state.current_slot_index(),
                )
            )
        )

        # 删除中间项：同索引的后继组接替。
        self.state.remove_group(1)
        self.assertIs(self.state.current_group(), coat)
        self.assertEqual(self.state.current_index(), 1)
        # 删除末项：前一个组接替。
        self.state.remove_group(1)
        self.assertIs(self.state.current_group(), self.shoes)
        self.assertEqual(self.state.current_index(), 0)
        self.assertEqual(observed, [(coat, 1, 0), (self.shoes, 0, 0)])

    def test_no_current_group_keeps_tree_members_managed(self) -> None:
        free = draw("TextureOverrideBody", "手臂 (30)", "3, 0, 0")
        self.state.set_current_group(-1)

        self.assertTrue(self.state.is_managed_in_current_mount(self.body))
        self.assertTrue(self.state.is_managed_in_current_mount(self.hat))
        self.assertFalse(self.state.is_managed_in_current_mount(free))

    def test_delete_fixed_member_cascades_to_child_mounts(self) -> None:
        leg = Group("腿", "VK_DOWN")
        leg.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$leg1",
                      members=[self.body], stages=[[0]])
        ]
        self.shoes.children.append(leg)
        self.state.set_current_group_ref(self.shoes)
        self.state._current_slot = 0
        ok, msg = self.state.delete_member_from_current_slot(0)
        self.assertTrue(ok)
        self.assertIn("级联移除", msg)
        self.assertEqual(leg.slots[0].members, [])
        self.assertEqual(leg.slots[0].stages, [[]])

    def test_stage_add_remove_affects_only_current_mount_point(self) -> None:
        leg = Group("腿", "VK_DOWN")
        leg.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$leg1", members=[], stages=[[]]),
            StageSlot(parent_slot=0, parent_stage=1, var="$leg2", members=[], stages=[[]]),
        ]
        self.shoes.children.append(leg)
        self.state.set_current_group_ref(leg)
        self.state._current_slot = 0
        self.state.add_stage_to_current_slot()
        self.assertEqual(len(leg.slots[0].stages), 2)
        self.assertEqual(len(leg.slots[1].stages), 1)
        self.state.move_stage_in_current_slot(0, 1)
        self.assertEqual(len(leg.slots[0].stages), 2)
        self.assertEqual(len(leg.slots[1].stages), 1)

    def test_member_owner_returns_first_group_on_chain(self) -> None:
        leg = Group("腿", "VK_DOWN")
        leg.slots = [StageSlot(parent_slot=0, parent_stage=0, var="$leg1",
                               members=[self.body], stages=[[0]])]
        self.shoes.children.append(leg)
        owner = self.state.member_owner(self.body)
        self.assertIs(owner, self.shoes)


class NestedPreviewTests(unittest.TestCase):
    def test_preview_matches_writer_for_nested_tree(self) -> None:
        shoes, _members = two_by_two_tree()
        leg = shoes.children[0]
        snippet = render_slot_at_path(leg, leg.slots[0], "$shoes == 0")
        full = render_full_ini(make_doc(BODY_INI), [shoes])
        normalized_full = full.replace("\r\n", "\n")
        # 预览的 Key 条件与 writer 一致
        self.assertIn("[Keyleg1]", snippet)
        self.assertIn("condition = $active == 1 && $shoes == 0", snippet)
        self.assertIn("type = cycle", snippet)
        self.assertIn("if $shoes == 0 && $leg1 == 0", snippet)
        # writer 中对应的子组块也存在
        self.assertIn("if $shoes == 0 && $leg1 == 0", normalized_full)


class NestedQtTests(unittest.TestCase):
    """Qt 离屏：挂载点切换标签、左栏候选池过滤后空 Section 隐藏。"""

    def setUp(self) -> None:
        self._widgets: list = []

    def _track(self, *widgets):
        self._widgets.extend(widgets)
        return widgets[0] if len(widgets) == 1 else widgets

    def tearDown(self) -> None:
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        for w in reversed(self._widgets):
            try:
                w.close()
                w.deleteLater()
            except RuntimeError:
                pass
        self._widgets.clear()
        if app is not None:
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()

    def test_parts_pool_filters_sections_by_child_mount_candidates(self) -> None:
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from app.ui.parts_pool import PartsPool
        from app.ui.state import AppState

        _app = QApplication.instance() or QApplication([])
        body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        hat = draw("TextureOverrideHat", "帽子 (20)", "2, 0, 0")
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [StageSlot(var="$shoes", members=[body, hat],
                                 stages=[[0], [1]])]
        leg = Group("腿", "VK_DOWN")
        leg.slots = [StageSlot(parent_slot=0, parent_stage=0, var="$leg1",
                               members=[body], stages=[[0]])]
        hat_child = Group("帽子", "VK_RIGHT")
        hat_child.slots = [StageSlot(parent_slot=0, parent_stage=1, var="$hat1")]
        shoes.children.extend([leg, hat_child])

        sections = {
            "TextureOverrideBody": [
                DrawCall("TextureOverrideBody", 0, "身体 (10)", "1, 0, 0", 1, False),
            ],
            "TextureOverrideHat": [
                DrawCall("TextureOverrideHat", 0, "帽子 (20)", "2, 0, 0", 1, False),
            ],
        }
        doc = IniDocument(
            path=Path("sample.ini"), encoding="utf-8", line_ending="\n",
            raw_lines=["[TextureOverrideBody]", "hash = abc", ""],
            sections=sections,
        )
        state = AppState()
        pool = self._track(PartsPool(state))
        pool.show()
        state.set_document(doc)
        state.set_groups([shoes])
        _app.processEvents()

        # 根挂载点：两个 section 都显示
        self.assertFalse(pool._section_headers["TextureOverrideHat"].isHidden())

        # 选中子组挂载点：候选池只有 Body（父档 0 只勾了 body）→ Hat 节隐藏
        state.set_current_group_ref(leg)
        _app.processEvents()
        self.assertTrue(pool._section_headers["TextureOverrideHat"].isHidden())
        self.assertFalse(pool._section_headers["TextureOverrideBody"].isHidden())

        # 选中第二个兄弟子组：必须按其 slot.parent_stage=1 显示 Hat，
        # 不能把 children 索引 1 误当成父挂载点索引。
        state.set_current_group_ref(hat_child)
        _app.processEvents()
        self.assertTrue(pool._section_headers["TextureOverrideBody"].isHidden())
        self.assertFalse(pool._section_headers["TextureOverrideHat"].isHidden())

        # 切回根组：Hat 节恢复显示
        state.set_current_group_ref(shoes)
        _app.processEvents()
        self.assertFalse(pool._section_headers["TextureOverrideHat"].isHidden())

    def test_non_candidate_items_are_disabled_in_child_mount(self) -> None:
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        from app.ui.parts_pool import PartsPool
        from app.ui.state import AppState

        _app = QApplication.instance() or QApplication([])
        body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        hat = draw("TextureOverrideHat", "帽子 (20)", "2, 0, 0")
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [StageSlot(var="$shoes", members=[body, hat],
                                 stages=[[0], [1]])]
        leg = Group("腿", "VK_DOWN")
        # 子组尚未添加成员：候选但未加入时应可拖
        leg.slots = [StageSlot(parent_slot=0, parent_stage=0, var="$leg1")]
        shoes.children.append(leg)

        sections = {
            "TextureOverrideBody": [
                DrawCall("TextureOverrideBody", 0, "身体 (10)", "1, 0, 0", 1, False),
            ],
            "TextureOverrideHat": [
                DrawCall("TextureOverrideHat", 0, "帽子 (20)", "2, 0, 0", 1, False),
            ],
        }
        doc = IniDocument(
            path=Path("sample.ini"), encoding="utf-8", line_ending="\n",
            raw_lines=["[TextureOverrideBody]", "hash = abc", ""],
            sections=sections,
        )
        state = AppState()
        pool = self._track(PartsPool(state))
        pool.show()
        state.set_document(doc)
        state.set_groups([shoes])
        _app.processEvents()

        # 根组挂载点：body 已在根成员里 → 已管理禁拖
        body_item = pool._section_lists["TextureOverrideBody"].item(0)
        self.assertFalse(body_item.flags() & Qt.ItemIsDragEnabled)
        self.assertTrue(state.is_managed_in_current_mount(body))

        # 选中子组挂载点：body 是候选且未加入子组 → 恢复可拖；hat 非候选 → 禁拖
        state.set_current_group_ref(leg)
        _app.processEvents()
        body_item = pool._section_lists["TextureOverrideBody"].item(0)
        hat_item = pool._section_lists["TextureOverrideHat"].item(0)
        self.assertTrue(body_item.flags() & Qt.ItemIsDragEnabled)
        self.assertFalse(hat_item.flags() & Qt.ItemIsDragEnabled)
        self.assertTrue(hat_item.toolTip())

    def test_switching_mount_point_refreshes_pool_and_matrix(self) -> None:
        """点挂载点标签切换时，左栏候选池过滤与档位矩阵同步刷新。"""
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from app.ui.parts_pool import PartsPool
        from app.ui.stage_matrix import StageMatrix
        from app.ui.state import AppState

        _app = QApplication.instance() or QApplication([])
        body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        hat = draw("TextureOverrideHat", "帽子 (20)", "2, 0, 0")
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [StageSlot(var="$shoes", members=[body, hat],
                                 stages=[[0], [1]])]
        leg = Group("腿", "VK_DOWN")
        leg.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$leg1",
                      members=[body], stages=[[0]]),
            StageSlot(parent_slot=0, parent_stage=1, var="$leg2",
                      members=[hat], stages=[[0]]),
        ]
        shoes.children.append(leg)
        sections = {
            "TextureOverrideBody": [
                DrawCall("TextureOverrideBody", 0, "身体 (10)", "1, 0, 0", 1, False),
            ],
            "TextureOverrideHat": [
                DrawCall("TextureOverrideHat", 0, "帽子 (20)", "2, 0, 0", 1, False),
            ],
        }
        doc = IniDocument(
            path=Path("sample.ini"), encoding="utf-8", line_ending="\n",
            raw_lines=["[TextureOverrideBody]", "hash = abc", ""],
            sections=sections,
        )
        state = AppState()
        pool, matrix = self._track(PartsPool(state), StageMatrix(state))
        pool.show()
        matrix.show()
        state.set_document(doc)
        _app.processEvents()
        state.set_groups([shoes])
        _app.processEvents()
        state.set_current_group_ref(leg)
        _app.processEvents()

        # 挂载点 0（parent_stage=0）：候选池只有 body → Hat 节隐藏
        self.assertFalse(pool._section_headers["TextureOverrideBody"].isHidden())
        self.assertTrue(pool._section_headers["TextureOverrideHat"].isHidden())

        # 模拟点击挂载点标签切到挂载点 1
        buttons = matrix._slot_buttons()
        self.assertEqual(len(buttons), 2)
        buttons[1].click()
        _app.processEvents()

        # 挂载点 1（parent_stage=1）：候选池只有 hat → Body 节隐藏、Hat 节显示
        self.assertTrue(pool._section_headers["TextureOverrideBody"].isHidden())
        self.assertFalse(pool._section_headers["TextureOverrideHat"].isHidden())
        # 表格刷新为当前挂载点的成员
        self.assertEqual(matrix.table.rowCount(), 2)  # 1 标题行 + 1 成员行

    def test_new_child_uses_selected_second_mount_point(self) -> None:
        """在第二挂载点新建子组时，挂载和候选池都来自第二挂载点。"""
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from unittest.mock import patch
        from PySide6.QtWidgets import QApplication
        from app.ui.group_list import GroupList
        from app.ui.state import AppState

        _app = QApplication.instance() or QApplication([])
        body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        hat = draw("TextureOverrideHat", "帽子 (20)", "2, 0, 0")
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [StageSlot(var="$shoes", members=[body, hat],
                                 stages=[[0], [1]])]
        leg = Group("腿", "VK_DOWN")
        leg.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$leg1",
                      members=[body], stages=[[0]]),
            StageSlot(parent_slot=0, parent_stage=1, var="$leg2",
                      members=[hat], stages=[[0]]),
        ]
        shoes.children = [leg]
        state = AppState()
        group_list = GroupList(state)
        state.set_groups([shoes])
        state.set_current_group_ref(leg)
        state.set_current_slot(1)
        _app.processEvents()

        captured = {}

        class FakeChildStageDialog:
            def __init__(self, stages, parent_name, parent=None):
                captured["stages"] = list(stages)
                captured["parent_name"] = parent_name

            def exec(self):
                return True

            def selected_stage(self):
                return 0

        with patch("app.ui.group_list._ChildStageDialog", FakeChildStageDialog):
            group_list._on_new_child()
        _app.processEvents()

        self.assertEqual(captured, {"stages": [0], "parent_name": "腿"})
        self.assertEqual(len(leg.children), 1)
        child = leg.children[0]
        self.assertEqual(child.slots[0].parent_slot, 1)
        self.assertEqual(child.slots[0].parent_stage, 0)
        self.assertIs(state.current_group(), child)
        self.assertEqual(
            [member.label for member in state.candidate_members()],
            ["帽子 (20)"],
        )
        group_list.close()
        group_list.deleteLater()
        _app.processEvents()

    def test_new_parallel_child_uses_remaining_parent_member(self) -> None:
        """同一父档已有子组时，仍可为未占用成员创建并列子组。"""
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from unittest.mock import patch
        from PySide6.QtWidgets import QApplication
        from app.ui.group_list import GroupList
        from app.ui.state import AppState

        _app = QApplication.instance() or QApplication([])
        body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        hat = draw("TextureOverrideBody", "帽子 (20)", "2, 0, 0")
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [
            StageSlot(var="$shoes", members=[body, hat], stages=[[0, 1]])
        ]
        first = Group("子组 1", "VK_LEFT")
        first.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$first",
                      members=[body], stages=[[0]])
        ]
        shoes.children = [first]
        state = AppState()
        group_list = GroupList(state)
        state.set_groups([shoes])
        _app.processEvents()

        captured = {}

        class FakeChildStageDialog:
            def __init__(self, stages, parent_name, parent=None):
                captured["stages"] = list(stages)
                captured["parent_name"] = parent_name

            def exec(self):
                return True

            def selected_stage(self):
                return 0

        with patch("app.ui.group_list._ChildStageDialog", FakeChildStageDialog):
            group_list._on_new_child()
        _app.processEvents()

        self.assertEqual(captured, {"stages": [0], "parent_name": "鞋"})
        self.assertEqual(len(shoes.children), 2)
        second = shoes.children[1]
        self.assertIs(state.current_group(), second)
        self.assertTrue(state.is_managed_in_current_mount(body))
        self.assertFalse(state.is_managed_in_current_mount(hat))
        group_list.close()
        group_list.deleteLater()
        _app.processEvents()

    def test_child_mount_filter_hides_item_rows_not_just_sections(self) -> None:
        """子挂载点下：节内非候选条目直接隐藏（整条隐藏，不是置灰）。"""
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from app.ui.parts_pool import PartsPool
        from app.ui.state import AppState

        _app = QApplication.instance() or QApplication([])
        body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        hat = draw("TextureOverrideHat", "帽子 (20)", "2, 0, 0")
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [StageSlot(var="$shoes", members=[body, hat],
                                 stages=[[0], [1]])]
        leg = Group("腿", "VK_DOWN")
        leg.slots = [StageSlot(parent_slot=0, parent_stage=0, var="$leg1",
                               members=[body], stages=[[0]])]
        shoes.children.append(leg)
        # 同一节内混有候选与非候选条目：Body 节放两个 drawcall，
        # 父档只勾了第一个，第二个非候选应被隐藏
        sections = {
            "TextureOverrideBody": [
                DrawCall("TextureOverrideBody", 0, "身体 (10)", "1, 0, 0", 1, False),
                DrawCall("TextureOverrideBody", 1, "手臂 (20)", "2, 0, 0", 2, False),
            ],
        }
        doc = IniDocument(
            path=Path("sample.ini"), encoding="utf-8", line_ending="\n",
            raw_lines=["[TextureOverrideBody]", "hash = abc", ""],
            sections=sections,
        )
        state = AppState()
        pool = self._track(PartsPool(state))
        pool.show()
        state.set_document(doc)
        state.set_groups([shoes])
        _app.processEvents()

        # 根组视角：两条都可见
        body_list = pool._section_lists["TextureOverrideBody"]
        self.assertFalse(body_list.item(0).isHidden())
        self.assertFalse(body_list.item(1).isHidden())

        # 子挂载点视角：第一条候选可见，第二条非候选整行移除
        state.set_current_group_ref(leg)
        _app.processEvents()
        self.assertFalse(body_list.isRowHidden(0))
        self.assertTrue(body_list.isRowHidden(1))

        # 切回根组：全部恢复可见
        state.set_current_group_ref(shoes)
        _app.processEvents()
        self.assertFalse(body_list.isRowHidden(0))
        self.assertFalse(body_list.isRowHidden(1))

    def test_editing_does_not_reset_current_mount_point(self) -> None:
        """在挂载点 1 上编辑（加档位/通知变更）后，current_slot 不跳回挂载点 0。"""
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from app.ui.group_list import GroupList
        from app.ui.parts_pool import PartsPool
        from app.ui.stage_matrix import StageMatrix
        from app.ui.state import AppState

        _app = QApplication.instance() or QApplication([])
        body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        hat = draw("TextureOverrideHat", "帽子 (20)", "2, 0, 0")
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [StageSlot(var="$shoes", members=[body, hat],
                                 stages=[[0], [1]])]
        leg = Group("腿", "VK_DOWN")
        leg.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$leg1",
                      members=[body], stages=[[0]]),
            StageSlot(parent_slot=0, parent_stage=1, var="$leg2",
                      members=[hat], stages=[[0]]),
        ]
        shoes.children.append(leg)
        sections = {
            "TextureOverrideBody": [
                DrawCall("TextureOverrideBody", 0, "身体 (10)", "1, 0, 0", 1, False),
            ],
            "TextureOverrideHat": [
                DrawCall("TextureOverrideHat", 0, "帽子 (20)", "2, 0, 0", 1, False),
            ],
        }
        doc = IniDocument(
            path=Path("sample.ini"), encoding="utf-8", line_ending="\n",
            raw_lines=["[TextureOverrideBody]", "hash = abc", ""],
            sections=sections,
        )
        state = AppState()
        pool, matrix, group_list = self._track(
            PartsPool(state), StageMatrix(state), GroupList(state)
        )
        group_list.resize(300, 500)
        pool.show()
        matrix.show()
        group_list.show()
        state.set_document(doc)
        state.set_groups([shoes])
        state.set_current_group_ref(leg)
        state.set_current_slot(1)
        _app.processEvents()

        # 模拟编辑：加档位 + 通知变更（内部会触发 group_list 重建回显）
        state.add_stage_to_current_slot()
        state.notify_group_mutated()
        _app.processEvents()

        self.assertEqual(state.current_slot_index(), 1)
        # 矩阵仍显示挂载点 1 的内容（成员 hat）
        self.assertEqual(matrix.table.rowCount(), 2)
        self.assertFalse(matrix.table.isHidden())

    def test_removing_selected_root_refreshes_selection_pool_and_matrix(self) -> None:
        """删除当前根组后，中栏、左栏和矩阵立即切到替代组。"""
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        from app.ui.group_list import GroupList
        from app.ui.parts_pool import PartsPool
        from app.ui.stage_matrix import StageMatrix
        from app.ui.state import AppState

        _app = QApplication.instance() or QApplication([])
        body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        hat = draw("TextureOverrideHat", "帽子 (20)", "2, 0, 0")
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [StageSlot(var="$shoes", members=[hat], stages=[[0]])]
        head = Group("头", "VK_RIGHT")
        head.slots = [StageSlot(var="$head", members=[body], stages=[[0]])]
        sections = {
            "TextureOverrideBody": [
                DrawCall("TextureOverrideBody", 0, "身体 (10)", "1, 0, 0", 1, False),
            ],
            "TextureOverrideHat": [
                DrawCall("TextureOverrideHat", 0, "帽子 (20)", "2, 0, 0", 1, False),
            ],
        }
        doc = IniDocument(
            path=Path("sample.ini"), encoding="utf-8", line_ending="\n",
            raw_lines=["[TextureOverrideBody]", "hash = abc", ""],
            sections=sections,
        )
        state = AppState()
        group_list, pool, matrix = self._track(
            GroupList(state), PartsPool(state), StageMatrix(state)
        )
        group_list.show()
        pool.show()
        matrix.show()
        state.set_document(doc)
        state.set_groups([shoes, head])
        _app.processEvents()

        ok, msg = state.remove_group_with_rules(0)
        _app.processEvents()

        self.assertTrue(ok, msg)
        self.assertIs(state.current_group(), head)
        self.assertEqual(state.current_index(), 0)
        self.assertEqual(group_list.list.currentRow(), 0)
        self.assertIn("头", group_list.list.currentItem().text())
        body_item = pool._section_lists["TextureOverrideBody"].item(0)
        hat_item = pool._section_lists["TextureOverrideHat"].item(0)
        self.assertFalse(body_item.flags() & Qt.ItemIsDragEnabled)
        self.assertTrue(body_item.text().startswith("✓ "))
        self.assertTrue(hat_item.flags() & Qt.ItemIsDragEnabled)
        self.assertEqual(matrix.table.rowCount(), 2)
        self.assertEqual(matrix.table.verticalHeaderItem(1).text(), "身体 (10)")

    def test_cross_chain_occupancy_shows_as_managed(self) -> None:
        """成员在别的根组链中被占用时，当前根组视角应显示已占用（✓ 禁拖）。"""
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        from app.ui.parts_pool import PartsPool
        from app.ui.state import AppState

        _app = QApplication.instance() or QApplication([])
        body = draw("TextureOverrideBody", "身体 (10)", "1, 0, 0")
        hat = draw("TextureOverrideHat", "帽子 (20)", "2, 0, 0")
        # 根组 A：鞋 → 子组腿占用 body
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [StageSlot(var="$shoes", members=[body], stages=[[0]])]
        leg = Group("腿", "VK_DOWN")
        leg.slots = [StageSlot(parent_slot=0, parent_stage=0, var="$leg1",
                               members=[body], stages=[[0]])]
        shoes.children.append(leg)
        # 根组 B：头（未占用 body/hat）
        head = Group("头", "VK_RIGHT")
        head.slots = [StageSlot(var="$head", members=[], stages=[[]])]
        sections = {
            "TextureOverrideBody": [
                DrawCall("TextureOverrideBody", 0, "身体 (10)", "1, 0, 0", 1, False),
            ],
            "TextureOverrideHat": [
                DrawCall("TextureOverrideHat", 0, "帽子 (20)", "2, 0, 0", 1, False),
            ],
        }
        doc = IniDocument(
            path=Path("sample.ini"), encoding="utf-8", line_ending="\n",
            raw_lines=["[TextureOverrideBody]", "hash = abc", ""],
            sections=sections,
        )
        state = AppState()
        pool = self._track(PartsPool(state))
        pool.show()
        state.set_document(doc)
        state.set_groups([shoes, head])
        _app.processEvents()

        # 头组视角：body 在鞋链子组被占用 → 显示已占用；hat 未占用
        state.set_current_group_ref(head)
        _app.processEvents()
        self.assertTrue(state.is_managed_in_current_mount(body))
        self.assertFalse(state.is_managed_in_current_mount(hat))
        body_item = pool._section_lists["TextureOverrideBody"].item(0)
        self.assertFalse(body_item.flags() & Qt.ItemIsDragEnabled)

        # 鞋组视角：body 同链（父档+子组）→ 仍已占用；hat 未占用
        state.set_current_group_ref(shoes)
        _app.processEvents()
        self.assertTrue(state.is_managed_in_current_mount(body))
        self.assertFalse(state.is_managed_in_current_mount(hat))

    def test_passthrough_display_rows_never_mutate_child_slot_or_writeback(self) -> None:
        """子组内嵌自动常驻锁定行只做展示，不污染 slot.members，且保持 INI 写回完全不变。"""
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from app.core.ini_writer import render_full_ini
        from app.ui.stage_matrix import StageMatrix
        from app.ui.state import AppState

        _app = QApplication.instance() or QApplication([])
        base = draw("TextureOverrideBody", "基础身体 (100)", "100, 0, 0")
        leg_a = draw("TextureOverrideBody", "腿A (50)", "50, 100, 0")
        leg_b = draw("TextureOverrideBody", "腿B (60)", "60, 150, 0")
        shoes = Group("鞋", "VK_UP")
        shoes.slots = [
            StageSlot(var="$shoes", members=[base, leg_a, leg_b], stages=[[0, 1, 2]])
        ]
        leg = Group("腿", "VK_DOWN")
        leg.slots = [
            StageSlot(
                parent_slot=0,
                parent_stage=0,
                var="$leg",
                members=[leg_a, leg_b],
                stages=[[0], [1]],
            )
        ]
        shoes.children.append(leg)
        doc = IniDocument(
            path=Path("sample.ini"),
            encoding="utf-8",
            line_ending="\n",
            raw_lines=[
                "[TextureOverrideBody]",
                "hash = abcdef12",
                "match_first_index = 0",
                "; 基础身体 (100)",
                "drawindexed = 100, 0, 0",
                "; 腿A (50)",
                "drawindexed = 50, 100, 0",
                "; 腿B (60)",
                "drawindexed = 60, 150, 0",
                "",
            ],
            sections={
                "TextureOverrideBody": [
                    DrawCall("TextureOverrideBody", 0, "基础身体 (100)", "100, 0, 0", 4, False),
                    DrawCall("TextureOverrideBody", 1, "腿A (50)", "50, 100, 0", 6, False),
                    DrawCall("TextureOverrideBody", 2, "腿B (60)", "60, 150, 0", 8, False),
                ]
            },
        )
        before_ini = render_full_ini(doc, [shoes])
        state = AppState()
        matrix = self._track(StageMatrix(state))
        matrix.show()
        state.set_document(doc)
        state.set_groups([shoes])
        state.set_current_group_ref(leg, 0)
        _app.processEvents()

        # Row 0=Body 标题, Row 1=基础身体 [自动常驻]（对齐父表 Row 1）, Row 2=腿A, Row 3=腿B
        self.assertEqual(matrix.table.rowCount(), 4)
        self.assertTrue(matrix.is_passthrough_row(1))
        self.assertIn("基础身体 (100)", matrix.table.verticalHeaderItem(1).text())
        self.assertEqual(len(leg.slots[0].members), 2)
        self.assertEqual(leg.slots[0].stages, [[0], [1]])
        self.assertEqual(render_full_ini(doc, [shoes]), before_ini)


if __name__ == "__main__":
    unittest.main()