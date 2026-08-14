from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.core import project
from app.core.ini_parser import parse_ini
from app.core.ini_writer import (
    group_key_section_conflicts,
    group_key_section_name,
    render_full_ini,
)
from app.core.migrator import apply_migration, member_key
from app.core.preview import render_group_snippet
from app.models import DrawCall, DrawIndexedMember, FixedGroup, Group, IniDocument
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


class GroupKeyTests(unittest.TestCase):
    def test_back_is_written_immediately_after_key_and_parsed(self) -> None:
        group = Group(
            name="分组 3",
            key="VK_RIGHT",
            var="$switch3",
            stages=[[]],
            back="VK_LEFT",
        )
        text = render_full_ini(make_doc(), [group])
        normalized = text.replace("\r\n", "\n")
        self.assertIn(
            "[Key3]\ncondition = $active == 1\nkey = VK_RIGHT\n"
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
        group = Group("Body", "VK_RIGHT", "$body", stages=[[]])
        text = render_full_ini(make_doc(), [group])
        self.assertNotIn("\nback =", text.replace("\r\n", "\n"))

    def test_preview_uses_same_normalized_section_name(self) -> None:
        group = Group(
            "分组 3",
            "VK_RIGHT",
            "$switch3",
            members=[DrawIndexedMember("TextureOverrideBody", "Body (10)", "1, 2, 3")],
            stages=[[0]],
            back="VK_LEFT",
        )
        self.assertEqual(group_key_section_name(group, 0), "Key3")
        snippet = render_group_snippet(group, 0)
        self.assertTrue(snippet.startswith("[Key3]\n"))
        self.assertIn("key = VK_RIGHT\nback = VK_LEFT\ntype = cycle", snippet)

    def test_normalized_duplicate_sections_are_reported_and_blocked(self) -> None:
        groups = [
            Group("分组 3", "VK_RIGHT", "$switch3", stages=[[]]),
            Group("3", "VK_LEFT", "$switch4", stages=[[]]),
        ]
        self.assertEqual(
            group_key_section_conflicts(groups),
            {0: "Key3", 1: "Key3"},
        )
        with self.assertRaisesRegex(ValueError, r"\[Key3\]"):
            render_full_ini(make_doc(), groups)

    def test_draft_group_without_stages_does_not_report_section_conflict(self) -> None:
        group = Group("Group1", "VK_RIGHT", "$switch1")
        doc = make_doc(["[KeyGroup1]", "key = VK_F1"])
        self.assertEqual(
            group_key_section_conflicts([group], ("KeyGroup1",)),
            {},
        )
        render_full_ini(doc, [group])

    def test_generated_section_conflict_with_source_ini_is_reported(self) -> None:
        group = Group("分组 3", "VK_RIGHT", "$switch3", stages=[[]])
        doc = make_doc(["[Key3]", "key = VK_F1"])
        self.assertEqual(
            group_key_section_conflicts([group], ("Key3",)),
            {0: "Key3"},
        )
        with self.assertRaisesRegex(ValueError, r"\[Key3\]"):
            render_full_ini(doc, [group])

    def test_project_round_trip_preserves_back(self) -> None:
        old_root = project._PROJECT_ROOT_DEFAULT
        with tempfile.TemporaryDirectory() as td:
            try:
                project._PROJECT_ROOT_DEFAULT = Path(td) / "projects"
                ini_path = Path(td) / "sample.ini"
                group = Group(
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
        group = Group(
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
            group = Group(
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
            self.assertEqual(state.groups()[0].members, [old_member])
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
            group = Group(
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
            self.assertEqual(current_group.members[0].raw_args, "4, 5, 6")
            self.assertEqual(current_group.back, "VK_LEFT")
            self.assertIn("drawindexed = 4, 5, 6", saved)
            self.assertEqual(
                state.document().source_sha256,
                parse_ini(path).source_sha256,
            )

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
        old_widgets = list(pool._section_lists.values())

        state.replace_document(make_doc(sections=sections))

        top_levels = QApplication.topLevelWidgets()
        self.assertTrue(all(widget.parent() is pool._sections_container for widget in old_widgets))
        self.assertTrue(all(widget not in top_levels for widget in old_widgets))
        self.assertTrue(all(not widget.isWindow() for widget in old_widgets))


if __name__ == "__main__":
    unittest.main()
