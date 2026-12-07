"""One campaign per installation (ADM-12.05, #145; UX conventions spec, rule 10).

Multi-campaign actions are refused in campaign service code, and Copy
campaign is gone. The views' refusals are covered by
``database/test_campaign_views_postgresql.py`` and the report suites.
"""

from pathlib import Path

import pytest
from django.urls import NoReverseMatch, reverse

from parishkit.stewardship.campaigns import single_campaign
from parishkit.stewardship.web.refusals import UserFacingGone, gone_response

TEMPLATES = (
    Path(__file__).parents[2]
    / "src/parishkit/stewardship/accounts/templates/stewardship"
)


def test_copy_campaign_is_removed():
    """Copy campaign left with the single-campaign decision (#145): no route,
    no page templates and no control on Campaign settings."""
    with pytest.raises(NoReverseMatch):
        reverse("admin:campaign_clone")
    assert not (TEMPLATES / "clone-settings.html").exists()
    assert not (TEMPLATES / "clone-preview.html").exists()
    assert "Copy campaign" not in (TEMPLATES / "campaign-settings.html").read_text()


def test_no_template_offers_a_retained_campaign():
    """The greyed "Choose a retained campaign" control was removed (#1125)."""
    for path in TEMPLATES.rglob("*.html"):
        assert "Choose a retained campaign" not in path.read_text(), path.name


@pytest.mark.parametrize(
    "template",
    [
        "directory.html",
        "financial-report.html",
        "information.html",
        "limitations-report.html",
        "ministry-followup.html",
        "response-dashboard.html",
    ],
)
def test_report_pages_do_not_name_the_campaign(template):
    """No report page opens with the campaign's name (#1125): there is one
    campaign, so the line tells the reader nothing."""
    source = (TEMPLATES / template).read_text()
    for name in ("{{ metadata.name }}", "{{ campaign.active_configuration.name }}"):
        assert name not in source


def test_no_template_links_a_retired_multi_campaign_page():
    """Nothing links New campaign, Copy campaign or the two choosers any more."""
    for path in TEMPLATES.rglob("*.html"):
        source = path.read_text()
        for name in (
            "campaign_new",
            "campaign_clone",
            "report_campaigns",
            "ministry_report_campaigns",
        ):
            for quote in "'\"":
                assert f"admin:{name}{quote}" not in source, path.name


@pytest.mark.parametrize(
    "patch",
    [
        [{"operation": "add", "section": "campaigns", "id": "x", "values": {}}],
        [
            {"operation": "add", "section": "content", "id": "y", "values": {}},
            {"operation": "add", "section": "campaigns", "id": "x", "values": {}},
        ],
    ],
)
def test_adding_a_campaign_is_refused(patch):
    """Creating a campaign adds a record; that is refused (410)."""
    with pytest.raises(UserFacingGone) as caught:
        single_campaign.refuse_campaign_creation(patch)
    assert str(caught.value.refusal.message) == "Creating another campaign is disabled."
    response = gone_response(caught.value)
    assert response.status_code == 410
    assert response["Cache-Control"] == "no-store"


def test_editing_the_current_campaign_is_not_refused():
    """Updates and other sections pass; only a new campaign record is refused."""
    single_campaign.refuse_campaign_creation(
        [
            {"operation": "update", "section": "campaigns", "id": "x", "values": {}},
            {"operation": "add", "section": "content", "id": "y", "values": {}},
        ]
    )


def test_gone_refusal_is_still_a_permission_error():
    """A handler that does not know the 410 still refuses, never serves."""
    assert isinstance(single_campaign.not_current_refused(), PermissionError)
    assert isinstance(single_campaign.creation_refused(), PermissionError)


ADD = {"operation": "add", "section": "campaigns", "values": {}}


def test_the_first_campaign_patch_adds_exactly_one_campaign():
    """Create the campaign (#142) may add one campaign record, never two or none.

    Whether a first campaign may be created at all is checked separately,
    under the work lock (``first_campaign_admitted``).
    """
    single_campaign.refuse_campaign_creation(
        [ADD | {"id": "x"}, {"operation": "add", "section": "content", "id": "y"}],
        first=True,
    )
    for patch in ([], [ADD | {"id": "x"}, ADD | {"id": "y"}]):
        with pytest.raises(UserFacingGone):
            single_campaign.refuse_campaign_creation(patch, first=True)
