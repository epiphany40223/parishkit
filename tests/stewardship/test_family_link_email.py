"""Send to the Testing recipient's control, review and dialog (#3235).

The send itself is Try this email as real Families', tested with it; the
roles, states and allowance are proved on PostgreSQL in
test_family_link_email_postgresql.py.
"""

import re
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.accounts import campaign_family_test as service
from parishkit.stewardship.accounts import family_link_email_views as views
from parishkit.stewardship.accounts.campaign_family_test import FamilyChoice
from parishkit.stewardship.reports.directories import DirectoryQuery
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.refusals import (
    UserFacingDenied,
    UserFacingStale,
    expired_preview,
    refusal_text,
)

from .test_directories import _table
from .test_timelines import render
from .timeline_samples import FAMILY, TIMELINE

TEMPLATES = Path(service.__file__).parent / "templates/stewardship"
CONTROL = "stewardship/components/family-link-email.html"
REVIEW = "stewardship/family-link-email-review.html"
LABEL = "Send to the Testing recipient"
WAITING = "Can't be sent: waiting for the next ParishSoft update."
ROW = str(UUID(int=81))


def control(**values):
    """The control as a page includes it, for one Family."""
    return render_to_string(CONTROL, {"family_id": ROW, "name": "Adams, Ann"} | values)


def review(**values):
    """The dialog's review of one Family's email."""
    return render_to_string(
        REVIEW,
        {
            "family": FamilyChoice(1234, UUID(int=81), "eligible", "Adams <Ann>"),
            "testing_recipient": "tests@example.org",
            "preview": "signed",
            "unavailable": None,
        }
        | values,
    )


def test_the_control_opens_the_review_and_reserves_its_own_status_line():
    """One small form, which posts only the Family's opaque record id."""
    text = control(reason=None)
    assert f'action="{reverse("admin:family_link_email")}"' in text
    assert 'data-review-open="family-link-email-dialog"' in text
    line = f"family-link-email-status-{ROW}"
    assert f'data-review-outcome="{line}"' in text
    assert re.search(rf'<p class="review-outcome" id="{line}" role="status"', text)
    names = re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', text)
    assert names == [("action", "preview"), ("family", ROW)]
    assert '<span class="visually-hidden"> for Adams, Ann</span>' in text
    assert "None" not in control(reason=None, name=None)


def test_an_unavailable_control_stays_focusable_with_its_reason():
    """UI-R-013: greyed, described by its reason in words, with no form."""
    text = control(reason=WAITING)
    assert "<form" not in text and 'aria-disabled="true"' in text
    assert " disabled" not in text
    reason = f"family-link-email-reason-{ROW}"
    assert f'aria-describedby="{reason}"' in text
    assert re.search(rf'id="{reason}">[^<]*waiting for the next ParishSoft', text)


def test_the_review_names_the_family_and_the_address_it_goes_to():
    """The dialog says who receives it, and its Send is a privileged action."""
    text = " ".join(review().split())
    # The first line, on its own, and heard as the dialog opens.
    first = "<strong>Nothing goes to the Family.</strong>"
    assert f'<p id="family-link-email-nothing">{first}</p>' in text
    assert (
        '<p id="family-link-email-summary">The invitation for '
        "<strong>Adams &lt;Ann&gt;</strong> goes to "
        "<strong>tests@example.org</strong>.</p>"
    ) in text
    assert "The Family code in it is real and keeps working after go-live" in text
    assert "sign-in code" not in text
    # It is the test that going live needs, like any other (#4168).
    assert "Once delivered, it counts as the test that going live needs" in text
    assert 'data-review-accept="Send 1 test email"' in text
    assert 'data-review-done="Test email requested at {time}. Look in the ' in text
    assert 'data-pk-confirm="privileged"' in text
    assert 'name="preview" value="signed" data-review-preview' in text


def test_an_unavailable_review_holds_nothing_to_confirm():
    """With a reason there is no signed review and no Apply form at all."""
    text = review(preview=None, unavailable="Ten Family tests are on their way.")
    assert "<p data-review-unavailable>Ten Family tests" in text
    assert "<form" not in text and "data-review-preview" not in text


def test_a_family_without_a_name_is_named_by_its_duid():
    """A Family ParishSoft no longer names is still told apart."""
    text = review(family=FamilyChoice(1234, None, "ineligible"))
    assert "The invitation for Family DUID 1234 goes to" in " ".join(text.split())


def test_the_timeline_draws_it_only_where_it_is_offered():
    """None (a role or state without the send) draws neither button nor dialog."""
    without = render(TIMELINE)
    assert LABEL not in without and "family-link-email" not in without
    offered = render(TIMELINE, link_email={1234: None})
    assert f'id="family-link-email-{FAMILY}"' in offered
    assert offered.count('<dialog id="family-link-email-dialog"') == 1
    # The dialog stands outside every region a redraw replaces (UI-R-010).
    assert offered.index("<dialog id=") > offered.index('id="timeline-events"')
    waiting = render(TIMELINE, link_email={1234: WAITING})
    assert f'id="family-link-email-{FAMILY}"' not in waiting
    assert f'id="family-link-email-reason-{FAMILY}"' in waiting


@pytest.mark.parametrize("page", ["directory.html", "timeline-panel.html"])
def test_each_page_with_the_control_includes_its_one_dialog(page):
    """The control's form names a dialog; both pages draw it, once, and name
    an element of theirs that takes focus should the button be gone."""
    source = (TEMPLATES / page).read_text(encoding="utf-8")
    include = 'components/family-link-email-dialog.html" with fallback="'
    assert source.count("components/family-link-email-dialog.html") == 1
    fallback = source.split(include)[1].split('"')[0]
    assert re.search(rf'id="{fallback}" tabindex="(0|-1)"', source)


@pytest.mark.parametrize("dialog", [False, True])
def test_the_directory_keeps_a_line_for_a_result_whose_row_was_redrawn(dialog):
    """The dialog's own line stands outside the table's region, and the
    dialog is there before any row offers the button."""
    html = render_to_string(
        "stewardship/directory.html",
        {
            "campaign_id": UUID(int=80),
            "metadata": {"source_generation": 1},
            "total": 0,
            "table": _table([]),
            "query": DirectoryQuery(),
            "link_email_dialog": dialog,
        },
    )
    assert ('<dialog id="family-link-email-dialog"' in html) is dialog
    assert ('id="directory-outcome"' in html) is dialog
    if dialog:
        assert 'data-confirm-fallback="directory-results"' in html
        assert 'data-review-outcome="directory-outcome"' in html
        # Before the region a filter redraws, never in it.
        assert html.index('id="directory-outcome"') < html.index("data-table-region>")


@pytest.mark.parametrize("offered", [False, True])
def test_the_testing_notice_says_where_the_button_is(offered):
    """It is inside closed Contact details, which nothing else on the page
    says; the link to the page for several Families stays."""
    html = render_to_string(
        "stewardship/directory.html",
        {
            "campaign_id": UUID(int=80),
            "metadata": {"source_generation": 1},
            "total": 0,
            "testing_codes": True,
            "testing_codes_administrator": True,
            "family_test_url": "/admin/test-send/",
            "table": _table([]),
            "query": DirectoryQuery(),
            "link_email": offered,
        },
    ).replace("&#x27;", "'")
    assert (f"open a Family's Contact details and choose {LABEL}." in html) is offered
    assert ("send yourself a test invitation" in html) is not offered
    assert '<a href="/admin/test-send/">' in html


def test_no_reason_is_asked_for_without_a_campaign_or_an_invitation(monkeypatch):
    """Not offered (None), which is not the same as offered with no reason."""
    testing = SimpleNamespace(mode="testing")
    assert service.link_email_reasons(testing, None, [1]) is None
    monkeypatch.setattr(service, "invitation_revision", lambda campaign: None)
    campaign = SimpleNamespace(pk=UUID(int=1))
    assert service.link_email_reasons(testing, campaign, [1]) is None


def test_production_asks_the_database_nothing(monkeypatch):
    """Every Administrator's view of both pages in Production asks this."""
    monkeypatch.setattr(service, "invitation_revision", lambda campaign: 1 / 0)
    system, campaign = SimpleNamespace(mode="production"), SimpleNamespace(pk=1)
    assert service.link_email_reasons(system, campaign, [1]) is None


def test_production_refuses_a_review_already_sent(monkeypatch):
    """Not answered as a repeat, as if its test were still on its way."""
    campaign = SimpleNamespace(pk=UUID(int=1), state="active")
    system = SimpleNamespace(mode="production", current_campaign_id=campaign.pk)
    binding = {"families": ["1"], "template": str(UUID(int=2))}
    monkeypatch.setattr(service, "_binding", lambda token: binding)
    monkeypatch.setattr(service, "editable_configuration", lambda value: system)
    monkeypatch.setattr(
        service.Campaign, "objects", SimpleNamespace(get=lambda **_: campaign)
    )
    monkeypatch.setattr(service, "request_tests", lambda *_, **__: 1 / 0)
    with pytest.raises(UserFacingDenied, match="only while the campaign is a draft"):
        service.request_family_link(None, None, campaign.pk, preview_token="used")


@pytest.mark.parametrize("error", [StaleRecordError("changed"), expired_preview()])
def test_an_out_of_date_review_says_what_to_do_in_the_dialog(monkeypatch, error):
    """Never to reload, which would lose the directory's filters, nor to
    review "changes", which this dialog has none of."""

    def refuse(*args, **options):
        raise error

    monkeypatch.setattr(views, "request_family_link", refuse)
    with pytest.raises(UserFacingStale) as caught:
        views._send(None, None, None, "signed")
    assert refusal_text(caught.value) == (
        "This review is out of date, so nothing was sent. "
        f"Close this, then choose {LABEL} again."
    )


@pytest.mark.parametrize(
    ("offer", "held", "picked", "expected"),
    [
        ((None, None), False, None, None),
        (("/url", service.NO_LINKS), False, None, {1: str(service.NO_LINKS)}),
        (
            ("/url", service.GO_LIVE_RUNNING),
            True,
            None,
            {1: str(service.GO_LIVE_RUNNING)},
        ),
        (("/url", None), True, None, {1: str(service.WORK_HELD)}),
        (("/url", None), False, "waiting for the next ParishSoft update", {1: WAITING}),
        (("/url", None), False, None, {1: None}),
    ],
)
def test_the_reasons_are_the_existing_sends(monkeypatch, offer, held, picked, expected):
    """The campaign's reason first, then the Family's, in the send's own words."""
    monkeypatch.setattr(service, "invitation_revision", lambda campaign: UUID(int=2))
    monkeypatch.setattr(service, "families_offer", lambda *args, **shared: offer)
    monkeypatch.setattr(service, "_work_held", lambda *args: held)
    monkeypatch.setattr(service, "pick_reasons", lambda campaign, duids: {1: picked})
    campaign = SimpleNamespace(pk=UUID(int=1))
    found = service.link_email_reasons(SimpleNamespace(mode="testing"), campaign, [1])
    if found is not None:
        found = {duid: None if why is None else str(why) for duid, why in found.items()}
    assert found == expected
