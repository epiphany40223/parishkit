"""The maintenance switch's pure rules: which routes close and what note is allowed."""

import json
import re
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string

from parishkit.automation.extract import extract
from parishkit.automation.forms import submission
from parishkit.stewardship import admin_automation
from parishkit.stewardship.accounts import family_maintenance


@pytest.mark.parametrize(
    ("path", "closed"),
    [
        ("/", True),
        ("/access/abc", True),
        ("/family/", True),
        ("/family/form", True),
        ("/family/submit", True),
        ("/family/presence", True),
        ("/family/keepalive", False),
        ("/family/logout", False),
    ],
)
def test_the_switch_closes_family_routes_but_not_the_session_endpoints(path, closed):
    """Keepalive and logout touch only the Family's own session."""
    assert family_maintenance.gates(SimpleNamespace(path_info=path)) is closed


def test_the_note_is_trimmed_bounded_and_address_free():
    """Whitespace is collapsed; overlong text and email addresses are refused."""
    assert family_maintenance.clean_message("  Back \n by   3 PM ") == "Back by 3 PM"
    assert family_maintenance.clean_message(None) == ""
    assert family_maintenance.clean_message("x" * 500) == "x" * 500
    with pytest.raises(ValueError):
        family_maintenance.clean_message("x" * 501)
    with pytest.raises(ValueError):
        family_maintenance.clean_message("Write to office@example.org")


def test_the_form_script_gets_a_clean_json_503():
    """JSON endpoints answer the form script with the note and a retry hint."""
    state = family_maintenance.MaintenanceState(closed=True, message="Back soon")
    response = family_maintenance.family_response(
        SimpleNamespace(path_info="/family/submit"), state
    )
    assert response.status_code == 503
    assert response["Retry-After"] == str(family_maintenance.RETRY_AFTER_SECONDS)
    assert response["Cache-Control"] == "no-store"
    assert json.loads(response.content) == {"maintenance": True, "message": "Back soon"}


def switch_page(closed):
    """Family portal availability's markup while open or closed."""
    return render_to_string(
        "stewardship/family-portal-maintenance.html",
        {
            "state": {"closed": closed, "since": datetime(2026, 10, 5, tzinfo=UTC)},
            "message_limit": 500,
        },
    )


def test_close_asks_first_and_reopen_does_not():
    """Close opens the shared dialog with what closing does (#3788)."""
    page = switch_page(closed=False)
    [button] = re.findall(r"<button[^>]*data-confirm-open[^>]*>", page)
    assert 'data-confirm-open="portal-close-dialog"' in button
    [dialog] = re.findall(
        r'<dialog id="portal-close-dialog".*?</dialog>', page, flags=re.DOTALL
    )
    words = " ".join(re.sub(r"<[^>]+>", " ", dialog).split())
    words = words.replace("&#x27;", "'")
    assert "Close the Family portal?" in words
    assert (
        "Families can't open or submit the form until you reopen it, and "
        "Staff's Open form stops too. Answers already submitted are safe. "
        "Closing doesn't stop email."
    ) in words
    assert "Close the portal Cancel" in words
    closed = switch_page(closed=True)
    assert "Reopen the Family portal" in closed
    assert "data-confirm-open" not in closed
    assert "portal-close-dialog" not in closed


@pytest.mark.parametrize("closed", [False, True])
def test_the_page_says_what_else_stops_and_when_a_session_ends(closed):
    """Open form and the 4-hour limit are said in both states (#3788)."""
    page = switch_page(closed)
    assert "Staff's Open form stops too" in page
    assert "after 60 minutes without activity, and 4 hours after they signed in" in page


@pytest.mark.parametrize("closed", [False, True])
def test_the_page_names_a_wait_that_a_waiting_submit_fits_in(closed):
    """A Submit may wait some 31 seconds and then save (#3753, #3956)."""
    page = switch_page(closed)
    assert "wait about a minute before changing any data" in page
    assert "10 seconds" not in page


@pytest.mark.parametrize(("closed", "name"), [(False, "close"), (True, "open")])
def test_the_command_line_names_and_posts_each_switch_as_before(closed, name):
    """``--form close`` and ``--form open`` stay, privileged, and send the action."""
    document = extract(
        switch_page(closed),
        markup=admin_automation.MARKUP,
        resolve_link=lambda href: {"page": "family_portal", "args": {}, "query": {}},
    )
    [form] = [item for item in document["forms"] if item["id"] == name]
    assert form["confirm"] == "privileged" and form["available"]
    assert submission(form, {}, yes=True)["action"] == [name]
