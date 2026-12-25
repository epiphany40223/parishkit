"""The Participation charts block's "which charts" option (#1956).

New report email's Charts checkboxes store a chosen subset and refuse an
empty one, or pledges in a campaign without financial stewardship; a send
draws and captures only the chosen charts (report-emails spec,
"Participation charts block" and "Blocks field"). The fixture campaign has
no financial stewardship. test_report_email_charts.py checks the stored
values' own refusals (an unknown chart), which only the retired
``report-email preview`` could send (#2780). A report without the block
whose only charts are its Compared with past campaigns ones is sent too
(#3729), from a campaign with financial stewardship. So is a report with a
chart and a very long list (#3734).
"""

from dataclasses import replace

import pytest
from django.urls import reverse

from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.digest_delivery import DigestDeliveryMail
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.report_dispatch import _images
from parishkit.stewardship.reports import report_email_tasks
from parishkit.stewardship.reports.report_email_models import (
    ReportEmailSnapshot,
    ReportEmailTest,
)
from parishkit.stewardship.web.digest_content import COMPARISON_CHART_IDS

from ..test_report_blocks import renderer  # noqa: F401
from .auth_builders import signed_in
from .campaign_builders import campaign_clock
from .family_mail_builders import deliver
from .report_builders import (
    DAILY_INSTANT,
    add_digest,
    add_report,
    allocated,
    deliver_all,
    edit_report,
    fake_provider,
    messages,
)
from .report_builders import WEEKLY_INSTANT as INSTANT
from .task_logins import task_login
from .test_campaign_comparison_postgresql import (  # noqa: F401
    scenario,
    stewardship_year,
)
from .test_comparison_exports_postgresql import imported
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_report_email_editor_postgresql import (
    confirm,
    fields,
    post,
    refused_at,
    reports,
    started,
)
from .test_report_email_test_postgresql import post_test, run_test_task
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


def test_a_report_comparing_without_participation_charts_is_sent(
    dispatch_worker,  # noqa: F811
    scenario,  # noqa: F811
    renderer,  # noqa: F811
    monkeypatch,
):
    """Compared with past campaigns without Participation charts (#3729).

    A live campaign with two imported years: the report is compiled and kept
    with the comparison's two images alone, and mail dispatch claims its
    message and hands the adapter those images and no participation chart.
    Send a test to me of the same report arrives the same way. Both were
    refused before, and never sent.
    """
    _, path = dispatch_worker
    harness, _, _, _ = scenario
    imported(scenario)
    store, campaign = harness.service.store, harness.campaign
    with campaign_clock(DAILY_INSTANT):
        identifier = add_digest(store, campaign, comparison=True)
        blocks = ScheduleDefinition.objects.get(pk=identifier).current_revision.values[
            "blocks"
        ]
        kept = [row for row in blocks if row["block"] != "participation_charts"]
        assert len(kept) == len(blocks) - 1
        assert "compared_with_past_campaigns" in {row["block"] for row in kept}
        edit_report(store, identifier, blocks=kept)
        preparation = allocated(harness, identifier=identifier)
        snapshot = ReportEmailSnapshot.objects.get(preparation=preparation)
        assert [name for name, _png in snapshot.images] == list(COMPARISON_CHART_IDS)
        images = _images(snapshot)
        with fake_provider(monkeypatch) as sent:
            deliver_all(harness, path)
        (mail,) = sent
        assert isinstance(mail, DigestDeliveryMail)
        assert (mail.chart, mail.images) == (b"", images)
        assert [message.state for message in messages()] == ["delivered"]
        # Send a test to me, by a session begun under the applied users form.
        browser, _ = signed_in()
        answer = post_test(browser, identifier)
        assert answer.status_code == 200, answer.content[:400]
        row = ReportEmailTest.objects.get()
        assert [name for name, _png in row.images] == list(COMPARISON_CHART_IDS)
        run_test_task(row)
        message = OutboxMessage.objects.get(purpose="admin_report_test")
        with fake_provider(monkeypatch) as sent:
            deliver(harness, path, message)
        (mail,) = sent
        assert isinstance(mail, DigestDeliveryMail)
        assert (mail.chart, mail.images) == (b"", images)
        message.refresh_from_db()
        assert message.state == "delivered"
        assert ReportEmailTest.objects.get().state == "settled"


def test_a_report_with_a_chart_and_a_very_long_list_is_sent(
    dispatch_worker,  # noqa: F811
    family_mail,  # noqa: F811
    google,
    monkeypatch,
):
    """Nearly 8 MiB of HTML and of text beside a chart is sent (#3734).

    The mail worker refused more than 1 MiB beside an image, although the
    database admits 8 MiB for every report email. The compiled bodies are
    lengthened here instead of storing thousands of Families' requests.
    """
    _, path = dispatch_worker
    # Room for the first line that Testing adds to the compiled bodies.
    size = 8 * 1024 * 1024 - 1024
    compile_email = report_email_tasks.compile_report_email

    def lengthened(*args, **options):
        """The compiled email, each body filled up to ``size``."""
        email = compile_email(*args, **options)
        room = size - len(email.html.encode()) - len("<p></p>")
        html = email.html + "<p>" + "x" * room + "</p>"
        text = email.text + "x" * (size - len(email.text.encode()))
        return replace(email, html=html, text=text)

    monkeypatch.setattr(report_email_tasks, "compile_report_email", lengthened)
    with campaign_clock(DAILY_INSTANT):
        identifier = add_digest(family_mail.service.store, family_mail.campaign)
        allocated(family_mail, identifier=identifier)
        with fake_provider(monkeypatch) as sent:
            deliver_all(family_mail, path)
    (mail,) = sent
    assert isinstance(mail, DigestDeliveryMail) and mail.chart
    assert min(len(mail.html.encode()), len(mail.text.encode())) >= size
    assert [message.state for message in messages()] == ["delivered"]
