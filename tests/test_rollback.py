from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.core import rollback


class RollbackTests(unittest.TestCase):
    def setUp(self) -> None:
        self._old_root = rollback._PROJECT_ROOT_DEFAULT
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        rollback._PROJECT_ROOT_DEFAULT = self.root / "projects" / "ini-switch-maker"

    def tearDown(self) -> None:
        rollback._PROJECT_ROOT_DEFAULT = self._old_root
        self.tmp.cleanup()

    def test_create_rollback_point_writes_ini_and_meta(self) -> None:
        src = self.root / "mod" / "Hyacine.ini"
        src.parent.mkdir(parents=True)
        src.write_text("original", encoding="utf-8")

        entry = rollback.create_rollback_point(src, "before_save")

        self.assertTrue(entry.ini_path.is_file())
        self.assertEqual(entry.ini_path.suffixes, [".ini", ".bak"])
        self.assertTrue(entry.meta_path.is_file())
        self.assertEqual(entry.ini_path.read_text(encoding="utf-8"), "original")
        meta = json.loads(entry.meta_path.read_text(encoding="utf-8"))
        self.assertEqual(meta["reason"], "before_save")
        self.assertEqual(meta["source_ini_path"], str(src.resolve()))
        self.assertEqual(meta["size_bytes"], len("original"))

    def test_same_stem_different_paths_use_different_dirs(self) -> None:
        a = self.root / "a" / "Hyacine.ini"
        b = self.root / "b" / "Hyacine.ini"
        a.parent.mkdir(parents=True)
        b.parent.mkdir(parents=True)
        a.write_text("a", encoding="utf-8")
        b.write_text("b", encoding="utf-8")

        ea = rollback.create_rollback_point(a, "before_save")
        eb = rollback.create_rollback_point(b, "before_save")

        self.assertNotEqual(ea.ini_path.parent, eb.ini_path.parent)
        self.assertEqual(len(rollback.list_rollback_points(a)), 1)
        self.assertEqual(len(rollback.list_rollback_points(b)), 1)

    def test_list_rollback_points_returns_newest_first(self) -> None:
        src = self.root / "mod" / "Hyacine.ini"
        src.parent.mkdir(parents=True)
        src.write_text("one", encoding="utf-8")
        first = rollback.create_rollback_point(src, "before_save")
        src.write_text("two", encoding="utf-8")
        second = rollback.create_rollback_point(src, "before_save")

        entries = rollback.list_rollback_points(src)

        self.assertEqual([e.ini_path for e in entries], [second.ini_path, first.ini_path])

    def test_restore_rollback_point_overwrites_source(self) -> None:
        src = self.root / "mod" / "Hyacine.ini"
        src.parent.mkdir(parents=True)
        src.write_text("old", encoding="utf-8")
        entry = rollback.create_rollback_point(src, "before_save")
        src.write_text("new", encoding="utf-8")

        rollback.restore_rollback_point(entry)

        self.assertEqual(src.read_text(encoding="utf-8"), "old")

    def test_create_rollback_point_fails_when_source_missing(self) -> None:
        with self.assertRaises(rollback.RollbackError):
            rollback.create_rollback_point(self.root / "missing.ini", "before_save")

    def test_list_and_restore_legacy_ini_rollback_copies(self) -> None:
        src = self.root / "mod" / "Hyacine.ini"
        src.parent.mkdir(parents=True)
        src.write_text("old", encoding="utf-8")
        entry = rollback.create_rollback_point(src, "before_save")
        legacy = entry.ini_path.with_name(entry.ini_path.name.replace(".ini.bak", ".ini"))
        entry.ini_path.rename(legacy)
        src.write_text("new", encoding="utf-8")

        entries = rollback.list_rollback_points(src)

        self.assertEqual([e.ini_path for e in entries], [legacy])
        rollback.restore_rollback_point(entries[0])
        self.assertEqual(src.read_text(encoding="utf-8"), "old")


if __name__ == "__main__":
    unittest.main()
