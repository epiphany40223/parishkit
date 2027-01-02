"""Settings for a running portal, assembled from the bootstrap file.

``parishkit-sync`` installs the bootstrap (file plus command-line overrides)
before Django imports this module; see ``parishkit.sync.runtime``.
"""

from parishkit.paths import runtime_root
from parishkit.sync import runtime

from .base import *  # noqa: F403
from .base import sqlite_database

_BOOTSTRAP = runtime.current()

SECRET_KEY = runtime.secret_key(_BOOTSTRAP.secret_key_file)
DATABASES = sqlite_database(_BOOTSTRAP.database)
ALLOWED_HOSTS = list(_BOOTSTRAP.allowed_hosts)
SYNC_TRUSTED_PROXIES = _BOOTSTRAP.trusted_proxies
SYNC_MAINTENANCE_FILE = _BOOTSTRAP.maintenance_file
SYNC_UPDATE_STATUS = runtime_root() / "updates" / "update-status.json"
SYNC_KEYRING_DIR = _BOOTSTRAP.keyring_dir
SYNC_KEYRING_HOST_DIR = _BOOTSTRAP.keyring_host_dir
STATIC_ROOT = _BOOTSTRAP.static_root

# Hashed names (sync.<hash>.css) so the proxy can cache static files for a
# long time and an update can never serve a stale asset. The manifest also
# rewrites sync.css's @import. `parishkit-sync collectstatic` must run
# before the portal starts; serving STATIC_ROOT is the installer's (#2225).
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"
    },
}
