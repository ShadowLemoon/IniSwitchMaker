from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.core import project
from app.core.ini_parser import parse_ini
from app.core.ini_writer import (
    group_key_section_conflicts,
    group_key_section_name,
    render_full_ini,
)
from app.core.migrator import apply_migration, member_key
from app.core.preview import render_group_snippet
from app.models import DrawIndexedMember, FixedGroup, Group, IniDocument


def make_doc(
    raw_lines: list[str] | None = None,
) -> IniDocument:
    return IniDocument(
        path=Path("sample.ini"),
        encoding="utf-8",
        line_ending="\n",
        raw_lines=list(raw_lines or []),
        sections={},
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


if __name__ == "__main__":
    unittest.main()
