"""Seam for administrator notifications (#2218).

``send()`` is the single call site for "tell the administrators". Until
#2218 supplies the notification providers (see the providers spec's
Notify), it writes a log record, which reaches stdout and journald.
Callers never pass secrets, tokens or ID-token contents.
"""

import logging

LOGGER = logging.getLogger(__name__)


def send(level: int, subject: str, body: str = "") -> None:
    """Notify the administrators; a log record at ``level`` until #2218."""
    LOGGER.log(level, "notification: %s%s", subject, f": {body}" if body else "")
