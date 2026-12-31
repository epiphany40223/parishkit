"""The Go live page's Check step and Testing responses.

Check (#1585 slice 2) shows passive readiness evidence and starts go-live
from the shared review dialog: the irreversible Testing cleanup and attempt
1, whose progress the Prepare step shows (go_live_prepare_views, #1585
slice 3).
"""

import logging
from collections import Counter
from uuid import UUID, uuid4

from django.core import signing
from django.core.exceptions import ObjectDoesNotExist
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django.views.decorators.http import require_http_methods

from parishkit.stewardship.activation_hold import refuse_while_changing
from parishkit.stewardship.campaigns.cleanup_preview import (
    TESTING_FAMILY_SORTING,
    cleanup_families,
)
from parishkit.stewardship.campaigns.domain import Percentage
from parishkit.stewardship.campaigns.production_models import (
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.admission import _scope
from parishkit.stewardship.jobs.campaign_mail_values import document_parish
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.source.ministry_catalog import missing_ministries
from parishkit.stewardship.source.readiness import source_readiness
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.contracts import PageWindow, expected_version, filters
from parishkit.stewardship.web.refusals import (
    UserFacingGone,
    refused_step,
    unexpected_fields,
)
from parishkit.stewardship.web.tables import window_table

from . import admin_navigation, go_live_check, go_live_prepare
from .activation_progress import _sign as sign_links_control
from .activation_progress import control as links_control
from .admin_caller import AdminCaller
from .admin_editing import editable_configuration, principal
from .authentication import runtime
from .campaign_forms import MINISTRIES_MISSING
from .campaign_wizard import TEST_CHANGED, mail_test_words
from .content_forms import EMAIL_LABELS, sample_render
from .content_tabs import catalog_url
from .email_order import creation_order
from .go_live_check import remember_check
from .go_live_commands import SALT as COMMAND_SALT
from .go_live_commands import (
    configured_origin,
    origin_check,
    start_cleanup,
    verify_preview,
)
from .go_live_inputs import collect_inputs
from .integration_views import ERRORS, _checked
from .left_out_texts import left_out_words
from .next_mail import planned_invitation
from .runtime_models import SystemConfiguration
from .schedule_forms import email_names
from .setup_views import _closed, error_response

PROBLEMS = {
    "initial_schedule_required": _("Save exactly one initial invitation schedule."),
    "page_reference_unavailable": _("Resolve the selected campaign page revisions."),
    # The pages are named beside it (``left_out_words``, #4191).
    "page_text_left_out": _("The Family form shows a page without its saved text."),
    "mail_template_unavailable": _(
        "Select an available template for every mail schedule."
    ),
    "ministry_selection_required": MINISTRIES_MISSING,
    # Named when they can be (``_missing_ministries``, #4019).
    "ministry_mapping_unavailable": _(
        "This campaign's Ministries can't be checked until its ParishSoft data is "
        "loaded."
    ),
    "financial_mapping_incomplete": _(
        "Complete the commitment and comparison periods, fund mappings and "
        "sharing options."
    ),
    "integration_configuration_incomplete": _(
        "Complete the required integration settings."
    ),
    "admin_recipient_required": _(
        "Configure at least one explicit Administrator email address."
    ),
    "tenant_unavailable": _("Check the configured ParishSoft organization."),
    "full_refresh_required": _("Complete a full ParishSoft refresh for this campaign."),
    "source_scope_changed": _(
        "The campaign's settings changed since the ParishSoft data was read. Wait "
        "for the refresh, or choose Refresh now."
    ),
    "full_refresh_stale": _(
        "The last full refresh is too old. Run another full refresh."
    ),
    # Confirm Production after the attempt's refresh hold ended (#1585).
    "go_live_hold_ended": _(
        "ParishSoft refreshes resumed while this waited. Use Refresh and "
        "check again on the Prepare step."
    ),
    "testing_delivery_unresolved": _(
        "Wait for or resolve all unfinished and uncertain Testing deliveries. "
        "Waiting doesn't send one that failed before it was sent: open it on "
        "Sent mail."
    ),
    "testing_export_removal": _(
        "Wait a few minutes: the file of an ended Testing export is being deleted."
    ),
    "production_delivery_unresolved": _(
        "Resolve uncertain or already allocated live mail before continuing."
    ),
    "family_population_unavailable": _(
        "Wait for the current source and Family eligibility population to agree."
    ),
    "cleanup_already_started": _("A go-live cleanup already owns this campaign."),
    "campaign_work_held": _(
        "Another campaign operation currently holds this workflow."
    ),
    "testing_mail_paused": _(
        "Resume Testing email on Pause and resume mail before going live."
    ),
    "other_campaign_live": _("Another campaign is scheduled or active."),
    # Confirm Production's final check (#3151): no Testing record may go live.
    "testing_records_left": _(
        "Testing records were made after the Testing data was deleted. Stop "
        "go-live, then start it again, so they are deleted too."
    ),
    # Confirm Production (#4026): no test can be sent while going live.
    "go_live_settings_changed": _(
        "The campaign, its emails or the email account changed after go-live "
        "started, so the test email no longer shows what goes out. Stop "
        "go-live, send a new test email, then start go-live again. If only the "
        "email account or its addresses changed, you can put them back instead."
    ),
    "configuration_pending": _("Wait for the pending configuration change to finish."),
    "parishsoft_check_required": _(
        "Verify the current ParishSoft credential and organization."
    ),
    "google_workspace_check_required": _(
        "Verify the current Google Workspace credential and sender settings."
    ),
    "slack_check_required": _("Verify the current Slack credential and channel."),
    "family_email_unsendable": _(
        "Fix each email that Check lists under “Scheduled emails that can't be "
        "sent”: its Family code or link is only inside markup that sending "
        "removes."
    ),
    # The test Go live needs is the one Preview and test email offers: the
    # email as real Families get it, sent to the Testing recipient (#4168). A
    # test of unsaved text from a scheduled email's page (#446) counts as a
    # test of the email it started from; any later save changes the
    # configuration, so a new test is needed then. This shows only while no test
    # counts, so one from before a stop is indeed of no use then (#4186).
    "family_test_mail_required": _(
        "Send yourself a test email of an invitation or reminder, after your last "
        "change: choose a real Family, and its email comes to the Testing "
        "recipient, never to the Family. One sent before Stop go-live or Cancel "
        "go-live no longer counts. A test sent from a scheduled email's page counts "
        "too."
    ),
    "family_test_mail_pending": _("Wait for the pending Family email test to finish."),
    "campaign_closed": _("The campaign closing instant has passed. Review its dates."),
}
# The page that fixes each readiness problem, by its Admin URL name; a
# problem that only needs waiting (a running test or refresh, other
# campaign work) has none. Test emails link to each email's own page.
FIXES = {
    "initial_schedule_required": "schedule_settings",
    "page_reference_unavailable": "content_catalog",
    "page_text_left_out": "campaign_settings",
    "mail_template_unavailable": "schedule_settings",
    "ministry_selection_required": "campaign_settings",
    "ministry_mapping_unavailable": "campaign_settings",
    "financial_mapping_incomplete": "campaign_settings",
    "integration_configuration_incomplete": "integrations",
    "admin_recipient_required": "users",
    "tenant_unavailable": "integrations",
    "full_refresh_required": "source_refresh",
    "source_scope_changed": "source_refresh",
    "full_refresh_stale": "source_refresh",
    "testing_delivery_unresolved": "deliveries",
    "testing_export_removal": "background",
    "production_delivery_unresolved": "deliveries",
    "campaign_work_held": "background",
    "testing_mail_paused": "delivery_control",
    "parishsoft_check_required": "integrations",
    "google_workspace_check_required": "integrations",
    "slack_check_required": "integrations",
    "family_email_unsendable": "content_catalog",
    "campaign_closed": "schedule_settings",
}
# The tab of Pages and emails that lists what a problem is about.
_FIX_TABS = {"family_email_unsendable": "emails", "page_reference_unavailable": "form"}
# The fixing pages that refuse a change while going live (campaign_views._state).
_LOCKED = {"campaign_settings", "schedule_settings", "content_catalog"}
# ParishSoft data that is no word on this campaign's Ministries.
_NO_SOURCE = {"tenant_unavailable", "source_scope_changed", "full_refresh_required"}


# Every Check step action, by its form's ``action``, with its other fields.
_CHECK_FIELDS = {
    "verify": set(),
    "review": set(),
    "confirm": {"preview_token"},
    "retry_stop": {"control"},
}
# The Start go-live dialog's refusals (go-live-start-review.html) and their
# statuses; the refusal log records each by its key (``refused_step``).
_START_REFUSALS = {
    "started": 409,
    "stopping": 409,
    "stop_failed": 409,
    "closed": 409,
    "changed": 409,
    "origin_unverified": 409,
}
# How often the Check step re-reads itself while nothing is running: the
# readiness checks change only when the Administrator fixes something.
_IDLE_INTERVAL_MS = 30000
# The longest the shared watcher follows a page (live-status-v1.js).
_WATCH_MS = 3 * 60 * 60 * 1000


@require_http_methods(["GET", "HEAD", "POST"])
def check(request, campaign_id):
    """The Go live page's Check step (#1585): passive GET, every POST in place.

    GET draws the step from durable state and the session's kept public web
    address check, so a reload returns to the same state; it sends no mail,
    creates no cleanup intent and does not extend the sign-in's idle time.
    Each POST answers a redirect to this address or to the step in
    progress, or a fragment of the Start go-live dialog, never a page:

    - ``verify`` runs the DNS and origin check, keeps its result in the
      session (``go_live_check.remember_check``) and redirects here.
    - ``review`` answers the Start go-live dialog's review, holding the
      signed preview Apply posts, or a refusal the dialog shows as drawn.
    - ``confirm`` (Apply, the acknowledgement that cleanup cannot be undone)
      runs the public web address check again, starts Testing cleanup and
      redirects to the step in progress.
    - ``retry_stop`` retries the failed disposal of a stopped go-live's
      Family links and redirects here.
    """
    try:
        filters(request.GET, allowed=set())
        service = runtime()
        if request.method != "POST":
            _closed(request, set())
            context = _check_context(request, service, campaign_id)
            response = render(request, "stewardship/go-live-check.html", context)
            return _checked(request, service, response)
        action = request.POST.get("action")
        if action not in _CHECK_FIELDS:
            # No sources: an unknown action value, not an unexpected field.
            raise unexpected_fields()
        _closed(request, {"action", *_CHECK_FIELDS[action]})
        if action == "confirm":
            return _apply_start(request, service, campaign_id)
        if action == "review":
            with refuse_while_changing():
                return _review_start(request, service, campaign_id)
        if action == "verify":
            with refuse_while_changing():
                actor = principal(request, service)
                inputs, verified, _token = verify_preview(request, service, campaign_id)
            origin, profile = configured_origin()
            remember_check(
                request,
                campaign_id,
                actor.identity,
                inputs,
                verified,
                origin,
                profile.value,
            )
        else:
            with refuse_while_changing():
                control = request.POST.get("control", "")
                _retry_stop(request, service, campaign_id, control)
        return _checked(
            request, service, HttpResponseRedirect(reverse("admin:go_live"), status=303)
        )
    except ObjectDoesNotExist:
        return error_response(LookupError("Readiness configuration is unavailable."))
    except ERRORS as error:
        return error_response(error)


def _retry_stop(request, service, campaign_id, token):
    """Retry stopping go-live: retry the failed disposal ``token`` names, once.

    A forged control is refused (``BadSignature``, a 400). When the control
    names the failure Check shows now, the links page's own control is
    minted now and the disposal retried through its owner, which re-checks
    the Administrator, the request and the task version. Otherwise it was
    already retried (a resend after a lost answer) or has finished: nothing
    is done, and Check shows how it stands now. Returns whether a retry was
    asked for.
    """
    actor = principal(request, service)
    signing.Signer(salt=go_live_check.RETRY_SALT).unsign_object(token)
    stopped = go_live_check.progress(request, service, campaign_id)
    if stopped.state != "stop_failed" or token != stopped.retry:
        return False
    preparation, task = stopped.failed
    links_control(
        request,
        service,
        campaign_id,
        stopped.request.pk,
        token=sign_links_control(
            actor, stopped.request, "retry_cleanup", preparation=preparation, task=task
        ),
    )
    return True


def _check_context(request, service, campaign_id):
    """The Check step's template context, read now (``go_live_check``)."""
    stage = go_live_check.progress(request, service, campaign_id)
    context = {"stage": stage}
    prepared = False
    if stage.state == "idle":
        caller = AdminCaller.from_request(request)
        preview = collect_inputs(caller, service, campaign_id)
        actor = principal(request, service, passive=True)
        verified = go_live_check.kept_check(
            request, campaign_id, actor.identity, preview
        )
        state = go_live_check.check_state(
            preview.problems, preview.target_state, verified
        )
        counts = preview.families.counts
        planned = planned_invitation(campaign_id, preview.observed_at)
        context |= {
            "preview": preview,
            "campaign": preview.campaign,
            "problems": _problems(preview),
            "resave": go_live_check.resave_groups(
                preview.resave, preview.configuration.unsendable_emails
            ),
            # Campaign setup's Preview and test email line, by the rule the
            # problems above use, so the two never disagree (#3227 D14).
            "mail_test_summary": mail_test_words(preview.mail_test_id is not None),
            "counts": counts,
            "email_eligibility": Percentage(counts.email_eligible, counts.active),
            "no_email": Percentage(counts.no_eligible_email, counts.active),
            "inventory": sorted(preview.cleanup.inventory.counts.items()),
            "origin_verified": verified,
            "warnings": _warnings(),
            # Information only (#3234): read here, never in collect_inputs,
            # so it is no problem.
            "code_emails": code_emails_sent(campaign_id),
            # Confirm Production's own line (#4455), read here like it.
            "invitation_at": planned and planned["due_at"],
        }
    else:
        state = stage.state
        context["campaign"] = stage.request.campaign
        # The bar opens Confirm Production as Prepare's own does (#4455).
        prepared = (
            state == "started"
            and go_live_prepare.read(request, service, campaign_id).state == "ready"
        )
    context |= {
        "state": state,
        "wizard": go_live_check.bar(state, prepared=prepared),
        # Work that moves by itself is followed closely; otherwise the step
        # only re-reads now and then, for a fix made in another tab.
        "live_interval": None
        if state in {"started", "stopping"}
        else _IDLE_INTERVAL_MS,
        # The work that moves by itself is what pk-admin's --watch follows
        # (#2830); anything else waits for the Administrator.
        "live_running": state in {"started", "stopping"},
        "live_limit": _WATCH_MS,
    }
    return context


def code_emails_sent(campaign_id):
    """How many Testing emails with a real Family's sign-in code were delivered.

    Check reminds the Administrator to delete them, since the codes keep
    working after go-live (#3234). Every way of sending counts: the
    ``production`` namespace marks a message with a real, working code, so
    receipts and report emails (``none``) and mail recorded before #205
    (``rehearsal``, whose codes no longer work) are left out. An undelivered
    message reached no inbox. All of them went to the Testing recipient the
    page shows, which cannot change once setup is complete
    (``stewardship_setup_testing_recipient_v1``).
    """
    return OutboxMessage.objects.filter(
        campaign_id=campaign_id,
        state="delivered",
        mode="testing",
        credential_namespace="production",
    ).count()


def _warnings():
    """What Check warns about without blocking: a refused ParishSoft refresh,
    the last backup and debug logging.

    ``refresh`` says why a refresh was refused, as go-live's own may be
    (None otherwise, ``_refused_refresh``); ``backup_at`` is when the
    newest backup completed (None before any); ``debug`` whether this process
    logs debug detail, which System health can turn off.
    """
    from parishkit.stewardship.jobs.backup_models import BackupRun
    from parishkit.stewardship.observability import debug_logging_enabled

    return {
        "refresh": _refused_refresh(),
        "backup_at": BackupRun.objects.order_by("-completed_at", "-id")
        .values_list("completed_at", flat=True)
        .first(),
        "debug": debug_logging_enabled(),
    }


# The System health problems that go-live's own refresh meets again unless
# they are settled, by kind and detail, as Check words them (#4432, #4438). The
# line stays until a full refresh is accepted, so the words must also be true
# once the cause is settled. An outage, or a refresh that did not finish, may be
# over by then, and any other failure gives no line either.
REFUSED_REFRESHES = {
    ("source_failing", "key_refused"): _(
        "ParishSoft refused this site's API key at the last refresh."
    ),
    ("source_failing", "invalid_data"): _(
        "A ParishSoft refresh was refused because ParishSoft sent data this site "
        "can't use."
    ),
    ("source_destructive_change", None): _(
        "A ParishSoft refresh was refused because some counts fell too far."
    ),
    ("source_tenant_mismatch", None): _(
        "A ParishSoft refresh was refused because the key reached another organization."
    ),
}


def _refused_refresh():
    """Why a ParishSoft refresh was refused, as go-live's own may be, or None (#4432).

    The answer is Home's (``home_problems``), so a large change accepted once
    is no longer one, and acknowledging the critical problem changes nothing.
    A full refresh accepted since ends it at once, although the alert Home
    reads stays open until its next check, up to a minute later. Only a
    warning: whatever goes wrong here is logged, and Check opens without it.
    """
    from parishkit.stewardship.observability import Event, emit_failure
    from parishkit.stewardship.source.refresh_status import (
        full_refresh_status,
        refresh_schedule,
    )
    from parishkit.stewardship.system_health import home_problems

    try:
        configuration = SystemConfiguration.objects.select_related(
            "active_configuration", "current_campaign__active_configuration"
        ).get()
        now = timezone.now()
        refresh = full_refresh_status(refresh_schedule(configuration), now, health=True)
        if refresh.failed_at is None:
            return None
        found = (
            REFUSED_REFRESHES.get((problem.kind, problem.detail))
            for problem in home_problems(configuration, now, refresh)
        )
        return next(filter(None, found), None)
    except Exception as error:  # noqa: BLE001 -- a warning never closes Check
        emit_failure(
            error,
            event=Event.REPORT_SHAPING_FAILED,
            level=logging.WARNING,
            name_class=True,
        )
        return None


def _missing_ministries():
    """Words naming the campaign's Ministries that are gone from ParishSoft, or
    None when none is (their ParishSoft data was read again meanwhile)."""
    configuration = SystemConfiguration.objects.select_related(
        "active_configuration", "current_campaign"
    ).get()
    names = [
        row["name"]
        for row in missing_ministries(configuration, configuration.current_campaign)
    ]
    if not names:
        return None
    return ngettext(
        "A campaign Ministry is no longer in ParishSoft: %(names)s. Remove it in "
        "Campaign settings.",
        "Campaign Ministries are no longer in ParishSoft: %(names)s. Remove them "
        "in Campaign settings.",
        len(names),
    ) % {"names": ", ".join(names)}


def _problems(preview, *, going_live=False):
    """Each readiness problem as ``{"text", "links"}``, in order.

    ``links`` are ``(url, label)`` pairs for the pages that fix it: none for
    a problem that only needs waiting, and for a missing test email one per
    selected Family email, named by its subject rather than a number
    (#1585), each opening its Preview and test email page. A sample that
    counted until something changed says so (#4020).

    While ``going_live`` (Confirm Production), the campaign's own pages
    refuse every change, so a problem fixed there says to stop go-live
    first and links no page that would refuse (#4019); Stop go-live stands
    below it.
    """
    lines = []
    for code in preview.problems:
        text = PROBLEMS[code]
        if code == "family_test_mail_required":
            if preview.mail_test_changed:
                text = TEST_CHANGED
            links = [
                (
                    reverse("admin:campaign_mail", args=[template]),
                    _("Test “%(subject)s”") % {"subject": subject},
                )
                for template, subject in _family_emails(preview)
            ]
        else:
            name = FIXES.get(code)
            if code == "page_text_left_out":
                text = left_out_words(preview.configuration.left_out_pages)
                # That save ends the test email that counts (#4198). Without one,
                # or with nothing scheduled to test, there is none to renew; while
                # going live, stopping comes first.
                if (
                    preview.configuration.family_templates
                    and "family_test_mail_required" not in preview.problems
                    and not going_live
                ):
                    text = f"{text} {_('Then send a new test email.')}"
            if code == "ministry_mapping_unavailable":
                if _NO_SOURCE.isdisjoint(preview.problems):
                    text = _missing_ministries() or text
                else:
                    name = "source_refresh"
            if going_live and name in _LOCKED:
                text = _(
                    "%(problem)s Stop go-live first: settings are locked while going "
                    "live."
                ) % {"problem": text}
                name = None
            tab = _FIX_TABS.get(code)
            links = (
                [
                    (
                        catalog_url(tab=tab) if tab else reverse(f"admin:{name}"),
                        admin_navigation.PAGES[name].label,
                    )
                ]
                if name
                else []
            )
        lines.append({"text": text, "links": links})
    return lines


def _family_emails(preview):
    """The selected Family emails as ``(record id, name)``, by name.

    The name is the email's subject as the Preview and test email page shows
    it, the campaign's own values filled in (#1846), never the raw template
    with its ``{{ placeholders }}``. An email without a usable subject reads
    "Family email". No two links read the same (#3421): the campaign's emails
    of one type are numbered in writing order, as on Pages and emails, but by
    the subject as shown here, since two templates may fill in alike; and an
    invitation and a reminder that still read alike say their type too.

    The emails come from the applied configuration, as on Pages and emails,
    never from one prepared but not applied. Only ``preview.configuration``
    is read besides, so a caller without a campaign (the confirm step) can
    use it too.
    """
    version = _applied_version()
    records = version.canonical_document["sections"].get("content", [])
    chosen = set(map(str, preview.configuration.family_templates))
    owner = next(
        (row["values"]["campaign_id"] for row in records if row["id"] in chosen), None
    )
    shown = {
        row["id"]: {
            "id": row["id"],
            "values": row["values"]
            | {"subject": _rendered_subject(version, row) or str(_("Family email"))},
        }
        for row in creation_order(version, owner, records)
        if row["values"]["campaign_id"] == owner and row["values"]["kind"] == "email"
    }
    names = email_names(list(shown.values()))
    # An email replaced since Check read its inputs has no page to link.
    templates = [template for template in chosen if template in names]
    alike = Counter(names[template] for template in templates)
    return sorted(
        (
            (
                template,
                names[template]
                if alike[names[template]] == 1
                else _("%(name)s — %(type)s")
                % {
                    "name": names[template],
                    "type": EMAIL_LABELS[shown[template]["values"]["slot"]],
                },
            )
            for template in templates
        ),
        key=lambda item: str(item[1]),
    )


def _applied_version():
    """The applied configuration version, which Check reads."""
    return (
        SystemConfiguration.objects.select_related("active_configuration")
        .get()
        .active_configuration
    )


def _rendered_subject(version, row):
    """One saved email's subject with its campaign's values filled in.

    Uses the same render as the Preview and test email page, from the
    parish and campaign in ``version``, which holds the email. A render
    failure (a malformed template) yields None rather than breaking the
    whole Check page, which is where such a problem is found.
    """
    document = version.canonical_document
    campaign = next(
        (
            record["values"]
            for record in document["sections"]["campaigns"]
            if record["id"] == row["values"]["campaign_id"]
        ),
        None,
    )
    try:
        return sample_render(
            {"subject": row["values"]["subject"], "html": "", "text": ""},
            parish=document_parish(document),
            campaign=campaign,
        )["subject"]
    except Exception:  # noqa: BLE001 -- any bad template falls back to the name
        return None


def _review_start(request, service, campaign_id):
    """The Start go-live dialog's Review; its Apply is ``_apply_start``.

    Review re-reads readiness and answers the dialog's review with a signed
    preview of these exact inputs, or a refusal; Apply re-reads readiness,
    runs the public web address check again and starts Testing cleanup from
    that preview, redirecting to the step in progress. The kept check
    (``go_live_check.kept_check``) only redraws the page on a reload and
    gates Review: a DNS record can change after it without changing the
    inputs digest, so Apply never trusts it, and a failure there is refused
    in the dialog with the check's reason. The preview's age never refuses
    Apply: the signature is checked and the binding signed again, so the
    dialog may stay open as long as nothing it shows changes.
    ``start_cleanup`` then repeats every check under the work lock.
    """
    try:
        actor = principal(request, service)
        stage = go_live_check.progress(request, service, campaign_id)
        if stage.state != "idle":
            return _in_progress(request, service, actor, stage)
        inputs = collect_inputs(AdminCaller.from_request(request), service, campaign_id)
        if inputs.target_state == "closed":
            return _start_answer(request, service, {"refused": "closed"})
        verified = go_live_check.kept_check(
            request, campaign_id, actor.identity, inputs
        )
        if inputs.problems or verified is not True:
            return _start_answer(request, service, {"refused": "changed"})
        origin, profile = configured_origin()
        token = signing.dumps(
            {
                "actor": str(actor.identity),
                "campaign": str(campaign_id),
                "key": str(uuid4()),
                "digest": inputs.digest,
                "origin": origin,
                "profile": profile.value,
            },
            salt=COMMAND_SALT,
        )
        return _start_answer(
            request, service, {"preview": inputs, "token": token, "stage": stage}
        )
    except StaleRecordError:
        # The inputs moved under the work lock, or another Start won: say
        # which.
        stage = go_live_check.progress(request, service, campaign_id)
        if stage.state != "idle":
            return _in_progress(request, service, principal(request, service), stage)
        return _start_answer(request, service, {"refused": "changed"})


def _apply_start(request, service, campaign_id):
    """The Start go-live dialog's Apply, through ``start_reviewed``.

    The session-kept public web address check gates it, and a failed check
    run again at Apply is kept as failed, so the reloaded step offers the
    check again; both stay with the page, as callbacks.
    """

    def kept(actor, inputs):
        """The session's kept check for these exact inputs."""
        return go_live_check.kept_check(request, campaign_id, actor.identity, inputs)

    def failed(actor, inputs, origin, profile):
        """Keep the failed check, so the reloaded step offers it again."""
        remember_check(
            request, campaign_id, actor.identity, inputs, False, origin, profile.value
        )

    with refuse_while_changing():
        refusal = start_reviewed(
            request,
            service,
            campaign_id,
            request.POST.get("preview_token", ""),
            kept=kept,
            failed=failed,
        )
    if refusal is None:
        # Started now, or already by this Administrator: the step in
        # progress, which is always Prepare.
        return _checked(
            request,
            service,
            HttpResponseRedirect(reverse("admin:go_live_prepare"), status=303),
        )
    refused, stage = refusal
    start = {"refused": refused}
    if stage is not None:
        start["stage"] = stage
    return _start_answer(request, service, start)


def start_reviewed(
    caller, service, campaign_id, preview_token, *, kept=None, failed=None
):
    """Start go-live from a reviewed preview: the Start go-live dialog's Apply.

    In order: the same preview again (a resend after a lost
    answer) starts nothing more, its key making it happen once; go-live
    not idle is refused by what it is doing (``_in_progress_refusal``); a
    closed campaign, any readiness problem, a ``kept`` check (the page's
    session-kept public web address check, ``kept(actor, inputs)``) that
    is not True, or a changed inputs digest is refused; the public web
    address check runs again (``failed(actor, inputs, origin, profile)``
    hears of a failure) and its failure is refused. Only then does
    ``start_cleanup`` start Testing cleanup and attempt 1, re-reading every
    input under the work lock.

    Returns None once go-live is started (now, or already by this
    Administrator), else ``(refused, stage)``: the Start go-live dialog's
    refusal key and, for a go-live in progress, the Check stage that says
    what it is doing. A tampered or foreign preview is ``BadSignature``.
    """
    actor = principal(caller, service)
    binding = _binding(preview_token)
    try:
        if _sent_before(campaign_id, binding):
            _started(caller, service, campaign_id, binding)
            return None
        stage = go_live_check.progress(caller, service, campaign_id)
        if stage.state != "idle":
            return _in_progress_refusal(actor, stage)
        inputs = collect_inputs(caller, service, campaign_id)
        if inputs.target_state == "closed":
            return "closed", None
        if (
            inputs.problems
            or (kept is not None and kept(actor, inputs) is not True)
            or binding.get("digest") != inputs.digest
        ):
            return "changed", None
        origin, profile = configured_origin()
        if not origin_check(origin, profile):
            if failed is not None:
                failed(actor, inputs, origin, profile)
            return "origin_unverified", None
        _started(caller, service, campaign_id, binding)
        return None
    except StaleRecordError:
        # Lost to another Start, or the inputs moved under the work lock:
        # say which.
        stage = go_live_check.progress(caller, service, campaign_id)
        if stage.state != "idle":
            return _in_progress_refusal(principal(caller, service), stage)
        return "changed", None


def _in_progress_refusal(actor, stage):
    """The refusal of a Start made while go-live is not idle, or None.

    Go-live this Administrator started (in another tab, say) is no refusal
    (None): the step in progress opens. Another Administrator's is the
    "started" refusal; a stop still running or failed is refused in that
    state's own words. Returns ``(refused, stage)`` otherwise.
    """
    if stage.state == "started" and stage.request.initiated_by_id == actor.identity:
        return None
    return stage.state, stage


def _in_progress(request, service, actor, stage):
    """Answer a Review made while go-live is not idle, by what it is doing.

    Go-live this Administrator started (in another tab, say) is no refusal:
    the answer redirects to the step in progress, which the dialog opens
    (``data-review-redirects``). Otherwise the refusal of
    ``_in_progress_refusal``, in that state's own words.
    """
    refusal = _in_progress_refusal(actor, stage)
    if refusal is None:
        return _checked(
            request, service, HttpResponseRedirect(stage.in_progress_url, status=303)
        )
    return _start_answer(request, service, {"refused": refusal[0], "stage": stage})


def _binding(token):
    """The Start go-live preview Apply posted, signature checked, age not.

    A tampered or foreign preview is refused (``BadSignature``, a 400).
    """
    binding = signing.loads(token, salt=COMMAND_SALT)
    if type(binding) is not dict:
        raise ValueError("Invalid go-live preview.")
    return binding


def _sent_before(campaign_id, binding):
    """Whether the preview ``binding`` already started a go-live request."""
    try:
        key = UUID(str(binding.get("key")))
    except ValueError:
        return False
    return ProductionTransitionRequest.objects.filter(
        campaign_id=campaign_id, request_key=key
    ).exists()


def _started(caller, service, campaign_id, binding):
    """Start go-live from Apply's preview ``binding``.

    ``start_cleanup`` begins attempt 1 in the same transaction, so the
    go-live producer has work from that moment (background-processing
    spec, "Go-live sequencing"). A replay begins nothing more and records
    nothing.

    The binding is signed again, so its five-minute lifetime never reaches
    the Administrator; the DNS and origin check it once bounded has just
    run again (``start_reviewed``), and ``start_cleanup`` still re-reads and
    compares every input it binds under the work lock.
    """
    return start_cleanup(
        caller,
        service,
        campaign_id,
        preview_token=signing.dumps(binding, salt=COMMAND_SALT),
        acknowledge=True,
        attempt=True,
    )


def _start_answer(request, service, start):
    """Draw the Start go-live dialog's fragment; a refusal with its status."""
    status = _START_REFUSALS.get(start.get("refused"), 200)
    response = render(
        request,
        "stewardship/go-live-start-review.html",
        {"start": start},
        status=status,
    )
    if status != 200:
        # The answer carries its own explanation; keep it as rendered.
        response.stewardship_safe_error = True
        refused_step(response, start["refused"])
    return _checked(request, service, response)


@require_http_methods(["GET", "HEAD"])
def testing_families(request, campaign_id):
    """Admin-only current Testing Family identities, with bounded server pagination."""
    try:
        parameters = filters(request.GET, allowed={"page", "size", "sort"})
        sort = TESTING_FAMILY_SORTING.parse(parameters)
        window = PageWindow(
            expected_version(parameters.get("page", "1")),
            expected_version(parameters.get("size", "50")),
        )
        service = runtime()
        # Kept on the work lock: passive admission and the cleanup inventory
        # run inside this block and refuse under a read-only snapshot.
        with work_transaction():
            scope, source_id = testing_scope(request, service, campaign_id)
            window, rows, has_next, total = cleanup_families(
                campaign_id, source_id=source_id, window=window, sort=sort
            )
        # A sub-page of Go live's Check step: its trail leads back there,
        # and it draws no step indicator (one step bar per page, #1585).
        response = render(
            request,
            "stewardship/go-live-families.html",
            {
                "campaign": scope.campaign,
                "table": window_table(
                    window,
                    rows,
                    has_next,
                    total=total,
                    sorting=TESTING_FAMILY_SORTING,
                    sort=sort,
                ),
            },
        )
        return _checked(request, service, response)
    except ERRORS as error:
        return error_response(error)


def testing_scope(caller, service, campaign_id):
    """Admit passively and find the Testing draft's scope and source snapshot.

    Testing responses' read, inside the caller's work transaction (passive
    admission and the cleanup inventory refuse under a read-only snapshot).
    Returns ``(scope, source_id)``: the source snapshot whose names the list
    shows, or None when no usable refresh has promoted. A campaign that is
    not the current Testing draft is ``UserFacingGone``.
    """
    principal(caller, service, passive=True)
    configuration = editable_configuration(service)
    scope = _scope(campaign_id)
    if (
        scope.campaign is None
        or configuration.current_campaign_id != campaign_id
        or configuration.mode != "testing"
        or scope.campaign.state != "draft"
    ):
        # Not a permission problem: signing in again cannot help, so refuse
        # with a plain 410 notice rather than the generic 403 "sign in
        # again" page (#867). Go live's Check step, the only page that links
        # here, itself renders only for the Testing draft.
        raise UserFacingGone(
            _("Testing responses are only available before go-live."),
            fix=_(
                "Going live removes the Testing responses. Live "
                "responses are under Review work and Reports and queries."
            ),
        )
    source = source_readiness(scope)
    source_id = (
        source.current_id if source.reason in {"ready", "full_refresh_stale"} else None
    )
    return scope, source_id
