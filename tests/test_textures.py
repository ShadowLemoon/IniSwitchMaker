from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.ini_parser import parse_ini
from app.core.ini_writer import render_full_ini
from app.core.project import load_project, load_texture_project, save_project
from app.core.textures import activation_condition, restore_texture_sources, scan_textures, validate_registration
from app.models.texture import ColorGroup, TextureProject, TextureResource


FIXTURE = r"""[Constants]
global $active0 = 0
[Present]
post $active0 = 0
[ShaderOverrideDetect]
hash = 11111111
$active0 = 1
[TextureOverrideMapA]
hash = abcdef12
; original map
this = ResourceDefault

[TextureOverrideMapB]
hash = ABCDEF12
this = ResourceDefault

[TextureOverrideBody]
hash = 22222222
Resource\ZZMI\Diffuse = ref ResourceDefault
Resource\GIMI\LightMap = ref ResourceDefault
; ps-t0 = ResourceDefault
ps-t1 = ResourceDefault
run = CommandList\ZZMI\SetTextures
[TextureOverrideBuffer]
hash = 12345678
this = ResourceBuffer
[ResourceBuffer]
type = Buffer
filename = body.buf
[ResourceDefault]
filename = default.dds
[ResourceRed]
filename = red.png
"""


class TextureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "test.ini"
        self.path.write_text(FIXTURE, encoding="utf-8")

    def doc(self):
        return parse_ini(self.path)

    def group(self):
        slots = self.doc().texture_slots
        return ColorGroup("配色", "VK_F2", "$switch1", "VK_F1", [s.id for s in slots], [{s.id: "ResourceDefault" for s in slots}, {slots[0].id: "ResourceRed"}, {}])

    def test_four_kinds_and_hash_dedup_not_buffer(self):
        slots, resources = scan_textures(FIXTURE.splitlines())
        self.assertEqual(len(slots), 5)
        self.assertEqual(len(slots[0].sources), 2)
        self.assertFalse(slots[0].reason)
        self.assertEqual({r.name for r in resources}, {"ResourceDefault", "ResourceRed"})
        self.assertEqual(slots[-2].sources[0].commented, True)

    def test_roundtrip_repeated_save_restore_every_source(self):
        original = self.doc()
        g = self.group()
        for _ in range(3):
            text = render_full_ini(self.doc(), [], color_groups=[g])
            self.assertEqual(text.count("hash = abcdef12"), 1)
            self.assertIn("condition = $active0 == 1", text)
            self.assertNotIn("global $active = 0", text)
            self.assertIn("back = VK_F1", text)
            self.assertLess(text.index("Resource\\ZZMI\\Diffuse = ref ResourceDefault"), text.index("run = CommandList\\ZZMI\\SetTextures"))
            self.path.write_text(text, encoding="utf-8", newline="")
            self.assertEqual(self.doc().parts_fingerprint, original.parts_fingerprint)
            self.assertEqual(len(self.doc().texture_slots), 5)
        restored = restore_texture_sources(text.splitlines())
        self.assertIn("; ps-t0 = ResourceDefault", restored)
        self.assertIn("[TextureOverrideMapB]", restored)
        released = render_full_ini(self.doc(), [])
        self.assertIn("[TextureOverrideMapB]", released)
        self.assertIn("; original map\nthis = ResourceDefault", released.replace("\r\n", "\n"))
        self.assertIn("; ps-t0 = ResourceDefault", released)

    def test_default_inheritance_and_registered_resources(self):
        g = self.group()
        g.stages[0][g.slots[0]] = "ResourceNew"
        text = render_full_ini(self.doc(), [], color_groups=[g], texture_resources=[TextureResource("ResourceNew", "new.dds", True), TextureResource("ResourceUnused", "unused.dds", True)])
        self.assertIn("[ResourceNew]", text)
        self.assertNotIn("[ResourceUnused]", text)
        self.assertEqual(g.resource_at(g.slots[0], 2), "ResourceNew")
        self.assertEqual(g.resource_at(g.slots[0], 1), "ResourceRed")

    def test_external_conditions_are_readonly(self):
        text = FIXTURE.replace("this = ResourceDefault", "this = ResourceDefault\nif $other == 1\nthis = ResourceRed\nendif", 1)
        slots, _ = scan_textures(text.splitlines())
        self.assertTrue(slots[0].reason)
        text = FIXTURE.replace("hash = abcdef12", "hash = abcdef12\nmatch_priority = 1")
        self.assertTrue(scan_textures(text.splitlines())[0][0].reason)

    def test_non_resource_reassignments_make_named_and_sampler_slots_readonly(self):
        for target in (r"Resource\ZZMI\Diffuse", r"Resource\GIMI\LightMap", "ps-t1"):
            for value in ("null", "copy ResourceRed", "ref ResourceMissing", "ResourceRed"):
                with self.subTest(target=target, value=value):
                    original = target + (" = ResourceDefault" if target == "ps-t1" else " = ref ResourceDefault")
                    text = FIXTURE.replace(original, original + "\n" + target + " = " + value)
                    slots, _ = scan_textures(text.splitlines())
                    slot = next(s for s in slots if s.sources[0].target == target)
                    self.assertTrue(slot.reason)
                    self.path.write_text(text, encoding="utf-8")
                    color = ColorGroup("配色", "VK_F2", "$switch1", slots=[slot.id], stages=[{slot.id: "ResourceRed"}, {}])
                    with self.assertRaisesRegex(ValueError, "只读"):
                        render_full_ini(self.doc(), [], color_groups=[color])

    def test_active_spacing_and_inline_comment_do_not_bypass_original_condition(self):
        for assignment in ("$active = 1", "$active=1", "$active = 1 ; detect only", "$ACTIVE = 1"):
            with self.subTest(assignment=assignment):
                text = FIXTURE.replace("$active0", "$active").replace("$active = 1", "if $flag == 1\n    " + assignment + "\nendif")
                text = text.replace("[ShaderOverrideDetect]", "[TextureOverrideDetect]")
                self.path.write_text(text, encoding="utf-8")
                result = render_full_ini(self.doc(), [], color_groups=[self.group()])
                restored = restore_texture_sources(result.splitlines())
                begin = restored.index("[TextureOverrideDetect]")
                end = restored.index("[TextureOverrideMapA]")
                body = [line for line in restored[begin:end] if line.strip()]
                self.assertEqual(body, ["[TextureOverrideDetect]", "hash = 11111111", "if $flag == 1", "    " + assignment, "endif"])

    def test_conflict_is_not_silently_resolved(self):
        slots, _ = scan_textures(FIXTURE.replace("hash = ABCDEF12\nthis = ResourceDefault", "hash = ABCDEF12\nthis = ResourceRed").splitlines())
        self.assertEqual(slots[0].defaults, ["ResourceDefault", "ResourceRed"])

    def test_invalid_resource_path(self):
        for path in ["../x.dds", "C:\\x.dds", "\\\\host\\x.dds", "/x.dds", "x\n[Constants]", "x.dds; evil"]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                validate_registration("New", path, set())
        self.assertEqual(validate_registration("New", "Textures/x.dds", set()), ("ResourceNew", "Textures/x.dds"))
        with self.assertRaises(ValueError):
            validate_registration("NEW", "x.dds", {"ResourceNew"})

    def test_activation_missing_and_ambiguous_blocked(self):
        self.assertEqual(activation_condition(FIXTURE.splitlines()), "$active0 == 1")
        with self.assertRaises(ValueError):
            activation_condition(["[TextureOverrideFace]", "this = ResourceFace"])
        with self.assertRaises(ValueError):
            activation_condition((FIXTURE + "[Constants]\nglobal $active1 = 0\n[ShaderOverrideSecond]\nhash = 44444444\n$active1 = 1\n").splitlines())

    def test_optional_fields_keep_legacy_contract(self):
        extras = TextureProject([self.group()], [TextureResource("ResourceNew", "new.dds", True)], ["color:0"])
        with patch("app.core.project._PROJECT_ROOT_DEFAULT", Path(self.tmp.name)):
            save_project(self.path, self.doc().parts_fingerprint, [], texture_project=extras)
            self.assertEqual(len(load_project(self.path)), 5)
            self.assertEqual(load_texture_project(self.path), extras)

    def test_mixed_hash_this_and_sampler_is_not_whole_section_takeover(self):
        text = FIXTURE.replace("; original map\nthis = ResourceDefault", "; original map\nthis = ResourceDefault\nps-t0 = ResourceRed")
        slots, _ = scan_textures(text.splitlines())
        self.assertTrue(slots[0].reason)
        self.path.write_text(text, encoding="utf-8", newline="")
        g = ColorGroup("配色", "VK_F2", "$switch1", slots=[slots[0].id], stages=[{slots[0].id: "ResourceDefault"}])
        with self.assertRaises(ValueError):
            render_full_ini(self.doc(), [], color_groups=[g])

    def test_template_activation_is_injected_without_ordinary_groups(self):
        text = "[TextureOverridePosition]\nhash = 11112222\nvb0 = ResourceBuffer\n" + FIXTURE[FIXTURE.index("[TextureOverrideMapA]"):]
        self.path.write_text(text, encoding="utf-8", newline="")
        g = self.group()
        result = render_full_ini(self.doc(), [], color_groups=[g])
        self.assertIn("global $active = 0", result)
        self.assertIn("condition = $active == 1", result)
        self.assertIn("$active = 1", result)
        self.assertIn("vb0 = ResourceBuffer\n$active = 1", result)
        self.path.write_text(result, encoding="utf-8", newline="")
        self.assertFalse(self.doc().texture_slots[0].reason)
        second = render_full_ini(self.doc(), [], color_groups=[g])
        self.assertIn("condition = $active == 1", second)

    def test_shader_mesh_without_declared_activation_is_blocked(self):
        text = "[ShaderOverrideOnly]\nhash = 11112222\nvb0 = ResourceBuffer\nps-t0 = ResourceDefault\n[ResourceDefault]\nfilename = default.dds\n"
        self.path.write_text(text, encoding="utf-8", newline="")
        identity = self.doc().texture_slots[0].id
        color = ColorGroup("配色", "VK_F2", "$switch1", slots=[identity], stages=[{identity: "ResourceDefault"}, {}])
        with self.assertRaisesRegex(ValueError, "激活来源"):
            render_full_ini(self.doc(), [], color_groups=[color])

    def test_custom_activation_does_not_leave_undeclared_default_active(self):
        from app.models import Group, StageSlot
        self.path.write_text(FIXTURE + "\n[TextureOverridePosition]\nhash = 11112222\nvb0 = ResourceBuffer\n", encoding="utf-8")
        color = self.group()
        color.stages = color.stages[:1]
        first = render_full_ini(self.doc(), [], color_groups=[color])
        self.assertNotIn("$active = 1", first)
        color.stages.append({})
        self.path.write_text(first, encoding="utf-8", newline="")
        second = render_full_ini(self.doc(), [], color_groups=[color])
        self.assertIn("condition = $active0 == 1", second)
        self.assertNotIn("$active = 1", second)
        ordinary = Group("部件", "VK_F9", slots=[StageSlot(var="$parts", stages=[[], []])])
        mixed = render_full_ini(self.doc(), [ordinary], color_groups=[color])
        self.assertIn("global $active = 0", mixed)
        self.assertIn("post $active = 0", mixed)
        self.assertIn("condition = $active == 1", mixed)
        self.assertIn("condition = $active0 == 1", mixed)
        self.path.write_text(mixed, encoding="utf-8", newline="")
        color_only = render_full_ini(self.doc(), [], color_groups=[color])
        self.assertIn("$active = 1", color_only)
        self.assertIn("global $active = 0", color_only)
        self.assertIn("post $active = 0", color_only)

    def test_resource_name_prefix_does_not_count_as_external_reference(self):
        new = TextureResource("ResourceNew", "new.dds", True)
        group = self.group()
        group.stages[1][group.slots[0]] = new.name
        text = render_full_ini(self.doc(), [], color_groups=[group], texture_resources=[new])
        text += "\n[ResourceNewer]\nfilename = newer.dds\n[CommandListExternal]\nps-t5 = ResourceNewer\nps-t6 = ResourceNew.extra\nps-t7 = ResourceNew-extra\n"
        self.path.write_text(text, encoding="utf-8", newline="")
        result = render_full_ini(self.doc(), [], texture_resources=[])
        self.assertNotIn("[ResourceNew]", result)
        self.assertIn("ps-t5 = ResourceNewer", result)
        self.assertIn("[ResourceNewer]", result)

    def test_external_changes_to_managed_texture_are_never_discarded(self):
        result = render_full_ini(self.doc(), [], color_groups=[self.group()])
        changed = result.replace("this = ResourceDefault", "this = ResourceRed", 1)
        with self.assertRaises(ValueError):
            restore_texture_sources(changed.splitlines())
        with self.assertRaises(ValueError):
            restore_texture_sources(result.replace("; ISWM END TEXTURE hash:abcdef12", "").splitlines())

    def test_source_changes_require_reconfirmation(self):
        from app.core.textures import texture_source_records
        records = texture_source_records(self.doc().raw_lines)
        g = self.group()
        self.path.write_text(FIXTURE.replace("this = ResourceDefault", "this = ResourceRed", 1), encoding="utf-8", newline="")
        with self.assertRaises(ValueError):
            render_full_ini(self.doc(), [], color_groups=[g], texture_sources=records)

    def test_external_reference_protects_registered_declaration(self):
        g = self.group()
        new = TextureResource("ResourceNew", "new.dds", True)
        g.stages[1][g.slots[0]] = new.name
        result = render_full_ini(self.doc(), [], color_groups=[g], texture_resources=[new])
        result += "\n[CommandListExternal]\nps-t5 = ResourceNew\n"
        self.path.write_text(result, encoding="utf-8", newline="")
        retained = render_full_ini(self.doc(), [], texture_resources=[new])
        self.assertIn("[ResourceNew]", retained)
        with self.assertRaises(ValueError):
            render_full_ini(self.doc(), [], texture_resources=[])
        with self.assertRaises(ValueError):
            render_full_ini(self.doc(), [], texture_resources=[TextureResource("ResourceNew", "changed.dds", True)])

    def test_color_keys_and_variables_share_conflict_checks(self):
        from app.models import Group, StageSlot
        g = self.group()
        ordinary = Group("部件", g.key, slots=[StageSlot(var="$other", stages=[[]])])
        with self.assertRaises(ValueError):
            render_full_ini(self.doc(), [ordinary], color_groups=[g])
        self.path.write_text(FIXTURE + "\n[KeyExternal]\nkey = VK_F9\n$switch1 = 0,1\n", encoding="utf-8", newline="")
        with self.assertRaises(ValueError):
            render_full_ini(self.doc(), [], color_groups=[g])

    def test_repository_samples_dedup_and_readonly_handwritten(self):
        silver = parse_ini(Path("samples/SilverWolfLv999.ini"))
        light = next(slot for slot in silver.texture_slots if slot.id == "hash:f0a764f8")
        self.assertEqual(len(light.sources), 2)
        self.assertTrue(all("GlassesPosition" not in slot.name and "GlassesTexcoord" not in slot.name for slot in silver.texture_slots))
        keke = parse_ini(Path("samples/KekeliyaBurst.ini"))
        conflict = next(slot for slot in keke.texture_slots if slot.id == "hash:7b6e2941")
        self.assertEqual(len(conflict.defaults), 2)

    def test_missing_slot_resource_or_incomplete_default_is_blocked(self):
        g = self.group()
        g.stages[0].clear()
        with self.assertRaises(ValueError):
            render_full_ini(self.doc(), [], color_groups=[g])
        g = self.group()
        g.stages[0][g.slots[0]] = "ResourceMissing"
        with self.assertRaises(ValueError):
            render_full_ini(self.doc(), [], color_groups=[g])
