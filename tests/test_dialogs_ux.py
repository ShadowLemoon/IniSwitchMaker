from __future__ import annotations

import gettext
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, QUrl, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication, QHBoxLayout, QWidget
from qfluentwidgets import BodyLabel, CaptionLabel, FluentIcon, ScrollArea, Theme, qconfig, setTheme

from app.core import project, rollback
from app.core.ini_parser import parse_ini
from app.core.migrator import MigrationCandidate, MigrationChange, member_key
from app.i18n.core import i18n
from app.models import DrawIndexedMember, FixedGroup, Group, StageSlot
from app.models.texture import ColorGroup
from app.ui.color_matrix import ColorMatrix, _resource_short_name
from app.ui.migration_dialog import MigrationMappingDialog, format_vertex_delta
from app.ui.project_history_dialog import ProjectHistoryDialog, format_game_name
from app.ui.resource_manager import ResourceManager, _preview_pool, suggest_resource_name
from app.ui.rollback_history_dialog import RollbackHistoryDialog
from app.ui.simple_skip_dialog import SimpleSkipEditDialog
from app.ui.state import AppState
from app.ui.texture_pool import TexturePool

_APP = QApplication.instance() or QApplication([])

_TEXTURE_FIXTURE = """\
[Constants]
global $active0 = 0

[TextureOverrideBody]
hash = 11111111
$active0 = 1
; Body (100)
drawindexed = 0, 100, 0
ps-t0 = ResourceDefault
; ps-t1 = ResourceAlt

[TextureOverrideMapA]
hash = ABCDEF12
this = ResourceDefault

[TextureOverrideMapB]
hash = ABCDEF12
this = ResourceDefault

[TextureOverrideConflictA]
hash = 22223333
this = ResourceDefault

[TextureOverrideConflictB]
hash = 22223333
this = ResourceRed

[TextureOverrideReadonly]
hash = 44445555
if $flag == 1
    this = ResourceDefault
endif

[ResourceDefault]
filename = default.dds

[ResourceRed]
filename = red.png

[ResourceAlt]
filename = alt.dds
"""


class _DictTranslations(gettext.NullTranslations):
    def __init__(self, mapping: dict[str, str]) -> None:
        super().__init__()
        self._mapping = mapping

    def gettext(self, message: str) -> str:
        return self._mapping.get(message, message)


def _flush_qt() -> None:
    _APP.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _APP.processEvents()


class DialogsAndTextureUxTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ini_path = self.root / "demo.ini"
        self.ini_path.write_text(_TEXTURE_FIXTURE, encoding="utf-8", newline="")
        self.parent = QWidget()
        self.parent.resize(1200, 800)
        self.parent.show()
        self._orig_translation = i18n._translation
        self._orig_locale = i18n._current

    def tearDown(self) -> None:
        _preview_pool().waitForDone()
        i18n._translation = self._orig_translation
        i18n._current = self._orig_locale
        self.parent.close()
        self.parent.deleteLater()
        _flush_qt()

    def _make_state_with_color_group(self) -> AppState:
        state = AppState()
        state.set_document(parse_ini(self.ini_path))
        state.add_color_group(ColorGroup("换色 1", "VK_UP", "$switch1"))
        return state

    # ---- 1. Live i18n retranslation across TexturePool, ColorMatrix, ResourceManager ----

    def test_live_retranslation_texture_pool_color_matrix_resource_manager(self) -> None:
        state = self._make_state_with_color_group()
        doc = state.document()
        assert doc is not None
        hash_slot = next(s for s in doc.texture_slots if s.kind == "hash" and not s.reason and len(s.defaults) == 1)
        state.add_texture_slot(hash_slot.id)
        group = state.current_color_group()
        assert group is not None
        group.stages.append({})
        state.notify_group_mutated()

        pool = TexturePool(state, self.parent)
        matrix = ColorMatrix(state, self.parent)
        with patch("app.ui.resource_manager._preview_pool"):
            res_mgr = ResourceManager(
                state,
                self.parent,
                choose=True,
                current="ResourceDefault",
                allow_inherit=True,
            )

        # Collapse hash category before language switch to verify fold preservation
        hash_top = next(
            pool.tree.topLevelItem(i)
            for i in range(pool.tree.topLevelItemCount())
            if pool.tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole + 1) == "__hash__"
        )
        hash_top.setExpanded(False)

        translations = {
            "贴图池": "Texture Pool",
            "管理资源": "Manage Resources",
            "重新读取来源": "Reload Sources",
            "搜索槽名、来源、hash 或资源": "Search slots",
            "全部收起": "Collapse All",
            "全部展开": "Expand All",
            "独立 hash 槽": "Hash Slots",
            "默认档可改图；其他档未单独选图时沿用默认。": "Default hint EN",
            "添加档位": "Add Stage",
            "默认": "Default",
            "档 {n}": "Stage {n}",
            "沿用默认 ({name})": "Inherit ({name})",
            "选择资源": "Choose Resource",
            "搜索名称或路径": "Search resources",
            "登记 Resource": "Register Resource",
            "编辑": "Edit",
            "移除登记": "Remove Entry",
            "忽略 Alpha（显示 RGB）": "Ignore Alpha (RGB)",
            "改为沿用默认": "Use Default",
            "取消": "Cancel",
            "使用": "Use",
            "全部": "All",
            "已引用": "Referenced",
            "未引用": "Unreferenced",
            "有问题": "Problems",
            "适应": "Fit",
            "滚轮缩放 · 拖拽平移 · 双击适应窗口": "Wheel zoom · Drag pan · Double-click fit",
        }
        i18n._translation = _DictTranslations(translations)
        i18n.language_changed.emit("en_US")
        _APP.processEvents()

        # TexturePool assertions
        self.assertEqual(pool.title.text(), "Texture Pool")
        self.assertEqual(pool.btn_manage.text(), "Manage Resources")
        self.assertEqual(pool.btn_refresh.text(), "Reload Sources")
        self.assertEqual(pool.search.placeholderText(), "Search slots")
        self.assertEqual(pool.btn_collapse_all.text(), "Collapse All")
        self.assertEqual(pool.btn_expand_all.text(), "Expand All")
        retranslated_hash_top = next(
            pool.tree.topLevelItem(i)
            for i in range(pool.tree.topLevelItemCount())
            if pool.tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole + 1) == "__hash__"
        )
        self.assertIn("Hash Slots", retranslated_hash_top.text(0))
        self.assertFalse(retranslated_hash_top.isExpanded())

        # ColorMatrix assertions
        self.assertEqual(matrix.hint.text(), "Default hint EN")
        self.assertEqual(matrix.add_button.text(), "Add Stage")
        self.assertEqual(matrix.table.horizontalHeaderItem(0).text(), "Default")
        self.assertEqual(matrix.table.horizontalHeaderItem(1).text(), "Stage 1")
        self.assertIn("Inherit (Default)", matrix.table.item(0, 1).text())

        # ResourceManager assertions
        self.assertEqual(res_mgr.windowTitle(), "Choose Resource")
        self.assertEqual(res_mgr.title_label.text(), "Choose Resource")
        self.assertEqual(res_mgr.search.placeholderText(), "Search resources")
        self.assertEqual(res_mgr.filter.itemText(0), "All")
        self.assertEqual(res_mgr.filter.itemText(3), "Problems")
        self.assertEqual(res_mgr.btn_register.text(), "Register Resource")
        self.assertEqual(res_mgr.btn_edit.text(), "Edit")
        self.assertEqual(res_mgr.btn_remove.text(), "Remove Entry")
        self.assertEqual(res_mgr.ignore_alpha.text(), "Ignore Alpha (RGB)")
        self.assertEqual(res_mgr.btn_inherit.text(), "Use Default")
        self.assertEqual(res_mgr.btn_close.text(), "Cancel")
        self.assertEqual(res_mgr.use_button.text(), "Use")
        self.assertEqual(res_mgr.btn_zoom_fit.text(), "Fit")
        self.assertEqual(res_mgr.image.toolTip(), "Wheel zoom · Drag pan · Double-click fit")

        res_mgr.reject()
        res_mgr.deleteLater()
        pool.deleteLater()
        matrix.deleteLater()
        _flush_qt()

    # ---- 2. TexturePool layout, fold order, no-op refresh toast, semantic tags ----

    def test_texture_pool_layout_fold_order_noop_refresh_and_semantic_badges(self) -> None:
        state = self._make_state_with_color_group()
        pool = TexturePool(state, self.parent)

        # Manage + Refresh merged into one horizontal row; Collapse before Expand
        root_layout = pool.layout()
        hboxes = [
            root_layout.itemAt(i).layout()
            for i in range(root_layout.count())
            if isinstance(root_layout.itemAt(i).layout(), QHBoxLayout)
        ]
        self.assertGreaterEqual(len(hboxes), 2)
        action_widgets = [hboxes[0].itemAt(i).widget() for i in range(hboxes[0].count())]
        self.assertEqual(action_widgets, [pool.btn_manage, pool.btn_refresh])
        fold_widgets = [hboxes[1].itemAt(i).widget() for i in range(hboxes[1].count())]
        self.assertEqual(fold_widgets, [pool.btn_collapse_all, pool.btn_expand_all])

        # Refresh with no disk change shows InfoBar.info("已是最新")
        emitted = []
        pool.refresh_requested.connect(lambda: emitted.append(True))
        with patch("app.ui.texture_pool.InfoBar.info") as info_mock:
            pool.btn_refresh.click()
        self.assertEqual(len(emitted), 1)
        info_mock.assert_called_once()
        self.assertIn("已是最新", info_mock.call_args.kwargs.get("title", ""))

        # Refresh when disk file DID change does NOT show "已是最新"
        self.ini_path.write_text(_TEXTURE_FIXTURE + "\n; edited\n", encoding="utf-8", newline="")
        with patch("app.ui.texture_pool.InfoBar.info") as info_mock:
            pool.btn_refresh.click()
        self.assertEqual(len(emitted), 2)
        info_mock.assert_not_called()

        # Verify semantic badges & coloring across slot types
        items_by_id = {}
        for i in range(pool.tree.topLevelItemCount()):
            top = pool.tree.topLevelItem(i)
            for j in range(top.childCount()):
                child = top.child(j)
                items_by_id[child.data(0, Qt.ItemDataRole.UserRole)] = child

        merged_item = items_by_id["hash:abcdef12"]
        self.assertIn("合并 2 来源", merged_item.text(0))
        self.assertNotEqual(merged_item.foreground(0).color(), QColor())

        conflict_item = items_by_id["hash:22223333"]
        self.assertIn("默认冲突", conflict_item.text(0))
        self.assertNotEqual(conflict_item.foreground(0).color(), QColor())

        readonly_item = items_by_id["hash:44445555"]
        self.assertIn("只读", readonly_item.text(0))
        self.assertNotEqual(readonly_item.foreground(0).color(), QColor())

        commented_item = items_by_id["textureoverridebody:ps-t1"]
        self.assertIn("未生效", commented_item.text(0))
        self.assertNotEqual(commented_item.foreground(0).color(), QColor())

        # Owned slot shows group badge; source change after takeover adds "来源变化" badge
        state.add_texture_slot("hash:abcdef12")
        items_after_add = {}
        for i in range(pool.tree.topLevelItemCount()):
            top = pool.tree.topLevelItem(i)
            for j in range(top.childCount()):
                child = top.child(j)
                items_after_add[child.data(0, Qt.ItemDataRole.UserRole)] = child
        owned_item = items_after_add["hash:abcdef12"]
        self.assertIn("已加入：换色 1", owned_item.text(0))

        self.ini_path.write_text(
            _TEXTURE_FIXTURE.replace(
                "[TextureOverrideMapA]\nhash = ABCDEF12\nthis = ResourceDefault",
                "[TextureOverrideMapA]\nhash = ABCDEF12\nthis = ResourceRed",
            ),
            encoding="utf-8",
            newline="",
        )
        state.replace_document(parse_ini(self.ini_path))
        items_after_change = {}
        for i in range(pool.tree.topLevelItemCount()):
            top = pool.tree.topLevelItem(i)
            for j in range(top.childCount()):
                child = top.child(j)
                items_after_change[child.data(0, Qt.ItemDataRole.UserRole)] = child
        changed_item = items_after_change["hash:abcdef12"]
        self.assertIn("来源变化", changed_item.text(0))
        self.assertIn("已发生变化", changed_item.toolTip(0))

        pool.deleteLater()
        _flush_qt()

    # ---- 3. ColorMatrix inherited resource display, missing/error indicators, arrow icons ----

    def test_color_matrix_inherited_display_semantic_errors_and_menu_icons(self) -> None:
        (self.root / "default.dds").write_bytes(b"DDS ")
        (self.root / "red.png").write_bytes(b"broken")
        state = self._make_state_with_color_group()
        doc = state.document()
        assert doc is not None
        slot_id = "hash:abcdef12"
        state.add_texture_slot(slot_id)
        group = state.current_color_group()
        assert group is not None
        # Stage 0: ResourceDefault (exists on disk -> healthy)
        # Stage 1: inherited from stage 0 (healthy -> dimmed + italic + "沿用默认 (Default)")
        # Stage 2: ResourceMissingDecl (missing declaration -> red)
        # Stage 3: ResourceAlt (file missing on disk -> amber)
        # Stage 4: ResourceRed (preview error -> red/amber)
        group.stages.extend([
            {},
            {slot_id: "ResourceMissingDecl"},
            {slot_id: "ResourceAlt"},
            {slot_id: "ResourceRed"},
        ])
        state.resource_preview_errors()[self.root / "red.png"] = "读取失败：损坏图片"
        state.notify_group_mutated()

        matrix = ColorMatrix(state, self.parent)
        self.assertTrue(matrix.table.property("isBorderVisible"))
        self.assertTrue(matrix.table.showGrid())
        self.assertEqual(_resource_short_name("ResourceDefault"), "Default")
        self.assertEqual(_resource_short_name("Resource"), "Resource")

        # Inherited cell shows effective resource short name, dimmed & italic
        inherit_item = matrix.table.item(0, 1)
        self.assertEqual(inherit_item.text(), "沿用默认 (Default)")
        self.assertTrue(inherit_item.font().italic())
        self.assertIn("ResourceDefault", inherit_item.toolTip())

        # Changing column 0 default updates inherited cell short name live
        state.set_texture_resource(slot_id, 0, "ResourceRed")
        self.assertIn("沿用默认 (Red)", matrix.table.item(0, 1).text())
        state.set_texture_resource(slot_id, 0, "ResourceDefault")

        # Missing declaration -> red fg + tinted bg + rich tooltip
        missing_decl = matrix.table.item(0, 2)
        self.assertIn("声明缺失", missing_decl.text())
        self.assertIn("资源声明缺失", missing_decl.toolTip())
        self.assertGreater(missing_decl.background().color().alpha(), 0)

        # Missing file -> amber fg + tinted bg + rich tooltip
        missing_file = matrix.table.item(0, 3)
        self.assertIn("文件未见", missing_file.text())
        self.assertIn("文件未见", missing_file.toolTip())
        self.assertGreater(missing_file.background().color().alpha(), 0)

        # Preview error -> colored + rich tooltip
        preview_err = matrix.table.item(0, 4)
        self.assertIn("读取失败", preview_err.text())
        self.assertIn("预览异常", preview_err.toolTip())
        self.assertGreater(preview_err.background().color().alpha(), 0)

        # Column move menu uses LEFT_ARROW / RIGHT_ARROW icons
        captured_menus = []
        with patch("app.ui.color_matrix.RoundMenu.exec", lambda menu, *_a, **_kw: captured_menus.append(menu)):
            x = matrix.table.horizontalHeader().sectionViewportPosition(2) + 5
            matrix._stage_menu(QPoint(x, 5))
        self.assertEqual(len(captured_menus), 1)
        actions = captured_menus[0].actions()
        self.assertEqual([a.text() for a in actions[:2]], ["左移", "右移"])
        self.assertFalse(actions[0].icon().isNull())
        self.assertFalse(actions[1].icon().isNull())

        matrix.deleteLater()
        _flush_qt()

    # ---- 4. ResourceManager auto-suggest, bounded details scroll, signal cleanup ----

    def test_resource_manager_autosuggest_bounded_details_and_signal_cleanup(self) -> None:
        self.assertEqual(suggest_resource_name("Body Diffuse (Red).dds"), "ResourceBody_Diffuse_Red")
        self.assertEqual(suggest_resource_name("ResourceRed.png"), "ResourceRed")
        self.assertEqual(suggest_resource_name("alt_01.dds"), "Resourcealt_01")
        self.assertEqual(suggest_resource_name("###.png"), "")

        state = self._make_state_with_color_group()
        with patch("app.ui.resource_manager._preview_pool"):
            dialog = ResourceManager(state, self.parent, current="ResourceDefault")

        # Details live inside a bounded ScrollArea so 40+ references never crush image view
        self.assertIsInstance(dialog.details_scroll, ScrollArea)
        self.assertLessEqual(dialog.details_scroll.maximumHeight(), 160)
        long_refs = [f"换色组 {i} / 槽 {i} / 档 {i}" for i in range(45)]
        with patch.object(state, "resource_references", return_value=long_refs):
            dialog._update_details_text(dialog._current())
        dialog.show()
        _APP.processEvents()
        self.assertLessEqual(dialog.details_scroll.height(), 160)
        self.assertGreaterEqual(dialog.image.height(), 240)

        # Form auto-suggests Resource<Stem> when name is empty, preserves when non-empty
        form = dialog._create_resource_form()
        self.assertIsInstance(form.name_label, BodyLabel)
        self.assertIsInstance(form.path_label, BodyLabel)
        self.assertIsInstance(form.error_label, CaptionLabel)
        self.assertFalse(form.error_label.isVisible())

        sample_img = self.root / "Textures" / "Body Diffuse (Blue).dds"
        sample_img.parent.mkdir(parents=True, exist_ok=True)
        sample_img.write_bytes(b"DDS ")

        self.assertTrue(form.apply_selected_file(sample_img))
        self.assertEqual(form.name_edit.text(), "ResourceBody_Diffuse_Blue")
        self.assertEqual(Path(form.path_edit.text()), Path("Textures/Body Diffuse (Blue).dds"))

        # Does NOT overwrite already-filled name
        form.name_edit.setText("ResourceCustomKeep")
        other_img = self.root / "Textures" / "Another.png"
        other_img.write_bytes(b"PNG")
        self.assertTrue(form.apply_selected_file(other_img))
        self.assertEqual(form.name_edit.text(), "ResourceCustomKeep")

        # Inline red error label shown when validation fails (invalid path)
        form.path_edit.setText("not_an_image.txt")
        self.assertFalse(form.validate())
        self.assertFalse(form.error_label.isHidden())
        self.assertTrue(bool(form.error_label.text()))
        self.assertIn("color:", form.error_label.styleSheet())
        form.reject()
        form.deleteLater()

        # Closing dialog disconnects themeChanged & language_changed (no zombie callbacks)
        theme_calls = []
        i18n_calls = []
        dialog.reject()
        with (
            patch.object(dialog, "_on_theme_changed", side_effect=lambda *a: theme_calls.append(a)),
            patch.object(dialog, "retranslate_ui", side_effect=lambda *a: i18n_calls.append(a)),
        ):
            setTheme(Theme.DARK, save=False)
            setTheme(Theme.LIGHT, save=False)
            i18n.language_changed.emit("zh_CN")
        self.assertEqual(theme_calls, [])
        self.assertEqual(i18n_calls, [])

        dialog.deleteLater()
        _flush_qt()

    # ---- 5. ProjectHistoryDialog delete confirmation, localized game names, search, selection ----

    def test_project_history_dialog_ux_features(self) -> None:
        self.assertEqual(format_game_name("hsr"), "崩坏：星穹铁道")
        self.assertEqual(format_game_name("gi"), "原神")
        self.assertEqual(format_game_name("zzz"), "绝区零")
        self.assertEqual(format_game_name("auto"), "自动识别")

        old_root = project._PROJECT_ROOT_DEFAULT
        project._PROJECT_ROOT_DEFAULT = self.root / "proj_store"
        self.addCleanup(setattr, project, "_PROJECT_ROOT_DEFAULT", old_root)

        existing_ini = self.root / "mods" / "Castorice.ini"
        existing_ini.parent.mkdir(parents=True, exist_ok=True)
        existing_ini.write_text("[TextureOverrideBody]\n", encoding="utf-8")
        missing_ini = self.root / "mods" / "MissingEllen.ini"

        p_existing = project.save_project(existing_ini, "fp1", [], game="hsr")
        p_missing = project.save_project(missing_ini, "fp2", [], game="zzz")

        dialog = ProjectHistoryDialog(self.parent)
        self.assertEqual(dialog.table.rowCount(), 2)

        # Localized game names shown (not raw codes)
        games = {dialog.table.item(r, 1).text() for r in range(dialog.table.rowCount())}
        self.assertEqual(games, {"崩坏：星穹铁道", "绝区零"})

        # Initially nothing selected -> all row-dependent buttons disabled
        self.assertFalse(dialog.yesButton.isEnabled())
        self.assertFalse(dialog.btn_delete.isEnabled())
        self.assertFalse(dialog.btn_repoint.isEnabled())

        # Selecting existing source row -> open & delete enabled, repoint disabled
        existing_row = next(r for r, e in enumerate(dialog._entries) if e.file_path == p_existing)
        dialog.table.selectRow(existing_row)
        _APP.processEvents()
        self.assertTrue(dialog.yesButton.isEnabled())
        self.assertTrue(dialog.btn_delete.isEnabled())
        self.assertFalse(dialog.btn_repoint.isEnabled())

        # Selecting missing source row -> open disabled, delete & repoint enabled
        missing_row = next(r for r, e in enumerate(dialog._entries) if e.file_path == p_missing)
        dialog.table.selectRow(missing_row)
        _APP.processEvents()
        self.assertFalse(dialog.yesButton.isEnabled())
        self.assertTrue(dialog.btn_delete.isEnabled())
        self.assertTrue(dialog.btn_repoint.isEnabled())

        # Search filter box filters by name / path / localized game
        dialog.search.setText("Castorice")
        self.assertEqual(dialog.table.rowCount(), 1)
        self.assertEqual(dialog._entries[0].file_path, p_existing)
        self.assertIn("1/2", dialog.hint.text())

        dialog.search.setText("绝区零")
        self.assertEqual(dialog.table.rowCount(), 1)
        self.assertEqual(dialog._entries[0].file_path, p_missing)

        dialog.search.clear()
        self.assertEqual(dialog.table.rowCount(), 2)

        # Delete confirmation guard: Cancel preserves file, Confirm deletes file
        dialog.table.selectRow(0)
        target_path = dialog._current_entry().file_path
        with patch("app.ui.project_history_dialog.MessageBox.exec", return_value=0):
            dialog._on_delete()
        self.assertTrue(target_path.is_file())
        self.assertEqual(dialog.table.rowCount(), 2)

        with patch("app.ui.project_history_dialog.MessageBox.exec", return_value=1):
            dialog._on_delete()
        self.assertFalse(target_path.is_file())
        self.assertEqual(dialog.table.rowCount(), 1)

        dialog.reject()
        dialog.deleteLater()
        _flush_qt()

    # ---- 6. SimpleSkipEditDialog inline validation without closing ----

    def test_simple_skip_dialog_inline_validation_and_rule_hint(self) -> None:
        def custom_validator(section: str, _hash: str) -> str | None:
            if section == "TextureOverrideDup":
                return "Section 名与另一个简单跳过项重复。"
            return None

        dialog = SimpleSkipEditDialog(
            self.parent,
            "TextureOverride",
            "",
            validator=custom_validator,
        )
        dialog.show()
        _APP.processEvents()
        self.assertIn("TextureOverride", dialog.rule_hint.text())
        self.assertIn("勾选即显示", dialog.rule_hint.text())
        self.assertTrue(dialog.error_label.isHidden())

        # Empty suffix -> clicking yesButton must NOT accept/close; shows inline error
        with patch.object(dialog, "accept", wraps=dialog.accept) as accept_mock:
            dialog.yesButton.click()
            accept_mock.assert_not_called()
            self.assertTrue(dialog.error_label.isVisible())
            self.assertIn("后缀", dialog.error_label.text())
            self.assertIn("color:", dialog.error_label.styleSheet())

            # Typing clears error; empty hash still blocks without closing
            dialog.edit_section.setText("WeaponIB")
            self.assertTrue(dialog.error_label.isHidden())
            dialog.yesButton.click()
            accept_mock.assert_not_called()
            self.assertTrue(dialog.error_label.isVisible())
            self.assertIn("Hash", dialog.error_label.text())

            # Custom duplicate validator blocks inline without closing
            dialog.edit_section.setText("Dup")
            dialog.edit_hash.setText("a1b2c3d4")
            dialog.yesButton.click()
            accept_mock.assert_not_called()
            self.assertTrue(dialog.error_label.isVisible())
            self.assertIn("重复", dialog.error_label.text())

            # Valid values pass validate() and accept dialog
            dialog.edit_section.setText("WeaponIB")
            dialog.yesButton.click()
            accept_mock.assert_called_once()
        self.assertEqual(dialog.values(), ("TextureOverrideWeaponIB", "a1b2c3d4"))

        dialog.deleteLater()
        _flush_qt()

    # ---- 7. MigrationMappingDialog vertex delta, affected groups, scrollable unavailable ----

    def test_migration_dialog_vertex_delta_affected_groups_and_scrollable_unavailable(self) -> None:
        self.assertEqual(format_vertex_delta(351, 368), "351 → 368 (+17)")
        self.assertEqual(format_vertex_delta(368, 351), "368 → 351 (-17)")

        old_member = DrawIndexedMember("TextureOverrideBody", "腿部 (351)", "0, 351, 0")
        cand_a = DrawIndexedMember("TextureOverrideBody", "腿部 (368)", "0, 368, 0")
        cand_b = DrawIndexedMember("TextureOverrideBody", "腿部 (340)", "0, 340, 0")
        change = MigrationChange(
            old_member=old_member,
            old_vertex_count=351,
            candidates=(
                MigrationCandidate(cand_a, 368),
                MigrationCandidate(cand_b, 340),
            ),
        )
        parent_group = Group(
            name="鞋",
            key="VK_UP",
            slots=[StageSlot(var="$shoes", members=[old_member], stages=[[0]])],
            children=[
                Group(
                    name="腿部切换",
                    key="VK_DOWN",
                    slots=[StageSlot(parent_slot=0, parent_stage=0, var="$legs", members=[old_member], stages=[[0]])],
                )
            ],
        )
        unavailable = {
            ("TextureOverrideBody", f"缺失部位{i} (100)", f"0, 100, {i}")
            for i in range(25)
        }

        dialog = MigrationMappingDialog(
            [change],
            unavailable=unavailable,
            parent=self.parent,
            groups=[parent_group],
            fixed_group=FixedGroup(),
        )
        dialog.show()
        _APP.processEvents()
        # Scrollable unavailable area capped so 25 missing parts never overflow screen
        self.assertIsInstance(dialog.unavailable_scroll, ScrollArea)
        self.assertTrue(dialog.unavailable_scroll.isVisible())
        self.assertLessEqual(dialog.unavailable_scroll.maximumHeight(), 140)
        self.assertLessEqual(dialog.unavailable_scroll.height(), 140)
        self.assertIn("25", dialog.unavailable_hint.text())

        # Affected group names displayed
        self.assertTrue(dialog._group_labels[0].isVisible())
        self.assertIn("鞋", dialog._group_labels[0].text())
        self.assertIn("腿部切换", dialog._group_labels[0].text())

        # Combo items & live delta label highlight old -> new vertex delta
        self.assertIn("351 → 368 (+17)", dialog._combos[0].itemText(1))
        self.assertIn("351 → 340 (-11)", dialog._combos[0].itemText(2))
        self.assertIn("不迁移", dialog._delta_labels[0].text())

        dialog._combos[0].setCurrentIndex(1)
        self.assertIn("351 → 368 (+17)", dialog._delta_labels[0].text())
        dialog._combos[0].setCurrentIndex(2)
        self.assertIn("351 → 340 (-11)", dialog._delta_labels[0].text())

        dialog._try_accept()
        self.assertEqual(dialog.choices(), {member_key(old_member): cand_b})

        dialog.deleteLater()
        _flush_qt()

    # ---- 8. RollbackHistoryDialog preview drawer and open folder button ----

    def test_rollback_history_dialog_preview_and_open_folder(self) -> None:
        old_root = rollback._PROJECT_ROOT_DEFAULT
        rollback._PROJECT_ROOT_DEFAULT = self.root / "rb_store"
        self.addCleanup(setattr, rollback, "_PROJECT_ROOT_DEFAULT", old_root)

        src = self.root / "mod" / "Hyacine.ini"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text("[Constants]\nglobal $active = 0\n", encoding="utf-8")

        # When no rollback points exist yet, open folder informs user instead of failing
        empty_dialog = RollbackHistoryDialog(src, self.parent)
        self.assertFalse(empty_dialog.btn_preview.isEnabled())
        self.assertFalse(empty_dialog.yesButton.isEnabled())
        with (
            patch("app.ui.rollback_history_dialog.QDesktopServices.openUrl") as open_url,
            patch("app.ui.rollback_history_dialog.InfoBar.info") as info_mock,
        ):
            empty_dialog.btn_open_dir.click()
        open_url.assert_not_called()
        info_mock.assert_called_once()
        empty_dialog.reject()
        empty_dialog.deleteLater()

        # Create two rollback points and modify current disk INI
        first = rollback.create_rollback_point(src, "before_save")
        src.write_text("[Constants]\nglobal $active = 0\n[KeySwitch]\nkey = VK_UP\n", encoding="utf-8")
        second = rollback.create_rollback_point(src, "before_save")
        src.write_text("[Constants]\nglobal $active = 1\n", encoding="utf-8")

        dialog = RollbackHistoryDialog(src, self.parent)
        dialog.show()
        _APP.processEvents()
        self.assertEqual(dialog.table.rowCount(), 2)
        self.assertFalse(dialog.btn_preview.isEnabled())
        self.assertFalse(dialog.preview_container.isVisible())

        # Select newest entry (row 0 -> second) and open preview drawer
        dialog.table.selectRow(0)
        _APP.processEvents()
        self.assertTrue(dialog.btn_preview.isEnabled())
        self.assertTrue(dialog.yesButton.isEnabled())

        dialog.btn_preview.click()
        self.assertTrue(dialog.preview_container.isVisible())
        self.assertTrue(dialog.preview_edit.isReadOnly())
        self.assertIn("[KeySwitch]", dialog.preview_edit.toPlainText())
        self.assertIn(second.ini_path.name, dialog.preview_summary.text())
        self.assertIn("2 个节", dialog.preview_summary.text())

        # Switching selected row updates preview live to older snapshot (first)
        dialog.table.selectRow(1)
        _APP.processEvents()
        self.assertNotIn("[KeySwitch]", dialog.preview_edit.toPlainText())
        self.assertIn(first.ini_path.name, dialog.preview_summary.text())

        # Open rollback folder invokes QDesktopServices.openUrl with exact rollback dir
        with patch("app.ui.rollback_history_dialog.QDesktopServices.openUrl", return_value=True) as open_url:
            dialog.btn_open_dir.click()
        open_url.assert_called_once_with(QUrl.fromLocalFile(str(first.ini_path.parent)))

        dialog.reject()
        dialog.deleteLater()
        _flush_qt()

    # ---- 9. ResourceManager interactive zoom/pan preview canvas ----

    def test_resource_preview_zoom_pan_alpha_preserve_and_controls(self) -> None:
        state = self._make_state_with_color_group()
        with patch("app.ui.resource_manager._preview_pool"):
            dialog = ResourceManager(state, self.parent, current="ResourceDefault")
        dialog.show()
        _APP.processEvents()

        view = dialog.image
        # Null-image safety: buttons disabled, wheel/drag/dblclick/buttons do not crash
        self.assertFalse(view.has_image())
        self.assertFalse(dialog.btn_zoom_in.isEnabled())
        self.assertFalse(dialog.btn_zoom_out.isEnabled())
        self.assertFalse(dialog.btn_zoom_actual.isEnabled())
        self.assertFalse(dialog.btn_zoom_fit.isEnabled())
        self.assertEqual(dialog.zoom_label.text(), "—")
        self.assertEqual(dialog.coords_label.text(), "")
        self.assertIsNone(view.map_display_to_image_coords(QPoint(10, 10)))

        null_wheel = QWheelEvent(
            QPointF(50, 50), QPointF(50, 50), QPoint(0, 0), QPoint(0, 120),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False,
        )
        _APP.sendEvent(view, null_wheel)
        view.zoom_in()
        view.zoom_out()
        view.zoom_actual()
        view.fit_to_window()

        # Feed a 512x512 RGBA + RGB preview pair (simulating a 1024x1024 original)
        rgba = QImage(512, 512, QImage.Format.Format_RGBA8888)
        rgba.fill(QColor(64, 128, 192, 128))
        rgb = QImage(512, 512, QImage.Format.Format_RGB888)
        rgb.fill(QColor(64, 128, 192))
        path = dialog._path(dialog._current())
        dialog._decoded(dialog._token, (rgba, rgb, "BC7", (1024, 1024)), "", path)
        _APP.processEvents()

        self.assertTrue(view.has_image())
        self.assertTrue(dialog.btn_zoom_in.isEnabled())
        self.assertTrue(dialog.btn_zoom_out.isEnabled())
        self.assertTrue(dialog.btn_zoom_actual.isEnabled())
        self.assertTrue(dialog.btn_zoom_fit.isEnabled())

        fit_scale = view.scale_factor
        self.assertGreater(fit_scale, 0.0)
        self.assertEqual(dialog.zoom_label.text(), f"{round(fit_scale * 100)}%")

        # 1:1 button sets scale to 100% and centers image
        dialog.btn_zoom_actual.click()
        self.assertAlmostEqual(view.scale_factor, 1.0, places=6)
        self.assertEqual(dialog.zoom_label.text(), "100%")

        # Cursor-anchored mouse wheel zoom in (x1.15) pins pixel under cursor
        view.set_zoom(2.0)  # scaled 1024x1024 > viewport -> unconstrained interior anchor
        view.image_offset = view._limit_image_bounds(QPointF(-150.0, -120.0))
        anchor = QPointF(view.width() * 0.4, view.height() * 0.4)
        before_img_x = (anchor.x() - view.image_offset.x()) / view.scale_factor
        before_img_y = (anchor.y() - view.image_offset.y()) / view.scale_factor

        wheel_in = QWheelEvent(
            anchor, anchor, QPoint(0, 0), QPoint(0, 120),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False,
        )
        _APP.sendEvent(view, wheel_in)
        self.assertAlmostEqual(view.scale_factor, 2.0 * 1.15, places=5)
        after_img_x = (anchor.x() - view.image_offset.x()) / view.scale_factor
        after_img_y = (anchor.y() - view.image_offset.y()) / view.scale_factor
        self.assertAlmostEqual(after_img_x, before_img_x, delta=1.0)
        self.assertAlmostEqual(after_img_y, before_img_y, delta=1.0)

        # Hover coordinate mapping (maps 512x512 preview proportionally to 1024x1024 original)
        mapped = view.map_display_to_image_coords(anchor)
        self.assertIsNotNone(mapped)
        self.assertEqual(mapped.x(), min(1023, int(int(after_img_x) * 1024 / 512)))
        self.assertEqual(mapped.y(), min(1023, int(int(after_img_y) * 1024 / 512)))
        self.assertEqual(dialog.coords_label.text(), f"{mapped.x()}, {mapped.y()}")

        # Wheel zoom out restores previous scale; clamp limits enforced
        wheel_out = QWheelEvent(
            anchor, anchor, QPoint(0, 0), QPoint(0, -120),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False,
        )
        _APP.sendEvent(view, wheel_out)
        self.assertAlmostEqual(view.scale_factor, 2.0, places=4)

        view.set_zoom(99.0)
        self.assertAlmostEqual(view.scale_factor, view.max_scale, places=6)
        view.set_zoom(0.001)
        self.assertAlmostEqual(view.scale_factor, view.min_scale, places=6)
        # When scaled <= viewport, bounds clamping centers cleanly
        expected_cx = (view.width() - 512 * view.min_scale) / 2.0
        expected_cy = (view.height() - 512 * view.min_scale) / 2.0
        self.assertAlmostEqual(view.image_offset.x(), expected_cx, places=2)
        self.assertAlmostEqual(view.image_offset.y(), expected_cy, places=2)
        # Outside image returns None
        self.assertIsNone(view.map_display_to_image_coords(QPoint(0, 0)))

        # Left-drag panning (threshold=5, ClosedHandCursor while dragging, bounds clamped)
        view.set_zoom(2.0)
        view.image_offset = view._limit_image_bounds(QPointF(-200.0, -200.0))
        start_offset = QPointF(view.image_offset)
        p0 = QPointF(100.0, 100.0)
        _APP.sendEvent(view, QMouseEvent(
            QEvent.Type.MouseButtonPress, p0, p0,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        ))
        # Tiny move below drag_threshold (3px < 5px) must NOT pan
        p_small = QPointF(102.0, 101.0)
        _APP.sendEvent(view, QMouseEvent(
            QEvent.Type.MouseMove, p_small, p_small,
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        ))
        self.assertEqual(view.image_offset, start_offset)
        # Real drag (40px, 30px) pans image and sets ClosedHandCursor
        p_drag = QPointF(140.0, 130.0)
        _APP.sendEvent(view, QMouseEvent(
            QEvent.Type.MouseMove, p_drag, p_drag,
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        ))
        self.assertEqual(view.cursor().shape(), Qt.CursorShape.ClosedHandCursor)
        self.assertAlmostEqual(view.image_offset.x(), start_offset.x() + 40.0, places=2)
        self.assertAlmostEqual(view.image_offset.y(), start_offset.y() + 30.0, places=2)
        # Huge drag clamps cleanly to flush top-left (0, 0)
        p_huge = QPointF(2000.0, 2000.0)
        _APP.sendEvent(view, QMouseEvent(
            QEvent.Type.MouseMove, p_huge, p_huge,
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        ))
        self.assertAlmostEqual(view.image_offset.x(), 0.0, places=2)
        self.assertAlmostEqual(view.image_offset.y(), 0.0, places=2)
        _APP.sendEvent(view, QMouseEvent(
            QEvent.Type.MouseButtonRelease, p_huge, p_huge,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        ))

        # Ctrl+Left-Drag also pans smoothly (OneDragon muscle memory)
        view.image_offset = view._limit_image_bounds(QPointF(-200.0, -200.0))
        ctrl_start = QPointF(view.image_offset)
        _APP.sendEvent(view, QMouseEvent(
            QEvent.Type.MouseButtonPress, p0, p0,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier,
        ))
        p_ctrl = QPointF(70.0, 80.0)
        _APP.sendEvent(view, QMouseEvent(
            QEvent.Type.MouseMove, p_ctrl, p_ctrl,
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier,
        ))
        self.assertAlmostEqual(view.image_offset.x(), ctrl_start.x() - 30.0, places=2)
        self.assertAlmostEqual(view.image_offset.y(), ctrl_start.y() - 20.0, places=2)
        _APP.sendEvent(view, QMouseEvent(
            QEvent.Type.MouseButtonRelease, p_ctrl, p_ctrl,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.ControlModifier,
        ))

        # Toggling 忽略 Alpha preserves exact zoom & pan offset (preserve_state=True)
        saved_scale = view.scale_factor
        saved_offset = QPointF(view.image_offset)
        dialog.ignore_alpha.click()
        self.assertTrue(dialog.ignore_alpha.isChecked())
        self.assertAlmostEqual(view.scale_factor, saved_scale, places=6)
        self.assertAlmostEqual(view.image_offset.x(), saved_offset.x(), places=2)
        self.assertAlmostEqual(view.image_offset.y(), saved_offset.y(), places=2)
        self.assertEqual(view.pixmap.toImage().pixelColor(0, 0).alpha(), 255)

        # + / - buttons zoom in & out
        before_btn_scale = view.scale_factor
        dialog.btn_zoom_in.click()
        self.assertAlmostEqual(view.scale_factor, before_btn_scale * 1.15, places=5)
        dialog.btn_zoom_out.click()
        self.assertAlmostEqual(view.scale_factor, before_btn_scale, places=4)

        # Double-click resets to centered fit-to-window
        _APP.sendEvent(view, QMouseEvent(
            QEvent.Type.MouseButtonDblClick, p0, p0,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        ))
        self.assertAlmostEqual(view.scale_factor, fit_scale, places=4)

        # Zoom in again, then click 适应 button -> resets to fit
        dialog.btn_zoom_actual.click()
        self.assertAlmostEqual(view.scale_factor, 1.0, places=6)
        dialog.btn_zoom_fit.click()
        self.assertAlmostEqual(view.scale_factor, fit_scale, places=4)

        # Switching to another resource resets zoom/pan state (preserve_state=False)
        view.set_zoom(3.0)
        dialog._refresh("ResourceRed")
        self.assertFalse(view.has_image())
        self.assertFalse(dialog.btn_zoom_in.isEnabled())
        other_img = QImage(256, 256, QImage.Format.Format_RGB888)
        other_img.fill(QColor(200, 50, 50))
        dialog._decoded(dialog._token, (other_img, other_img, "PNG", (256, 256)), "", dialog._path(dialog._current()))
        self.assertNotAlmostEqual(view.scale_factor, 3.0, places=2)

        dialog.reject()
        dialog.deleteLater()
        _flush_qt()


if __name__ == "__main__":
    unittest.main()
