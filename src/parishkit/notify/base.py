"""The notification provider interface."""

from abc import ABC, abstractmethod


class Notifier(ABC):
    """Send a plain-text message to one destination.

    ``service`` and ``destination`` name where messages go, for diagnostics
    only (for example "Slack API" and "channel #alerts"); neither may hold a
    secret. Every back-end sets both; the logging handler still copes if
    one is missing, since reporting a failure must never raise.
    """

    service: str
    destination: str

    @abstractmethod
    def send(self, text: str) -> None:
        """Deliver ``text``; raise on any failure so the caller can report it."""
