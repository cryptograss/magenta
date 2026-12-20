"""A press release's picture, made ready to keep (models.PressImage): upright, its location and camera metadata gone,
and in two sizes. HEIC from an iPhone too. A picture with see-through parts (a logo) stays PNG; the rest is JPEG."""

import io

from .models import PressImage


def _sized(picture, edge, fmt):
    copy = picture.copy()
    copy.thumbnail((edge, edge))
    out = io.BytesIO()
    if fmt == 'PNG':
        copy.save(out, 'PNG', optimize=True)
    else:
        copy.save(out, 'JPEG', quality=90 if edge == PressImage.FULL_EDGE else 84, optimize=True, progressive=True)
    return out.getvalue(), copy.size


def prepared(data):
    """(mime, full bytes, shown bytes, (width, height) of full), or None if it isn't a picture Pillow reads."""
    from PIL import Image, ImageOps
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    try:
        with Image.open(io.BytesIO(data)) as opened:
            opened.seek(0)                                  # a moving picture: its first frame
            picture = ImageOps.exif_transpose(opened)
            see_through = picture.mode in ('RGBA', 'LA', 'PA') or (picture.mode == 'P' and 'transparency' in picture.info)
            if see_through:
                picture, fmt, mime = picture.convert('RGBA'), 'PNG', 'image/png'
            else:
                picture, fmt, mime = picture.convert('RGB'), 'JPEG', 'image/jpeg'
            full, size = _sized(picture, PressImage.FULL_EDGE, fmt)
            shown, _ = _sized(picture, PressImage.SHOWN_EDGE, fmt)
            return mime, full, shown, size
    except Exception:  # noqa: BLE001 -- not a picture, or one Pillow can't open
        return None
