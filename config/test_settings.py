import tempfile
from pathlib import Path

from .settings import *  # noqa: F403

# DATABASE_URL picks Postgres (CI, and anything that needs real row locks).
# Without it the tests run on SQLite.
SECRET_KEY = "test"
FILE_STORE = "local"
FILE_STORE_DIR = Path(tempfile.mkdtemp(prefix="vjournal-files-"))
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
