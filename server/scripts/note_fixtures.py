"""The note-parsing fixtures the native app tests against, computed here.

`apps.files.notefmt` is the source of truth for how a note's #tags,
frontmatter tags, [[wikilinks]] and ![[embeds]] are read. Both the Rust
model (`vj-model/src/note.rs`) and the native UI (`collections.ts`) test
against this file so they cannot drift from the server:

    uv run python scripts/note_fixtures.py          # rewrite the file
    uv run python scripts/note_fixtures.py --check  # fail if it is out of date

To add a case, add `{"name": "...", "text": "..."}` to the JSON array and
rewrite the file.
"""

import json
import sys
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SERVER))

from apps.files import notefmt  # noqa: E402

FIXTURES = SERVER.parent / "native/crates/vj-model/tests/server-note-fixtures.json"


def expected(case: dict) -> dict:
    parsed = notefmt.parse(case["text"])
    tags = sorted(tag.name for tag in parsed.tags)
    links = sorted({link.target for link in parsed.links if link.target})
    embeds = sorted({link.target for link in parsed.links if link.embed and link.target})
    return {
        "name": case["name"],
        "text": case["text"],
        "tags": tags,
        "links": links,
        "embeds": embeds,
    }


def render(cases: list[dict]) -> str:
    return json.dumps([expected(case) for case in cases], indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str]) -> int:
    current = FIXTURES.read_text()
    fresh = render(json.loads(current))
    if "--check" in argv:
        if fresh != current:
            print(f"{FIXTURES} is out of date: run scripts/note_fixtures.py", file=sys.stderr)
            return 1
        return 0
    FIXTURES.write_text(fresh)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
