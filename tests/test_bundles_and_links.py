"""部件打包（PartBundle）、统一组模型（2×2 切换/前提）、内置常显组与换色组前提测试。"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from app.core import project as project_mod
from app.core import rollback as rollback_mod
from app.core.condition_solver import (
    solve_condition_spec,
    solve_group_condition,
)
from app.core.game_template import GameKind
from app.core.ini_parser import parse_ini
from app.core.ini_writer import render_full_ini
from app.core.migrator import apply_migration, prepare_migration
from app.core.preview import (
    render_color_group_snippet,
    render_color_group_summary,
    render_effective_summary,
    render_group_snippet,
)
from app.core.project import (
    ProjectFileError,
    load_part_bundles,
    load_project,
    load_texture_project,
    save_project,
)
from app.models import (
    BundleMember,
    DrawIndexedMember,
    FixedGroup,
    Group,
    PartBundle,
    SimpleSkipMember,
    StageSlot,
    make_default_fixed_group,
)
from app.models.texture import ColorGroup, TextureProject
from app.ui.editor_page import EditorPage
from app.ui.group_meta_bar import _ConditionTriggerDialog
from app.ui.parts_pool import _BundleCreateDialog
from app.ui.state import AppState

SAMPLE_MOD_INI = """\
[TextureOverrideCharBodyA]
hash = 11111111
match_first_index = 0
; 胸罩 (1000)
drawindexed = 1000, 0, 0
; 上衣A (2000)
drawindexed = 2000, 1000, 0
; 上衣后摆A (3000)
drawindexed = 3000, 3000, 0
; 上衣连接 (1200)
drawindexed = 1200, 6000, 0

[TextureOverrideCharBodyB]
hash = 22222222
match_first_index = 0
; 上衣B (2500)
drawindexed = 2500, 0, 0
; 上衣后摆B (3500)
drawindexed = 3500, 2500, 0
"""

SAMPLE_TEXTURE_MOD_INI = """\
[Constants]
global $active = 0

[TextureOverrideCharBodyA]
hash = 11111111
match_first_index = 0
$active = 1
ps-t0 = ResourceDefault
; 上衣A (2000)
drawindexed = 2000, 0, 0

[ResourceDefault]
filename = default.dds

[ResourceRed]
filename = red.dds
"""


def _m(section: str, label: str, raw_args: str) -> DrawIndexedMember:
    return DrawIndexedMember(section=section, label=label, raw_args=raw_args)


def _build_user_scenario():
    """构造用户真实场景：胸罩 + 上衣(A+B打包) + 后摆(A+B打包) + 上衣连接(无切换+任一前提)。"""
    bra = _m("TextureOverrideCharBodyA", "胸罩 (1000)", "1000, 0, 0")
    top_a = _m("TextureOverrideCharBodyA", "上衣A (2000)", "2000, 1000, 0")
    top_b = _m("TextureOverrideCharBodyB", "上衣B (2500)", "2500, 0, 0")
    back_a = _m("TextureOverrideCharBodyA", "上衣后摆A (3000)", "3000, 3000, 0")
    back_b = _m("TextureOverrideCharBodyB", "上衣后摆B (3500)", "3500, 2500, 0")
    conn = _m("TextureOverrideCharBodyA", "上衣连接 (1200)", "1200, 6000, 0")

    top_bundle = PartBundle(id="bundle_1", name="上衣", members=[top_a, top_b])
    back_bundle = PartBundle(id="bundle_2", name="后摆", members=[back_a, back_b])
    top_bm = BundleMember(bundle_id="bundle_1")
    back_bm = BundleMember(bundle_id="bundle_2")

    g_bra = Group(
        name="胸罩",
        key="1",
        slots=[StageSlot(var="$bra", members=[bra], stages=[[0], []])],
    )
    g_top = Group(
        name="上衣",
        key="2",
        slots=[StageSlot(var="$top", members=[top_bm], stages=[[0], []])],
    )
    g_back = Group(
        name="后摆",
        key="3",
        slots=[StageSlot(var="$back", members=[back_bm], stages=[[0], []])],
    )
    g_conn = Group(
        name="上衣连接",
        key="",
        slots=[StageSlot(var="", members=[conn], stages=[[0]])],
        enable_switch=False,
        enable_condition=True,
        condition_mode="any",
        condition_triggers=[bra, top_bm, back_bm],
    )
    return (
        [g_bra, g_top, g_back, g_conn],
        [top_bundle, back_bundle],
        {
            "bra": bra,
            "top_a": top_a,
            "top_b": top_b,
            "back_a": back_a,
            "back_b": back_b,
            "conn": conn,
            "top_bm": top_bm,
            "back_bm": back_bm,
        },
    )


class ConditionSolverTests(unittest.TestCase):
    def test_any_all_none_on_user_scenario(self) -> None:
        groups, bundles, _parts = _build_user_scenario()
        g_conn = groups[3]

        res_any = solve_group_condition(g_conn, groups, bundles)
        self.assertFalse(res_any.always_true)
        self.assertFalse(res_any.always_false)
        self.assertFalse(res_any.has_cycle)
        self.assertEqual(res_any.missing_triggers, ())
        self.assertEqual(res_any.show_condition, "$bra == 0 || $top == 0 || $back == 0")
        self.assertEqual(res_any.hide_condition, "$bra == 1 && $top == 1 && $back == 1")

        g_conn.condition_mode = "all"
        res_all = solve_group_condition(g_conn, groups, bundles)
        self.assertEqual(res_all.show_condition, "$bra == 0 && $top == 0 && $back == 0")
        self.assertEqual(res_all.hide_condition, "$back != 0 || $bra != 0 || $top != 0")

        g_conn.condition_mode = "none"
        res_none = solve_group_condition(g_conn, groups, bundles)
        self.assertEqual(res_none.show_condition, "$bra == 1 && $top == 1 && $back == 1")
        self.assertEqual(res_none.hide_condition, "$back != 1 || $bra != 1 || $top != 1")

    def test_chained_precondition_and_cycle_detection(self) -> None:
        groups, bundles, parts = _build_user_scenario()
        g_bra, g_top, g_back, g_conn = groups

        # 胸罩自身有按键切换，同时受「上衣 || 后摆」前提门控
        g_bra.enable_condition = True
        g_bra.condition_mode = "any"
        g_bra.condition_triggers = [parts["top_bm"], parts["back_bm"]]

        bra_cond = solve_group_condition(g_bra, groups, bundles)
        self.assertFalse(bra_cond.has_cycle)
        self.assertEqual(bra_cond.show_condition, "$top == 0 || $back == 0")

        # 上衣连接监听 [胸罩, 上衣, 后摆]（任一），串行依赖求解不报错且包含胸罩前提
        conn_cond = solve_group_condition(g_conn, groups, bundles)
        self.assertFalse(conn_cond.has_cycle)
        self.assertIn("$top == 0", conn_cond.show_condition)
        self.assertIn("$back == 0", conn_cond.show_condition)

        # 制造循环依赖：上衣 也依赖 胸罩 -> 检测出 has_cycle
        g_top.enable_condition = True
        g_top.condition_mode = "any"
        g_top.condition_triggers = [parts["bra"]]
        cycle_res = solve_group_condition(g_bra, groups, bundles)
        self.assertTrue(cycle_res.has_cycle)
        self.assertTrue(cycle_res.always_false)

    def test_multi_stage_and_nested_child_takeover(self) -> None:
        a = _m("TextureOverrideCharBodyA", "胸罩 (1000)", "1000, 0, 0")
        b = _m("TextureOverrideCharBodyA", "上衣A (2000)", "2000, 1000, 0")
        conn = _m("TextureOverrideCharBodyA", "上衣连接 (1200)", "1200, 6000, 0")

        child = Group(
            name="内层",
            key="2",
            slots=[StageSlot(parent_slot=0, parent_stage=0, var="$inner", members=[a], stages=[[], [0]])],
        )
        parent = Group(
            name="外层",
            key="1",
            slots=[StageSlot(var="$outer", members=[a, b], stages=[[0, 1], [1], []])],
            children=[child],
        )
        g_link = Group(
            name="联动",
            key="",
            slots=[StageSlot(var="", members=[conn], stages=[[0]])],
            enable_switch=False,
            enable_condition=True,
            condition_mode="all",
            condition_triggers=[a, b],
        )
        res = solve_group_condition(g_link, [parent, g_link])
        self.assertEqual(res.show_condition, "$outer == 0 && $inner == 1")
        self.assertEqual(res.missing_triggers, ())

        g_none = Group(
            name="全无",
            key="",
            slots=[StageSlot(var="", members=[conn], stages=[[0]])],
            enable_switch=False,
            enable_condition=True,
            condition_mode="none",
            condition_triggers=[b],
        )
        res_none = solve_group_condition(g_none, [parent, g_none])
        self.assertEqual(res_none.show_condition, "$outer == 2")

    def test_empty_always_false_and_missing_triggers(self) -> None:
        groups, bundles, parts = _build_user_scenario()
        g_conn = groups[3]

        # 空监听列表 -> 恒假
        g_empty = Group(
            name="空",
            key="",
            slots=[StageSlot(var="", members=[parts["conn"]], stages=[[0]])],
            enable_switch=False,
            enable_condition=True,
            condition_mode="any",
            condition_triggers=[],
        )
        res_empty = solve_group_condition(g_empty, [*groups[:3], g_empty], bundles)
        self.assertTrue(res_empty.always_false)
        self.assertFalse(res_empty.always_true)

        # 移除胸罩组后，bra 成为失效依赖
        res_missing = solve_group_condition(g_conn, groups[1:], bundles)
        self.assertEqual(len(res_missing.missing_triggers), 1)
        self.assertEqual(res_missing.missing_triggers[0], parts["bra"])
        self.assertEqual(res_missing.show_condition, "$top == 0 || $back == 0")

        # all 模式下任一 trigger 恒假 -> 整体恒假
        g_conn.condition_mode = "all"
        res_all_missing = solve_group_condition(g_conn, groups[1:], bundles)
        self.assertTrue(res_all_missing.always_false)


class WriterAndPreviewTests(unittest.TestCase):
    def test_user_scenario_chained_precondition_writeback_preview_and_idempotency(self) -> None:
        groups, bundles, parts = _build_user_scenario()
        g_bra, g_top, g_back, g_conn = groups
        # 胸罩受「上衣 || 后摆」前提门控；上衣连接直接监听「上衣 || 后摆」
        g_bra.enable_condition = True
        g_bra.condition_mode = "any"
        g_bra.condition_triggers = [parts["top_bm"], parts["back_bm"]]
        g_conn.condition_triggers = [parts["top_bm"], parts["back_bm"]]

        with tempfile.TemporaryDirectory() as td:
            ini_path = Path(td) / "mod.ini"
            ini_path.write_text(SAMPLE_MOD_INI, encoding="utf-8")
            doc = parse_ini(ini_path)

            out1 = render_full_ini(doc, groups, GameKind.ZZZ, part_bundles=bundles)

            # 无切换组「上衣连接」不生成额外 Key 节；胸罩 Key 节带生效前提门控
            head = out1.split("[TextureOverrideCharBodyA]")[0]
            self.assertNotIn("上衣连接", head)
            self.assertIn("[Keybra]", head)
            self.assertIn("condition = $active == 1 && ($top == 0 || $back == 0)", head)
            self.assertIn("[Keytop]", head)
            self.assertIn("[Keyback]", head)

            body_a_part = out1.split("[TextureOverrideCharBodyA]")[1].split("[TextureOverrideCharBodyB]")[0]
            body_b_part = out1.split("[TextureOverrideCharBodyB]")[1]

            # 胸罩的 drawindexed 带有前提 && 自身档位条件
            self.assertIn("if ($top == 0 || $back == 0) && $bra == 0", body_a_part)
            self.assertIn("drawindexed = 1000, 0, 0", body_a_part)

            # BodyA 与 BodyB 各自包含打包件展开后的 drawindexed 且条件一致
            self.assertIn("drawindexed = 2000, 1000, 0", body_a_part)
            self.assertIn("drawindexed = 2500, 0, 0", body_b_part)
            self.assertIn("if $top == 0", body_a_part)
            self.assertIn("if $top == 0", body_b_part)
            self.assertIn("if $back == 0", body_a_part)
            self.assertIn("if $back == 0", body_b_part)

            # 无切换条件组「上衣连接」正确写入 BodyA
            self.assertIn("; --- 切换组 上衣连接 ---", body_a_part)
            self.assertIn("if $top == 0 || $back == 0", body_a_part)
            self.assertIn("drawindexed = 1200, 6000, 0", body_a_part)

            # 预览与写回一致
            conn_summary = render_effective_summary(
                doc, g_conn, slot_idx=0, root_groups=groups, part_bundles=bundles
            )
            conn_snippet = render_group_snippet(
                g_conn, root_groups=groups, part_bundles=bundles
            )
            self.assertIn("$top == 0 || $back == 0", conn_summary)
            self.assertIn("if $top == 0 || $back == 0", conn_snippet)

            bra_snippet = render_group_snippet(
                g_bra, root_groups=groups, part_bundles=bundles
            )
            self.assertIn("condition = $active == 1 && ($top == 0 || $back == 0)", bra_snippet)

            # 二次写回严格字节级幂等
            ini_path.write_bytes(out1.encode("utf-8"))
            doc2 = parse_ini(ini_path)
            out2 = render_full_ini(doc2, groups, GameKind.ZZZ, part_bundles=bundles)
            self.assertEqual(out1, out2)

    def test_default_fixed_group_checked_and_unchecked_draw_and_simple_skip(self) -> None:
        bra = _m("TextureOverrideCharBodyA", "胸罩 (1000)", "1000, 0, 0")
        conn = _m("TextureOverrideCharBodyA", "上衣连接 (1200)", "1200, 6000, 0")
        skip_always_hide = SimpleSkipMember(section="TextureOverrideHideIB", hash="deadbeef")
        skip_always_show = SimpleSkipMember(section="TextureOverrideShowIB", hash="cafebabe")

        dfg = make_default_fixed_group("常显")
        # 索引 0 (bra) 勾选 -> 常显输出；索引 1 (conn) 不勾 -> 常隐不输出；
        # 索引 2 (skip_always_hide) 不勾 -> 无条件 handling = skip；索引 3 (skip_always_show) 勾选 -> 不写 skip 节
        dfg.slots[0].members = [bra, conn, skip_always_hide, skip_always_show]
        dfg.slots[0].stages = [[0, 3]]

        with tempfile.TemporaryDirectory() as td:
            ini_path = Path(td) / "mod.ini"
            ini_path.write_text(SAMPLE_MOD_INI, encoding="utf-8")
            doc = parse_ini(ini_path)

            out = render_full_ini(
                doc,
                [dfg],
                GameKind.ZZZ,
                simple_skips=[skip_always_hide, skip_always_show],
            )
            body_a = out.split("[TextureOverrideCharBodyA]")[1].split("[TextureOverrideCharBodyB]")[0]
            self.assertIn("drawindexed = 1000, 0, 0", body_a)
            self.assertNotIn("drawindexed = 1200, 6000, 0", body_a)

            # 未勾选的 SimpleSkip -> 无条件 handling = skip
            self.assertIn("[TextureOverrideHideIB]", out)
            hide_sec = out.split("[TextureOverrideHideIB]")[1].split("[")[0]
            self.assertIn("hash = deadbeef", hide_sec)
            self.assertIn("handling = skip", hide_sec)
            self.assertNotIn("if ", hide_sec)

            # 已勾选的 SimpleSkip -> 始终显示，不生成 skip 节
            self.assertNotIn("[TextureOverrideShowIB]", out)

            # 预览与写回一致
            snippet = render_group_snippet(dfg, root_groups=[dfg])
            self.assertIn("[TextureOverrideHideIB]", snippet)
            self.assertIn("handling = skip", snippet)
            self.assertNotIn("[TextureOverrideShowIB]", snippet)

    def test_simple_skip_member_in_conditioned_group(self) -> None:
        groups, bundles, parts = _build_user_scenario()
        skip = SimpleSkipMember(section="TextureOverrideExtraIB", hash="deadbeef")
        g_skip = Group(
            name="隐藏跳过",
            key="",
            slots=[StageSlot(var="", members=[skip], stages=[[0]])],
            enable_switch=False,
            enable_condition=True,
            condition_mode="any",
            condition_triggers=[parts["bra"]],
        )
        with tempfile.TemporaryDirectory() as td:
            ini_path = Path(td) / "mod.ini"
            ini_path.write_text(SAMPLE_MOD_INI, encoding="utf-8")
            doc = parse_ini(ini_path)
            out = render_full_ini(
                doc,
                [*groups[:3], g_skip],
                GameKind.ZZZ,
                simple_skips=[skip],
                part_bundles=bundles,
            )
            self.assertIn("[TextureOverrideExtraIB]", out)
            self.assertIn("if $bra != 0", out)
            self.assertIn("handling = skip", out)

    def test_color_group_precondition_writeback_and_preview(self) -> None:
        top_a = _m("TextureOverrideCharBodyA", "上衣A (2000)", "2000, 0, 0")
        g_top = Group(
            name="上衣",
            key="1",
            slots=[StageSlot(var="$top", members=[top_a], stages=[[0], []])],
        )
        with tempfile.TemporaryDirectory() as td:
            ini_path = Path(td) / "mod.ini"
            ini_path.write_text(SAMPLE_TEXTURE_MOD_INI, encoding="utf-8")
            doc = parse_ini(ini_path)
            slot_id = doc.texture_slots[0].id
            cg = ColorGroup(
                name="上衣换色",
                key="2",
                var="$color",
                slots=[slot_id],
                stages=[{slot_id: "ResourceDefault"}, {slot_id: "ResourceRed"}],
                enable_condition=True,
                condition_mode="any",
                condition_triggers=[top_a],
            )
            out = render_full_ini(doc, [g_top], GameKind.ZZZ, color_groups=[cg])
            self.assertIn("[Keycolor]", out)
            self.assertIn("condition = $active == 1 && $top == 0", out)
            self.assertIn("if $top == 0", out)
            self.assertIn("ps-t0 = ResourceRed", out)

            summary = render_color_group_summary(doc, cg, root_groups=[g_top])
            snippet = render_color_group_snippet(doc, cg, root_groups=[g_top])
            self.assertIn("$top == 0", summary)
            self.assertIn("condition = $active == 1 && $top == 0", snippet)

            # 校验失效依赖会被阻止保存
            cg_bad = ColorGroup(
                name="坏换色",
                key="3",
                var="$badcolor",
                slots=[slot_id],
                stages=[{slot_id: "ResourceDefault"}, {slot_id: "ResourceRed"}],
                enable_condition=True,
                condition_mode="any",
                condition_triggers=[_m("TextureOverrideCharBodyA", "不存在 (1)", "1, 0, 0")],
            )
            with self.assertRaises(ValueError):
                render_full_ini(doc, [g_top], GameKind.ZZZ, color_groups=[cg_bad])


class ProjectAndMigrationTests(unittest.TestCase):
    def test_project_roundtrip_legacy_link_groups_and_corrupt_rejection(self) -> None:
        groups, bundles, parts = _build_user_scenario()
        cg = ColorGroup(
            name="换色",
            key="4",
            var="$c1",
            slots=[],
            stages=[{}],
            enable_condition=True,
            condition_mode="all",
            condition_triggers=[parts["bra"], parts["top_bm"]],
        )
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ini_path = root / "mod.ini"
            ini_path.write_text(SAMPLE_MOD_INI, encoding="utf-8")
            doc = parse_ini(ini_path)

            with patch.object(project_mod, "_PROJECT_ROOT_DEFAULT", root / "data"):
                tp = TextureProject(
                    color_groups=[cg],
                    group_order=["ordinary:0", "ordinary:3", "color:0", "ordinary:1", "ordinary:2"],
                )
                saved_path = save_project(
                    ini_path,
                    doc.parts_fingerprint,
                    groups,
                    game="zzz",
                    fixed_group=FixedGroup(),
                    simple_skips=[],
                    texture_project=tp,
                    part_bundles=bundles,
                )

                loaded = load_project(ini_path)
                self.assertIsNotNone(loaded)
                loaded_groups, _fixed, _skips, _game, _fp = loaded
                loaded_bundles = load_part_bundles(ini_path)
                loaded_tp = load_texture_project(ini_path)

                self.assertEqual(len(loaded_bundles), 2)
                self.assertEqual(loaded_bundles[0].name, "上衣")
                self.assertEqual(len(loaded_groups), 4)
                g_conn = loaded_groups[3]
                self.assertFalse(g_conn.enable_switch)
                self.assertTrue(g_conn.enable_condition)
                self.assertEqual(g_conn.condition_mode, "any")
                self.assertEqual(len(g_conn.condition_triggers), 3)

                self.assertEqual(len(loaded_tp.color_groups), 1)
                self.assertTrue(loaded_tp.color_groups[0].enable_condition)
                self.assertEqual(loaded_tp.color_groups[0].condition_mode, "all")
                self.assertEqual(len(loaded_tp.color_groups[0].condition_triggers), 2)

                # 兼容加载旧版 link_groups JSON -> 无损转为统一无切换+有前提 Group
                raw = json.loads(saved_path.read_text(encoding="utf-8"))
                raw["groups"] = raw["groups"][:3]
                raw["link_groups"] = [
                    {
                        "name": "旧版联动",
                        "mode": "any",
                        "triggers": [{"kind": "bundle", "bundle_id": "bundle_1"}],
                        "members": [
                            {
                                "kind": "drawindexed",
                                "section": "TextureOverrideCharBodyA",
                                "label": "上衣连接 (1200)",
                                "raw_args": "1200, 6000, 0",
                            }
                        ],
                    }
                ]
                saved_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
                legacy_loaded = load_project(ini_path)
                self.assertIsNotNone(legacy_loaded)
                legacy_groups = legacy_loaded[0]
                self.assertEqual(len(legacy_groups), 4)
                converted = legacy_groups[3]
                self.assertEqual(converted.name, "旧版联动")
                self.assertFalse(converted.enable_switch)
                self.assertTrue(converted.enable_condition)
                self.assertEqual(converted.condition_mode, "any")
                self.assertEqual(converted.condition_triggers, [BundleMember(bundle_id="bundle_1")])
                self.assertEqual(converted.slots[0].members, [parts["conn"]])
                self.assertEqual(converted.slots[0].stages, [[0]])

                # 损坏 part_bundles 应抛出 ProjectFileError，不静默吞错
                raw["part_bundles"] = "not-a-list"
                saved_path.write_text(json.dumps(raw), encoding="utf-8")
                with self.assertRaises(ProjectFileError):
                    load_part_bundles(ini_path)

    def test_migration_updates_bundle_and_cascades_triggers_in_groups_and_color_groups(self) -> None:
        groups, bundles, parts = _build_user_scenario()
        cg = ColorGroup(
            name="换色",
            key="4",
            var="$c1",
            slots=[],
            stages=[{}],
            enable_condition=True,
            condition_mode="any",
            condition_triggers=[parts["bra"], parts["back_bm"]],
        )
        updated_ini = """\
[TextureOverrideCharBodyA]
hash = 11111111
match_first_index = 0
; 胸罩 (1000)
drawindexed = 1000, 0, 0
; 上衣A (2000)
drawindexed = 2000, 1000, 5
; 上衣连接 (1200)
drawindexed = 1200, 6000, 0

[TextureOverrideCharBodyB]
hash = 22222222
match_first_index = 0
; 上衣B (2500)
drawindexed = 2500, 0, 5
"""
        with tempfile.TemporaryDirectory() as td:
            ini_path = Path(td) / "mod.ini"
            ini_path.write_text(updated_ini, encoding="utf-8")
            new_doc = parse_ini(ini_path)

            prep = prepare_migration(
                new_doc,
                groups,
                FixedGroup(),
                part_bundles=bundles,
                color_groups=[cg],
            )
            res = apply_migration(
                groups,
                FixedGroup(),
                prep.resolved,
                part_bundles=bundles,
                color_groups=[cg],
            )

            # 上衣打包件保留且内部 raw_args 已更新；后摆打包件全部失效被移除
            self.assertEqual(len(res.part_bundles), 1)
            self.assertEqual(res.part_bundles[0].id, "bundle_1")
            self.assertEqual(res.part_bundles[0].members[0].raw_args, "2000, 1000, 5")
            self.assertEqual(res.part_bundles[0].members[1].raw_args, "2500, 0, 5")

            # 后摆组槽位中对已删 bundle_2 的引用已级联清理
            self.assertEqual(res.groups[2].slots[0].members, [])
            self.assertEqual(res.groups[2].slots[0].stages, [[], []])

            # 上衣连接组与换色组中对 bundle_2 的监听均已清理
            self.assertEqual(len(res.groups[3].condition_triggers), 2)
            self.assertEqual(res.groups[3].slots[0].members, [parts["conn"]])
            self.assertEqual(len(res.color_groups), 1)
            self.assertEqual(res.color_groups[0].condition_triggers, [parts["bra"]])


class StateAndUiSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_bundle_create_merge_conflict_dissolve_and_default_fixed_behavior(self) -> None:
        state = AppState()
        with tempfile.TemporaryDirectory() as td:
            ini_path = Path(td) / "mod.ini"
            ini_path.write_text(SAMPLE_MOD_INI, encoding="utf-8")
            state.set_document(parse_ini(ini_path))

            # 打开文档后自动存在内置不可删「常显」组
            dfg = state.default_fixed_group()
            self.assertIsNotNone(dfg)
            self.assertTrue(dfg.is_default_fixed)
            state.remove_group(0)
            self.assertIs(state.default_fixed_group(), dfg)

            top_a = _m("TextureOverrideCharBodyA", "上衣A (2000)", "2000, 1000, 0")
            top_b = _m("TextureOverrideCharBodyB", "上衣B (2500)", "2500, 0, 0")
            bra = _m("TextureOverrideCharBodyA", "胸罩 (1000)", "1000, 0, 0")
            conn = _m("TextureOverrideCharBodyA", "上衣连接 (1200)", "1200, 6000, 0")
            skip = SimpleSkipMember(section="TextureOverrideWeaponIB", hash="12345678")
            state.set_simple_skips([skip])

            # 普通件加入常显默认勾选；简单跳过 IB 加入常显默认不勾选（始终跳过）
            self.assertTrue(state.toggle_fixed_member(bra))
            self.assertTrue(state.toggle_fixed_member(skip))
            bra_idx = dfg.slots[0].members.index(bra)
            skip_idx = dfg.slots[0].members.index(skip)
            self.assertIn(bra_idx, dfg.slots[0].stages[0])
            self.assertNotIn(skip_idx, dfg.slots[0].stages[0])

            # 先把 top_a 和 top_b 放进同一个普通组、不同档位 -> 打包应拒绝
            g = Group(
                name="衣服",
                key="1",
                slots=[StageSlot(var="$cloth", members=[top_a, top_b], stages=[[0], [1]])],
            )
            state.add_group(g)
            bundle, err = state.create_part_bundle("上衣", [top_a, top_b])
            self.assertIsNone(bundle)
            self.assertTrue(bool(err))

            # 改成同档位勾选 -> 打包成功并原地合并为 1 行 BundleMember
            g.slots[0].stages = [[0, 1], []]
            bundle, err = state.create_part_bundle("上衣", [top_a, top_b])
            self.assertIsNotNone(bundle)
            self.assertEqual(err, "")
            self.assertEqual(len(g.slots[0].members), 1)
            self.assertIsInstance(g.slots[0].members[0], BundleMember)
            self.assertEqual(g.slots[0].stages, [[0], []])

            # 无切换+有前提组与普通组互斥
            g_conn = Group(
                name="连接",
                key="",
                slots=[StageSlot(var="", members=[], stages=[[]])],
                enable_switch=False,
                enable_condition=True,
                condition_mode="any",
                condition_triggers=[BundleMember(bundle_id=bundle.id)],
            )
            state.add_group(g_conn)
            self.assertFalse(state.add_member_to_current_group(BundleMember(bundle_id=bundle.id)))
            self.assertTrue(state.add_member_to_current_group(conn))
            # 已属于连接组的成员不能再加入常显
            self.assertFalse(state.toggle_fixed_member(conn))

            # 解散打包件：普通组与连接组 triggers 均原地还原为 top_a + top_b
            self.assertTrue(state.dissolve_part_bundle(bundle.id))
            self.assertEqual(state.part_bundles(), [])
            self.assertEqual(g.slots[0].members, [top_a, top_b])
            self.assertEqual(g.slots[0].stages, [[0, 1], []])
            self.assertEqual(g_conn.condition_triggers, [top_a, top_b])

    def test_editor_page_ui_e2e_save_reload_and_splitter_width(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ini_path = root / "mod.ini"
            ini_path.write_text(SAMPLE_MOD_INI, encoding="utf-8")

            with (
                patch.object(project_mod, "_PROJECT_ROOT_DEFAULT", root / "data"),
                patch.object(rollback_mod, "_PROJECT_ROOT_DEFAULT", root / "data"),
            ):
                state = AppState()
                page = EditorPage(state)
                try:
                    page.resize(1280, 800)
                    page.show()
                    self._app.processEvents()

                    page.load_ini(str(ini_path))
                    self._app.processEvents()

                    groups, bundles, _parts = _build_user_scenario()
                    state.restore_project_configuration(
                        groups,
                        FixedGroup(),
                        [],
                        part_bundles=bundles,
                    )
                    self._app.processEvents()

                    # 左栏打包部件展开后，最小宽度依然 <= 240px
                    self.assertLessEqual(page.parts_pool.minimumSizeHint().width(), 240)
                    self.assertTrue(page.parts_pool.bundle_header.isVisible())
                    self.assertEqual(page.parts_pool.bundle_list.count(), 2)

                    # 选中含打包件的普通组「上衣」-> StageMatrix 刷新与档位摘要正常显示打包名
                    state.set_current_group_ref(state.groups()[1])
                    self._app.processEvents()
                    self.assertIs(page.matrix_stack.currentWidget(), page.stage_matrix)
                    self.assertIn(
                        "上衣",
                        state.stage_summary_text(state.groups()[1].slots[0], 0),
                    )

                    # 选中无切换+有前提组「上衣连接」-> 依然走统一的 GroupMetaBar + StageMatrix（单列）
                    g_conn = state.groups()[3]
                    state.set_current_group_ref(g_conn)
                    self._app.processEvents()
                    self.assertIs(page.matrix_stack.currentWidget(), page.stage_matrix)
                    self.assertTrue(page.group_meta_bar.isVisible())
                    self.assertFalse(page.group_meta_bar.cb_enable_switch.isChecked())
                    self.assertTrue(page.group_meta_bar.cb_enable_condition.isChecked())
                    self.assertIn(
                        "$bra == 0 || $top == 0 || $back == 0",
                        page.group_meta_bar.lbl_cond_preview.text(),
                    )
                    self.assertIn(
                        "$bra == 0 || $top == 0 || $back == 0",
                        page.preview.edit.toPlainText(),
                    )

                    # 保存 INI + 持久化工程
                    page._on_save()
                    self._app.processEvents()
                    saved_text_1 = ini_path.read_text(encoding="utf-8")
                    self.assertIn("; --- 切换组 上衣连接 ---", saved_text_1)
                    self.assertIn("if $bra == 0 || $top == 0 || $back == 0", saved_text_1)

                    # 重新打开同一 INI -> 完整恢复打包件与统一组
                    state2 = AppState()
                    page2 = EditorPage(state2)
                    try:
                        page2.load_ini(str(ini_path))
                        self._app.processEvents()
                        self.assertEqual(len(state2.part_bundles()), 2)
                        non_fixed = [g for g in state2.groups() if not g.is_default_fixed]
                        self.assertEqual(len(non_fixed), 4)
                        self.assertEqual(non_fixed[3].name, "上衣连接")
                        self.assertFalse(non_fixed[3].enable_switch)
                        self.assertTrue(non_fixed[3].enable_condition)

                        # 再次保存必须严格字节级幂等
                        page2._on_save()
                        self._app.processEvents()
                        saved_text_2 = ini_path.read_text(encoding="utf-8")
                        self.assertEqual(saved_text_1, saved_text_2)
                    finally:
                        page2.close()
                        page2.deleteLater()
                finally:
                    page.close()
                    page.deleteLater()
                    self._app.processEvents()

    def test_checkable_lists_toggle_on_row_and_checkbox_click_without_double_toggle(self) -> None:
        bra = _m("TextureOverrideCharBodyA", "胸罩 (1000)", "1000, 0, 0")
        top_a = _m("TextureOverrideCharBodyA", "上衣A (2000)", "2000, 1000, 0")
        top_b = _m("TextureOverrideCharBodyB", "上衣B (2500)", "2500, 0, 0")

        host = QWidget()
        host.resize(600, 500)
        host.show()
        dlg = _BundleCreateDialog(host, [bra, top_a, top_b], default_name="上衣")
        dlg.show()
        self._app.processEvents()
        try:
            lw = dlg.list_widget
            rect0 = lw.visualItemRect(lw.item(0))
            text_pos = QPoint(rect0.center().x() + 40, rect0.center().y())
            QTest.mouseClick(lw.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, text_pos)
            self._app.processEvents()
            self.assertEqual(lw.item(0).checkState(), Qt.CheckState.Checked)

            QTest.mouseClick(lw.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, text_pos)
            self._app.processEvents()
            self.assertEqual(lw.item(0).checkState(), Qt.CheckState.Unchecked)

            check_pos = QPoint(rect0.left() + 18, rect0.center().y())
            QTest.mouseClick(lw.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, check_pos)
            self._app.processEvents()
            self.assertEqual(lw.item(0).checkState(), Qt.CheckState.Checked)

            rect1 = lw.visualItemRect(lw.item(1))
            text_pos1 = QPoint(rect1.center().x() + 40, rect1.center().y())
            QTest.mouseClick(lw.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, text_pos1)
            self._app.processEvents()
            self.assertEqual(lw.item(1).checkState(), Qt.CheckState.Checked)
            self.assertTrue(dlg.yesButton.isEnabled())
        finally:
            dlg.close()
            dlg.deleteLater()

        # 生效前提触发源弹窗同样复用 CheckableListWidget
        state = AppState()
        g = Group(name="胸罩", key="1", slots=[StageSlot(var="$bra", members=[bra, top_a], stages=[[0, 1], []])])
        g_conn = Group(
            name="连接",
            key="",
            slots=[StageSlot(var="", members=[], stages=[[]])],
            enable_switch=False,
            enable_condition=True,
        )
        state.add_group(g)
        state.add_group(g_conn)

        trig_dlg = _ConditionTriggerDialog(state, g_conn, host)
        trig_dlg.show()
        self._app.processEvents()
        try:
            tl = trig_dlg.list_widget
            rect0 = tl.visualItemRect(tl.item(0))
            text_pos = QPoint(rect0.center().x() + 40, rect0.center().y())
            QTest.mouseClick(tl.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, text_pos)
            self._app.processEvents()
            self.assertEqual(len(trig_dlg.selected_triggers()), 1)
            self.assertEqual(tl.item(0).checkState(), Qt.CheckState.Checked)

            check_pos = QPoint(rect0.left() + 18, rect0.center().y())
            QTest.mouseClick(tl.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, check_pos)
            self._app.processEvents()
            self.assertEqual(len(trig_dlg.selected_triggers()), 0)
            self.assertEqual(tl.item(0).checkState(), Qt.CheckState.Unchecked)
        finally:
            trig_dlg.close()
            trig_dlg.deleteLater()
            host.close()
            host.deleteLater()
            self._app.processEvents()


if __name__ == "__main__":
    unittest.main()
