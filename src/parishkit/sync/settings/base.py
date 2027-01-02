"""Settings shared by every Sync profile: no I/O, secrets or deployment values.

``production`` adds the values read from the bootstrap file (see
``parishkit.sync.runtime``); ``test`` adds fixed test values.
"""

from pathlib import Path
from urllib.parse import quote

# The write-ahead log's file is truncated to this after a checkpoint.
JOURNAL_SIZE_LIMIT = 64 * 1024 * 1024


def sqlite_database(path: str | Path) -> dict:
    """Return the ``DATABASES`` entry for Sync's SQLite database at ``path``.

    The database is opened with ``mode=rw``, so a missing file is an error
    rather than a new, empty database: a lost or unmounted data volume then
    fails the health check instead of passing it. ``parishkit-sync migrate``
    creates the file first (see ``runtime.initialize_database``).

    * ``journal_mode=WAL``: readers never block the single writer, so page
      loads keep working while the scheduler records progress. It is
      persistent, set when the file is created; repeating it here is
      lock-free and restores it if a restored copy lost it.
    * ``synchronous=NORMAL``: the usual WAL pairing; a power cut can lose
      the last commits but never corrupts the database.
    * ``transaction_mode=IMMEDIATE``: a write transaction takes the write
      lock when it begins, instead of failing with "database is locked"
      when a read transaction later tries to upgrade.
    * ``journal_size_limit``: after a checkpoint resets the write-ahead
      log, SQLite truncates its file to 64 MB, so one burst of writes does
      not leave a large WAL on disk (it counts toward the log size cap; see
      the logging spec's Retention).
    * ``timeout``: how long a writer waits for the lock, in seconds.

    ``auto_vacuum`` is deliberately absent: setting it takes the write lock
    on every connection (so every page load would wait for any writer). It
    is set once, when the file is created (``runtime.initialize_database``),
    and an older file is converted once by log retention
    (``logbook.retention.convert``).
    """
    return {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            # Django opens SQLite names as URIs.
            "NAME": f"file:{quote(str(path))}?mode=rw",
            "OPTIONS": {
                "init_command": (
                    "PRAGMA journal_mode=WAL;PRAGMA synchronous=NORMAL;"
                    f"PRAGMA journal_size_limit={JOURNAL_SIZE_LIMIT};"
                ),
                "transaction_mode": "IMMEDIATE",
                "timeout": 20,
            },
        }
    }


DEBUG = False
USE_TZ = True
TIME_ZONE = "UTC"
LANGUAGE_CODE = "en-us"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
ROOT_URLCONF = "parishkit.sync.urls"
WSGI_APPLICATION = "parishkit.sync.wsgi.application"
ALLOWED_HOSTS: list[str] = []

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.openid_connect",
    # The ParishKit family layer's static files (shared code).
    "parishkit.ui",
    "parishkit.sync.core",
    "parishkit.sync.accounts",
    "parishkit.sync.audit",
    # The encrypted credential store (see its docs).
    "parishkit.sync.secrets",
    "parishkit.sync.setup",
    "parishkit.sync.modules",
    "parishkit.sync.jobs",
    # The log table and its handler (see the logging spec).
    "parishkit.sync.logbook",
    # The modules that have something to register as Sync starts.
    "parishkit.sync.calendar_reservations",
]

# The installed modules: dotted paths of their Manifest objects (modules
# spec, Manifest). Each module's own issue adds its line.
SYNC_MODULES: list[str] = [
    "parishkit.sync.calendar_reservations.manifest.MANIFEST",
]

MIDDLEWARE = [
    # First: everything after it reads the scheme, host and client address.
    "parishkit.sync.proxy.ProxyTrustMiddleware",
    # Next, so that every response below it, errors and refusals included,
    # leaves with the Content-Security-Policy (UI-S-001).
    "parishkit.sync.csp.ContentSecurityPolicyMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Before first-run setup has finished, pages say so (only the wizard
    # and the health check work). Ahead of the session and sign-in checks,
    # which would otherwise send the browser to a sign-in that cannot work.
    "parishkit.sync.setup.middleware.SetupRequiredMiddleware",
    # Idle and absolute session limits; passive refreshes do not renew.
    "parishkit.sync.accounts.sessions.SessionPolicyMiddleware",
    # Every page needs a signed-in administrator unless its view is marked
    # login_not_required (health, sign-in, setup). Sync's subclass answers
    # the in-place helper with 401 JSON instead of a redirect (UI-S-003).
    "parishkit.sync.inplace.LoginRequiredMiddleware",
    # After sign-in, so a signed-out request is sent to sign in, not refused.
    "parishkit.sync.maintenance.MaintenanceMiddleware",
    # Required by allauth; none of allauth's account pages are routed.
    "allauth.account.middleware.AccountMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "parishkit.sync.maintenance.context",
                "parishkit.sync.core.shell.context",
                "parishkit.sync.accounts.context.account",
            ]
        },
    }
]

# No local passwords: the only backend restores sessions of bound allowlist
# entries and never authenticates anything itself (accounts.backends).
AUTHENTICATION_BACKENDS = ["parishkit.sync.accounts.backends.AllowlistBackend"]
LOGIN_URL = "sync:sign-in"
# A refused form is "This page is out of date" in Sync's frame (UI-R-004),
# never Django's default 403 page (UI-R-003).
CSRF_FAILURE_VIEW = "parishkit.sync.core.views.csrf_failure"

# Static assets: Sync's layer and the page script live under
# parishkit/sync/core/static/sync/; the family layer, the icon sprite,
# theme.js and the shell (shell.css, shell.js) are the shared app's, under
# parishkit/ui/static/parishkit/. In
# production Caddy serves STATIC_ROOT (packaging work, see the deployment
# spec), which ``parishkit-sync collectstatic`` fills from the bootstrap's
# ``static_root`` (default ``<data_dir>/static``); the production profile
# sets it.
STATIC_URL = "/static/"
STATIC_ROOT: Path | None = None

# allauth runs only the OpenID Connect protocol (accounts.signin). No
# allauth URLs are routed, signup is closed, provider apps come from the
# IdentityProvider row (never SocialApp rows) and tokens are not stored.
SOCIALACCOUNT_ADAPTER = "parishkit.sync.accounts.signin.SyncSocialAccountAdapter"
SOCIALACCOUNT_STORE_TOKENS = False
SOCIALACCOUNT_EMAIL_AUTHENTICATION = False
SOCIALACCOUNT_AUTO_SIGNUP = False
ACCOUNT_LOGIN_METHODS = {"email"}
ACCOUNT_SIGNUP_FIELDS = ["email*"]
ACCOUNT_EMAIL_VERIFICATION = "none"

# Sync-specific names, so these cookies cannot collide with another ParishKit
# portal (such as Stewardship's pk_admin_csrf) served from the same host.
SESSION_COOKIE_NAME = "pk_sync_session"
CSRF_COOKIE_NAME = "pk_sync_csrf"
LANGUAGE_COOKIE_NAME = "pk_sync_language"
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
SESSION_ENGINE = "django.contrib.sessions.backends.db"
# The cookie outlives no session: accounts.sessions ends sessions after 60
# minutes idle or 12 hours in all.
SESSION_COOKIE_AGE = 12 * 60 * 60

# Caddy terminates TLS and forwards the scheme and host. Trusting these
# headers is safe only because ProxyTrustMiddleware deletes them from any
# peer outside SYNC_TRUSTED_PROXIES.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
# Caddy redirects HTTP to HTTPS and sends HSTS (deployment spec, HTTPS), so
# Django's own versions of those checks do not apply.
SILENCED_SYSTEM_CHECKS = ["security.W004", "security.W008"]
X_FRAME_OPTIONS = "DENY"

# Sync settings. The production profile fills these from the bootstrap file.
SYNC_TRUSTED_PROXIES: tuple = ()
SYNC_MAINTENANCE_FILE: Path | None = None
# What the server's updater says of updates (``parishkit.sync.updates``), if Sync runs
# on a server that has one.
SYNC_UPDATE_STATUS: Path | None = None
# The credential master keys (``parishkit.sync.secrets.keyring``), and where
# that directory is on the host, for the escrow command. With no directory
# there is no key, and storing a credential is refused.
SYNC_KEYRING_DIR: Path | None = None
SYNC_KEYRING_HOST_DIR: str | None = None

# Sync's records at INFO and above go to the log table, through a queue
# (parishkit.sync.logbook); the console gets only errors, warnings and run
# summaries (extra={"console": True}), as the logging spec's Console output
# says. Of Django's own records only errors are stored: a request's 404 or
# 403 is noise there, but a 500 or a refused host is worth keeping.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"console": {"()": "parishkit.sync.logbook.ConsoleFilter"}},
    "handlers": {
        "console": {"class": "logging.StreamHandler", "filters": ["console"]},
        "sqlite": {"class": "parishkit.sync.logbook.SyncLogHandler", "level": "INFO"},
        "sqlite_errors": {
            "class": "parishkit.sync.logbook.SyncLogHandler",
            "level": "ERROR",
        },
    },
    "root": {"handlers": ["console"], "level": "WARNING"},
    "loggers": {
        "parishkit.sync": {"level": "INFO", "handlers": ["sqlite"]},
        "django.request": {"handlers": ["sqlite_errors"]},
        "django.security": {"handlers": ["sqlite_errors"]},
    },
}
