"""The fixtures the native app tests its note tag/link parser against are this
server's own answers (scripts/note_fixtures.py). When notefmt changes what it
extracts, this fails until the file is rewritten, and the rewritten file fails
the native tests until Rust and UI follow."""

import json

import pytest

from scripts import note_fixtures


@pytest.mark.skipif(
    not note_fixtures.FIXTURES.exists(),
    reason="the native app's fixtures are not in this checkout",
)
def test_native_note_fixtures_match_notefmt():
    current = note_fixtures.FIXTURES.read_text()
    cases = json.loads(current)
    assert cases, "no fixtures"
    assert note_fixtures.render(cases) == current, "run `uv run python scripts/note_fixtures.py` to rewrite the file"
