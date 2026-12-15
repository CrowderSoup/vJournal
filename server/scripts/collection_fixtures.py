"""The filing fixtures the native app tests against, computed here.

Filing a note into a collection, or taking it out, rewrites its tags
(`apps.files.tags.retag`); the native app does the same edit offline in
Rust (`vj-model/src/retag.rs`). Which notes and lists the Inbox leaves out
(`apps.files.collections.inbox_excluded`), and whether a note is a list
item's note (frontmatter `list:`), are worked out again by the native app
(`vj-index`, `native/ui/src/lib/collections.ts`). This script computes the
server's answers, so the two cannot drift:

    uv run python scripts/collection_fixtures.py          # rewrite the files
    uv run python scripts/collection_fixtures.py --check  # fail if out of date

To add a case, add it to the JSON and rewrite.
"""

import json
import sys
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SERVER))

RETAG = SERVER.parent / "native/crates/vj-model/tests/server-retag-fixtures.json"
INBOX = SERVER.parent / "native/ui/src/lib/server-inbox-fixtures.json"
PREFIX = SERVER.parent / "native/ui/src/lib/server-prefix-fixtures.json"


def retag_case(case: dict) -> dict:
    from apps.files import notefmt, notes, tags

    result = tags.retag(case["text"], add=case.get("add", []), remove=case.get("remove", []))
    frontmatter, valid = notefmt.parse_frontmatter(notefmt.split_frontmatter(case["text"])[0] or "")
    return {
        "name": case["name"],
        "text": case["text"],
        "add": case.get("add", []),
        "remove": case.get("remove", []),
        "result": result,
        "item_note": notes.LIST_KEY in frontmatter,
        "frontmatter_valid": valid,
        "frontmatter_tags": notefmt.frontmatter_tags(frontmatter),
    }


def inbox_case(case: dict) -> dict:
    from apps.files import collections

    return {
        **{k: case[k] for k in ("kind", "name", "tags", "item_note")},
        "excluded": collections.inbox_excluded(case["kind"], case["name"], case["tags"], case["item_note"]),
    }


def prefix_case(case: dict) -> dict:
    from apps.files import collections

    return {**{k: case[k] for k in ("titles", "name")}, "prefix": collections.detect_prefix(case["titles"], case["name"])}


def render_retag(cases: list[dict]) -> str:
    return json.dumps([retag_case(c) for c in cases], indent=2, ensure_ascii=False) + "\n"


def render_inbox(cases: list[dict]) -> str:
    return json.dumps([inbox_case(c) for c in cases], indent=2, ensure_ascii=False) + "\n"


def render_prefix(cases: list[dict]) -> str:
    return json.dumps([prefix_case(c) for c in cases], indent=2, ensure_ascii=False) + "\n"


FILES = ((RETAG, render_retag), (INBOX, render_inbox), (PREFIX, render_prefix))


def main(argv: list[str]) -> int:
    import django

    import os

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    django.setup()
    stale = False
    for path, render in FILES:
        current = path.read_text()
        fresh = render(json.loads(current))
        if "--check" in argv:
            if fresh != current:
                print(f"{path} is out of date: run scripts/collection_fixtures.py", file=sys.stderr)
                stale = True
        else:
            path.write_text(fresh)
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
