"""Settings for Sync's tests: fixed values, no files outside the test's own."""

from .base import *  # noqa: F403
from .base import sqlite_database

SECRET_KEY = "sync-test-only-not-a-production-secret"
ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]
# pytest-django gives SQLite tests their own in-memory database.
DATABASES = sqlite_database(":memory:")
DATABASES["default"]["NAME"] = ":memory:"
# Tests that exercise the barrier point this at a file under tmp_path.
SYNC_MAINTENANCE_FILE = None
# A per-test keyring under tmp_path (tests/sync/conftest.py), never a real one.
SYNC_KEYRING_DIR = None
