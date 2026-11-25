from pathlib import Path

import environ
from django.conf import global_settings

env = environ.Env(
    DEBUG=(bool, False),
    ALLOWED_HOSTS=(list, ["localhost", "127.0.0.1"]),
    CSRF_TRUSTED_ORIGINS=(list, []),
)

BASE_DIR = Path(__file__).resolve().parent.parent
environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("SECRET_KEY", default="django-insecure-change-me-in-production")
DEBUG = env("DEBUG")
# Production sets REQUIRE_SECRET_KEY (config/deploy.yml). The build doesn't,
# so collectstatic runs without one.
if env.bool("REQUIRE_SECRET_KEY", default=False) and (not SECRET_KEY or SECRET_KEY.startswith("django-insecure")):
    raise RuntimeError("SECRET_KEY must be set")
ALLOWED_HOSTS = env("ALLOWED_HOSTS")
CSRF_TRUSTED_ORIGINS = env("CSRF_TRUSTED_ORIGINS")

# Where people and MCP clients reach vJournal, e.g. https://vjournal.crowdersoup.com.
# The OAuth issuer is PUBLIC_URL/o and the MCP endpoint is PUBLIC_URL/mcp.
PUBLIC_URL = env("PUBLIC_URL", default="http://localhost:8000").rstrip("/")
MCP_RESOURCE_URL = f"{PUBLIC_URL}/mcp"

# The vSuite app switcher by the logo: vJournal's siblings, by their address.
# Empty leaves an app out of the menu.
VTODO_URL = env("VTODO_URL", default="https://vtodo.crowdersoup.com/").rstrip("/") + "/"
# A writing MCP tool waits this long for a lock (native sync's clock, a
# list's row) before telling the agent to try again, well inside a client's
# own timeout. A tool call this slow or slower is logged with its name.
MCP_LOCK_TIMEOUT_SECONDS = env.float("MCP_LOCK_TIMEOUT_SECONDS", default=10)
MCP_SLOW_TOOL_SECONDS = env.float("MCP_SLOW_TOOL_SECONDS", default=5)

# kamal-proxy terminates TLS and sets X-Forwarded-Proto.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=60 * 60 * 24 * 365)

INSTALLED_APPS = [
    # users first because AUTH_USER_MODEL depends on it
    "apps.users.apps.UsersConfig",
    "apps.files.apps.FilesConfig",
    "apps.accounts.apps.AccountsConfig",
    "apps.web.apps.WebConfig",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "whitenoise.runserver_nostatic",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.openid_connect",
    "oauth2_provider",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    # Below WhiteNoise, which answers for static files before this runs.
    "apps.web.compression.TextGZipMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.files.sharing.RequestMemoMiddleware",
    "observability.UserMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    # Last: it calls sync views itself, to label their profile samples
    # (observability/profiling.py).
    "observability.profiling.ProfileMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "apps.accounts.context_processors.sign_in",
                "apps.web.context_processors.shell",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "observability.browser_context",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DATABASES = {
    "default": env.db("DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}"),
}
# DATABASE_PORT moves the connection to another port of the same server: 25061
# is DigitalOcean's PgBouncer pool, which is named after its database and
# takes the same login (crowder-cloud's docs/database-users.md). It's set in
# config/deploy.yml, so moving onto the pool or off it is a commit, not a
# change to the DATABASE_URL secret.
if env("DATABASE_PORT", default=""):
    DATABASES["default"]["PORT"] = env.int("DATABASE_PORT")
# Behind DigitalOcean's PgBouncer pool (port 25061, transaction mode; see
# crowder-cloud's docs/database-users.md), each transaction may run on a
# different server connection, so nothing may outlive one: no server-side
# cursors (.iterator()), and no prepared statements, which psycopg makes of a
# query it has run 5 times. LISTEN can't go through it either: apps/files/
# events.py listens on the direct port (DATABASE_DIRECT_URL, or this URL on
# 25060). Turning PGBOUNCER on without a pool costs nothing.
PGBOUNCER = env.bool("PGBOUNCER", default=str(DATABASES["default"].get("PORT", "")) == "25061")
DATABASE_DIRECT_URL = env("DATABASE_DIRECT_URL", default="")
if PGBOUNCER:
    DATABASES["default"]["DISABLE_SERVER_SIDE_CURSORS"] = True
    DATABASES["default"].setdefault("OPTIONS", {})["prepare_threshold"] = None

# A pool of connections per process. Under uvicorn (ASGI) Django can't keep a
# connection between requests, so without one every request opens a new TLS
# connection to the managed cluster before its first query. Directly, the
# cluster has about 22 connections for every app on it: WEB_WORKERS (2) x
# DB_POOL_MAX (3), plus each process's LISTEN connection (apps/files/events.py):
# 8. Behind PgBouncer these are cheap client connections multiplexed onto the
# pool's few server slots, so each worker can keep more headroom (10).
# CONN_HEALTH_CHECKS asks psycopg_pool to verify connections before checkout
# so a connection dropped by PgBouncer or the network is replaced quietly.
if DATABASES["default"]["ENGINE"] == "django.db.backends.postgresql":
    DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
    DATABASES["default"].setdefault("OPTIONS", {})["pool"] = {
        "min_size": env.int("DB_POOL_MIN", default=1),
        "max_size": env.int("DB_POOL_MAX", default=10 if PGBOUNCER else 3),
        "timeout": env.int("DB_POOL_TIMEOUT", default=10),
        "max_idle": env.int("DB_POOL_MAX_IDLE", default=300),
    }

AUTH_USER_MODEL = "users.User"
AUTHENTICATION_BACKENDS = [
    # ModelBackend only for the Django admin's superuser (createsuperuser).
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/login/"

# Sign-in is Pocket ID (id.crowdersoup.com) and nothing else: no local
# passwords, no sign-up form. A first sign-in creates the account. People
# are matched on Pocket ID's `sub`, never on email, and the Pocket ID client's
# allowed groups decide who can sign in at all.
POCKET_ID_URL = env("POCKET_ID_URL", default="")
POCKET_ID_CLIENT_ID = env("POCKET_ID_CLIENT_ID", default="")
POCKET_ID_CLIENT_SECRET = env("POCKET_ID_CLIENT_SECRET", default="")
POCKET_ID_PROVIDER_ID = "pocketid"  # part of the callback URL; don't change on a live deploy
SOCIALACCOUNT_ONLY = True
SOCIALACCOUNT_AUTO_SIGNUP = True
SOCIALACCOUNT_EMAIL_AUTHENTICATION = False
SOCIALACCOUNT_STORE_TOKENS = False
SOCIALACCOUNT_ADAPTER = "apps.accounts.adapters.SocialAccountAdapter"
ACCOUNT_ADAPTER = "apps.accounts.adapters.AccountAdapter"
ACCOUNT_EMAIL_VERIFICATION = "none"
# Email is profile data, not identity. With unique emails on, a second
# Pocket ID account sharing an address is bounced to allauth's sign-up form
# instead of getting its own account.
ACCOUNT_UNIQUE_EMAIL = False
ACCOUNT_LOGOUT_ON_GET = False
SOCIALACCOUNT_PROVIDERS = {
    "openid_connect": {
        "OAUTH_PKCE_ENABLED": True,
        "SCOPE": ["openid", "profile", "email", "groups"],
        "APPS": [
            {
                "provider_id": POCKET_ID_PROVIDER_ID,
                "name": "Pocket ID",
                "client_id": POCKET_ID_CLIENT_ID,
                "secret": POCKET_ID_CLIENT_SECRET,
                "settings": {"server_url": POCKET_ID_URL.rstrip("/"), "oauth_pkce_enabled": True},
            }
        ]
        if POCKET_ID_URL and POCKET_ID_CLIENT_ID and POCKET_ID_CLIENT_SECRET
        else [],
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LANGUAGE_CODE = "en-us"
# Dates people see (note dates, "today"). One household, one zone.
TIME_ZONE = env("TIME_ZONE", default="America/Denver")

# Daily notes are named by their date, in moment.js style. The template is
# the name of one of your notes tagged #template (apps.files.daily).
DAILY_NOTES_FORMAT = env("DAILY_NOTES_FORMAT", default="YYYY-MM-DD")
DAILY_NOTES_TEMPLATE = env("DAILY_NOTES_TEMPLATE", default="daily")

# The Android app, for /.well-known/assetlinks.json. The
# fingerprint is the SHA-256 of the key that signs the APK
# (keytool -list -keystore ...), comma-separated if there's more than one.
ANDROID_PACKAGE = env("ANDROID_PACKAGE", default="com.crowdersoup.vjournal")
ANDROID_CERT_SHA256 = env.list("ANDROID_CERT_SHA256", default=[])
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# Where note and list files live (apps.files.storage). "local" writes under
# FILE_STORE_DIR, for development and tests. "s3" is the private Spaces
# bucket in production.
# Semantic search (apps.files.embedding): a local embedding model, run in
# this process, so notes never leave the server. Empty turns it off and
# search is keyword only. The Docker image sets it and ships the model.
EMBEDDING_MODEL = env("EMBEDDING_MODEL", default="")
EMBEDDING_CACHE_DIR = env("EMBEDDING_CACHE_DIR", default="")
EMBEDDING_THREADS = env.int("EMBEDDING_THREADS", default=1)
# Chunks per model call. Memory grows fast with it: 120 long chunks peaked at
# about 2 GB with fastembed's default (256), 590 MB at 16, 370 MB at 8.
EMBEDDING_BATCH_SIZE = env.int("EMBEDDING_BATCH_SIZE", default=8)
# How much closer to the query than the median chunk a passage must be to
# count as a match (apps.files.semantic.closest). Measured on a real vault
# with bge-small-en-v1.5: real queries' best passages stood 0.21 to 0.33
# out from the median, nonsense ones 0.09 to 0.13.
EMBEDDING_MIN_MARGIN = env.float("EMBEDDING_MIN_MARGIN", default=0.15)

FILE_STORE = env("FILE_STORE", default="local")
FILE_STORE_DIR = Path(env("FILE_STORE_DIR", default=str(BASE_DIR / "var" / "files")))
FILE_STORE_S3 = {
    "bucket": env("FILE_STORE_S3_BUCKET", default=""),
    "endpoint_url": env("FILE_STORE_S3_ENDPOINT", default="https://sfo3.digitaloceanspaces.com"),
    "region_name": env("FILE_STORE_S3_REGION", default="sfo3"),
    "access_key_id": env("FILE_STORE_S3_ACCESS_KEY_ID", default=""),
    "secret_access_key": env("FILE_STORE_S3_SECRET_ACCESS_KEY", default=""),
}

# OAuth 2.1 authorization server (django-oauth-toolkit) for MCP clients such as
# the claude.ai connector. They register themselves (RFC 7591), send people
# here to approve access, and get tokens scoped to `vjournal`. The tokens act
# as the person who approved them: they see what that person can see.
OAUTH2_PROVIDER = {
    "PKCE_REQUIRED": True,
    "SCOPES": {"vjournal": "Read and edit your vJournal lists, and share them"},
    "DEFAULT_SCOPES": ["vjournal"],
    "ACCESS_TOKEN_EXPIRE_SECONDS": 3600,
    "REFRESH_TOKEN_EXPIRE_SECONDS": 60 * 60 * 24 * 30,
    # Refresh tokens don't rotate: a client retrying a refresh would otherwise
    # get its whole grant revoked (apps/accounts/oauth.py). Reuse protection
    # stays on for refresh tokens rotated before that: replaying one that was
    # traded in still revokes its family. No grace period: DOT's grace path
    # hands back the stored token, which is blank when tokens are stored hashed.
    "ROTATE_REFRESH_TOKEN": False,
    "REFRESH_TOKEN_REUSE_PROTECTION": True,
    # Clients register before anyone signs in, so registration is open.
    "DCR_ENABLED": True,
    "DCR_REGISTRATION_PERMISSION_CLASSES": ("oauth2_provider.dcr.AllowAllDCRPermission",),
    # Only authorization_code + PKCE (S256) is used; close everything else.
    "COMPLIANT_BCP_RFC9700_IMPLICIT_GRANT": True,
    "COMPLIANT_BCP_RFC9700_PASSWORD_GRANT": True,
    "COMPLIANT_BCP_RFC9700_PKCE_METHOD": True,
    "COMPLIANT_BCP_RFC9700_ACCESS_TOKEN_TRANSPORT": True,
    "COMPLIANT_BCP_RFC9700_AUTHZ_RESPONSE_ISS": True,
    # Store only a hash of each token, never the token itself.
    "COMPLIANT_BCP_RFC9700_TOKEN_STORAGE": True,
    # Client secrets are long and random, so they skip the password hasher's
    # million rounds (apps/accounts/hashers.py).
    "CLIENT_SECRET_HASHER": "client_secret_pbkdf2_sha256",
}
# Django's own list first, so people's passwords keep its default.
PASSWORD_HASHERS = [*global_settings.PASSWORD_HASHERS, "apps.accounts.hashers.ClientSecretHasher"]

# Enable only after applying native-sync migrations and reviewing the API contract.
NATIVE_SYNC_ENABLED = env.bool("NATIVE_SYNC_ENABLED", default=False)

NATIVE_SYNC_RESOURCE_URL = f"{PUBLIC_URL}/api/sync"
# DOT 3.4.1 supports device grants; explicitly register the dedicated public client.
OAUTH2_PROVIDER["OAUTH_DEVICE_VERIFICATION_URI"] = f"{PUBLIC_URL}/o/device/"

OAUTH2_PROVIDER["OAUTH2_VALIDATOR_CLASS"] = "apps.accounts.oauth.OAuth2Validator"

# Logs to stdout, each line with the trace id GlitchTip shows for its request
# ("-" outside one), so `kamal app logs | grep <id>` finds a request.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"trace_id": {"()": "observability.TraceIdFilter"}},
    "formatters": {
        "plain": {"format": "{levelname} {asctime} {name} trace={trace_id} {message}", "style": "{"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "plain", "filters": ["trace_id"]},
    },
    # Libraries (boto, httpx) stay at WARNING; vJournal's own code says more.
    "root": {"handlers": ["console"], "level": "WARNING"},
    "loggers": {"apps": {"level": "INFO"}},
}

# Error tracking, request tracing, and logs to GlitchTip (observability/).
# Off without SENTRY_DSN.
import observability  # noqa: E402

observability.init("web")
