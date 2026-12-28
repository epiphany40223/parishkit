"""The Users page's ParishSoft Ministry leaders table and its import (#952 slice 6).

The table is the Users page's Leaders to add tab (#3146; ``user_views.users``
draws it with ``leaders_context``); Import selected and Import all post the
ticked addresses here, to ``user_leader_import``
(``/admin/users/leaders/import/``), which answers with the **Import
Ministry leaders** review, a fragment the Users page shows in the shared
review dialog (UX conventions, "Review dialog", #750). The dialog's Apply
posts the signed review to Users, which
records it as one configuration change like any other user change
(``user_views._audit_change`` adds the import's audit rows).

Every route is Administrator-only (``Capability.MANAGE_USERS``) and checks
that again after building its answer. The leaders are read through the
``stewardship_leaders_without_user_v1`` definer (``leader_import``), so a
posted address only chooses among the rows the server reads now; the Name,
the Member DUID and the role are never taken from the form.

When the leaders cannot be read, the section's notice polls the passive
status ``user_leaders_status`` (#1863, ``web.part_status``), which never
reads a leader, is never audited and never extends the sign-in; once it is
ready, the Users page re-reads its own address once, passively, and that
view is audited marked automatic.

The import is the first step of a two-step review (#2419, admin-portal
spec "Import, then email"; UX conventions, "Review dialog"): once it is
applied, the same dialog goes on to the Email Ministry leaders review of
the leaders that applied change added. The import's answer names that step
(``email_step``): ``user_leader_emails`` and this import's request key,
which the browser posts there with ``follow_on=import``; the email view
reads the applied change itself. Nothing is sent unless that step is
applied. While no email could be sent now, the review says so instead.
"""

from uuid import uuid4

from django.db import DatabaseError
from django.http import HttpResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.text import get_text_list
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST, require_safe

from parishkit.stewardship.campaigns.work_locks import read_transaction
from parishkit.stewardship.observability import debug_swallowed
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.part_status import (
    Part,
    current_generation,
    is_ready,
    parse_status,
    part_status,
)
from parishkit.stewardship.web.refusals import UserFacingError, unexpected_fields
from parishkit.stewardship.web.tables import paginate

from .admin_editing import (
    editable_configuration,
    error_response,
    principal,
    sign_preview,
)
from .authentication import runtime
from .leader_email_views import step_blocked
from .leader_import import (
    LEADER_SORTING,
    SKIP_REASONS,
    LeadersRefused,
    plan_import,
    read_leaders,
    table_rows,
)
from .ministries_without_leader import asks_about_ministries, roles_nobody_holds
from .policy import Capability
from .request_patch import build_candidate
from .runtime_models import SystemConfiguration
from .sessions import passive_read
from .user_changes import ENTRY_LIMIT, UserRefused, clean_email

# The leaders table's query-string prefix, beside the users table's
# ``users_`` (the shared Admin tables keep each table's own place).
PREFIX = "leaders_"
# At most this many addresses in one Import selected post: more than any
# page of the table can show (250 rows, or All of a parish's leaders).
CHOSEN_LIMIT = 2000
SCOPES = {"selected", "all"}
# The leaders section's notice when they could not be read (#1863): tried
# again a minute on, then only once newer ParishSoft data is in use.
LEADERS = Part(
    name="leaders",
    route="user_leaders_status",
    region="leaders-table",
    notice=_(
        "The ParishSoft Ministry leaders could not be read just now, so none can "
        "be imported. The page's other tabs are not affected. The leaders appear "
        "here by themselves once they can be read."
    ),
    notice_id="leaders-unavailable",
    notice_class="notice notice-error",
    interval=60000,
)


def leaders_context(request, paging, carry):
    """The leaders table's part of the Users page context.

    Reads the leaders through the definer (which records its own audit
    event), then pages and sorts them. Call it outside any read-only
    snapshot: the definer writes. A refused session raises
    ``LeadersRefused`` (a ``PermissionError``), so the page fails closed.
    Any other database failure (the definer runs in its own savepoint, so
    the connection stays usable) only sets ``leaders_unavailable``: the
    leaders' tab then says it could not read the list, and the page's other
    tabs stay usable (#952 review). It never shows a partial
    list. ``carry`` keeps the chosen tab in this table's links.
    An unknown sort is refused before anything is read. With no leader to
    list, ``leaders_unheld`` names the campaign's leader roles when nobody in
    ParishSoft holds one (``roles_nobody_holds``, #3891), so the tab never says
    that every leader is a user while there is no leader. ``leaders_no_campaign``
    says that no current campaign asks about Ministries, so nobody can lead one
    yet (#4054).

    The section then brings the leaders in by itself (#1863): after the
    reader's own view its status is ready a minute on (``retry``); after
    the page's automatic re-read it waits for a ParishSoft data generation
    other than the one in use now, so a failure that lasts is not re-read
    once a minute.
    """
    LEADER_SORTING.parse(paging, PREFIX)
    try:
        leaders = read_leaders(request.session.session_key)
        unheld, no_campaign = None, False
        if not leaders.rows and not leaders.unreachable:
            runtime_row = SystemConfiguration.objects.select_related(
                "current_campaign__active_configuration"
            ).first()
            campaign = runtime_row and runtime_row.current_campaign
            no_campaign = not asks_about_ministries(
                campaign and campaign.active_configuration.values
            )
            unheld = roles_nobody_holds(campaign)
    except LeadersRefused:
        raise
    except DatabaseError:
        debug_swallowed("leaders without a user unavailable")
        try:
            shown = current_generation()
        except DatabaseError:
            # The database may be down: the first check that works is ready.
            debug_swallowed("leaders status generation unavailable")
            shown = 0
        return {
            "leaders": None,
            "leaders_unavailable": True,
            # A view the reader asked for (opening the page, or an in-place
            # sort or page change) retries a minute on; only the page's
            # automatic re-read waits for newer data.
            "leaders_status": part_status(
                LEADERS, shown=shown, retry=not passive_read(request)
            ),
        }
    table = paginate(
        table_rows(leaders),
        paging,
        prefix=PREFIX,
        carry=carry,
        sorting=LEADER_SORTING,
    )
    return {
        "leaders": table,
        "leaders_unreachable": leaders.unreachable,
        "leaders_unheld": get_text_list(unheld, _("or")) if unheld else None,
        "leaders_no_campaign": no_campaign,
        "import_url": reverse("admin:user_leader_import"),
    }


def _choice(parameters):
    """The import's scope and chosen addresses, or refuse the form.

    ``scope`` is ``all`` or ``selected``; ticked rows post ``email`` (their
    addresses), which ``all`` ignores, since the table's form posts them
    with either button. ``selected`` needs at least one.
    """
    allowed = {"csrfmiddlewaretoken", "scope", "email"}
    if set(parameters) - allowed or any(
        len(values) != 1 for name, values in parameters.lists() if name != "email"
    ):
        raise unexpected_fields(parameters, allowed=allowed, multiple={"email"})
    scope = parameters.get("scope")
    emails = parameters.getlist("email")
    if scope not in SCOPES or len(emails) > CHOSEN_LIMIT:
        # No sources: the fields were allowed; a value is malformed.
        raise unexpected_fields()
    if scope == "all":
        return None
    try:
        chosen = [clean_email(email) for email in emails]
    except UserRefused:
        # No sources: the fields were allowed; a value is malformed.
        raise unexpected_fields() from None
    if not chosen:
        raise UserFacingError(
            _("No leader was chosen."),
            fix=_("Tick the leaders to import, or choose Import all."),
        )
    return chosen


def email_step(token, key):
    """The import review's email step (#2419): ``(next, blocked)``.

    ``next`` is the second step of the two-step review, the address its
    review posts to and this import's request ``key`` (the marker and key
    are its only fields), or None; ``blocked`` is the sentence the review
    says instead when the server can already tell no email could be sent
    now (paused mail, no current campaign with Ministries, an archived
    campaign), or None. Neither with nothing to apply.
    """
    if not token:
        return None, None
    blocked = step_blocked()
    if blocked is not None:
        return None, blocked
    return {"url": reverse("admin:user_leader_emails"), "key": key}, None


def _recheck(request, service, actor):
    """Refuse an answer whose reader lost access while it was built."""
    current = principal(
        request, service, read_only=True, capability=Capability.MANAGE_USERS
    )
    if current.identity != actor.identity:
        raise PermissionError("Users reader changed.")


@require_POST
def user_leader_import(request):
    """Review importing the chosen ParishSoft Ministry leaders as users.

    Reads the leaders now, plans the import against the applied users in
    one read-only snapshot (``plan_import``), validates the whole resulting
    configuration and signs the review for one Apply on Users. Anyone who
    became a user meanwhile, or is no longer listed, is skipped and named
    on the review. With nobody left to import the review says so and offers
    no Apply. Import selected with nobody skipped or left over is a
    confirmation instead (#1356). The answer is a fragment for the review
    dialog, not a page; it names the email step that follows once the
    import is applied, or why none can (``email_step``, #2419).
    Nothing is recorded here but the definer's own audit event.
    """
    from .user_views import ERRORS, SALT, _users

    try:
        service = runtime()
        actor = principal(request, service, capability=Capability.MANAGE_USERS)
        filters(request.GET, allowed=set())
        if request.FILES:
            raise unexpected_fields(request.FILES, allowed=())
        chosen = _choice(request.POST)
        leaders = read_leaders(request.session.session_key)
        with read_transaction():
            configuration, records = _users(service)
            try:
                plan = plan_import(records, leaders, chosen)
            except UserRefused as refused:
                raise UserFacingError(
                    refused.message, fix=_("Return to Users and start again.")
                ) from None
            request._stewardship_display_configuration = configuration
            token = None
            # The request key Users' Apply records the change under, which
            # the email step names to find the applied change (#2419).
            key = uuid4()
            if plan.patch:
                base = service.store.active()
                if (
                    base is None
                    or base.digest != configuration.active_configuration.digest
                ):
                    raise StaleRecordError("The applied configuration changed.")
                # The whole resulting configuration is validated now, so an
                # import the installer would refuse is refused here.
                build_candidate(base, plan.patch, candidate_id=uuid4())
                token = sign_preview(
                    actor=actor,
                    configuration=configuration,
                    patch=plan.patch,
                    salt=SALT,
                    key=key,
                    extra={"leader_import": True},
                )
        next_step, blocked = email_step(token, key)
        response = render(
            request,
            "stewardship/user-leader-import.html",
            {
                "added": plan.added,
                "skipped": [
                    item | {"reason_label": SKIP_REASONS[item["reason"]]}
                    for item in plan.skipped
                ],
                "remaining": plan.remaining,
                "limit": ENTRY_LIMIT,
                "preview": token,
                "next_step": next_step,
                "step_blocked": blocked,
                # Import selected that imports every ticked row, and nothing
                # else, would only repeat the rows the reader just ticked: a
                # confirmation (UX conventions, "A confirmation when Review
                # would only repeat the page", #1356). Import all (rows on
                # other pages), a skipped row or the per-change limit is
                # news, so it keeps the full review.
                "confirmation": chosen is not None
                and bool(token)
                and not plan.skipped
                and not plan.remaining,
            },
        )
        _recheck(request, service, actor)
        response["Cache-Control"] = "no-store"
        return response
    except ERRORS as error:
        return error_response(error)


@require_safe
def user_leaders_status(request):
    """The leaders section's passive status, polled while they are unreadable.

    Never reads a leader (the leaders definer audits every read): it says
    only whether the page should re-read itself now, as ``web.part_status``
    decides from ``shown`` and ``retry``. Administrators only, like the
    section; never audited and never extends the sign-in (#1863).
    """
    from .user_views import ERRORS

    try:
        service = runtime()
        principal(request, service, passive=True, capability=Capability.MANAGE_USERS)
        # The Users page refuses while no ordinary edit is possible (restore
        # review, before setup); so does its status, so ready never leads
        # the page's re-read to that refusal.
        editable_configuration(service)
        try:
            shown, retry = parse_status(request.GET, retry=True)
        except ValueError:
            raise unexpected_fields(request.GET, allowed={"shown", "retry"}) from None
        ready = is_ready(shown, retry)
    except ERRORS as error:
        return error_response(error)
    html = render_to_string(
        "stewardship/components/part-status.html",
        {"part_status": part_status(LEADERS, shown=shown, retry=retry, ready=ready)},
    )
    return HttpResponse(html, headers={"Cache-Control": "no-store"})
