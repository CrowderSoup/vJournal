import tempfile
from pathlib import Path

from .settings import *  # noqa: F403

# DATABASE_URL picks Postgres (CI, and anything that needs real row locks).
# Without it the tests run on SQLite.
SECRET_KEY = "test"
FILE_STORE = "local"
FILE_STORE_DIR = Path(tempfile.mkdtemp(prefix="vjournal-files-"))
STATIC_ROOT = Path(tempfile.mkdtemp(prefix="vjournal-static-"))
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher", "apps.accounts.hashers.ClientSecretHasher"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

POCKET_ID_URL = "https://id.example.test"
SOCIALACCOUNT_PROVIDERS = {
    "openid_connect": {
        **SOCIALACCOUNT_PROVIDERS["openid_connect"],  # noqa: F405
        "APPS": [
            {
                "provider_id": "pocketid",
                "name": "Pocket ID",
                "client_id": "test-client",
                "secret": "test-secret",
                "settings": {"server_url": POCKET_ID_URL, "oauth_pkce_enabled": True},
            }
        ],
    }
}

# Off unless a test turns it on with a fake model (apps/files/tests/test_semantic.py).
EMBEDDING_MODEL = ""

PUBLIC_URL = "http://testserver"
MCP_RESOURCE_URL = f"{PUBLIC_URL}/mcp"
