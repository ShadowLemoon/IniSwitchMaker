from __future__ import annotations

import unittest
from pathlib import Path

from app.core.migrator import (
    apply_migration,
    member_key,
    parse_label_signature,
    prepare_migration,
)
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


def make_doc(calls: list[DrawCall]) -> IniDocument:
    sections: dict[str, list[DrawCall]] = {}
    for call in calls:
        sections.setdefault(call.section, []).append(call)
    return IniDocument(
        path=Path("test.ini"),
        encoding="utf-8",
        line_ending="\n",
        raw_lines=[],
        sections=sections,
    )


def member(section: str, label: str, raw_args: str) -> DrawIndexedMember:
    return DrawIndexedMember(section=section, label=label, raw_args=raw_args)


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


class MigratorTests(unittest.TestCase):
    def test_parse_label_signature(self) -> None:
        signature = parse_label_signature("  护肩 (351) ")
        self.assertIsNotNone(signature)
        self.assertEqual(signature.name, "护肩")
        self.assertEqual(signature.vertex_count, 351)
        self.assertIsNone(parse_label_signature("护肩"))

    def test_same_name_and_count_updates_raw_args(self) -> None:
        old = member("[TextureOverrideBody]", "护肩 (351)", "1518, 612, 0")
        new = member("[TextureOverrideBody]", "护肩 (351)", "1600, 800, 0")
        group = legacy_group("服装", "VK_UP", "$coat", [old], [[0]])
        prep = prepare_migration(make_doc([
            DrawCall(new.section, 0, new.label, new.raw_args, 1, False),
        ]), [group], FixedGroup())

        self.assertEqual(prep.changes, [])
        self.assertEqual(prep.unavailable, set())
        result = apply_migration([group], FixedGroup(), prep.resolved)
        slot = result.groups[0].slots[0]
        self.assertEqual(slot.members, [new])
        self.assertEqual(slot.stages, [[0]])

    def test_vertex_count_change_is_pending_and_selection_reindexes_stages(self) -> None:
        old_a = member("Body", "护肩 (351)", "1518, 612, 0")
        old_b = member("Body", "背 (200)", "100, 0, 0")
        new_a = member("Body", "护肩 (400)", "1800, 900, 0")
        group = legacy_group("组", "VK_UP", "$v", [old_a, old_b], [[0, 1], [1]])
        prep = prepare_migration(make_doc([
            DrawCall(new_a.section, 0, new_a.label, new_a.raw_args, 1, False),
            DrawCall(old_b.section, 1, old_b.label, old_b.raw_args, 2, False),
        ]), [group], FixedGroup())

        self.assertEqual(len(prep.changes), 1)
        change = prep.changes[0]
        self.assertEqual(change.old_vertex_count, 351)
        self.assertEqual([c.vertex_count for c in change.candidates], [400])
        result = apply_migration(
            [group], FixedGroup(),
            {
                **prep.resolved,
                member_key(old_a): new_a,
            },
        )
        slot = result.groups[0].slots[0]
        self.assertEqual(slot.members, [new_a, old_b])
        self.assertEqual(slot.stages, [[0, 1], [1]])

    def test_unselected_member_is_removed_and_stage_indices_are_compacted(self) -> None:
        old_a = member("Body", "A (1)", "1, 0, 0")
        old_b = member("Body", "B (2)", "2, 1, 0")
        old_c = member("Body", "C (3)", "3, 3, 0")
        group = legacy_group("组", "VK_UP", "$v", [old_a, old_b, old_c], [[0, 2], [1, 2]])
        result = apply_migration(
            [group], FixedGroup(), {member_key(old_a): old_a, member_key(old_c): old_c}
        )

        slot = result.groups[0].slots[0]
        self.assertEqual(slot.members, [old_a, old_c])
        self.assertEqual(slot.stages, [[0, 1], [1]])
        self.assertEqual(result.removed_count, 1)

    def test_multiple_changed_counts_are_exposed_as_choices(self) -> None:
        old = member("Body", "护肩 (351)", "1, 0, 0")
        candidates = [
            member("Body", "护肩 (400)", "2, 0, 0"),
            member("Body", "护肩 (500)", "3, 0, 0"),
        ]
        group = legacy_group("组", "VK_UP", "$v", [old], [[0]])
        prep = prepare_migration(
            make_doc([
                DrawCall(item.section, index, item.label, item.raw_args, index + 1, False)
                for index, item in enumerate(candidates)
            ]),
            [group], FixedGroup(),
        )
        self.assertEqual(
            [candidate.vertex_count for candidate in prep.changes[0].candidates],
            [400, 500],
        )

    def test_fixed_member_uses_same_mapping_and_can_be_removed(self) -> None:
        old = member("Body", "帽子 (100)", "1, 0, 0")
        new = member("Body", "帽子 (120)", "2, 0, 0")
        doc = make_doc([DrawCall(new.section, 0, new.label, new.raw_args, 1, False)])
        prep = prepare_migration(doc, [], FixedGroup([old]))
        self.assertEqual(len(prep.changes), 1)

        kept = apply_migration([], FixedGroup([old]), {member_key(old): new})
        removed = apply_migration([], FixedGroup([old]), {})
        self.assertEqual(kept.fixed_group, FixedGroup([new]))
        self.assertEqual(removed.fixed_group, FixedGroup())

    def test_exact_match_has_priority_over_signature_match(self) -> None:
        old_changed = member("Body", "护肩 (351)", "old, 0, 0")
        old_exact = member("Body", "护肩 (351)", "new, 0, 0")
        new = member("Body", "护肩 (351)", "new, 0, 0")
        group = legacy_group("组", "VK_UP", "$v", [old_changed, old_exact], [[0, 1]])
        prep = prepare_migration(
            make_doc([DrawCall(new.section, 0, new.label, new.raw_args, 1, False)]),
            [group], FixedGroup(),
        )
        self.assertEqual(prep.resolved, {member_key(old_exact): new})
        self.assertIn(member_key(old_changed), prep.unavailable)

    def test_simple_skip_member_survives_drawcall_migration(self) -> None:
        old = member("Body", "护肩 (351)", "old, 0, 0")
        skip = SimpleSkipMember(
            section="TextureOverrideSimpleSkipIB", hash="12345678"
        )
        group = legacy_group("组", "VK_UP", "$v", [old, skip], [[0, 1]])

        prep = prepare_migration(make_doc([]), [group], FixedGroup())
        result = apply_migration([group], FixedGroup(), prep.resolved)

        slot = result.groups[0].slots[0]
        self.assertEqual(slot.members, [skip])
        self.assertEqual(slot.stages, [[0]])
        self.assertEqual(result.kept_count, 1)
        self.assertEqual(result.removed_count, 1)

    def test_fixed_simple_skip_survives_drawcall_migration(self) -> None:
        skip = SimpleSkipMember(
            section="TextureOverrideAlwaysSkipIB", hash="12345678"
        )

        prep = prepare_migration(make_doc([]), [], FixedGroup([skip]))
        result = apply_migration([], FixedGroup([skip]), prep.resolved)

        self.assertEqual(prep.resolved, {})
        self.assertEqual(result.fixed_group, FixedGroup([skip]))
        self.assertEqual(result.kept_count, 1)
        self.assertEqual(result.removed_count, 0)

    def test_section_change_is_not_a_candidate(self) -> None:
        old = member("OldBody", "护肩 (351)", "1, 0, 0")
        new = member("NewBody", "护肩 (400)", "2, 0, 0")
        group = legacy_group("组", "VK_UP", "$v", [old], [[0]])
        prep = prepare_migration(
            make_doc([DrawCall(new.section, 0, new.label, new.raw_args, 1, False)]),
            [group], FixedGroup(),
        )
        self.assertEqual(prep.changes, [])
        self.assertEqual(prep.unavailable, {member_key(old)})

    def test_nested_children_are_migrated_recursively(self) -> None:
        old_parent = member("Body", "服装 (500)", "1, 0, 0")
        old_child = member("Body", "丝袜 (200)", "2, 0, 0")
        new_parent = member("Body", "服装 (500)", "9, 0, 0")
        new_child = member("Body", "丝袜 (200)", "8, 0, 0")
        child = legacy_group("腿部", "VK_DOWN", "$leg")
        child.slots[0].members = [old_child]
        child.slots[0].stages = [[0]]
        parent = Group(
            name="服装",
            key="VK_UP",
            slots=[
                StageSlot(var="$coat", members=[old_parent], stages=[[0]]),
                StageSlot(
                    parent_slot=0, parent_stage=0, var="$coatB",
                    members=[old_parent], stages=[[0]],
                ),
            ],
            children=[child],
        )
        resolved = {
            member_key(old_parent): new_parent,
            member_key(old_child): new_child,
        }
        result = apply_migration([parent], FixedGroup(), resolved)

        migrated_parent = result.groups[0]
        self.assertEqual(migrated_parent.slots[0].members, [new_parent])
        self.assertEqual(migrated_parent.slots[1].members, [new_parent])
        self.assertEqual(migrated_parent.slots[1].parent_stage, 0)
        migrated_child = migrated_parent.children[0]
        self.assertEqual(migrated_child.slots[0].members, [new_child])
        self.assertEqual(migrated_child.slots[0].var, "$leg")
        self.assertEqual(migrated_child.slots[0].parent_stage, 0)
        self.assertEqual(result.removed_count, 0)
        self.assertEqual(result.kept_count, 3)


if __name__ == "__main__":
    unittest.main()