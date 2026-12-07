"""The shared exit codes and the refusals the shared code raises itself.

The exit codes are the automation spec's ("Exit codes"); a product lists
its own closed ``error.code`` values within them and maps its exceptions to
them in its adapter (``SessionAdapter.classify``). The exceptions here are
the ones the dispatcher raises before or around a view: each carries its
closed code, so the document never shows exception text.
"""

DONE = 0
REFUSED = 1
USAGE = 2
UNAVAILABLE = 3
CONFIRMATION = 4
NO_SESSION = 5
UNKNOWN = 6
WATCH = 7


class AutomationError(Exception):
    """A refusal with a closed code and exit; its message is never printed.

    The document's message comes from the product's closed message table
    (``SessionAdapter.message``), never from the exception, which may name
    input. ``reason`` is an optional closed reason code the page gave, and
    ``detail`` an optional user-facing sentence the page showed (an
    unavailable form's reason), both safe to print.
    """

    code = "internal"
    exit = UNAVAILABLE

    def __init__(self, message="", *, reason=None, detail=None):
        """Keep the closed reason and the page's own sentence, if any."""
        super().__init__(message)
        self.reason = reason
        self.detail = detail


class UsageError(AutomationError):
    """The command line is not valid; nothing was sent (exit 2)."""

    code = "usage"
    exit = USAGE


class Excluded(UsageError):
    """The page is excluded from automation by the product (AUTO-R-002)."""

    code = "excluded"


class PersonalData(UsageError):
    """A page marked as showing personal data needs ``--out`` (AUTO-R-013)."""

    code = "personal_data"


class NotAvailable(AutomationError):
    """A form the page shows unavailable, with the page's reason (exit 1)."""

    code = "not_available"
    exit = REFUSED


class Unavailable(AutomationError):
    """A form unavailable only while an update or maintenance runs (exit 3)."""

    code = "unavailable"
    exit = UNAVAILABLE


class Denied(AutomationError):
    """The session may not do this (a read-only session's POST; exit 1)."""

    code = "denied"
    exit = REFUSED


class ConfirmationRequired(AutomationError):
    """A form that needs ``--yes`` was submitted without it (AUTO-R-010)."""

    code = "confirmation_required"
    exit = CONFIRMATION


class OutcomeUnknown(AutomationError):
    """The POST may have acted but the page did not say so (exit 6)."""

    code = "outcome_unknown"
    exit = UNKNOWN


class Invalid(AutomationError):
    """A value the page could never accept, such as a secret that is not UTF-8.

    Nothing is sent (exit 1); the message names no part of the value.
    """

    code = "invalid"
    exit = REFUSED


class WatchInterrupted(AutomationError):
    """SIGINT stopped a ``--watch`` before its first document (exit 7)."""

    code = "watch_interrupted"
    exit = WATCH
