"""
Shared image helpers: HEIC-aware loading, thumbnails, EXIF capture time.
Used by both the segmenter (Pass 1) and the assigner (Pass 2).
"""

import base64
from io import BytesIO
from pathlib import Path
from datetime import datetime

from PIL import Image

from config import IMAGE_EXTS, THUMBNAIL_MAX_PX

# Register HEIC support once at import.
try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass  # non-HEIC drops still work; HEIC files will raise a clear error on open


def list_images(folder) -> list:
    """All image files in `folder`, sorted by filename (= shoot order off the phone)."""
    folder = Path(folder)
    if not folder.is_dir():
        raise FileNotFoundError(f"Images folder not found: {folder}")
    imgs = [p for p in folder.iterdir() if p.suffix.lower() in IMAGE_EXTS]
    return sorted(imgs, key=lambda p: p.name.lower())


def open_rgb(path: Path) -> Image.Image:
    """Open any supported format (incl. HEIC) as an RGB PIL image."""
    return Image.open(path).convert('RGB')


def capture_time(path: Path):
    """
    Return the photo's capture datetime from EXIF, or the file mtime as a fallback.
    Used to detect the pauses between items (re-dressing the mannequin, new flat lay).
    """
    try:
        exif = Image.open(path).getexif()
        # 36867 = DateTimeOriginal, 306 = DateTime
        raw = exif.get(36867) or exif.get(306)
        if raw:
            return datetime.strptime(str(raw), '%Y:%m:%d %H:%M:%S')
    except Exception:
        pass
    try:
        return datetime.fromtimestamp(path.stat().st_mtime)
    except Exception:
        return None


def b64_thumbnail(path: Path) -> tuple:
    """Shrink to THUMBNAIL_MAX_PX longest side, return (base64_jpeg, 'image/jpeg')."""
    img = open_rgb(path)
    img.thumbnail((THUMBNAIL_MAX_PX, THUMBNAIL_MAX_PX), Image.LANCZOS)
    buf = BytesIO()
    img.save(buf, format='JPEG', quality=85)
    return base64.standard_b64encode(buf.getvalue()).decode('utf-8'), 'image/jpeg'


def data_uri_thumbnail(path: Path, max_px: int = 240) -> str:
    """Small base64 data: URI for embedding in the HTML review card."""
    img = open_rgb(path)
    img.thumbnail((max_px, max_px), Image.LANCZOS)
    buf = BytesIO()
    img.save(buf, format='JPEG', quality=80)
    b64 = base64.standard_b64encode(buf.getvalue()).decode('utf-8')
    return f'data:image/jpeg;base64,{b64}'
