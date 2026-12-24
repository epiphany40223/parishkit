"""The session adapter contract each product implements (AUTO-R-012).

The shared command line knows nothing about a product's sessions, roles,
pages or audit. A product supplies one ``SessionAdapter`` that:

- admits the command-line session for one invocation as a named person
  with the session's scope, and ends it at exit (``invocation``); the
  product's session layer must meet the shared floor (approval only from a
  live browser sign-in, a bounded lifetime, only a digest of the secret
  stored, revocation, refusal in both directions);
- prepares each request the dispatcher builds (``prepare``), attaching
  that session and the product's caller, so the view's own admission sees
  it;
- names its admin namespace, routes and their registry facts (``routes``:
  kind, title, group, purpose, role, arguments, personal data, excluded
  pages and routes that return secrets), its markup (``markup``), its
  confirmation forms (``confirm_kind``) and passive-read forms
  (``passive_form``);
- says how a POST's outcome is read (``read_outcome``; an outcome it
  cannot read exits 6 and is never guessed, so a bare redirect is never
  success unless the product declares its convention);
- records the product's audit event for each POST (``record_post``), maps
  exceptions to its closed error codes (``classify``) and its pages'
  refusal reasons too (``refusal_code``), says which outages surely changed
  nothing (``only_reads``, ``nothing_changed``), and gives each code's
  message and exit (``message``, ``exit_of``);
- lists the secret strings of the invocation (the session secret, the
  Django session key, the CSRF secret) so nothing printed carries them
  (``secrets``), and names the secret fields whose values only
  ``--secret`` may give (``secret_fields``);
- supplies its passive-read marker for a watch's later reads
  (``passive_headers``), what a watch does between reads (``watch_wait``)
  and how a watch's timeout is logged (``watch_timed_out``).
"""

import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

from . import errors
from .extract import Markup

LOG = logging.getLogger("parishkit.automation")


@dataclass(frozen=True)
class Route:
    """One admin route as ``pages`` lists it (AUTO-R-004).

    ``personal_data`` is None when the route has no declaration, which is
    refused like a personal-data page (AUTO-R-013: no default). ``excluded``
    is the reason the product excludes the route, or None; ``secret`` marks
    a route whose answer carries a secret or token, which is excluded.
    """

    name: str
    kind: str
    args: tuple = ()
    title: str | None = None
    group: str | None = None
    purpose: str | None = None
    role: str | None = None
    personal_data: bool | None = None
    excluded: str | None = None
    secret: bool = False

    def listing(self):
        """The route's entry in the ``pk-pages/1`` document."""
        return {
            "name": self.name,
            "kind": self.kind,
            "title": self.title,
            "group": self.group,
            "purpose": self.purpose,
            "role": self.role,
            "args": list(self.args),
            "personal_data": self.personal_data,
            "excluded": self.excluded
            or ("returns a secret or token" if self.secret else None),
        }


@dataclass
class Invocation:
    """One admitted invocation: its session and what the dispatcher needs.

    ``session`` is the document's ``session`` member (the public
    automation-session id and deadline, never a key); ``read_only`` the
    session's scope; ``yes`` whether ``--yes`` was given; ``state`` is the
    adapter's own (its caller, runtime and so on).
    """

    correlation_id: str
    session: dict | None
    read_only: bool
    yes: bool = False
    state: dict = field(default_factory=dict)


# The words of a POST's outcome and the exit each gives.
OUTCOME_EXITS = {
    "saved": errors.DONE,
    "none": errors.DONE,
    "refused": errors.REFUSED,
    "invalid": errors.REFUSED,
}


# The error codes a page's refusal may have, all exit 1.
REFUSAL_CODES = frozenset({"denied", "invalid", "stale_version", "not_available"})
# The status a refused page answers with, as its closed reason.
STATUS_REASONS = {
    400: "invalid",
    403: "denied",
    404: "not_available",
    409: "stale_version",
    410: "not_available",
}


class SessionAdapter:
    """The product's side of the automation command line; see the module."""

    namespace = "admin"
    program = "pk-admin"
    home = "index"
    markup = Markup()
    # The hidden field holding a form's request key, which only
    # --request-key may set (AUTO-R-009, AUTO-R-011).
    request_key_field = None
    # Whether a get refuses a query parameter its page never looked at
    # (AUTO-R-004); a product opts in.
    checks_parameters = False

    def routes(self):
        """Every route of the admin namespace, as ``Route`` entries."""
        raise NotImplementedError

    def help_topics(self):
        """The help topics: a dict of topic key to title (may be empty)."""
        return {}

    def help_text(self, topic):
        """The plain text of one help topic, as people read it."""
        raise errors.UsageError("Unknown help topic.")

    def add_arguments(self, parser):
        """Add the product's own options (such as ``--config``) to a verb."""

    def offline(self, args, *, stdin):
        """Prepare ``pages`` or ``help``, which read no database (default: nothing)."""

    @contextmanager
    def invocation(self, args, *, stdin, stderr, correlation_id):
        """Admit the process and the session for one command; end it at exit."""
        raise NotImplementedError
        yield  # pragma: no cover

    def host(self, invocation):
        """The web's host name, so the web's host checks pass."""
        raise NotImplementedError

    def prepare(self, invocation, request):
        """Attach the session and caller to a request the dispatcher built."""
        raise NotImplementedError

    def landing(self, invocation, landed):
        """Check a page a redirect reaches; raise to stop (default: allow)."""

    def confirm_kind(self, page, form):
        """The ``confirm`` kind of a form the product names, or None."""
        return None

    def passive_form(self, page, form):
        """Whether a POST form only reads (filters), so read-only may send it."""
        return False

    def read_outcome(self, method, result, extracted):
        """A POST's outcome: ``result``, ``reason`` and ``message``, or None.

        None means the outcome cannot be read, which is never guessed: the
        command exits 6 (AUTO-R-018). The default reads the landed page's
        outcome marker (AUTO-R-017) first; without one, field errors are
        ``invalid`` and an error status ``refused``, and anything else (a
        bare redirect, an answer drawn in place) cannot be read. A product
        that declares another convention overrides this.
        """
        if method != "post":
            return {"result": "none", "reason": None, "message": None}
        if extracted.get("outcome_marker"):
            return dict(extracted["outcome_marker"])
        errors_shown = any(
            field.get("errors")
            for form in extracted.get("forms", ())
            for field in form.get("fields", ())
        )
        message = next(
            (
                notice["text"]
                for notice in extracted.get("notices", ())
                if notice["level"] == "error"
            ),
            None,
        )
        if errors_shown:
            return {"result": "invalid", "reason": "invalid", "message": message}
        if result.status >= 400:
            return {"result": "refused", "reason": None, "message": message}
        return None

    def record_post(self, invocation, page, form_id, outcome):
        """Record the product's audit event for one POST (default: none)."""

    def classify(self, error, *, sent):
        """The closed error code of an exception (``sent``: a POST was sent)."""
        if isinstance(error, errors.AutomationError):
            return error.code
        return "outcome_unknown" if sent else "internal"

    def nothing_changed(self, answer):
        """Whether the product says its view's 503 surely changed nothing.

        ``answer`` is the view's own response, before any middleware, or
        None when the view raised. The default says no: a product marks the
        few answers it gives only before a change, or after its transaction
        rolled back.
        """
        return False

    def only_reads(self, posted):
        """Whether the product says the POST request ``posted`` only reads.

        A report that takes its filters or its download as a POST changes
        nothing however it ends, so this needs no answer from its view. The
        default says no; a product reads it from the view, never from a list
        of pages, which would go stale.
        """
        return False

    def may_have_changed(self, posted):
        """Whether the POST request ``posted`` may have changed something.

        An outage (a 503, or an error such as a lost connection) is
        ``unavailable`` (exit 3) only when this is false, else
        ``outcome_unknown`` (exit 6): the view may have committed first. It
        is false when the view was never called or the product says so
        (``only_reads``, ``nothing_changed``), and true whenever it is not
        known.
        """
        if posted is None:
            return True
        return posted.view_started and not (
            self.only_reads(posted) or self.nothing_changed(posted.view_answer)
        )

    def refusal_code(self, reason):
        """The closed error code of a page's refusal, by the page's reason.

        A product whose pages give finer reasons than the closed codes maps
        them here; the document keeps the page's own reason beside the code.
        """
        return reason if reason in REFUSAL_CODES else "denied"

    def read_refusal(self, response):
        """The closed error code of a page that refuses a ``get``, by its status."""
        return STATUS_REASONS.get(response.status_code, "denied")

    def exit_of(self, code):
        """The exit code of a closed error code."""
        return EXITS.get(code, errors.UNAVAILABLE)

    def message(self, code):
        """The user-facing message of a closed error code."""
        return MESSAGES.get(code, MESSAGES["internal"])

    def secrets(self, invocation):
        """The secret strings of this invocation, which output never carries."""
        return ()

    def refused(self, invocation, error, code, command):
        """Log a refusal the dispatcher made itself (default: nothing)."""

    def request_headers(self, invocation):
        """Headers every dispatched request carries (default: none)."""
        return {}

    def confirming(self, invocation):
        """Note that ``--yes`` confirms the form about to be sent (default: none)."""

    def secret_fields(self):
        """The secret fields: ``{(page, field): (tag, limit)}`` (AUTO-R-011).

        A declared field takes its value only from ``--secret FIELD=-``, as
        one frame with ``tag`` of at most ``limit`` bytes (plus one, so the
        page refuses a longer value in its own words); a ``FIELD=VALUE``
        for it is a usage error, its value is never put in a document, and
        ``--html`` and ``--text`` mask it. A password input is secret
        without a declaration, but only a declared field takes ``--secret``.
        """
        return {}

    def passive_headers(self, invocation):
        """The headers that mark a watch's later reads as passive (UI-S-003)."""
        return {}

    def watch_wait(self, invocation, seconds):
        """Wait between two reads of a watch (default: sleep).

        A product closes its database connection, keeps its command session
        alive and re-checks the automation session here; raising stops the
        watch with that error.
        """
        time.sleep(seconds)

    def watch_timed_out(self, invocation, page, args, limit, elapsed):
        """Log that a watch of ``page`` reached its ``--timeout``.

        ``limit`` and ``elapsed`` are whole seconds; ``args`` are the page's
        route arguments, which may name the record watched.
        """
        LOG.warning(
            "automation watch timed out",
            extra={"page": page, "limit": limit, "elapsed": elapsed},
        )

    def log_invocation(self, facts, correlation_id):
        """Log an invocation's closed facts (AUTO-R-020), never a value."""
        LOG.info(
            "automation command",
            extra={"automation": dict(facts), "correlation": correlation_id},
        )


EXITS = {
    "usage": errors.USAGE,
    "excluded": errors.USAGE,
    "personal_data": errors.USAGE,
    "denied": errors.REFUSED,
    "invalid": errors.REFUSED,
    "not_available": errors.REFUSED,
    "stale_version": errors.REFUSED,
    "unavailable": errors.UNAVAILABLE,
    "internal": errors.UNAVAILABLE,
    "confirmation_required": errors.CONFIRMATION,
    "session_missing": errors.NO_SESSION,
    "session_ended": errors.NO_SESSION,
    "outcome_unknown": errors.UNKNOWN,
    "watch_timeout": errors.WATCH,
    "watch_interrupted": errors.WATCH,
}
MESSAGES = {
    "usage": "The command line is not valid; see --help.",
    "excluded": "That page is not available to automation; use the browser.",
    "personal_data": (
        "That page shows personal data, which is printed only to a file; "
        "nothing was read."
    ),
    "denied": "The command was refused; nothing changed.",
    "invalid": "The page refused the input; nothing changed.",
    "not_available": "That is not available now; nothing changed.",
    "stale_version": "The record changed since it was read; read it again.",
    "unavailable": "A service is temporarily unavailable; nothing changed. Retry.",
    "internal": "An unexpected error stopped the read; retry once, then report it.",
    "confirmation_required": (
        "This form needs --yes, with any typed value or ticked box it asks for; "
        "nothing changed."
    ),
    "session_missing": "No automation session has this secret; pair again.",
    "session_ended": "This automation session has ended; pair again.",
    "outcome_unknown": (
        "The outcome is unknown; read the page before retrying, or repeat "
        "with the same request key."
    ),
    "watch_timeout": "The watch timed out; the last document is shown.",
    "watch_interrupted": "The watch was stopped; the last document is shown.",
}
