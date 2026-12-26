"""The list-format fixtures the native app and @vjournal/list test against.

`apps/files/listfmt.py` is the list grammar. The Rust port (`vj-model`) and the
app's UI check themselves against one JSON file of sources and what this
module makes of them. This script computes that file, so it cannot fall behind:

    uv run python scripts/list_fixtures.py          # rewrite the file
    uv run python scripts/list_fixtures.py --check  # fail if it is out of date

To add a case, append `{"source": "..."}` to the file and rewrite it. Every
item in a source needs an `^id`: one without gets a random ID, which no
fixture can pin down.

The edits (apply_op) have their own file, OPS_FIXTURES, used by
packages/list: each case is a source and the ops to apply in turn, and this
computes the list they make, or the error that stops them. A new item's ID
is new001, new002, ... so the result can be pinned down. To add a case,
append `{"source": "...", "ops": [...]}` and rewrite.
"""

import json
import sys
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SERVER))

from apps.files import listfmt

FIXTURES = SERVER.parent / "native/crates/vj-model/tests/server-list-fixtures.json"
OPS_FIXTURES = SERVER.parent / "packages/list/fixtures/server-list-ops.json"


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
        "sections": doc.sections(),
        "canonical": listfmt.serialize(doc),
    }
    again = listfmt.parse(source)
    if [item.id for item in again.items] != [item.id for item in doc.items]:
        raise ValueError(f"an item has no ^id, so its ID is random: {source!r}")
    return entry


def render(entries: list[dict]) -> str:
    return json.dumps([expected(entry["source"]) for entry in entries], indent=2, ensure_ascii=False) + "\n"


def expected_ops(source: str, ops: list) -> dict:
    """What listfmt makes of a source after each op in turn: the list, or
    the error, and how many ops went in before it."""
    count = 0

    def new_id(doc):
        nonlocal count
        count += 1
        return f"new{count:03d}"

    entry = {"source": source, "ops": ops}
    original, listfmt.ListDoc.new_id = listfmt.ListDoc.new_id, new_id
    try:
        doc = listfmt.parse(source)
        for applied, op in enumerate(ops):
            try:
                listfmt.apply_op(doc, op)
            except (listfmt.ListFormatError, listfmt.ItemNotFound) as exc:
                return {**entry, "applied": applied, "error": str(exc)}
    finally:
        listfmt.ListDoc.new_id = original
    return {**entry, "applied": len(ops), "result": listfmt.serialize(doc)}


def render_ops(entries: list[dict]) -> str:
    fresh = [expected_ops(entry["source"], entry["ops"]) for entry in entries]
    return json.dumps(fresh, indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str]) -> int:
    stale = []
    for path, rendering in ((FIXTURES, render), (OPS_FIXTURES, render_ops)):
        current = path.read_text()
        fresh = rendering(json.loads(current))
        if fresh != current:
            stale.append(path)
            if "--check" not in argv:
                path.write_text(fresh)
    if "--check" in argv and stale:
        for path in stale:
            print(f"{path} is out of date: run scripts/list_fixtures.py", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
