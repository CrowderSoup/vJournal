"""The fixtures the native app tests its list parser against are this
server's own answers (scripts/list_fixtures.py). When listfmt changes what it
makes of a list, this fails until the file is rewritten, and the rewritten
file fails the Rust and UI tests until they follow."""

import json

import pytest

from scripts import list_fixtures


@pytest.mark.skipif(
    not list_fixtures.FIXTURES.exists(),
    reason="the native app's fixtures are not in this checkout",
)
def test_native_fixtures_are_what_listfmt_produces():
    current = list_fixtures.FIXTURES.read_text()
    entries = json.loads(current)
    assert entries, "no fixtures"
    for entry in entries:
        assert list_fixtures.expected(entry["source"]) == entry
    assert list_fixtures.render(entries) == current, (
        "run `uv run python scripts/list_fixtures.py` to rewrite the file"
    )


@pytest.mark.skipif(
    not list_fixtures.OPS_FIXTURES.exists(),
    reason="@vjournal/list's fixtures are not in this checkout",
)
def test_list_package_op_fixtures_are_what_listfmt_produces():
    current = list_fixtures.OPS_FIXTURES.read_text()
    entries = json.loads(current)
    assert entries, "no fixtures"
    assert list_fixtures.render_ops(entries) == current, (
        "run `uv run python scripts/list_fixtures.py` to rewrite the file"
    )
