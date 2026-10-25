"""只读图片解码；调用方在 worker 中执行，不写入任何图片。"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, UnidentifiedImageError
from PySide6.QtGui import QImage


class PreviewUnsupported(Exception):
    pass


def decode_texture(path: Path) -> tuple[QImage, QImage, str, tuple[int, int]]:
    """返回透明预览、忽略 Alpha 的 RGB 预览、格式和原始尺寸。"""
    try:
        with Image.open(path) as image:
            size = image.size
            format_name = getattr(image, "pixel_format", image.format or "")
            image.load()
            has_alpha = image.has_transparency_data
            rgb_result = None
            if has_alpha:
                # 必须在带 Alpha 缩图前取 RGB，避免全透明区域的原颜色被预乘丢弃。
                rgb = image.convert("RGB")
                rgb.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
                rgb_data = rgb.tobytes()
                rgb_result = QImage(rgb_data, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888).copy()
            image.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
            rgba = image.convert("RGBA")
            data = rgba.tobytes()
            image_format = QImage.Format.Format_RGBA8888 if has_alpha else QImage.Format.Format_RGBX8888
            result = QImage(data, rgba.width, rgba.height, rgba.width * 4, image_format).copy()
            return result, rgb_result if rgb_result is not None else result, str(format_name), size
    except UnidentifiedImageError as exc:
        if path.suffix.lower() not in {".dds", ".png", ".jpg", ".jpeg", ".bmp", ".tga", ".webp", ".tif", ".tiff"}:
            raise PreviewUnsupported(str(exc)) from exc
        raise OSError("图片数据损坏或无法识别") from exc
    except NotImplementedError as exc:
        raise PreviewUnsupported(str(exc)) from exc
    except Image.DecompressionBombError as exc:
        raise OSError("图片尺寸超过安全预览限制") from exc
