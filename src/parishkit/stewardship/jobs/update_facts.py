"""What an update's notice may say (#3590): checked facts, and a cause in
plain words that can hold no address, secret or path.

The server's updater is another program, and its message may quote anything a
failing tool printed. So nothing here trusts it. A fact of another form is
refused, and of the cause only what is plainly a word, a number, a date, a
time or a version is kept (``plain_cause``). This module is free of Django,
as the private mail helper checks the facts again (``jobs.operational_payload``).
"""

import re
from dataclasses import dataclass
from types import MappingProxyType

# How an update ended short of "done" (the updater's own words, HT-R-035),
# and what the notice says for each.
OUTCOMES = MappingProxyType(
    {
        "refused": "The update did not start",
        "deferred": "The update was put off",
        "abandoned": "The update was called off before it was installed",
        "failed": "The update failed",
        "interrupted": "The update was interrupted",
    }
)
# A run refused while the site is down: what broke it was an update before this
# one, which ended too suddenly to tell of itself (a power cut).
REFUSED_DOWN = "An earlier update did not finish, so this one did not start"
# What the run's row says (update_notice_models.UpdateNotice): "sending" while
# the command sends; "sent" once anybody was told, which is final; and
# "undelivered" when nothing can have arrived, so the same run may be told
# again. "unknown" is neither: something may have arrived. It may be told again
# an hour later, for a day, and the portal tells it too.
SENDING, SENT, UNDELIVERED, UNKNOWN = "sending", "sent", "undelivered", "unknown"
STATES = (SENDING, SENT, UNDELIVERED, UNKNOWN)
# A run ID as the updater makes it (hosttools.host.Host.token).
RUN = re.compile(r"[0-9a-f]{16}", re.ASCII)
VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", re.ASCII)
# The most of a cause that is kept, and what stands for what is not.
CAUSE_LIMIT = 300
LEFT_OUT = "[...]"
# One piece of a cause that may be kept, with ordinary punctuation around it:
# an ordinary word, a few names, a small number or version (three parts, so
# no IP address), a date, a time, or a release. Case that changes inside a
# word, or digits among its letters, is how a key or a token looks.
_PLAIN = re.compile(
    r"""[("']*(?:
        (?:[A-Z]?[a-z]{1,20}|[A-Z]{1,12})(?:[-'][a-z]{1,20})?
        |PostgreSQL|GitHub|ParishKit
        |[0-9]{1,6}(?:\.[0-9]{1,6}){0,2}%?
        |[0-9]{4}-[0-9]{2}-[0-9]{2}
        |[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?
        |(?:stewardship-)?v[0-9]{1,6}(?:\.[0-9]{1,6}){2}
    )[)"'.,;:!?]*|-|\[\.\.\.\]""",
    re.ASCII | re.VERBOSE,
)


def plain_cause(text):
    """The plain words of ``text``, or None when it has none.

    Every other piece (an address, a path, a command's option, a token) is
    left out and marked, so the reader knows the server's own log says more.
    The same text comes out of a second pass, which is how the private helper
    checks it. This cannot know a secret made of ordinary words; the updater
    takes those out of its messages before they get here (HT-R-030).
    """
    kept, size = [], 0
    for piece in text.split():
        piece = piece if _PLAIN.fullmatch(piece) else LEFT_OUT
        if piece == LEFT_OUT and kept[-1:] == [LEFT_OUT]:
            continue
        size += len(piece) + 1
        if size > CAUSE_LIMIT - len(LEFT_OUT):
            kept = [*kept, LEFT_OUT] if kept[-1:] != [LEFT_OUT] else kept
            break
        kept.append(piece)
    return None if set(kept) <= {LEFT_OUT, "-"} else " ".join(kept)


@dataclass(frozen=True)
class UpdateFacts:
    """One failed update: the updater's run, how it ended, the versions from
    and to (or None), whether the site is down, and the cause, if any."""

    run: str
    outcome: str
    running: str | None
    target: str | None
    site_down: bool
    cause: str | None = None

    def __post_init__(self):
        """Refuse any other form, naming no value."""
        if (
            type(self.run) is not str
            or not RUN.fullmatch(self.run)
            or type(self.outcome) is not str
            or self.outcome not in OUTCOMES
            or type(self.site_down) is not bool
            or not all(
                version is None or type(version) is str and VERSION.fullmatch(version)
                for version in (self.running, self.target)
            )
            or self.cause is not None
            and (type(self.cause) is not str or plain_cause(self.cause) != self.cause)
        ):
            raise ValueError("Invalid update facts.")
