"""Preview and test email's Send sample test, in place (#519).

The page is served at its real address. The fixture server answers Send's
POST as its view does: a Post/Redirect/Get redirect back to the page, here
with a query (``SENT``) so a test can answer that page's own polls
(live-status-v1.js re-reads the address it is on) with the settled list
(``SETTLED``) without touching the redirect it follows. The settled list's
quiet follow-up re-reads ``DONE``, the page once the test was accepted,
which offers Send again and reads Done for go-live (#3227).

A second email's Send is refused with the view's fixed 409 error page.

``WIZARD`` is the same page in Campaign setup (#1583), its step not done
and no test sent yet. Send answers with ``WIZARD_SENT`` (the test queued,
the step still not done), whose polls a test answers with
``WIZARD_SETTLED`` (accepted); its quiet follow-up re-reads
``WIZARD_DONE``, the page with the step completed and Continue offered.
"""

from datetime import timedelta
from uuid import UUID

from django.core import signing
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.safestring import mark_safe

from parishkit.stewardship.accounts import campaign_wizard
from parishkit.stewardship.accounts.campaign_mail import SALT
from parishkit.stewardship.accounts.campaign_mail_views import (
    NOUNS,
    NOUNS_PLURAL,
    OUTCOME_LABELS,
    CampaignMailForm,
)
from parishkit.stewardship.accounts.content_forms import default_values, sample_render
from parishkit.stewardship.help import rendering

from ..campaign_factory import campaign

PAGE = reverse("admin:campaign_mail", args=[UUID(int=5401)])
FAMILIES = reverse("admin:campaign_mail_families", args=[UUID(int=5401)])
SENT = f"{PAGE}?sent=1"
SETTLED = f"{PAGE}?settled=1"
DONE = f"{PAGE}?done=1"
REFUSED = reverse("admin:campaign_mail", args=[UUID(int=5402)])
WIZARD = reverse("admin:campaign_mail", args=[UUID(int=5403)])
WIZARD_SENT = f"{WIZARD}?sent=1"
WIZARD_SETTLED = f"{WIZARD}?settled=1"
WIZARD_DONE = f"{WIZARD}?done=1"
# #3196: the page drawn with its Help control.
HELP_PAGE = "/page-help/campaign-mail"
# Campaign setup's steps before Preview and test email, all completed.
KEYS = [step.key for step in campaign_wizard.PAGES]
EARLIER_STEPS = set(KEYS[: KEYS.index("mail_test")])


def sample():
    """The default invitation as the page draws it: a made-up Family's,
    its Family values marked (#3227 D19), with the TEST subject."""
    values = campaign()["values"]
    shown = sample_render(
        # The default invitation with a Family value in its subject, so the
        # subject's highlight is drawn too (#3291).
        default_values("email", "initial", campaign_id=campaign()["id"])
        | {"subject": "{{ family_name }}, please respond"},
        parish={"name": "St. Example Parish"},
        campaign=values,
        mark=True,
    )
    return shown | {
        "subject": "[TEST] " + shown["subject"],
        "marked_subject": mark_safe("[TEST] " + shown["marked_subject"]),
    }


def components(context, admin):
    """The test page before a send, while the new test is on its way, once
    it was accepted, and the page whose Send is refused."""
    now = context["server_now"]
    page = context | {"admin_chrome": admin}
    # An accepted test from before the last change: it does not count.
    earlier = {
        "id": UUID(int=5410),
        "state": "accepted",
        "label": OUTCOME_LABELS["accepted"],
        "created_at": now - timedelta(days=1),
        "current": False,
        "why": "changed",
    }
    shown = sample()

    def mail(address, *, pending=False, latest=None, wizard=None, helped=False):
        """The test page drawn as the view draws it, with ``latest`` (a test
        state) as the newest test above the
        earlier accepted one. ``wizard``
        (whether the step is done) draws it in Campaign setup, with no
        earlier test. An accepted ``latest`` counts, so the go-live badge
        reads Done for go-live; before it, Needed to go live (#3227).
        ``helped`` draws its Help control (#3196)."""
        items = [earlier] if wizard is None else []
        if latest:
            items = [
                {
                    "id": UUID(int=5411),
                    "state": latest,
                    "label": OUTCOME_LABELS[latest],
                    "created_at": now,
                    "current": True,
                    "counts": latest == "accepted",
                },
                earlier,
            ]
        chrome = {}
        if helped:
            address = rendering.topic_url("pages-and-emails", "test")
            chrome = {"admin_chrome": admin | {"page_help": address}}
        if wizard is not None:
            done = EARLIER_STEPS | ({"mail_test"} if wizard else set())
            chrome = {
                "admin_chrome": admin
                | {
                    "campaign_wizard": campaign_wizard.build(
                        True, "mail_test", done=done, mail_test_url=WIZARD
                    )
                }
            }
        return render_to_string(
            "stewardship/campaign-mail.html",
            page
            | chrome
            | {
                "campaign": {"active_configuration": {"name": "Annual"}},
                "form": CampaignMailForm(
                    initial={"preview_token": signing.dumps({"n": 1}, salt=SALT)}
                ),
                "sample": shown,
                "noun": NOUNS["initial"],
                "nouns": NOUNS_PLURAL["initial"],
                "testing_recipient": "testing@example.org",
                "go_live": "done" if latest == "accepted" else "needed",
                "families_url": FAMILIES,
                "pending": pending,
                "unknown": False,
                "items": items,
                "latest": items[0] if items and items[0]["current"] else None,
                "page_url": address,
            },
        )

    responses = {
        PAGE: mail(PAGE, latest=None),
        HELP_PAGE: mail(PAGE, latest=None, helped=True),
        # The pending page names its own address as its poll address, so a
        # test can answer its polls (see the module docstring).
        SENT: mail(SENT, pending=True, latest="queued"),
        # Polls see the accepted test; the follow-up's re-read (DONE) then
        # redraws Send, its status line and the go-live badge (#3227).
        SETTLED: mail(DONE, latest="accepted"),
        DONE: mail(DONE, latest="accepted"),
        REFUSED: mail(REFUSED),
        WIZARD: mail(WIZARD, wizard=False),
        WIZARD_SENT: mail(WIZARD_SENT, pending=True, latest="queued", wizard=False),
        # Polls see the accepted test, but the list is all a poll swaps in;
        # only the follow-up's re-read (WIZARD_DONE) redraws the action row.
        WIZARD_SETTLED: mail(WIZARD_DONE, latest="accepted", wizard=True),
        WIZARD_DONE: mail(WIZARD_DONE, latest="accepted", wizard=True),
    }
    return {path: ("text/html", html) for path, html in responses.items()}


def posts(context, admin):
    """The fixture server's answers: Send's redirect back to the page, and
    the refused email's 409 error page."""
    refused = render_to_string(
        "stewardship/error.html",
        context
        | {
            "admin_chrome": admin,
            "admin": True,
            "title": "This page is out of date",
            "error_messages": ["Reload the page and try again."],
            "home": "/admin/",
            "home_label": "Administration home",
        },
    )
    return {
        PAGE: (303, SENT, ""),
        REFUSED: (409, None, refused),
        WIZARD: (303, WIZARD_SENT, ""),
    }
