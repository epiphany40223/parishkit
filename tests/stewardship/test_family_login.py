"""The Family sign-in page, the availability page and the campaign-local
submission time."""

from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.responses import availability
from parishkit.stewardship.web.presentation import parish_instant


def _service(monkeypatch, modules, name=""):
    """A stand-in configuration whose current campaign has ``modules``."""
    campaign = (
        None
        if modules is None
        else SimpleNamespace(
            active_configuration=SimpleNamespace(name=name, values={"modules": modules})
        )
    )
    monkeypatch.setattr(
        availability,
        "coherent_configuration",
        lambda store: SimpleNamespace(current_campaign=campaign),
    )
    return SimpleNamespace(store=object())


@pytest.mark.parametrize(
    "modules,title",
    [
        (["ministry"], "Family stewardship sign-in"),
        (["financial"], "Family stewardship sign-in"),
        (["financial", "ministry"], "Family stewardship sign-in"),
        (["census"], "Family census sign-in"),
        (["census", "ministry"], "Family stewardship and census sign-in"),
        (["census", "financial", "ministry"], "Family stewardship and census sign-in"),
        (None, "Family sign-in"),
    ],
)
def test_login_title_follows_campaign_modules(monkeypatch, modules, title):
    """An unnamed campaign's title says what it collects."""
    assert availability.family_login_title(_service(monkeypatch, modules)) == title


def test_login_title_uses_the_campaign_name(monkeypatch):
    """A named campaign titles the sign-in page "<campaign name> sign-in"."""
    service = _service(monkeypatch, ["financial"], name="Stewardship 2027")
    assert availability.family_login_title(service) == "Stewardship 2027 sign-in"


def test_sign_in_page_says_sign_in_and_where_the_code_is():
    """Family pages say "sign-in", never "login", and a Family that can't
    find its code is told where it is (#3089), also one that got a letter and
    no email (#4383)."""
    page = render_to_string("stewardship/family-login.html")
    assert "<h1>Family sign-in</h1>" in page
    assert "login" not in page.replace("family-login-v1.js", "").lower()
    assert "Can't find your code? It's in your invitation email or letter." in page
    assert "The email's link works too." in page
    assert ">8 letters, no numbers</p>" in page
    # Heard in the field too, since the line comes after Continue.
    assert 'aria-describedby="family-code-help family-code-where"' in page
    assert '<p class="help" id="family-code-where">Can' in page
    # What the browser adds to its own message, and no correction (#4048).
    title = "8 letters, no numbers"
    assert f'title="{title}"' in page and 'autocorrect="off"' in page


def _availability(content="", **flags):
    """The availability page for one state, with its notice's words."""
    return render_to_string(
        "stewardship/family-unavailable.html",
        {
            "availability_message": "Notice words.",
            "availability_content": content,
            "availability_ended": flags.get("ended", False),
            "availability_opens": flags.get("opens", False),
        },
    )


def test_ended_page_says_once_that_the_campaign_is_over():
    """The heading says it; the notice stands in only for missing parish
    content (#3089), and the page has no Check again."""
    page = _availability("<p>Thank you.</p>", ended=True)
    assert "<h1>Sorry, the campaign is over</h1>" in page
    assert "Notice words." not in page and "Thank you." in page
    assert "Check again" not in page
    assert "Notice words." in _availability(ended=True)


def test_before_start_page_states_the_date_once():
    """The heading says the campaign hasn't opened; the parish's "Before the
    campaign" content (whose default names the date) replaces the dated
    notice, which stands in only when that content is empty (#3089). Check
    again stays either way."""
    page = _availability("<p>Parish words.</p>", opens=True)
    assert "<h1>This campaign hasn't opened yet</h1>" in page
    assert "Notice words." not in page and "Parish words." in page
    assert "Check again" in page
    page = _availability(opens=True)
    assert "Notice words." in page and "Check again" in page


def test_other_not_open_pages_keep_their_notice():
    """With no parish content, the page says plainly that the form isn't
    open, shows its notice and offers Check again (#3089)."""
    page = _availability()
    assert "<h1>The form isn't open right now</h1>" in page
    assert "Campaign availability" not in page
    assert "Notice words." in page and "Check again" in page


def _lifecycle(monkeypatch, now, name="2055 Stewardship Renewal", state="active"):
    """``unavailable_page`` for a stand-in Production campaign open in
    January 2055, read at ``now``, with no parish content and no database
    (a Testing draft has no before-start page, #3143)."""
    definition = SimpleNamespace(
        name=name,
        configuration_id=1,
        start_date=date(2055, 1, 5),
        starts_at=datetime(2055, 1, 5, 5, tzinfo=UTC),
        ends_at=datetime(2055, 3, 1, 5, tzinfo=UTC),
    )
    campaign = SimpleNamespace(state=state, active_configuration=definition)
    configuration = SimpleNamespace(
        mode="production",
        current_campaign=campaign,
        active_configuration=SimpleNamespace(parish=None),
    )
    monkeypatch.setattr(
        availability, "coherent_configuration", lambda store: configuration
    )
    monkeypatch.setattr(availability, "_now", lambda: now)
    monkeypatch.setattr(availability, "public_substitutions", lambda *args: {})
    monkeypatch.setattr(availability, "render_pages", lambda *args: {})
    return availability.unavailable_page(SimpleNamespace(store=object()))


@pytest.mark.parametrize(
    "name,called", [("2055 Stewardship Renewal", None), ("", "The campaign")]
)
def test_lifecycle_notices_name_the_campaign(monkeypatch, name, called):
    """Before the start the notice names the campaign and its civil opening
    date, with no time zone; after the end it says the campaign has ended. A
    campaign without a name is "The campaign" (#3089)."""
    called = called or name
    before = _lifecycle(monkeypatch, datetime(2055, 1, 1, tzinfo=UTC), name)
    assert before.message == f"{called} opens on January 5, 2055."
    assert before.opens and not before.ended and before.content == ""
    after = _lifecycle(monkeypatch, datetime(2055, 3, 2, tzinfo=UTC), name)
    assert after.message == f"{called} has ended."
    assert after.ended and not after.opens
    closed = _lifecycle(monkeypatch, datetime(2055, 2, 1, tzinfo=UTC), name, "closed")
    assert closed.message == f"{called} has ended." and closed.ended


@pytest.mark.parametrize(
    "instant,timezone,text",
    [
        (
            datetime(2026, 9, 28, 11, 15, tzinfo=UTC),
            "America/New_York",
            "September 28, 2026 at 7:15 AM EDT",
        ),
        (
            datetime(2026, 12, 1, 0, 5, tzinfo=UTC),
            "US/Eastern",
            "November 30, 2026 at 7:05 PM EST",
        ),
        (
            datetime(2026, 9, 28, 12, 0, tzinfo=UTC),
            "UTC",
            "September 28, 2026 at 12:00 PM UTC",
        ),
    ],
)
def test_parish_instant_uses_the_campaign_time_zone(instant, timezone, text):
    """Every viewer sees the same campaign-local wall-clock time."""
    assert parish_instant(instant, timezone) == text
