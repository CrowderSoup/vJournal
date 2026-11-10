"""The list-format fixtures the native app tests against, computed here.

`apps/files/listfmt.py` is the list grammar. The Rust port (`vj-model`) and the
app's UI check themselves against one JSON file of sources and what this
module makes of them. This script computes that file, so it cannot fall behind:

    uv run python scripts/list_fixtures.py          # rewrite the file
    uv run python scripts/list_fixtures.py --check  # fail if it is out of date

To add a case, append `{"source": "..."}` to the file and rewrite it. Every
item in a source needs an `^id`: one without gets a random ID, which no
fixture can pin down.
"""

import json
import sys
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SERVER))

from apps.files import listfmt

FIXTURES = SERVER.parent / "native/crates/vj-model/tests/server-list-fixtures.json"


def expected(source: str) -> dict:
    """What listfmt makes of one source: the fixture entry for it."""
    try:
        doc = listfmt.parse(source)
    except listfmt.ListFormatError:
        return {"source": source, "valid": False}
    entry = {
        "source": source,
        "valid": True,
        "title": doc.title,
        "items": [item.as_dict() for item in doc.items],
        "canonical": listfmt.serialize(doc),
    }
    again = listfmt.parse(source)
    if [item.id for item in again.items] != [item.id for item in doc.items]:
        raise ValueError(f"an item has no ^id, so its ID is random: {source!r}")
    return entry


def render(entries: list[dict]) -> str:
    return json.dumps([expected(entry["source"]) for entry in entries], indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str]) -> int:
    current = FIXTURES.read_text()
    fresh = render(json.loads(current))
    if "--check" in argv:
        if fresh != current:
            print(f"{FIXTURES} is out of date: run scripts/list_fixtures.py", file=sys.stderr)
            return 1
        return 0
    FIXTURES.write_text(fresh)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
