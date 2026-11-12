"""Uploads waiting for a second step, such as a zip to import that's been
previewed but not confirmed yet.

An upload is kept as a file in a private temporary folder, named by a random
id. The token handed to the page is that id signed with the uploader's id,
so it opens only their own upload and only for MAX_AGE seconds. Uploads
older than that are removed whenever another is kept.
"""

from __future__ import annotations

import os
import tempfile
import time
import uuid
from pathlib import Path

from django.conf import settings
from django.core import signing

MAX_AGE = 60 * 60
MAX_UPLOAD_BYTES = 512 * 1024 * 1024
_SALT = "vjournal.upload"


def _dir() -> Path:
    path = Path(getattr(settings, "UPLOAD_HOLD_DIR", "") or Path(tempfile.gettempdir()) / "vjournal-uploads")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def keep(user, upload) -> str:
    """Keep an uploaded file (a Django UploadedFile) and return its token."""
    _sweep()
    key = uuid.uuid4().hex
    with open(_dir() / key, "wb") as out:
        for chunk in upload.chunks():
            out.write(chunk)
    return signing.dumps({"u": user.pk, "k": key}, salt=_SALT)


def path_for(user, token: str) -> Path | None:
    """The kept file a token names, if it's the user's and hasn't expired."""
    try:
        data = signing.loads(token, salt=_SALT, max_age=MAX_AGE)
    except signing.BadSignature:
        return None
    if data.get("u") != user.pk:
        return None
    path = _dir() / str(uuid.UUID(hex=data["k"]).hex)
    return path if path.is_file() else None


def discard(user, token: str) -> None:
    if (path := path_for(user, token)) is not None:
        path.unlink(missing_ok=True)


def _sweep() -> None:
    cutoff = time.time() - MAX_AGE
    for path in _dir().iterdir():
        try:
            if path.stat().st_mtime < cutoff:
                os.unlink(path)
        except OSError:
            pass
