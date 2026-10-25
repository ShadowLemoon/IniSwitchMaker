"""写回时保留原 INI 分段标题的完整性和归属。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.core.ini_parser import parse_ini
from app.core.ini_writer import render_full_ini
from app.models import DrawIndexedMember, Group, IniDocument, StageSlot


# 摘自真实夜兰回滚文件：最后一个部位节直接连接 CommandList / Resources 分段。
YELAN_EXTRA = [
    "[TextureOverrideYelanExtra]",
    "hash = 82e14ea2",
    "match_first_index = 54042",
    "ib = ResourceYelanExtraIB",
    r"Resource\GIMI\LightMap = ref ResourceYelanExtraLightMap",
    r"Resource\GIMI\Diffuse = ref ResourceYelanExtraDiffuse",
    r"run = CommandList\GIMI\SetTextures",
    "; YelanExtra-vb0=f41a7730.txt (1241)",
    "drawindexed = 4356, 0, 0",
]
RESOURCE_DIVIDERS = [
    "",
    "; CommandList -----------------------",
    "",
    "",
    "; Resources -------------------------",
    "",
    "[ResourceYelanPosition]",
    "type = Buffer",
    "stride = 40",
    "filename = YelanPosition.buf",
]


def parse_lines(lines: list[str]) -> IniDocument:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "comments.ini"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        return parse_ini(path)


def group_for_section(doc: IniDocument, section: str) -> Group:
    members = [
        DrawIndexedMember(call.section, call.label, call.raw_args)
        for call in doc.sections[section]
    ]
    return Group(
        "部位",
        "VK_UP",
        slots=[StageSlot(var="$iswm_parts", members=members, stages=[list(range(len(members))), []])],
    )


class WriterCommentTests(unittest.TestCase):
    def test_yelan_managed_block_precedes_original_resource_dividers(self) -> None:
        doc = parse_lines(YELAN_EXTRA + RESOURCE_DIVIDERS)
        group = group_for_section(doc, "TextureOverrideYelanExtra")

        text = render_full_ini(doc, [group])

        self.assertIn("\n".join(RESOURCE_DIVIDERS), text)
        self.assertLess(
            text.index("; ISWM END SECTION TextureOverrideYelanExtra"),
            text.index("; CommandList -----------------------"),
        )
        self.assertLess(text.index("$active = 1"), text.index("; CommandList -----------------------"))
        for line in YELAN_EXTRA[1:7]:
            self.assertIn(line, text)

    def test_active_assignment_precedes_divider_in_unmanaged_target_section(self) -> None:
        divider = [
            "",
            "; -------------------------",
            "; Texture overrides",
            "; -------------------------",
            "",
            "[TextureOverrideBody]",
            "hash = abcdef12",
        ]
        doc = parse_lines([
            "[TextureOverridePosition]",
            "hash = 12345678",
            "vb0 = ResourcePosition",
            *divider,
        ])

        text = render_full_ini(doc, [])

        self.assertIn("\n".join(divider), text)
        self.assertLess(text.index("$active = 1"), text.index("; Texture overrides"))
        self.assertEqual(text.count("$active = 1"), 1)

    def test_moving_trailing_active_preserves_unconditional_assignment(self) -> None:
        doc = parse_lines([
            "[TextureOverridePosition]",
            "hash = 12345678",
            "if DRAW_TYPE == 1",
            "    $active = 1",
            "endif",
            "",
            "; Resources -------------------------",
            "$active = 1",
            "",
            "[ResourcePosition]",
            "filename = position.buf",
        ])

        for _ in range(3):
            text = render_full_ini(doc, [])
            self.assertIn("if DRAW_TYPE == 1\n    $active = 1\nendif\n$active = 1", text)
            self.assertEqual(sum(line.strip() == "$active = 1" for line in text.splitlines()), 2)
            self.assertLess(text.index("\n$active = 1"), text.index("; Resources -------------------------"))
            doc = parse_lines(text.splitlines())

    def test_multi_line_constants_title_is_not_split(self) -> None:
        title = [
            "; =========================",
            "; Constants -------------------------",
            "; Original variable declarations",
            "; =========================",
            "",
            "[Constants]",
            "global $original = 0",
        ]
        doc = parse_lines(["; Original mod", "", *title])

        text = render_full_ini(doc, [])

        self.assertIn("\n".join(title), text)
        self.assertLess(text.index("; ISWM END HEADER"), text.index(title[0]))
        self.assertTrue(text.startswith("; Original mod\n\n"))

    def test_constants_anchor_in_texture_section_trailer_is_preserved(self) -> None:
        title = [
            "; =========================",
            "; Constants -------------------------",
            "; =========================",
            "",
            "[Constants]",
            "global $original = 0",
        ]
        doc = parse_lines([*YELAN_EXTRA, "", *title])
        group = group_for_section(doc, "TextureOverrideYelanExtra")

        text = render_full_ini(doc, [group])

        self.assertIn("\n".join(title), text)
        self.assertLess(
            text.index("; ISWM END SECTION TextureOverrideYelanExtra"),
            text.index("; ISWM BEGIN HEADER"),
        )
        self.assertLess(text.index("; ISWM END HEADER"), text.index(title[0]))

    def test_divider_before_real_section_commands_is_not_moved(self) -> None:
        lines = [
            *YELAN_EXTRA,
            "",
            "; Resource bindings -------------------------",
            "if DRAW_TYPE == 1",
            "    ps-t0 = ResourceDiffuse",
            "endif",
            *RESOURCE_DIVIDERS,
        ]
        doc = parse_lines(lines)
        group = group_for_section(doc, "TextureOverrideYelanExtra")

        text = render_full_ini(doc, [group])

        self.assertIn(
            "; Resource bindings -------------------------\n"
            "if DRAW_TYPE == 1\n    ps-t0 = ResourceDiffuse\nendif",
            text,
        )
        self.assertLess(
            text.index("; Resource bindings -------------------------"),
            text.index("; ISWM BEGIN SECTION TextureOverrideYelanExtra"),
        )
        self.assertIn("\n".join(RESOURCE_DIVIDERS), text)

    def test_previously_misplaced_managed_block_is_reinserted_before_dividers(self) -> None:
        lines = [
            *YELAN_EXTRA[:7],
            *RESOURCE_DIVIDERS[:6],
            "; ISWM BEGIN SECTION TextureOverrideYelanExtra",
            *YELAN_EXTRA[7:],
            "; ISWM END SECTION TextureOverrideYelanExtra",
            "$active = 1",
            *RESOURCE_DIVIDERS[6:],
        ]
        doc = parse_lines(lines)
        group = group_for_section(doc, "TextureOverrideYelanExtra")

        for _ in range(3):
            text = render_full_ini(doc, [group])
            self.assertIn("\n".join(RESOURCE_DIVIDERS), text)
            self.assertLess(
                text.index("; ISWM END SECTION TextureOverrideYelanExtra"),
                text.index("; CommandList -----------------------"),
            )
            self.assertEqual(text.count("; ISWM BEGIN SECTION TextureOverrideYelanExtra"), 1)
            doc = parse_lines(text.splitlines())

    def test_collection_comment_and_dividers_stay_stable_on_repeated_write(self) -> None:
        lines = [
            "[TextureOverridePosition]",
            "hash = 12345678",
            "vb0 = ResourcePosition",
            "",
            *YELAN_EXTRA,
            "; YelanExtra",
            "; 配饰 (10)",
            "drawindexed = 30, 4356, 0",
            *RESOURCE_DIVIDERS,
        ]
        doc = parse_lines(lines)
        group = group_for_section(doc, "TextureOverrideYelanExtra")
        first = render_full_ini(doc, [group])

        for _ in range(3):
            doc = parse_lines(first.splitlines())
            second = render_full_ini(doc, [group])
            self.assertEqual(
                [line for line in first.splitlines() if line.strip()],
                [line for line in second.splitlines() if line.strip()],
            )
            self.assertEqual(second.count("; YelanExtra\n"), 1)
            self.assertIn("\n".join(RESOURCE_DIVIDERS), second)
            first = second

    def test_non_numeric_parenthesized_comment_is_not_removed_as_part_label(self) -> None:
        doc = parse_lines([
            *YELAN_EXTRA[:7],
            "; Resource group (keep this comment)",
            "drawindexed = 4356, 0, 0",
            *RESOURCE_DIVIDERS,
        ])
        group = group_for_section(doc, "TextureOverrideYelanExtra")

        text = render_full_ini(doc, [group])

        self.assertIn("; Resource group (keep this comment)", text)
        self.assertIn("drawindexed = 4356, 0, 0", text)

    def test_unmanaged_texture_section_and_its_dividers_are_unchanged(self) -> None:
        doc = parse_lines([
            "[TextureOverridePosition]",
            "hash = 12345678",
            "$active = 1",
            "",
            *YELAN_EXTRA,
            *RESOURCE_DIVIDERS,
        ])

        text = render_full_ini(doc, [])

        self.assertIn("\n".join(YELAN_EXTRA + RESOURCE_DIVIDERS), text)

    def test_divider_styles_without_leading_blank_stay_before_next_section(self) -> None:
        for separator in ("---", "===", "___", "***"):
            with self.subTest(separator=separator):
                trailer = [
                    f"; {separator}",
                    "; Resources",
                    f"; {separator}",
                    "[ResourceYelanPosition]",
                    "filename = YelanPosition.buf",
                ]
                doc = parse_lines(YELAN_EXTRA + trailer)
                group = group_for_section(doc, "TextureOverrideYelanExtra")

                text = render_full_ini(doc, [group])

                self.assertIn("\n".join(trailer), text)
                self.assertLess(text.index("$active = 1"), text.index("\n".join(trailer)))

    def test_file_footer_stays_after_managed_content(self) -> None:
        footer = ["", "; End -------------------------", "; Original author notes"]
        doc = parse_lines(YELAN_EXTRA + footer)
        group = group_for_section(doc, "TextureOverrideYelanExtra")

        text = render_full_ini(doc, [group])

        self.assertTrue(text.rstrip().endswith("\n".join(footer).rstrip()))
        self.assertLess(text.index("$active = 1"), text.index("; End -------------------------"))

    def test_original_crlf_line_endings_are_preserved(self) -> None:
        doc = parse_lines(YELAN_EXTRA + RESOURCE_DIVIDERS)
        doc.line_ending = "\r\n"
        group = group_for_section(doc, "TextureOverrideYelanExtra")

        text = render_full_ini(doc, [group])

        self.assertIn("\r\n".join(RESOURCE_DIVIDERS), text)
        self.assertNotIn("\n", text.replace("\r\n", ""))

    def test_repository_samples_keep_original_dividers_and_parts(self) -> None:
        samples = Path(__file__).resolve().parents[1] / "samples"
        for path in sorted(samples.glob("*.ini")):
            with self.subTest(sample=path.name):
                doc = parse_ini(path)
                groups = [group_for_section(doc, section) for section in doc.sections]
                for i, group in enumerate(groups):
                    group.slots[0].var = f"$iswm_parts{i}"
                first = render_full_ini(doc, groups)
                parsed = parse_lines(first.splitlines())
                second = render_full_ini(parsed, groups)
                start = next(i for i, line in enumerate(doc.raw_lines) if line.startswith("; CommandList ---"))
                end = next(i for i in range(start, len(doc.raw_lines)) if doc.raw_lines[i].startswith("["))
                trailer = "\n".join(doc.raw_lines[start:end + 1])

                self.assertIn(trailer, first.replace("\r\n", "\n"))
                self.assertEqual(parsed.parts_fingerprint, doc.parts_fingerprint)
                self.assertEqual(
                    [line for line in first.splitlines() if line.strip()],
                    [line for line in second.splitlines() if line.strip()],
                )


if __name__ == "__main__":
    unittest.main()
