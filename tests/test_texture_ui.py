from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QEvent, QMimeData, QModelIndex, QPoint, QPointF, QTimer, Qt
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QImage
from PySide6.QtWidgets import QApplication

from app.core.ini_parser import parse_ini
from app.core.ini_writer import render_full_ini
from app.core.project import load_texture_project
from app.core.texture_preview import decode_texture
from app.models import DrawIndexedMember, Group, StageSlot
from app.models.texture import ColorGroup, TextureProject
from app.ui.editor_page import EditorPage
from app.ui.resource_manager import ResourceManager, _preview_pool
from app.ui.state import AppState
from test_textures import FIXTURE

_APP = QApplication.instance() or QApplication([])


class TextureUiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "test.ini"
        self.path.write_text(FIXTURE, encoding="utf-8", newline="")
        self.state = AppState()
        self.state.set_document(parse_ini(self.path))
        self.page = EditorPage(self.state)
        self.page._loading = True
        self.page.resize(1450, 900)
        self.page.show()
        _APP.processEvents()

    def tearDown(self):
        _preview_pool().waitForDone()
        self.page._persist_timer.stop()
        self.page.close()
        self.page.deleteLater()
        _APP.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _APP.processEvents()

    def color(self):
        self.page.group_list._on_new_color()
        return self.state.current_color_group()

    def test_type_switch_and_default_inheritance(self):
        self.page.group_list._on_new()
        ordinary = self.state.current_group()
        g = self.color()
        self.assertEqual(self.page.pool_stack.currentWidget(), self.page.texture_pool)
        self.assertEqual(self.page.matrix_stack.currentWidget(), self.page.color_matrix)
        self.assertFalse(self.page.group_meta_bar.slot_hint.isVisible())
        self.assertTrue(self.page.color_matrix.empty.isVisible())
        identity = self.state.document().texture_slots[0].id
        self.state.add_texture_slot(identity)
        self.page.color_matrix._add_stage()
        self.assertIn("沿用默认", self.page.color_matrix.table.item(0, 1).text())
        self.state.set_texture_resource(identity, 0, "ResourceRed")
        self.assertEqual(g.resource_at(identity, 1), "ResourceRed")
        self.state.set_current_group_ref(ordinary)
        self.assertEqual(self.page.pool_stack.currentWidget(), self.page.parts_pool)
        self.assertEqual(self.page.matrix_stack.currentWidget(), self.page.stage_matrix)
        self.assertTrue(self.page.group_meta_bar.slot_hint.isVisible())
        self.state.select_color_group(g)
        self.assertEqual(self.page.group_list.list.currentRow(), 2)

    def test_shared_variable_keys_and_root_order(self):
        first = self.color()
        self.page.group_list._on_new()
        ordinary = self.state.current_group()
        self.assertNotEqual(first.var, ordinary.slots[0].var)
        self.assertNotEqual(first.key, ordinary.key)
        self.state.move_root_group(ordinary, first)
        self.assertIs(self.state.root_groups()[1], ordinary)
        extra = self.state.texture_project()
        self.assertEqual(extra.group_order, ["ordinary:0", "ordinary:1", "color:0"])
        self.state.restore_textures(extra)
        self.assertIs(self.state.root_groups()[1], ordinary)

    def test_qt_drop_routes_into_empty_matrix_and_populated_table(self):
        from app.ui.texture_pool import TEXTURE_MIME
        color = self.color()
        identities = [s.id for s in self.state.document().texture_slots[:2]]
        for index, identity in enumerate(identities):
            with self.subTest(target=index):
                target = self.page.color_matrix if index == 0 else self.page.color_matrix.table.viewport()
                data = QMimeData()
                data.setData(TEXTURE_MIME, identity.encode("utf-8"))
                position = QPoint(10, 10)
                enter = QDragEnterEvent(position, Qt.DropAction.CopyAction, data, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
                _APP.sendEvent(target, enter)
                self.assertTrue(enter.isAccepted())
                drop = QDropEvent(QPointF(position), Qt.DropAction.CopyAction, data, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
                _APP.sendEvent(target, drop)
                self.assertTrue(drop.isAccepted())
                self.assertEqual(color.slots, identities[:index + 1])

    def test_default_column_cannot_move_and_other_columns_reorder(self):
        g = self.color()
        self.state.add_texture_slot(self.state.document().texture_slots[0].id)
        self.page.color_matrix._add_stage()
        self.page.color_matrix._add_stage()
        g.stages[1][g.slots[0]] = "ResourceRed"
        before = list(g.stages)
        self.page.color_matrix.move_stage(0, 2)
        self.assertEqual(g.stages, before)
        self.page.color_matrix.table.horizontalHeader().moveSection(0, 2)
        self.assertEqual(g.stages, before)
        self.assertEqual(self.page.color_matrix.table.horizontalHeader().logicalIndex(0), 0)
        self.page.color_matrix.move_stage(1, 2)
        self.assertEqual(g.stages[2][g.slots[0]], "ResourceRed")

    def test_resource_browse_cancel_choose_and_registration(self):
        g = self.color()
        identity = self.state.document().texture_slots[0].id
        self.state.add_texture_slot(identity)
        resource = self.state.register_resource("New", "new.dds")
        dialog = ResourceManager(self.state, self.page, choose=True, current=resource.name)
        self.assertEqual(dialog._current().name, "ResourceNew")
        dialog.reject()
        self.assertEqual(g.stages[0][identity], "ResourceDefault")
        self.assertIn(resource, self.state.texture_project().resources)
        dialog.deleteLater()
        browse = ResourceManager(self.state, self.page)
        self.assertFalse(browse.choose)
        browse._use()
        self.assertIsNone(browse.selection)
        browse.reject()
        browse.deleteLater()
        select = ResourceManager(self.state, self.page, choose=True, current="ResourceRed")
        select._use()
        self.assertEqual(select.selection, "ResourceRed")
        select.deleteLater()

    def test_quick_preview_does_not_apply_stale_result(self):
        dialog = ResourceManager(self.state, self.page)
        image = QImage(4, 4, QImage.Format.Format_RGBA8888)
        image.fill(Qt.GlobalColor.red)
        token = dialog._token
        dialog.status.setText("new selection")
        dialog._decoded(token - 1, (image, image, "BC7", (4, 4)), "", self.path)
        self.assertEqual(dialog.status.text(), "new selection")
        dialog._decoded(token, (image, image, "BC7", (4, 4)), "", self.path)
        self.assertIn("BC7", dialog.status.text())
        self.assertFalse(dialog.image.pixmap.isNull())
        dialog.reject()
        dialog.deleteLater()

    def test_alpha_preview_toggle_is_readonly_and_does_not_decode_again(self):
        path = self.path.parent / "red.png"
        source = Image.new("RGBA", (2, 1))
        source.putdata([(64, 128, 192, 0), (90, 120, 150, 96)])
        source.save(path)
        original = path.read_bytes()
        resources = [(r.name, r.path) for r in self.state.resources()]
        with patch("app.ui.resource_manager.decode_texture", wraps=decode_texture) as decode:
            dialog = ResourceManager(self.state, self.page, current="ResourceRed")
            _preview_pool().waitForDone()
            _APP.processEvents()

            self.assertTrue(dialog.ignore_alpha.isEnabled())
            self.assertFalse(dialog.ignore_alpha.isChecked())
            self.assertEqual(dialog.image.pixmap.toImage().pixelColor(0, 0).alpha(), 0)
            self.assertEqual(dialog.image.pixmap.toImage().pixelColor(1, 0).alpha(), 96)
            status = dialog.status.text()
            dialog.ignore_alpha.click()
            rgb = dialog.image.pixmap.toImage()
            self.assertEqual(rgb.pixelColor(0, 0).getRgb(), (64, 128, 192, 255))
            self.assertEqual(rgb.pixelColor(1, 0).getRgb(), (90, 120, 150, 255))
            dialog.ignore_alpha.click()
            self.assertEqual(dialog.image.pixmap.toImage().pixelColor(0, 0).alpha(), 0)
            self.assertEqual(dialog.status.text(), status)
            decode.assert_called_once_with(path)

            self.assertEqual(path.read_bytes(), original)
            self.assertEqual([(r.name, r.path) for r in self.state.resources()], resources)
            self.assertIsNone(dialog.selection)
            dialog.reject()
            self.assertFalse(dialog.ignore_alpha.isEnabled())
            self.assertTrue(all(p.isNull() for p in dialog._preview_pixmaps))
            self.assertTrue(dialog.image.pixmap.isNull())
            dialog.deleteLater()

    def test_alpha_preview_clears_on_selection_failure_and_ignores_stale_images(self):
        rgba = QImage(2, 1, QImage.Format.Format_RGBA8888)
        rgba.fill(QColor(64, 128, 192, 0))
        rgb = QImage(2, 1, QImage.Format.Format_RGB888)
        rgb.fill(QColor(64, 128, 192))
        with patch("app.ui.resource_manager._preview_pool"):
            dialog = ResourceManager(self.state, self.page, current="ResourceRed")
            token = dialog._token
            path = dialog._path(dialog._current())
            dialog._decoded(token, (rgba, rgb, "PNG", (2, 1)), "", path)
            dialog.ignore_alpha.click()
            self.assertEqual(dialog.image.pixmap.toImage().pixelColor(0, 0).getRgb(), (64, 128, 192, 255))

            dialog._refresh("ResourceDefault")
            self.assertTrue(dialog.image.pixmap.isNull())
            self.assertTrue(all(p.isNull() for p in dialog._preview_pixmaps))
            self.assertFalse(dialog.ignore_alpha.isEnabled())
            dialog._decoded(token, (rgba, rgb, "PNG", (2, 1)), "", path)
            self.assertTrue(dialog.image.pixmap.isNull())
            current_path = dialog._path(dialog._current())
            dialog._decoded(dialog._token, None, "读取失败：损坏图片", current_path)
            self.assertTrue(dialog.image.pixmap.isNull())
            self.assertFalse(dialog.ignore_alpha.isEnabled())

            dialog._refresh("ResourceRed")
            opaque = QImage(2, 1, QImage.Format.Format_RGB888)
            opaque.fill(QColor(12, 34, 56))
            dialog._decoded(dialog._token, (opaque, opaque, "PNG", (2, 1)), "", path)
            self.assertFalse(dialog.ignore_alpha.isEnabled())
            self.assertEqual(dialog.image.pixmap.toImage().pixelColor(0, 0).getRgb(), (12, 34, 56, 255))
            dialog._refresh("ResourceDefault")
            dialog._decoded(dialog._token, (rgba, rgb, "PNG", (2, 1)), "", current_path)
            self.assertTrue(dialog.ignore_alpha.isEnabled())
            self.assertTrue(dialog.ignore_alpha.isChecked())
            self.assertEqual(dialog.image.pixmap.toImage().pixelColor(0, 0).getRgb(), (64, 128, 192, 255))
            dialog.reject()
            dialog.deleteLater()

    def test_resource_rename_updates_references_and_cannot_remove_used(self):
        g = self.color()
        identity = self.state.document().texture_slots[0].id
        self.state.add_texture_slot(identity)
        resource = self.state.register_resource("New", "new.dds")
        self.state.set_texture_resource(identity, 0, resource.name)
        self.state.register_resource("Renamed", "renamed.png", resource)
        self.assertEqual(g.stages[0][identity], "ResourceRenamed")
        with self.assertRaises(ValueError):
            self.state.remove_registered_resource(resource)
        self.state.set_texture_resource(identity, 0, "ResourceDefault")
        self.state.remove_registered_resource(resource)

    def test_duplicate_owner_and_conflict_defaults_require_decision(self):
        g = self.color()
        identity = self.state.document().texture_slots[0].id
        self.state.add_texture_slot(identity)
        self.page.group_list._on_new_color()
        with self.assertRaises(ValueError):
            self.state.add_texture_slot(identity)
        text = FIXTURE.replace("hash = ABCDEF12\nthis = ResourceDefault", "hash = ABCDEF12\nthis = ResourceRed")
        self.path.write_text(text, encoding="utf-8", newline="")
        self.state.set_document(parse_ini(self.path))
        self.color()
        with self.assertRaises(ValueError):
            self.state.add_texture_slot(identity)
        self.state.add_texture_slot(identity, "ResourceRed")
        self.assertEqual(self.state.current_color_group().stages[0][identity], "ResourceRed")

    def test_external_comment_save_preserves_mixed_order_and_color_selection(self):
        self.page.group_list._on_new()
        ordinary = self.state.current_group()
        color = self.color()
        identity = self.state.document().texture_slots[0].id
        self.state.add_texture_slot(identity)
        self.page.color_matrix._add_stage()
        self.path.write_text(FIXTURE + "\n; external comment\n", encoding="utf-8", newline="")
        with patch.object(self.page, "_persist_project") as persist, patch("app.ui.editor_page.create_rollback_point") as rollback, patch("app.ui.editor_page.InfoBar.error") as error:
            rollback.return_value.ini_path = Path("rollback.ini")
            self.page._on_save()
        error.assert_not_called()
        persist.assert_called_once()
        self.assertEqual([g.name for g in self.state.root_groups()], ["常显", ordinary.name, color.name])
        self.assertIs(self.state.current_color_group(), color)
        self.assertEqual(self.page.group_list.list.currentRow(), 2)
        self.assertEqual(self.page.pool_stack.currentWidget(), self.page.texture_pool)
        self.assertEqual(self.state.texture_project().group_order, ["ordinary:0", "ordinary:1", "color:0"])

    def test_problem_filter_includes_known_preview_errors_and_clears_on_success(self):
        (self.path.parent / "red.png").write_bytes(b"broken image")
        with patch("app.ui.resource_manager._preview_pool"):
            dialog = ResourceManager(self.state, self.page, current="ResourceRed")
            path = dialog._path(dialog._current())
            for error in ("读取失败：损坏图片", "暂不能预览"):
                with self.subTest(error=error):
                    dialog.filter.setCurrentIndex(0)
                    dialog._refresh("ResourceRed")
                    dialog._decoded(dialog._token, None, error, path)
                    dialog.filter.setCurrentIndex(3)
                    names = [dialog.list.item(i).data(Qt.ItemDataRole.UserRole).name for i in range(dialog.list.count())]
                    self.assertIn("ResourceRed", names)
                    self.assertIn("ResourceDefault", names)
            dialog._refresh("ResourceRed")
            image = QImage(4, 4, QImage.Format.Format_RGBA8888)
            image.fill(Qt.GlobalColor.red)
            dialog._decoded(dialog._token, (image, image, "PNG", (4, 4)), "", path)
            self.assertNotIn("ResourceRed", [dialog.list.item(i).data(Qt.ItemDataRole.UserRole).name for i in range(dialog.list.count())])
            dialog.reject()
            dialog.deleteLater()

    def test_native_model_reorder_then_delete_targets_current_ordinary_group(self):
        dfg = self.state.default_fixed_group()
        self.page.group_list._on_new()
        first = self.state.current_group()
        self.color()
        self.page.group_list._on_new()
        second = self.state.current_group()
        model = self.page.group_list.list.model()
        # 列表顺序：[常显(0), first(1), color(2), second(3)] -> 把 second 移到常显之后（行 1）
        self.assertTrue(model.moveRows(QModelIndex(), 3, 1, QModelIndex(), 1))
        self.assertIs(self.state.root_groups()[1], second)
        self.assertIs(self.state.current_group(), second)
        self.assertEqual(self.state.current_index(), 1)
        self.page.group_list._on_delete()
        self.assertEqual(self.state.groups(), [dfg, first])
        self.assertFalse(any(g is second for g in self.state.root_groups()))

    def test_pool_fold_state_survives_search_and_switch(self):
        self.color()
        pool = self.page.texture_pool
        pool.tree.topLevelItem(0).setExpanded(False)
        pool.search.setText("ps-t1")
        pool.search.clear()
        self.assertFalse(pool.tree.topLevelItem(0).isExpanded())
        self.page.group_list._on_new()
        self.state.select_color_group(self.state.color_groups()[0])
        self.assertFalse(pool.tree.topLevelItem(0).isExpanded())
        other = self.path.with_name("other.ini")
        other.write_text(FIXTURE, encoding="utf-8")
        self.state.set_document(parse_ini(other))
        self.assertTrue(pool.tree.topLevelItem(0).isExpanded())

    def test_source_refresh_can_confirm_changed_slot_and_save_without_losing_selection(self):
        self.page.group_list._on_new()
        ordinary = self.state.current_group()
        color = self.color()
        identity = self.state.document().texture_slots[0].id
        self.state.add_texture_slot(identity)
        self.page.color_matrix._add_stage()
        self.path.write_text(FIXTURE.replace("this = ResourceDefault", "this = ResourceRed"), encoding="utf-8", newline="")
        with patch.object(self.page, "_persist_project"), patch("app.ui.editor_page.create_rollback_point") as rollback, patch("app.ui.editor_page.InfoBar.error") as error:
            self.page._on_save()
            error.assert_called_once()
            rollback.assert_not_called()
            with patch("app.ui.editor_page.MessageBox.exec", return_value=1):
                self.page._refresh_texture_sources()
            self.assertIs(self.state.current_color_group(), color)
            self.assertEqual([g.name for g in self.state.root_groups()], ["常显", ordinary.name, color.name])
            self.assertIn("来源变化", self.page.color_matrix.table.verticalHeaderItem(0).text())
            self.state.remove_texture_slot(identity)
            self.state.add_texture_slot(identity)
            self.assertEqual(color.stages[0][identity], "ResourceRed")
            error.reset_mock()
            rollback.return_value.ini_path = Path("rollback.ini")
            self.page._on_save()
            error.assert_not_called()
            rollback.assert_called_once()

    def test_shared_allocation_includes_source_back_color_and_child_slots(self):
        self.path.write_text(FIXTURE + "\n[Constants]\nglobal $switch1 = 0\n[KeyExternal]\nkey = VK_RIGHT\nback = VK_LEFT\n$switch2 = 0,1\n", encoding="utf-8")
        self.state.set_document(parse_ini(self.path))
        color = self.color()
        self.assertEqual(color.var, "$switch3")
        self.assertEqual(color.key, "VK_UP")
        color.back = "VK_DOWN"
        self.page.group_list._on_new()
        ordinary = self.state.current_group()
        self.assertEqual(ordinary.slots[0].var, "$switch4")
        self.assertEqual(ordinary.key, "VK_F1")
        ordinary.slots[0].members = [DrawIndexedMember("TextureOverrideBody", "Body (10)", "1, 2, 3")]
        ordinary.slots[0].stages = [[0], [0]]
        child = self.state.add_child_group(ordinary, 0, 0)
        self.assertEqual(child.slots[0].var, "$switch5")
        self.assertEqual(child.key, "VK_F2")
        self.assertTrue(self.state.add_slot_to_current_group(1))
        self.assertEqual(child.slots[1].var, "$switch6")
        child.key = ordinary.key
        child.slots[0].stages = [[], []]
        child.slots[1].stages = [[], []]
        result = render_full_ini(self.state.document(), self.state.groups(), color_groups=self.state.color_groups())
        self.assertIn("[Keyswitch5]", result)
        self.assertIn("[Keyswitch6]", result)
        self.assertEqual(result.count("key = VK_F1"), 3)

    def test_resource_windows_release_images_and_ignore_results_after_close(self):
        import shiboken6
        windows = []
        image = QImage(4, 4, QImage.Format.Format_RGBA8888)
        image.fill(Qt.GlobalColor.red)
        def close_when_open():
            dialog = next(w for w in QApplication.topLevelWidgets() if isinstance(w, ResourceManager) and w.isVisible())
            windows.append(dialog)
            token = dialog._token
            dialog._decoded(token, (image, image, "PNG", (4, 4)), "", dialog._path(dialog._current()))
            self.assertFalse(dialog.image.pixmap.isNull())
            dialog.reject()
            self.assertTrue(dialog.image.pixmap.isNull())
            dialog._decoded(token, (image, image, "PNG", (4, 4)), "", dialog._path(dialog._current()))
            self.assertTrue(dialog.image.pixmap.isNull())
        with patch("app.ui.resource_manager._preview_pool"):
            for _ in range(3):
                QTimer.singleShot(0, close_when_open)
                self.page.texture_pool._manage_resources()
                _APP.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                _APP.processEvents()
        self.assertTrue(all(not shiboken6.isValid(w) for w in windows))
        self.assertFalse(any(isinstance(w, ResourceManager) for w in QApplication.topLevelWidgets()))

    def test_close_and_destroy_while_decoder_is_running(self):
        from threading import Event
        import shiboken6
        started, release = Event(), Event()
        image = QImage(4, 4, QImage.Format.Format_RGBA8888)
        image.fill(Qt.GlobalColor.red)
        def slow_decode(path):
            started.set()
            release.wait(5)
            return image, image, "BC7", (4, 4)
        with patch("app.ui.resource_manager.decode_texture", side_effect=slow_decode):
            dialog = ResourceManager(self.state, self.page)
            try:
                self.assertTrue(started.wait(3))
                dialog.reject()
                dialog.deleteLater()
                _APP.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.assertFalse(shiboken6.isValid(dialog))
            finally:
                release.set()
                _preview_pool().waitForDone()
            _APP.processEvents()

    def test_decode_failure_is_shared_with_matrix_and_next_resource_window(self):
        self.color()
        identity = self.state.document().texture_slots[0].id
        self.state.add_texture_slot(identity)
        self.state.set_texture_resource(identity, 0, "ResourceRed")
        (self.path.parent / "red.png").write_bytes(b"broken")
        dialog = ResourceManager(self.state, self.page, current="ResourceRed")
        _preview_pool().waitForDone()
        _APP.processEvents()
        self.assertIn("读取失败", dialog.status.text())
        self.assertIn("读取失败", self.page.color_matrix.table.item(0, 0).text())
        dialog.reject()
        dialog.deleteLater()
        with patch("app.ui.resource_manager._preview_pool") as pool:
            reopened = ResourceManager(self.state, self.page)
            reopened.filter.setCurrentIndex(3)
            self.assertIn("ResourceRed", [reopened.list.item(i).data(Qt.ItemDataRole.UserRole).name for i in range(reopened.list.count())])
            self.assertLessEqual(pool.return_value.start.call_count, 2)
            reopened.reject()
            reopened.deleteLater()

    def test_resource_prefixes_do_not_prevent_rename_or_remove(self):
        text = FIXTURE + "\n[ResourceNewer]\nfilename = newer.dds\n[CommandListExternal]\nps-t5 = ResourceNewer\nps-t6 = ResourceNew.extra\nps-t7 = ResourceNew-extra\n"
        self.path.write_text(text, encoding="utf-8")
        self.state.set_document(parse_ini(self.path))
        new = self.state.register_resource("New", "new.dds")
        self.assertFalse(self.state.resource_references(new.name))
        self.state.register_resource("Renamed", "new.dds", new)
        self.state.remove_registered_resource(new)

    def test_generated_resource_without_project_is_readonly_unique_and_retained(self):
        color = self.color()
        identity = self.state.document().texture_slots[0].id
        self.state.add_texture_slot(identity)
        new = self.state.register_resource("New", "new.dds")
        self.state.set_texture_resource(identity, 0, new.name)
        text = render_full_ini(self.state.document(), [], color_groups=[color], texture_resources=[new])
        self.path.write_text(text, encoding="utf-8", newline="")
        self.state.set_document(parse_ini(self.path))
        self.state.restore_textures(TextureProject())
        resources = [r for r in self.state.resources() if r.name == new.name]
        self.assertEqual(len(resources), 1)
        self.assertFalse(resources[0].registered)
        with self.assertRaises(ValueError):
            self.state.register_resource("Renamed", "renamed.dds", resources[0])
        with self.assertRaises(ValueError):
            self.state.remove_registered_resource(resources[0])
        for _ in range(2):
            saved = render_full_ini(self.state.document(), [], texture_resources=self.state.texture_project().resources)
            self.assertIn("[ResourceNew]", saved)
            self.path.write_text(saved, encoding="utf-8", newline="")
            self.state.set_document(parse_ini(self.path))
            self.assertEqual(sum(r.name == new.name for r in self.state.resources()), 1)

    def test_save_reopen_and_release_persists_source_records(self):
        self.color()
        identity = self.state.document().texture_slots[0].id
        self.state.add_texture_slot(identity)
        self.page.color_matrix._add_stage()
        self.state.set_texture_resource(identity, 1, "ResourceRed")
        self.assertIn(identity, self.state.texture_project().source_records)
        with patch("app.core.project._PROJECT_ROOT_DEFAULT", Path(self.tmp.name)), patch("app.core.rollback._PROJECT_ROOT_DEFAULT", Path(self.tmp.name)):
            with patch("app.ui.editor_page.create_rollback_point") as rollback:
                rollback.return_value.ini_path = Path("rollback.ini")
                self.page._on_save()
            self.assertIn("condition = $active0 == 1", self.path.read_text(encoding="utf-8"))
            extra = load_texture_project(self.path)
            self.assertIn(identity, extra.source_records)
            self.page.load_ini(str(self.path))
            group = self.state.current_color_group()
            self.assertIsNotNone(group)
            self.state.remove_texture_slot(identity)
            released = render_full_ini(self.state.document(), [], color_groups=self.state.color_groups())
            self.assertIn("[TextureOverrideMapB]", released)
            self.assertIn("; ps-t0 = ResourceDefault", released)
