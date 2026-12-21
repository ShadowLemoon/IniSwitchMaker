"""MergePage v2 工作台专项测试：勘察、一键接管、3 态与附件、拆包、排档合拆、后台执行、回滚与 i18n。"""
from __future__ import annotations

import gettext
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QApplication, QLabel
from qfluentwidgets import PushButton

from app.core import config as app_config
from app.core import mod_merger
from app.core.mod_merger import (
    load_merge_manifest_v2,
    read_ini_file,
    render_master_ini,
    render_namespace_ini,
)
from app.i18n.core import i18n
from app.ui.main_window import MainWindow
from app.ui.merge_page import MergePage, _DirectoryPrefixDialog

_APP = QApplication.instance() or QApplication([])
_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")


class _DictTranslations(gettext.NullTranslations):
    def __init__(self, mapping: dict[str, str]) -> None:
        super().__init__()
        self._mapping = mapping

    def gettext(self, message: str) -> str:
        return self._mapping.get(message, message)


def _flush_qt(rounds: int = 4) -> None:
    for _ in range(rounds):
        _APP.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _APP.processEvents()


def _wait_task(page: MergePage, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while page._thread is not None and time.monotonic() < deadline:
        _APP.processEvents()
        time.sleep(0.01)
    page.wait_for_task()
    _flush_qt()


def _write_outfit(folder: Path, filename: str, *, body_hash: str = "11111111", tex_name: str = "body.dds", create_tex: bool = True) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    if create_tex:
        (folder / tex_name).write_bytes(b"DDS ")
    ini = folder / filename
    ini.write_text(
        f"[TextureOverrideHeroBody]\nhash = {body_hash}\nvb0 = ResourceHeroBody\n"
        f"[ResourceHeroBody]\nfilename = {tex_name}\n",
        encoding="utf-8",
    )
    return ini


def _make_inline_pack(
    pack_dir: Path,
    *,
    compressed: bool = False,
    multi_key: bool = False,
    custom_ns: str | None = None,
) -> Path:
    pack_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / "shared.dds").write_bytes(b"DDS ")
    v0 = pack_dir / "Var0"
    v1 = pack_dir / "Var1"
    v0.mkdir(parents=True, exist_ok=True)
    v1.mkdir(parents=True, exist_ok=True)
    (v0 / "a.dds").write_bytes(b"DDS ")
    if not compressed:
        (v1 / "b.dds").write_bytes(b"DDS ")
    (v0 / "DISABLEDHero.ini").write_text(
        "[TextureOverrideHeroBody]\nhash = 11111111\nvb0 = ResourceA\n"
        "[ResourceA]\nfilename = a.dds\n",
        encoding="utf-8",
    )
    (v1 / "DISABLEDHero.ini").write_text(
        "[TextureOverrideHeroBody]\nhash = 11111111\nvb0 = ResourceB\n"
        "[ResourceB]\nfilename = b.dds\n",
        encoding="utf-8",
    )
    lines: list[str] = []
    if custom_ns:
        lines.append(f"namespace = {custom_ns}")
    lines.extend([
        "; Merged Mod: .\\Var0\\Hero.ini, .\\Var1\\Hero.ini",
        "",
        "[Constants]",
        "global persist $swapvar = 0",
        "global $active",
        "",
        "[KeySwap]",
        "condition = $active == 1",
        "key = .",
        "type = cycle",
        "$swapvar = 0,1",
    ])
    if multi_key:
        lines.extend([
            "",
            "[KeyAlt]",
            "condition = $active == 1",
            "key = ,",
            "type = cycle",
            "$alt = 0,1",
        ])
    lines.extend([
        "",
        "[TextureOverrideHeroBody]",
        "hash = 11111111",
        "if $swapvar == 0",
        "    vb0 = ResourceMerged0",
        "else if $swapvar == 1",
        "    vb0 = ResourceMerged1",
        "endif",
        "",
        "[ResourceMerged0]",
        "filename = shared.dds",
        "[ResourceMerged1]",
        "filename = shared.dds",
        "",
    ])
    master = pack_dir / "merged.ini"
    master.write_text("\n".join(lines), encoding="utf-8")
    return master


class MergePageV2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self._widgets: list = []
        self._manifest_temp = tempfile.TemporaryDirectory()
        self._old_manifest_root = mod_merger._MERGE_PROJECT_ROOT_DEFAULT
        self._old_config_root = app_config._CONFIG_ROOT_DEFAULT
        mod_merger._MERGE_PROJECT_ROOT_DEFAULT = Path(self._manifest_temp.name)
        app_config._CONFIG_ROOT_DEFAULT = Path(self._manifest_temp.name)

    def _track(self, *widgets):
        self._widgets.extend(widgets)
        return widgets[0] if len(widgets) == 1 else widgets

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
        i18n.install("zh_CN")
        _flush_qt()
        mod_merger._MERGE_PROJECT_ROOT_DEFAULT = self._old_manifest_root
        app_config._CONFIG_ROOT_DEFAULT = self._old_config_root
        self._manifest_temp.cleanup()

    def test_main_window_registers_merger_as_second_page(self) -> None:
        window = self._track(MainWindow())
        self.assertEqual(window.stackedWidget.count(), 3)
        self.assertEqual(window.stackedWidget.widget(0).objectName(), "editorPage")
        self.assertEqual(window.stackedWidget.widget(1).objectName(), "mergePage")
        self.assertEqual(window.stackedWidget.widget(2).objectName(), "settingsPage")
        self.assertEqual(
            window.navigationInterface.widget("mergePage").text(),
            "模组合并",
        )
        with patch.object(window.merge_page, "wait_for_task") as wait_for_task:
            window.close()
            _flush_qt()
        wait_for_task.assert_called_once()

    def test_welcome_state_clean_inspection_and_companion_clustering(self) -> None:
        page = self._track(MergePage())
        page.show()
        _flush_qt()

        # 初始欢迎空态
        self.assertEqual(page.content_stack.currentIndex(), 0)
        self.assertFalse(page.btn_scan.isEnabled())
        self.assertFalse(page.btn_maintenance.isEnabled())
        self.assertFalse(page.btn_apply.isEnabled())

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_outfit(root / "OutfitA", "Hero.ini", body_hash="aaaa1111")
            _write_outfit(root / "OutfitB", "Hero.ini", body_hash="aaaa1111")
            comp = root / "ORFix.ini"
            comp.write_text(
                "namespace = global\\ORFix\n[TextureOverrideHelper]\nhash = 99999999\n",
                encoding="utf-8",
            )

            page.set_directory(root)
            _flush_qt()

            self.assertEqual(page.content_stack.currentIndex(), 1)
            self.assertTrue(page.status_banner.isHidden())
            self.assertTrue(page.btn_scan.isEnabled())
            self.assertTrue(page.btn_maintenance.isEnabled())
            self.assertEqual(len(page.current_slots()), 2)
            self.assertEqual(page.lbl_units_summary.text(), "2 切换 · 0 禁用 · 1 常驻")
            self.assertEqual(page.lbl_swapvar_preview.text(), "$swapvar = 0,1")
            preview = page.current_preview()
            self.assertIsNotNone(preview)
            assert preview is not None
            self.assertTrue(preview.valid)
            self.assertEqual(preview.standalone_count, 1)
            self.assertTrue(page.btn_apply.isEnabled())

            # 全界面文字零彩色 emoji
            all_texts = [
                lbl.text() for lbl in page.findChildren(QLabel)
            ] + [
                btn.text() for btn in page.findChildren(PushButton)
            ]
            for text in all_texts:
                self.assertIsNone(_EMOJI_RE.search(text), f"Unexpected emoji in UI text: {text!r}")

    def test_takeover_apply_reapply_open_in_editor_and_rollback_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src_a = _write_outfit(root / "A", "Hero.ini", body_hash="11111111")
            src_b = _write_outfit(root / "B", "Hero.ini", body_hash="11111111")
            s_a = read_ini_file(src_a)
            s_b = read_ini_file(src_b)
            orig_master_bytes = render_master_ini((s_a, s_b), "Hero", "VK_RIGHT", "VK_LEFT").encode("utf-8")
            orig_ns_a_bytes = render_namespace_ini(s_a, "Hero", 0).encode("utf-8")
            orig_ns_b_bytes = render_namespace_ini(s_b, "Hero", 1).encode("utf-8")
            (root / "merged.ini").write_bytes(orig_master_bytes)
            (root / "A" / "Hero.namespace.ini").write_bytes(orig_ns_a_bytes)
            (root / "B" / "Hero.namespace.ini").write_bytes(orig_ns_b_bytes)
            src_a.rename(root / "A" / "DISABLEDHero.ini")
            src_b.rename(root / "B" / "DISABLEDHero.ini")

            page = self._track(MergePage())
            page.show()
            page.set_directory(root)
            _flush_qt()

            # 1. 检测到第三方 Namespace 合并：显示「已有合并」与「一键接管」
            self.assertFalse(page.status_banner.isHidden())
            self.assertEqual(page.lbl_status_badge.text(), "已有合并")
            self.assertFalse(page.btn_takeover.isHidden())
            self.assertTrue(page.btn_rollback_banner.isHidden())
            self.assertFalse(page.act_rollback_snapshot.isEnabled())
            self.assertEqual(page.edit_character.text(), "Hero")
            self.assertEqual(page.edit_key.text(), "VK_RIGHT")
            self.assertEqual(page.edit_back.text(), "VK_LEFT")
            self.assertEqual(len(page.current_slots()), 2)

            # 2. 点击「一键接管」进入接管就绪态
            with patch("app.ui.merge_page.InfoBar.success") as toast_ok:
                page.btn_takeover.click()
            _flush_qt()
            toast_ok.assert_called_once()
            self.assertEqual(page.lbl_status_badge.text(), "接管就绪")
            self.assertTrue(page.btn_takeover.isHidden())

            # 3. 后台执行「应用合并」落盘 Manifest v2 与可回滚接管快照
            with (
                patch("app.ui.merge_page.MessageBox") as mb,
                patch("app.ui.merge_page.InfoBar.success") as toast_merge,
            ):
                mb.return_value.exec.return_value = True
                page._on_apply_merge()
                _wait_task(page)

            toast_merge.assert_called_once()
            manifest = load_merge_manifest_v2(root)
            self.assertIsNotNone(manifest)
            assert manifest is not None
            self.assertIsNotNone(manifest.takeover_snapshot_id)
            self.assertEqual(page.lbl_status_badge.text(), "已托管")
            self.assertFalse(page.btn_rollback_banner.isHidden())
            self.assertTrue(page.act_rollback_snapshot.isEnabled())
            self.assertFalse(page.post_merge_bar.isHidden())

            # 4. 点击「在编辑器中打开」发出 open_in_editor_requested
            emitted: list[str] = []
            page.open_in_editor_requested.connect(emitted.append)
            page.btn_open_in_editor.click()
            self.assertEqual(emitted, [str((root / "merged.ini").resolve())])

            # 5. 原地增量重应用（改键 + 调换档位顺序）保留原始接管快照
            page.edit_key.setText("VK_F5")
            page.move_slot(1, -1)
            _flush_qt()
            with (
                patch("app.ui.merge_page.MessageBox") as mb,
                patch("app.ui.merge_page.InfoBar.success"),
            ):
                mb.return_value.exec.return_value = True
                page._on_apply_merge()
                _wait_task(page)

            manifest2 = load_merge_manifest_v2(root)
            self.assertIsNotNone(manifest2)
            assert manifest2 is not None
            self.assertEqual(manifest2.config.key, "VK_F5")
            self.assertEqual(manifest2.takeover_snapshot_id, manifest.takeover_snapshot_id)

            # 6. 点击「回滚快照」完整恢复接管前原字节文件
            with (
                patch("app.ui.merge_page.MessageBox") as mb,
                patch("app.ui.merge_page.InfoBar.success") as toast_rb,
            ):
                mb.return_value.exec.return_value = True
                page.btn_rollback_banner.click()
                _wait_task(page)

            toast_rb.assert_called_once()
            self.assertIsNone(load_merge_manifest_v2(root))
            self.assertEqual((root / "merged.ini").read_bytes(), orig_master_bytes)
            self.assertEqual(
                (root / "A" / "Hero.namespace.ini").read_bytes(),
                orig_ns_a_bytes,
            )
            self.assertEqual(
                (root / "B" / "Hero.namespace.ini").read_bytes(),
                orig_ns_b_bytes,
            )
            self.assertEqual(page.lbl_status_badge.text(), "已有合并")
            self.assertTrue(page.post_merge_bar.isHidden())

    def test_compressed_lock_1d_unpack_and_2d_unpack_confirm(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_inline_pack(root / "PackCompressed", compressed=True)
            _make_inline_pack(root / "Pack1D", compressed=False, multi_key=False)
            _make_inline_pack(root / "Pack2D", compressed=False, multi_key=True)

            page = self._track(MergePage())
            page.show()
            page.set_directory(root)
            _flush_qt()

            insp = page.inspection()
            self.assertIsNotNone(insp)
            assert insp is not None
            by_name = {u.name: u for u in insp.units}
            self.assertEqual(by_name["PackCompressed"].integrity, "compressed")
            self.assertFalse(by_name["PackCompressed"].can_unpack)
            self.assertEqual(by_name["Pack1D"].integrity, "unpackable1d")
            self.assertTrue(by_name["Pack1D"].can_unpack)
            self.assertEqual(by_name["Pack2D"].integrity, "multi2d")
            self.assertTrue(by_name["Pack2D"].can_unpack)
            self.assertTrue(bool(by_name["Pack2D"].unpack_warning))

            # 压缩包卡片不提供拆包按钮，点击「查看 2 个内部子项」展示「残缺锁定」
            comp_card = page._unit_cards[by_name["PackCompressed"].id]
            unpack_btns = [
                b for b in comp_card.findChildren(PushButton)
                if b.property("action_kind") == "unpack_unit"
            ]
            self.assertEqual(unpack_btns, [])
            toggle_btn = next(
                b for b in comp_card.findChildren(PushButton)
                if b.property("action_kind") == "toggle_children"
            )
            toggle_btn.click()
            _flush_qt()
            comp_card_after = page._unit_cards[by_name["PackCompressed"].id]
            comp_labels = [lbl.text() for lbl in comp_card_after.findChildren(QLabel)]
            self.assertIn("残缺锁定", comp_labels)

            # 1D 完整包一键直接拆包（不弹确认框）
            pack1d_card = page._unit_cards[by_name["Pack1D"].id]
            unpack_1d_btn = next(
                b for b in pack1d_card.findChildren(PushButton)
                if b.property("action_kind") == "unpack_unit"
            )
            with (
                patch("app.ui.merge_page.MessageBox") as mb,
                patch("app.ui.merge_page.InfoBar.success") as toast_unpack,
            ):
                unpack_1d_btn.click()
                _flush_qt()
            mb.assert_not_called()
            toast_unpack.assert_called_once()
            # 原 3 档变为 4 档（Pack1D 拆为 Var0 + Var1）
            self.assertEqual(len(page.current_slots()), 4)

            # 2D 复合包拆包先弹告警确认：取消不拆，确认则拆
            pack2d_unit = next(u for u in page.inspection().units if u.name == "Pack2D")
            pack2d_card = page._unit_cards[pack2d_unit.id]
            unpack_2d_btn = next(
                b for b in pack2d_card.findChildren(PushButton)
                if b.property("action_kind") == "unpack_unit"
            )
            with patch("app.ui.merge_page.MessageBox") as mb:
                mb.return_value.exec.return_value = False
                unpack_2d_btn.click()
                _flush_qt()
            mb.assert_called_once()
            self.assertEqual(len(page.current_slots()), 4)

            with (
                patch("app.ui.merge_page.MessageBox") as mb,
                patch("app.ui.merge_page.InfoBar.success"),
            ):
                mb.return_value.exec.return_value = True
                unpack_2d_btn.click()
                _flush_qt()
            self.assertEqual(len(page.current_slots()), 5)

    def test_three_state_filters_addons_and_absorbed_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pack = root / "SuitA"
            _make_inline_pack(pack, compressed=True, custom_ns="Hero\\SuitA")
            # 1. 普通随档附件
            _write_outfit(pack / "Icons", "Icons.ini", body_hash="22222222", tex_name="icon.dds")
            # 2. 共享 namespace 附件
            (pack / "Umbrella").mkdir(parents=True, exist_ok=True)
            (pack / "Umbrella" / "u.dds").write_bytes(b"DDS ")
            (pack / "Umbrella" / "Umbrella.ini").write_text(
                "namespace = Hero\\SuitA\n"
                "[TextureOverrideUmbrella]\nhash = 33333333\nvb0 = ResourceUmb\n"
                "[ResourceUmb]\nfilename = u.dds\n",
                encoding="utf-8",
            )
            # 3. 第二个普通单文件套装 + 已手作并入主 INI 的历史禁用附件
            _write_outfit(root / "SuitB", "Hero.ini", body_hash="11111111")
            (root / "SuitB" / "Glasses").mkdir(parents=True, exist_ok=True)
            (root / "SuitB" / "Glasses" / "DISABLEDGlasses.ini").write_text(
                "[TextureOverrideHeroBody]\nhash = 11111111\nvb0 = ResourceOld\n",
                encoding="utf-8",
            )

            page = self._track(MergePage())
            page.show()
            page.set_directory(root)
            _flush_qt()

            suit_a = next(u for u in page.inspection().units if u.name == "SuitA")
            suit_b = next(u for u in page.inspection().units if u.name == "SuitB")
            addons_a = {a.name: a for a in suit_a.addons}
            addons_b = {a.name: a for a in suit_b.addons}

            # 已并入附件锁死为「保持禁用」，不提供 3 态切换按钮
            self.assertTrue(addons_b["Glasses"].absorbed)
            self.assertNotIn(addons_b["Glasses"].id, page._addon_controls)
            suit_b_labels = [lbl.text() for lbl in page._unit_cards[suit_b.id].findChildren(QLabel)]
            self.assertIn("已并入主 INI", suit_b_labels)
            self.assertIn("保持禁用", suit_b_labels)

            suit_a_labels = [lbl.text() for lbl in page._unit_cards[suit_a.id].findChildren(QLabel)]
            self.assertTrue(any("共享 Hero\\SuitA" in t for t in suit_a_labels))

            # 切换 Icons 附件：随档 -> 常驻 -> 禁用，槽位与预览实时联动
            icon_id = addons_a["Icons"].id
            self.assertEqual(page.addon_modes()[icon_id], "bundle")
            page._addon_controls[icon_id].button("standalone").click()
            _flush_qt()
            self.assertEqual(page.addon_modes()[icon_id], "standalone")
            self.assertEqual(page.current_preview().standalone_count, 1)

            page._addon_controls[icon_id].button("disable").click()
            _flush_qt()
            self.assertEqual(page.addon_modes()[icon_id], "disable")
            self.assertEqual(page.current_preview().standalone_count, 0)

            # 3 态切换 SuitB（切换 -> 禁用 -> 常驻）并验证筛选按钮
            page._unit_controls[suit_b.id].button("disable").click()
            _flush_qt()
            self.assertEqual(len(page.current_slots()), 1)
            self.assertEqual(page.lbl_units_summary.text(), "1 切换 · 1 禁用 · 0 常驻")

            page.btn_filter_disable.click()
            _flush_qt()
            self.assertEqual(list(page._unit_cards.keys()), [suit_b.id])

            page.btn_filter_all.click()
            _flush_qt()
            page._unit_controls[suit_b.id].button("standalone").click()
            _flush_qt()
            self.assertEqual(page.lbl_units_summary.text(), "1 切换 · 0 禁用 · 1 常驻")

    def test_cross_folder_slot_reorder_merge_up_and_split_out(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_outfit(root / "DirA", "Hero.ini", body_hash="11111111")
            _write_outfit(root / "DirB", "Hero.ini", body_hash="11111111")
            _write_outfit(root / "DirC", "Hero.ini", body_hash="11111111")

            page = self._track(MergePage())
            page.show()
            page.set_directory(root)
            _flush_qt()

            self.assertEqual([s.label for s in page.current_slots()], ["DirA", "DirB", "DirC"])

            # 跨目录上移：把 DirC 移到 档 0
            page.move_slot(2, -1)
            page.move_slot(1, -1)
            _flush_qt()
            self.assertEqual([s.label for s in page.current_slots()], ["DirC", "DirA", "DirB"])

            # 点击槽位卡片上的「并入上档」，将 DirA 并入 档 0（DirC + DirA）
            slot1_card = page._slot_cards[1]
            btn_merge_up = next(
                b for b in slot1_card.findChildren(PushButton)
                if b.property("slot_action") == "merge_up"
            )
            btn_merge_up.click()
            _flush_qt()
            self.assertEqual(len(page.current_slots()), 2)
            self.assertEqual(len(page.current_slots()[0].unit_ids), 2)
            self.assertEqual(page.lbl_swapvar_preview.text(), "$swapvar = 0,1")

            # 点击「拆出」将 DirA 拆回独立档位
            slot0_card = page._slot_cards[0]
            split_btns = [
                b for b in slot0_card.findChildren(PushButton)
                if b.property("slot_action") == "split_unit"
            ]
            self.assertEqual(len(split_btns), 2)
            split_btns[1].click()
            _flush_qt()
            self.assertEqual(len(page.current_slots()), 3)
            self.assertEqual([s.label for s in page.current_slots()], ["DirC", "DirA", "DirB"])

            # 切到「主 INI」标签页确认实时代码预览包含 $swapvar = 0,1,2
            page.btn_tab_ini.click()
            _flush_qt()
            self.assertEqual(page.preview_stack.currentIndex(), 1)
            self.assertIn("$swapvar = 0,1,2", page.preview_ini_edit.toPlainText())

    def test_split_and_restore_independent_mods_respects_originally_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            a = _write_outfit(root / "OutfitA", "Hero.ini", body_hash="11111111")
            b = _write_outfit(root / "OutfitB", "Hero.ini", body_hash="11111111")
            c_dis = _write_outfit(root / "OutfitC", "DISABLEDHero.ini", body_hash="11111111")

            page = self._track(MergePage())
            page.show()
            page.set_directory(root)
            _flush_qt()

            # 把预禁用的 OutfitC 设为 disable，只合并 A 与 B
            unit_c = next(u for u in page.inspection().units if u.name == "OutfitC")
            page.set_unit_disposition(unit_c.id, "disable")
            _flush_qt()

            with (
                patch("app.ui.merge_page.MessageBox") as mb,
                patch("app.ui.merge_page.InfoBar.success"),
            ):
                mb.return_value.exec.return_value = True
                page._on_apply_merge()
                _wait_task(page)

            self.assertTrue((root / "merged.ini").is_file())
            self.assertFalse(a.exists())
            self.assertFalse(b.exists())
            self.assertTrue(c_dis.is_file())

            # 执行「拆分并恢复独立 Mod」：A/B 恢复启用，原本禁用的 C 保持禁用
            with (
                patch("app.ui.merge_page.MessageBox") as mb,
                patch("app.ui.merge_page.InfoBar.success") as toast_split,
            ):
                mb.return_value.exec.return_value = True
                page._on_split_restore()
                _wait_task(page)

            toast_split.assert_called_once()
            self.assertFalse((root / "merged.ini").exists())
            self.assertTrue(a.is_file())
            self.assertTrue(b.is_file())
            self.assertTrue(c_dis.is_file())
            self.assertIsNone(load_merge_manifest_v2(root))

    def test_directory_prefix_dialog_and_batch_rename(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_outfit(root / "DISABLEDOutfitA", "Hero.ini", body_hash="11111111")
            _write_outfit(root / "OutfitB", "Hero.ini", body_hash="11111111")

            page = self._track(MergePage())
            page.show()
            page.set_directory(root)
            _flush_qt()

            dlg = self._track(_DirectoryPrefixDialog("DISABLED", page))
            self.assertEqual(dlg.prefix(), "DISABLED")

            with (
                patch.object(page, "_prompt_directory_prefix", return_value="DISABLED"),
                patch("app.ui.merge_page.MessageBox") as mb,
                patch("app.ui.merge_page.InfoBar.success") as toast_ok,
            ):
                mb.return_value.exec.return_value = True
                page._on_remove_directory_prefix()
                _wait_task(page)

            toast_ok.assert_called_once()
            self.assertTrue((root / "OutfitA").is_dir())
            self.assertFalse((root / "DISABLEDOutfitA").exists())

    def test_validation_preview_toggle_drop_i18n_and_no_orphan_windows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_outfit(root / "OutfitA", "Hero.ini", body_hash="11111111")

            baseline_top_levels = {
                w for w in _APP.topLevelWidgets() if w.isVisible()
            }
            page = self._track(MergePage())
            page.show()
            _flush_qt()

            # 拖入目录
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(str(root))])
            ev = QDropEvent(
                QPointF(10, 10),
                Qt.DropAction.CopyAction,
                mime,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            page.dropEvent(ev)
            _flush_qt()
            self.assertEqual(page._root, root.resolve())

            # 清空角色名 -> 预览报错且禁用「应用合并」
            page.edit_character.setText("")
            _flush_qt()
            self.assertIsNotNone(page.current_preview())
            self.assertFalse(page.current_preview().valid)
            self.assertFalse(page.btn_apply.isEnabled())
            page.edit_character.setText("Hero")
            _flush_qt()
            self.assertTrue(page.btn_apply.isEnabled())

            # 折叠/展开变更预览卡片（非互斥开关，允许关闭/再开）
            page.btn_toggle_preview.click()
            _flush_qt()
            self.assertTrue(page.preview_card.isHidden())
            page.btn_toggle_preview.click()
            _flush_qt()
            self.assertFalse(page.preview_card.isHidden())

            # 互斥切换按钮组（筛选胶囊、预览页签、单元 3 态）重复点击已激活项不得取消高亮
            self.assertTrue(page.btn_filter_all.isChecked())
            page.btn_filter_all.click()
            _flush_qt()
            self.assertTrue(page.btn_filter_all.isChecked())

            self.assertTrue(page.btn_tab_plan.isChecked())
            page.btn_tab_plan.click()
            _flush_qt()
            self.assertTrue(page.btn_tab_plan.isChecked())

            unit_id = page.inspection().units[0].id
            seg_switch = page._unit_controls[unit_id].button("switch")
            self.assertIsNotNone(seg_switch)
            assert seg_switch is not None
            self.assertTrue(seg_switch.isChecked())
            seg_switch.click()
            _flush_qt()
            self.assertTrue(page._unit_controls[unit_id].button("switch").isChecked())

            # 实时切换语言刷新所有静态与动态文案
            i18n._translation = _DictTranslations({
                "选择目录": "Select Folder",
                "应用合并": "Apply Merge",
                "Mod 单元": "Mod Units",
                "全部": "All",
                "切换": "Switch",
                "禁用": "Disable",
                "常驻": "Standalone",
            })
            i18n.language_changed.emit("en_US")
            _flush_qt()
            self.assertEqual(page.btn_folder.text(), "Select Folder")
            self.assertEqual(page.btn_apply.text(), "Apply Merge")
            self.assertEqual(page.lbl_units_title.text(), "Mod Units")
            self.assertEqual(page.btn_filter_all.text(), "All")

            # 反复重绘与关闭后不得产生额外空白顶层窗口
            for _ in range(3):
                page._render_all()
                _flush_qt()
            extra_top_levels = [
                w for w in _APP.topLevelWidgets()
                if w is not page and w.isVisible() and w not in baseline_top_levels
            ]
            self.assertEqual(extra_top_levels, [])


if __name__ == "__main__":
    unittest.main()
