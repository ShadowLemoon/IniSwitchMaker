"""Track B 专项测试：嵌套子组/分表 UX 重构、关键 Bug 回归与编辑器日常效率。"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import CheckBox

from app.core.ini_parser import parse_ini
from app.i18n.core import i18n
from app.models import (
    DrawCall,
    DrawIndexedMember,
    FixedGroup,
    Group,
    IniDocument,
    SimpleSkipMember,
    StageSlot,
)
from app.ui.editor_page import EditorPage
from app.ui.group_list import GroupList, _ChildStageDialog, _MountTargetDialog
from app.ui.group_meta_bar import GroupMetaBar, qt_key_event_to_3dm
from app.ui.parts_pool import PartsPool
from app.ui.preview_panel import PreviewPanel
from app.ui.stage_matrix import StageMatrix, _MountStageDialog
from app.ui.state import AppState

_APP = QApplication.instance() or QApplication([])


def _draw(section: str, label: str, raw_args: str) -> DrawIndexedMember:
    return DrawIndexedMember(section=section, label=label, raw_args=raw_args)


def _make_demo_doc() -> tuple[IniDocument, dict[str, DrawIndexedMember]]:
    calls_a = [
        DrawCall("TextureOverrideBodyA", 0, "头部基础 (1200)", "3600, 0, 0", 1, False),
        DrawCall("TextureOverrideBodyA", 1, "穿鞋身体 (12000)", "36000, 3600, 0", 2, False),
        DrawCall("TextureOverrideBodyA", 2, "穿鞋身体-白丝 (4200)", "12600, 39600, 0", 3, False),
        DrawCall("TextureOverrideBodyA", 3, "穿鞋身体-裸腿 (4100)", "12300, 52200, 0", 4, False),
        DrawCall("TextureOverrideBodyA", 4, "裸足身体 (11500)", "34500, 64500, 0", 5, False),
        DrawCall("TextureOverrideBodyA", 5, "裸足身体-白丝 (4000)", "12000, 99000, 0", 6, False),
    ]
    calls_b = [
        DrawCall("TextureOverrideBodyB", 0, "脚环配件A (880)", "2640, 0, 0", 10, False),
        DrawCall("TextureOverrideBodyB", 1, "脚环配件B (720)", "2160, 2640, 0", 11, False),
    ]
    raw_lines = [
        "[Constants]",
        "global persist $ext_var = 0",
        "",
        "[TextureOverrideBodyA]",
        "hash = 847d5c37",
        "match_first_index = 0",
        *[line for c in calls_a for line in (f"; {c.label}", f"drawindexed = {c.raw_args}")],
        "",
        "[TextureOverrideBodyB]",
        "hash = 847d5c37",
        "match_first_index = 100",
        *[line for c in calls_b for line in (f"; {c.label}", f"drawindexed = {c.raw_args}")],
        "",
    ]
    doc = IniDocument(
        path=Path("demo_dir/sample.ini"),
        encoding="utf-8",
        line_ending="\n",
        raw_lines=raw_lines,
        sections={"TextureOverrideBodyA": calls_a, "TextureOverrideBodyB": calls_b},
        source_section_names=("Constants", "TextureOverrideBodyA", "TextureOverrideBodyB"),
    )
    members = {
        c.label.split(" ")[0]: _draw(c.section, c.label, c.raw_args)
        for c in (*calls_a, *calls_b)
    }
    return doc, members


class _QtTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._widgets: list = []

    def _track(self, *widgets):
        self._widgets.extend(widgets)
        return widgets[0] if len(widgets) == 1 else widgets

    def tearDown(self) -> None:
        for w in reversed(self._widgets):
            try:
                if hasattr(w, "_persist_timer"):
                    w._persist_timer.stop()
                w.close()
                w.deleteLater()
            except RuntimeError:
                pass
        self._widgets.clear()
        _APP.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _APP.processEvents()


class NestedStateBugfixTests(unittest.TestCase):
    def test_delete_unmounted_earlier_stage_shifts_later_child_parent_stage(self) -> None:
        """删除未挂子组的较前父档时，后方已挂子组的 parent_stage 必须同步减 1。"""
        state = AppState()
        a = _draw("TextureOverrideBody", "A (1)", "1, 0, 0")
        b = _draw("TextureOverrideBody", "B (2)", "2, 0, 0")
        root = Group("鞋", "VK_UP")
        root.slots = [
            StageSlot(
                var="$shoes",
                members=[a, b],
                stages=[[], [0], [1]],
                stage_names=["空档", "穿鞋", "裸足"],
            )
        ]
        child_on_1 = Group("腿部", "VK_DOWN")
        child_on_1.slots = [StageSlot(parent_slot=0, parent_stage=1, var="$leg1", members=[a], stages=[[0]])]
        child_on_2 = Group("配件", "VK_F1")
        child_on_2.slots = [StageSlot(parent_slot=0, parent_stage=2, var="$acc1", members=[b], stages=[[0]])]
        root.children = [child_on_1, child_on_2]
        state.set_groups([root])

        ok, _msg = state.delete_stage_with_rules(0)
        self.assertTrue(ok)
        self.assertEqual(child_on_1.slots[0].parent_stage, 0)
        self.assertEqual(child_on_2.slots[0].parent_stage, 1)
        self.assertEqual(root.slots[0].stage_names, ["穿鞋", "裸足"])

    def test_delete_mounted_stage_also_shifts_unrelated_later_children(self) -> None:
        """删除挂有子组 A 的档 0 时，仅挂在档 1 的子组 B 的 parent_stage 也必须同步减 1。"""
        state = AppState()
        a = _draw("TextureOverrideBody", "A (1)", "1, 0, 0")
        b = _draw("TextureOverrideBody", "B (2)", "2, 0, 0")
        root = Group("鞋", "VK_UP")
        root.slots = [StageSlot(var="$shoes", members=[a, b], stages=[[0], [1]])]
        child_a = Group("腿部", "VK_DOWN")
        child_a.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$leg1"),
            StageSlot(parent_slot=0, parent_stage=1, var="$leg2"),
        ]
        child_b = Group("独立配件", "VK_F1")
        child_b.slots = [StageSlot(parent_slot=0, parent_stage=1, var="$acc1")]
        root.children = [child_a, child_b]
        state.set_groups([root])

        ok, _msg = state.delete_stage_with_rules(0)
        self.assertTrue(ok)
        self.assertEqual(len(child_a.slots), 1)
        self.assertEqual(child_a.slots[0].parent_stage, 0)
        self.assertEqual(child_b.slots[0].parent_stage, 0)

    def test_rename_duplicate_and_move_stage_sync_names_and_children(self) -> None:
        state = AppState()
        a = _draw("TextureOverrideBody", "A (1)", "1, 0, 0")
        root = Group("鞋", "VK_UP")
        root.slots = [StageSlot(var="$shoes", members=[a], stages=[[0], []])]
        child = Group("配件", "VK_DOWN")
        child.slots = [StageSlot(parent_slot=0, parent_stage=1, var="$acc")]
        root.children = [child]
        state.set_groups([root])

        state.rename_stage(0, "穿鞋")
        state.rename_stage(1, "裸足")
        self.assertEqual(root.slots[0].stage_short_name(0), "穿鞋")
        self.assertEqual(state.stage_display_label(root.slots[0], 0), "0 · 穿鞋")

        new_idx = state.duplicate_stage(0)
        self.assertEqual(new_idx, 1)
        self.assertEqual(root.slots[0].stages, [[0], [0], []])
        self.assertEqual(child.slots[0].parent_stage, 2)

        state.move_stage_in_current_slot(0, 1)
        self.assertEqual(root.slots[0].stage_short_name(1), "穿鞋")

    def test_remove_slot_with_rules_and_grandchild_protection(self) -> None:
        state = AppState()
        a = _draw("TextureOverrideBody", "A (1)", "1, 0, 0")
        root = Group("根", "VK_UP")
        root.slots = [StageSlot(var="$r", members=[a], stages=[[0], [0]])]
        mid = Group("中", "VK_DOWN")
        mid.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$m1", members=[a], stages=[[0]]),
            StageSlot(parent_slot=0, parent_stage=1, var="$m2", members=[a], stages=[[0]]),
        ]
        leaf = Group("叶", "VK_F1")
        leaf.slots = [StageSlot(parent_slot=1, parent_stage=0, var="$l1", members=[a], stages=[[0]])]
        mid.children = [leaf]
        root.children = [mid]
        state.set_groups([root])
        state.set_current_group_ref(mid, 1)

        # slot 1 挂有孙子组唯一分表 → 阻止移除
        ok, msg = state.remove_slot_with_rules(1)
        self.assertFalse(ok)
        self.assertIn("叶", msg)

        # 移除 slot 0 → 成功，且孙子组 parent_slot 从 1 平移到 0
        ok, _msg = state.remove_slot_with_rules(0)
        self.assertTrue(ok)
        self.assertEqual(len(mid.slots), 1)
        self.assertEqual(leaf.slots[0].parent_slot, 0)

        # 移除最后一个分表 → 阻止
        ok, _msg = state.remove_slot_with_rules(0)
        self.assertFalse(ok)

    def test_available_mount_targets_spans_parent_slots_and_skips_fully_taken(self) -> None:
        state = AppState()
        a = _draw("TextureOverrideBody", "A (1)", "1, 0, 0")
        b = _draw("TextureOverrideBody", "B (2)", "2, 0, 0")
        root = Group("根", "VK_UP")
        root.slots = [StageSlot(var="$r", members=[a, b], stages=[[0, 1], [0, 1]])]
        mid = Group("中", "VK_DOWN")
        mid.slots = [
            StageSlot(parent_slot=0, parent_stage=0, var="$m1", members=[a, b], stages=[[0], [1]]),
            StageSlot(parent_slot=0, parent_stage=1, var="$m2", members=[a, b], stages=[[0, 1]]),
        ]
        leaf = Group("叶", "VK_F1")
        leaf.slots = [StageSlot(parent_slot=0, parent_stage=0, var="$l1", members=[a], stages=[[0]])]
        # 兄弟把 mid slot 0 stage 1 的唯一成员 b 占走
        sib = Group("兄弟", "VK_F2")
        sib.slots = [StageSlot(parent_slot=0, parent_stage=1, var="$s1", members=[b], stages=[[0]])]
        mid.children = [leaf, sib]
        root.children = [mid]
        state.set_groups([root])

        targets = state.available_mount_targets_for_child(leaf)
        # mid slot 0 stage 0 已挂 leaf；mid slot 0 stage 1 的 b 已被 sib 占满；
        # mid slot 1 stage 0 的 a 未被跨链占用（在 mid 链内？等等 a 在 leaf 被占用、leaf 与 mid 同链，但 b 在 sib 被占）→ 仅 a 可用！
        self.assertEqual(len(targets), 1)
        self.assertEqual((targets[0][0], targets[0][1]), (1, 0))

    def test_var_and_key_validation(self) -> None:
        doc, _m = _make_demo_doc()
        state = AppState()
        state.set_document(doc)
        g1 = Group("鞋", "VK_UP", slots=[StageSlot(var="$shoes", stages=[[]])])
        g2 = Group("帽", "VK_UP", slots=[StageSlot(var="$hat", stages=[[]])])
        state.set_groups([g1, g2])

        self.assertIsNotNone(state.validate_slot_var(g1, 0, "123bad"))
        self.assertIsNotNone(state.validate_slot_var(g1, 0, "中文"))
        self.assertIsNotNone(state.validate_slot_var(g1, 0, "$active"))
        self.assertIsNotNone(state.validate_slot_var(g1, 0, "$ext_var"))
        self.assertIsNotNone(state.validate_slot_var(g1, 0, "$hat"))
        self.assertIsNone(state.validate_slot_var(g1, 0, "$shoes"))
        # 两个平级根组同键应报提醒
        self.assertIsNotNone(state.key_conflict_warning(g1))


class EditorUxQtTests(_QtTestBase):
    def test_stage_picker_dialogs_map_non_contiguous_indices(self) -> None:
        """修复 _ChildStageDialog / _MountStageDialog 非连续档位号索引错位 Bug。"""
        from PySide6.QtWidgets import QWidget

        host = self._track(QWidget())
        host.resize(640, 480)
        dlg1 = self._track(_ChildStageDialog([1, 3], "鞋", host))
        self.assertEqual(dlg1.selected_stage(), 1)
        dlg1.combo.setCurrentIndex(1)
        self.assertEqual(dlg1.selected_stage(), 3)
        dlg1.combo.setCurrentIndex(0)
        self.assertEqual(dlg1.selected_stage(), 1)

        dlg2 = self._track(_MountStageDialog([2, 4], "鞋", host))
        self.assertEqual(dlg2.selected_stage(), 2)
        dlg2.combo.setCurrentIndex(1)
        self.assertEqual(dlg2.selected_stage(), 4)

        dlg3 = self._track(
            _MountTargetDialog([(0, 2, 2, 3), (1, 0, 1, 2)], ["A", "B"], "父组", host)
        )
        self.assertEqual(dlg3.selected_target(), (0, 2))
        dlg3.combo.setCurrentIndex(1)
        self.assertEqual(dlg3.selected_target(), (1, 0))

    def test_option_a_full_nested_ux_across_panels(self) -> None:
        doc, m = _make_demo_doc()
        state = AppState()
        state.set_document(doc)

        fixed = FixedGroup(members=[m["头部基础"]])
        skip = SimpleSkipMember("TextureOverrideWeaponIB", "a1b2c3d4")
        leg = Group(
            "腿部",
            "VK_DOWN",
            slots=[
                StageSlot(
                    parent_slot=0,
                    parent_stage=0,
                    var="$leg1",
                    members=[m["穿鞋身体-白丝"], m["穿鞋身体-裸腿"]],
                    stages=[[0], [1]],
                    stage_names=["白丝", "裸腿"],
                ),
                StageSlot(
                    parent_slot=0,
                    parent_stage=1,
                    var="$leg2",
                    members=[m["裸足身体-白丝"]],
                    stages=[[0], []],
                    stage_names=["白丝", "隐藏"],
                ),
            ],
        )
        anklet = Group(
            "脚环",
            "VK_F1",
            slots=[
                StageSlot(
                    parent_slot=0,
                    parent_stage=0,
                    var="$anklet",
                    members=[m["脚环配件A"]],
                    stages=[[0], []],
                )
            ],
        )
        shoes = Group(
            "鞋",
            "VK_UP",
            slots=[
                StageSlot(
                    var="$shoes",
                    members=[
                        m["穿鞋身体"],
                        m["穿鞋身体-白丝"],
                        m["穿鞋身体-裸腿"],
                        m["裸足身体"],
                        m["裸足身体-白丝"],
                        m["脚环配件A"],
                    ],
                    stages=[[0, 1, 2, 5], [3, 4]],
                    stage_names=["穿鞋", "裸足"],
                )
            ],
            children=[leg, anklet],
        )
        state.restore_project_configuration([shoes], fixed, [skip])

        pool, glist, meta, matrix, preview = self._track(
            PartsPool(state),
            GroupList(state),
            GroupMetaBar(state),
            StageMatrix(state),
            PreviewPanel(state),
        )
        for w in (pool, glist, meta, matrix, preview):
            w.show()
        _APP.processEvents()

        # 1. 父组视角：branch_card 隐藏、children_banner 可见、meta 显示变量且无“挂载点”词
        self.assertTrue(matrix.branch_card.isHidden())
        self.assertFalse(matrix.children_banner.isHidden())
        self.assertFalse(meta.edit_var.isHidden())
        self.assertNotIn("挂载点", meta.slot_hint.text())
        self.assertIn("0 · 穿鞋", matrix.table.horizontalHeaderItem(0).text())
        self.assertIn("↳2", matrix.table.horizontalHeaderItem(0).text())

        # 父组表格单元格区分「常驻」与「→腿部」
        cell_base = matrix.table.cellWidget(1, 0)
        cell_leg = matrix.table.cellWidget(2, 0)
        base_texts = [lbl.text() for lbl in cell_base.findChildren(QLabel)]
        leg_texts = [lbl.text() for lbl in cell_leg.findChildren(QLabel)]
        self.assertIn("常驻", base_texts)
        self.assertIn("→腿部", leg_texts)

        # GroupList 展开多分表叶子：内置常显 + 鞋 + 腿部 + 2分表 + 脚环 = 6 行
        self.assertEqual(glist.list.count(), 6)
        # 点击「腿部」第 2 分表叶子（行 4）直接切到 (leg, slot 1)
        glist.list.setCurrentRow(4)
        _APP.processEvents()
        self.assertIs(state.current_group(), leg)
        self.assertEqual(state.current_slot_index(), 1)
        self.assertIn("(空)", matrix.table.horizontalHeaderItem(1).text())

        # 切到 (leg, slot 0)：校验子组 Branch Strip、内嵌锁定自动常驻行与位置接续、同级条、部位池 4 态与横幅、生效组合预览
        state.set_current_group_ref(leg, 0)
        _APP.processEvents()
        self.assertFalse(matrix.branch_card.isHidden())
        # 重复点击已激活的「适用分表」按钮不能取消高亮（多槽与单槽子组均保持选中态）
        slot_btns = matrix._slot_buttons()
        self.assertEqual(len(slot_btns), 2)
        self.assertTrue(slot_btns[0].isChecked())
        slot_btns[0].click()
        _APP.processEvents()
        self.assertTrue(matrix._slot_buttons()[0].isChecked())
        self.assertEqual(state.current_slot_index(), 0)
        # 仅含 1 个分表的子组（脚环）重复点击其唯一分表按钮也必须保持高亮
        state.set_current_group_ref(anklet, 0)
        _APP.processEvents()
        anklet_btns = matrix._slot_buttons()
        self.assertEqual(len(anklet_btns), 1)
        self.assertTrue(anklet_btns[0].isChecked())
        anklet_btns[0].click()
        _APP.processEvents()
        self.assertTrue(matrix._slot_buttons()[0].isChecked())
        state.set_current_group_ref(leg, 0)
        _APP.processEvents()
        self.assertTrue(meta.edit_var.isHidden())
        self.assertIn("$active == 1 && $shoes == 0", matrix.lbl_condition.text())
        self.assertFalse(matrix.btn_remove_mount.isHidden())
        self.assertFalse(hasattr(matrix, "passthrough_banner"))
        # 位置连续性：Row 0=BodyA, Row 1=穿鞋身体 [自动常驻]（与父表 Row 1 相同）, Row 2=白丝, Row 3=裸腿
        self.assertEqual(matrix.table.rowCount(), 4)
        self.assertEqual(matrix.table.verticalHeaderItem(0).text(), "BodyA")
        self.assertTrue(matrix.is_passthrough_row(1))
        self.assertEqual(matrix._row_to_member[1], -1)
        self.assertIn("穿鞋身体 (12000)", matrix.table.verticalHeaderItem(1).text())
        self.assertIn("自动常驻", matrix.table.verticalHeaderItem(1).text())
        self.assertFalse(matrix.is_passthrough_row(2))
        self.assertIn("穿鞋身体-白丝", matrix.table.verticalHeaderItem(2).text())
        self.assertIn("穿鞋身体-裸腿", matrix.table.verticalHeaderItem(3).text())
        # 自动常驻不写入子组 slot.members，且每档位单元格均为禁用已勾选 CheckBox + 常驻徽章
        self.assertEqual(len(leg.slots[0].members), 2)
        for col in range(len(leg.slots[0].stages)):
            cw = matrix.table.cellWidget(1, col)
            self.assertIsNotNone(cw)
            cbs = cw.findChildren(CheckBox)
            self.assertEqual(len(cbs), 1)
            self.assertTrue(cbs[0].isChecked())
            self.assertFalse(cbs[0].isEnabled())
            self.assertIn("常驻", [lbl.text() for lbl in cw.findChildren(QLabel)])
        # 误点或拖拽锁定常驻行必须被安全忽略，不改动 slot.members
        matrix._on_cell_clicked(1, 0)
        self.assertEqual(matrix._current_member, -1)
        matrix._on_row_moved(1, 1, 2)
        self.assertEqual([mem.label for mem in leg.slots[0].members], [
            "穿鞋身体-白丝 (4200)",
            "穿鞋身体-裸腿 (4100)",
        ])
        self.assertFalse(matrix.sibling_banner.isHidden())
        self.assertFalse(pool.child_filter_banner.isHidden())
        self.assertIn("3/6", pool._section_headers["TextureOverrideBodyA"].text())
        # 简单跳过 IB 不在父档 0 中 → 子组视角同步隐藏
        self.assertTrue(pool.simple_skip_header.isHidden())
        # 4 态文字核对：穿鞋身体为 [父档常驻]，白丝为 ✓ ... [本表]，脚环A 为 ✓ ... [→脚环]
        list_a = pool._section_lists["TextureOverrideBodyA"]
        list_b = pool._section_lists["TextureOverrideBodyB"]
        self.assertIn("父档常驻", list_a.item(1).text())
        self.assertTrue(list_a.item(2).text().startswith("✓ "))
        self.assertTrue(list_b.item(0).text().startswith("✓ "))
        self.assertIn("[→脚环]", list_b.item(0).text())
        # 生效组合预览同时包含常驻「穿鞋身体」与「白丝」
        self.assertIn("穿鞋身体", preview.edit.toPlainText())
        self.assertIn("白丝", preview.edit.toPlainText())

        # 切回根组，测试搜索、常显筛选与双击加入
        state.set_current_group_ref(shoes, 0)
        _APP.processEvents()
        self.assertIn("常显", list_a.item(0).text())
        pool.btn_filter_fixed.click()
        _APP.processEvents()
        self.assertTrue(pool.btn_filter_fixed.isChecked())
        # 再次点击已激活的筛选胶囊不能取消高亮
        pool.btn_filter_fixed.click()
        _APP.processEvents()
        self.assertTrue(pool.btn_filter_fixed.isChecked())
        self.assertFalse(list_a.isRowHidden(0))
        self.assertTrue(list_a.isRowHidden(1))
        pool.btn_filter_all.click()
        _APP.processEvents()
        pool.btn_filter_all.click()
        _APP.processEvents()
        self.assertTrue(pool.btn_filter_all.isChecked())
        pool.search_edit.setText("脚环配件B")
        _APP.processEvents()
        self.assertTrue(pool._section_headers["TextureOverrideBodyA"].isHidden())
        self.assertFalse(pool._section_headers["TextureOverrideBodyB"].isHidden())
        # 双击脚环配件B 直接加入当前组
        pool._on_part_double_clicked(list_b.item(1))
        _APP.processEvents()
        self.assertTrue(any(mem.label == "脚环配件B (720)" for mem in shoes.slots[0].members))

    def test_del_last_stage_button_warns_when_blocked(self) -> None:
        state = AppState()
        a = _draw("TextureOverrideBody", "A (1)", "1, 0, 0")
        root = Group("鞋", "VK_UP", slots=[StageSlot(var="$s", members=[a], stages=[[0]])])
        child = Group("腿", "VK_DOWN", slots=[StageSlot(parent_slot=0, parent_stage=0, var="$l")])
        root.children = [child]
        state.set_groups([root])
        matrix = self._track(StageMatrix(state))
        matrix.show()
        _APP.processEvents()

        with (
            patch("app.ui.stage_matrix.MessageBox.exec", return_value=1),
            patch("app.ui.info_bar.InfoBar.warning") as warn,
        ):
            matrix.btn_del_stage.click()
        warn.assert_called_once()
        self.assertEqual(len(root.slots[0].stages), 1)

    def test_editor_page_welcome_dirty_i18n_and_key_capture(self) -> None:
        state = AppState()
        page = self._track(EditorPage(state))
        page.show()
        _APP.processEvents()

        # 未加载文档：显示欢迎页，禁用资源管理与保存
        self.assertEqual(page.content_stack.currentIndex(), 0)
        self.assertFalse(page.btn_resources.isEnabled())
        self.assertFalse(page.btn_save.isEnabled())

        with tempfile.TemporaryDirectory() as td:
            ini_path = Path(td) / "demo.ini"
            ini_path.write_text(
                "[TextureOverrideBody]\nhash = abcdef12\nmatch_first_index = 0\n"
                "; Body (10)\ndrawindexed = 1, 0, 0\n",
                encoding="utf-8",
            )
            with (
                patch("app.core.project._PROJECT_ROOT_DEFAULT", Path(td) / "proj"),
                patch.object(page, "_persist_project"),
            ):
                page.open_ini_path(ini_path)
            _APP.processEvents()

            self.assertEqual(page.content_stack.currentIndex(), 1)
            self.assertTrue(page.btn_resources.isEnabled())
            self.assertTrue(page.btn_save.isEnabled())
            self.assertFalse(state.unsaved_ini_changes)
            self.assertEqual(page.btn_save.text(), "保存")

            # 编辑后变 dirty
            page.group_list._on_new()
            _APP.processEvents()
            self.assertTrue(state.unsaved_ini_changes)
            self.assertIn("●", page.btn_save.text())

        # 按键捕获转换
        ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F5, Qt.KeyboardModifier.AltModifier)
        self.assertEqual(qt_key_event_to_3dm(ev), "alt VK_F5")
        ev2 = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier)
        self.assertEqual(qt_key_event_to_3dm(ev2), "VK_RIGHT")

        # 确认 retranslate_ui 覆盖 btn_resources
        page.retranslate_ui()
        self.assertTrue(bool(page.btn_resources.text()))

    def test_editor_save_preserves_gbk_crlf_utf8_lf_and_bom(self) -> None:
        """EditorPage._on_save 必须保留 GBK/UTF-8-SIG/UTF-8 编码与 CRLF/LF 行尾且不产生 \\r\\r\\n。"""
        from types import SimpleNamespace

        cases = [
            ("gbk", "\r\n", True),
            ("utf-8", "\n", False),
            ("utf-8-sig", "\r\n", False),
        ]
        for enc, eol, expect_gbk_bytes in cases:
            with self.subTest(encoding=enc, eol=repr(eol)), tempfile.TemporaryDirectory() as td:
                ini_path = Path(td) / "mod.ini"
                content = eol.join([
                    "[TextureOverrideDemoBlend]",
                    "hash = 65df9e7c",
                    "handling = skip",
                    "",
                    "[TextureOverrideDemoBodyA]",
                    "hash = 847d5c37",
                    "match_first_index = 0",
                    "; 外套 (5400)",
                    "drawindexed = 16200, 0, 0",
                    "",
                ])
                ini_path.write_bytes(content.encode(enc))

                state = AppState()
                page = self._track(EditorPage(state))
                page.show()
                with (
                    patch("app.core.project._PROJECT_ROOT_DEFAULT", Path(td) / "proj"),
                    patch.object(page, "_persist_project"),
                ):
                    page.open_ini_path(ini_path)
                    _APP.processEvents()
                    page.group_list._on_new()
                    coat = _draw("TextureOverrideDemoBodyA", "外套 (5400)", "16200, 0, 0")
                    self.assertTrue(state.add_member_to_current_group(coat))
                    state.current_slot().stages = [[0], []]
                    state.notify_group_mutated()

                    rollback = SimpleNamespace(ini_path=Path(td) / "rb.ini.bak")
                    with (
                        patch("app.ui.editor_page.create_rollback_point", return_value=rollback),
                        patch("app.ui.editor_page.InfoBar.success"),
                        patch("app.ui.editor_page.InfoBar.warning"),
                        patch("app.ui.editor_page.InfoBar.error") as err,
                    ):
                        page._on_save()
                    err.assert_not_called()

                raw = ini_path.read_bytes()
                self.assertNotIn(b"\r\r\n", raw)
                if eol == "\r\n":
                    self.assertIn(b"\r\n", raw)
                else:
                    self.assertNotIn(b"\r", raw)
                    self.assertIn(b"\n", raw)
                if enc == "utf-8-sig":
                    self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
                if expect_gbk_bytes:
                    with self.assertRaises(UnicodeDecodeError):
                        raw.decode("utf-8")
                    self.assertIn("外套 (5400)", raw.decode("gbk"))
                reparsed = parse_ini(ini_path)
                self.assertEqual(reparsed.encoding, enc)
                self.assertEqual(reparsed.line_ending, eol)

        # GBK 文件中遇到 GBK 无法编码的字符（如 emoji）时安全回退到 UTF-8
        with tempfile.TemporaryDirectory() as td:
            ini_path = Path(td) / "fallback.ini"
            content = "\r\n".join([
                "[TextureOverrideDemoBodyA]",
                "hash = 847d5c37",
                "match_first_index = 0",
                "; 外套 (5400)",
                "drawindexed = 16200, 0, 0",
                "",
            ])
            ini_path.write_bytes(content.encode("gbk"))
            state = AppState()
            page = self._track(EditorPage(state))
            with (
                patch("app.core.project._PROJECT_ROOT_DEFAULT", Path(td) / "proj"),
                patch.object(page, "_persist_project"),
            ):
                page.open_ini_path(ini_path)
                page.group_list._on_new()
                state.current_group().name = "外套😀"
                coat = _draw("TextureOverrideDemoBodyA", "外套 (5400)", "16200, 0, 0")
                state.add_member_to_current_group(coat)
                rollback = SimpleNamespace(ini_path=Path(td) / "rb.ini.bak")
                with (
                    patch("app.ui.editor_page.create_rollback_point", return_value=rollback),
                    patch("app.ui.editor_page.InfoBar.success"),
                    patch("app.ui.editor_page.InfoBar.error") as err,
                ):
                    page._on_save()
                err.assert_not_called()
            raw = ini_path.read_bytes()
            self.assertNotIn(b"\r\r\n", raw)
            self.assertIn("外套😀", raw.decode("utf-8"))

    def test_child_passthrough_rows_position_continuity_promote_empty_and_simple_skip(self) -> None:
        """子组自动常驻行须在节内精确对齐父表位次、支持 SimpleSkip、支持原地纳入切换与空子表展示。"""
        doc, m = _make_demo_doc()
        skip = SimpleSkipMember(section="TextureOverrideWeaponIB", hash="11223344")
        state = AppState()
        state.set_document(doc)

        # 父表 BodyA 顺序：[穿鞋身体, 穿鞋身体-白丝, 穿鞋身体-裸腿]；BodyB：[脚环配件A]；SimpleSkip：[skip]
        # 子组接管第 0 项（穿鞋身体）和第 2 项（穿鞋身体-裸腿），把第 1 项（白丝）、BodyB 与 SimpleSkip 留作自动常驻
        child = Group(
            "子表",
            "VK_DOWN",
            slots=[
                StageSlot(
                    parent_slot=0,
                    parent_stage=0,
                    var="$sub",
                    members=[m["穿鞋身体"], m["穿鞋身体-裸腿"]],
                    stages=[[0], [1]],
                    stage_names=["形态A", "形态B"],
                )
            ],
        )
        parent = Group(
            "父表",
            "VK_UP",
            slots=[
                StageSlot(
                    var="$root",
                    members=[
                        m["穿鞋身体"],
                        m["穿鞋身体-白丝"],
                        m["穿鞋身体-裸腿"],
                        m["脚环配件A"],
                        skip,
                    ],
                    stages=[[0, 1, 2, 3, 4]],
                    stage_names=["全部"],
                )
            ],
            children=[child],
        )
        state.restore_project_configuration([parent], FixedGroup(), [skip])
        matrix = self._track(StageMatrix(state))
        matrix.show()
        _APP.processEvents()

        # 记录父表顺序
        parent_labels = [
            matrix.table.verticalHeaderItem(r).text()
            for r in range(matrix.table.rowCount())
        ]
        self.assertEqual(
            parent_labels,
            [
                "BodyA",
                "穿鞋身体 (12000)",
                "穿鞋身体-白丝 (4200)",
                "穿鞋身体-裸腿 (4100)",
                "BodyB",
                "脚环配件A (880)",
                "简单跳过 IB",
                "WeaponIB · 11223344",
            ],
        )

        # 切到子表：所有 8 行的位次与父表一一对应，其中行 2、5、7 为灰色锁定自动常驻行
        state.set_current_group_ref(child, 0)
        _APP.processEvents()
        self.assertEqual(matrix.table.rowCount(), 8)
        self.assertEqual(matrix.table.verticalHeaderItem(0).text(), "BodyA")
        self.assertFalse(matrix.is_passthrough_row(1))
        self.assertEqual(matrix.table.verticalHeaderItem(1).text(), "穿鞋身体 (12000)")
        self.assertTrue(matrix.is_passthrough_row(2))
        self.assertIn("穿鞋身体-白丝 (4200)", matrix.table.verticalHeaderItem(2).text())
        self.assertIn("自动常驻", matrix.table.verticalHeaderItem(2).text())
        self.assertFalse(matrix.is_passthrough_row(3))
        self.assertEqual(matrix.table.verticalHeaderItem(3).text(), "穿鞋身体-裸腿 (4100)")
        self.assertEqual(matrix.table.verticalHeaderItem(4).text(), "BodyB")
        self.assertTrue(matrix.is_passthrough_row(5))
        self.assertIn("脚环配件A (880)", matrix.table.verticalHeaderItem(5).text())
        self.assertEqual(matrix.table.verticalHeaderItem(6).text(), "简单跳过 IB")
        self.assertTrue(matrix.is_passthrough_row(7))
        self.assertIn("WeaponIB · 11223344", matrix.table.verticalHeaderItem(7).text())

        # 手动交换子表内两个可编辑成员，中间的自动常驻行仍钉死在第 2 行
        matrix._move_member(child.slots[0], 1, -1)
        _APP.processEvents()
        self.assertEqual(matrix.table.verticalHeaderItem(1).text(), "穿鞋身体-裸腿 (4100)")
        self.assertTrue(matrix.is_passthrough_row(2))
        self.assertIn("穿鞋身体-白丝 (4200)", matrix.table.verticalHeaderItem(2).text())
        self.assertEqual(matrix.table.verticalHeaderItem(3).text(), "穿鞋身体 (12000)")

        # 右键「纳入本表切换」把白丝原地转为可编辑行（即便未勾选任何档位也不重复出现）
        pt_member = matrix.row_member(2)
        self.assertIsNotNone(pt_member)
        self.assertTrue(matrix._promote_passthrough_member(pt_member))
        _APP.processEvents()
        self.assertEqual(len(child.slots[0].members), 3)
        self.assertEqual(matrix.table.rowCount(), 8)
        self.assertFalse(matrix.is_passthrough_row(2))
        self.assertEqual(matrix.table.verticalHeaderItem(2).text(), "穿鞋身体-白丝 (4200)")
        white_rows = [
            r
            for r in range(matrix.table.rowCount())
            if "穿鞋身体-白丝" in matrix.table.verticalHeaderItem(r).text()
        ]
        self.assertEqual(len(white_rows), 1)

        # 新建尚无任何成员的空子表：表格仍展示全部父档自动常驻锁定行 + 顶部 1 行指引
        empty_child = Group(
            "新建空子组",
            "VK_F2",
            slots=[StageSlot(parent_slot=0, parent_stage=0, var="$empty_sub", members=[], stages=[[], []])],
        )
        parent.children = [empty_child]
        state.restore_project_configuration([parent], FixedGroup(), [skip])
        state.set_current_group_ref(empty_child, 0)
        _APP.processEvents()
        self.assertFalse(matrix.hint.isHidden())
        self.assertIn("自动常驻", matrix.hint.text())
        self.assertEqual(matrix.table.rowCount(), 8)
        self.assertEqual(len(empty_child.slots[0].members), 0)
        for r in (1, 2, 3, 5, 7):
            self.assertTrue(matrix.is_passthrough_row(r))
            cw = matrix.table.cellWidget(r, 0)
            self.assertIsNotNone(cw)
            cbs = cw.findChildren(CheckBox)
            self.assertEqual(len(cbs), 1)
            self.assertTrue(cbs[0].isChecked())
            self.assertFalse(cbs[0].isEnabled())

    def test_preview_panel_popout_live_sync_dock_and_cleanup(self) -> None:
        """PreviewPanel 支持弹出到独立窗口、实时同步、释放矩阵高度、关闭自动收回与主窗关闭清理。"""
        with tempfile.TemporaryDirectory() as td:
            ini_path = Path(td) / "popout_demo.ini"
            ini_path.write_text(
                "[TextureOverrideDemoBodyA]\nhash = 847d5c37\nmatch_first_index = 0\n"
                "; 外套 (5400)\ndrawindexed = 16200, 0, 0\n",
                encoding="utf-8",
            )
            state = AppState()
            host = self._track(QWidget())
            host_layout = QVBoxLayout(host)
            page = EditorPage(state, host)
            host_layout.addWidget(page)
            host.resize(1200, 780)
            host.show()
            _APP.processEvents()

            with (
                patch("app.core.project._PROJECT_ROOT_DEFAULT", Path(td) / "proj"),
                patch.object(page, "_persist_project"),
            ):
                page.open_ini_path(ini_path)
            _APP.processEvents()

            page.group_list._on_new()
            coat = _draw("TextureOverrideDemoBodyA", "外套 (5400)", "16200, 0, 0")
            state.add_member_to_current_group(coat)
            state.current_slot().stages = [[0], []]
            state.notify_group_mutated()
            _APP.processEvents()

            # 初始为内嵌态
            self.assertFalse(page.is_preview_popped_out())
            self.assertFalse(page.preview.is_popped_out())
            self.assertTrue(page.preview_docked_bar.isHidden())
            self.assertIs(page.preview.parent(), page.preview_slot)

            # 点击弹出按钮 -> 弹出独立窗口并释放主界面矩阵高度
            page.preview.btn_popout.click()
            _APP.processEvents()
            self.assertTrue(page.is_preview_popped_out())
            self.assertTrue(page.preview.is_popped_out())
            self.assertIsNotNone(page._preview_window)
            self.assertTrue(page._preview_window.isVisible())
            self.assertIs(page.preview.window(), page._preview_window)
            self.assertFalse(page.preview_docked_bar.isHidden())
            self.assertIn("popout_demo.ini", page._preview_window.windowTitle())
            sizes = page.right_splitter.sizes()
            self.assertGreater(sizes[0], sizes[1] * 4)

            # 弹出状态下编辑数据 -> 独立窗口内预览与标题实时更新
            state.current_group().name = "外套重命名"
            state.add_stage_to_current_slot()
            state.notify_group_mutated()
            _APP.processEvents()
            self.assertIn("外套重命名", page._preview_window.windowTitle())
            self.assertIn("档 2", page.preview.edit.toPlainText())

            # 直接关闭独立窗口 -> 自动收回主界面，绝不销毁 PreviewPanel
            pop_win = page._preview_window
            pop_win.close()
            _APP.processEvents()
            self.assertFalse(page.is_preview_popped_out())
            self.assertFalse(page.preview.is_popped_out())
            self.assertIs(page.preview.parent(), page.preview_slot)
            self.assertTrue(page.preview_docked_bar.isHidden())
            self.assertFalse(page.preview.isHidden())
            # 收回后仍实时响应变更
            state.current_group().name = "收回后分组"
            state.notify_group_mutated()
            _APP.processEvents()
            self.assertIn("收回后分组", page.preview.edit.toPlainText())

            # 再次弹出后关闭主宿主窗口 -> 独立预览窗口干净关闭与回收、无孤儿残留
            page.popout_preview()
            _APP.processEvents()
            self.assertTrue(page.is_preview_popped_out())
            host.close()
            _APP.processEvents()
            self.assertFalse(page.is_preview_popped_out())
            self.assertIsNone(page._preview_window)
            self.assertFalse(
                any(
                    w.__class__.__name__ == "_PreviewPopoutWindow" and w.isVisible()
                    for w in _APP.topLevelWidgets()
                )
            )

    def test_three_column_splitter_stays_pixel_stable_across_all_group_switches(self) -> None:
        """在根组、多分表多并列子组、空父档警示、3 级孙子组与换色组间反复切换，三栏分界线必须 0px 漂移。"""
        from app.models.texture import ColorGroup

        calls = [
            DrawCall("TextureOverrideBodyA", i, f"超长测试部位名称_{i} (1200)", f"{1200 + i}, 0, 0", i, False)
            for i in range(10)
        ]
        doc = IniDocument(
            path=Path("splitter_stability.ini"),
            encoding="utf-8",
            line_ending="\n",
            raw_lines=[],
            sections={"TextureOverrideBodyA": calls},
            source_section_names=("TextureOverrideBodyA",),
        )
        ms = [_draw("TextureOverrideBodyA", c.label, c.raw_args) for c in calls]

        grandchild = Group(
            "三级孙子超长分组名称",
            "VK_F3",
            slots=[
                StageSlot(
                    parent_slot=0,
                    parent_stage=0,
                    var="$grandchild_long_var",
                    members=[ms[0]],
                    stages=[[0]],
                    stage_names=["三级超长孙档名称"],
                )
            ],
        )
        empty_child = Group(
            "空父档子组",
            "VK_F8",
            slots=[
                StageSlot(
                    parent_slot=0,
                    parent_stage=4,
                    var="$empty_child_var",
                    members=[],
                    stages=[[]],
                )
            ],
        )
        child = Group(
            "四分表多并列子切换组",
            "VK_DOWN",
            slots=[
                StageSlot(
                    parent_slot=0,
                    parent_stage=i,
                    var=f"$leg_branch_{i}",
                    members=[ms[i]],
                    stages=[[0]],
                    stage_names=[f"超长腿部变体名称_{i}"],
                )
                for i in range(4)
            ],
            children=[grandchild],
        )
        siblings = [
            Group(
                f"并列子切换组_{k}",
                f"VK_F{k + 4}",
                slots=[
                    StageSlot(
                        parent_slot=0,
                        parent_stage=0,
                        var=f"$sibling_var_{k}",
                        members=[ms[4 + k]],
                        stages=[[0]],
                    )
                ],
            )
            for k in range(3)
        ]
        root = Group(
            "根部鞋履超长分组名",
            "VK_UP",
            slots=[
                StageSlot(
                    var="$shoes_root",
                    members=ms,
                    stages=[[0, 1, 2, 3, 4, 5, 6], [1], [2], [3], []],
                    stage_names=[
                        "穿鞋高跟超长名称A",
                        "裸足光腿超长名称B",
                        "泳装夏日超长名称C",
                        "礼服晚宴超长名称D",
                        "空档位E",
                    ],
                )
            ],
            children=[child, *siblings, empty_child],
        )
        color = ColorGroup("独立换色超长分组", "VK_F9", "$color_long_var")

        state = AppState()
        page = self._track(EditorPage(state))
        page.resize(1280, 800)
        page.show()
        state.set_document(doc)
        state.set_groups([root])
        state.add_color_group(color)
        page.content_stack.setCurrentIndex(1)
        state.set_current_group_ref(root, 0)
        _APP.processEvents()

        def assert_zero_drift(win_w: int, win_h: int, target_sizes: list[int]) -> None:
            page.resize(win_w, win_h)
            _APP.processEvents()
            page.splitter.setSizes(target_sizes)
            _APP.processEvents()
            before = list(page.splitter.sizes())
            self.assertEqual(page.width(), win_w)

            sequence = [
                ("root", root, 0),
                ("child_slot_0_4slots_3sibs", child, 0),
                ("child_slot_3", child, 3),
                ("empty_parent_child", empty_child, 0),
                ("grandchild_3level", grandchild, 0),
                ("color_group", color, 0),
                ("back_to_root", root, 0),
            ]
            for label, grp, s_idx in sequence:
                if isinstance(grp, ColorGroup):
                    state.set_current_group_ref(grp)
                else:
                    state.set_current_group_ref(grp, s_idx)
                _APP.processEvents()
                after = list(page.splitter.sizes())
                self.assertEqual(
                    after,
                    before,
                    f"Splitter drifted at {win_w}x{win_h} on {label}: {before} -> {after}",
                )
                self.assertEqual(page.width(), win_w)
                self.assertLessEqual(page.parts_pool.minimumSizeHint().width(), 240)
                self.assertLessEqual(page.texture_pool.minimumSizeHint().width(), 240)
                self.assertLessEqual(page.group_list.minimumSizeHint().width(), 220)
                self.assertLessEqual(page.group_meta_bar.minimumSizeHint().width(), 420)
                self.assertLessEqual(page.stage_matrix.minimumSizeHint().width(), 420)
                self.assertLessEqual(page.color_matrix.minimumSizeHint().width(), 420)

        assert_zero_drift(1280, 800, [280, 250, 730])
        assert_zero_drift(1024, 720, [250, 225, 510])


if __name__ == "__main__":
    unittest.main()
