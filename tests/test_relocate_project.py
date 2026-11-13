from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.core import project, rollback
from app.models import Group


class RelocateProjectTests(unittest.TestCase):
    def setUp(self) -> None:
        self._old = (project._PROJECT_ROOT_DEFAULT, rollback._PROJECT_ROOT_DEFAULT)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        pr = self.root / "projects" / "ini-switch-maker"
        project._PROJECT_ROOT_DEFAULT = pr
        rollback._PROJECT_ROOT_DEFAULT = pr

    def tearDown(self) -> None:
        project._PROJECT_ROOT_DEFAULT, rollback._PROJECT_ROOT_DEFAULT = self._old
        self.tmp.cleanup()

    def _ini(self, rel: str, text: str = "x") -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def _save(self, ini: Path, fp: str = "fp1") -> Path:
        return project.save_project(ini, fp, [Group(name="g", key="F1")])

    def test_moved_ini_with_same_fingerprint_is_candidate(self) -> None:
        old = self._ini("a/Mod.ini")
        self._save(old)
        old.unlink()
        new = self._ini("b/Mod.ini")
        found = project.find_relocation_candidates(new, "fp1")
        self.assertEqual([e.source_ini_path.resolve() for e in found], [old.resolve()])

    def test_no_candidate_when_source_exists_or_fingerprint_differs(self) -> None:
        old = self._ini("a/Mod.ini")
        self._save(old)
        new = self._ini("b/Mod.ini")
        self.assertEqual(project.find_relocation_candidates(new, "fp1"), [])
        old.unlink()
        self.assertEqual(project.find_relocation_candidates(new, "other"), [])
        self.assertEqual(project.find_relocation_candidates(new, ""), [])

    def test_no_candidate_when_new_path_already_has_project(self) -> None:
        old = self._ini("a/Mod.ini")
        self._save(old)
        old.unlink()
        new = self._ini("b/Mod.ini")
        self._save(new)
        self.assertEqual(project.find_relocation_candidates(new, "fp1"), [])

    def test_relocate_moves_project_and_deletes_old(self) -> None:
        old = self._ini("a/Mod.ini")
        old_file = self._save(old)
        old.unlink()
        new = self._ini("b/Renamed.ini")

        target = project.relocate_project(old_file, new)

        self.assertFalse(old_file.exists())
        self.assertEqual(target, project.project_path_for(new))
        data = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(data["source_ini_path"], str(new.resolve()))
        self.assertEqual(data["parts_fingerprint"], "fp1")
        self.assertEqual(data["groups"][0]["name"], "g")

    def test_relocate_refuses_to_overwrite_existing_project(self) -> None:
        old = self._ini("a/Mod.ini")
        old_file = self._save(old)
        old.unlink()
        new = self._ini("b/Mod.ini")
        existing = self._save(new, "fp2")
        before = existing.read_text(encoding="utf-8")

        with self.assertRaises(project.ProjectFileError):
            project.relocate_project(old_file, new)

        self.assertTrue(old_file.exists())
        self.assertEqual(existing.read_text(encoding="utf-8"), before)

    def test_relocate_moves_rollback_points(self) -> None:
        old = self._ini("a/Mod.ini", "v1")
        old_file = self._save(old)
        rollback.create_rollback_point(old, "before_save")
        old_resolved = old.resolve()
        old.unlink()
        new = self._ini("b/Mod.ini", "v2")

        project.relocate_project(old_file, new)

        self.assertEqual(rollback.list_rollback_points(old_resolved), [])
        points = rollback.list_rollback_points(new)
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0].source_ini_path.resolve(), new.resolve())
        self.assertEqual(points[0].ini_path.read_text(encoding="utf-8"), "v1")


if __name__ == "__main__":
    unittest.main()
