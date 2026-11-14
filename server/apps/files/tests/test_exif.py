"""Photos lose where they were taken, and nothing else (apps.files.exif).
The images in images/ were made with ImageMagick and given GPS and XMP
location with exiv2."""

import struct
from pathlib import Path

import pytest

from apps.files import exif

IMAGES = Path(__file__).parent / "images"


def gps_entries(data: bytes) -> int:
    """How many entries the GPS IFD has, found the way a reader finds it."""
    at = data.find(b"II*\x00")
    if at < 0:
        at = data.find(b"MM\x00*")
    tiff = data[at:]
    order = "<" if tiff[:2] == b"II" else ">"
    (ifd0,) = struct.unpack_from(order + "I", tiff, 4)
    gps = exif._find_gps(tiff, order, ifd0)
    return struct.unpack_from(order + "H", tiff, gps)[0]


@pytest.mark.parametrize("name", ["gps.jpg", "gps.png", "gps.webp"])
def test_location_goes_and_the_rest_stays(name):
    before = (IMAGES / name).read_bytes()
    assert gps_entries(before) == 4 and b"GPSLatitude" in before  # EXIF, and XMP
    after = exif.strip_location(before)
    assert gps_entries(after) == 0
    assert b"GPSLatitude" not in after and b"adobe:ns:meta" not in after
    assert b"TestCam" in after and b"2026:11:13 09:30:00" in after
    assert exif.strip_location(after) == after  # nothing left to take


def test_the_picture_itself_is_untouched():
    before = (IMAGES / "gps.jpg").read_bytes()
    after = exif.strip_location(before)
    scan = before.index(b"\xff\xda")
    assert after.endswith(before[scan:])


def test_anything_else_comes_back_as_it_was():
    assert exif.strip_location(b"%PDF-1.7 ...") == b"%PDF-1.7 ..."
    assert exif.strip_location(b"") == b""
    with pytest.raises(exif.BadImage):
        exif.strip_location((IMAGES / "gps.jpg").read_bytes()[:40])
