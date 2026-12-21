"""基于 D:\\Game\\3DmMod 真实模组的端到端测试（严格只读：所有夹具均复制到临时目录）。"""
from __future__ import annotations

import re
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication
from qfluentwidgets import PushButton

from app.core import config as app_config
from app.core import mod_merger, project, rollback
from app.core.game_template import GameKind, detect_game
from app.core.ini_parser import parse_ini
from app.core.ini_writer import render_full_ini
from app.core.mod_merger import (
    inspect_merge_directory,
    load_merge_manifest_v2,
)
from app.core.preview import render_effective_summary
from app.core.rollback import list_rollback_points, restore_rollback_point
from app.core.texture_preview import decode_texture
from app.core.textures import activation_condition
from app.models import (
    DrawIndexedMember,
    Group,
    SimpleSkipMember,
    StageSlot,
)
from app.models.texture import ColorGroup
from app.ui.editor_page import EditorPage
from app.ui.merge_page import MergePage
from app.ui.state import AppState

MODS_ROOT = Path(r"D:\Game\3DmMod")

# 真实模组路径（只读引用，绝不原地写入）
NAIFUER_INI = MODS_ROOT / r"GIMI\Mods\Character\Nefer\Nude2\Naifuer.ini"
VODYANITSA_INI = MODS_ROOT / r"GIMI\Mods\Character\Vodyanitsa\Vodyanitsa.ini"
CHASCA_DIR = MODS_ROOT / r"GIMI\Mods\Character\Chasca\# Elysia"
CASTORICE_INI = MODS_ROOT / r"SRMI\Mods\角色\遐蝶\泳装\Castorice.ini"
ELLEN_NUDE_INI = MODS_ROOT / r"ZZMI\Mods\E艾莲\EllenNude\Ellen.ini"
AEON_AHA_INI = MODS_ROOT / r"SRMI\Mods\角色\星神☆阿哈\Aeon☆Aha.ini"
YELAN_QIPAO_DIR = MODS_ROOT / r"GIMI\Mods\Character\Yelan\Origin\YelanQipao"
LUCY_PACK_DIR = MODS_ROOT / r"ZZMI\Mods\L露西\原皮"
CORIN_PACK_DIR = MODS_ROOT / r"ZZMI\Mods\C可琳"
LUMINE_PACK_DIR = MODS_ROOT / r"GIMI\Mods\Character\Lumine\Lumine"
NAVIA_STEAMPUNK_DIR = MODS_ROOT / r"GIMI\Mods\Character\Navia\# NaviaSteampunk"
NAVIA_WEDDING_DIR = MODS_ROOT / r"GIMI\Mods\Character\Navia\# NaviaWedding"
ELLEN_JOE_BODY_INI = MODS_ROOT / r"ZZMI\Mods\E艾莲\# 拘束服\body\Ellen Joe-body.ini"
RAIDEN_INI = MODS_ROOT / r"GIMI\Mods\Character\Raiden\# RaidenGodSlayer\RaidenShogun.ini"
GBK_CONFIG_INI = MODS_ROOT / r"ZZMI\Mods\Miyabi\DISABLED_Ayaka\绫华_头发\Config.ini"
LF_MERGED_INI = MODS_ROOT / r"GIMI\Mods\Character\Nahida\NahidaUndressed\merged.ini"

_APP = QApplication.instance() or QApplication([])


def _flush_qt(rounds: int = 3) -> None:
    for _ in range(rounds):
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.processEvents()


def _wait_task(page: MergePage, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while page._thread is not None and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)
    page.wait_for_task()
    _flush_qt()


def _copy_pack_with_stub_assets(src_dir: Path, dst_dir: Path) -> None:
    """复制全部真实 .ini 文件，并对真实存在的非 .ini 资产创建轻量占位文件以精确复现磁盘存在性。"""
    dst_dir.mkdir(parents=True, exist_ok=True)
    for item in src_dir.rglob("*"):
        if not item.is_file():
            continue
        target = dst_dir / item.relative_to(src_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        if item.suffix.casefold() == ".ini":
            shutil.copy2(item, target)
        else:
            target.write_bytes(b"")


def _copy_ini_and_images(src_dir: Path, dst_dir: Path, ini_name: str) -> Path:
    """复制指定 INI 及其同目录（和常见子目录）图片文件，保持相对路径一致。"""
    dst_dir.mkdir(parents=True, exist_ok=True)
    src_ini = src_dir / ini_name
    dst_ini = dst_dir / ini_name
    shutil.copy2(src_ini, dst_ini)
    for ext in ("*.dds", "*.png", "*.jpg", "*.jpeg"):
        for img in src_dir.glob(ext):
            shutil.copy2(img, dst_dir / img.name)
    return dst_ini


@unittest.skipUnless(MODS_ROOT.exists(), r"D:\Game\3DmMod not available")
class RealModsE2ETests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_root = Path(self._tmp.name)
        self.data_root = self.tmp_root / "iswm_data"
        self.data_root.mkdir(parents=True, exist_ok=True)

        # 严格隔离所有落盘数据根，绝不污染工作区 projects/
        for patcher in (
            patch.object(project, "_PROJECT_ROOT_DEFAULT", self.data_root),
            patch.object(rollback, "_PROJECT_ROOT_DEFAULT", self.data_root),
            patch.object(mod_merger, "_MERGE_PROJECT_ROOT_DEFAULT", self.data_root),
            patch.object(app_config, "_CONFIG_ROOT_DEFAULT", self.data_root),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        self._widgets: list = []

    def tearDown(self) -> None:
        for w in reversed(self._widgets):
            try:
                if hasattr(w, "wait_for_task"):
                    w.wait_for_task()
                w.close()
                w.deleteLater()
            except RuntimeError:
                pass
        self._widgets.clear()
        _flush_qt()

    def _track(self, widget):
        self._widgets.append(widget)
        return widget

    # ------------------------------------------------------------------
    # E2E-1: 真实模组嵌套 2×2 & 3 级子组 + 简单跳过 + 常显 + 幂等回写 + 回滚
    # ------------------------------------------------------------------
    def test_e2e_1_nested_2x2_3level_simple_skip_fixed_and_rollback(self) -> None:
        if not NAIFUER_INI.exists() or not VODYANITSA_INI.exists():
            self.skipTest("Naifuer.ini or Vodyanitsa.ini missing")

        work_dir = self.tmp_root / "naifuer_mod"
        work_dir.mkdir()
        ini_copy = work_dir / NAIFUER_INI.name
        shutil.copy2(NAIFUER_INI, ini_copy)
        original_bytes = ini_copy.read_bytes()

        state = AppState()
        page = self._track(EditorPage(state))
        page.open_ini_path(str(ini_copy))
        _flush_qt()

        doc = state.document()
        assert doc is not None
        self.assertEqual(detect_game(doc.raw_lines), GameKind.GI)
        self.assertEqual(doc.warnings, [])
        self.assertFalse(doc.has_user_switch_block)
        self.assertEqual(len(doc.sections), 3)

        body_a = doc.sections["TextureOverrideNaifuerBodyA"]
        body_b = doc.sections["TextureOverrideNaifuerBodyB"]
        body_c = doc.sections["TextureOverrideNaifuerBodyC"]
        m_head = DrawIndexedMember(body_a[0].section, body_a[0].label, body_a[0].raw_args)
        m_sh_a = DrawIndexedMember(body_a[1].section, body_a[1].label, body_a[1].raw_args)
        m_thumb = DrawIndexedMember(body_a[2].section, body_a[2].label, body_a[2].raw_args)
        m_ring = DrawIndexedMember(body_a[3].section, body_a[3].label, body_a[3].raw_args)
        m_body_b = DrawIndexedMember(body_b[0].section, body_b[0].label, body_b[0].raw_args)
        m_fixed_c = DrawIndexedMember(body_c[0].section, body_c[0].label, body_c[0].raw_args)

        # 1. 常显成员 + 简单跳过 IB
        ok_fix = state.toggle_fixed_member(m_fixed_c)
        self.assertTrue(ok_fix)
        skip_ib = SimpleSkipMember("TextureOverrideNaifuerWeaponIB", "deadbeef")
        state.add_simple_skip(skip_ib)

        # 2. 根组（3 档，命名档位）+ 多分表子组「护具」+ 同级并列子组「手饰」
        root_slot = StageSlot(
            var="$body",
            members=[m_head, m_sh_a, m_thumb, m_ring, m_body_b, skip_ib],
            stages=[
                [0, 1, 2, 3, 5],  # 档 0（标准）：head 直出 + 护具/手饰接管 + skip 显示
                [0, 1, 4],        # 档 1（待删测试位）
                [4],              # 档 2（裸装）：护具 slot 1 挂在此档
            ],
            stage_names=["标准", "过渡", "裸装"],
        )
        guard_child = Group(
            name="护具",
            key="VK_UP",
            back="VK_DOWN",
            slots=[
                StageSlot(
                    parent_slot=0,
                    parent_stage=0,
                    var="$guard1",
                    members=[m_sh_a, m_thumb],
                    stages=[[0, 1], [0]],
                    stage_names=["全护具", "仅护肩"],
                ),
                StageSlot(
                    parent_slot=0,
                    parent_stage=2,
                    var="$guard2",
                    members=[m_body_b],
                    stages=[[0], []],
                    stage_names=["默认", "隐藏"],
                ),
            ],
        )
        ring_sibling = Group(
            name="手饰",
            key="VK_LEFT",
            slots=[
                StageSlot(
                    parent_slot=0,
                    parent_stage=0,
                    var="$ring",
                    members=[m_ring],
                    stages=[[], [0]],
                    stage_names=["无手环", "戴手环"],
                )
            ],
        )
        root_group = Group(
            name="主体",
            key="VK_RIGHT",
            slots=[root_slot],
            children=[guard_child, ring_sibling],
        )
        state.add_group(root_group)
        state.set_current_group_ref(root_group, 0)
        _flush_qt()

        # 断言根视图：PartsPool 常显徽章、GroupList 多分表叶子、StageMatrix 父格常驻/→子组、PreviewPanel
        root_pool_texts = [
            lst.item(r).text()
            for lst in page.parts_pool._section_lists.values()
            for r in range(lst.count())
        ]
        self.assertTrue(any(t.startswith("✓ ") and "[常显]" in t for t in root_pool_texts))
        self.assertTrue(any(t.startswith("✓ ") and "[本表]" in t for t in root_pool_texts))

        # GroupList 展开条目中应含多分表叶子（当 0·标准 / 当 2·裸装）
        gl_entries = page.group_list._entries
        branch_entries = [e for e in gl_entries if e.kind == "branch"]
        self.assertEqual(len(branch_entries), 2)

        # 父矩阵应显示下级直达条，并在第 0 档单元格区分「常驻」与「→护具」/「→手饰」
        self.assertFalse(page.stage_matrix.children_banner.isHidden())
        from PySide6.QtWidgets import QLabel
        tbl = page.stage_matrix.table
        cell_texts = [
            lbl.text()
            for row in range(tbl.rowCount())
            if (cw := tbl.cellWidget(row, 0)) is not None
            for lbl in cw.findChildren(QLabel)
        ]
        self.assertTrue(any("常驻" in t for t in cell_texts), f"Expected 常驻 in {cell_texts}")
        self.assertTrue(any("→护具" in t for t in cell_texts), f"Expected →护具 in {cell_texts}")
        self.assertTrue(any("→手饰" in t for t in cell_texts), f"Expected →手饰 in {cell_texts}")

        # 预览面板：模式 0 (生效组合) & 模式 1 (切换部分) 与 render_full_ini 一致
        page.preview.mode_combo.setCurrentIndex(0)
        _flush_qt()
        parent_summary_ui = page.preview.edit.toPlainText()
        self.assertIn("常驻（本档直出）", parent_summary_ui)
        self.assertIn("交由子组「护具」", parent_summary_ui)
        self.assertIn("交由子组「手饰」", parent_summary_ui)

        page.preview.mode_combo.setCurrentIndex(1)
        _flush_qt()
        parent_snippet_ui = page.preview.edit.toPlainText()
        self.assertIn("condition = $active == 1 && $body == 0", parent_snippet_ui)
        self.assertIn("if $body == 0 && $guard1 == 0", parent_snippet_ui)
        self.assertIn("if $body == 0 && $ring == 1", parent_snippet_ui)

        # 切换到子组「护具」slot 0：断言 PartsPool 子组过滤条 & 4 态徽章、StageMatrix 常驻条 & 同级条
        state.set_current_group_ref(guard_child, 0)
        _flush_qt()
        self.assertFalse(page.parts_pool.child_filter_banner.isHidden())
        child_pool_texts = [
            lst.item(r).text()
            for lst in page.parts_pool._section_lists.values()
            for r in range(lst.count())
            if not lst.item(r).isHidden()
        ]
        self.assertTrue(any(t.startswith("✓ ") and "[本表]" in t for t in child_pool_texts))
        self.assertTrue(any(t.startswith("✓ ") and "[→手饰]" in t for t in child_pool_texts))
        self.assertTrue(any("父档常驻" in t for t in child_pool_texts))

        self.assertFalse(page.stage_matrix.branch_card.isHidden())
        self.assertFalse(hasattr(page.stage_matrix, "passthrough_banner"))
        child_tbl = page.stage_matrix.table
        pt_rows = [
            (r, child_tbl.verticalHeaderItem(r).text())
            for r in range(child_tbl.rowCount())
            if page.stage_matrix.is_passthrough_row(r)
        ]
        self.assertTrue(
            any("NaifuerBodyA头" in txt and "自动常驻" in txt for _r, txt in pt_rows),
            f"Expected locked passthrough row for NaifuerBodyA头, got {pt_rows}",
        )
        # 自动常驻仅展示，不污染子组 slot.members
        self.assertFalse(
            any("NaifuerBodyA头" in getattr(m, "label", "") for m in guard_child.slots[0].members)
        )
        # 锁定行每个档位单元格均有置灰禁用且勾选的 CheckBox
        from qfluentwidgets import CheckBox
        head_row = next(r for r, txt in pt_rows if "NaifuerBodyA头" in txt)
        head_cw = child_tbl.cellWidget(head_row, 0)
        self.assertIsNotNone(head_cw)
        head_cbs = head_cw.findChildren(CheckBox)
        self.assertEqual(len(head_cbs), 1)
        self.assertTrue(head_cbs[0].isChecked())
        self.assertFalse(head_cbs[0].isEnabled())
        self.assertFalse(page.stage_matrix.sibling_banner.isHidden())

        # 验证真实 mod 下预览面板弹出独立窗口与收回主界面
        page.popout_preview()
        _flush_qt()
        self.assertTrue(page.is_preview_popped_out())
        self.assertFalse(page.preview_docked_bar.isHidden())
        page.dock_preview()
        _flush_qt()
        self.assertFalse(page.is_preview_popped_out())
        self.assertTrue(page.preview_docked_bar.isHidden())

        page.preview.mode_combo.setCurrentIndex(0)
        _flush_qt()
        child_summary_ui = page.preview.edit.toPlainText()
        self.assertIn("路径：主体 › 档 0 (标准) › 护具", child_summary_ui)
        self.assertIn("生效条件：$active == 1 && $body == 0", child_summary_ui)
        self.assertIn("同级并列子组：手饰", child_summary_ui)
        self.assertIn("常驻（继承自上级）", child_summary_ui)

        # 3. 验证 delete_stage_with_rules() 联动修正后续子组 parent_stage & remove_slot_with_rules()
        state.set_current_group_ref(root_group, 0)
        ok_del, err_del = state.delete_stage_with_rules(1)
        self.assertTrue(ok_del, err_del)
        self.assertEqual(guard_child.slots[1].parent_stage, 1)  # 原 2 -> 1
        state.set_current_group_ref(guard_child, 1)
        ok_rm, err_rm = state.remove_slot_with_rules(1)
        self.assertTrue(ok_rm, err_rm)
        self.assertEqual(len(guard_child.slots), 1)

        # 4. 连续两次保存到临时目录，验证回滚点、输出语义、字节级幂等、零误报重开与回滚还原
        page._on_save()
        _flush_qt()
        rbs = list_rollback_points(ini_copy)
        self.assertGreaterEqual(len(rbs), 1)
        self.assertEqual(rbs[0].reason, "before_save")
        save1_bytes = ini_copy.read_bytes()
        save1_text = save1_bytes.decode("utf-8")
        self.assertIn("global $active = 0", save1_text)
        self.assertIn("condition = $active == 1 && $body == 0", save1_text)
        self.assertIn("[TextureOverrideNaifuerWeaponIB]", save1_text)
        self.assertIn("handling = skip", save1_text)

        page._on_save()
        _flush_qt()
        save2_bytes = ini_copy.read_bytes()
        self.assertEqual(save1_bytes, save2_bytes)

        # 在新 EditorPage 中重新打开，验证零误报警告且配置完整恢复
        fresh_state = AppState()
        fresh_page = self._track(EditorPage(fresh_state))
        fresh_page.open_ini_path(str(ini_copy))
        _flush_qt()
        reopened = fresh_state.document()
        assert reopened is not None
        self.assertEqual(reopened.warnings, [])
        self.assertFalse(reopened.has_user_switch_block)
        self.assertEqual(reopened.parts_fingerprint, doc.parts_fingerprint)
        non_fixed = [g for g in fresh_state.groups() if not g.is_default_fixed]
        self.assertEqual(len(non_fixed), 1)
        self.assertIsNotNone(fresh_state.default_fixed_group())
        self.assertEqual(len(non_fixed[0].children), 2)
        self.assertEqual(non_fixed[0].slots[0].stage_names, ["标准", "裸装"])
        self.assertEqual(non_fixed[0].children[0].slots[0].stage_names, ["全护具", "仅护肩"])

        # 回滚到首次保存前，验证字节级完整恢复原始模组 INI
        first_rb = rbs[0]
        restore_rollback_point(first_rb)
        self.assertEqual(ini_copy.read_bytes(), original_bytes)

        # 5. 真实 37 节 Vodyanitsa.ini 3 级嵌套链验证
        vod_copy = self.tmp_root / "Vodyanitsa.ini"
        shutil.copy2(VODYANITSA_INI, vod_copy)
        vod_doc = parse_ini(vod_copy)
        self.assertEqual(len(vod_doc.sections), 37)
        vod_secs = list(vod_doc.sections.values())
        vm = [DrawIndexedMember(s[0].section, s[0].label, s[0].raw_args) for s in vod_secs[:4]]
        g_l3 = Group(
            "三级细节", "VK_F3",
            slots=[StageSlot(parent_slot=0, parent_stage=0, var="$l3", members=[vm[3]], stages=[[0], []])],
        )
        g_l2 = Group(
            "二级配件", "VK_F2",
            slots=[StageSlot(parent_slot=0, parent_stage=0, var="$l2", members=[vm[1], vm[2], vm[3]], stages=[[0, 1, 2], [0]])],
            children=[g_l3],
        )
        g_l1 = Group(
            "一级套装", "VK_F1",
            slots=[StageSlot(var="$l1", members=vm, stages=[[0, 1, 2, 3], [0]])],
            children=[g_l2],
        )
        vod_out = render_full_ini(vod_doc, [g_l1])
        self.assertIn("condition = $active == 1 && $l1 == 0 && $l2 == 0", vod_out)
        self.assertIn("if $l1 == 0 && $l2 == 0 && $l3 == 0", vod_out)
        l3_summary = render_effective_summary(vod_doc, g_l3, 0, root_groups=[g_l1])
        self.assertIn("路径：一级套装 › 档 0 › 二级配件 › 档 0 › 三级细节", l3_summary)
        self.assertIn("生效条件：$active == 1 && $l1 == 0 && $l2 == 0", l3_summary)

    # ------------------------------------------------------------------
    # E2E-2: 真实贴图/换色 + BC7/PNG 解码 + 可逆写回
    # ------------------------------------------------------------------
    def test_e2e_2_real_textures_bc7_png_and_reversible_writeback(self) -> None:
        for req in (CHASCA_DIR / "Chasca.ini", CASTORICE_INI, ELLEN_NUDE_INI, AEON_AHA_INI):
            if not req.exists():
                self.skipTest(f"Missing real mod fixture: {req}")

        # 1. Aeon☆Aha.ini：非 ASCII ☆ Resource 识别 + 零 $creditinfo 误报
        aeon_copy = self.tmp_root / "aeon" / AEON_AHA_INI.name
        aeon_copy.parent.mkdir()
        shutil.copy2(AEON_AHA_INI, aeon_copy)
        aeon_doc = parse_ini(aeon_copy)
        self.assertEqual(len(aeon_doc.texture_slots), 7)
        self.assertTrue(all(s.kind == "hash" and not s.reason for s in aeon_doc.texture_slots))
        self.assertEqual(aeon_doc.warnings, [])
        self.assertFalse(aeon_doc.has_user_switch_block)

        # 2. Castorice.ini：重复 hash 冲突默认候选 + 只读保留
        cast_copy = self.tmp_root / "castorice" / CASTORICE_INI.name
        cast_copy.parent.mkdir()
        shutil.copy2(CASTORICE_INI, cast_copy)
        cast_doc = parse_ini(cast_copy)
        dup_conflicts = [s for s in cast_doc.texture_slots if s.kind == "hash" and len(s.defaults) > 1]
        readonly_slots = [s for s in cast_doc.texture_slots if s.reason]
        self.assertEqual(len(dup_conflicts), 2)
        self.assertEqual(len(readonly_slots), 2)

        # 3. EllenNude/Ellen.ini：Resource\ZZMI\* 具名槽 + 注释候选 + 重复赋值只读
        ellen_copy = self.tmp_root / "ellen" / ELLEN_NUDE_INI.name
        ellen_copy.parent.mkdir()
        shutil.copy2(ELLEN_NUDE_INI, ellen_copy)
        ellen_doc = parse_ini(ellen_copy)
        self.assertEqual(len(ellen_doc.texture_slots), 8)
        self.assertEqual(sum(1 for s in ellen_doc.texture_slots if s.kind == "named"), 8)
        self.assertEqual(sum(1 for s in ellen_doc.texture_slots if s.sources[0].commented), 4)
        self.assertEqual(sum(1 for s in ellen_doc.texture_slots if s.reason), 4)

        # 4. Chasca.ini：真实 BC7 DDS + PNG 解码 + ColorMatrix 沿用默认 + 注册资源 + 幂等与可逆恢复
        chasca_work = self.tmp_root / "chasca_mod"
        chasca_ini = _copy_ini_and_images(CHASCA_DIR, chasca_work, "Chasca.ini")

        rgba_dds, rgb_dds, fmt_dds, size_dds = decode_texture(chasca_work / "ChascaHeadNormalMap.dds")
        self.assertFalse(rgba_dds.isNull())
        self.assertFalse(rgb_dds.isNull())
        self.assertGreater(size_dds[0], 0)
        self.assertTrue(bool(fmt_dds))

        rgba_png, rgb_png, fmt_png, size_png = decode_texture(chasca_work / "ChascaHeadDiffuse.png")
        self.assertFalse(rgba_png.isNull())
        self.assertFalse(rgb_png.isNull())
        self.assertGreater(size_png[0], 0)
        self.assertEqual(fmt_png.upper(), "PNG")

        state = AppState()
        page = self._track(EditorPage(state))
        with patch("app.ui.editor_page.MessageBox.exec", return_value=True):
            page.open_ini_path(str(chasca_ini))
        _flush_qt()

        chasca_doc = state.document()
        assert chasca_doc is not None
        hash_slot = next(s for s in chasca_doc.texture_slots if s.kind == "hash")
        cmt_slot = next(s for s in chasca_doc.texture_slots if s.sources[0].commented)
        self.assertEqual(cmt_slot.id, "textureoverridechascafaceheaddiffuse:ps-t2")

        # 注册一个相对路径 PNG 新资源并建换色组（含 hash + 注释 ps-t2）
        reg_res = state.register_resource("ResourceChascaCustomAlt", "ChascaHeadDiffuse.png")
        color_group = ColorGroup("换色测试", "VK_F8", "$cswap", "VK_F7")
        state.add_color_group(color_group)
        state.add_texture_slot(hash_slot.id, hash_slot.defaults[0])
        state.add_texture_slot(cmt_slot.id, cmt_slot.defaults[0])
        color_group.stages.append({hash_slot.id: reg_res.name})  # 档 1 仅改 hash 槽，ps-t2 沿用默认
        state.groups_changed.emit()
        _flush_qt()

        # ColorMatrix 单元格应显示「沿用默认 (...)」
        cm_table = page.color_matrix.table
        inherited_item = cm_table.item(1, 1)
        self.assertIsNotNone(inherited_item)
        assert inherited_item is not None
        self.assertIn("沿用默认", inherited_item.text())
        self.assertIn("FaceHeadShadow", inherited_item.text())

        # 两次保存幂等
        page._on_save()
        _flush_qt()
        save1 = chasca_ini.read_bytes()
        text1 = save1.decode("utf-8")
        self.assertIn("[Keycswap]", text1)
        self.assertIn("back = VK_F7", text1)
        self.assertIn("[ResourceChascaCustomAlt]", text1)
        self.assertIn("ps-t2 = ResourceChascaFaceHeadShadow", text1)
        self.assertIn("; ISWM BEGIN TEXTURE", text1)

        page._on_save()
        _flush_qt()
        self.assertEqual(save1, chasca_ini.read_bytes())

        # 解除换色组并保存 -> 精确恢复原 hash 槽与原注释 `;ps-t2 = ResourceChascaFaceHeadShadow`
        state.remove_color_group(color_group)
        _flush_qt()
        page._on_save()
        _flush_qt()
        restored_text = chasca_ini.read_text(encoding="utf-8")
        self.assertIn(";ps-t2 = ResourceChascaFaceHeadShadow", restored_text)
        self.assertIn("this = ResourceChascaNatlanFXHeadShadow", restored_text)
        self.assertNotIn("; ISWM BEGIN TEXTURE", restored_text)

    # ------------------------------------------------------------------
    # E2E-3A: ZZMI\Mods\L露西\原皮 — 第三方 Namespace 一键接管 -> 原地重应用 -> 字节级快照回滚
    # ------------------------------------------------------------------
    def test_e2e_3a_real_lucy_takeover_reapply_and_byte_exact_rollback(self) -> None:
        if not LUCY_PACK_DIR.exists():
            self.skipTest("Lucy pack missing")

        lucy_copy = self.tmp_root / "lucy_origin"
        _copy_pack_with_stub_assets(LUCY_PACK_DIR, lucy_copy)
        orig_master = (lucy_copy / "merged.ini").read_bytes()
        orig_bikini_ns = (lucy_copy / "Bikini" / "Lucy.namespace.ini").read_bytes()
        orig_nude_ns = (lucy_copy / "Nude" / "Lucy.namespace.ini").read_bytes()

        page = self._track(MergePage())
        page.show()
        page.set_directory(lucy_copy)
        _flush_qt()

        insp = page.inspection()
        self.assertIsNotNone(insp)
        assert insp is not None
        self.assertEqual(insp.detected.kind, "third_party_namespace")
        self.assertEqual(insp.detected.character_name, "Lucy")
        self.assertEqual(len(page.current_slots()), 2)

        by_name = {u.name: u for u in insp.units}
        self.assertIn("Bikini", by_name)
        self.assertIn("Nude", by_name)
        self.assertEqual(by_name["Bikini"].integrity, "multi2d")
        self.assertEqual(len(by_name["Bikini"].internal_children), 6)

        # 接管前：琥珀色「已有合并」横幅与「一键接管」按钮可见
        self.assertFalse(page.status_banner.isHidden())
        self.assertEqual(page.lbl_status_badge.text(), "已有合并")
        self.assertFalse(page.btn_takeover.isHidden())
        self.assertEqual(page.edit_character.text(), "Lucy")

        # 1. 点击「一键接管」进入接管就绪态，再应用合并
        with patch("app.ui.merge_page.InfoBar.success"):
            page.btn_takeover.click()
        _flush_qt()
        self.assertEqual(page.lbl_status_badge.text(), "接管就绪")

        with (
            patch("app.ui.merge_page.MessageBox") as mb,
            patch("app.ui.merge_page.InfoBar.success") as toast_ok,
        ):
            mb.return_value.exec.return_value = True
            page._on_apply_merge()
            _wait_task(page)

        toast_ok.assert_called_once()
        manifest = load_merge_manifest_v2(lucy_copy)
        self.assertIsNotNone(manifest)
        assert manifest is not None
        self.assertIsNotNone(manifest.takeover_snapshot_id)
        self.assertEqual(page.lbl_status_badge.text(), "已托管")
        self.assertFalse(page.btn_rollback_banner.isHidden())
        self.assertFalse(page.post_merge_bar.isHidden())

        # 校验 open_in_editor_requested 信号
        emitted: list[str] = []
        page.open_in_editor_requested.connect(emitted.append)
        page.btn_open_in_editor.click()
        self.assertEqual(emitted, [str((lucy_copy / "merged.ini").resolve())])

        # Bikini 与 Nude 均已包装为合法 namespace 侧车
        bikini_ns_files = list((lucy_copy / "Bikini").glob("*.namespace.ini"))
        nude_ns_files = list((lucy_copy / "Nude").glob("*.namespace.ini"))
        self.assertEqual(len(bikini_ns_files), 1)
        self.assertEqual(len(nude_ns_files), 1)

        # 2. 原地增量重应用：调换 档 0 <-> 档 1 顺序并改键（无需先手动拆分）
        first_slot_before = page.current_slots()[0].label
        second_slot_before = page.current_slots()[1].label
        page.move_slot(1, -1)
        page.edit_key.setText("VK_F6")
        _flush_qt()
        self.assertEqual(page.current_slots()[0].label, second_slot_before)
        self.assertEqual(page.current_slots()[1].label, first_slot_before)

        with (
            patch("app.ui.merge_page.MessageBox") as mb,
            patch("app.ui.merge_page.InfoBar.success"),
        ):
            mb.return_value.exec.return_value = True
            page._on_apply_merge()
            _wait_task(page)

        manifest2 = load_merge_manifest_v2(lucy_copy)
        self.assertIsNotNone(manifest2)
        assert manifest2 is not None
        self.assertEqual(manifest2.config.key, "VK_F6")
        self.assertEqual(manifest2.takeover_snapshot_id, manifest.takeover_snapshot_id)
        master_text = (lucy_copy / "merged.ini").read_text(encoding="utf-8")
        self.assertIn("key = VK_F6", master_text)
        # 调换后 Nude 应在 $swapvar == 0，Bikini 应在 $swapvar == 1
        nude_ns_text = list((lucy_copy / "Nude").glob("*.namespace.ini"))[0].read_text(encoding="utf-8")
        bikini_ns_text = list((lucy_copy / "Bikini").glob("*.namespace.ini"))[0].read_text(encoding="utf-8")
        self.assertTrue(nude_ns_text.lstrip().startswith("namespace = Lucy\\0"))
        self.assertTrue(bikini_ns_text.lstrip().startswith("namespace = Lucy\\1"))

        # 3. 回滚接管快照：原第三方 merged.ini 与两份原 Lucy.namespace.ini 字节级精确还原
        with (
            patch("app.ui.merge_page.MessageBox") as mb,
            patch("app.ui.merge_page.InfoBar.success") as toast_rb,
        ):
            mb.return_value.exec.return_value = True
            page.btn_rollback_banner.click()
            _wait_task(page)

        toast_rb.assert_called_once()
        self.assertIsNone(load_merge_manifest_v2(lucy_copy))
        self.assertEqual((lucy_copy / "merged.ini").read_bytes(), orig_master)
        self.assertEqual((lucy_copy / "Bikini" / "Lucy.namespace.ini").read_bytes(), orig_bikini_ns)
        self.assertEqual((lucy_copy / "Nude" / "Lucy.namespace.ini").read_bytes(), orig_nude_ns)

    # ------------------------------------------------------------------
    # E2E-3B: GIMI\Mods\Character\Navia (# NaviaSteampunk + # NaviaWedding)
    # 压缩锁定 + 子目录附件随档/常驻 + 共享 namespace 同目标编译 + 拆分恢复不误启用残缺子项
    # ------------------------------------------------------------------
    def test_e2e_3b_real_navia_compressed_addons_shared_namespace_and_split(self) -> None:
        if not NAVIA_STEAMPUNK_DIR.exists() or not NAVIA_WEDDING_DIR.exists():
            self.skipTest("NaviaSteampunk or NaviaWedding pack missing")

        navia_root = self.tmp_root / "Navia"
        _copy_pack_with_stub_assets(NAVIA_STEAMPUNK_DIR, navia_root / "# NaviaSteampunk")
        _copy_pack_with_stub_assets(NAVIA_WEDDING_DIR, navia_root / "# NaviaWedding")

        page = self._track(MergePage())
        page.show()
        page.set_directory(navia_root)
        _flush_qt()

        insp = page.inspection()
        self.assertIsNotNone(insp)
        assert insp is not None
        by_name = {u.name: u for u in insp.units}
        steampunk = by_name["# NaviaSteampunk"]
        wedding = by_name["# NaviaWedding"]

        # 两者均为压缩合并包且锁定不可拆包
        self.assertEqual(steampunk.integrity, "compressed")
        self.assertFalse(steampunk.can_unpack)
        self.assertEqual(steampunk.assets.total_refs, 66)
        self.assertEqual(steampunk.assets.missing_refs, 0)
        self.assertEqual(sum(1 for c in steampunk.internal_children if not c.is_intact), 4)

        self.assertEqual(wedding.integrity, "compressed")
        self.assertFalse(wedding.can_unpack)
        self.assertEqual(wedding.assets.total_refs, 60)
        self.assertEqual(wedding.assets.missing_refs, 0)
        self.assertEqual(sum(1 for c in wedding.internal_children if not c.is_intact), 4)

        # Steampunk 3 个真实子目录附件默认随档；Wedding 伞子包识别共享 namespace = Navia\Wedding
        sp_addons = {a.name: a for a in steampunk.addons}
        self.assertEqual(set(sp_addons.keys()), {"Icons", "Umbrella", "UOMMS"})
        for addon in sp_addons.values():
            self.assertEqual(page.addon_modes()[addon.id], "bundle")

        wed_addons = {a.name: a for a in wedding.addons}
        self.assertIn("NaviaUmbrellaMerge", wed_addons)
        self.assertEqual(wed_addons["NaviaUmbrellaMerge"].shared_namespace, "Navia\\Wedding")
        self.assertEqual(page.addon_modes()[wed_addons["NaviaUmbrellaMerge"].id], "bundle")

        # 将 Steampunk 的 Icons 切换为「独立常驻 (standalone)」
        icons_addon = sp_addons["Icons"]
        page._addon_controls[icons_addon.id].button("standalone").click()
        _flush_qt()
        self.assertEqual(page.addon_modes()[icons_addon.id], "standalone")

        page.edit_character.setText("Navia")
        _flush_qt()

        with (
            patch("app.ui.merge_page.MessageBox") as mb,
            patch("app.ui.merge_page.InfoBar.success") as toast_ok,
        ):
            mb.return_value.exec.return_value = True
            page._on_apply_merge()
            _wait_task(page)

        toast_ok.assert_called_once()
        master_path = navia_root / "merged.ini"
        self.assertTrue(master_path.is_file())
        master_text = master_path.read_text(encoding="utf-8")

        # Icons 保持独立常驻启用、未被禁用、未生成侧车
        icons_ini = navia_root / "# NaviaSteampunk" / "Icons" / "NaviaIcons.ini"
        self.assertTrue(icons_ini.is_file())
        self.assertEqual(list(icons_ini.parent.glob("*.namespace.ini")), [])
        self.assertNotIn("NaviaIcons", master_text)

        # Steampunk (档 0) 联动 Umbrella 与 VerdictUOMMS，并禁用其源 INI
        self.assertTrue((navia_root / "# NaviaSteampunk" / "Umbrella" / "DISABLEDUmbrella.ini").is_file())
        self.assertTrue((navia_root / "# NaviaSteampunk" / "UOMMS" / "DISABLEDVerdictUOMMS.ini").is_file())
        self.assertEqual(len(list((navia_root / "# NaviaSteampunk" / "Umbrella").glob("*.namespace.ini"))), 1)
        self.assertEqual(len(list((navia_root / "# NaviaSteampunk" / "UOMMS").glob("*.namespace.ini"))), 1)
        self.assertIn("if $swapvar == 0", master_text)
        self.assertIn("Umbrella", master_text)
        self.assertIn("Verdict", master_text)

        # Wedding 本体与 NaviaUmbrellaMerge 共享同一个目标 namespace = Navia\<idx>
        wed_ns_file = next((navia_root / "# NaviaWedding").glob("*.namespace.ini"))
        umb_ns_file = next((navia_root / "# NaviaWedding" / "NaviaUmbrellaMerge").glob("*.namespace.ini"))
        ns_re = re.compile(r"^\s*namespace\s*=\s*(.+?)\s*$", re.I | re.M)
        wed_ns_match = ns_re.search(wed_ns_file.read_text(encoding="utf-8"))
        umb_ns_match = ns_re.search(umb_ns_file.read_text(encoding="utf-8"))
        self.assertIsNotNone(wed_ns_match)
        self.assertIsNotNone(umb_ns_match)
        assert wed_ns_match is not None and umb_ns_match is not None
        self.assertEqual(wed_ns_match.group(1), umb_ns_match.group(1))
        self.assertRegex(wed_ns_match.group(1), r"^Navia\\\d+$")
        self.assertIn(f"CommandList\\{wed_ns_match.group(1)}\\", master_text)

        # 拆分恢复：本体与随档附件恢复启用，所有残缺压缩子项保持 DISABLED 绝不误启用！
        with (
            patch("app.ui.merge_page.MessageBox") as mb,
            patch("app.ui.merge_page.InfoBar.success") as toast_split,
        ):
            mb.return_value.exec.return_value = True
            page._on_split_restore()
            _wait_task(page)

        toast_split.assert_called_once()
        self.assertIsNone(load_merge_manifest_v2(navia_root))
        self.assertFalse(master_path.exists())
        self.assertTrue((navia_root / "# NaviaSteampunk" / "merged.ini").is_file())
        self.assertTrue((navia_root / "# NaviaSteampunk" / "Umbrella" / "Umbrella.ini").is_file())
        self.assertTrue((navia_root / "# NaviaSteampunk" / "UOMMS" / "VerdictUOMMS.ini").is_file())
        self.assertTrue(icons_ini.is_file())
        self.assertTrue((navia_root / "# NaviaWedding" / "merged.ini").is_file())
        self.assertTrue((navia_root / "# NaviaWedding" / "NaviaUmbrellaMerge" / "merged.ini").is_file())
        # 关键安全断言：残缺的内部压缩子项必须全部保持 DISABLED*
        for broken_sub in (
            navia_root / "# NaviaSteampunk" / "0 - DefaultNaviaSized" / "DISABLEDNavia.ini",
            navia_root / "# NaviaSteampunk" / "2 - NoSkirtNaviaSized" / "DISABLEDNavia.ini",
            navia_root / "# NaviaWedding" / "WeddingNavia-0" / "DISABLEDnavia.ini",
            navia_root / "# NaviaWedding" / "NaviaUmbrellaMerge" / "NaviaUmbrellaMod2" / "DISABLEDNaviaUmbrella.ini",
        ):
            self.assertTrue(broken_sub.is_file(), f"Broken compressed child should stay DISABLED: {broken_sub}")
            self.assertFalse(broken_sub.with_name(broken_sub.name.removeprefix("DISABLED")).exists())

    # ------------------------------------------------------------------
    # E2E-3C: YelanQipao (压缩锁定) + ZZMI\Mods\C可琳 (1D 拆包 + 跨目录重排 + 并入上档) + Lumine (异机路径只读勘察)
    # ------------------------------------------------------------------
    def test_e2e_3c_real_yelan_qipao_corin_unpack_combine_and_lumine_foreign_paths(self) -> None:
        for req in (YELAN_QIPAO_DIR, CORIN_PACK_DIR, LUMINE_PACK_DIR):
            if not req.exists():
                self.skipTest(f"Missing real mod pack: {req}")

        # 1. YelanQipao：DISABLEDmerged.ini (65/65 完整，5/6 残缺子项) 必须判定为 compressed 且禁止拆包
        yelan_copy = self.tmp_root / "YelanQipao"
        _copy_pack_with_stub_assets(YELAN_QIPAO_DIR, yelan_copy)
        yelan_insp = inspect_merge_directory(yelan_copy)
        self.assertEqual(yelan_insp.detected.kind, "disabled_inline")
        self.assertEqual(len(yelan_insp.units), 1)
        yq_unit = yelan_insp.units[0]
        self.assertEqual(yq_unit.integrity, "compressed")
        self.assertFalse(yq_unit.can_unpack)
        self.assertEqual(yq_unit.assets.total_refs, 65)
        self.assertEqual(yq_unit.assets.missing_refs, 0)
        self.assertEqual(len(yq_unit.internal_children), 6)
        self.assertEqual(sum(1 for c in yq_unit.internal_children if not c.is_intact), 5)

        # 2. ZZMI\Mods\C可琳：1D 完整包拆包 + 跨目录重排 + 「并入上档」多 INI 组合并执行
        corin_copy = self.tmp_root / "Corin"
        _copy_pack_with_stub_assets(CORIN_PACK_DIR, corin_copy)
        page = self._track(MergePage())
        page.show()
        page.set_directory(corin_copy)
        _flush_qt()

        with patch("app.ui.merge_page.InfoBar.success"):
            page.btn_takeover.click()
        _flush_qt()

        corin_insp = page.inspection()
        assert corin_insp is not None
        nude_unit = next(u for u in corin_insp.units if u.name == "Nude")
        self.assertEqual(nude_unit.integrity, "unpackable1d")
        self.assertTrue(nude_unit.can_unpack)
        self.assertEqual(len(nude_unit.internal_children), 8)
        self.assertTrue(all(c.is_intact for c in nude_unit.internal_children))

        # 一键拆包 Nude -> 8 个独立变体 + Nude2 = 9 档
        nude_card = page._unit_cards[nude_unit.id]
        unpack_btn = next(
            b for b in nude_card.findChildren(PushButton)
            if b.property("action_kind") == "unpack_unit"
        )
        with patch("app.ui.merge_page.InfoBar.success"):
            unpack_btn.click()
        _flush_qt()
        self.assertEqual(len(page.current_slots()), 9)

        # 跨目录将末档 Nude2 移到 档 0，并将 档 1 并入 档 0（多 INI 组合槽）
        for idx in range(8, 0, -1):
            page.move_slot(idx, -1)
        _flush_qt()
        self.assertEqual(page.current_slots()[0].label, "Nude2")

        page.merge_slot_up(1)
        _flush_qt()
        self.assertEqual(len(page.current_slots()), 8)
        self.assertEqual(len(page.current_slots()[0].unit_ids), 2)

        with (
            patch("app.ui.merge_page.MessageBox") as mb,
            patch("app.ui.merge_page.InfoBar.success") as toast_corin,
        ):
            mb.return_value.exec.return_value = True
            page._on_apply_merge()
            _wait_task(page)

        toast_corin.assert_called_once()
        corin_master = (corin_copy / "merged.ini").read_text(encoding="utf-8")
        self.assertIn("$swapvar = 0,1,2,3,4,5,6,7", corin_master)
        # 档 0 同时调度两个合并在一起的单元的 namespace
        slot0_section = corin_master.split("else if $swapvar == 1", 1)[0]
        self.assertIn("CommandList\\Corin\\0\\", slot0_section)
        self.assertIn("CommandList\\Corin\\1\\", slot0_section)

        # 3. Lumine\Lumine（严格只读勘察）：异机绝对路径与前导空格目录仍 13/13 完整解析
        lumine_insp = inspect_merge_directory(LUMINE_PACK_DIR)
        self.assertEqual(lumine_insp.detected.kind, "third_party_namespace")
        self.assertEqual(lumine_insp.detected.character_name, "Traveler")
        self.assertEqual(len(lumine_insp.suggested_slots), 13)
        self.assertEqual(len(lumine_insp.units), 13)
        self.assertTrue(any(u.name.startswith(" ") for u in lumine_insp.units))

    # ------------------------------------------------------------------
    # E2E-4: 复杂真实模组（CommandList / else if / 自定义 $active / GBK / LF）安全边界
    # ------------------------------------------------------------------
    def test_e2e_4_complex_elseif_gbk_lf_safety_boundaries(self) -> None:
        for req in (ELLEN_JOE_BODY_INI, RAIDEN_INI, GBK_CONFIG_INI, LF_MERGED_INI):
            if not req.exists():
                self.skipTest(f"Missing real mod fixture: {req}")

        # 1. Ellen Joe-body.ini (DBMT/Catter): CommandList drawcalls 不得暴露为可切换部位
        ejb_copy = self.tmp_root / "ejb.ini"
        shutil.copy2(ELLEN_JOE_BODY_INI, ejb_copy)
        ejb_doc = parse_ini(ejb_copy)
        self.assertEqual(ejb_doc.sections, {})
        self.assertEqual(len(ejb_doc.key_bindings), 9)
        self.assertTrue(ejb_doc.has_user_switch_block)
        self.assertEqual(detect_game(ejb_doc.raw_lines), GameKind.ZZZ)

        # 2. RaidenShogun.ini: 自定义 $activeRaidenPrimordial + else if + 非破坏写回
        raiden_copy = self.tmp_root / "raiden.ini"
        shutil.copy2(RAIDEN_INI, raiden_copy)
        raiden_doc = parse_ini(raiden_copy)
        self.assertEqual(detect_game(raiden_doc.raw_lines), GameKind.GI)
        self.assertEqual(activation_condition(raiden_doc.raw_lines), "$activeraidenprimordial == 1")
        self.assertTrue(raiden_doc.has_user_switch_block)
        self.assertEqual(sum(len(v) for v in raiden_doc.sections.values()), 27)
        self.assertEqual(sum(1 for s in raiden_doc.texture_slots if s.reason), 3)
        # 仅接管一个部位时，原有的 else if 换色逻辑保留不破坏
        first_call = raiden_doc.sections["TextureOverrideRaidenShogunHead"][0]
        g_test = Group(
            "Test", "VK_F10",
            slots=[StageSlot(var="$iswm_test", members=[DrawIndexedMember(first_call.section, first_call.label, first_call.raw_args)], stages=[[0], []])],
        )
        raiden_out = render_full_ini(raiden_doc, [g_test])
        self.assertIn("if $color == 0 || $color == 2", raiden_out)
        self.assertIn("else if $color == 1 || $color == 3", raiden_out)

        # 3. GBK 编码保留
        gbk_copy = self.tmp_root / "gbk_config.ini"
        shutil.copy2(GBK_CONFIG_INI, gbk_copy)
        gbk_doc = parse_ini(gbk_copy)
        self.assertEqual(gbk_doc.encoding, "gbk")
        gbk_rendered = render_full_ini(gbk_doc, [])
        gbk_out_path = self.tmp_root / "gbk_out.ini"
        gbk_out_path.write_text(gbk_rendered, encoding=gbk_doc.encoding, newline="")
        gbk_reparsed = parse_ini(gbk_out_path)
        self.assertEqual(gbk_reparsed.encoding, "gbk")

        # 4. LF 行尾保留
        lf_copy = self.tmp_root / "lf_merged.ini"
        shutil.copy2(LF_MERGED_INI, lf_copy)
        lf_doc = parse_ini(lf_copy)
        self.assertEqual(lf_doc.line_ending, "\n")
        lf_rendered = render_full_ini(lf_doc, [])
        self.assertNotIn("\r\n", lf_rendered)
        self.assertIn("\n", lf_rendered)


if __name__ == "__main__":
    unittest.main()
