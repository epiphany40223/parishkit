"""The Users page's Email Ministry leaders section and its review (#1592).

The section is the Users page's Email leaders tab (#3146;
``user_views.users`` draws it with ``emails_context``): one table of the
Ministry leader users with their Last emailed outcome, whose Email selected
posts the ticked addresses here, to ``user_leader_emails``
(``/admin/users/leader-emails/``). It answers with the **Email Ministry
leaders** review, a fragment the page shows in the shared review dialog
(UX conventions, "Review dialog"). The dialog's Apply posts the signed
review back here (``action=confirm``), which records one request; the
background engine prepares and sends the emails (``jobs.leader_email_owner``).
Nothing is ever sent from a page load, a review or any other action.

Every route is Administrator-only (``Capability.MANAGE_USERS``) and checks
that again after building its answer. Each leader's Ministries and counts
are read through the ``stewardship_leader_emails_v1`` definer
(``leader_emails.read_facts``), so a posted address only chooses among the
Ministry leader users read now; the request's guard reads them again itself.

``pk-admin post`` of the Users page's Email selected and its review's
Apply runs these same views (#2780; the ``users email-leaders`` command
that shared ``review_facts``, ``review_plan``, ``review_token`` and
``apply_review`` with them is retired).

The review is also the second step of Users' import of Ministry leaders
(#2419, admin-portal spec "Import, then email"; UX conventions, "Review
dialog", a two-step review). That step posts ``follow_on=import`` and the
import's own request key (``import``) instead of addresses: the leaders are
the Ministry leader users that applied change added (``imported_addresses``),
never the import review's plan. The marker changes only the wording (the
step's title, first line, Not now, done line and refusals, which start "The
leaders were imported."); every check and the request's guard are the same.

Every review also shows one sample email (``sample_email``), compiled by the
send's own ``render_leader_email`` so it cannot drift, with its links shown
as text.
"""

import re
from uuid import UUID, uuid4

from django.core import signing
from django.db import IntegrityError
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.audit.schemas import Action
from parishkit.stewardship.campaigns.work_locks import read_transaction
from parishkit.stewardship.jobs.leader_email_content import (
    LeaderEmailFacts,
    opens_on,
    render_leader_email,
)
from parishkit.stewardship.jobs.leader_email_models import LeaderEmailRequest
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.refusals import (
    UserFacingError,
    UserFacingStale,
    load_preview,
    unexpected_fields,
)
from parishkit.stewardship.web.tables import paginate

from .admin_editing import error_response, principal
from .authentication import runtime
from .campaign_mail import recipient_digest
from .configuration_models import Parish
from .configuration_requests import request_status
from .leader_emails import (
    EMAIL_SORTING,
    SKIP_REASONS,
    LeaderEmailsChanged,
    campaign_opening,
    counted_requests,
    leader_rows,
    plan_emails,
    read_facts,
    request_emails,
)
from .policy import Capability
from .request_models import ConfigurationChangeRequest
from .runtime_models import SystemConfiguration
from .user_changes import UserRefused, clean_email

# The Email Ministry leaders table's query-string prefix, beside the users
# table's ``users_`` and the leaders table's ``leaders_``.
PREFIX = "emails_"
# A review lasts fifteen minutes (web.refusals.PREVIEW_MAX_AGE), as every
# review does.
SALT = "stewardship-leader-emails-v1"
# At most this many addresses in one Email selected post: more than any page
# of the table can show.
CHOSEN_LIMIT = 2000
CHANGED = _(
    "Something changed since this review: the mode, the campaign, a user, or "
    "a leader's Ministries or open requests. Nothing was sent."
)
CHANGED_FIX = _("Close this, then choose the leaders and review again.")
NO_CAMPAIGN = _(
    "There is no current campaign with Ministries, so there is nothing to tell "
    "Ministry leaders yet."
)
ARCHIVED = _(
    "The campaign is archived, so its Ministry leaders no longer follow up its "
    "requests and no email can be sent."
)
PAUSED = _(
    "Mail is paused, so no Ministry leader email can be queued now. Nothing was sent."
)
PAUSED_FIX = _(
    "Resume mail on Pause and resume mail first, then choose the leaders and "
    "review again."
)
# A replayed Apply (a double click) that lands after a pause: the first
# Apply's emails are queued already.
PAUSED_QUEUED = _(
    "Mail is paused. The emails this review queued at its first Apply are "
    "held and will be sent after mail is resumed. Nothing new was queued."
)
PAUSED_QUEUED_FIX = _("Resume mail on Pause and resume mail to send them.")

# The import's second step (#2419): the marker it posts, and what the import
# review says instead of offering the step when no email could be sent now.
FOLLOW_ON = "import"
STEP_NO_CAMPAIGN = _(
    "There is no current campaign with Ministries, so no email follows."
)
STEP_ARCHIVED = _("The campaign is archived, so no email follows.")
STEP_PAUSED = _(
    "Mail is paused, so email them from the Email leaders tab once it resumes."
)
# A refusal of the second step starts with the import that was made, and
# never asks to pick the leaders again (admin-portal spec, "Import, then
# email", refusals): Not now, then Email them now, offers the step again.
IMPORTED = _("The leaders were imported.")
AGAIN_FIX = _("Choose Not now, then Email them now to review the email again.")
PAUSED_AGAIN_FIX = _(
    "Choose Not now; once mail is resumed on Pause and "
    "resume mail, choose Email them now."
)
NOT_IMPORTED = _(
    "That import is not applied, or added no Ministry leader user, so there "
    "is nobody to email from it. Nothing was sent."
)
NOT_IMPORTED_FIX = _("Email them from the Email leaders tab instead.")
# The sample email's links are shown as text, never followed from the
# dialog, so the sample is compiled for a placeholder address (only the
# hrefs, which are removed, would carry it).
SAMPLE_ORIGIN = "https://stewardship.example"
_HREF = re.compile(r' href="[^"]*"')


def unavailable():
    """Why no email can be sent now, or None while one can.

    The emails need a current campaign with Ministries that is not archived:
    an archived campaign's leaders no longer work it (#527).
    """
    runtime_row = (
        SystemConfiguration.objects.select_related(
            "current_campaign__active_configuration"
        )
        .only(
            "current_campaign__state",
            "current_campaign__active_configuration__values",
        )
        .first()
    )
    campaign = runtime_row and runtime_row.current_campaign
    if campaign is None or "ministry" not in (
        campaign.active_configuration.values.get("modules") or []
    ):
        return NO_CAMPAIGN
    if campaign.state == "archived":
        return ARCHIVED
    return None


def mail_paused():
    """Whether Pause and resume mail holds the current campaign's mail.

    In Production and in Testing alike (#531): a pause holds the current
    mode's mail.
    """
    return SystemConfiguration.objects.filter(
        current_campaign__delivery_paused=True
    ).exists()


def step_blocked():
    """Why an import's email step can't be offered now, in the import's words.

    None while it can. The import review (#2419) says this sentence instead
    of promising the step, and its Apply then imports only: no current
    campaign with Ministries or an archived one (``unavailable``), or paused
    mail, the refusals the email review itself would give now.
    """
    blocked = unavailable()
    if blocked is NO_CAMPAIGN:
        return STEP_NO_CAMPAIGN
    if blocked is ARCHIVED:
        return STEP_ARCHIVED
    return STEP_PAUSED if mail_paused() else None


def refuse_while_paused(key=None):
    """Refuse a review or Apply while the current campaign's mail is paused.

    Pause and resume mail holds every message not yet handed to the
    provider, in Production and in Testing (admin-portal specification,
    "Live delivery pause" and "Pause and resume in Testing", #531), so
    nothing new is queued meanwhile; in Production the request's guard
    refuses it in SQL too, and a prepared email waits for Resume (in
    Testing, the outbox guard refuses to submit it). ``key`` is an Apply's
    request key: when that
    request was recorded before the pause (a replayed Apply), the refusal
    says its emails are queued and held rather than that nothing was sent.
    """
    if mail_paused():
        if key is not None and LeaderEmailRequest.objects.filter(pk=key).exists():
            raise UserFacingError(PAUSED_QUEUED, fix=PAUSED_QUEUED_FIX)
        raise UserFacingError(PAUSED, fix=PAUSED_FIX)


def emails_context(rows, paging, carry):
    """The Email Ministry leaders table's part of the Users page context.

    ``rows`` are the users table's own rows (``user_reads.user_list``), so
    this reads only each address's latest leader email; ``carry`` keeps the
    chosen tab in this table's links. An unknown sort is refused
    before anything is read.
    """
    EMAIL_SORTING.parse(paging, PREFIX)
    blocked = unavailable()
    table = paginate(
        leader_rows(rows),
        paging,
        prefix=PREFIX,
        carry=carry,
        sorting=EMAIL_SORTING,
    )
    return {
        "emails": table,
        "emails_unavailable": blocked,
        "emails_url": reverse("admin:user_leader_emails"),
    }


def _import_key(parameters):
    """The import request key an import's second step posts, or refuse the form.

    The step (#2419) posts exactly ``follow_on=import`` and ``import``, the
    import's own request key, besides the CSRF token, and no address.
    """
    allowed = {"csrfmiddlewaretoken", "follow_on", "import"}
    if (
        set(parameters) - allowed
        or not {"follow_on", "import"} <= set(parameters)
        or any(len(values) != 1 for _name, values in parameters.lists())
        or parameters.get("follow_on") != FOLLOW_ON
    ):
        raise unexpected_fields(parameters, allowed=allowed)
    try:
        return UUID(parameters["import"])
    except ValueError:
        # No sources: the fields were allowed; the key is malformed.
        raise unexpected_fields() from None


def _choice(parameters):
    """``(chosen addresses, import key)``, or refuse the form.

    The table's form posts the ticked rows as ``email`` and nothing else
    (there is no Email all on the page): the key is then None. An
    import's second step posts its marker and key instead (``_import_key``),
    and the addresses are then None until ``imported_addresses`` reads them.
    """
    if "follow_on" in parameters or "import" in parameters:
        return None, _import_key(parameters)
    allowed = {"csrfmiddlewaretoken", "email"}
    if set(parameters) - allowed or any(
        len(values) != 1 for name, values in parameters.lists() if name != "email"
    ):
        raise unexpected_fields(parameters, allowed=allowed, multiple={"email"})
    emails = parameters.getlist("email")
    if len(emails) > CHOSEN_LIMIT:
        # No sources: the fields were allowed; a value is malformed.
        raise unexpected_fields()
    try:
        chosen = [clean_email(email) for email in emails]
    except UserRefused:
        # No sources: the fields were allowed; an address is malformed.
        raise unexpected_fields() from None
    if not chosen:
        raise UserFacingError(
            _("No leader was chosen."),
            fix=_("Tick the leaders to email."),
        )
    return chosen, None


def imported_addresses(actor, key):
    """The Ministry leader users an applied import added, and when it was recorded.

    ``(addresses, recorded_at)``: the second step's leaders (#2419). ``key``
    is the import's request key (its signed review's, which Users' Apply
    recorded the change under). Only this Administrator's own change is
    found, only a leader import (Users' Apply recorded it with its
    ``user_leaders_import_requested`` audit event, from the review signed
    with ``leader_import``; never another change that happened to add
    Ministry leader users), and only once it is applied: the addresses are
    the applied change's own additions with the role Ministry leader ("the
    applied result"), in the change's order, never the import review's
    plan. A change applies only onto the configuration it was reviewed
    against, so a leader another Administrator imported meanwhile refuses
    the import's Apply instead. Anything else is refused (``NOT_IMPORTED``).
    """
    change = (
        ConfigurationChangeRequest.objects.filter(
            actor_id=actor.identity, request_key=key
        )
        .only("id", "patch", "created_at")
        .first()
    )
    if (
        change is None
        or not AuditEvent.objects.filter(
            event_type=Action.USER_LEADERS_IMPORT_REQUESTED.value,
            actor_id=actor.identity,
            subject_id=change.pk,
        ).exists()
        or request_status(request_id=change.pk, actor_id=actor.identity).state
        != "applied"
    ):
        raise UserFacingError(NOT_IMPORTED, fix=NOT_IMPORTED_FIX)
    addresses = [
        operation["values"]["email"]
        for operation in change.patch
        if operation.get("operation") == "add"
        and operation.get("section") == "login_rules"
        and operation.get("values", {}).get("role") == "ministry_leader"
    ]
    if not addresses:
        raise UserFacingError(NOT_IMPORTED, fix=NOT_IMPORTED_FIX)
    return addresses, change.created_at


def emailed_since(addresses, since):
    """Whether any of ``addresses`` has a leader email request since ``since``.

    An import's second step drops the email table's re-send warning only
    while none of its leaders has been emailed since the import (#2419): a
    Send from another tab, or one whose answer was lost and may have been
    recorded, keeps "Each one sends again, so check Last emailed first."
    As Last emailed, it counts only the current mode's requests.
    Requests are few, so their address lists are compared here.
    """
    wanted = {address.lower() for address in addresses}
    return any(
        wanted.intersection(address.lower() for address in recorded)
        for recorded in counted_requests()
        .filter(created_at__gte=since)
        .values_list("addresses", flat=True)
    )


def after_import(error):
    """``error`` said after an applied import (#2419): a refusal of its second step.

    The same refusal type and reason (so its status code and refusal log
    stay), its message starting "The leaders were imported.", and a fix that
    offers the step again (Not now, then Email them now), never asking to
    pick the leaders again. ``error`` without a refusal is returned as is.
    """
    refusal = getattr(error, "refusal", None)
    if refusal is None or not isinstance(error, UserFacingError | UserFacingStale):
        return error
    message = refusal.message
    if message is PAUSED:
        fix = PAUSED_AGAIN_FIX
    elif any(message is known for known in (PAUSED_QUEUED, NO_CAMPAIGN, ARCHIVED)):
        # Held emails wait for Resume; an unavailable campaign stays so.
        fix = refusal.fix
    else:
        fix = AGAIN_FIX
    return type(error)(
        format_lazy("{} {}", IMPORTED, refusal.message),
        fix=fix,
        reason=refusal.reason,
    )


def _recheck(request, service, actor):
    """Refuse an answer whose reader lost access while it was built."""
    current = principal(
        request, service, read_only=True, capability=Capability.MANAGE_USERS
    )
    if current.identity != actor.identity:
        raise PermissionError("Users reader changed.")


def review_facts(session_key):
    """Refuse a review that cannot be sent now, else read the leaders' facts.

    The page's review starts here: no current campaign with Ministries, an archived
    campaign or paused mail is refused (``UserFacingError``) before
    anything is read; otherwise the definer reads every Ministry leader
    user's facts under ``session_key`` (the browser's or the command's own
    Admin session) and records its count-only audit event.
    """
    blocked = unavailable()
    if blocked is not None:
        raise UserFacingError(blocked, fix=_("Nothing was sent."))
    refuse_while_paused()
    return read_facts(session_key)


def review_plan(service, facts, chosen):
    """Plan the emails in one read-only snapshot of the users and the mode.

    Returns ``(plan, configuration, runtime_row)``: ``plan_emails``' answer
    for the ``chosen`` addresses (None for every leader), the users'
    configuration ``user_views._users`` read, and the runtime row with the
    mode, Testing recipient and current campaign the review is signed for.
    """
    from .user_reads import policy_identities, user_list
    from .user_views import _users

    with read_transaction():
        configuration, records = _users(service)
        rows = user_list(records, policy_identities(records))
        runtime_row = SystemConfiguration.objects.only(
            "mode", "testing_recipient", "current_campaign_id"
        ).get()
        plan = plan_emails(
            leader_rows(rows),
            facts,
            chosen,
            campaign_opening(runtime_row.current_campaign),
        )
    return plan, configuration, runtime_row


def review_token(actor, configuration, runtime_row, plan, *, follow_on=False):
    """The signed review one Apply records, or None with nobody to email.

    The page and the command line sign the same intent, bound to the
    Administrator (not the channel), so either may apply the other's.
    ``follow_on`` (an import's second step, #2419) adds a marker that only
    words Apply's refusals (``after_import``); it never changes what Apply
    may record.
    """
    if not plan.emailed:
        return None
    testing = runtime_row.mode == "testing"
    return signing.dumps(
        {
            "actor": str(actor.identity),
            "key": str(uuid4()),
            "configuration": str(configuration.active_configuration.pk),
            "campaign": str(runtime_row.current_campaign_id),
            "mode": runtime_row.mode,
            # The token is signed, not encrypted, so it binds the Testing
            # recipient by digest and never carries the address itself.
            "recipient": _recipient_binding(
                runtime_row.testing_recipient if testing else None
            ),
            "addresses": plan.addresses,
            # What the review showed each leader's email would state;
            # Apply is refused when the guard works out anything else.
            "facts": plan.digest,
        }
        | ({"follow_on": FOLLOW_ON} if follow_on else {}),
        salt=SALT,
    )


def _review(request, service, actor):
    """Answer Email selected, or an import's second step, with the review fragment.

    The second step (#2419) reviews the leaders its applied import added
    (``imported_addresses``); its refusals say first that the leaders were
    imported (``after_import``). Either way the plan, the checks and the
    signed review are the email table's own.
    """
    chosen, key = _choice(request.POST)
    follow_on = key is not None
    resend = False
    try:
        if follow_on:
            chosen, recorded_at = imported_addresses(actor, key)
            resend = emailed_since(chosen, recorded_at)
        facts = review_facts(request.session.session_key)
    except (UserFacingError, UserFacingStale) as error:
        if follow_on and error.refusal.message is not NOT_IMPORTED:
            raise after_import(error) from None
        raise
    plan, configuration, runtime_row = review_plan(service, facts, chosen)
    request._stewardship_display_configuration = configuration
    testing = runtime_row.mode == "testing"
    return render(
        request,
        "stewardship/user-leader-emails.html",
        {
            "emailed": plan.emailed,
            "skipped": [
                item | {"reason_label": SKIP_REASONS[item["reason"]]}
                for item in plan.skipped
            ],
            "remaining": plan.remaining,
            # The day the campaign opens, when an email gives it (#3891).
            "opening": plan.opening if plan.tells_opening else None,
            "testing_recipient": runtime_row.testing_recipient if testing else None,
            "preview": review_token(
                actor, configuration, runtime_row, plan, follow_on=follow_on
            ),
            # The import's second step: how many it imported, for its title
            # and done line (UX conventions, "Review dialog", a two-step
            # review).
            "imported": len(chosen) if follow_on else None,
            # Any of them emailed since the import: the step keeps the
            # table's re-send warning (#2419).
            "resend": resend,
            "sample": sample_email(plan, configuration, runtime_row),
        },
    )


def sample_email(plan, configuration, runtime_row):
    """The review's See the email sample: ``{"name", "subject", "html"}``, or None.

    One email, the first listed leader's, compiled by the send's own
    ``render_leader_email`` from the review's facts, so the sample cannot
    drift from what is sent: in Testing it carries the same TEST banner.
    It has no per-person link or code; its two links (sign-in and Ministry
    requests, the same for everyone) are shown as text, without their
    addresses, so nothing is followed from the dialog and the sample is
    compiled for a placeholder origin. None with nobody to email, or when
    the email could not be compiled now (no parish name yet, a Testing mode
    without its recipient), which the send itself would refuse.
    """
    if not plan.emailed:
        return None
    first = plan.emailed[0]
    testing = runtime_row.mode == "testing"
    parish = (
        Parish.objects.filter(configuration_id=configuration.active_configuration.pk)
        .only("name", "date_format")
        .first()
    )
    if parish is None or not parish.name:
        return None
    campaign = runtime_row.current_campaign
    try:
        facts = LeaderEmailFacts(
            parish=parish.name,
            campaign=campaign.active_configuration.name if campaign else "",
            public_origin=SAMPLE_ORIGIN,
            mode=runtime_row.mode,
            testing_recipient=runtime_row.testing_recipient if testing else None,
            ministries={first["email"]: first["facts"].ministries},
            opens_on=opens_on(plan.opening, parish),
        )
        subject, html, _text, _routed = render_leader_email(facts, first["email"])
    except ValueError:
        return None
    return {"name": first["name"], "subject": subject, "html": strip_links(html)}


def strip_links(html):
    """A compiled leader email's markup to draw as a sample: its links as text.

    The markup is the report emails' closed, escaped set (the private mail
    helper's validator admits it unchanged), so it is safe to draw; only its
    link addresses are removed, so nothing is followed from the dialog.
    """
    return mark_safe(_HREF.sub("", html))


def _recipient_binding(testing_recipient):
    """The token's binding of the Testing recipient: its digest, or "" in Production."""
    return recipient_digest(testing_recipient) if testing_recipient else ""


def _current_recipient(intent):
    """The Testing recipient to record for a reviewed Apply, or refuse it as stale.

    The review signed only the recipient's digest, so Apply reads the
    current Testing recipient (None in Production) and refuses the review
    as changed when its digest differs from the signed one. The request's
    guard still checks the address against the runtime row.
    """
    runtime_row = SystemConfiguration.objects.only("mode", "testing_recipient").get()
    current = runtime_row.testing_recipient if runtime_row.mode == "testing" else None
    if intent.get("recipient") != _recipient_binding(current):
        raise UserFacingStale(CHANGED, fix=CHANGED_FIX, reason="stale_page")
    return current


def apply_review(actor, token):
    """Record the signed review ``token`` once; returns ``(intent, created)``.

    The page's Apply ends here. An expired review is the shared stale refusal and a
    tampered one ``BadSignature``; another Administrator's review is a
    ``PermissionError``; paused mail is refused (``UserFacingError``) before
    anything is recorded. A review whose configuration, campaign, mode,
    leaders, Ministries or counts changed since is ``UserFacingStale``
    (``CHANGED``), and nothing is recorded; so is one whose Testing
    recipient changed (``_current_recipient``). A replay of the same review
    records nothing more (``created`` is false).
    """
    intent = load_preview(token, salt=SALT)
    if intent["actor"] != str(actor.identity):
        raise PermissionError("The review belongs to another Administrator.")
    refuse_while_paused(UUID(intent["key"]))
    testing_recipient = _current_recipient(intent)
    try:
        _, created = request_emails(
            actor.identity,
            key=UUID(intent["key"]),
            addresses=intent["addresses"],
            configuration_id=UUID(intent["configuration"]),
            campaign_id=UUID(intent["campaign"]),
            mode=intent["mode"],
            testing_recipient=testing_recipient,
            reviewed=intent["facts"],
        )
    except (IntegrityError, LeaderEmailsChanged):
        raise UserFacingStale(CHANGED, fix=CHANGED_FIX, reason="stale_page") from None
    return intent, created


def _confirm(request, actor):
    """Record the reviewed request once; answer with a short fragment.

    The dialog redraws the Users page from its own address afterwards, so
    the answer only has to be a page the dialog accepts. A replay of the
    same review (a double click) records nothing more. A review whose
    configuration, campaign, mode or leaders changed since is refused by
    the request's guard, one whose Testing recipient changed is refused
    by ``_current_recipient``, and one whose Ministries or counts the guard
    works out differently from the review is refused here; either way nothing is
    sent. While mail is paused Apply is refused with its plain reason, and
    an expired review gets the shared expired-review refusal. An import's
    second step (its review signed with ``follow_on``, #2419) words each
    refusal after the import (``after_import``).
    """
    allowed = {"csrfmiddlewaretoken", "action", "preview"}
    if set(request.POST) - allowed or any(
        len(values) != 1 for _, values in request.POST.lists()
    ):
        raise unexpected_fields(request.POST, allowed=allowed)
    token = request.POST.get("preview", "")
    try:
        intent, created = apply_review(actor, token)
    except (UserFacingError, UserFacingStale) as error:
        if _follows_import(token):
            raise after_import(error) from None
        raise
    count = len(intent["addresses"])
    # A 200 answer, not a redirect, so it carries the outcome marker that
    # tells the command line's post the request was recorded (AUTO-R-018),
    # with words for its message; the dialog never shows this answer.
    return HttpResponse(
        format_html(
            '<p data-leader-emails-queued="{}" data-created="{}"'
            ' data-pk-outcome="saved">{}</p>',
            count,
            int(created),
            _("Email request recorded."),
        )
    )


def _follows_import(token):
    """Whether a signed review is an import's second step (wording only).

    Read without the lifetime check, since an expired review is refused
    anyway and is still worded after the import; a tampered token is
    simply not one.
    """
    try:
        intent = signing.loads(token, salt=SALT)
    except signing.BadSignature:
        return False
    return isinstance(intent, dict) and intent.get("follow_on") == FOLLOW_ON


@require_POST
def user_leader_emails(request):
    """Review emailing the chosen Ministry leaders, or record the reviewed send.

    The review (Email selected) reads each leader's Ministries
    and counts now and signs who is emailed for one Apply; Apply
    (``action=confirm``) records it. Neither sends anything itself.
    """
    from .user_views import ERRORS

    try:
        service = runtime()
        actor = principal(request, service, capability=Capability.MANAGE_USERS)
        filters(request.GET, allowed=set())
        if request.FILES:
            raise unexpected_fields(request.FILES, allowed=())
        if request.POST.get("action") == "confirm":
            response = _confirm(request, actor)
        else:
            response = _review(request, service, actor)
        _recheck(request, service, actor)
        response["Cache-Control"] = "no-store"
        return response
    except ERRORS as error:
        return error_response(error)
