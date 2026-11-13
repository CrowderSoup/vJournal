"""The native app's location stripping is checked against this server's
(scripts/exif_fixtures.py). When exif.py changes what it makes of a photo,
this fails until the file is rewritten, and then the Rust test follows."""

import pytest

from scripts import exif_fixtures


@pytest.mark.skipif(not exif_fixtures.FIXTURES.exists(), reason="the native app's fixtures are not in this checkout")
def test_native_fixtures_are_what_exif_makes():
    assert exif_fixtures.FIXTURES.read_text() == exif_fixtures.render(), (
        "run `uv run python scripts/exif_fixtures.py` to rewrite the file"
    )
