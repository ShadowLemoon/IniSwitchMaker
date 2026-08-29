from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QWidget

from app.core.migrator import MigrationCandidate, MigrationChange, member_key
from app.models import DrawIndexedMember
from app.ui.migration_dialog import MigrationMappingDialog

_APP = QApplication.instance() or QApplication([])


def draw(label: str, raw_args: str) -> DrawIndexedMember:
    return DrawIndexedMember("TextureOverrideBody", label, raw_args)


class MigrationMappingDialogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.parent = QWidget()
        self.parent.resize(860, 600)

    def tearDown(self) -> None:
        self.parent.close()
        _APP.processEvents()

    def test_single_candidate_is_selected_by_default(self) -> None:
        old_member = draw("身体 (100)", "0, 100, 0")
        candidate = draw("身体 (200)", "0, 200, 0")
        dialog = MigrationMappingDialog(
            [
                MigrationChange(
                    old_member=old_member,
                    old_vertex_count=100,
                    candidates=(MigrationCandidate(candidate, 200),),
                )
            ],
            parent=self.parent,
        )

        dialog._try_accept()

        self.assertEqual(dialog.choices(), {member_key(old_member): candidate})

    def test_multiple_candidates_still_default_to_no_migration(self) -> None:
        old_member = draw("身体 (100)", "0, 100, 0")
        first_candidate = draw("身体 (200)", "0, 200, 0")
        second_candidate = draw("身体 (300)", "0, 300, 0")
        dialog = MigrationMappingDialog(
            [
                MigrationChange(
                    old_member=old_member,
                    old_vertex_count=100,
                    candidates=(
                        MigrationCandidate(first_candidate, 200),
                        MigrationCandidate(second_candidate, 300),
                    ),
                )
            ],
            parent=self.parent,
        )

        dialog._try_accept()

        self.assertEqual(dialog.choices(), {member_key(old_member): None})


if __name__ == "__main__":
    unittest.main()
