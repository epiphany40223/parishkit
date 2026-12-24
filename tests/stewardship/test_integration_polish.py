"""Integration page polish (#199): short-lived key-change results."""

from datetime import timedelta

from django.utils import timezone

from parishkit.stewardship.accounts import integration_credentials as credentials


def test_finished_key_changes_stop_showing_after_an_hour():
    """A settled result is recent for an hour, then drops off the page."""
    now = timezone.now()
    assert not credentials._settled_long_ago(now - timedelta(minutes=50))
    assert credentials._settled_long_ago(now - timedelta(minutes=70))
