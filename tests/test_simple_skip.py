from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.core import project
from app.core.ini_parser import parse_ini
from app.core.ini_writer import render_full_ini
from app.core.preview import render_group_snippet
from app.models import (
    DrawIndexedMember,
    FixedGroup,
    Group,
    IniDocument,
    SimpleSkipMember,
    StageSlot,
    SwitchMember,
)
from app.ui.state import AppState


def simple_skip(section: str, hash_value: str) -> SimpleSkipMember:
    return SimpleSkipMember(section=section, hash=hash_value)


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


class SimpleSkipTests(unittest.TestCase):
    def test_member_types_do_not_expose_each_others_fields(self) -> None:
        draw = DrawIndexedMember(
            section="TextureOverrideBody",
            label="Part (1)",
            raw_args="1, 2, 3",
        )
        skip = simple_skip("TextureOverrideSimpleSkipIB", "12345678")

        self.assertFalse(hasattr(draw, "hash"))
        self.assertFalse(hasattr(skip, "label"))
        self.assertFalse(hasattr(skip, "raw_args"))
        self.assertEqual(skip.name, "SimpleSkipIB")

    def _doc(self, raw_lines: list[str]) -> IniDocument:
        return IniDocument(
            path=Path("test.ini"),
            encoding="utf-8",
            line_ending="\n",
            raw_lines=raw_lines,
        )

    def test_parser_collects_all_unmanaged_section_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.ini"
            path.write_text(
                "\n".join([
                    "[Constants]",
                    "global $x = 0",
                    "; ISWM BEGIN SIMPLE SKIP TextureOverrideOwnedIB",
                    "[TextureOverrideOwnedIB]",
                    "hash = 12345678",
                    "handling = skip",
                    "; ISWM END SIMPLE SKIP TextureOverrideOwnedIB",
                    "[ResourceBody]",
                    "filename = body.buf",
                    "",
                ]),
                encoding="utf-8",
            )
            doc = parse_ini(path)

        self.assertEqual(doc.source_section_names, ["Constants", "ResourceBody"])

    def test_parser_ignores_simple_skip_managed_condition(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.ini"
            path.write_text(
                "\n".join([
                    "; ISWM BEGIN SIMPLE SKIP TextureOverrideOwnedIB",
                    "[TextureOverrideOwnedIB]",
                    "hash = 12345678",
                    "if $ib == 1",
                    "    handling = skip",
                    "endif",
                    "; ISWM END SIMPLE SKIP TextureOverrideOwnedIB",
                    "",
                ]),
                encoding="utf-8",
            )
            doc = parse_ini(path)

        self.assertFalse(any("用户切换条件块" in warning for warning in doc.warnings))
        self.assertEqual(doc.source_section_names, [])

    def test_unchecked_stages_render_handling_skip(self) -> None:
        member = simple_skip("TextureOverrideSimpleSkipIB", "12345678")
        group = legacy_group("IB", "VK_UP", "$ib", [member], [[], [0], [0]])
        text = render_full_ini(
            self._doc([
                "[TextureOverrideBody]",
                "hash = abcdef12",
                "match_first_index = 0",
            ]),
            [group],
            simple_skips=[member],
        )

        self.assertIn("[TextureOverrideSimpleSkipIB]", text)
        self.assertIn("hash = 12345678", text)
        self.assertIn("if $ib == 0\n    handling = skip", text)
        self.assertNotIn("$ib == 1\n    handling = skip", text)
        self.assertNotIn("$ib == 2\n    handling = skip", text)

    def test_group_preview_uses_unchecked_simple_skip_stages(self) -> None:
        member = simple_skip("TextureOverrideSimpleSkipIB", "12345678")
        group = legacy_group("IB", "VK_UP", "$ib", [member], [[], [0]])

        preview = render_group_snippet(group)

        self.assertIn("if $ib == 0\n    handling = skip", preview)
        self.assertNotIn("$ib == 1\n    handling = skip", preview)

    def test_all_checked_stages_do_not_render_simple_skip_section(self) -> None:
        member = simple_skip("TextureOverrideSimpleSkipIB", "12345678")
        group = legacy_group("IB", "VK_UP", "$ib", [member], [[0], [0]])

        full_text = render_full_ini(
            self._doc(["[TextureOverrideBody]", "hash = abcdef12"]),
            [group],
            simple_skips=[member],
        )
        preview = render_group_snippet(group)

        self.assertNotIn("[TextureOverrideSimpleSkipIB]", full_text)
        self.assertNotIn("[TextureOverrideSimpleSkipIB]", preview)

    def test_mixed_group_renders_drawindexed_and_simple_skip(self) -> None:
        draw = DrawIndexedMember(
            section="TextureOverrideBody",
            label="Part (1)",
            raw_args="1, 2, 3",
        )
        skip = simple_skip("TextureOverrideSimpleSkipIB", "12345678")
        group = legacy_group("Mix", "VK_UP", "$mix", [draw, skip], [[0], [1]])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mixed.ini"
            path.write_text(
                "\n".join([
                    "[TextureOverrideBody]",
                    "hash = abcdef12",
                    "match_first_index = 0",
                    "; Part (1)",
                    "drawindexed = 1, 2, 3",
                    "",
                ]),
                encoding="utf-8",
            )
            text = render_full_ini(
                parse_ini(path),
                [group],
                simple_skips=[skip],
            )

        normalized = text.replace("\r\n", "\n")
        self.assertIn("; --- 切换组 Mix ---", normalized)
        self.assertIn("    drawindexed = 1, 2, 3", normalized)
        self.assertIn("[TextureOverrideSimpleSkipIB]", normalized)
        self.assertIn("if $mix == 0\n    handling = skip", normalized)
        self.assertNotIn("if $mix == 1\n    handling = skip", normalized)

    def test_saved_simple_skip_does_not_change_parts_fingerprint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.ini"
            source.write_text(
                "\n".join([
                    "[TextureOverrideBody]",
                    "hash = abcdef12",
                    "match_first_index = 0",
                    "; Part (1)",
                    "drawindexed = 1, 2, 3",
                    "; Part (1)",
                    "drawindexed = 1, 2, 3",
                    "",
                ]),
                encoding="utf-8",
            )
            before = parse_ini(source)
            member = simple_skip("TextureOverrideSimpleSkipIB", "12345678")
            group = legacy_group("IB", "VK_UP", "$ib", [member], [[0]])
            source.write_bytes(
                render_full_ini(before, [group], simple_skips=[member]).encode("utf-8")
            )
            after = parse_ini(source)

        self.assertEqual(after.parts_fingerprint, before.parts_fingerprint)
        self.assertFalse(any("用户切换条件块" in warning for warning in after.warnings))

    def test_second_render_replaces_managed_simple_skip_block(self) -> None:
        member = simple_skip("TextureOverrideSimpleSkipIB", "12345678")
        group = legacy_group("IB", "VK_UP", "$ib", [member], [[]])
        first = render_full_ini(
            self._doc(["[TextureOverrideBody]", "hash = abcdef12"]),
            [group],
            simple_skips=[member],
        )
        second = render_full_ini(
            self._doc(first.splitlines()),
            [group],
            simple_skips=[member],
        )

        self.assertEqual(second.count("[TextureOverrideSimpleSkipIB]"), 1)
        self.assertEqual(second.count("; ISWM BEGIN SIMPLE SKIP"), 1)

    def test_section_name_conflicts_with_any_existing_section(self) -> None:
        member = simple_skip("TextureOverrideBody", "12345678")
        group = legacy_group("IB", "VK_UP", "$ib", [member], [[0]])
        with self.assertRaisesRegex(ValueError, "已有 Section 重复"):
            render_full_ini(
                self._doc(["[TextureOverrideBody]", "hash = abcdef12"]),
                [group],
                simple_skips=[member],
            )

    def test_section_name_requires_fixed_textureoverride_prefix(self) -> None:
        member = simple_skip("ResourceSimpleSkipIB", "12345678")
        group = legacy_group("IB", "VK_UP", "$ib", [member], [[0]])
        with self.assertRaisesRegex(ValueError, "前缀必须是 TextureOverride"):
            render_full_ini(
                self._doc(["[ResourceBody]", "filename = body.buf"]),
                [group],
                simple_skips=[member],
            )

    def test_section_name_requires_suffix_after_fixed_prefix(self) -> None:
        member = simple_skip("TextureOverride", "12345678")
        group = legacy_group("IB", "VK_UP", "$ib", [member], [[0]])
        with self.assertRaisesRegex(ValueError, "必须包含 TextureOverride 后缀"):
            render_full_ini(
                self._doc(["[ResourceBody]", "filename = body.buf"]),
                [group],
                simple_skips=[member],
            )

    def test_section_name_rejects_tab_used_by_drag_payload(self) -> None:
        member = simple_skip("TextureOverride\tSimpleSkipIB", "12345678")
        group = legacy_group("IB", "VK_UP", "$ib", [member], [[0]])
        with self.assertRaisesRegex(ValueError, "Section 名无效"):
            render_full_ini(
                self._doc(["[ResourceBody]", "filename = body.buf"]),
                [group],
                simple_skips=[member],
            )

    def test_legacy_group_member_backfills_simple_skip_pool(self) -> None:
        old_root = project._PROJECT_ROOT_DEFAULT
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                project._PROJECT_ROOT_DEFAULT = root / "data"
                ini_path = root / "mod.ini"
                target = project.project_path_for(ini_path)
                target.write_text(
                    """{
  "groups": [{
    "name": "IB",
    "var": "$ib",
    "key": "VK_UP",
    "stages": [[]],
    "members": [{
      "kind": "simple_skip",
      "section": "TextureOverrideSimpleSkipIB",
      "hash": "12345678"
    }]
  }],
  "fixed_members": [],
  "game": "auto",
  "parts_fingerprint": "fingerprint"
}""",
                    encoding="utf-8",
                )
                loaded = project.load_project(ini_path)
        finally:
            project._PROJECT_ROOT_DEFAULT = old_root

        self.assertIsNotNone(loaded)
        groups, _fixed, simple_skips, _game, _fingerprint = loaded
        self.assertEqual(simple_skips, groups[0].slots[0].members)
        text = render_full_ini(
            self._doc(["[TextureOverrideBody]", "hash = abcdef12"]),
            groups,
            simple_skips=simple_skips,
        )
        self.assertIn("[TextureOverrideSimpleSkipIB]", text)

    def test_project_load_merges_partially_missing_simple_skip_pool(self) -> None:
        old_root = project._PROJECT_ROOT_DEFAULT
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                project._PROJECT_ROOT_DEFAULT = root / "data"
                ini_path = root / "mod.ini"
                target = project.project_path_for(ini_path)
                target.write_text(
                    """{
  "groups": [{
    "name": "IB",
    "var": "$ib",
    "key": "VK_UP",
    "stages": [[]],
    "members": [{
      "kind": "simple_skip",
      "section": "TextureOverrideAssignedSkipIB",
      "hash": "87654321"
    }]
  }],
  "simple_skips": [{
    "kind": "simple_skip",
    "section": "TextureOverrideUnassignedSkipIB",
    "hash": "12345678"
  }],
  "fixed_members": [],
  "game": "auto",
  "parts_fingerprint": "fingerprint"
}""",
                    encoding="utf-8",
                )
                loaded = project.load_project(ini_path)
        finally:
            project._PROJECT_ROOT_DEFAULT = old_root

        self.assertIsNotNone(loaded)
        groups, _fixed, simple_skips, _game, _fingerprint = loaded
        self.assertEqual(
            [(member.section, member.hash) for member in simple_skips],
            [
                ("TextureOverrideUnassignedSkipIB", "12345678"),
                ("TextureOverrideAssignedSkipIB", "87654321"),
            ],
        )
        text = render_full_ini(
            self._doc(["[TextureOverrideBody]", "hash = abcdef12"]),
            groups,
            simple_skips=simple_skips,
        )
        self.assertIn("[TextureOverrideAssignedSkipIB]", text)

    def test_project_loads_legacy_members_without_kind(self) -> None:
        old_root = project._PROJECT_ROOT_DEFAULT
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                project._PROJECT_ROOT_DEFAULT = root / "data"
                ini_path = root / "mod.ini"
                target = project.project_path_for(ini_path)
                target.write_text(
                    """{
  "groups": [{
    "name": "Mix",
    "var": "$mix",
    "key": "VK_UP",
    "stages": [[0, 1]],
    "members": [{
      "section": "TextureOverrideBody",
      "label": "Part (1)",
      "raw_args": "1, 2, 3"
    }, {
      "section": "TextureOverrideSimpleSkipIB",
      "hash": "12345678"
    }]
  }],
  "fixed_members": [{
    "section": "TextureOverrideHead",
    "label": "Head (2)",
    "raw_args": "2, 0, 0"
  }],
  "game": "auto",
  "parts_fingerprint": "fingerprint"
}""",
                    encoding="utf-8",
                )
                loaded = project.load_project(ini_path)
        finally:
            project._PROJECT_ROOT_DEFAULT = old_root

        self.assertIsNotNone(loaded)
        groups, fixed_group, simple_skips, _game, _fingerprint = loaded
        slot = groups[0].slots[0]
        self.assertIsInstance(slot.members[0], DrawIndexedMember)
        self.assertIsInstance(slot.members[1], SimpleSkipMember)
        self.assertIsInstance(fixed_group, FixedGroup)
        self.assertIsInstance(fixed_group.members[0], DrawIndexedMember)
        self.assertEqual(fixed_group.members[0].section, "TextureOverrideHead")
        self.assertEqual(simple_skips, [slot.members[1]])
        self.assertEqual(slot.stages, [[0, 1]])

    def test_project_v2_writes_explicit_member_kinds(self) -> None:
        old_root = project._PROJECT_ROOT_DEFAULT
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                project._PROJECT_ROOT_DEFAULT = root / "data"
                ini_path = root / "mod.ini"
                draw = DrawIndexedMember(
                    section="TextureOverrideBody",
                    label="Part (1)",
                    raw_args="1, 2, 3",
                )
                skip = simple_skip("TextureOverrideSimpleSkipIB", "12345678")
                group = legacy_group("Mix", "VK_UP", "$mix", [draw, skip], [[0], [1]])
                target = project.save_project(
                    ini_path,
                    "fingerprint",
                    [group],
                    fixed_group=FixedGroup([draw]),
                    simple_skips=[skip],
                )
                payload = json.loads(target.read_text(encoding="utf-8"))
        finally:
            project._PROJECT_ROOT_DEFAULT = old_root

        self.assertEqual(payload["format_version"], 2)
        self.assertEqual(payload["groups"][0]["slots"][0]["members"], [
            {
                "kind": "drawindexed",
                "section": "TextureOverrideBody",
                "label": "Part (1)",
                "raw_args": "1, 2, 3",
            },
            {
                "kind": "simple_skip",
                "section": "TextureOverrideSimpleSkipIB",
                "hash": "12345678",
            },
        ])
        self.assertEqual(payload["fixed_members"][0]["kind"], "drawindexed")
        self.assertEqual(payload["simple_skips"][0]["kind"], "simple_skip")

    def test_project_round_trip_preserves_pool_and_group_member(self) -> None:
        old_root = project._PROJECT_ROOT_DEFAULT
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                project._PROJECT_ROOT_DEFAULT = root / "data"
                ini_path = root / "mod.ini"
                member = simple_skip("TextureOverrideSimpleSkipIB", "12345678")
                group = legacy_group("IB", "VK_UP", "$ib", [member], [[0]])
                project.save_project(
                    ini_path,
                    "fingerprint",
                    [group],
                    simple_skips=[member],
                )

                loaded = project.load_project(ini_path)
        finally:
            project._PROJECT_ROOT_DEFAULT = old_root

        self.assertIsNotNone(loaded)
        groups, fixed_group, simple_skips, game, fingerprint = loaded
        self.assertEqual(fixed_group, FixedGroup())
        self.assertEqual(simple_skips, [member])
        self.assertEqual(groups[0].slots[0].members, [member])
        self.assertEqual(groups[0].slots[0].stages, [[0]])
        self.assertEqual(game, "auto")
        self.assertEqual(fingerprint, "fingerprint")

    def test_fixed_simple_skip_does_not_render_skip_section(self) -> None:
        member = simple_skip("TextureOverrideAlwaysSkipIB", "12345678")
        text = render_full_ini(
            self._doc(["[TextureOverrideBody]", "hash = abcdef12"]),
            [],
            simple_skips=[member],
            fixed_group=FixedGroup([member]),
        )

        self.assertNotIn("[TextureOverrideAlwaysSkipIB]", text)
        self.assertNotIn("; ISWM BEGIN SIMPLE SKIP TextureOverrideAlwaysSkipIB", text)
        self.assertNotIn("handling = skip", text)

    def test_simple_skip_cannot_be_fixed_and_group_managed(self) -> None:
        member = simple_skip("TextureOverrideSimpleSkipIB", "12345678")
        group = legacy_group("IB", "VK_UP", "$ib", [member], [[0]])
        with self.assertRaisesRegex(ValueError, "不能同时加入常显和切换组"):
            render_full_ini(
                self._doc(["[TextureOverrideBody]", "hash = abcdef12"]),
                [group],
                simple_skips=[member],
                fixed_group=FixedGroup([member]),
            )

    def test_fixed_simple_skip_round_trip_backfills_pool(self) -> None:
        old_root = project._PROJECT_ROOT_DEFAULT
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                project._PROJECT_ROOT_DEFAULT = root / "data"
                ini_path = root / "mod.ini"
                member = simple_skip("TextureOverrideAlwaysSkipIB", "12345678")
                project.save_project(
                    ini_path,
                    "fingerprint",
                    [],
                    fixed_group=FixedGroup([member]),
                )
                loaded = project.load_project(ini_path)
        finally:
            project._PROJECT_ROOT_DEFAULT = old_root

        self.assertIsNotNone(loaded)
        _groups, fixed_group, simple_skips, _game, _fingerprint = loaded
        self.assertEqual(fixed_group, FixedGroup([member]))
        self.assertEqual(simple_skips, [member])
        self.assertIsInstance(fixed_group.members[0], SimpleSkipMember)

    def test_state_syncs_fixed_simple_skip_edit_and_delete(self) -> None:
        state = AppState()
        member = simple_skip("TextureOverrideOldIB", "12345678")
        fixed_copy = simple_skip("TextureOverrideOldib", "12345678")
        state.set_simple_skips([member])
        state.set_fixed_group(FixedGroup([fixed_copy]))

        self.assertTrue(state.is_simple_skip_managed(member))
        state.update_simple_skip(member, "TextureOverrideNewIB", "87654321")
        dfg = state.default_fixed_group()
        self.assertIsNotNone(dfg)
        self.assertEqual(
            dfg.slots[0].members,
            [simple_skip("TextureOverrideNewIB", "87654321")],
        )

        state.remove_simple_skip(member)
        self.assertEqual(state.simple_skips(), [])
        self.assertEqual(dfg.slots[0].members, [])

    def test_state_does_not_fix_simple_skip_already_in_group(self) -> None:
        state = AppState()
        member = simple_skip("TextureOverrideSimpleSkipIB", "12345678")
        state.set_simple_skips([member])
        state.set_groups([legacy_group("IB", "VK_UP", "$ib", [member], [[0]])])

        state.toggle_fixed_member(member)

        self.assertEqual(state.fixed_group(), FixedGroup())
        self.assertTrue(state.is_simple_skip_managed(member))

    def test_drawindexed_member_has_bidirectional_owner_exclusion(self) -> None:
        member = DrawIndexedMember(
            section="TextureOverrideBody",
            label="Body (1)",
            raw_args="1, 0, 0",
        )

        fixed_state = AppState()
        fixed_state.set_groups([legacy_group("Body", "VK_UP", "$body", [], [[]])])
        self.assertTrue(fixed_state.toggle_fixed_member(member))
        self.assertIs(fixed_state.member_owner(member), fixed_state.default_fixed_group())
        self.assertFalse(fixed_state.add_member_to_current_group(member))
        self.assertEqual(fixed_state.groups()[0].slots[0].members, [])

        grouped_state = AppState()
        group = legacy_group("Body", "VK_UP", "$body", [], [[]])
        grouped_state.set_groups([group])
        self.assertTrue(grouped_state.add_member_to_current_group(member))
        self.assertIs(grouped_state.member_owner(member), group)
        self.assertFalse(grouped_state.toggle_fixed_member(member))
        self.assertEqual(grouped_state.fixed_group(), FixedGroup())


if __name__ == "__main__":
    unittest.main()