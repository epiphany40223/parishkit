"""Sync's tests run in their own process, under Sync's settings (#2207)."""

from django.conf import settings

import parishkit.sync


def test_sync_tests_run_under_sync_settings():
    """The Sync run never borrows Stewardship's Django settings."""
    assert settings.SETTINGS_MODULE == "parishkit.sync.settings.test"
    assert parishkit.sync.__doc__
