import asyncio
import io

import structlog
from PIL import Image, ImageOps

from app.domain.exceptions import InvalidImageError

logger = structlog.get_logger(__name__)

ALLOWED_FORMATS = ("JPEG", "PNG", "WEBP")
MAX_PIXELS = 25_000_000
AVATAR_SIZE = (512, 512)
WEBP_QUALITY = 85
MAX_PARALLEL = 2
INVALID_IMAGE_MESSAGE = "Unsupported or corrupted image, use JPEG, PNG or WebP"
TOO_MANY_PIXELS_MESSAGE = f"Image is too large, maximum {MAX_PIXELS // 1_000_000} megapixels"


class PillowImageProcessor:
    def __init__(self) -> None:
        self._slots = asyncio.Semaphore(MAX_PARALLEL)

    async def to_avatar(self, data: bytes) -> bytes:
        async with self._slots:
            return await asyncio.to_thread(_to_avatar, data)


def _to_avatar(data: bytes) -> bytes:
    try:
        return _convert(data)
    except InvalidImageError:
        raise
    except Exception as exc:
        logger.info("image_rejected", error=type(exc).__name__)
        raise InvalidImageError(INVALID_IMAGE_MESSAGE) from None


def _convert(data: bytes) -> bytes:
    with Image.open(io.BytesIO(data), formats=ALLOWED_FORMATS) as source:
        width, height = source.size
        if width * height > MAX_PIXELS:
            raise InvalidImageError(TOO_MANY_PIXELS_MESSAGE)
        source.draft(None, AVATAR_SIZE)
        ImageOps.exif_transpose(source, in_place=True)
        mode = "RGBA" if source.has_transparency_data else "RGB"
        image = source if source.mode == mode else source.convert(mode)
        image.thumbnail(AVATAR_SIZE, Image.Resampling.LANCZOS)
        image.info.clear()
        output = io.BytesIO()
        image.save(output, format="WEBP", quality=WEBP_QUALITY, exif=b"", xmp=b"")
    return output.getvalue()
