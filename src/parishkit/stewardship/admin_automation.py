"""Stewardship's session adapter for the generic automation interface (#2779).

``pk-stewardship admin pages|get|post|help`` (through the host wrapper,
``pk-admin``) runs the shared command line of ``parishkit.automation`` with
this adapter, as the Stewardship admin-automation spec's "Generic
interface" and "In-process dispatch" say:

- **Sessions.** Each invocation reads the wrapper's preamble, admits its
  process exactly as the session commands do (``admin_cli.ADMISSION``:
  the web profile, the web's SQL login and signing keyring), then admits
  the automation session through ``AdminCaller.from_automation``, which
  opens a command session; the command session ends at exit, after its
  view state is kept for the session's next invocation
  (``automation_view_state``, the spec's "Django session reuse"). The session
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

Every route in the admin route set declares whether it shows personal
data (``PERSONAL`` and ``NOT_PERSONAL``); a personal-data page is read only
to an ``--out`` file.

- **Files and watching.** ``--secret`` reaches only the fields
  ``secret_fields`` declares, under the host wrapper's tags and limits; a
  watch's later reads carry ``X-ParishKit-Read: passive``, and between
  reads the adapter closes the database connection, beats the command
  session and re-checks the automation session (``watch_wait``).
"""

import contextlib
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import UUID

from parishkit.automation import cli as shared
from parishkit.automation import errors
from parishkit.automation.adapter import (
    STATUS_REASONS,
    Invocation,
    Route,
    SessionAdapter,
)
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
    "parishkit.stewardship.accounts.branding_context.DateFormatMiddleware": (
        "runs; no browser opens the page, so its times keep their exact text"
    ),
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
# shows a stored secret today, but one answers with a one-use secret (below);
# any route that ever answers with a secret or token is named here.
REVEALS_SECRETS = frozenset(
    {
        # Open form's hand-off (#529) answers with a one-use secret that a
        # browser redeems to open the Family form: a browser-only action
        # whose answer is a secret, so automation never retrieves it.
        "family_open_form",
    }
)

# Personal-data declarations (AUTO-R-013; the spec's "Personal data on the
# command line"): the routes whose answer shows Family-level personal data
# (Family names, contact details and codes, directories, financial detail,
# information and Ministry follow-up items, delivery recipients, the
# Testing Families list, the names behind chosen-Family DUIDs, a Family's
# timeline) and the ParishSoft people behind Ministry leaders and name
# suggestions. An action route is declared by what it draws in place when
# it does not redirect. When unsure, a route is declared personal: that
# only asks for --out. Every other route in the admin route set shows no
# personal data (NOT_PERSONAL); a route in neither has no declaration and
# is refused (no default), which the guard test fails on.
PERSONAL = frozenset(
    {
        # Families and their responses.
        "family_directory",
        "family_directory_export",
        "find_family",
        # Its review names the Family (#3235).
        "family_link_email",
        "timeline",
        "timeline_export",
        "family_open_form",
        "presence",
        "source_form",
        "review_wizard",
        "review_wizard_page",
        "go_live_families",
        "reminder_workgroup",
        # Reports with Family rows, and their exports.
        "financial_report",
        "financial_export",
        "pledges_to_enter",
        "pledges_to_enter_export",
        "limitations_report",
        "limitations_export",
        "question_answers",
        "question_answers_export",
        "memberships_to_renew",
        "memberships_to_renew_export",
        "census_changes",
        "census_changes_export",
        "update_parishsoft",
        "update_parishsoft_confirmation",
        "update_parishsoft_retries",
        "information_queue",
        "information_export",
        "information_item",
        "information_contacts_status",
        "ministry_report",
        "ministry_followup_export",
        "ministry_followup_item",
        "ministry_followup_update",
        "ministry_followup_roster",
        "parishsoft_fixes",
        "parishsoft_fixes_status",
        "past_campaign_review",
        "past_campaign_import",
        "report_export_download",
        "weekly_digest_snapshot",
        "weekly_digest_item",
        "daily_digest_snapshot",
        "daily_digest_download",
        "report_email_render",
        "report_email_send",
        "report_email_send_item",
        # Mail recipients.
        "mail_queue",
        "family_email_sends",
        "deliveries",
        "delivery",
        "delivery_resolve",
        "delivery_bounce_report",
        "delivery_refusals",
        "delivery_refusal",
        "delivery_refusal_clear",
        "held_emails",
        "campaign_mail",
        "campaign_mail_families",
        # ParishSoft people: Ministry leaders and name suggestions.
        "ministries",
        "ministry_leaders_status",
        "ministry_leaders_export",
        "user_name_suggestions",
        "user_leader_import",
        "user_leaders_status",
        "user_leader_emails",
        # Users draws the ParishSoft Ministry leaders without a user; a
        # user's timeline shows the Families the user belongs to.
        "users",
        "user_timeline",
        # The Families on the form now, by name, with format=json.
        "presence_count",
        # System health's Accept-this-change-once preview, drawn in place,
        # lists example Families by name and DUID.
        "system_health",
        # Log lines may carry recipients' addresses.
        "logs",
        "logs_export",
    }
)
NOT_PERSONAL = frozenset(
    {
        "index",
        # Integrations and background work.
        "integrations",
        "integration_settings",
        "integration_status",
        "refresh_schedule_check",
        "dismiss_credential_result",
        "background",
        "background_task_page",
        "background_task_status",
        "retry_family_preparation",
        "retry_report_email",
        "retry_campaign_boundary",
        "retry_export_cleanup",
        "background_tasks",
        "background_counts",
        "background_task",
        # Parish settings, logos and hosted files.
        "parish_root",
        "parish_settings",
        "branding_settings",
        "branding_asset",
        "hosted_files",
        "hosted_file_upload",
        "hosted_file_delete",
        "hosted_file_rename",
        "past_campaigns",
        "past_campaign_removal",
        "past_campaign_archive",
        # ParishSoft loads and configuration requests: counts and states.
        "source_refresh",
        # Whether ParishSoft's new data is refused, and a time (#4463).
        "refused_refresh_status",
        "campaign_load_status",
        "configuration_request",
        "configuration_request_cancel",
        # Mail controls, counts and report email settings.
        "mail_root",
        "delivery_control",
        "mail_queue_status",
        "report_emails",
        "report_email_changes",
        "report_email_send_now",
        "report_email_preview_image",
        "report_email_test",
        "report_email_new",
        "report_email_schedule_preview",
        "report_email_edit",
        "report_email_send_image",
        "family_portal",
        # Campaign settings, content, images and schedules.
        "campaign_root",
        "campaign_settings",
        "campaign_end_date_check",
        "campaign_work_status",
        "campaign_create",
        "campaign_create_families",
        # Last year's starting file (#527): a campaign's settings and the names of
        # its texts, and nobody's answers.
        "campaign_setup_upload",
        "campaign_setup_check",
        "campaign_setup_discard",
        "campaign_setup_logo",
        "campaign_step_continue",
        "content_catalog",
        "content_delete",
        "content_page_add",
        "content_page_order",
        "content_history",
        "content_history_revision",
        "content_edit",
        "content_revision",
        "content_images",
        "content_link_targets",
        "content_plain_text",
        "artwork_settings",
        "artwork_upload",
        "schedule_settings",
        "schedule_new",
        "schedule_delete",
        "schedule_email_test",
        "schedule_suggested",
        "schedule_repeat_dates",
        "schedule_calendar",
        "schedule_edit",
        "share_settings",
        "go_live",
        "go_live_prepare",
        "go_live_confirm",
        "production_progress",
        # Finish the campaign (#527): counts, links and the name of the
        # portal user who downloaded the archive.
        "finish_campaign",
        # Its download of next year's starting file: the campaign's settings
        # and texts, as the pages above show them, and nobody's answers.
        "campaign_setup_file",
        # Dashboards and comparisons: totals only; export requests.
        "reports",
        "response_dashboard",
        "response_dashboard_status",
        "report_export_create",
        "campaign_comparison",
        "campaign_comparison_export",
        "report_export",
        "report_export_cancel",
        "report_export_retry",
        "daily_digest_chart",
        # The portal's own users (administrators' addresses are not
        # personal data under AUTO-R-013) and system pages; System
        # health's polled status leaves out the in-place preview.
        "user_new",
        "user_delete",
        "user_edit",
        "security_event_acknowledge",
        "critical_events_acknowledge",
        "automation_access",
        "system",
        "system_health_status",
        "updates",
        "updates_status",
        "maintenance",
        # The help centre and its topics (#2614): the same text for every
        # reader of a role.
        "help",
        "help_topic",
    }
)
PERSONAL_DATA = {
    **dict.fromkeys(NOT_PERSONAL, False),
    **dict.fromkeys(PERSONAL, True),
}

# Forms whose submission needs --yes (AUTO-R-010; the spec's
# "Command-line confirmation"), by page and form id, for those whose markup
# does not mark them yet. A review dialog's Apply form ({% reviewapply %})
# and the chosen-Family test's Send carry the mark (``data-pk-confirm``)
# themselves, as does a page's own form with a box to tick; a destructive
# confirmation dialog marks the form it confirms
# (components/confirm-dialog.html, ``confirm_form_attribute``), and a
# table row's own Delete form is marked by table_actions. The seam still
# refuses any privileged action without --yes (``sign_in_instant``).
CONFIRM = {
    ("delivery_control", "confirm"): "privileged",
    # Accept this change once's confirmation, answered in place: privileged
    # (fresh-gated), with the page's tick box.
    ("system_health", "accept_confirm"): "privileged",
    # A restore's decisions, during its review and after (#3754).
    ("maintenance", "group-confirm"): "privileged",
    ("maintenance", "release-confirm"): "privileged",
    ("held_emails", "group-confirm"): "privileged",
}

MARKUP = Markup(
    form_id_field="action",
    # The shared shell's sidebar menu (admin-shell.html, #2662): its groups
    # are headed lists, not <details>.
    menu_class="nav",
    menu_group_class="nav-group",
    # The shell's page foot, inside main, holds the site footer's links to
    # the public information pages: the site's, not the page's.
    chrome_class="page-foot",
    unavailable_class="disabled-control",
    prerequisite_attributes=frozenset({"data-missing-hint"}),
    show_when_attribute="data-show-when",
    # Server-side work running (#2830): a status region draws
    # data-live-running only while a task, export, change, key change, send
    # or go-live step moves by itself, never while it waits for the
    # Administrator or a page merely re-reads itself on a timer, so a
    # --watch ends as soon as nothing runs.
    live_attributes=frozenset({"data-live-running"}),
    # The spec's "Markers": the existing notice classes give the levels
    # (besides role="alert" and role="status", which the extractor reads
    # anyway), and base.html draws components/errors.html's summary with
    # data-error-summary. A plain "notice" is the portal's default kind, a
    # warning (UI conventions, Notices); it comes last, so a level class
    # beside it wins.
    notice_classes={
        "notice-error": "error",
        # The family's notices (the shell's page-wide notices, #2663, and the
        # converted pages) name their level in the family's words.
        "notice-danger": "error",
        "notice-success": "success",
        "notice-warning": "warning",
        "notice-info": "info",
        "notice": "warning",
    },
    error_summary_attribute="data-error-summary",
    # A filter form's Clear filters (components/filter-actions.html) sends
    # only the kept fields, as ui-v1.js's clearedFields does: hidden fields
    # not marked data-filter and controls marked data-view (#2779).
    confirm_form_attribute="data-confirm-form",
    clear_attribute="data-clear-filters",
    filter_attribute="data-filter",
    view_attribute="data-view",
    # An Apply answered in place with 200 after its change committed (Update
    # ParishSoft's run queued, System health's actions, Sent mail's bulk
    # actions, Email Ministry leaders) marks a line of its answer, so its
    # outcome is saved rather than the convention's none (AUTO-R-018). A
    # review worklist's notice line also marks a decision that was not
    # recorded refused, with its closed reason (#3836).
    outcome_attribute="data-pk-outcome",
    outcome_reason_attribute="data-pk-outcome-reason",
)


def _role(capability):
    """The least role holding ``capability`` (#952's ladder).

    A capability of the Family pledges designation (#3018) needs Staff with
    that designation.
    """
    from .accounts.policy import (
        LEADER_CAPABILITIES,
        PLEDGE_CAPABILITIES,
        STAFF_CAPABILITIES,
    )

    if capability in LEADER_CAPABILITIES:
        return "Ministry leader"
    if capability in STAFF_CAPABILITIES:
        return "Staff"
    if capability in PLEDGE_CAPABILITIES:
        return "Staff with Family pledges"
    return "Administrator"


def _kind(name, pattern, pages, polled):
    """A route's kind: a registered page, a polled status read, a file or an action.

    A page download (``web.exports.page_download``: an export its page's
    form posts, which the view answers with the file itself, such as the
    System logs export) is a ``file`` route too, read with that form's
    ``post --out``.
    """
    if name in pages:
        return "page"
    if name in polled or name.endswith("_status") or name.endswith("_counts"):
        return "status"
    if "download" in name or getattr(pattern.callback, "page_download", None):
        return "file"
    return "action"


class _NoLimiter:
    """The sign-in limiter, which the command process does not assemble.

    Any use raises ``LimiterUnavailable``, so an Admin action that consults
    the limiter (user name suggestions; Open form's hand-off is excluded
    anyway, as ``REVEALS_SECRETS`` says) answers with its own
    limiter-outage 503, ``unavailable`` (exit 3), never an unlimited use
    and never a crash.
    """

    def __getattr__(self, name):
        """Refuse every use of the limiter.

        Python's own protocol lookups (``__deepcopy__``, ``hasattr`` of a
        dunder) still get ``AttributeError``, so only a real use is refused.
        """
        from .accounts.limiting import LimiterUnavailable

        if name.startswith("__"):
            raise AttributeError(name)
        raise LimiterUnavailable("No sign-in limiter in the command process.")


class StewardshipAdapter(SessionAdapter):
    """The Admin portal's side of ``pk-admin pages|get|post|help``."""

    namespace = "admin"
    program = "pk-stewardship admin"
    home = "index"
    markup = MARKUP
    request_key_field = "request_key"
    checks_parameters = True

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

    # ---------------------------------------------------------------- help

    @staticmethod
    def _help():
        """The help centre's topics by name, as an Administrator reads them.

        Only an Administrator approves an automation session, and ``help``
        reads no database, so the reader is the role's stand-in.
        """
        from .help import access
        from .help.topics import load_topics

        reader = access.reader("administrator")
        seen = access.visible(reader, load_topics().values())
        return reader, {topic.slug: topic for topic in seen}

    def help_topics(self):
        """The help centre's topics: each one's name and title."""
        return {name: topic.title for name, topic in self._help()[1].items()}

    def help_text(self, topic):
        """One topic as plain text: its title, its summary and its body."""
        from parishkit.automation.render import page_text

        from .help.rendering import topic_html

        reader, topics = self._help()
        found = topics.get(topic)
        if found is None:
            raise errors.UsageError(
                "Unknown help topic.",
                detail="There is no help topic of that name; help lists them.",
            )
        # The panel's form has no icon to look up. A line break in a topic's
        # file is only a space, so each block becomes one line of text.
        body = " ".join(topic_html(topic, reader, panel=True).split())
        return "\n".join([found.title, found.summary, page_text(body)])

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
                    # An outage once a view may have committed is recorded
                    # as the unknown outcome its document says (#3754).
                    sent = state.get("sent", False)
                    admin_cli.record_failure(
                        self._spec(args.verb, getattr(args, "page", None)),
                        error,
                        changed=sent,
                        committed=sent
                        and self.exit_of(self.classify(error, sent=True))
                        == errors.UNAVAILABLE
                        and self.may_have_changed(state.get("posted")),
                    )
                    raise
                finally:
                    try:
                        self._keep_view_state(preamble, caller)
                    finally:
                        close_command_session(caller.portal_session)

    @staticmethod
    def _keep_view_state(preamble, caller):
        """Keep the command session's view state for the session's next run.

        The admin-automation spec's "Django session reuse"
        (``automation_view_state.keep``). A failure to keep it only costs
        the next invocation that state, whose page then refuses its step as
        changed, as a browser's would after its session ended, so it is
        logged and never replaces the command's own outcome.
        """
        import logging

        from .accounts import automation_view_state

        try:
            automation_view_state.keep(
                preamble.secret, caller.session, caller.automation_session
            )
        except Exception as error:  # noqa: BLE001 -- see the docstring.
            # The class only: a database message may quote the data.
            logging.getLogger(__name__).warning(
                "Automation view state was not kept (%s).", type(error).__name__
            )

    @staticmethod
    def _spec(verb, page):
        """What the failure and refusal entries record of one invocation.

        The verb is the entry's ``command`` and the page its own ``page``
        (#2892): the catalog's word shape admits no ``_``, and an entry
        must never hold a name the caller typed, so a page that is not a
        registered Admin page name (``audit.schemas.registered_page``) is
        left out and the entry names the verb alone. It never raises, since
        its callers record a failure that must keep its own outcome.
        """
        from .audit.schemas import registered_page

        return SimpleNamespace(name=verb, page=registered_page(page))

    @staticmethod
    def _install_web_runtime(runtime):
        """Give the in-process views the web's request runtimes.

        The views read the authority runtime (``authentication.runtime()``),
        the Family keys (``family_authentication.runtime()``: the Family
        directory and a Family's timeline decrypt codes with them, a
        delivery retry seals with them) and the public origin, which
        ``profile_settings`` already records for the real command (#3766);
        ``runtime_web.install_request_runtimes`` installs the first two
        here as there. The Family keyrings are the
        running web's, checked against its published receipts
        (``admin_cli.load_keyrings``: exit 2 when they differ). No sign-in
        limiter is assembled: the few Admin actions that consult one (user
        name suggestions; Open form's hand-off is excluded, as
        ``REVEALS_SECRETS`` says) answer as in a limiter outage
        (``_NoLimiter``).
        """
        from django.conf import settings

        from .runtime_web import FAMILY_RINGS, install_request_runtimes

        install_request_runtimes(
            runtime.store,
            _NoLimiter(),
            runtime.setup_complete,
            runtime.keyrings(FAMILY_RINGS),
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
        # The web loads each request's session afresh, unmodified; this
        # store lives across the invocation's requests, so each starts
        # unmodified too, and the session middleware saves only a change
        # this request made. Otherwise every answer saved the session again,
        # inside a streamed report's read-only transaction too, which
        # refused it (#2779).
        caller.session.modified = False
        request.session = caller.session
        setattr(request, REQUEST_CALLER, caller)
        request.automation_correlation = UUID(invocation.correlation_id)
        request.portal_session = caller.portal_session
        request.principal = caller.principal
        invocation.state["requests"].append(request)
        if request.method == "POST":
            invocation.state["sent"] = True
            invocation.state["posted"] = request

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

    def nothing_changed(self, answer):
        """The views' own mark on such a 503 (``web.refusals.nothing_changed``)."""
        from .web.refusals import NOTHING_CHANGED

        return getattr(answer, NOTHING_CHANGED, False) is True

    def only_reads(self, posted):
        """The view's own mark (``web.refusals.only_reads``), by this form."""
        from .web.refusals import posts_only_read

        # Django's handler sets the route it resolved before any middleware.
        match = posted.resolver_match
        return match is not None and posts_only_read(match.func, posted.POST)

    def refusal_code(self, reason):
        """An out-of-date page is ``stale_version``, drawn in place or not (#3754).

        A page that draws the refusal in place gives its own reason,
        ``stale_page``, or ``expired_preview`` (Pause and resume mail, #4296);
        any other's error page gives only its 409, which
        ``STATUS_REASONS`` already reads so. An action that met another change
        being applied (``site_busy``, #4099) is ``not_available``: reading the
        page again would not help, only a few seconds do. So is a resume that
        waits for something else to be done first, or a release of held messages
        that does (``resume_refused``, #4111, #4122), a retry of a failed email
        that waits for a change (``change_waiting``, #4122), and a report email
        sent again whose recipient one takes away (``recipient_leaving``, #4137),
        and any other email that can't be sent again now
        (``send_again_unavailable``, #4296),
        and a sample test in Testing, which has another test (``sample_in_testing``,
        #4168), or any test email or locked change while go-live runs
        (``go_live_running``, #4186, #4302).
        """
        codes = {
            "stale_page": "stale_version",
            "expired_preview": "stale_version",
            "site_busy": "not_available",
            "resume_refused": "not_available",
            "change_waiting": "not_available",
            "recipient_leaving": "not_available",
            "send_again_unavailable": "not_available",
            "sample_in_testing": "not_available",
            "go_live_running": "not_available",
        }
        return codes.get(reason) or super().refusal_code(reason)

    def read_refusal(self, response):
        """A page that is unavailable, not out of date, is ``not_available``.

        Its 409 alone would be ``stale_version``, "read it again", though
        nothing changed (#3762). The typed error the page keeps tells them
        apart (a page its menu greys out, Create the campaign), or the
        view's mark on a page it draws itself (``web.refusals.not_stale``).
        """
        from .web.refusals import NOT_STALE

        typed = getattr(response, "stewardship_errors", ())
        if getattr(response, NOT_STALE, False) or any(
            item.code == "not_available" for item in typed
        ):
            return "not_available"
        return super().read_refusal(response)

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
        """Record a refusal the command made itself, as the session commands do.

        Exit 1 and 2 only (``record_command_refusal`` ignores the rest); the
        actor is the session's Administrator. It never raises. ``command``
        is the shared code's "verb page" text, recorded as the verb and its
        registered page (``_spec``).
        """
        from . import admin_cli

        verb, _, page = command.partition(" ")
        caller = invocation.state["caller"]
        context = {"actor_id": caller.principal.identity}
        if code not in admin_cli.EXIT_CODES:
            # A shared code (excluded, personal_data) logs as its exit's
            # Stewardship code.
            code = {2: "usage", 1: "denied"}.get(self.exit_of(code), code)
        admin_cli.record_command_refusal(
            self._spec(verb, page or None),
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

    def secret_fields(self):
        """The fields only ``--secret`` fills: tag and limit (AUTO-R-011).

        The admin-automation spec's "Secret replacement": the integration
        key on Integration settings (a password input for most targets, but
        a textarea for Google Workspace's service-account JSON, so it is
        declared here rather than read from its type), and the Backup
        encryption key change's public key and proof code. The host
        wrapper's ``secret_field_row`` names the same tags and limits (a test
        keeps them equal).
        """
        from .accounts import backup_key, key_files

        return {
            ("integration_settings", "candidate"): (
                "pk-admin-secret/1",
                key_files.MAX_FILE_BYTES,
            ),
            ("integration_settings", "public_key"): (
                "pk-admin-public-key/1",
                backup_key.MAX_KEY_TEXT,
            ),
            ("integration_settings", "code"): (
                "pk-admin-proof/1",
                backup_key.MAX_FIELD,
            ),
        }

    def passive_headers(self, invocation):
        """The page's own automatic re-read marker (``X-ParishKit-Read``)."""
        from .accounts.sessions import PASSIVE_READ_HEADER

        return {PASSIVE_READ_HEADER: "passive"}

    def watch_wait(self, invocation, seconds):
        """Between two reads: release the database, keep the command session.

        The connection is closed so a long watch holds none while it waits;
        the command session gets a heartbeat at most once a minute, so its
        idle limit holds, and only while it is still live; then the
        automation session is re-checked, so a session that ended, expired
        or lost its Administrator stops the watch (exit 5).
        """
        import time

        from django.db import connection

        from . import admin_cli
        from .accounts.automation_sessions import heartbeat
        from .accounts.automation_tokens import SessionUnusable
        from .accounts.sessions import authenticated_admin

        connection.close()
        time.sleep(seconds)
        caller = invocation.state["caller"]
        now = time.monotonic()
        if (
            now - invocation.state.setdefault("beat", now)
            >= admin_cli.HEARTBEAT_SECONDS
        ):
            heartbeat(caller.portal_session)
            invocation.state["beat"] = now
        store = invocation.state["runtime"].store
        if authenticated_admin(caller, store=store, read_only=True) is None:
            raise SessionUnusable("session_ended")

    def watch_timed_out(self, invocation, page, args, limit, elapsed):
        """The ``task_timed_out`` WARNING, naming the page and its record (#807)."""
        import logging

        from .observability import Event, correlation, emit

        subject = None
        for value in args.values():
            try:
                subject = UUID(str(value))
                break
            except ValueError:
                continue
        with correlation(UUID(invocation.correlation_id)):
            emit(
                Event.TASK_TIMED_OUT,
                level=logging.WARNING,
                timeout="automation_watch",
                limit_seconds=int(limit),
                elapsed_seconds=int(elapsed),
                watched_page=page,
                subject_id=subject,
            )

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
