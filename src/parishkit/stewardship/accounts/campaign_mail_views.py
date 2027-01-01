"""Preview and test email: the email as Families get it, and a test of it.

While the campaign is a Testing draft the page offers one kind of test (#4168):
Choose Families opens Try this email as real Families, and the page lists
those tests, with the made-up samples sent earlier. An email no invitation or
reminder schedule sends has no test there; the page says how to see it arrive. A
live campaign whose mail is paused has the sample test instead, filled in for a
made-up Family, since no real Family's email is ever tried then.
"""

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
from .admin_editing import editable_configuration
from .authentication import runtime
from .campaign_family_test import NO_LINKS, NO_REHEARSAL, recent_tickets
from .campaign_family_test_views import listed, under_way
from .campaign_mail import (
    NOUNS,
    SALT,
    counting_email,
    prepare,
    recent_tests,
    request_sample,
    sample_refusal,
)
from .content_forms import EMAIL_LABELS
from .content_models import ContentVersion
from .content_views import earlier_refusal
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

# What a sample test that did not end well needs, by its state (mail-test-item.html).
SAMPLE_HELP = {
    "delivery_unknown": "sample_unknown",
    "not_sent": "sample_failed",
    "cancelled": "cancelled",
}


# This page's own flow: its Send reloads it and its "Try this email as real
# Families" child leads back to it, so arriving from either never replaces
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
    """What this email's test is to Go live (#3227 D4).

    None outside a Testing draft (``templates`` is None); "other" when no
    invitation or reminder schedule sends this email, which then has no test
    (#4168); "done" once a test counts for Go live; otherwise "needed". The
    last two are the badge of Send yourself a test.
    """
    if templates is None:
        return None
    if str(revision_id) not in templates:
        return "other"
    return "done" if done else "needed"


def _in_testing(service):
    """Whether the site is in Testing, where the page offers no sample test."""
    return editable_configuration(service).mode == "testing"


def _tests(preview, campaign_id):
    """``recent_tests`` of the page, its items worded; in a Testing draft with the
    tests made for real Families among them (#4168), newest first."""
    templates = preview.go_live_templates
    tests = recent_tests(campaign_id, preview.row, templates)
    items = [
        {
            **item,
            "badge": item["state"],
            "label": OUTCOME_LABELS[item["state"]],
            # A sample is not on Sent mail, so its next step is its own.
            "help": SAMPLE_HELP.get(item["state"]),
        }
        for item in tests["items"]
    ]
    if templates is None:
        return tests | {"items": items}
    families = [
        {**listed(item), "family": True}
        for item in recent_tickets(campaign_id, preview.row.configuration)
    ]
    newest = sorted(items + families, key=lambda item: item["created_at"], reverse=True)
    return {
        "pending": tests["pending"] or any(under_way(item) for item in families),
        "unknown": tests["unknown"],
        "items": newest[:25],
    }


@require_http_methods(["GET", "HEAD", "POST"])
def campaign_mail(request, campaign_id, revision_id):
    """GET never sends; POST names one exact reviewed revision and command key.

    A POST sends the sample test, which a Testing draft no longer has (#4168):
    there it is refused, naming the test the page offers.
    """
    try:
        _closed(request, set(CampaignMailForm.base_fields))
        service = runtime()
        form = CampaignMailForm(request.POST if request.method == "POST" else None)
        if request.method == "POST" and form.is_valid():
            if _in_testing(service):
                raise sample_refusal(revision_id)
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
        tests = _tests(preview, campaign_id)
        # Which email's test is the one Go live needs; None until one counts.
        tested = (
            counting_email(preview.row.configuration, campaign_id)
            if templates is not None
            else None
        )
        done = tested is not None
        reason = preview.families_reason
        # Nobody has to act on this one, so the list's own watch waits for it.
        starting = reason is not None and reason == NO_REHEARSAL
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
                "confirmation": slot == "confirmation",
                "go_live": _go_live_badge(templates, revision_id, done),
                "tested": tested,
                # Real chosen-Family sends exist only for a Testing draft whose
                # schedules use this template; the reason says why they
                # cannot be sent for now (#3227 D5).
                "families_url": preview.families_url,
                "families_reason": reason,
                "links_missing": reason is not None and reason == NO_LINKS,
                # Choose Families is the page's one primary control until a
                # test counts; then Campaign setup's Continue is (#4168).
                "test_variant": "secondary" if done else "primary",
                # A scheduled or active campaign admits a test only while mail
                # is paused, so the page says to resume it afterwards (#4146).
                "resume_after": held_since(preview.row.campaign) is not None,
                "pending": tests["pending"],
                "watched": tests["pending"] or starting,
                "unknown": tests["unknown"],
                "items": tests["items"],
                # The newest sample of this email, for Send's status line.
                "latest": next(
                    (item for item in tests["items"] if item.get("current")), None
                ),
                "return_link": _return_link(request, revision_id),
                # Where the settled test's quiet follow-up re-reads the form
                # region in place (campaign-mail.html).
                "page_url": reverse("admin:campaign_mail", args=[revision_id]),
            },
            status=400 if request.method == "POST" else 200,
        )
        return _checked(request, service, response)
    except ObjectDoesNotExist:
        # An email's earlier address says that it was changed, as its editor's (#4493).
        slot = (
            ContentVersion.objects.filter(
                campaign_id=campaign_id, kind="email", record_id=revision_id
            )
            .values_list("slot", flat=True)
            .first()
        )
        return error_response(
            earlier_refusal(
                editable_configuration(service), campaign_id, slot, revision_id
            )
            or LookupError("Campaign test configuration is unavailable.")
        )
    except ERRORS as error:
        return error_response(error)
