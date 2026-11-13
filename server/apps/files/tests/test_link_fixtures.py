"""The fixtures the native app tests its link resolver against are this
server's own answers (scripts/link_fixtures.py). When LinkResolver changes
where a link goes, this fails until the file is rewritten, and the rewritten
file fails the app's tests until links.ts follows."""

import json

import pytest

from scripts import link_fixtures


@pytest.mark.skipif(
    not link_fixtures.FIXTURES.exists(),
    reason="the native app's fixtures are not in this checkout",
)
def test_native_fixtures_are_what_the_resolver_answers():
    current = link_fixtures.FIXTURES.read_text()
    vaults = json.loads(current)
    assert vaults, "no fixtures"
    assert link_fixtures.render(vaults) == current, "run `uv run python scripts/link_fixtures.py` to rewrite the file"
