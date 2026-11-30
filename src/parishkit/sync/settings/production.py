"""Settings for a running portal, assembled from the bootstrap file.

``parishkit-sync`` installs the bootstrap (file plus command-line overrides)
before Django imports this module; see ``parishkit.sync.runtime``.
"""

from parishkit.sync import runtime

from .base import *  # noqa: F403
from .base import sqlite_database

_BOOTSTRAP = runtime.current()

SECRET_KEY = runtime.secret_key(_BOOTSTRAP.secret_key_file)
DATABASES = sqlite_database(_BOOTSTRAP.database)
ALLOWED_HOSTS = list(_BOOTSTRAP.allowed_hosts)
SYNC_TRUSTED_PROXIES = _BOOTSTRAP.trusted_proxies
SYNC_MAINTENANCE_FILE = _BOOTSTRAP.maintenance_file
STATIC_ROOT = _BOOTSTRAP.static_root
