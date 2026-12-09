"""核心解析、回写、贴图、预览与游戏识别的真实模组回归测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.core.game_template import GameKind, detect_game
from app.core.ini_parser import parse_ini
from app.core.ini_writer import _drop_empty_if_blocks, render_full_ini
from app.core.preview import (
    render_color_group_snippet,
    render_color_group_summary,
    render_effective_summary,
    render_group_snippet,
    render_slot_at_path,
)
from app.core.textures import protect_external_resources, restore_texture_sources, scan_textures
from app.models import (
    DrawIndexedMember,
    FixedGroup,
    Group,
    IniDocument,
    SimpleSkipMember,
    StageSlot,
)
from app.models.texture import ColorGroup, TextureResource


def _parse_text(text: str, filename: str = "mod.ini", encoding: str = "utf-8") -> IniDocument:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / filename
        path.write_text(text, encoding=encoding, newline="")
        return parse_ini(path)


class PreviewCoreTests(unittest.TestCase):
    def test_mounted_taken_is_scoped_per_parent_stage(self) -> None:
        base = DrawIndexedMember("TextureOverrideBody", "Body (100)", "300, 0, 0")
        leg = DrawIndexedMember("TextureOverrideBody", "Leg (50)", "150, 300, 0")
        child = Group(
            name="腿部",
            key="VK_UP",
            slots=[
                StageSlot(
                    parent_slot=0,
                    parent_stage=0,
                    var="$leg1",
                    members=[leg],
                    stages=[[], [0]],
                )
            ],
        )
        parent = Group(
            name="鞋子",
            key="VK_DOWN",
            slots=[
                StageSlot(
                    var="$shoes",
                    members=[base, leg],
                    # 档 0 挂了子组（leg 被子组接管），档 1 没挂子组（leg 必须直出！）
                    stages=[[0, 1], [0, 1]],
                )
            ],
            children=[child],
        )

        snippet = render_group_snippet(parent)
        self.assertIn("if $shoes == 0\n    ; Body (100)\n    drawindexed = 300, 0, 0\nendif", snippet)
        self.assertIn(
            "if $shoes == 1\n    ; Body (100)\n    drawindexed = 300, 0, 0\n"
            "    ; Leg (50)\n    drawindexed = 150, 300, 0\nendif",
            snippet,
        )
        self.assertIn("if $shoes == 0 && $leg1 == 1\n    ; Leg (50)", snippet)

        # 与 render_full_ini 同口径
        doc = _parse_text(
            "[TextureOverrideBody]\nhash = 12345678\nmatch_first_index = 0\n"
            "; Body (100)\ndrawindexed = 300, 0, 0\n"
            "; Leg (50)\ndrawindexed = 150, 300, 0\n"
        )
        full = render_full_ini(doc, [parent]).replace("\r\n", "\n")
        self.assertIn("if $shoes == 1\n    ; Body (100)\n    drawindexed = 300, 0, 0\n    ; Leg (50)", full)

    def test_render_effective_summary_nested_2level_with_siblings_and_stage_names(self) -> None:
        torso = DrawIndexedMember("TextureOverrideBody", "穿鞋身体 (12000)", "100, 0, 0")
        stocking = DrawIndexedMember("TextureOverrideBody", "白丝 (500)", "50, 100, 0")
        bare = DrawIndexedMember("TextureOverrideBody", "裸腿 (500)", "50, 150, 0")
        anklet = DrawIndexedMember("TextureOverrideBody", "脚环 (80)", "24, 200, 0")
        weapon_skip = SimpleSkipMember("TextureOverrideWeaponIB", "deadbeef")
        fixed_part = DrawIndexedMember("TextureOverrideHead", "头发 (800)", "240, 0, 0")

        leg_slot = StageSlot(
            parent_slot=0,
            parent_stage=0,
            var="$leg1",
            members=[stocking, bare],
            stages=[[0], [1]],
        )
        setattr(leg_slot, "stage_names", ["白丝", "裸腿"])
        leg_child = Group(name="腿部", key="VK_UP", back="VK_DOWN", slots=[leg_slot])

        anklet_child = Group(
            name="脚环配件",
            key="VK_LEFT",
            slots=[
                StageSlot(
                    parent_slot=0,
                    parent_stage=0,
                    var="$anklet",
                    members=[anklet],
                    stages=[[], [0]],
                )
            ],
        )

        shoes_slot = StageSlot(
            var="$shoes",
            members=[torso, stocking, bare, anklet, weapon_skip],
            stages=[[0, 1, 2, 3, 4], [0], []],
        )
        setattr(shoes_slot, "stage_names", ["穿鞋", "简约", ""])
        shoes = Group(
            name="鞋子",
            key="VK_RIGHT",
            slots=[shoes_slot],
            children=[leg_child, anklet_child],
        )

        fixed_group = FixedGroup(members=[fixed_part])
        doc = _parse_text("[TextureOverrideBody]\nhash = 11111111\n")

        parent_summary = render_effective_summary(
            doc, shoes, 0, fixed_group=fixed_group, root_groups=[shoes]
        )
        self.assertIn("切换组：鞋子", parent_summary)
        self.assertIn("生效条件：$active == 1", parent_summary)
        self.assertIn("全局常显：头发 (800)", parent_summary)
        self.assertIn("【档 0 (穿鞋)】($shoes == 0)", parent_summary)
        self.assertIn("常驻（本档直出）：穿鞋身体 (12000)、WeaponIB [简单跳过]", parent_summary)
        self.assertIn("交由子组「腿部」：白丝 (500)、裸腿 (500)", parent_summary)
        self.assertIn("交由子组「脚环配件」：脚环 (80)", parent_summary)
        self.assertIn("【档 1 (简约)】($shoes == 1)", parent_summary)
        self.assertIn("跳过（handling = skip）：WeaponIB", parent_summary)
        self.assertIn("【档 2】($shoes == 2)", parent_summary)

        child_summary = render_effective_summary(
            doc, leg_child, 0, fixed_group=fixed_group, root_groups=[shoes]
        )
        self.assertIn("路径：鞋子 › 档 0 (穿鞋) › 腿部", child_summary)
        self.assertIn("按键：VK_UP / 反向：VK_DOWN", child_summary)
        self.assertIn("生效条件：$active == 1 && $shoes == 0", child_summary)
        self.assertIn("同级并列子组：脚环配件", child_summary)
        self.assertIn("常驻（继承自上级）：穿鞋身体 (12000)、WeaponIB [简单跳过]", child_summary)
        self.assertIn("【档 0 (白丝)】($leg1 == 0)", child_summary)
        self.assertIn("本档：白丝 (500)", child_summary)
        self.assertIn("【档 1 (裸腿)】($leg1 == 1)", child_summary)
        self.assertIn("本档：裸腿 (500)", child_summary)

    def test_render_effective_summary_3level_chain_and_empty_stage(self) -> None:
        m_root = DrawIndexedMember("TextureOverrideBody", "RootBase (10)", "30, 0, 0")
        m_mid = DrawIndexedMember("TextureOverrideBody", "MidBase (10)", "30, 30, 0")
        m_leaf = DrawIndexedMember("TextureOverrideBody", "LeafPart (10)", "30, 60, 0")

        grandchild = Group(
            name="细节",
            key="VK_F3",
            slots=[StageSlot(parent_slot=0, parent_stage=1, var="$leaf", members=[m_leaf], stages=[[], [0]])],
        )
        mid = Group(
            name="中层",
            key="VK_F2",
            slots=[StageSlot(parent_slot=0, parent_stage=0, var="$mid", members=[m_mid, m_leaf], stages=[[0], [0, 1]])],
            children=[grandchild],
        )
        root = Group(
            name="顶层",
            key="VK_F1",
            slots=[StageSlot(var="$root", members=[m_root, m_mid, m_leaf], stages=[[0, 1, 2]])],
            children=[mid],
        )

        summary = render_effective_summary(None, grandchild, 0, root_groups=[root])
        self.assertIn("路径：顶层 › 档 0 › 中层 › 档 1 › 细节", summary)
        self.assertIn("生效条件：$active == 1 && $root == 0 && $mid == 1", summary)
        self.assertIn("常驻（继承自上级）：RootBase (10)、MidBase (10)", summary)
        self.assertIn("本档：（空档）", summary)
        self.assertIn("本档：LeafPart (10)", summary)

    def test_color_group_snippet_includes_key_header_and_summary_distinguishes_default(self) -> None:
        doc = _parse_text(
            "[Constants]\n"
            "global $active0 = 0\n"
            "[Present]\n"
            "post $active0 = 0\n"
            "[ShaderOverrideDetect]\n"
            "hash = 11111111\n"
            "$active0 = 1\n"
            "[TextureOverrideDiffuse]\n"
            "hash = abcdef12\n"
            "this = ResourceDefault\n"
            "[TextureOverrideBody]\n"
            "hash = 22222222\n"
            "ps-t0 = ResourceDefault\n"
            "[ResourceDefault]\n"
            "filename = default.dds\n"
            "[ResourceAlt]\n"
            "filename = alt.png\n"
        )
        hash_slot = next(s for s in doc.texture_slots if s.kind == "hash")
        pst_slot = next(s for s in doc.texture_slots if s.kind == "sampler")
        registered = [TextureResource("ResourceReg", "extra/reg.dds", True)]

        color = ColorGroup(
            name="配色",
            key="VK_F8",
            var="$color",
            back="VK_F7",
            slots=[hash_slot.id, pst_slot.id],
            stages=[
                {hash_slot.id: "ResourceDefault", pst_slot.id: "ResourceDefault"},
                {hash_slot.id: "ResourceAlt"},
                {hash_slot.id: "ResourceReg", pst_slot.id: "ResourceMissing"},
            ],
        )

        snippet = render_color_group_snippet(doc, color, registered)
        self.assertIn("[Keycolor]\ncondition = $active0 == 1\nkey = VK_F8\nback = VK_F7\ntype = cycle\n$color = 0,1,2", snippet)
        self.assertIn("[TextureOverrideDiffuse]\nhash = abcdef12\nthis = ResourceDefault", snippet)
        self.assertIn("if $color == 1\n    this = ResourceAlt", snippet)
        self.assertIn("ps-t0 = ResourceDefault", snippet)

        summary = render_color_group_summary(doc, color, registered)
        self.assertIn("换色组：配色", summary)
        self.assertIn("按键：VK_F8 / 反向：VK_F7", summary)
        self.assertIn("生效条件：$active0 == 1", summary)
        self.assertIn("ResourceDefault（默认） -> default.dds", summary)
        self.assertIn("ResourceAlt（指定） -> alt.png", summary)
        self.assertIn("ResourceDefault（沿用默认） -> default.dds", summary)
        self.assertIn("ResourceReg（指定） -> extra/reg.dds", summary)
        self.assertIn("ResourceMissing（指定） [⚠ 声明缺失]", summary)

        # 单档换色组不输出 [Key*]
        single = ColorGroup(
            name="单档",
            key="VK_F8",
            var="$color",
            slots=[hash_slot.id],
            stages=[{hash_slot.id: "ResourceAlt"}],
        )
        single_snippet = render_color_group_snippet(doc, single)
        self.assertNotIn("[Keycolor]", single_snippet)
        self.assertIn("this = ResourceAlt", single_snippet)
        self.assertIn("单档默认", render_color_group_summary(doc, single))


class RealWorldParserWriterFixesTests(unittest.TestCase):
    def test_else_if_detected_in_parser_and_cleaned_in_writer(self) -> None:
        raw = (
            "[Constants]\n"
            "global $active = 0\n"
            "global persist $swapkey7 = 0\n"
            "[Present]\n"
            "post $active = 0\n"
            "[TextureOverrideBody]\n"
            "hash = 12345678\n"
            "match_first_index = 0\n"
            "$active = 1\n"
            "if DRAW_TYPE == 1\n"
            "    ; Base (100)\n"
            "    drawindexed = 300, 0, 0\n"
            "else if $swapkey7 == 1\n"
            "    ; EarA (50)\n"
            "    drawindexed = 150, 300, 0\n"
            "endif\n"
            "if $swapkey7 == 0\n"
            "    ; EarA (50)\n"
            "    drawindexed = 150, 300, 0\n"
            "else if $swapkey7 == 1\n"
            "    ; EarB (60)\n"
            "    drawindexed = 180, 450, 0\n"
            "endif\n"
        )
        doc = _parse_text(raw)
        self.assertTrue(doc.has_user_switch_block)
        self.assertTrue(any("用户切换条件块" in w for w in doc.warnings))
        # EarA 在两个块中重复出现，应按 (section, raw_args) 去重
        self.assertEqual(len(doc.sections["TextureOverrideBody"]), 3)

        # 空 if / else if / endif 完整删除
        self.assertEqual(
            _drop_empty_if_blocks(["if $swapkey7 == 1", "", "else if $swapkey7 == 0", "", "endif"]),
            [],
        )
        # 首分支空时，else if 提升为 if
        self.assertEqual(
            _drop_empty_if_blocks(
                ["if $swapkey7 == 0", "", "else if $swapkey7 == 1", "    ps-t0 = ResourceX", "endif"]
            ),
            ["if $swapkey7 == 1", "    ps-t0 = ResourceX", "endif"],
        )
        # 含 else 或复杂 || 条件不误删非空块
        complex_block = [
            "if $color == 0 || $color == 2",
            "    ps-t0 = ResourceA",
            "else if $color == 1 || $color == 3",
            "    ps-t0 = ResourceB",
            "endif",
        ]
        self.assertEqual(_drop_empty_if_blocks(complex_block), complex_block)

    def test_non_ascii_and_punctuation_texture_resources_roundtrip(self) -> None:
        raw = (
            "[Constants]\n"
            "global $active = 0\n"
            "[Present]\n"
            "post $active = 0\n"
            "[TextureOverrideAeon☆AhaBodyBlend]\n"
            "hash = 4f247fac\n"
            "vb2 = ResourceAeon☆AhaBodyBlend\n"
            "$active = 1\n"
            "[TextureOverrideAeon☆AhaBodyADiffuse]\n"
            "hash = e4f3fc09\n"
            "this = ResourceAeon☆AhaBodyADiffuse\n"
            "[TextureOverrideRobin·SummerettoDiffuse]\n"
            "hash = 46d16da9\n"
            "this = ResourceRobin·SummerettoDiffuse\n"
            "[TextureOverrideKirara]\n"
            "hash = 11223344\n"
            "ps-t0 = ResourceKirara'sBoxHeadDiffuse\n"
            "ps-t1 = copy ResourceRefHeadDiffuse\n"
            "ps-t2 = ref Resource\\ZZMI\\Diffuse unless_null\n"
            "Resource\\ZZMI\\Diffuse = ref Resource绫华BodyDiffuse\n"
            "[ResourceAeon☆AhaBodyBlend]\n"
            "type = Buffer\n"
            "stride = 32\n"
            "filename = body.buf\n"
            "[ResourceAeon☆AhaBodyADiffuse]\n"
            "filename = Aeon☆AhaBodyADiffuse.dds\n"
            "[ResourceRobin·SummerettoDiffuse]\n"
            "filename = Robin·SummerettoDiffuse.dds\n"
            "[ResourceKirara'sBoxHeadDiffuse]\n"
            "filename = Kirara'sBoxHeadDiffuse.dds\n"
            "[Resource绫华BodyDiffuse]\n"
            "filename = 绫华BodyDiffuse.dds\n"
            "[ResourceAlt]\n"
            "filename = alt.dds\n"
        )
        doc = _parse_text(raw)
        slot_ids = {s.id for s in doc.texture_slots}
        self.assertIn("hash:e4f3fc09", slot_ids)
        self.assertIn("hash:46d16da9", slot_ids)
        self.assertIn("textureoverridekirara:ps-t0", slot_ids)
        self.assertIn(r"textureoverridekirara:resource\zzmi\diffuse", slot_ids)
        # copy / unless_null 不应被误识别
        self.assertNotIn("textureoverridekirara:ps-t1", slot_ids)
        self.assertNotIn("textureoverridekirara:ps-t2", slot_ids)
        for slot in doc.texture_slots:
            self.assertEqual(slot.reason, "")

        # 完整回写与可逆恢复
        color = ColorGroup(
            name="换色",
            key="VK_F6",
            var="$c1",
            slots=["hash:e4f3fc09", "textureoverridekirara:ps-t0"],
            stages=[
                {
                    "hash:e4f3fc09": "ResourceAeon☆AhaBodyADiffuse",
                    "textureoverridekirara:ps-t0": "ResourceKirara'sBoxHeadDiffuse",
                },
                {"hash:e4f3fc09": "ResourceAlt", "textureoverridekirara:ps-t0": "ResourceAlt"},
            ],
        )
        rendered = render_full_ini(doc, [], color_groups=[color])
        self.assertIn("this = ResourceAeon☆AhaBodyADiffuse", rendered)
        self.assertIn("ps-t0 = ResourceKirara'sBoxHeadDiffuse", rendered)
        reparsed = _parse_text(rendered)
        # ISWM 贴图条件块不应触发误报
        self.assertEqual(reparsed.warnings, [])
        self.assertFalse(reparsed.has_user_switch_block)
        # 解除接管恢复原样
        released = render_full_ini(reparsed, [])
        self.assertIn("this = ResourceAeon☆AhaBodyADiffuse", released)
        self.assertIn("ps-t0 = ResourceKirara'sBoxHeadDiffuse", released)

        # 外部引用保护：边界精确匹配（不把 ResourceAeon☆Aha2 误当 ResourceAeon☆Aha）
        from app.core.textures import validate_registration
        for bad_name in ("Resource", "Resource A", "Resource[A]", "ResourceA\nB", "ResourceA;x", "ResourceA=1"):
            with self.subTest(bad_name=bad_name), self.assertRaises(ValueError):
                validate_registration(bad_name, "a.dds", set())
        reg = TextureResource("ResourceAeon☆Aha", "a.dds", True)
        text_with_reg = render_full_ini(
            doc,
            [],
            color_groups=[
                ColorGroup(
                    "c", "VK_F6", "$c1", slots=["hash:e4f3fc09"],
                    stages=[{"hash:e4f3fc09": reg.name}, {}],
                )
            ],
            texture_resources=[reg],
        )
        with_longer = text_with_reg + "\n[CommandListExt]\nps-t9 = ResourceAeon☆Aha2\n"
        self.assertEqual(protect_external_resources(with_longer.splitlines(), []), set())
        with_exact = text_with_reg + "\n[CommandListExt]\nps-t9 = ResourceAeon☆Aha\n"
        self.assertEqual(protect_external_resources(with_exact.splitlines(), [reg]), {reg.name.casefold()})

    def test_multi_save_is_byte_identical_without_blank_line_drift(self) -> None:
        raw = (
            "; Naifuer\n\n"
            "; Constants -------------------------\n\n"
            "; Overrides -------------------------\n\n"
            "[TextureOverrideNaifuerBodyPosition]\n"
            "hash = be085382\n"
            "vb0 = ResourceNaifuerBodyPosition\n\n"
            "[TextureOverrideNaifuerBodyBlend]\n"
            "hash = c034288c\n"
            "handling = skip\n"
            "vb1 = ResourceNaifuerBodyBlend\n"
            "draw = 71411, 0\n\n"
            "[TextureOverrideNaifuerBodyA]\n"
            "hash = 606a6e40\n"
            "match_first_index = 0\n"
            "ib = ResourceNaifuerBodyAIB\n"
            "ps-t0 = ResourceDiffuse\n"
            "; Head (5275)\n"
            "drawindexed = 17250, 0, 0\n"
            "; Shoulder (1181)\n"
            "drawindexed = 2994, 17250, 0\n\n"
            "; CommandList -----------------------\n\n"
            "; Resources -------------------------\n\n"
            "[ResourceDiffuse]\n"
            "filename = diff.dds\n"
        )
        doc0 = _parse_text(raw)
        m0 = DrawIndexedMember("TextureOverrideNaifuerBodyA", "Shoulder (1181)", "2994, 17250, 0")
        skip1 = SimpleSkipMember("TextureOverrideSkipAIB", "11111111")
        skip2 = SimpleSkipMember("TextureOverrideSkipBIB", "22222222")
        group = Group(
            name="肩膀",
            key="VK_RIGHT",
            slots=[StageSlot(var="$shoulder", members=[m0, skip1, skip2], stages=[[0], [0, 1], [2]])],
        )
        reg = TextureResource("ResourceCustom", "custom.dds", True)
        color = ColorGroup(
            name="换色",
            key="VK_LEFT",
            var="$c1",
            slots=["textureoverridenaifuerbodya:ps-t0"],
            stages=[
                {"textureoverridenaifuerbodya:ps-t0": "ResourceDiffuse"},
                {"textureoverridenaifuerbodya:ps-t0": "ResourceCustom"},
            ],
        )

        save1 = render_full_ini(
            doc0, [group], simple_skips=[skip1, skip2], color_groups=[color], texture_resources=[reg]
        )
        doc1 = _parse_text(save1)
        save2 = render_full_ini(
            doc1, [group], simple_skips=[skip1, skip2], color_groups=[color], texture_resources=[reg]
        )
        doc2 = _parse_text(save2)
        save3 = render_full_ini(
            doc2, [group], simple_skips=[skip1, skip2], color_groups=[color], texture_resources=[reg]
        )

        self.assertEqual(save1, save2)
        self.assertEqual(save2, save3)
        # 多档重复出现成员在重新解析时正确去重，指纹保持不变且无误报警告
        self.assertEqual(doc1.parts_fingerprint, doc0.parts_fingerprint)
        self.assertEqual(doc1.warnings, [])
        self.assertFalse(doc1.has_user_switch_block)

    def test_repository_samples_exact_multi_save_idempotency(self) -> None:
        samples_dir = Path(__file__).resolve().parents[1] / "samples"
        for path in sorted(samples_dir.glob("*.ini")):
            with self.subTest(sample=path.name):
                doc0 = parse_ini(path)
                groups = [
                    Group(
                        f"G{i}",
                        f"VK_F{i + 1}",
                        slots=[
                            StageSlot(
                                var=f"$iswm_t{i}",
                                members=[
                                    DrawIndexedMember(c.section, c.label, c.raw_args)
                                    for c in doc0.sections[sec]
                                ],
                                stages=[list(range(len(doc0.sections[sec]))), []],
                            )
                        ],
                    )
                    for i, sec in enumerate(doc0.sections)
                ]
                s1 = render_full_ini(doc0, groups)
                d1 = _parse_text(s1)
                s2 = render_full_ini(d1, groups)
                d2 = _parse_text(s2)
                s3 = render_full_ini(d2, groups)
                self.assertEqual(s1, s2)
                self.assertEqual(s2, s3)
                self.assertEqual(d1.parts_fingerprint, doc0.parts_fingerprint)

    def test_suppress_creditinfo_and_iswm_warnings_and_ignore_non_override_drawindexed(self) -> None:
        xxmi_clean = (
            "[Constants]\n"
            "global $active = 0\n"
            "global $creditinfo = 0\n"
            "[Present]\n"
            "post $active = 0\n"
            "run = CommandListCreditInfo\n"
            "[TextureOverrideBodyA]\n"
            "hash = 7138e673\n"
            "match_first_index = 0\n"
            "; BodyA (2944)\n"
            "drawindexed = 8046, 0, 0\n"
            "[CommandListCreditInfo]\n"
            "if $creditinfo == 0 && $active > 0\n"
            "    $creditinfo = 1\n"
            "endif\n"
            "[CommandList_IB_Component1]\n"
            "; ShouldNotAppear (100)\n"
            "drawindexed = 300, 0, 0\n"
            "[CustomShaderTransparency]\n"
            "drawindexed = auto\n"
        )
        doc = _parse_text(xxmi_clean)
        self.assertEqual(doc.warnings, [])
        self.assertFalse(doc.has_user_switch_block)
        # 仅收录 TextureOverride* 内的 drawindexed，不暴露不可回写的 CommandList / CustomShader
        self.assertEqual(list(doc.sections.keys()), ["TextureOverrideBodyA"])
        self.assertEqual(len(doc.sections["TextureOverrideBodyA"]), 1)

        # 原文件某节有重复 drawindexed，仅添加换色组不应触发该节误去重或改变指纹
        dup_raw = (
            "[TextureOverrideBody]\n"
            "hash = 12345678\n"
            "match_first_index = 0\n"
            "; Part (1)\n"
            "drawindexed = 1, 2, 3\n"
            "; Part (1)\n"
            "drawindexed = 1, 2, 3\n"
            "[TextureOverrideDiff]\n"
            "hash = abcdef12\n"
            "this = ResourceA\n"
            "[ResourceA]\n"
            "filename = a.dds\n"
            "[ResourceB]\n"
            "filename = b.dds\n"
        )
        d_before = _parse_text(dup_raw)
        cg = ColorGroup(
            "c", "VK_F5", "$c1", slots=["hash:abcdef12"],
            stages=[{"hash:abcdef12": "ResourceA"}, {"hash:abcdef12": "ResourceB"}],
        )
        out = render_full_ini(d_before, [], color_groups=[cg])
        d_after = _parse_text(out)
        self.assertEqual(d_after.parts_fingerprint, d_before.parts_fingerprint)
        self.assertEqual(d_after.warnings, [])
        self.assertFalse(d_after.has_user_switch_block)

    def test_detect_game_explicit_and_fallback_cues(self) -> None:
        # 显式命名空间优先于注释里的旧插件签名
        self.assertEqual(
            detect_game(["Resource\\SRMI\\PositionBuffer = ref ResourcePos", "; .ini generated by GIMI"]),
            GameKind.HSR,
        )
        self.assertEqual(
            detect_game(["run = CommandList\\GIMI\\SetTextures"]),
            GameKind.GI,
        )
        self.assertEqual(
            detect_game(["run = CommandList\\ZZMI\\SetTextures"]),
            GameKind.ZZZ,
        )
        # 高纯度兜底特征
        self.assertEqual(
            detect_game(["run = CommandList\\global\\ORFix\\ORFix"]),
            GameKind.GI,
        )
        self.assertEqual(
            detect_game(["[TextureOverrideBodyBlend]", "vb1 = ResourceNaifuerBodyBlend"]),
            GameKind.GI,
        )
        self.assertEqual(
            detect_game(["run = CommandListSkinTexture"]),
            GameKind.ZZZ,
        )
        self.assertEqual(
            detect_game(["$\\RabbitFX\\H = $hue"]),
            GameKind.ZZZ,
        )
        # 注释行不误触发，未知保持 UNKNOWN
        self.assertEqual(
            detect_game(["; Resource\\SRMI\\PositionBuffer = ref X", "; vb1 = ResourceBlend", "[TextureOverridePos]", "vb0 = ResourcePos"]),
            GameKind.UNKNOWN,
        )


if __name__ == "__main__":
    unittest.main()
