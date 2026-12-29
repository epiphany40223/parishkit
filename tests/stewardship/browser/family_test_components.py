"""Try this email as real Families at its real addresses, for its in-place
controls (#519 PR 7c, #3227 PR C).

Add and Remove post the page's hidden list (a check) to the page itself; a
test answers that POST from a route with one of the pages here, as the view
renders it (``ADDED_*``, ``CHOSEN_*``, ``SEND_*``). Send's answer is a
Post/Redirect/Get redirect back to the page, which a route cannot fulfil on
every engine, so the fixture server answers it (``posts``). Each page has
its own address, so one test's POST answer never stands in for another's.
Every page's header offers Find a Family, so each has its Add a Family box;
both boxes post to ``PICK_FIND``, which each test answers with a Playwright
route (``pick_answer`` for the Add a Family box's ``pick=1`` search).
"""

from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID

from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.accounts import campaign_wizard
from parishkit.stewardship.accounts.campaign_family_test_views import (
    FamilyTestConfirmForm,
    FamilyTestForm,
)
from parishkit.stewardship.help import rendering

from ..directory_samples import STAFF as VIEWER

HELP_PAGE = "/page-help/campaign-mail-families"
# The Choose and send step with nothing chosen, and a long list of earlier
# tests, so the page scrolls; Add's check is answered by a route.
CHECK = reverse("admin:campaign_mail_families", args=[UUID(int=704)])
# Send's redirect lands on SENT, a stand-in for the session's send (the
# static fixture server cannot remember one), at the same path.
SEND = reverse("admin:campaign_mail_families", args=[UUID(int=705)])
SENT = SEND + "?sent=1"
# A Send the server refuses with its error page, which has no region of
# this page.
DENIED = reverse("admin:campaign_mail_families", args=[UUID(int=706)])
# A page whose Family test is still on its way, so its tests watch
# themselves (#1586); a route answers its reads with PENDING_SETTLED.
PENDING = reverse("admin:campaign_mail_families", args=[UUID(int=707)])
PENDING_SETTLED = "/family-test-settled"
# The same in Campaign setup (#4168), whose step the settled list's quiet
# follow-up marks done: its polls see SETUP_SETTLED, the follow-up SETUP_DONE.
SETUP = reverse("admin:campaign_mail_families", args=[UUID(int=710)])
SETUP_SETTLED = f"{SETUP}?settled=1"
SETUP_DONE = f"{SETUP}?done=1"
# Choose and send with nothing chosen and few earlier tests, for the Add a
# Family box's own tests.
PICK = reverse("admin:campaign_mail_families", args=[UUID(int=708)])
PICK_FIND = "/family-test-pick/find"
# Two Families chosen, for Remove; its checks are answered with CHOSEN_ONE
# and CHOSEN_NONE.
CHOSEN = reverse("admin:campaign_mail_families", args=[UUID(int=709)])
CHOSEN_ONE = "/family-test-chosen-one"
CHOSEN_NONE = "/family-test-chosen-none"
# One chosen Family that stopped being sendable, beside a ready one.
UNSENDABLE = "/family-test-unsendable"
# Routed answers to a check on CHECK or PICK, fetched by GET from these
# addresses: the first pick_answer Family chosen, then the first two.
ADDED_ONE = "/family-test-added-one"
ADDED_TWO = "/family-test-added-two"
# The first pick_answer Family chosen, but it stopped being testable between
# the search and the check.
ADDED_BLOCKED = "/family-test-added-blocked"
# Routed answers to a check on SEND: the first two Families chosen, and
# none (Try more Families' answer).
SEND_TWO = "/family-test-send-two"
SEND_NONE = "/family-test-send-none"
RECIPIENT = "testing@example.org"


def chosen(name, duid, reason=None):
    """A chosen Family's row as the view draws it: Ready, or why not."""
    return {
        "name": name,
        "called": name,
        "duid": duid,
        "eligible": reason is None,
        "label": reason or "Ready",
        "remove": f"Remove {name}",
    }


FIRST = chosen("Example 1, Anna and Ben", 101)
SECOND = chosen("Example 2, Anna and Ben", 102)
BLOCKED = chosen(
    "Example 1, Anna and Ben", 101, "waiting for the next ParishSoft update"
)


def family_tests_page(context, admin, **values):
    """The real Try this email as real Families page, with ``values`` over a
    sample: Choose and send with one ready Family, under an annual campaign,
    so a test sets only what its state changes."""
    campaign = SimpleNamespace(
        pk=UUID(int=619),
        delivery_paused=False,
        active_configuration=SimpleNamespace(
            name="Annual campaign",
            starts_at=context["deadline"],
            ends_at=context["absolute_deadline"],
        ),
    )
    sample = {
        "admin_chrome": admin,
        "campaign": campaign,
        "email_name": "Welcome (copy 2)",
        "testing_recipient": RECIPIENT,
        "epoch_ready": True,
        "links_ready": True,
        "limit": 10,
        "available": 10,
        "families": [FIRST],
        "confirm": True,
        "sendable": True,
        "go_live": "needed",
    }
    return render_to_string(
        "stewardship/campaign-mail-families.html", context | sample | values
    )


def denied_page(context, admin):
    """The server's error page for a refused action: no region of any page."""
    return render_to_string(
        "stewardship/error.html",
        context
        | {
            "admin_chrome": admin,
            "admin": True,
            "title": "Not allowed",
            "error_messages": ["This action is not allowed."],
            "primary": ("/admin/", "Go to Home"),
        },
    )


def _items(now, count):
    """``count`` earlier tests, each Delivered, an hour apart."""
    return [
        {
            "id": UUID(int=7000 + index),
            "name": f"Earlier {index}, Pat",
            "duid": 2000 + index,
            "badge": "accepted",
            "label": "Delivered",
            "help": "delivered",
            "email": "invitation",
            "created_at": now - timedelta(hours=index),
        }
        for index in range(1, count + 1)
    ]


def _page(context, admin, address, *, families=(), earlier=24, **values):
    """``address`` in Choose and send with ``families`` chosen (ready to send
    when there are any) and ``earlier`` earlier tests.

    With the default 24 earlier tests the page is tall enough to scroll, so
    a test can wheel down to a control and see it is not sent to the top.
    """
    families = list(families)
    confirm = FamilyTestConfirmForm(initial={"preview": "signed-review"})
    return family_tests_page(
        context,
        admin,
        **(
            {
                "form": FamilyTestForm(
                    initial={"families": " ".join(str(row["duid"]) for row in families)}
                ),
                "families": families,
                "confirm": confirm if families else None,
                "sendable": bool(families),
                "unavailable": None
                if families
                else "Choose at least one Family first.",
                "items": _items(context["server_now"], earlier),
                "refresh": False,
                "refresh_url": address,
            }
            | values
        ),
    )


def _sent(context, admin, address):
    """``address`` in Open and try after a send of four tests, one in each
    state the page names (Delivered, Still sending, Not sure it arrived and
    Waiting)."""
    now = context["server_now"]
    states = (
        ("Example, Anna and Ben", "accepted", "Delivered", "delivered"),
        ("Sample, Carol", "queued", "Still sending", "sending"),
        ("Example, Ivy", "delivery_unknown", "Not sure it arrived", "unknown"),
        ("Placeholder, Dana and Eli", "waiting", "Waiting", "waiting"),
    )
    items = [
        {
            "id": UUID(int=7100 + index),
            "name": name,
            "duid": 300 + index,
            "badge": badge,
            "label": label,
            "help": help_key,
            "email": "invitation",
            "created_at": now - timedelta(minutes=2),
        }
        for index, (name, badge, label, help_key) in enumerate(states)
    ]
    return _page(
        context,
        admin,
        address,
        sent={"count": 4, "key": "sent", "revision": "sent"},
        items=items,
        available=6,
    )


# The longest name and the largest DUID the Add answer offers, for the
# layout check: Add's longest status sentence names this Family.
LONG_NAME = (
    "Featherstonehaugh-Cholmondeley, Maximiliana Theodora and Bartholomew Alexander"
)
LONG_DUID = 2**63 - 1
# Why the answer's two Families that can't be tried can't be (#3227 D8).
NO_EMAIL = (
    "ParishSoft has no email address for this Family, so it gets no campaign email"
)


def pick_answer():
    """The Add answer for any search, out of 12 matches, so it asks for more
    of the name: three Families that can be tried (one with a long name and
    the largest DUID), one with no email address and one not in the
    campaign, which say why they can't be tried in place of Add."""
    rows = [
        {
            "family_id": str(UUID(int=index)),
            "display_name": f"Example {index}, Anna and Ben",
            "family_duid": 100 + index,
            "envelope": str(500 + index),
            "reason": None,
        }
        for index in (1, 2)
    ] + [
        {
            "family_id": str(UUID(int=3)),
            "display_name": LONG_NAME,
            "family_duid": LONG_DUID,
            "envelope": None,
            "reason": None,
        },
        {
            "family_id": str(UUID(int=4)),
            "display_name": "Example, Frank",
            "family_duid": 104,
            "envelope": "504",
            "reason": NO_EMAIL,
        },
        {
            "family_id": None,
            "display_name": "Newcomer",
            "family_duid": 199,
            "envelope": None,
            "reason": "not part of this campaign",
        },
    ]
    return render_to_string(
        "stewardship/find-family-pick-results.html",
        {"rows": rows, "total": 12, "more": True, "search": "examp"},
    )


def one_answer(index=1):
    """The Add answer for a search only Example ``index`` matches."""
    return render_to_string(
        "stewardship/find-family-pick-results.html",
        {
            "rows": [
                {
                    "family_id": str(UUID(int=index)),
                    "display_name": f"Example {index}, Anna and Ben",
                    "family_duid": 100 + index,
                    "envelope": str(500 + index),
                    "reason": None,
                }
            ],
            "total": 1,
            "more": False,
            "search": f"example {index}",
        },
    )


def header_answer():
    """The header box's own answer: one Family, linked to its Timeline."""
    return render_to_string(
        "stewardship/find-family-results.html",
        {
            "rows": [
                {
                    "family_id": str(UUID(int=1)),
                    "display_name": "Example 1, Anna and Ben",
                    "family_duid": 101,
                    "envelope": "501",
                }
            ],
            "total": 1,
            "more": False,
            "search": "examp",
            "campaign_id": UUID(int=619),
            "directory_url": "/family-test-pick/directory",
            "csrf_token": "a" * 64,
            # The viewer may open each Family's Timeline (#1570's link).
            "request": VIEWER,
        },
    )


def _setup(context, admin, address, *, done):
    """``SETUP`` after a send in Campaign setup, its one test on its way or
    (``done``) delivered, which completes Preview and test email."""
    keys = [step.key for step in campaign_wizard.PAGES]
    completed = set(keys[: keys.index("mail_test")]) | (
        {"mail_test"} if done else set()
    )
    wizard = campaign_wizard.build(
        True, "mail_test", done=completed, mail_test_url="/setup-mail-test", sub=True
    )
    (item,) = _items(context["server_now"], 1)
    if not done:
        item |= {"badge": "queued", "label": "Still sending", "help": "sending"}
    return _page(
        context,
        admin | {"campaign_wizard": wizard},
        address,
        sent={"count": 1, "key": "sent", "revision": "sent"},
        items=[item | {"counts": done}],
        refresh=not done,
        go_live="done" if done else "needed",
        tested="invitation" if done else None,
    )


def components(context, admin):
    """Each page as first shown, and the answers the tests route to it."""
    # The header offers Find a Family, so every page has its Add a Family box.
    picker = admin | {"find_family": {"url": PICK_FIND}}
    blocked = chosen(LONG_NAME, LONG_DUID, "waiting for the next ParishSoft update")
    pages = {
        CHECK: _page(context, picker, CHECK),
        ADDED_ONE: _page(context, picker, CHECK, families=[FIRST]),
        ADDED_TWO: _page(context, picker, CHECK, families=[FIRST, SECOND]),
        ADDED_BLOCKED: _page(
            context,
            picker,
            CHECK,
            families=[BLOCKED],
            sendable=False,
            unavailable="Remove the Families marked Can't be tried, then send.",
        ),
        CHOSEN: _page(context, picker, CHOSEN, families=[FIRST, SECOND]),
        CHOSEN_ONE: _page(context, picker, CHOSEN, families=[SECOND]),
        CHOSEN_NONE: _page(context, picker, CHOSEN),
        UNSENDABLE: _page(
            context,
            picker,
            UNSENDABLE,
            families=[FIRST, blocked],
            sendable=False,
            unavailable="Remove the Families marked Can't be tried, then send.",
            available=3,
            earlier=2,
        ),
        SEND: _page(context, picker, SEND, families=[FIRST]),
        # Its own signed review, so a test can tell which list Send sent.
        SEND_TWO: _page(
            context,
            picker,
            SEND,
            families=[FIRST, SECOND],
            confirm=FamilyTestConfirmForm(initial={"preview": "signed-review-two"}),
        ),
        SEND_NONE: _page(context, picker, SEND),
        SENT: _sent(context, picker, SEND),
        DENIED: _page(context, picker, DENIED, families=[FIRST]),
        PENDING: _page(context, picker, PENDING, refresh=True),
        PENDING_SETTLED: _page(context, picker, PENDING),
        SETUP: _setup(context, picker, SETUP, done=False),
        SETUP_SETTLED: _setup(context, picker, SETUP_DONE, done=True),
        SETUP_DONE: _setup(context, picker, SETUP_DONE, done=True),
        PICK: _page(context, picker, PICK, earlier=2),
        # #3196: the page drawn with its Help control, which opens the
        # pages-and-emails topic at Try this email as real Families.
        HELP_PAGE: _page(
            context,
            picker | {"page_help": rendering.topic_url("pages-and-emails", "chosen")},
            PICK,
            earlier=2,
        ),
    }
    return {path: ("text/html", body) for path, body in pages.items()}


def posts(context, admin):
    """The fixture server's answers to Send: SEND redirects back to the page
    in its Open and try step, and DENIED is refused with the error page."""
    return {
        SEND: (303, SENT, ""),
        DENIED: (403, None, denied_page(context, admin)),
    }
