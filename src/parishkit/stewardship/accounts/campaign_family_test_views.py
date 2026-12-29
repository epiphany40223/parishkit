"""Try this email as real Families: choose, check and send chosen-Family tests.

The page (#3227 PR C) has two flow steps, Choose and send, then Open and
try. Each Family is added through Add a Family and checked at once, in
place: the page script keeps the chosen DUIDs in a hidden list and posts it
as a preview (a check that sends nothing), whose answer redraws the Chosen
Families table and Send. Send confirms the signed review of that list. After
a send the page lists this send's tests by name with their progress, then
says how to open one and try the form. It is the test Go live needs (#4168), so
the page says whether one counts by the rule Check uses, and in Campaign setup
it draws the stepper, as a sub-page of Preview and test email.
"""

import json

from django import forms
from django.core import signing
from django.core.exceptions import ObjectDoesNotExist
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django.views.decorators.http import require_http_methods

from parishkit.stewardship.jobs.delivery_metadata import OUTCOMES
from parishkit.stewardship.jobs.family_mail_models import FAMILY_TEST_LIMIT
from parishkit.stewardship.jobs.stuck_mail import STUCK
from parishkit.stewardship.web.admin_forms import AdminForm
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.refusals import (
    unexpected_fields,
    with_default_code,
)

from . import admin_navigation, assisted_entry
from .admin_editing import form_action, summary_errors
from .authentication import runtime
from .campaign_family_test import (
    NO_LINKS,
    NO_REHEARSAL,
    REASON_LABELS,
    SALT,
    WORK_HELD,
    duid_list_rules,
    parse_family_duids,
    prepare,
    recent_tickets,
    request_tests,
)
from .campaign_mail import counting_email
from .content_forms import EMAIL_LABELS
from .email_order import campaign_email_names
from .integration_views import ERRORS, _checked
from .sessions import passive_read
from .setup_views import error_response

# A session key, never a query parameter: the send the page shows in its
# Open and try step (``_shown_send``).
SENT_KEY = "pk_family_test_sent"
# A session key: the Families last checked for an email (its revision and
# their DUIDs), so a reload of Choose and send draws them again (UI-R-012)
# until they are sent or Try more Families checks an empty list.
CHOSEN_KEY = "pk_family_test_chosen"

CHOOSE_FIRST = _("Choose at least one Family first.")


class FamilyTestForm(AdminForm):
    """The chosen DUIDs; recipients, content and credentials are server-owned.

    The list is a field the page never shows, which its script keeps as
    Families are added and removed (#3227 D6), never a box to type in;
    ``pk-admin post`` still sets and posts it. An empty list is a check of
    no Family: the Choose and send step with nothing chosen, which Try more
    Families asks for.
    """

    families = forms.CharField(
        max_length=400,
        required=False,
        # A text field the page never shows (the hidden attribute), not a
        # type="hidden" input: the command line may set an ordinary field
        # but never a hidden one (automation forms), and it posts the list.
        widget=forms.TextInput(
            attrs={
                "hidden": True,
                "autocomplete": "off",
                "aria-label": _("Chosen Families (Family DUIDs)"),
                # The list's rules, as the server reads it, which Add reads
                # to keep a Family off the list twice or past ten (#1577).
                "data-duid-list": json.dumps(duid_list_rules()),
            }
        ),
        label=_("Chosen Families (Family DUIDs)"),
    )

    def clean_families(self):
        """Report malformed, repeated or too many DUIDs as a field error."""
        try:
            return parse_family_duids(self.cleaned_data["families"])
        except ValueError as error:
            raise forms.ValidationError(str(error), code="invalid_duids") from None


class FamilyTestConfirmForm(AdminForm):
    """Confirmation carries only the signed review.

    There is no acknowledgement checkbox (#3227): the page states once, as
    information, that each test goes only to the Testing recipient, and the
    signed review already binds the send to the reviewed Families.
    """

    preview = forms.CharField(max_length=4096, widget=forms.HiddenInput)


def _action(request):
    """Reject hidden, repeated and cross-action fields before reading any value.

    Confirm accepts only the signed review, so a stray ``acknowledge`` (the
    retired checkbox, #3227) is refused as an unexpected field.
    """
    filters(request.GET, allowed=set())
    if request.FILES:
        raise unexpected_fields(request.FILES, allowed=())
    return form_action(request.POST, preview_fields={"families"})


def _status(item):
    """One test's badge state, status word and help key (#3227 D11).

    ``badge`` is the shared mail-test-badge.html state, so a test reads as a
    sample test does (UI-R-022: word, icon and colour): ``accepted``
    (Delivered), ``queued`` (Still sending, the spinner),
    ``delivery_unknown``, ``waiting``, ``not_sent`` or a neutral one. The
    word is Sent mail's outcome word, since a test is an ordinary outbox
    message listed there too (#678). ``help`` picks the template's help
    sentence, which may link to Sent mail; None for none. A ticket is told
    by its message once one exists, never by stale intent.
    """
    state = item["message_state"]
    if item["behind_unknown"]:
        # Held until the Admin settles the other email; it still counts
        # toward the ten-test limit and Testing cleanup until then.
        return "waiting", _("Waiting"), "waiting"
    if state == "delivered":
        return "accepted", OUTCOMES[state], "delivered"
    if state in {"pending", "retry_wait", "submitting"} or (
        state is None and item["state"] == "queued"
    ):
        return "queued", OUTCOMES["pending"], "sending"
    if state == "delivery_unknown":
        return "delivery_unknown", OUTCOMES[state], "unknown"
    if state == "permanent_failure":
        return "not_sent", OUTCOMES[state], "failed"
    if state == STUCK:
        # Its email waits, but nothing sends it any more and Sent mail does
        # not offer to try a Family test again (#3741).
        return "not_sent", OUTCOMES[state], "stuck"
    if state is None and item["state"] == "failed":
        # No email was made, so Sent mail has nothing to show.
        return "not_sent", OUTCOMES["permanent_failure"], "unmade"
    if state == "cancelled" or (state is None and item["state"] == "cancelled"):
        # Something it needs was gone for good before it was sent (a setting, its
        # requester's role, the Family's address: ``family_test_disposition``),
        # or its email could never be made (``cancel_abandoned_family_test``).
        return "cancelled", OUTCOMES["cancelled"], "cancelled"
    if state is None and item["state"] == "prepared":
        # Testing cleanup deleted the message; the ticket alone is retained.
        return "cleaned", _("Removed by Testing cleanup"), None
    return "other", _("Unknown status"), None


def listed(item):
    """A recent test as the page lists it: its Family's name and its status."""
    badge, label, help_key = _status(item)
    return item | {"badge": badge, "label": label, "help": help_key}


def under_way(item):
    """Whether a test is still on its way, so the list should refresh."""
    if item["message_state"] is not None:
        return item["message_state"] in {"pending", "retry_wait", "submitting"}
    return item["state"] == "queued"


def _unavailable(preview):
    """Why the chosen Families cannot be sent tests now, or None if they can.

    The confirmation rechecks every one of these on the server. Naming the
    first that applies lets the page show Send unavailable with its reason
    instead of leaving it out (#563, UI-R-013). With nothing chosen the
    reason is to choose a Family, unless no test could be sent anyway. Some
    Families that can't be tried hold the whole send (#3227 D16): the
    others are not sent alone, since that would send fewer than were chosen.
    """
    if preview.epoch_id is None:
        return NO_REHEARSAL
    if not preview.links_ready:
        return NO_LINKS
    if preview.held:
        return WORK_HELD
    if not preview.families:
        return CHOOSE_FIRST
    if not all(choice.eligible for choice in preview.families):
        return _("Remove the Families marked Can't be tried, then send.")
    if len(preview.families) > preview.available:
        return ngettext(
            "Only %(count)s more Family test may be requested now. Choose fewer "
            "Families, or wait for earlier tests to finish.",
            "Only %(count)s more Family tests may be requested now. Choose fewer "
            "Families, or wait for earlier tests to finish.",
            preview.available,
        ) % {"count": preview.available}
    return None


def _sent(request, revision_id, *, keep):
    """The send this page shows in its Open and try step, or None.

    It is this email's last send in this session, which Try more Families
    (a preview, ``keep`` False) clears. A value an
    older page stored (a bare count), or another email's send, is not shown;
    the next check clears it.
    """
    sent = (
        request.session.get(SENT_KEY) if keep else request.session.pop(SENT_KEY, None)
    )
    if not keep or type(sent) is not dict or sent.get("revision") != str(revision_id):
        return None
    return sent


def _shown_send(request, sent, items):
    """``sent`` and its tests while the page should still show them, else None and all.

    Opening the page (Choose Families to try, or a reload) starts a new choice once
    none of the send's tests is on its way, or when a change since it was sent means
    that none can count (#4168): its result is then among Earlier test emails. The
    page's own reading of itself never takes the step away, so somebody who watched
    the tests settle keeps what to do next.
    """
    if sent is None:
        return None, items
    own = [item for item in items if str(item["request_key"]) == sent["key"]]
    if passive_read(request) or any(
        under_way(item) and item["applied"] for item in own
    ):
        return sent, own
    del request.session[SENT_KEY]
    return None, items


def _chosen(request, revision_id, form):
    """The DUIDs Choose and send checks: the posted check's, else the kept ones.

    A valid check (Add, Remove, Try more Families' empty list) is kept in
    the session for this email, so a reload draws the same Chosen Families
    (UI-R-012) until a send or the next check replaces it. A refused check
    keeps nothing and shows no Family. A GET draws the list last checked for
    this email; another email's list, or a kept value that no longer parses,
    draws none.
    """
    if form is not None:
        if not form.is_valid():
            return ()
        duids = form.cleaned_data["families"]
        request.session[CHOSEN_KEY] = {
            "revision": str(revision_id),
            "families": " ".join(str(duid) for duid in duids),
        }
        return duids
    kept = request.session.get(CHOSEN_KEY)
    if type(kept) is not dict or kept.get("revision") != str(revision_id):
        return ()
    try:
        return parse_family_duids(kept.get("families"))
    except ValueError:
        return ()


def _row(choice):
    """A checked Family as the Chosen Families table draws it.

    ``called`` is how the row names the Family, its name or else its Family
    DUID: Remove's name and tooltip ("Remove …", UI-R-032) and the page
    script's "Removed …" line (data-family-name) both use it.
    """
    called = choice.name or _("Family DUID %(duid)s") % {"duid": choice.duid}
    return {
        "name": choice.name,
        "called": called,
        "duid": choice.duid,
        "eligible": choice.eligible,
        "label": REASON_LABELS[choice.reason],
        "remove": _("Remove %(name)s") % {"name": called},
    }


def _page(request, service, campaign_id, revision_id, *, form=None):
    """Render the Choose and send or Open and try step; a check is never a send.

    ``form`` is a posted check (a preview): its Families are checked and
    shown in Chosen Families, and it ends any Open and try step. Without one
    (a GET, or a reload) the page shows the last send's step while its tests
    are on their way (``_shown_send``), else Choose and send with the Families
    last checked for this email (UI-R-012), checked afresh.
    """
    duids = _chosen(request, revision_id, form)
    sent = _sent(request, revision_id, keep=form is None)
    preview = prepare(request, service, campaign_id, revision_id, duids)
    confirm = None
    if duids and preview.epoch_id is not None and preview.links_ready:
        confirm = FamilyTestConfirmForm(
            initial={"preview": signing.dumps(preview.binding(), salt=SALT)}
        )
    unavailable = _unavailable(preview)
    items = [
        listed(item) for item in recent_tickets(campaign_id, preview.configuration)
    ]
    # Open and try lists this send's tests only; Choose and send lists every
    # recent one as Earlier test emails.
    sent, items = _shown_send(request, sent, items)
    # The test list follows itself (live-status-v1.js) while a test is on
    # its way. The script swaps only that region and never reloads the
    # page, so a POST response is never re-sent.
    refresh = any(under_way(item) for item in items)
    # The trail runs through the email's editor and its test page.
    slot = preview.template.slot
    admin_navigation.place(
        request,
        arguments={"kind": "email", "slot": slot},
        labels={"content_revision": EMAIL_LABELS.get(slot, slot)},
        flow="family_test",
        step="send" if sent else "choose",
    )
    refused = form is not None and not form.is_valid()
    tested = counting_email(preview.configuration, campaign_id)
    response = render(
        request,
        "stewardship/campaign-mail-families.html",
        {
            "campaign": preview.campaign,
            # The email's one name, as Pages and emails lists it (#3421).
            "email_name": campaign_email_names(
                preview.configuration, preview.campaign.pk
            ).get(str(revision_id), preview.template.subject),
            "testing_recipient": preview.testing_recipient,
            "epoch_ready": preview.epoch_id is not None,
            # While go-live runs the scheduler makes no rehearsal, so the
            # page says so instead of promising one (#3170).
            "go_live_running": preview.epoch_id is None
            and assisted_entry.rehearsal_refusal(preview.campaign.pk)
            == assisted_entry.Refusal(assisted_entry.StaffEntryRefusal.OTHER),
            "links_ready": preview.links_ready,
            "held": preview.held,
            "limit": FAMILY_TEST_LIMIT,
            # The allowance is said only when fewer than ten tests may be
            # requested now (#3227 D13).
            "available": preview.available,
            # The unshown list holds the checked Families' DUIDs, separated
            # by spaces (a text field drops line breaks), which the page
            # script reads and changes (find-family-v1.js).
            "form": form
            if refused
            else FamilyTestForm(
                initial={
                    "families": " ".join(
                        str(choice.duid) for choice in preview.families
                    )
                }
            ),
            "families": [_row(choice) for choice in preview.families],
            "confirm": confirm,
            # The signed review is issued for any checked list; confirmation
            # rechecks eligibility and the allowance, so only the button is
            # shown unavailable, with this reason.
            "unavailable": unavailable,
            "sendable": confirm is not None and unavailable is None,
            "items": items,
            "refresh": refresh,
            "refresh_url": reverse("admin:campaign_mail_families", args=[revision_id]),
            # Whether a test counts for Go live, by its own rule, and of which
            # email it was (#4168).
            "go_live": "needed" if tested is None else "done",
            "tested": tested,
            "sent": sent,
            # A refused list's error summary (base template). The list is
            # never shown, so its link leads to Add a Family, where the
            # Families are chosen.
            "errors": [
                error | {"field_id": "family-test-search"}
                for error in summary_errors(form)
            ]
            if refused
            else [],
        },
        status=400 if refused else 200,
    )
    if refused:
        # The refusal is this page with its errors, safe to show as it is
        # (not the generic "Invalid request." the middleware draws for other
        # 400s), so the reader sees which DUID to fix.
        response.stewardship_safe_error = True
        # The refusal log's code for this page's own refusal (#1444).
        with_default_code(response)
    return _checked(request, service, response)


@require_http_methods(["GET", "HEAD", "POST"])
def campaign_mail_families(request, campaign_id, revision_id):
    """GET and preview never send; confirm records one reviewed request per Family."""
    try:
        service = runtime()
        if request.method != "POST":
            filters(request.GET, allowed=set())
            return _page(request, service, campaign_id, revision_id)
        if _action(request) == "preview":
            form = FamilyTestForm(request.POST)
            return _page(request, service, campaign_id, revision_id, form=form)
        form = FamilyTestConfirmForm(request.POST)
        if not form.is_valid():
            raise ValueError("Confirm the reviewed Families.")
        rows = request_tests(
            request,
            service,
            campaign_id,
            revision_id,
            preview_token=form.cleaned_data["preview"],
        )
        # Sent: the next Choose and send starts with nothing chosen.
        request.session.pop(CHOSEN_KEY, None)
        request.session[SENT_KEY] = {
            "count": len(rows),
            "key": str(rows[0].request_key),
            "revision": str(revision_id),
        }
        return _checked(
            request,
            service,
            HttpResponseRedirect(
                reverse("admin:campaign_mail_families", args=[revision_id])
            ),
        )
    except ObjectDoesNotExist:
        return error_response(LookupError("Family test configuration is unavailable."))
    except ERRORS as error:
        return error_response(error)
