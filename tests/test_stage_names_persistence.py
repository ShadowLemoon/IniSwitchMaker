from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.core import project
from app.core.migrator import apply_migration, prepare_migration
from app.models import (
    DrawCall,
    DrawIndexedMember,
    FixedGroup,
    Group,
    IniDocument,
    StageSlot,
)


def _make_doc(path: Path, calls: list[DrawCall]) -> IniDocument:
    sections: dict[str, list[DrawCall]] = {}
    for call in calls:
        sections.setdefault(call.section, []).append(call)
    return IniDocument(
        path=path,
        encoding="utf-8",
        line_ending="\n",
        raw_lines=[],
        sections=sections,
        has_active=False,
        has_constants=False,
        has_present=False,
        has_user_switch_block=False,
        constants=[],
        key_bindings=[],
        existing_vars=set(),
        warnings=[],
        parts_fingerprint="fp-test",
    )


class StageNamesPersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old_root = project._PROJECT_ROOT_DEFAULT
        project._PROJECT_ROOT_DEFAULT = Path(self._tmp.name)

    def tearDown(self) -> None:
        project._PROJECT_ROOT_DEFAULT = self._old_root
        self._tmp.cleanup()

    def test_save_and_reload_preserves_nested_stage_names(self) -> None:
        ini = Path(self._tmp.name) / "char.ini"
        m0 = DrawIndexedMember("TextureOverrideBodyA", "穿鞋身体 (100)", "10, 0, 0")
        m1 = DrawIndexedMember("TextureOverrideBodyA", "白丝 (50)", "20, 10, 0")
        m2 = DrawIndexedMember("TextureOverrideBodyA", "裸腿 (50)", "30, 30, 0")
        child = Group(
            name="腿部",
            key="VK_DOWN",
            slots=[
                StageSlot(
                    parent_slot=0,
                    parent_stage=0,
                    var="$leg1",
                    members=[m1, m2],
                    stages=[[0], [1]],
                    stage_names=["白丝", "裸腿"],
                )
            ],
        )
        root = Group(
            name="鞋",
            key="VK_UP",
            slots=[
                StageSlot(
                    parent_slot=0,
                    parent_stage=0,
                    var="$shoes",
                    members=[m0, m1, m2],
                    stages=[[0, 1, 2], [0]],
                    stage_names=["穿鞋", "裸足"],
                )
            ],
            children=[child],
        )

        saved_path = project.save_project(
            ini,
            "fp-1",
            [root],
            game="hsr",
            fixed_group=FixedGroup(),
        )
        raw = json.loads(saved_path.read_text(encoding="utf-8"))
        self.assertEqual(raw["format_version"], project.FORMAT_VERSION)
        self.assertEqual(raw["groups"][0]["slots"][0]["stage_names"], ["穿鞋", "裸足"])
        self.assertEqual(
            raw["groups"][0]["children"][0]["slots"][0]["stage_names"],
            ["白丝", "裸腿"],
        )

        loaded = project.load_project(ini)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        groups, _fixed, _skips, game, fp = loaded
        self.assertEqual((fp, game), ("fp-1", "hsr"))
        self.assertEqual(groups[0].slots[0].stage_names, ["穿鞋", "裸足"])
        self.assertEqual(groups[0].children[0].slots[0].stage_names, ["白丝", "裸腿"])

    def test_empty_stage_names_are_omitted_from_json(self) -> None:
        ini = Path(self._tmp.name) / "unnamed.ini"
        root = Group(
            name="服装",
            key="VK_RIGHT",
            slots=[
                StageSlot(
                    var="$outfit",
                    members=[],
                    stages=[[], []],
                    stage_names=["", "   "],
                )
            ],
        )

        saved_path = project.save_project(ini, "fp-2", [root])
        raw = json.loads(saved_path.read_text(encoding="utf-8"))
        self.assertNotIn("stage_names", raw["groups"][0]["slots"][0])

        loaded = project.load_project(ini)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        groups, _fixed, _skips, _game, _fp = loaded
        self.assertEqual(groups[0].slots[0].stage_names, [])

    def test_legacy_v2_project_without_or_with_corrupt_stage_names_loads_cleanly(self) -> None:
        ini = Path(self._tmp.name) / "legacy.ini"
        proj_path = project.project_path_for(ini)
        payload = {
            "format_version": 2,
            "source_ini_path": str(ini),
            "parts_fingerprint": "fp-legacy",
            "saved_at": "2026-08-30T00:00:00+08:00",
            "game": "gi",
            "fixed_members": [],
            "groups": [
                {
                    "name": "旧组",
                    "key": "VK_F1",
                    "back": "",
                    "slots": [
                        {
                            "parent_slot": 0,
                            "parent_stage": 0,
                            "var": "$old1",
                            "stages": [[], []],
                            "members": [],
                        }
                    ],
                    "children": [],
                },
                {
                    "name": "异常名组",
                    "key": "VK_F2",
                    "back": "",
                    "slots": [
                        {
                            "parent_slot": 0,
                            "parent_stage": 0,
                            "var": "$old2",
                            "stages": [[], [], []],
                            "members": [],
                            "stage_names": ["首档", 123],
                        }
                    ],
                    "children": [],
                },
                {
                    "name": "非列表名组",
                    "key": "VK_F3",
                    "back": "",
                    "slots": [
                        {
                            "parent_slot": 0,
                            "parent_stage": 0,
                            "var": "$old3",
                            "stages": [[]],
                            "members": [],
                            "stage_names": "bad",
                        }
                    ],
                    "children": [],
                },
            ],
        }
        proj_path.write_text(json.dumps(payload), encoding="utf-8")

        loaded = project.load_project(ini)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        groups, _fixed, _skips, _game, _fp = loaded
        self.assertEqual(groups[0].slots[0].stage_names, [])
        self.assertEqual(groups[1].slots[0].stage_names, ["首档", "", ""])
        self.assertEqual(groups[2].slots[0].stage_names, [])

    def test_migration_preserves_nested_stage_names(self) -> None:
        ini = Path(self._tmp.name) / "mig.ini"
        old_base = DrawIndexedMember("TextureOverrideBodyA", "基础 (100)", "10, 0, 0")
        old_leg = DrawIndexedMember("TextureOverrideBodyA", "白丝 (50)", "20, 10, 0")
        child = Group(
            name="腿部",
            key="VK_DOWN",
            slots=[
                StageSlot(
                    parent_slot=0,
                    parent_stage=0,
                    var="$leg1",
                    members=[old_leg],
                    stages=[[0], []],
                    stage_names=["白丝", "裸腿"],
                )
            ],
        )
        root = Group(
            name="鞋",
            key="VK_UP",
            slots=[
                StageSlot(
                    parent_slot=0,
                    parent_stage=0,
                    var="$shoes",
                    members=[old_base, old_leg],
                    stages=[[0, 1], [0]],
                    stage_names=["穿鞋", "裸足"],
                )
            ],
            children=[child],
        )

        new_doc = _make_doc(
            ini,
            [
                DrawCall("TextureOverrideBodyA", 0, "基础 (100)", "99, 0, 0", 1, False),
                DrawCall("TextureOverrideBodyA", 1, "白丝 (50)", "88, 99, 0", 2, False),
            ],
        )
        prep = prepare_migration(new_doc, [root], FixedGroup())
        result = apply_migration([root], FixedGroup(), prep.resolved)

        self.assertEqual(result.groups[0].slots[0].stage_names, ["穿鞋", "裸足"])
        self.assertEqual(
            result.groups[0].children[0].slots[0].stage_names,
            ["白丝", "裸腿"],
        )
        # Ensure deep copy (mutating migrated doesn't mutate original)
        result.groups[0].slots[0].stage_names[0] = "改名"
        self.assertEqual(root.slots[0].stage_names[0], "穿鞋")


if __name__ == "__main__":
    unittest.main()
