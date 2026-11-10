"""Export the current revision of every file as plain files.

    python manage.py export_files --output /tmp/vjournal.tar.gz
    python manage.py export_files --output -          # tar.gz to stdout

The archive holds <owner username>/<path> for every file that hasn't been
deleted, plus manifest.json (id, owner, path, kind, revision). Deleted lists
stay in the database until restored; they are left out of the archive. It's
readable with nothing but tar and a text editor: the "walk away with a
folder of files" promise, run nightly.
"""

import io
import json
import sys
import tarfile
import time

from django.core.management.base import BaseCommand

from apps.files.models import File
from apps.files.storage import get_store


class Command(BaseCommand):
    help = "Export the current revision of every file to a tar.gz."

    def add_arguments(self, parser):
        parser.add_argument("--output", required=True, help='Path to write, or "-" for stdout.')

    def handle(self, *args, output, **options):
        stream = sys.stdout.buffer if output == "-" else open(output, "wb")
        store = get_store()
        manifest = []
        now = int(time.time())
        try:
            with tarfile.open(fileobj=stream, mode="w|gz") as tar:
                files = (
                    File.objects.filter(deleted_at__isnull=True)
                    .select_related("owner", "folder")
                    .order_by("owner__username", "id")
                )
                for file in files.iterator():
                    data = store.get(file.storage_key)
                    name = f"{file.owner.username}/{file.path}"
                    _add(tar, name, data, now)
                    manifest.append(
                        {
                            "id": str(file.id),
                            "owner": file.owner.username,
                            "path": file.path,
                            "kind": file.kind,
                            "revision": file.revision,
                        }
                    )
                _add(tar, "manifest.json", json.dumps(manifest, indent=2).encode(), now)
        finally:
            if stream is not sys.stdout.buffer:
                stream.close()
        self.stderr.write(f"exported {len(manifest)} files")


def _add(tar, name, data, mtime):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mtime = mtime
    info.mode = 0o644
    tar.addfile(info, io.BytesIO(data))
