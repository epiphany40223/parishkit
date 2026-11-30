"""The logging side of Sync's log: context, redaction, handler and console filter.

``SyncLogHandler`` turns each record into a row and queues it for the
writer (``logbook.writer``); it never waits, never writes and never raises
into the caller. ``context()`` supplies the module, job, run, step and
source columns; ``extra={"fields": {...}}`` a record's JSON fields, and
``extra={"source": ...}`` its source. Secret-looking field names are
redacted before the row is queued.
"""

import logging
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from parishkit.logging import _jsonable

from . import writer

SOURCES = ("web", "scheduler", "host", "job")
CONTEXT_KEYS = ("module", "job", "run", "step", "source")
# The process default: the web process unless a context says otherwise
# (``parishkit-sync`` runs host commands with ``source="host"``).
DEFAULT_SOURCE = "web"

# None until a context is entered (a shared mutable default would leak).
_CONTEXT: ContextVar[dict[str, str] | None] = ContextVar(
    "sync_log_context", default=None
)


@contextmanager
def context(**values: Any) -> Iterator[None]:
    """Tag every record logged inside the block with these columns.

    Accepts ``module``, ``job``, ``run``, ``step`` and ``source``; ``None``
    leaves a column as the enclosing context set it. Built on
    ``contextvars``, so it follows the current thread (or task) only.
    """
    unknown = sorted(set(values) - set(CONTEXT_KEYS))
    if unknown:
        raise TypeError(f"Unknown log context: {', '.join(unknown)}")
    if values.get("source") not in (None, *SOURCES):
        raise ValueError(f"Unknown log source: {values['source']!r}")
    given = {key: str(value) for key, value in values.items() if value is not None}
    token = _CONTEXT.set({**(_CONTEXT.get() or {}), **given})
    try:
        yield
    finally:
        _CONTEXT.reset(token)


# A field name is split into words (see ``name_words``). Any of these words
# makes it secret wherever it appears: ``password_hash``, ``secret_value``,
# ``private_key_pem``, ``APIKey``, ``PGPassword``, ``refresh_token``. ``keys``
# alone is not (it names a list of key IDs or a mapping's keys far more
# often than key material); after another word it is (see
# ``is_secret_name``).
SECRET_WORDS = frozenset(
    {
        "password",
        "passwords",
        "passwd",
        "passphrase",
        "secret",
        "secrets",
        "token",
        "tokens",
        "key",
        "apikey",
        "authorization",
        "cookie",
        "cookies",
        "credential",
        "credentials",
    }
)
# Word pairs that are secret together though each word alone is not: an
# OAuth authorization code (``auth_code``, ``oauthCode``). ``code`` alone
# (``status_code``) and ``auth`` alone (``auth_method``) are not.
SECRET_PAIRS = frozenset({("auth", "code"), ("oauth", "code")})
# A secret word followed by one of these names something about the secret,
# not the secret itself, so the field is kept: ``key_id``, ``keyIds``,
# ``token_count``, ``token_type``, ``cookie_name``, ``token_url``,
# ``authorization_endpoint``, ``key_fingerprint``, ``password_length``,
# ``token_expires_at``. (``private_key_id`` is the key's ID, not the key.)
ABOUT_WORDS = frozenset(
    {
        "id",
        "ids",
        "count",
        "type",
        "name",
        "url",
        "uri",
        "endpoint",
        "fingerprint",
        "length",
        "expires",
        "expiry",
    }
)
REDACTED = "[redacted]"
# Word boundaries inside a name: lower case or a digit then upper case
# (``apiKey``), and an acronym then a capitalised word (``APIKey``,
# ``PGPassword``).
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
# Digits glued to letters are their own word (``password2``, ``oauth2``).
_DIGITS = re.compile(r"(?<=[a-z])(?=[0-9])|(?<=[0-9])(?=[a-z])")


def name_words(name: Any) -> list[str]:
    """``name``'s words, lower-cased, split at camelCase, acronyms, digits
    and any character that is not a letter or digit (``X-Authorization``).

    Numbers are dropped, so ``password2`` is ``password`` and
    ``oauth2_code`` is the ``oauth``, ``code`` pair.
    """
    spaced = _DIGITS.sub("_", _CAMEL.sub("_", str(name)).lower())
    return [word for word in re.split(r"[^a-z]+", spaced) if word]


def is_secret_name(name: Any) -> bool:
    """Whether a field called ``name`` may hold a secret.

    Secret when any of its words is a secret word (``SECRET_WORDS``) or
    ends a secret pair (``SECRET_PAIRS``), unless the next word says the
    field is about the secret (``ABOUT_WORDS``: ``key_id``,
    ``token_count``). Case, separators and camelCase do not matter.
    """
    words = name_words(name)
    for index, word in enumerate(words):
        before = words[index - 1] if index else ""
        after = words[index + 1] if index + 1 < len(words) else ""
        # ``keys`` alone is usually a list of key IDs, but after another
        # word (``api_keys``, ``privateKeys``) it holds keys.
        secret = (
            word in SECRET_WORDS
            or (word == "keys" and index > 0)
            or (before, word) in SECRET_PAIRS
        )
        if secret and after not in ABOUT_WORDS:
            return True
    return False


def redact(value: Any) -> Any:
    """``value`` with every secret-named field's value, at any depth, redacted."""
    if isinstance(value, dict):
        return {
            key: REDACTED if is_secret_name(key) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


class SyncLogHandler(logging.Handler):
    """Queue each record for the log table (see ``logbook.writer``).

    Skips the writer's own logger and anything logged on the writer
    thread, so a write can never log its way back here.
    """

    def emit(self, record: logging.LogRecord) -> None:
        """Queue ``record`` as a row; on any failure, report it and go on."""
        if (
            record.name == writer.LOGGER_NAME
            or threading.current_thread().name == writer.THREAD_NAME
        ):
            return
        try:
            writer.writer().put(self.row(record))
        except Exception:
            self.handleError(record)

    def row(self, record: logging.LogRecord) -> tuple:
        """The row for ``record``: context columns, message and redacted fields.

        The message includes any traceback, as the console would show it.
        JSON-ready conversion runs before redaction, so a dataclass's or
        object's secret-named attribute is redacted too.
        """
        tags = _CONTEXT.get() or {}
        return writer.make_row(
            at=record.created,
            level=record.levelno,
            logger=record.name,
            message=self.format(record),
            fields=redact(_jsonable(getattr(record, "fields", None) or {})),
            module=tags.get("module", ""),
            job=tags.get("job", ""),
            run=tags.get("run", ""),
            step=tags.get("step", ""),
            source=str(
                getattr(record, "source", None) or tags.get("source", DEFAULT_SOURCE)
            ),
        )


class ConsoleFilter(logging.Filter):
    """Pass WARNING and above, plus records marked ``extra={"console": True}``.

    The console (journald) gets errors and run summaries; the full detail
    is in the log table (logging spec, Console output).
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Whether ``record`` goes to the console."""
        return record.levelno >= logging.WARNING or bool(
            getattr(record, "console", False)
        )
