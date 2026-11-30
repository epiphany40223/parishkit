"""Seam for administrator notifications (#2468).

``send()`` is the single call site for "tell the administrators". The
shared providers exist (``parishkit.notify``, from #2218), but nothing
configures them for Sync yet. Until #2468 adds the notification settings
(see the providers spec's Notify), it writes a log record, which reaches
stdout and journald.
Callers never pass secrets, tokens or ID-token contents.
"""

import logging

LOGGER = logging.getLogger(__name__)


def send(level: int, subject: str, body: str = "") -> None:
    """Notify the administrators; a log record at ``level`` until #2468."""
    LOGGER.log(level, "notification: %s%s", subject, f": {body}" if body else "")
