"""Slack back-end for notifications, using a bot token."""

from parishkit.config import ConfigError

from .base import Notifier


class SlackNotifier(Notifier):
    """Post messages to one Slack channel with a bot token."""

    service = "Slack API"

    def __init__(self, *, token: str, channel: str) -> None:
        """Create a notifier that posts to ``channel`` via ``token``.

        ``slack_sdk`` is imported lazily so installations that never enable
        Slack notifications do not need the optional dependency; a missing
        import is surfaced as a clear ``ConfigError``.
        """
        self.channel = channel
        self.destination = f"channel {channel}"
        try:
            from slack_sdk import WebClient
        except ImportError as exc:  # pragma: no cover - exercised by config users
            raise ConfigError("slack_sdk is required for Slack logging") from exc
        self.client = WebClient(token=token)

    def send(self, text: str) -> None:
        """Post ``text`` to the channel; Slack API errors propagate."""
        self.client.chat_postMessage(channel=self.channel, text=text)
