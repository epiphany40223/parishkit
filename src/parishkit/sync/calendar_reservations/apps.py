"""Django app configuration for the calendar reservations module."""

from django.apps import AppConfig


def check_key(credential: str) -> None:
    """Ask Google whether this service account can be used. google-auth is
    loaded now and not at the start, as the portal has little memory."""
    from .google import check

    check(credential)


class CalendarReservationsConfig(AppConfig):
    """It has no tables: the module is here for its credential's check."""

    name = "parishkit.sync.calendar_reservations"
    label = "sync_calendar_reservations"
    verbose_name = "ParishKit Sync calendar reservations"

    def ready(self):
        """Register the check of a Google service account."""
        from parishkit.sync.secrets.kinds import register_check

        register_check("google_service_account", check_key)
