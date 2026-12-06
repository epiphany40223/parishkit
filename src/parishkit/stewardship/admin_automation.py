"""Stewardship's session adapter for the generic automation interface (#2779).

``pk-stewardship admin pages|get|post|help`` (through the host wrapper,
``pk-admin``) runs the shared command line of ``parishkit.automation`` with
this adapter, as the Stewardship admin-automation spec's "Generic
interface" and "In-process dispatch" say:

- **Sessions.** Each invocation reads the wrapper's preamble, admits its
  process exactly as the per-page commands do (``admin_cli.ADMISSION``:
  the web profile, the web's SQL login and signing keyring), then admits
  the automation session through ``AdminCaller.from_automation``, which
  opens a command session; the command session ends at exit. The session
  layer meets the shared floor: approval only from a signed-in
  Administrator's browser, at most 30 days, only the secret's digest
  stored, revocable, and refused on the web path (and a web session is
  never accepted here).
- **Requests.** Each request the dispatcher builds carries the command
  session's Django session and the automation caller
  (``admin_caller.REQUEST_CALLER``), and keeps the invocation's
  correlation; ``AdminCaller.from_request`` returns that caller, so every
  view's own admission, scope and SQL guards apply. The web's full
  middleware stack runs (``MIDDLEWARE_REVIEWED``); only the CSRF check is
  exempted, for these requests alone.
- **Registry.** Routes come from the URL resolver (``urls.admin_patterns``)
  and the Admin navigation registry; excluded pages, personal-data
  declarations and the forms that need ``--yes`` are named below.
- **Outcome.** A Stewardship view redirects after a POST only once its
  change committed; a refusal is drawn in place with an error status or
  field errors. So a POST that redirects to a page that opens is
  ``saved`` here (``read_outcome``).
- **Audit.** Each POST records one ``admin_cmd_post`` event (the
  Administrator as actor, the automation session as subject), after the
  view returned; the page's own events say what was done.

This first slice declares personal data for only a few pages; every other
page has no declaration and is refused (AUTO-R-013 has no default) until
the next slice declares it. ``--watch``, uploads, downloads, ``--out``,
``--secret`` and Django session reuse across invocations come later.
"""

import contextlib
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import UUID

from parishkit.automation import cli as shared
from parishkit.automation import errors
from parishkit.automation.adapter import Invocation, Route, SessionAdapter
from parishkit.automation.extract import Markup

# Every middleware of the web's stack, and how a dispatched request meets
# it. The dispatcher runs the full stack (the Sync review of #2781, M1);
# a test fails when the web's list differs from this one, so a new
# middleware is reviewed here before automation runs under it.
CSRF = "parishkit.stewardship.accounts.sessions.NamespacedCsrfMiddleware"
MIDDLEWARE_REVIEWED = {
    "parishkit.stewardship.observability.CorrelationMiddleware": (
        "runs; keeps the invocation's correlation for dispatcher requests"
    ),
    "parishkit.stewardship.request_scope.RequestScopeMiddleware": "runs",
    "parishkit.stewardship.accounts.branding_context.DateFormatMiddleware": "runs",
    "parishkit.stewardship.web.security.SecurityBoundaryMiddleware": (
        "runs; the request names the web's own host"
    ),
    "django.middleware.security.SecurityMiddleware": "runs",
    "parishkit.stewardship.accounts.authentication.AuthLimitMiddleware": "runs",
    "parishkit.stewardship.accounts.sessions.NamespacedSessionMiddleware": (
        "runs; uses the command session's store the adapter attached"
    ),
    "django.contrib.auth.middleware.AuthenticationMiddleware": "runs",
    "django.contrib.messages.middleware.MessageMiddleware": "runs",
    CSRF: (
        "runs; dispatcher-built requests alone carry Django's per-request "
        "exemption, as no browser or cross-site origin exists in the process"
    ),
    "parishkit.stewardship.web.error_pages.BrowserErrorMiddleware": "runs",
    "parishkit.stewardship.web.refusal_log.AdminRefusalMiddleware": "runs",
    "parishkit.stewardship.accounts.access_gate.AccessGateMiddleware": "runs",
    "allauth.account.middleware.AccountMiddleware": "runs",
    "django.middleware.clickjacking.XFrameOptionsMiddleware": "runs",
}

SETUP = (
    "the one-time first-Admin setup wizard; pk-stewardship bootstrap is its "
    "offline counterpart"
)
SIGN_IN = "browser sign-in and session chrome; the session commands cover automation"
HUMAN_SIDE = (
    "the human side of automation: a session cannot end other sessions or "
    "acknowledge the notices that report it"
)
APPROVAL = "approval needs a Google-signed-in browser"
SLASHLESS = "a page's address without its trailing slash, which only redirects"

# The excluded pages (the admin-automation spec's "Excluded pages"),
# refused as a usage error and listed by ``pages`` with the reason.
EXCLUDED = {
    **dict.fromkeys(
        (
            "setup",
            "setup_finishing",
            "setup_source",
            "setup_branding",
            "setup_branding_asset",
            "setup_credential",
            "setup_confirmation",
            "setup_mail",
            "setup_mail_status",
            "setup_notification",
            "setup_notification_status",
            "setup_step",
        ),
        SETUP,
    ),
    **dict.fromkeys(
        ("login", "logout", "session_status", "session_renew", "signed_in_sessions"),
        SIGN_IN,
    ),
    **dict.fromkeys(("automation_sessions", "automation_notices"), HUMAN_SIDE),
    "automation_approval": APPROVAL,
}

# Routes whose answer carries a secret or token: always excluded, with no
# override (AUTO-R-019; the Administrator's decision of 2026-12-06 that
# credential Reveal is never reachable through automation). No Admin page
# shows a stored secret today; a route that ever does is named here.
REVEALS_SECRETS = frozenset()

# Personal-data declarations (AUTO-R-013): True for a page that shows
# Family-level personal data, False for one that does not. A route with no
# entry is refused like a personal-data page. This first slice declares
# only the pages its tests read; the next slice declares every route. (System
# health waits for it too: its previews call the recording privileged check,
# which would ask a preview for --yes.)
PERSONAL_DATA = {
    "index": False,
    "delivery_control": False,
}

# Forms whose submission needs --yes (AUTO-R-010; the spec's
# "Command-line confirmation"), by page and form id, until the shared
# confirmation components mark them (``data-pk-confirm``). The seam still
# refuses any privileged action without --yes (``sign_in_instant``).
CONFIRM = {
    ("delivery_control", "confirm"): "privileged",
}

MARKUP = Markup(
    form_id_field="action",
    menu_class="admin-sidebar",
    unavailable_class="disabled-control",
    prerequisite_attributes=frozenset({"data-missing-hint"}),
    show_when_attribute="data-show-when",
    live_attributes=frozenset(
        {"data-live-url", "data-refresh-url", "data-reread-every"}
    ),
    # The spec's "Markers": the existing notice classes give the levels
    # (besides role="alert" and role="status", which the extractor reads
    # anyway), and base.html draws components/errors.html's summary with
    # data-error-summary. A plain "notice" is the portal's default kind, a
    # warning (UI conventions, Notices); it comes last, so a level class
    # beside it wins.
    notice_classes={
        "notice-error": "error",
        "notice-info": "info",
        "notice": "warning",
    },
    error_summary_attribute="data-error-summary",
)

# The status a refused page answers with, as its closed reason.
STATUS_REASONS = {
    400: "invalid",
    403: "denied",
    404: "not_available",
    409: "stale_version",
    410: "not_available",
}


def _role(capability):
    """The least role holding ``capability`` (#952's ladder)."""
    from .accounts.policy import LEADER_CAPABILITIES, STAFF_CAPABILITIES

    if capability in LEADER_CAPABILITIES:
        return "Ministry leader"
    if capability in STAFF_CAPABILITIES:
        return "Staff"
    return "Administrator"


def _kind(name, pattern, pages, polled):
    """A route's kind: a registered page, a polled status read, a file or an action."""
    if name in pages:
        return "page"
    if name in polled or name.endswith("_status") or name.endswith("_counts"):
        return "status"
    if "download" in name:
        return "file"
    return "action"


class StewardshipAdapter(SessionAdapter):
    """The Admin portal's side of ``pk-admin pages|get|post|help``."""

    namespace = "admin"
    program = "pk-stewardship admin"
    home = "index"
    markup = MARKUP
    request_key_field = "request_key"

    def __init__(self):
        """No process is admitted yet."""
        self.admitted = False

    # ------------------------------------------------------------ registry

    def routes(self):
        """Every ``admin:`` route with its registry facts."""
        from . import urls
        from .accounts import admin_navigation as navigation
        from .admin_urls import mail

        polled = {pattern.name for pattern in mail.polled_patterns}
        menu = {entry.name: entry for entry in navigation.MENU}
        found = []
        for pattern in urls.admin_patterns:
            name = pattern.name
            if not name:
                continue
            page = navigation.PAGES.get(name)
            entry, chain = None, name
            while chain is not None and entry is None:
                entry = menu.get(chain)
                chain = (
                    navigation.PAGES[chain].parent
                    if chain in navigation.PAGES
                    else None
                )
            excluded = EXCLUDED.get(name)
            if excluded is None and name.endswith("_slashless"):
                excluded = SLASHLESS
            found.append(
                Route(
                    name=name,
                    kind=_kind(name, pattern, navigation.PAGES, polled),
                    args=tuple(getattr(pattern.pattern, "converters", {}) or ()),
                    title=str(page.label) if page else None,
                    group=(
                        str(navigation.SECTION_LABELS[page.section])
                        if page and page.section
                        else None
                    ),
                    purpose=None,
                    role=_role(entry.capability)
                    if entry and entry.capability
                    else "Administrator",
                    personal_data=PERSONAL_DATA.get(name),
                    excluded=excluded,
                    secret=name in REVEALS_SECRETS,
                )
            )
        return found

    def confirm_kind(self, page, form):
        """The ``confirm`` kind of a form this adapter names."""
        return CONFIRM.get((page, form.get("id")))

    # ------------------------------------------------------------ options

    def add_arguments(self, parser):
        """``--config`` and ``--session-stdin``, which the wrapper supplies."""
        parser.add_argument("--config", type=Path, required=True)
        parser.add_argument("--session-stdin", action="store_true", required=True)

    def offline(self, args, *, stdin):
        """``pages`` and ``help`` check the preamble's form and read no database.

        Django is set up from the base settings when this process has none,
        so the URL resolver and navigation registry load; nothing connects.
        """
        from django.conf import settings

        from . import admin_cli

        admin_cli.read_preamble(stdin)
        if not settings.configured:
            import django

            base = import_module("parishkit.stewardship.settings.base")
            settings.configure(
                **{name: getattr(base, name) for name in dir(base) if name.isupper()}
            )
            django.setup()

    # ------------------------------------------------------------ sessions

    @contextlib.contextmanager
    def invocation(self, args, *, stdin, stderr, correlation_id):
        """Admit the process and the automation session; end it at exit."""
        from . import admin_cli
        from .accounts.admin_caller import AdminCaller
        from .accounts.automation_sessions import close_command_session, database_now
        from .audit.schemas import Action
        from .deployment import load_deployment
        from .observability import correlation

        preamble = admin_cli.read_preamble(stdin)
        with correlation(UUID(correlation_id)):
            configuration = load_deployment(args.config)
            with admin_cli.ADMISSION(configuration) as runtime:
                self.admitted = True
                self._install_web_runtime(runtime)
                caller = AdminCaller.from_automation(
                    preamble.secret,
                    preamble.host_digest,
                    store=runtime.store,
                    pairing=runtime.pairing,
                )
                state = {
                    "caller": caller,
                    "runtime": runtime,
                    "preamble": preamble,
                    "requests": [],
                    "command": args.verb,
                }
                invocation = Invocation(
                    correlation_id=correlation_id,
                    session=admin_cli.session_block(caller.automation_session),
                    read_only=caller.read_only,
                    yes=bool(getattr(args, "yes", False)),
                    state=state,
                )
                try:
                    # The generic interface's --yes, which a privileged
                    # action's recording check reads (sign_in_instant).
                    caller.confirmed = invocation.yes
                    if args.verb == "post":
                        caller.command_type = Action.ADMIN_CMD_POST.value
                    admin_cli.warn_if_expiring(
                        caller.automation_session, database_now(), stderr
                    )
                    yield invocation
                except errors.AutomationError:
                    # A closed refusal of the shared code: no failure entry.
                    raise
                except Exception as error:
                    # An unexpected failure leaves its durable entry while
                    # the web login is still admitted (#617); never raises.
                    admin_cli.record_failure(
                        SimpleNamespace(name=self._command(args)),
                        error,
                        changed=state.get("sent", False),
                        committed=False,
                    )
                    raise
                finally:
                    close_command_session(caller.portal_session)

    @staticmethod
    def _command(args):
        """The closed command name logs record: the verb and the page."""
        return f"{args.verb} {getattr(args, 'page', None) or ''}".strip()

    @staticmethod
    def _install_web_runtime(runtime):
        """Give the in-process views the web's authority runtime.

        The views read ``settings.STEWARDSHIP_AUTH_RUNTIME`` (``runtime()``)
        and the public origin, which the web's own startup sets. Admin pages
        never use the sign-in limiter (only the excluded sign-in routes
        do), so none is assembled here.
        """
        from django.conf import settings

        from .accounts.authentication import AuthRuntime

        if not isinstance(
            getattr(settings, "STEWARDSHIP_AUTH_RUNTIME", None), AuthRuntime
        ):
            settings.STEWARDSHIP_AUTH_RUNTIME = AuthRuntime(
                runtime.store, None, runtime.setup_complete
            )
        if not getattr(settings, "STEWARDSHIP_PUBLIC_ORIGIN", None):
            settings.STEWARDSHIP_PUBLIC_ORIGIN = runtime.public_origin

    def host(self, invocation):
        """The web's public host name, which its host checks accept."""
        return urlsplit(invocation.state["runtime"].public_origin).hostname

    def prepare(self, invocation, request):
        """Attach the command session and the automation caller to a request."""
        from .accounts.admin_caller import REQUEST_CALLER

        caller = invocation.state["caller"]
        request.session = caller.session
        setattr(request, REQUEST_CALLER, caller)
        request.automation_correlation = UUID(invocation.correlation_id)
        request.portal_session = caller.portal_session
        request.principal = caller.principal
        invocation.state["requests"].append(request)
        invocation.state["sent"] = (
            invocation.state.get("sent") or request.method == "POST"
        )

    def landing(self, invocation, landed):
        """Stop at a redirect to the sign-in page, as the spec's exit table says.

        The web's error handling turns a refused admission into a redirect
        to ``login`` (a view's 403 for an ended session becomes one, #2058),
        but so can other refusals. So the redirect is not followed: the
        automation session's admission check runs again, read-only, and
        the command ends with ``session_ended`` (exit 5) only when that
        check now refuses the session; otherwise the redirect is ``denied``
        (exit 1). After a POST the dispatcher reports any stop while
        following redirects as ``outcome_unknown`` (exit 6) instead, since
        the view may already have committed.
        """
        if landed["name"] != "login":
            return
        from .accounts.automation_tokens import SessionUnusable
        from .accounts.sessions import authenticated_admin

        caller = invocation.state["caller"]
        store = invocation.state["runtime"].store
        if authenticated_admin(caller, store=store, read_only=True) is None:
            raise SessionUnusable("session_ended")
        raise errors.Denied("Redirected to sign-in.")

    # ------------------------------------------------------------ outcome

    def read_outcome(self, method, result, extracted):
        """A POST's outcome, by Stewardship's redirect-after-commit convention.

        AUTO-R-018's second way, as Stewardship's views behave today: a
        view redirects after a POST only once its change committed, draws a
        refusal in place with an error status or field errors, and draws a
        preview or review in place, unchanged, with 200. An outcome marker
        on the landed page, once the shared components carry one, wins.
        """
        from .web.refusals import IN_PLACE

        if method != "post":
            return {"result": "none", "reason": None, "message": None}
        if extracted.get("outcome_marker"):
            return dict(extracted["outcome_marker"])
        # The page's own closed reason for a refusal (web.refusals.annotate).
        reason = getattr(result.first, "stewardship_reason", None)
        message = next(
            (n["text"] for n in extracted.get("notices", ()) if n["level"] == "error"),
            None,
        )
        invalid = any(
            field.get("errors")
            for form in extracted.get("forms", ())
            for field in form.get("fields", ())
        )
        if invalid or result.status == 400:
            return {
                "result": "invalid",
                "reason": reason or "invalid",
                "message": message,
            }
        if result.status >= 400 or getattr(result.first, IN_PLACE, False):
            # An error status, or a refusal the view drew in place with 200.
            return {
                "result": "refused",
                "reason": reason or STATUS_REASONS.get(result.status, "denied"),
                "message": message,
            }
        if result.redirected:
            # The view redirected, so its change committed, whatever the
            # page it lands on (or a page not followed) shows.
            return {"result": "saved", "reason": None, "message": None}
        if 200 <= result.status < 300:
            return {"result": "none", "reason": None, "message": message}
        # A bare redirect leaving the admin pages, or anything else: unread.
        return None

    def record_post(self, invocation, page, form_id, outcome):
        """One ``admin_cmd_post`` event, after the view returned."""
        from django.db import transaction

        from .audit.schemas import Action, ActorKind, Outcome
        from .audit.services import record_action

        caller = invocation.state["caller"]
        result = (outcome or {}).get("result")
        word = (
            Outcome.SUCCEEDED
            if result in {"saved", "none"}
            else Outcome.DENIED
            if result in {"refused", "invalid"}
            else Outcome.FAILED
        )
        with transaction.atomic():
            record_action(
                Action.ADMIN_CMD_POST,
                actor_kind=ActorKind.PORTAL_USER,
                actor_id=caller.principal.identity,
                subject_id=caller.automation_session_id,
                context={"outcome": word},
            )

    # ------------------------------------------------------------- errors

    def classify(self, error, *, sent):
        """A shared refusal keeps its code; the rest map as ``admin_cli`` maps them."""
        from . import admin_cli

        if isinstance(error, errors.AutomationError):
            return error.code
        return admin_cli.classify(error, admitted_process=self.admitted, changed=sent)

    def exit_of(self, code):
        """The exit of a code: Stewardship's table, then the shared one."""
        from . import admin_cli

        if code in admin_cli.EXIT_CODES:
            return admin_cli.EXIT_CODES[code]
        return super().exit_of(code)

    def message(self, code):
        """The message of a code: the shared one, else Stewardship's."""
        from parishkit.automation.adapter import MESSAGES

        from . import admin_cli

        return (
            MESSAGES.get(code) or admin_cli.MESSAGES.get(code) or MESSAGES["internal"]
        )

    def refused(self, invocation, error, code, command):
        """Record a refusal the command made itself, as the per-page commands do.

        Exit 1 and 2 only (``record_command_refusal`` ignores the rest); the
        actor is the session's Administrator. It never raises.
        """
        from . import admin_cli

        caller = invocation.state["caller"]
        context = {"actor_id": caller.principal.identity}
        if code not in admin_cli.EXIT_CODES:
            # A shared code (excluded, personal_data) logs as its exit's
            # Stewardship code.
            code = {2: "usage", 1: "denied"}.get(self.exit_of(code), code)
        admin_cli.record_command_refusal(
            SimpleNamespace(name=command),
            error,
            context,
            admitted=True,
            changed=invocation.state.get("sent", False),
            committed=False,
            code=code,
        )

    def request_headers(self, invocation):
        """The headers a browser's form post sends, so views answer with pages.

        The Admin views and the browser-error middleware draw a person's
        page for a navigation and typed JSON for a script; automation reads
        what the person sees.
        """
        return {"Accept": "text/html", "Sec-Fetch-Mode": "navigate"}

    def confirming(self, invocation):
        """The ``task_started`` line records ``confirmation`` ``yes``."""
        from .observability import Event, correlation, emit

        with correlation(UUID(invocation.correlation_id)):
            emit(Event.TASK_STARTED, confirmation="yes")

    def log_invocation(self, facts, correlation_id):
        """One ``task_completed`` line with the invocation's closed facts.

        A name that is not a plain identifier (a mistyped page) is left
        out rather than logged.
        """
        import re

        from .observability import Event, correlation, emit

        if facts.get("verb") not in {"get", "post"}:
            return
        safe = dict(facts)
        for key in ("route", "form", "submitter"):
            value = safe.get(key)
            if value is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
                safe[key] = None
        with correlation(UUID(correlation_id)):
            emit(Event.TASK_COMPLETED, automation=safe)

    def secrets(self, invocation):
        """The session secret, the command session's keys and the CSRF secrets."""
        from .accounts.admin_session_store import stored_key

        caller = invocation.state["caller"]
        values = [invocation.state["preamble"].secret]
        key = getattr(caller.session, "session_key", None)
        if key:
            values += [key, stored_key(caller.session)]
        for request in invocation.state["requests"]:
            values.append(request.META.get("CSRF_COOKIE"))
        return [value for value in values if value]


def main(argv, *, stdin, stdout, stderr):
    """Run one generic verb (``argv`` starts with it) with Stewardship's adapter."""
    return shared.main(
        StewardshipAdapter(), argv, stdin=stdin, stdout=stdout, stderr=stderr
    )
