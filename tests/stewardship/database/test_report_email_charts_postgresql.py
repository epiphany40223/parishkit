"""The Participation charts block's "which charts" option (#1956).

New report email's Charts checkboxes store a chosen subset and refuse an
empty one, or pledges in a campaign without financial stewardship; a send
draws and captures only the chosen charts (report-emails spec,
"Participation charts block" and "Blocks field"). The fixture campaign has
no financial stewardship. test_report_email_charts.py checks the stored
values' own refusals (an unknown chart), which only the retired
``report-email preview`` could send (#2780).
"""

import pytest
from django.urls import reverse

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.report_email_models import ReportEmailSnapshot

from .campaign_builders import campaign_clock
from .report_builders import DAILY_INSTANT, add_report, allocated
from .report_builders import WEEKLY_INSTANT as INSTANT
from .test_background_grants_postgresql import task_login
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_report_email_editor_postgresql import (
    confirm,
    fields,
    post,
    refused_at,
    reports,
    started,
)
from .test_report_emails_page_postgresql import apply_requests

pytestmark = pytest.mark.django_db(transaction=True)
FAMILIES = ["first_submissions", "cumulative_families"]


def charts_block(charts=None):
    """The Participation charts block entry with ``charts`` chosen."""
    options = {} if charts is None else {"charts": charts}
    return {"block": "participation_charts", "version": 1, "options": options}


def test_new_offers_and_stores_the_chosen_charts(live_response_service, google):
    """Two boxes without financial stewardship; a subset is stored, all is
    the default, and none (or only an unoffered pledges box) is refused at
    the Charts group (400)."""
    harness = live_response_service
    with campaign_clock(INSTANT):
        admin = started(harness)
        path = reverse("admin:report_email_new")
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            page = admin.get(path).content.decode()
        for chart in FAMILIES:
            assert f'name="charts" value="{chart}"' in page
        assert 'value="pledges"' not in page
        block = {"block": ["participation_charts"]}
        for ticked in ([], ["pledges"]):
            answer = post(admin, path, fields(**block, charts=ticked))
            refused_at(answer, "charts", "Choose at least one chart.")
        answer = post(admin, path, fields(**block, charts=["cumulative_families"]))
        assert answer.status_code == 200, answer.content
        assert b"Participation charts (Cumulative participating Families)" in (
            answer.content
        )
        assert confirm(admin, path, answer).status_code == 302
        apply_requests(harness.service.store)
        (entry,) = reports()["Staff requests"]["values"]["blocks"]
        assert entry == charts_block(["cumulative_families"])
        answer = post(admin, path, fields(**block, name="All", charts=FAMILIES))
        assert answer.status_code == 200, answer.content
        assert confirm(admin, path, answer).status_code == 302
        apply_requests(harness.service.store)
        (entry,) = reports()["All"]["values"]["blocks"]
        assert entry == charts_block()


def test_edit_keeps_a_saved_pledges_choice_until_the_boxes_change(
    live_response_service, google
):
    """Without financial stewardship, a rename that leaves the Charts boxes
    as Edit ticked them keeps a saved choice naming pledges; changing the
    boxes saves what is ticked, and the review names the dropped chart."""
    harness = live_response_service
    saved = ["first_submissions", "pledges"]
    with campaign_clock(INSTANT):
        admin = started(harness)
        identifier = add_report(
            harness.service.store,
            harness.campaign,
            name="Charts",
            blocks=[charts_block(saved)],
        )
        path = reverse("admin:report_email_edit", args=[identifier])
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            page = admin.get(path).content.decode()
        assert 'value="pledges"' not in page
        block = {"block": ["participation_charts"]}
        answer = post(
            admin, path, fields(**block, name="Renamed", charts=["first_submissions"])
        )
        assert answer.status_code == 200, answer.content
        assert confirm(admin, path, answer).status_code == 302
        apply_requests(harness.service.store)
        (entry,) = reports()["Renamed"]["values"]["blocks"]
        assert entry == charts_block(saved)
        answer = post(admin, path, fields(**block, name="Renamed", charts=FAMILIES))
        assert answer.status_code == 200, answer.content
        assert b"kept, not drawn: Effective annual pledges" in answer.content
        assert confirm(admin, path, answer).status_code == 302
        apply_requests(harness.service.store)
        (entry,) = reports()["Renamed"]["values"]["blocks"]
        assert entry == charts_block()


def test_a_send_draws_and_captures_only_the_chosen_charts(family_mail, google):  # noqa: F811
    """The snapshot records the chosen chart, and the alt text only its figure."""
    from parishkit.stewardship.accounts.reports_conversion import converted_values

    store, campaign = family_mail.service.store, family_mail.campaign
    values = converted_values(
        {
            "campaign_id": str(campaign.pk),
            "kind": "daily_digest",
            "time": "00:15:00",
            "weekday": None,
            "subject": "",
            "comparison": False,
        },
        None,
    )
    values["blocks"] = [
        charts_block(["first_submissions"])
        if entry["block"] == "participation_charts"
        else entry
        for entry in values["blocks"]
    ]
    with campaign_clock(DAILY_INSTANT):
        identifier = add_report(store, campaign, **values)
        preparation = allocated(family_mail, identifier=identifier)
    snapshot = ReportEmailSnapshot.objects.get(preparation=preparation)
    (data,) = [
        block["data"]
        for block in snapshot.blocks
        if block["block"] == "participation_charts"
    ]
    assert data["charts"] == ["first_submissions"]
    assert "First submissions that day:" in data["alt"]
    assert "Families that have responded" not in data["alt"]
    assert data["alt"] in snapshot.html
    assert snapshot.images[0][0] == "participation@parishkit"
