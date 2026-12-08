"""The filing fixtures the native app tests against (scripts/collection_fixtures.py)
are this server's own answers: `tags.retag`, item notes, and the Inbox's rules.
When those change, this fails until the files are rewritten, and the rewritten
files fail the native tests until Rust and the UI follow."""

import json

import pytest

from scripts import collection_fixtures, pyunicode_tables


@pytest.mark.skipif(
    not collection_fixtures.RETAG.exists() or not collection_fixtures.INBOX.exists(),
    reason="the native app's fixtures are not in this checkout",
)
@pytest.mark.parametrize("path,render", collection_fixtures.FILES)
def test_native_filing_fixtures_match_the_server(path, render):
    current = path.read_text()
    assert json.loads(current), "no fixtures"
    assert render(json.loads(current)) == current, "run `uv run python scripts/collection_fixtures.py`"


@pytest.mark.skipif(not pyunicode_tables.TABLES.exists(), reason="the native app is not in this checkout")
def test_native_unicode_tables_match_this_python():
    """The native app keys tags with this Python's casefold() and isdigit()."""
    assert pyunicode_tables.TABLES.read_text() == pyunicode_tables.render(), "run `uv run python scripts/pyunicode_tables.py`"
