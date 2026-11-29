"""Minimal Django settings for Sync's tests (a placeholder until #2212).

Sync's tests run in their own pytest process under these settings, never
under Stewardship's (tests/conftest.py, #2207). The in-memory database keeps
the run credential- and service-free.
"""

SECRET_KEY = "test-scaffold-only-not-a-production-secret"
DEBUG = False
ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1", "[::1]"]
INSTALLED_APPS = []
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
USE_TZ = True
TIME_ZONE = "UTC"
