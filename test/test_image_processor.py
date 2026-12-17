import io
import struct
import zlib

import pytest
from conftest import image_bytes
from PIL import Image

from app.domain.exceptions import InvalidImageError
from app.infrastructure.image_processor import AVATAR_SIZE, PillowImageProcessor

RED = (220, 20, 20)
BLUE = (20, 20, 220)
GPS_IFD = 0x8825
ORIENTATION = 0x0112


async def _process(data: bytes) -> Image.Image:
    result = await PillowImageProcessor().to_avatar(data)
    image = Image.open(io.BytesIO(result))
    image.load()
    return image


def _png_header_only(width: int, height: int) -> bytes:
    def chunk(kind: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(kind + payload)
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IEND", b"")


def _two_halves_jpeg_with_exif() -> bytes:
    image = Image.new("RGB", (200, 100), RED)
    image.paste(BLUE, (100, 0, 200, 100))
    exif = Image.Exif()
    exif[ORIENTATION] = 6
    exif.get_ifd(GPS_IFD).update({1: "N", 2: (42.0, 52.0, 30.0), 3: "E", 4: (74.0, 35.0, 0.0)})
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", exif=exif.tobytes(), quality=95)
    return buffer.getvalue()


def _truncated_noise(format: str) -> bytes:
    buffer = io.BytesIO()
    Image.effect_noise((300, 300), 64).convert("RGB").save(buffer, format=format)
    data = buffer.getvalue()
    return data[: len(data) // 2]


def _dominant(image: Image.Image, xy: tuple[int, int]) -> str:
    pixel = image.getpixel(xy)
    assert isinstance(pixel, tuple)
    red, _, blue = pixel[:3]
    return "red" if red > blue else "blue"


@pytest.mark.parametrize(
    ("format", "mode"),
    [("JPEG", "RGB"), ("PNG", "RGB"), ("PNG", "L"), ("WEBP", "RGB"), ("JPEG", "CMYK")],
)
async def test_supported_formats_become_webp(format: str, mode: str) -> None:
    color = (0, 200, 200, 0) if mode == "CMYK" else (128 if mode == "L" else RED)
    image = await _process(image_bytes(format, mode=mode, color=color))
    assert image.format == "WEBP"
    assert image.mode == "RGB"
    assert image.size == (64, 48)


async def test_orientation_applied_and_metadata_removed() -> None:
    source = _two_halves_jpeg_with_exif()
    assert Image.open(io.BytesIO(source)).getexif().get_ifd(GPS_IFD)

    image = await _process(source)

    assert image.size == (100, 200)
    assert _dominant(image, (50, 10)) == "red"
    assert _dominant(image, (50, 190)) == "blue"
    assert not image.getexif()
    assert not {"exif", "icc_profile", "xmp"} & set(image.info)


async def test_icc_profile_removed() -> None:
    profile = b"\x00" * 128
    source = image_bytes("PNG", icc_profile=profile)
    assert Image.open(io.BytesIO(source)).info.get("icc_profile")
    image = await _process(source)
    assert "icc_profile" not in image.info


@pytest.mark.parametrize(
    "source",
    [
        image_bytes("PNG", mode="RGBA", color=(10, 20, 30, 0)),
        image_bytes("PNG", mode="LA", color=(10, 0)),
        image_bytes("WEBP", mode="RGBA", color=(10, 20, 30, 0), lossless=True),
    ],
    ids=["png-rgba", "png-la", "webp-rgba"],
)
async def test_alpha_kept(source: bytes) -> None:
    image = await _process(source)
    assert image.mode == "RGBA"
    pixel = image.getpixel((5, 5))
    assert isinstance(pixel, tuple)
    assert pixel[3] == 0


async def test_palette_transparency_kept() -> None:
    palette = Image.new("P", (40, 40), 0)
    palette.putpalette([255, 0, 0, 0, 0, 255])
    buffer = io.BytesIO()
    palette.save(buffer, format="PNG", transparency=0)
    image = await _process(buffer.getvalue())
    assert image.mode == "RGBA"


async def test_small_image_not_enlarged() -> None:
    image = await _process(image_bytes("PNG", size=(100, 50)))
    assert image.size == (100, 50)


@pytest.mark.parametrize(
    ("size", "expected"),
    [((2000, 1000), (512, 256)), ((900, 3000), (154, 512)), ((1024, 1024), AVATAR_SIZE)],
)
async def test_large_image_fits_without_cropping(
    size: tuple[int, int], expected: tuple[int, int]
) -> None:
    image = await _process(image_bytes("JPEG", size=size))
    assert image.size == expected


async def test_first_frame_of_animation() -> None:
    frames = [Image.new("RGB", (40, 40), RED), Image.new("RGB", (40, 40), BLUE)]
    buffer = io.BytesIO()
    frames[0].save(buffer, format="WEBP", save_all=True, append_images=frames[1:], duration=100)
    image = await _process(buffer.getvalue())
    assert getattr(image, "n_frames", 1) == 1
    assert _dominant(image, (20, 20)) == "red"


async def test_too_many_megapixels_rejected_before_decoding() -> None:
    with pytest.raises(InvalidImageError, match="megapixels"):
        await PillowImageProcessor().to_avatar(_png_header_only(6000, 5000))


async def test_pixel_bomb_rejected() -> None:
    with pytest.raises(InvalidImageError):
        await PillowImageProcessor().to_avatar(_png_header_only(20000, 20000))


@pytest.mark.parametrize(
    "data",
    [
        _truncated_noise("JPEG"),
        _truncated_noise("PNG"),
        b"just some text pretending to be a png",
        b"",
        image_bytes("GIF"),
        image_bytes("TIFF"),
        image_bytes("BMP"),
        b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>',
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 64,
        b"\xff\xd8\xff\xe0" + b"\x00" * 64,
    ],
    ids=[
        "truncated-jpeg",
        "truncated-png",
        "text-as-png",
        "empty",
        "gif",
        "tiff",
        "bmp",
        "svg",
        "png-signature-garbage",
        "jpeg-signature-garbage",
    ],
)
async def test_bad_data_rejected(data: bytes) -> None:
    with pytest.raises(InvalidImageError):
        await PillowImageProcessor().to_avatar(data)
