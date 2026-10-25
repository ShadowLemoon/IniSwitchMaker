from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from app.core.texture_preview import decode_texture


def dds_bytes(fourcc: bytes, block: bytes, dx10=False) -> bytes:
    header = [124, 0x81007, 4, 4, len(block), 0, 0] + [0] * 11 + [32, 4, int.from_bytes(fourcc, "little"), 0, 0, 0, 0, 0, 0x1000, 0, 0, 0, 0]
    return b"DDS " + struct.pack("<31I", *header) + (struct.pack("<5I", 98, 3, 0, 1, 0) if dx10 else b"") + block


def bc7_red() -> bytes:
    # BC7 mode 6: unary mode 0000001, 7-bit endpoint pairs R=127 G=B=0 A=127,
    # per-endpoint pbits=1. Zero indices choose endpoint 0 => (255,1,1,255).
    value, shift = 64, 7
    for channel in [127, 127, 0, 0, 0, 0, 127, 127]:
        value |= channel << shift
        shift += 7
    value |= 3 << shift
    return value.to_bytes(16, "little")


class TexturePreviewTests(unittest.TestCase):
    def test_valid_dds_dxt1_dxt3_dxt5_bc7_known_pixels(self):
        rgb = struct.pack("<HHI", 0xF800, 0, 0)
        samples = [
            (b"DXT1", rgb, False, (255, 0, 0, 255)),
            (b"DXT3", b"\xff" * 8 + rgb, False, (255, 0, 0, 255)),
            (b"DXT5", bytes([255, 0]) + b"\0" * 6 + rgb, False, (255, 0, 0, 255)),
            (b"DX10", bc7_red(), True, (255, 1, 1, 255)),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for fourcc, block, dx10, expected in samples:
                with self.subTest(fourcc=fourcc):
                    path = Path(tmp) / (fourcc.decode() + ".dds")
                    path.write_bytes(dds_bytes(fourcc, block, dx10))
                    image, rgb_image, fmt, size = decode_texture(path)
                    self.assertEqual(size, (4, 4))
                    self.assertEqual(fmt, "BC7" if dx10 else fourcc.decode())
                    self.assertFalse(image.isNull())
                    self.assertTrue(all(image.pixelColor(x, y).getRgb() == expected for x in range(4) for y in range(4)))

    def test_alpha_preview_can_show_hidden_rgb_without_alpha(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "transparent.png"
            source = Image.new("RGBA", (2, 1))
            source.putdata([(64, 128, 192, 0), (90, 120, 150, 96)])
            source.save(path)

            image, rgb_image, _, size = decode_texture(path)

            self.assertEqual(size, (2, 1))
            self.assertTrue(image.hasAlphaChannel())
            self.assertFalse(rgb_image.hasAlphaChannel())
            self.assertEqual(image.pixelColor(0, 0).getRgb(), (64, 128, 192, 0))
            self.assertEqual(image.pixelColor(1, 0).getRgb(), (90, 120, 150, 96))
            self.assertEqual(rgb_image.pixelColor(0, 0).getRgb(), (64, 128, 192, 255))
            self.assertEqual(rgb_image.pixelColor(1, 0).getRgb(), (90, 120, 150, 255))

    def test_hidden_rgb_is_preserved_when_large_alpha_image_is_resized(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "large.png"
            Image.new("RGBA", (4096, 2), (64, 128, 192, 0)).save(path)

            image, rgb_image, _, size = decode_texture(path)

            self.assertEqual(size, (4096, 2))
            self.assertEqual((image.width(), image.height()), (2048, 1))
            self.assertEqual(rgb_image.size(), image.size())
            self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
            self.assertEqual(rgb_image.pixelColor(0, 0).getRgb(), (64, 128, 192, 255))
            self.assertEqual(rgb_image.pixelColor(2047, 0).getRgb(), (64, 128, 192, 255))

    def test_palette_transparency_preserves_hidden_rgb(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "palette.png"
            source = Image.new("P", (1, 1))
            source.putpalette([64, 128, 192] + [0] * 765)
            source.save(path, transparency=0)

            image, rgb_image, _, _ = decode_texture(path)

            self.assertTrue(image.hasAlphaChannel())
            self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
            self.assertEqual(rgb_image.pixelColor(0, 0).getRgb(), (64, 128, 192, 255))

    def test_transparent_dds_keeps_rgb_in_opaque_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "transparent.dds"
            path.write_bytes(dds_bytes(b"DXT3", b"\0" * 8 + struct.pack("<HHI", 0xF800, 0, 0)))

            image, rgb_image, fmt, _ = decode_texture(path)

            self.assertEqual(fmt, "DXT3")
            self.assertTrue(image.hasAlphaChannel())
            self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
            self.assertEqual(rgb_image.pixelColor(0, 0).getRgb(), (255, 0, 0, 255))

    def test_opaque_image_does_not_need_separate_alpha_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "opaque.png"
            Image.new("RGB", (2, 1), (12, 34, 56)).save(path)

            image, rgb_image, _, _ = decode_texture(path)

            self.assertFalse(image.hasAlphaChannel())
            self.assertIs(image, rgb_image)

    def test_png_and_jpeg(self):
        with tempfile.TemporaryDirectory() as tmp:
            for fmt in ["PNG", "JPEG"]:
                path = Path(tmp) / ("image." + fmt.lower())
                Image.new("RGB", (8, 8), "red").save(path, format=fmt)
                image, _, _, size = decode_texture(path)
                self.assertEqual(size, (8, 8))
                self.assertGreater(image.pixelColor(0, 0).red(), 250)

    def test_missing_and_corrupt(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.dds"
            with self.assertRaises(FileNotFoundError):
                decode_texture(path)
            path.write_bytes(b"DDS garbage")
            with self.assertRaises(OSError):
                decode_texture(path)
