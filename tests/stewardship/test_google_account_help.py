"""The shared Google Account guidance and the never-signed-in count (#1593)."""

from pathlib import Path

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship import help as stewardship_help
from parishkit.stewardship.accounts import google_account_help
from parishkit.stewardship.accounts.user_views import never_signed_in


def test_the_login_page_is_only_the_button_and_the_family_portal_link():
    """The sign-in page carries no Google Account guidance (#2115).

    The not-authorized page, where a refused leader lands, has its own
    wording, and the Users help topic repeats the guidance; the sign-in page
    keeps the heading, the Sign in with Google button and the Family campaign
    portal link.
    """
    html = render_to_string("stewardship/login.html", {})
    assert str(google_account_help.WHICH_ADDRESS) not in html
    assert "Use your authorized Google account" not in html
    assert "Sign in with Google" in html
    assert '<a href="/">Family campaign portal</a>' in html


def test_the_users_topic_repeats_which_address_word_for_word():
    """For an Administrator to pass on: the Users help topic holds what the
    Users page's About panel drew until #3196 (#1593, #2115). Whom to ask is
    in its own words, since "parish staff member" stays lower case only
    where the reader may hold no role (test_admin_wording.py)."""
    topic = Path(stewardship_help.__file__).with_name("en") / "users.md"
    text = " ".join(topic.read_text(encoding="utf-8").split())
    assert str(google_account_help.WHICH_ADDRESS) in text


@pytest.mark.parametrize(
    ("leaders", "staff", "words"),
    [
        (2, 1, "2 Ministry leaders and 1 Staff user have never signed in."),
        (1, 3, "1 Ministry leader and 3 Staff users have never signed in."),
        (1, 0, "1 Ministry leader has never signed in."),
        (2, 0, "2 Ministry leaders have never signed in."),
        (0, 1, "1 Staff user has never signed in."),
        (0, 2, "2 Staff users have never signed in."),
        (0, 0, "Every Ministry leader and Staff user has signed in."),
    ],
)
def test_never_signed_in_names_the_leaders_and_staff_without_a_sign_in(
    leaders, staff, words
):
    """Both can be stuck without a Google Account (#4227); Administrators, and
    those who signed in, are not counted."""
    signed = "2026-10-01T12:00:00Z"
    rows = [
        *[{"role": "ministry_leader", "last_login": None}] * leaders,
        *[{"role": "staff", "last_login": None}] * staff,
        {"role": "ministry_leader", "last_login": signed},
        {"role": "staff", "last_login": signed},
        {"role": "administrator", "last_login": None},
    ]
    assert str(never_signed_in(rows)) == words
    # With Administrators alone there is nobody to say it of.
    assert never_signed_in(rows[-1:]) is None
