"""The location-stripping fixtures the native app tests against, computed here.

`apps/files/exif.py` takes location out of a photo; the native app does the
same in Rust (`vj-model/src/exif.rs`) and checks itself against what this
module makes of each test image (`apps/files/tests/images`), by SHA-256:

    uv run python scripts/exif_fixtures.py          # rewrite the file
    uv run python scripts/exif_fixtures.py --check  # fail if it is out of date
"""

import hashlib
import json
import sys
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SERVER))

from apps.files import exif  # noqa: E402

IMAGES = SERVER / "apps/files/tests/images"
FIXTURES = SERVER.parent / "native/crates/vj-model/tests/server-exif-fixtures.json"


def render() -> str:
    rows = []
    for path in sorted(IMAGES.iterdir()):
        data = path.read_bytes()
        rows.append(
            {
                "image": path.name,
                "input_sha256": hashlib.sha256(data).hexdigest(),
                "output_sha256": hashlib.sha256(exif.strip_location(data)).hexdigest(),
            }
        )
    return json.dumps(rows, indent=2) + "\n"


def main(argv: list[str]) -> int:
    fresh = render()
    if "--check" in argv:
        if not FIXTURES.exists() or FIXTURES.read_text() != fresh:
            print(f"{FIXTURES} is out of date: run scripts/exif_fixtures.py", file=sys.stderr)
            return 1
        return 0
    FIXTURES.write_text(fresh)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
