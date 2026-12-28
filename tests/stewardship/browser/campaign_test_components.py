"""Preview and test email at its real addresses (#519, #3227, #4168).

``PAGE`` is a live campaign's page while its mail is paused, which offers the sample
test. The fixture server answers Send's POST as its view does: a Post/Redirect/Get
redirect back to the page, here with a query (``SENT``) so a test can answer that
page's own polls (live-status-v1.js re-reads the address it is on) with the settled
list (``SETTLED``) without touching the redirect it follows. The settled list's
quiet follow-up re-reads ``DONE``, the page once the test was accepted, which offers
Send again. A second email's Send is refused with the view's fixed 409 error page.

``TESTING`` is a Testing draft's page, whose one test is Choose Families to try
(#4168); ``COUNTED`` the same once a test counts, ``BLOCKED`` while none can be sent,
and ``STARTING`` while the campaign is still being made ready for tests, which the
list's watch waits for (``READY`` answers it). ``CONFIRMATION`` is the confirmation
email's page, which has no test.

``WIZARD`` is the Testing page in Campaign setup (#1583), as a leader finds it who
comes back while the first test is still sending: its step is not done. A test
answers its polls with ``WIZARD_SETTLED`` (delivered); its quiet follow-up re-reads
``WIZARD_DONE``, the page with the step completed and Continue offered.
"""

from datetime import timedelta
from uuid import UUID

from django.core import signing
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.safestring import mark_safe

from parishkit.stewardship.accounts import campaign_wizard
from parishkit.stewardship.accounts.campaign_family_test import (
    NO_LINKS,
    NO_REHEARSAL,
)
from parishkit.stewardship.accounts.campaign_mail import SALT
from parishkit.stewardship.accounts.campaign_mail_views import (
    NOUNS,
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
TESTING = reverse("admin:campaign_mail", args=[UUID(int=5404)])
COUNTED = reverse("admin:campaign_mail", args=[UUID(int=5405)])
BLOCKED = reverse("admin:campaign_mail", args=[UUID(int=5406)])
STARTING = reverse("admin:campaign_mail", args=[UUID(int=5408)])
READY = f"{STARTING}?ready=1"
CONFIRMATION = reverse("admin:campaign_mail", args=[UUID(int=5407)])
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
    """Each page as first shown, and the answers the tests route to it."""
    now = context["server_now"]
    page = context | {"admin_chrome": admin}
    shown = sample()

    def draw(address, chrome, values):
        """The test page drawn as the view draws it, with ``values`` over an
        invitation's."""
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
                "testing_recipient": "testing@example.org",
                "unknown": False,
                "page_url": address,
            }
            | values,
        )

    # An accepted sample from before the last change.
    earlier = {
        "id": UUID(int=5410),
        "state": "accepted",
        "badge": "accepted",
        "label": OUTCOME_LABELS["accepted"],
        "created_at": now - timedelta(days=1),
        "current": False,
        "email": NOUNS["initial"],
    }

    def mail(address, *, pending=False, latest=None):
        """The paused live page, with ``latest`` (a test state) as the newest
        sample test above the earlier accepted one."""
        items = [earlier]
        if latest:
            items = [
                {
                    "id": UUID(int=5411),
                    "state": latest,
                    "label": OUTCOME_LABELS[latest],
                    "created_at": now,
                    "current": True,
                    "email": NOUNS["initial"],
                },
                earlier,
            ]
        return draw(
            address,
            {},
            {
                "go_live": None,
                "resume_after": True,
                "pending": pending,
                "items": items,
                "latest": items[0] if latest else None,
            },
        )

    def testing(address, *, test=None, wizard=None, helped=False, **values):
        """A Testing draft's page, with ``test`` ("queued" or "accepted") as its
        newest real Family's test above an earlier one that no longer counts. An
        accepted one counts, so the badge reads Done for go-live; before it, Needed
        to go live. ``wizard`` (whether the step is done) draws it in Campaign
        setup, and ``helped`` its Help control (#3196)."""
        items = [
            earlier | {"why": "changed"},
        ]
        if test:
            items.insert(
                0,
                {
                    "id": UUID(int=5412),
                    "family": True,
                    "name": "Example, Anna and Ben",
                    "duid": 101,
                    "badge": test,
                    "label": OUTCOME_LABELS[test],
                    "help": "delivered" if test == "accepted" else "sending",
                    "created_at": now,
                    "counts": test == "accepted",
                    "email": NOUNS["initial"],
                },
            )
        chrome = {}
        if helped:
            help_url = rendering.topic_url("pages-and-emails", "test")
            chrome = {"admin_chrome": admin | {"page_help": help_url}}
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
        counts = test == "accepted"
        return draw(
            address,
            chrome,
            {
                "go_live": "done" if counts else "needed",
                "tested": NOUNS["initial"] if counts else None,
                "families_url": FAMILIES,
                "test_variant": "secondary" if counts else "primary",
                "watched": test == "queued",
                "items": items,
            }
            | values,
        )

    responses = {
        PAGE: mail(PAGE),
        HELP_PAGE: testing(PAGE, helped=True),
        # The pending page names its own address as its poll address, so a
        # test can answer its polls (see the module docstring).
        SENT: mail(SENT, pending=True, latest="queued"),
        # Polls see the accepted test; the follow-up's re-read (DONE) then
        # redraws Send and its status line.
        SETTLED: mail(DONE, latest="accepted"),
        DONE: mail(DONE, latest="accepted"),
        REFUSED: mail(REFUSED),
        TESTING: testing(TESTING),
        COUNTED: testing(COUNTED, test="accepted"),
        BLOCKED: testing(
            BLOCKED, families_reason=NO_LINKS, links_missing=True, items=[]
        ),
        # Nobody has to act: the list waits, and then the button is redrawn.
        STARTING: testing(
            STARTING, families_reason=NO_REHEARSAL, watched=True, items=[]
        ),
        READY: testing(READY, items=[]),
        CONFIRMATION: testing(
            CONFIRMATION,
            go_live="other",
            confirmation=True,
            noun=NOUNS["confirmation"],
            items=[],
        ),
        WIZARD: testing(WIZARD, test="queued", wizard=False),
        # Polls see the delivered test, but the list is all a poll swaps in;
        # only the follow-up's re-read (WIZARD_DONE) redraws the action row.
        WIZARD_SETTLED: testing(WIZARD_DONE, test="accepted", wizard=True),
        WIZARD_DONE: testing(WIZARD_DONE, test="accepted", wizard=True),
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
            "primary": ("/admin/", "Go to Home"),
        },
    )
    return {
        PAGE: (303, SENT, ""),
        REFUSED: (409, None, refused),
    }
