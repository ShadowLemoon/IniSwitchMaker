from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QToolButton

from app.core import project
from app.core.ini_parser import parse_ini
from app.core.ini_writer import (
    group_key_section_conflicts,
    render_full_ini,
    slot_key_section_name,
)
from app.core.migrator import apply_migration, member_key
from app.core.preview import render_group_snippet
from app.models import (
    DrawCall,
    DrawIndexedMember,
    FixedGroup,
    Group,
    IniDocument,
    SimpleSkipMember,
    StageSlot,
    SwitchMember,
)
from app.ui.editor_page import EditorPage
from app.ui.parts_pool import PartsPool
from app.ui.state import AppState

_APP = QApplication.instance() or QApplication([])


def make_doc(
    raw_lines: list[str] | None = None,
    sections: dict[str, list[DrawCall]] | None = None,
) -> IniDocument:
    return IniDocument(
        path=Path("sample.ini"),
        encoding="utf-8",
        line_ending="\n",
        raw_lines=list(raw_lines or []),
        sections=dict(sections or {}),
    )


def legacy_group(
    name: str,
    key: str,
    var: str,
    members: list[SwitchMember] | None = None,
    stages: list[list[int]] | None = None,
    back: str = "",
) -> Group:
    """构造单挂载点的旧形态组（等价于旧 Group 构造签名）。"""
    return Group(
        name=name,
        key=key,
        back=back,
        slots=[StageSlot(var=var, members=list(members or []), stages=list(stages or []))],
    )


class GroupKeyTests(unittest.TestCase):
    def test_back_is_written_immediately_after_key_and_parsed(self) -> None:
        group = legacy_group(
            "分组 3",
            "VK_RIGHT",
            "$switch3",
            stages=[[]],
            back="VK_LEFT",
        )
        text = render_full_ini(make_doc(), [group])
        normalized = text.replace("\r\n", "\n")
        self.assertIn(
            "[Keyswitch3]\ncondition = $active == 1\nkey = VK_RIGHT\n"
            "back = VK_LEFT\ntype = cycle",
            normalized,
        )

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "back.ini"
            path.write_text(text, encoding="utf-8")
            parsed = parse_ini(path)
        self.assertEqual(parsed.key_bindings[0].key, "VK_RIGHT")
        self.assertEqual(parsed.key_bindings[0].back, "VK_LEFT")

    def test_empty_back_is_not_written(self) -> None:
        group = legacy_group("Body", "VK_RIGHT", "$body", stages=[[]])
        text = render_full_ini(make_doc(), [group])
        self.assertNotIn("\nback =", text.replace("\r\n", "\n"))

    def test_preview_uses_same_normalized_section_name(self) -> None:
        group = legacy_group(
            "分组 3",
            "VK_RIGHT",
            "$switch3",
            members=[DrawIndexedMember("TextureOverrideBody", "Body (10)", "1, 2, 3")],
            stages=[[0]],
            back="VK_LEFT",
        )
        self.assertEqual(slot_key_section_name(group.slots[0]), "Keyswitch3")
        snippet = render_group_snippet(group, 0)
        self.assertTrue(snippet.startswith("[Keyswitch3]\n"))
        self.assertIn("key = VK_RIGHT\nback = VK_LEFT\ntype = cycle", snippet)

    def test_key_section_name_comes_from_var_not_group_name(self) -> None:
        group = legacy_group("分组 3", "VK_RIGHT", "$chest", stages=[[]])
        self.assertEqual(slot_key_section_name(group.slots[0]), "Keychest")

    def test_normalized_duplicate_sections_are_reported_and_blocked(self) -> None:
        groups = [
            legacy_group("分组 3", "VK_RIGHT", "$switch3", stages=[[]]),
            legacy_group("3", "VK_LEFT", "$switch3", stages=[[]]),
        ]
        self.assertEqual(
            group_key_section_conflicts(groups),
            {(id(groups[0]), 0): "Keyswitch3", (id(groups[1]), 0): "Keyswitch3"},
        )
        with self.assertRaisesRegex(ValueError, r"\[Keyswitch3\]"):
            render_full_ini(make_doc(), groups)

    def test_draft_group_without_stages_does_not_report_section_conflict(self) -> None:
        group = legacy_group("Group1", "VK_RIGHT", "$switch1")
        doc = make_doc(["[KeyGroup1]", "key = VK_F1"])
        self.assertEqual(
            group_key_section_conflicts([group], ("KeyGroup1",)),
            {},
        )
        render_full_ini(doc, [group])

    def test_generated_section_conflict_with_source_ini_is_reported(self) -> None:
        group = legacy_group("分组 3", "VK_RIGHT", "$switch3", stages=[[]])
        doc = make_doc(["[Keyswitch3]", "key = VK_F1"])
        self.assertEqual(
            group_key_section_conflicts([group], ("Keyswitch3",)),
            {(id(group), 0): "Keyswitch3"},
        )
        with self.assertRaisesRegex(ValueError, r"\[Keyswitch3\]"):
            render_full_ini(doc, [group])

    def test_project_round_trip_preserves_back(self) -> None:
        old_root = project._PROJECT_ROOT_DEFAULT
        with tempfile.TemporaryDirectory() as td:
            try:
                project._PROJECT_ROOT_DEFAULT = Path(td) / "projects"
                ini_path = Path(td) / "sample.ini"
                group = legacy_group(
                    "Body", "VK_RIGHT", "$body", stages=[[]], back="VK_LEFT"
                )
                project.save_project(ini_path, "fingerprint", [group])
                loaded = project.load_project(ini_path)
            finally:
                project._PROJECT_ROOT_DEFAULT = old_root
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded[0][0].back, "VK_LEFT")

    def test_source_sha_changes_even_when_parts_fingerprint_does_not(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "sample.ini"
            path.write_text("; first\n[Constants]\nglobal $x = 0\n", encoding="utf-8")
            before = parse_ini(path)
            path.write_text("; second\n[Constants]\nglobal $x = 0\n", encoding="utf-8")
            after = parse_ini(path)
        self.assertNotEqual(before.source_sha256, after.source_sha256)
        self.assertEqual(before.parts_fingerprint, after.parts_fingerprint)

    def test_migration_preserves_back(self) -> None:
        old = DrawIndexedMember("TextureOverrideBody", "Body (10)", "1, 2, 3")
        new = DrawIndexedMember("TextureOverrideBody", "Body (10)", "4, 5, 6")
        group = legacy_group(
            "Body",
            "VK_RIGHT",
            "$body",
            members=[old],
            stages=[[0]],
            back="VK_LEFT",
        )
        result = apply_migration(
            [group],
            FixedGroup(),
            {member_key(old): new},
        )
        self.assertEqual(result.groups[0].back, "VK_LEFT")

    def test_failed_save_does_not_persist_or_apply_migration(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "sample.ini"
            path.write_text(
                "[TextureOverrideBody]\n"
                "hash = abc\n"
                "match_first_index = 0\n"
                "; Body (10)\n"
                "drawindexed = 1, 2, 3\n",
                encoding="utf-8",
            )
            memory_doc = parse_ini(path)
            old_member = DrawIndexedMember(
                "TextureOverrideBody", "Body (10)", "1, 2, 3"
            )
            group = legacy_group(
                "Body",
                "VK_RIGHT",
                "$body",
                members=[old_member],
                stages=[[0]],
            )

            state = AppState()
            page = EditorPage(state)
            state.set_document(memory_doc)
            state.set_groups([group])
            path.write_text("[KeyBody]\nkey = VK_F1\n", encoding="utf-8")

            with (
                patch.object(page, "_persist_project") as persist,
                patch("app.ui.editor_page.create_rollback_point") as rollback,
                patch("app.ui.editor_page.InfoBar.error") as error,
            ):
                page._on_save()

            persist.assert_not_called()
            rollback.assert_not_called()
            error.assert_called_once()
            self.assertEqual(state.groups()[0].slots[0].members, [old_member])
            self.assertEqual(state.document().source_sha256, memory_doc.source_sha256)
            self.assertEqual(path.read_text(encoding="utf-8"), "[KeyBody]\nkey = VK_F1\n")

    def test_save_migrates_when_disk_snapshot_differs_from_memory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "sample.ini"
            path.write_text(
                "[TextureOverrideBody]\n"
                "hash = abc\n"
                "match_first_index = 0\n"
                "; Body (10)\n"
                "drawindexed = 1, 2, 3\n",
                encoding="utf-8",
            )
            memory_doc = parse_ini(path)
            old_member = DrawIndexedMember(
                "TextureOverrideBody", "Body (10)", "1, 2, 3"
            )
            group = legacy_group(
                "Body",
                "VK_RIGHT",
                "$body",
                members=[old_member],
                stages=[[0]],
                back="VK_LEFT",
            )

            state = AppState()
            page = EditorPage(state)
            state.set_document(memory_doc)
            state.set_groups([group])

            path.write_text(
                "[TextureOverrideBody]\n"
                "hash = abc\n"
                "match_first_index = 0\n"
                "; Body (10)\n"
                "drawindexed = 4, 5, 6\n",
                encoding="utf-8",
            )

            rollback = SimpleNamespace(ini_path=Path("rollback.ini"))
            with (
                patch.object(page, "_persist_project"),
                patch("app.ui.editor_page.create_rollback_point", return_value=rollback),
                patch("app.ui.editor_page.InfoBar.success"),
                patch("app.ui.editor_page.InfoBar.warning"),
                patch("app.ui.editor_page.InfoBar.error"),
            ):
                page._on_save()

            saved = path.read_text(encoding="utf-8")
            current_group = state.groups()[0]
            self.assertEqual(current_group.slots[0].members[0].raw_args, "4, 5, 6")
            self.assertEqual(current_group.back, "VK_LEFT")
            self.assertIn("drawindexed = 4, 5, 6", saved)
            self.assertEqual(
                state.document().source_sha256,
                parse_ini(path).source_sha256,
            )

    def test_save_reapplies_child_candidate_filter_after_document_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "sample.ini"
            path.write_text(
                "[TextureOverrideBody]\n"
                "hash = abc\n"
                "match_first_index = 0\n"
                "; Body (10)\n"
                "drawindexed = 1, 2, 3\n"
                "; Arm (20)\n"
                "drawindexed = 4, 5, 6\n",
                encoding="utf-8",
            )
            doc = parse_ini(path)
            body_call = doc.sections["TextureOverrideBody"][0]
            body = DrawIndexedMember(
                body_call.section,
                body_call.label,
                body_call.raw_args,
            )
            root = Group(
                "根组",
                "VK_UP",
                slots=[StageSlot(var="$root", members=[body], stages=[[0]])],
            )
            child = Group(
                "子组",
                "VK_DOWN",
                slots=[StageSlot(
                    parent_slot=0,
                    parent_stage=0,
                    var="$child",
                    stages=[[]],
                )],
            )
            root.children = [child]

            state = AppState()
            page = EditorPage(state)
            page.show()
            state.set_document(doc)
            state.set_groups([root])
            state.set_current_group_ref(child)
            _APP.processEvents()

            before = page.parts_pool._section_lists["TextureOverrideBody"]
            self.assertFalse(before.isRowHidden(0))
            self.assertTrue(before.isRowHidden(1))

            rollback = SimpleNamespace(ini_path=Path("rollback.ini"))
            with (
                patch.object(page, "_persist_project"),
                patch("app.ui.editor_page.create_rollback_point", return_value=rollback),
                patch("app.ui.editor_page.InfoBar.success"),
                patch("app.ui.editor_page.InfoBar.warning"),
                patch("app.ui.editor_page.InfoBar.error"),
            ):
                page._on_save()
            _APP.processEvents()

            after = page.parts_pool._section_lists["TextureOverrideBody"]
            visible_labels = [
                after.item(row).data(Qt.UserRole).label
                for row in range(after.count())
                if not after.isRowHidden(row)
            ]
            self.assertIs(state.current_group(), child)
            self.assertEqual(visible_labels, ["Body (10)"])
            page.close()
            page.deleteLater()
            _APP.processEvents()

    def test_save_migration_restores_child_group_and_mount_focus(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "sample.ini"
            path.write_text(
                "[TextureOverrideBody]\n"
                "hash = abc\n"
                "match_first_index = 0\n"
                "; Body (10)\n"
                "drawindexed = 1, 2, 3\n",
                encoding="utf-8",
            )
            memory_doc = parse_ini(path)
            old_member = DrawIndexedMember(
                "TextureOverrideBody", "Body (10)", "1, 2, 3"
            )
            root = Group(
                "根组",
                "VK_UP",
                slots=[StageSlot(
                    var="$root",
                    members=[old_member],
                    stages=[[0], [0]],
                )],
            )
            child = Group(
                "子组",
                "VK_DOWN",
                slots=[
                    StageSlot(
                        parent_slot=0,
                        parent_stage=0,
                        var="$child1",
                        members=[old_member],
                        stages=[[0]],
                    ),
                    StageSlot(
                        parent_slot=0,
                        parent_stage=1,
                        var="$child2",
                        members=[old_member],
                        stages=[[0]],
                    ),
                ],
            )
            root.children = [child]

            state = AppState()
            page = EditorPage(state)
            state.set_document(memory_doc)
            state.set_groups([root])
            state.set_current_group_ref(child)
            state.set_current_slot(1)

            path.write_text(
                "[TextureOverrideBody]\n"
                "hash = abc\n"
                "match_first_index = 0\n"
                "; Body (10)\n"
                "drawindexed = 4, 5, 6\n",
                encoding="utf-8",
            )

            rollback = SimpleNamespace(ini_path=Path("rollback.ini"))
            with (
                patch.object(page, "_persist_project"),
                patch("app.ui.editor_page.create_rollback_point", return_value=rollback),
                patch("app.ui.editor_page.InfoBar.success"),
                patch("app.ui.editor_page.InfoBar.warning"),
                patch("app.ui.editor_page.InfoBar.error"),
            ):
                page._on_save()

            migrated_root = state.groups()[0]
            migrated_child = migrated_root.children[0]
            self.assertIs(state.current_group(), migrated_child)
            self.assertEqual(state.current_slot_index(), 1)
            self.assertEqual(
                migrated_child.slots[1].members[0].raw_args,
                "4, 5, 6",
            )
            page.close()
            page.deleteLater()
            _APP.processEvents()

    def test_parts_sections_are_collapsible_with_larger_scroll_height(self) -> None:
        calls = [
            DrawCall(
                section="TextureOverrideBody",
                index_in_section=index,
                label=f"Body {index} ({index + 1})",
                raw_args=f"{index + 1}, 0, 0",
                line_no=index + 1,
                fixed=index == 0,
            )
            for index in range(20)
        ]
        state = AppState()
        pool = PartsPool(state)
        state.set_document(make_doc(sections={"TextureOverrideBody": calls}))

        section_list = pool._section_lists["TextureOverrideBody"]
        expected_height = (
            sum(section_list.sizeHintForRow(row) for row in range(6))
            + section_list.frameWidth() * 2
            + 2
        )
        self.assertEqual(section_list.minimumHeight(), expected_height)
        self.assertEqual(section_list.maximumHeight(), expected_height)
        headers = [
            button
            for button in pool.findChildren(QToolButton)
            if button.text().startswith("[TextureOverrideBody]")
        ]
        self.assertEqual(len(headers), 1)
        headers[0].setChecked(False)
        self.assertTrue(section_list.isHidden())
        headers[0].setChecked(True)
        self.assertFalse(section_list.isHidden())

        with patch("app.ui.parts_pool.isDarkTheme", return_value=False):
            PartsPool._apply_section_header_style(headers[0])
            self.assertIn("color: #202020", headers[0].styleSheet())
        with patch("app.ui.parts_pool.isDarkTheme", return_value=True):
            PartsPool._apply_section_header_style(headers[0])
            self.assertIn("color: #F5F5F5", headers[0].styleSheet())

        managed = DrawIndexedMember(
            "TextureOverrideBody", calls[0].label, calls[0].raw_args
        )
        state.toggle_fixed_member(managed)
        managed_item = section_list.item(0)
        with patch("app.ui.parts_pool.isDarkTheme", return_value=False):
            pool._on_theme_changed(None)
            self.assertEqual(
                managed_item.foreground().color(),
                QColor(Qt.GlobalColor.gray),
            )
        with patch("app.ui.parts_pool.isDarkTheme", return_value=True):
            pool._on_theme_changed(None)
            self.assertEqual(
                managed_item.foreground().color(),
                QColor(Qt.GlobalColor.lightGray),
            )

    def test_simple_skip_group_is_collapsible_and_hidden_when_empty(self) -> None:
        state = AppState()
        pool = PartsPool(state)
        pool.show()
        state.set_document(make_doc())
        _APP.processEvents()

        self.assertTrue(pool.simple_skip_header.isHidden())
        self.assertTrue(pool.simple_skip_list.isHidden())
        self.assertFalse(pool.btn_collapse_all.isEnabled())
        self.assertFalse(pool.btn_expand_all.isEnabled())

        members = [
            SimpleSkipMember("TextureOverrideSkipA", "11111111"),
            SimpleSkipMember("TextureOverrideSkipB", "22222222"),
        ]
        state.set_simple_skips(members)
        _APP.processEvents()

        self.assertFalse(pool.simple_skip_header.isHidden())
        self.assertEqual(pool.simple_skip_header.text(), "简单跳过 IB · 2")
        self.assertTrue(pool.simple_skip_header.isChecked())
        self.assertEqual(pool.simple_skip_header.arrowType(), Qt.ArrowType.DownArrow)
        self.assertFalse(pool.simple_skip_list.isHidden())
        self.assertTrue(pool.btn_collapse_all.isEnabled())
        self.assertTrue(pool.btn_expand_all.isEnabled())

        pool.simple_skip_header.setChecked(False)
        self.assertTrue(pool.simple_skip_list.isHidden())
        self.assertEqual(pool.simple_skip_header.arrowType(), Qt.ArrowType.RightArrow)

        state.replace_document(make_doc())
        _APP.processEvents()
        self.assertFalse(pool.simple_skip_header.isChecked())
        self.assertTrue(pool.simple_skip_list.isHidden())

        pool.btn_expand_all.click()
        self.assertTrue(pool.simple_skip_header.isChecked())
        self.assertFalse(pool.simple_skip_list.isHidden())
        pool.btn_collapse_all.click()
        self.assertFalse(pool.simple_skip_header.isChecked())
        self.assertTrue(pool.simple_skip_list.isHidden())

        state.set_simple_skips([])
        _APP.processEvents()
        self.assertTrue(pool.simple_skip_header.isHidden())
        self.assertTrue(pool.simple_skip_list.isHidden())
        self.assertFalse(pool.btn_collapse_all.isEnabled())
        self.assertFalse(pool.btn_expand_all.isEnabled())

    def test_many_sections_keep_six_rows_and_use_outer_scroll(self) -> None:
        sections = {
            f"TextureOverrideBody{section_index}": [
                DrawCall(
                    section=f"TextureOverrideBody{section_index}",
                    index_in_section=row,
                    label=f"Body {row} ({row + 1})",
                    raw_args=f"{row + 1}, 0, 0",
                    line_no=row + 1,
                    fixed=row == 0,
                )
                for row in range(20)
            ]
            for section_index in range(8)
        }
        state = AppState()
        pool = PartsPool(state)
        pool.resize(360, 700)
        pool.show()
        state.set_document(make_doc(sections=sections))
        _APP.processEvents()

        for section_list in pool._section_lists.values():
            expected_height = (
                sum(section_list.sizeHintForRow(row) for row in range(6))
                + section_list.frameWidth() * 2
                + 2
            )
            self.assertEqual(section_list.height(), expected_height)
        self.assertGreater(pool.scroll.verticalScrollBar().maximum(), 0)

        pool.btn_collapse_all.click()
        _APP.processEvents()
        self.assertTrue(all(item.isHidden() for item in pool._section_lists.values()))
        self.assertEqual(pool.scroll.verticalScrollBar().maximum(), 0)

        pool.btn_expand_all.click()
        _APP.processEvents()
        self.assertTrue(all(not item.isHidden() for item in pool._section_lists.values()))
        self.assertGreater(pool.scroll.verticalScrollBar().maximum(), 0)

        preserved_section = "TextureOverrideBody3"
        pool._section_headers[preserved_section].setChecked(False)
        state.replace_document(make_doc(sections=sections))
        _APP.processEvents()
        self.assertFalse(pool._section_headers[preserved_section].isChecked())
        self.assertTrue(pool._section_lists[preserved_section].isHidden())

    def test_document_refresh_does_not_promote_old_section_widgets(self) -> None:
        sections = {
            f"TextureOverrideBody{index}": [
                DrawCall(
                    section=f"TextureOverrideBody{index}",
                    index_in_section=0,
                    label=f"Body {index} (1)",
                    raw_args="1, 0, 0",
                    line_no=1,
                    fixed=False,
                )
            ]
            for index in range(4)
        }
        state = AppState()
        pool = PartsPool(state)
        pool.show()
        state.set_document(make_doc(sections=sections))
        _APP.processEvents()
        old_widgets = [
            *pool._section_lists.values(),
            *pool._section_headers.values(),
        ]

        state.replace_document(make_doc(sections=sections))

        top_levels = QApplication.topLevelWidgets()
        self.assertTrue(all(widget.parent() is pool._sections_container for widget in old_widgets))
        self.assertTrue(all(widget not in top_levels for widget in old_widgets))
        self.assertTrue(all(not widget.isWindow() for widget in old_widgets))


if __name__ == "__main__":
    unittest.main()