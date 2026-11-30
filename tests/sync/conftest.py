"""Shared fixtures for Sync's tests."""

import pytest

# Stands in for sign-in's session-only backend until sign-in lands; the
# settings have no backend, so nothing can authenticate without this.
TEST_BACKEND = "django.contrib.auth.backends.ModelBackend"


@pytest.fixture
def signed_in(client, settings, django_user_model):
    """Return a test client with a signed-in administrator session."""
    settings.AUTHENTICATION_BACKENDS = [TEST_BACKEND]
    user = django_user_model.objects.create(username="admin@example.org")
    client.force_login(user, backend=TEST_BACKEND)
    return client


@pytest.fixture
def fixture_urls(settings):
    """Serve the test-only URLconf and templates (``sync.fixture_urls``)."""
    from pathlib import Path

    from sync import fixture_urls as module

    module.STATE.update(notes=[], ticks=0, alert=False, pings=0)
    settings.ROOT_URLCONF = "sync.fixture_urls"
    templates = [dict(engine) for engine in settings.TEMPLATES]
    templates[0]["DIRS"] = [str(Path(__file__).parent / "templates")]
    settings.TEMPLATES = templates
    return module
