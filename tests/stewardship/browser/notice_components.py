"""Admin pages with every page-wide notice showing (#2663).

The page-wide notices stand at the top of the shell's page column, above
the page's own heading: the Background work and Families on the form now
counts, the "Not sure it arrived" warning and each standing banner, drawn
as the family's compact notices. ``PATH`` shows all of them to an
Administrator, ``STAFF_PATH`` what Staff see (the Testing indicator, a
closed Family portal with no link to its switch, and the background
count), and ``LONG_PATH`` an account with a long name, no notices but the
counts. ``PHONE_PATH`` and ``PHONE_REVIEW_PATH`` are the common case on a
phone (#3426): an Administrator in Testing with both counts, without and
with the "Not sure it arrived" warning for the operating mode's email.
``STILL_PATH`` with ``STILL_QUERY`` is the page a second choice of Google
account opens (#4024), and without it the same page at its own address.
"""

from datetime import timedelta

from django.template import engines

from parishkit.stewardship.accounts import go_live_banner
from parishkit.stewardship.accounts.actor_names import Actor

PATH = "/notices"
STAFF_PATH = "/notices-staff"
LONG_PATH = "/notices-long-account"
PHONE_PATH = "/notices-phone"
PHONE_REVIEW_PATH = "/notices-phone-review"
STILL_PATH = "/notices-still-signed-in"
STILL_QUERY = "?signin=unchanged"
STILL_NAME = "Smith, Ann M."
PAGE = """{% extends 'stewardship/admin-page.html' %}
{% block title %}Ministries{% endblock %}
{% block heading %}Ministries{% endblock %}
{% block content %}<p class="notice-info">The page's own notice.</p>
<p><a href="/home">Elsewhere</a></p>{% endblock %}"""
# A name with no place to break, for the sidebar's foot.
LONG_NAME = "Administratorwithaverylongname, Bartholomew-Maximilian"


def notices(now):
    """Every page-wide notice an Administrator can see, on."""
    return {
        "testing": True,
        "testing_recipient": "testing@example.org",
        "debug_in_production": True,
        "restored": True,
        "paused": True,
        "delivery_pause": {
            "inventory": {"held": 3, "submitting": 0, "unknown": 1},
            "reason": "Checking the reminder's wording",
            "since": now - timedelta(hours=2),
            "actor": Actor("Example, Pat", "pat@example.org"),
            "url": "/delivery-control",
        },
        "family_closed": True,
        "family_portal_url": "/family-portal",
        "go_live": True,
        "go_live_step": go_live_banner.step("ready", admin=True),
        "key_changes": [{"label": "Google Workspace", "url": "/integrations"}],
        "critical_count": 3,
        "critical_events": [
            {"label": "Mail delivery failed", "count": 2},
            {
                "label": "Scheduled work is running late",
                "count": 1,
                "ended_at": now - timedelta(minutes=5),
            },
        ],
        "critical_shown": "signed",
        "critical_limit": 100,
        "critical_since_day": "2054-09-29",
        "background": {"total": 1, "running": 1},
        "delivery_unknown": {
            "count": 2,
            "other": 1,
            "mode": "testing",
            "other_mode": "production",
        },
    }


def components(context, admin, now):
    """The pages, each on the Admin base (admin-page.html)."""
    template = engines["django"].from_string(PAGE)
    staff = admin | {
        "admin": False,
        "family_closed": True,
        "account": {"name": "Example, Sam", "initial": "E", "role": "Staff"},
    }
    long = admin | {
        "testing": False,
        "account": {"name": LONG_NAME, "initial": "A", "role": "Administrator"},
    }
    still = admin | {
        "presence_count": 0,
        "account": {"name": STILL_NAME, "initial": "S", "role": "Administrator"},
    }
    asked = still | {"still_signed_in": True}
    return {
        STILL_PATH: ("text/html", template.render(context | {"admin_chrome": still})),
        STILL_PATH + STILL_QUERY: (
            "text/html",
            template.render(context | {"admin_chrome": asked}),
        ),
        PATH: (
            "text/html",
            template.render(context | {"admin_chrome": admin | notices(now)}),
        ),
        STAFF_PATH: ("text/html", template.render(context | {"admin_chrome": staff})),
        LONG_PATH: ("text/html", template.render(context | {"admin_chrome": long})),
        PHONE_PATH: (
            "text/html",
            template.render(context | {"admin_chrome": admin | {"presence_count": 0}}),
        ),
        PHONE_REVIEW_PATH: (
            "text/html",
            template.render(
                context
                | {
                    "admin_chrome": admin
                    | {
                        "presence_count": 0,
                        "delivery_unknown": {
                            "count": 2,
                            "other": 0,
                            "mode": "testing",
                            "other_mode": "production",
                        },
                    }
                }
            ),
        ),
    }
