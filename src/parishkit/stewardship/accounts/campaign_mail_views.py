"""Explicit sample preview/send and passive, non-retrying campaign test status."""

from urllib.parse import urlsplit

from django import forms
from django.core import signing
from django.core.exceptions import ObjectDoesNotExist
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import NoReverseMatch, Resolver404, resolve, reverse
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_http_methods

from parishkit.stewardship.jobs.delivery_metadata import OUTCOMES
from parishkit.stewardship.web.acknowledgment import ACKNOWLEDGMENT
from parishkit.stewardship.web.admin_forms import AdminForm
from parishkit.stewardship.web.namespaces import admin_return_path

from . import admin_navigation
from .authentication import runtime
from .campaign_mail import SALT, prepare, recent_tests, request_sample
from .content_forms import EMAIL_LABELS
from .integration_views import ERRORS, _checked
from .next_mail import held_since
from .setup_views import _closed, error_response


class CampaignMailForm(AdminForm):
    """Routing and sample identity are server-owned, not arbitrary recipient fields."""

    preview_token = forms.CharField(max_length=4096, widget=forms.HiddenInput)
    acknowledge_unknown = forms.BooleanField(
        widget=ACKNOWLEDGMENT,
        required=False,
        label=_("A previous test may have arrived; I want to send another test."),
    )


# Each test's state as its badge words it: Sent mail's outcome words, short
# enough for a badge (UI-R-022), without where a Still sending email is.
OUTCOME_LABELS = {
    "queued": OUTCOMES["pending"],
    "submitting": OUTCOMES["submitting"],
    "accepted": OUTCOMES["delivered"],
    "not_sent": OUTCOMES["permanent_failure"],
    "delivery_unknown": OUTCOMES["delivery_unknown"],
    "cancelled": OUTCOMES["cancelled"],
}
# What the page calls the email in its sentences ("Sends this invitation
# to …", #3227), by its slot; None is any other email.
NOUNS = {
    "initial": _("invitation"),
    "reminder": _("reminder"),
    "confirmation": _("confirmation email"),
    None: _("email"),
}
# The same, in the plural, for "Sends up to ten real Families' own
# invitations": only an invitation or reminder can be tried as real
# Families, and a translation needs the whole word, never noun + "s".
NOUNS_PLURAL = {
    "initial": _("invitations"),
    "reminder": _("reminders"),
    "confirmation": _("confirmation emails"),
    None: _("emails"),
}


# This page's own flow: its Send reloads it and its "Try this email as real
# Families" child links back to it, so arriving from either never replaces
# the page the test was opened from.
OWN_FLOW = frozenset({"campaign_mail", "campaign_mail_families"})


def _origin_key(revision_id):
    """The remembered-origin key of one email's test page in this sign-in."""
    return f"campaign-mail:{revision_id}"


def _remember_opener(request, revision_id):
    """Remember the Admin page this test page was opened from (rule 5).

    Navigation rule 5: Preview and test email returns to the page it was
    opened from, kept in the signed-in session (the store a configuration
    change's origin uses), never in the URL. Only a GET's same-origin
    Referer naming another Admin page counts; anything else keeps what this
    sign-in remembered before, so a Referer that names a non-page route or a
    page a link cannot reopen never replaces a good opener.
    """
    if request.method != "GET":
        return
    referer = urlsplit(request.headers.get("Referer", ""))
    if (referer.scheme, referer.netloc) != (request.scheme, request.get_host()):
        return
    if admin_return_path(referer.path) != referer.path:
        return
    try:
        match = resolve(referer.path)
    except Resolver404:
        return
    page = admin_navigation.PAGES.get(match.url_name)
    if (
        match.namespace == admin_navigation.NAMESPACE
        and page is not None
        and page.linkable
        and match.url_name not in OWN_FLOW
    ):
        admin_navigation.remember_origin(
            request, _origin_key(revision_id), path=referer.path
        )


def _return_link(request, revision_id):
    """``{"label", "url"}`` back to the remembered opener, or None.

    None when no opener is remembered or the breadcrumb already leads there
    (Home, Pages and emails, the email's editor): rule 3 forbids a
    hand-written back link that repeats the trail.
    """
    origin = admin_navigation.change_origin(request, _origin_key(revision_id))
    if origin is None:
        return None
    name, arguments = origin
    trail, page = {"index"}, "campaign_mail"
    while page:
        trail.add(page)
        page = admin_navigation.PAGES[page].parent
    if name in trail:
        return None
    try:
        url = reverse(f"admin:{name}", kwargs=arguments)
    except NoReverseMatch:
        return None
    return {"label": admin_navigation.PAGES[name].label, "url": url}


def _go_live_badge(templates, revision_id, done):
    """Which go-live badge the sample test's panel shows (#3227 D4).

    None outside a Testing draft (``templates`` is None); "other" when no
    invitation or reminder schedule sends this email; "done" once a sample
    test counts for Go live; otherwise "needed".
    """
    if templates is None:
        return None
    if str(revision_id) not in templates:
        return "other"
    return "done" if done else "needed"


@require_http_methods(["GET", "HEAD", "POST"])
def campaign_mail(request, campaign_id, revision_id):
    """GET never sends; POST names one exact reviewed revision and command key."""
    try:
        _closed(request, set(CampaignMailForm.base_fields))
        service = runtime()
        form = CampaignMailForm(request.POST if request.method == "POST" else None)
        if request.method == "POST" and form.is_valid():
            request_sample(
                request, service, campaign_id, revision_id, **form.cleaned_data
            )
            return _checked(
                request,
                service,
                HttpResponseRedirect(
                    reverse("admin:campaign_mail", args=[revision_id])
                ),
            )
        preview = prepare(request, service, campaign_id, revision_id)
        _remember_opener(request, revision_id)
        if request.method != "POST":
            form = CampaignMailForm(
                initial={"preview_token": signing.dumps(preview.binding(), salt=SALT)}
            )
        # The trail runs through this revision's editor, named for its email
        # (#196); the test route itself carries no kind or slot.
        slot = preview.row.template.slot
        admin_navigation.place(
            request,
            arguments={"kind": "email", "slot": slot},
            labels={"content_revision": EMAIL_LABELS.get(slot, slot)},
        )
        templates = preview.go_live_templates
        tests = recent_tests(campaign_id, preview.row, templates)
        items = [
            {**item, "label": OUTCOME_LABELS[item["state"]]} for item in tests["items"]
        ]
        shown = preview.shown
        marked_subject = shown.get("marked_subject")
        response = render(
            request,
            "stewardship/campaign-mail.html",
            {
                "campaign": preview.row.campaign,
                "form": form,
                # The page's copy, its Family values marked (#3227 D19); the
                # subject as the test's own subject line reads.
                "sample": shown
                | {
                    "subject": "[TEST] " + preview.sample.subject,
                    "marked_subject": format_html(
                        "[TEST] {}", mark_safe(marked_subject)
                    )
                    if marked_subject
                    else None,
                },
                "counts_now": preview.counts_now,
                "testing_recipient": preview.sample.recipient,
                "noun": NOUNS.get(slot, NOUNS[None]),
                "nouns": NOUNS_PLURAL.get(slot, NOUNS_PLURAL[None]),
                "go_live": _go_live_badge(templates, revision_id, tests["done"]),
                # Real chosen-Family sends exist only for a Testing draft whose
                # schedules use this template; the reason says why they
                # cannot be sent for now (#3227 D5).
                "families_url": preview.families_url,
                "families_reason": preview.families_reason,
                # A scheduled or active campaign admits a test only while mail
                # is paused, so the page says to resume it afterwards (#4146).
                "resume_after": held_since(preview.row.campaign) is not None,
                "pending": tests["pending"],
                "unknown": tests["unknown"],
                "items": items,
                # The newest test of this email, for Send's status line.
                "latest": next((item for item in items if item["current"]), None),
                "return_link": _return_link(request, revision_id),
                # Where the settled test's quiet follow-up re-reads the form
                # region in place (campaign-mail.html).
                "page_url": reverse("admin:campaign_mail", args=[revision_id]),
            },
            status=400 if request.method == "POST" else 200,
        )
        return _checked(request, service, response)
    except ObjectDoesNotExist:
        return error_response(
            LookupError("Campaign test configuration is unavailable.")
        )
    except ERRORS as error:
        return error_response(error)
