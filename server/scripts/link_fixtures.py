"""The wikilink fixtures the native app tests against, computed here.

`apps.files.notes.LinkResolver` decides which file a [[link]] opens. The
native app resolves links itself, offline (`native/ui/src/lib/links.ts`), and
checks itself against one JSON file of vault paths, links and what the
resolver answers. This script computes the answers, so they cannot fall behind:

    uv run python scripts/link_fixtures.py          # rewrite the file
    uv run python scripts/link_fixtures.py --check  # fail if it is out of date

To add a case, add a `[target, source]` pair to a vault's "links" (or a new
vault) and rewrite the file.
"""

import json
import sys
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SERVER))

FIXTURES = SERVER.parent / "native/ui/src/lib/server-link-fixtures.json"


def expected(vault: dict) -> dict:
    """What the resolver answers for one vault's links: the fixture for it.
    The resolver returns whatever it was given for a file; here, its path."""
    from apps.files.notes import LinkResolver

    resolver = LinkResolver([(path, path) for path in vault["paths"]])
    return {
        "paths": vault["paths"],
        "links": [[target, source, resolver.resolve(target, source)] for target, source, *_ in vault["links"]],
    }


def render(vaults: list[dict]) -> str:
    return json.dumps([expected(vault) for vault in vaults], indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str]) -> int:
    import os

    import django

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    django.setup()
    current = FIXTURES.read_text()
    fresh = render(json.loads(current))
    if "--check" in argv:
        if fresh != current:
            print(f"{FIXTURES} is out of date: run scripts/link_fixtures.py", file=sys.stderr)
            return 1
        return 0
    FIXTURES.write_text(fresh)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
