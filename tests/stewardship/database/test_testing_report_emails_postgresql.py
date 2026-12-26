"""Testing emails count the rehearsal's answers, until go-live deletes them (#3151).

Slice 4 of #3151. In Testing mode a report email (a send, its Preview and
saved copy, and Send a test to me) and a Ministry leader email count the
current rehearsal's Testing answers, and no one else's: an earlier
rehearsal's answers that wait for their cleanup and a live answer are beside
them here. Every message still goes to the Testing recipient alone. The
figures are stored nowhere but in the send's snapshot and the test's kept
email, and go-live deletes both. Production emails are covered by the
earlier tests of the same pipeline, unedited.

Sends go through the real scheduler and worker logins, and pages are read as
the restricted web login.
"""

# ruff: noqa: F811 -- the imported fixtures are injected by pytest name.

import json
import re
from dataclasses import asdict, replace
from datetime import datetime, time, timedelta
from html import unescape
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.urls import reverse

from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.campaigns.cleanup_catalog import (
    any_testing_record_left,
    iter_inventory,
)
from parishkit.stewardship.campaigns.cleanup_requests import request_cancellation
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.models import CampaignConfiguration
from parishkit.stewardship.campaigns.production_models import (
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.rehearsals import (
    invalidate_rehearsal,
    release_rehearsal_gate,
)
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.outbox_models import OutboxMessage, OutboxRender
from parishkit.stewardship.reports import report_email_test, testing_figures
from parishkit.stewardship.reports.models import CampaignDailyFactSet
from parishkit.stewardship.reports.report_email_capture import observe, open_requests
from parishkit.stewardship.reports.report_email_copy import copy_document
from parishkit.stewardship.reports.report_email_copy_views import _linkable
from parishkit.stewardship.reports.report_email_list import report_records
from parishkit.stewardship.reports.report_email_models import (
    ReportEmailPreparation,
    ReportEmailRecipient,
    ReportEmailSnapshot,
    ReportEmailTest,
)
from parishkit.stewardship.reports.response_dashboard import counted_now
from parishkit.stewardship.reports.response_metrics import ResponseScope
from parishkit.stewardship.responses.models import (
    AdditionalInformationItem,
    Submission,
)
from parishkit.stewardship.source.models import SourceCurrent

from ..test_financial_answers import OPTIONS
from .auth_builders import signed_in, unguarded
from .campaign_builders import campaign_clock
from .cleanup_builders import queued, run, settle_test_receipts
from .credential_builders import family_code, rehearse
from .report_builders import (
    add_report,
    allocated,
    execute,
    messages,
    settle_messages,
    users_form,
)
from .response_builders import answers_for, load_form, login, respond
from .role_grants import web_login
from .task_logins import task_login
from .test_financial_report_postgresql import pledge
from .test_financial_source_postgresql import financial_source
from .test_information_followup_postgresql import search
from .test_leader_emails_postgresql import (
    LEADER_USERS,
    add_users,
    counted,
    facts,
)
from .test_report_email_population_postgresql import frozen_body
from .test_report_email_preview_postgresql import render_row
from .test_report_email_send_now_postgresql import request as send_now
from .test_report_email_send_now_postgresql import user
from .test_report_email_test_postgresql import deliver, post_test, run_test_task
from .test_response_metrics_postgresql import funnel  # noqa: F401 (the fixture)
from .test_response_submission_postgresql import form_and_answers, submit
from .test_testing_before_start_postgresql import early, no_rehearsal  # noqa: F401
from .test_testing_ministry_postgresql import rehearsed_requests
from .test_testing_pledges_postgresql import decide
from .test_testing_review_cleanup_postgresql import clone, live_submission

pytestmark = pytest.mark.django_db(transaction=True)

# Every block a report email can have, and what each Family wrote.
BLOCKS = (
    "campaign_totals",
    "response_funnel",
    "additional_information",
    "participation_charts",
    "day_by_day",
    "compared_with_past_campaigns",
)
WRITTEN, EARLIER, LIVE = "Please call us.", "From before.", "A live request."


def answer(harness, duid, text):
    """One Testing response of Family ``duid`` in the current rehearsal."""
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=duid)
    client, response = login(family_code(harness.rings, family))
    assert response.status_code == 302
    harness = replace(harness, client=client, request=response.wsgi_request)
    with campaign_clock(database_now()):
        form, answers = form_and_answers(harness)
        answers["additional_information"] = text
        return submit(harness, form, answers).submission


@pytest.fixture
def answered(funnel, google):
    """Five campaign Families: DUID 11 answered in an earlier rehearsal whose
    records wait for cleanup, DUID 1 in the current one, and DUIDs 12 and 13
    have a (forged) live answer each, so that no scope counts the same number
    as another. Returns (harness, the current rehearsal's answer,
    tomorrow morning's clock)."""
    harness, _first = funnel
    answer(harness, 11, EARLIER)
    invalidate_rehearsal(campaign_id=harness.campaign.pk, admit=lambda *args: True)
    release_rehearsal_gate(campaign_id=harness.campaign.pk, admit=lambda *args: True)
    rehearse(harness.campaign)
    current = answer(harness, 1, WRITTEN)
    for later, duid in enumerate((12, 13), start=1):
        other = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=duid)
        with unguarded():
            live = live_submission(current, other)
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE stewardship_submission SET answers=answers||%s::jsonb, "
                    "campaign_sequence=campaign_sequence+%s WHERE id=%s",
                    [json.dumps({"additional_information": LIVE}), later, live.pk],
                )
    assert Submission.objects.filter(campaign=harness.campaign).count() == 4
    harness.campaign.refresh_from_db()
    zone = ZoneInfo(harness.campaign.active_configuration.timezone)
    tomorrow = database_now().astimezone(zone).date() + timedelta(days=1)
    return harness, current, datetime.combine(tomorrow, time(10), zone)


def request_of(response):
    """The stored request a Testing response made (#3151, since 0238)."""
    return AdditionalInformationItem.objects.get(submission=response).pk


def full_report(harness, **values):
    """A daily report with every block, sent at 7:00 AM: its id."""
    return add_report(
        harness.service.store,
        harness.campaign,
        blocks=[{"block": key, "version": 1, "options": {}} for key in BLOCKS],
        **values,
    )


def kept(snapshot):
    """The snapshot's kept data, by block."""
    return {entry["block"]: entry["data"] for entry in snapshot.blocks}


def assert_counts_the_rehearsal(blocks, current):
    """The blocks count the one answer of the current rehearsal, of five
    campaign Families, and list its one request."""
    figures = {row[0]: row[1] for row in blocks["campaign_totals"]["figures"]}
    assert figures["Families that have responded"] == "1 out of 5 (20%)"
    stages = {row[0]: row[1] for row in blocks["response_funnel"]["stages"]}
    assert stages["Submitted"] == 1 and blocks["response_funnel"]["testing"] is False
    (item,) = blocks["additional_information"]["items"]
    assert (item[0], item[1]) == (str(request_of(current)), 1)
    assert (item[4], item[5]) == (WRITTEN, "to_review")
    days = blocks["participation_charts"]["days"]
    assert days[-1]["cumulative_responses"] == 1
    assert days[-1]["cohort_denominator"] == 5
    assert blocks["day_by_day"] is not None
    # It compares live answers with finished campaigns.
    assert blocks["compared_with_past_campaigns"] is None


def waits_for_mail(browser):
    """Whether Go live's Check step says Testing mail is unfinished."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        page = browser.get(reverse("admin:go_live"))
    assert page.status_code == 200
    return "unfinished and uncertain Testing deliveries" in page.content.decode()


def test_a_testing_report_counts_the_current_rehearsal_and_go_live_deletes_it(
    answered, google
):
    """A scheduled send, its saved copy, its request's page and a Send a test
    to me count only the current rehearsal's answer; each message goes only
    to the Testing recipient; nothing is stored as facts; and the go-live
    cleanup leaves no snapshot, recipient or test."""
    harness, current, morning = answered
    campaign_id = harness.campaign.pk
    with campaign_clock(morning):
        report = full_report(harness)
        preparation = allocated(harness, identifier=report)
    assert (preparation.mode, preparation.phase) == ("testing", "complete")
    epoch = counted_now(campaign_id).rehearsal_epoch_id
    assert preparation.rehearsal_epoch_id == epoch == current.rehearsal_epoch_id
    assert preparation.submission_watermark == current.campaign_sequence
    snapshot = ReportEmailSnapshot.objects.get(preparation=preparation)
    assert_counts_the_rehearsal(kept(snapshot), current)
    for body in (snapshot.html, snapshot.text):
        assert WRITTEN in body and "Response funnel" in body
        assert EARLIER not in body and LIVE not in body
        assert "leave out the response funnel" not in body

    # No Testing figure is a fact generation, and none is pinned.
    assert snapshot.fact_set_id is None
    assert not CampaignDailyFactSet.objects.filter(
        task__task_type="report_email_prepare"
    ).exists()

    # Routing is as before: the Testing recipient alone, marked TEST.
    recipient = SystemConfiguration.objects.get().testing_recipient
    assert messages().exists()
    for message in messages():
        assert (message.mode, message.routing) == ("testing", "testing_override")
        render = OutboxRender.objects.get(pk=message.render_id)
        assert render.routed_recipients == [recipient]
        assert render.subject.startswith("[TEST] ")
        assert render.text.startswith(f"TEST — sent to {recipient} instead of ")

    browser, _ = signed_in()
    path = reverse("admin:report_email_send", args=[preparation.pk])
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        page = browser.get(path)
        listed = browser.get(f"{path}items/{request_of(current)}/")
        unlisted = browser.get(f"{path}items/{uuid4()}/")
    assert page.status_code == 200 and listed.status_code == 200
    assert unlisted.status_code == 403
    body = unescape(page.content.decode())
    assert "It counts the rehearsal’s Testing answers" in body
    assert "To review 1 · To handle 0" in body
    assert re.findall(r'data-copy-block="([a-z_]+)"', body) == list(BLOCKS[:-1])
    spec = json.loads(
        re.search(r'id="daily-participation-spec"[^>]*>(.*?)</script>', body)[1]
    )
    assert spec
    # The request's page names its Family and links it, as it is now.
    body = unescape(listed.content.decode())
    assert WRITTEN in body and "Current actionable request" in body
    assert f"/{current.family_id}/" in body
    assert reverse("admin:information_item", args=[request_of(current)]) in body

    # A copy made before its entries said whose answers they counted does not
    # claim to count the rehearsal's.
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_report_email_snapshot SET blocks=(SELECT "
            "jsonb_agg(entry-'answers' ORDER BY position) FROM jsonb_array_elements"
            "(blocks) WITH ORDINALITY x(entry,position)) WHERE id=%s",
            [snapshot.pk],
        )
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        body = unescape(browser.get(path).content.decode())
    assert "It counts the rehearsal" not in body
    assert "to the Testing recipient. Going live deletes this copy." in body

    # Send a test to me draws the same, and goes to the Testing recipient.
    with campaign_clock(morning):
        settle_messages()
        with work_transaction():
            settle_test_receipts(harness)
        assert not waits_for_mail(browser)
        assert post_test(browser, report).status_code == 200
        row = ReportEmailTest.objects.get()
        assert WRITTEN in row.text and "1 out of 5 (20%)" in row.text
        assert EARLIER not in row.text and LIVE not in row.text
        assert row.images
        # Start go-live waits for a test still to be made.
        assert waits_for_mail(browser)
        run_test_task(row)
        message = OutboxMessage.objects.get(purpose="admin_report_test")
        mail = deliver(message)
    assert mail.recipients == (recipient,)

    # Go-live deletes them all; Confirm Production would refuse any left.
    with work_transaction():
        assert any_testing_record_left(campaign_id)
        python = {(str(t.category), t.identifier) for t in iter_inventory(campaign_id)}
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT category,target_id FROM stewardship_cleanup_inventory_v1(%s)",
                [campaign_id],
            )
            assert python == set(cursor.fetchall())
    assert ("report_email_tests", row.pk) in python
    assert ("report_email_snapshots", snapshot.pk) in python
    with pytest.raises(IntegrityError, match="Report email tests are retained"):
        ReportEmailTest.objects.filter(pk=row.pk).delete()
    assert run(queued(harness))
    for model in (
        ReportEmailSnapshot,
        ReportEmailRecipient,
        ReportEmailTest,
        OutboxMessage,
    ):
        assert not model.objects.exists(), model
    assert ReportEmailPreparation.objects.filter(pk=preparation.pk).exists()
    with work_transaction():
        assert not any_testing_record_left(campaign_id)
    with unguarded():
        # A test made after the cleanup is what the final check is for.
        ReportEmailTest.objects.bulk_create([row])
    with work_transaction():
        assert any_testing_record_left(campaign_id)


def test_a_decision_on_a_testing_request_counts_as_a_live_ones_does(answered, google):
    """Since 0238 a Testing response makes a stored request, and a report
    reads the rehearsal's as it reads live ones (#3151): accepted by Staff,
    the request is listed To handle, in the send and its saved copy, whose
    request page says what became of it; once Ignored it is no longer open.
    A text sent before 0238, which made no stored request, is still listed
    To review under its response."""
    harness, current, morning = answered
    item = AdditionalInformationItem.objects.get(submission=current)
    browser, _ = signed_in()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, _body = search(
            browser,
            reverse("admin:information_queue"),
            decide(item.pk, str(item.version), note="We will call"),
        )
    assert response.status_code == 200
    item.refresh_from_db()
    assert item.follow_up_needed
    # Another Family's text from before 0238: its response alone names it.
    before = answer(harness, 14, EARLIER)
    with unguarded():
        AdditionalInformationItem.objects.filter(submission=before).delete()
    with campaign_clock(morning):
        report = full_report(harness)
        preparation = allocated(harness, identifier=report)
    assert (preparation.mode, preparation.phase) == ("testing", "complete")
    snapshot = ReportEmailSnapshot.objects.get(preparation=preparation)
    listed = [
        (entry[0], entry[4], entry[5])
        for entry in kept(snapshot)["additional_information"]["items"]
    ]
    assert listed == [
        (str(item.pk), WRITTEN, "to_handle"),
        (str(before.pk), EARLIER, "to_review"),
    ]
    path = reverse("admin:report_email_send", args=[preparation.pk])
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        page = unescape(browser.get(path).content.decode())
        pages = {
            key: unescape(browser.get(f"{path}items/{key}/").content.decode())
            for key in (item.pk, before.pk)
        }
    assert "To review 1 · To handle 1" in page
    for key, family in ((item.pk, current.family_id), (before.pk, before.family_id)):
        assert "Current actionable request" in pages[key]
        assert f"/{family}/" in pages[key]
        assert reverse("admin:information_item", args=[key]) in pages[key]
    # Ignored, it is no longer open; the earlier text still is.
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, _body = search(
            browser,
            reverse("admin:information_queue"),
            decide(item.pk, str(item.version), "back_to_review", note="Again"),
        )
        assert response.status_code == 200
        item.refresh_from_db()
        response, _body = search(
            browser,
            reverse("admin:information_queue"),
            decide(item.pk, str(item.version), "ignore"),
        )
        assert response.status_code == 200
    source = SourceCurrent.objects.get(singleton=True).snapshot_id
    later = database_now() + timedelta(hours=1)
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        rows = open_requests(counted_now(harness.campaign.pk), source, later)
    assert [(row.item_id, row.stage) for row in rows] == [(before.pk, "to_review")]


def test_a_handled_or_replaced_testing_request_is_no_longer_open(answered, google):
    """As a live one, a Testing stored request Staff marked Handled, and one
    the Family's next response replaced, are no longer open (#3151): a
    report lists only the request that replaced it."""
    harness, current, _morning = answered
    item = AdditionalInformationItem.objects.get(submission=current)
    browser, _ = signed_in()
    for action in ("accept", "handled"):
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            response, _body = search(
                browser,
                reverse("admin:information_queue"),
                decide(item.pk, str(item.version), action),
            )
        assert response.status_code == 200
        item.refresh_from_db()
    assert item.follow_up_needed and item.followed_up_at is not None
    replaced = request_of(answer(harness, 14, EARLIER))
    latest = request_of(answer(harness, 14, "Later words."))
    replaced = AdditionalInformationItem.objects.get(pk=replaced)
    assert (replaced.disposition, replaced.replacement_id) == ("superseded", latest)
    source = SourceCurrent.objects.get(singleton=True).snapshot_id
    later = database_now() + timedelta(hours=1)
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        rows = open_requests(counted_now(harness.campaign.pk), source, later)
    assert [(row.item_id, row.stage) for row in rows] == [(latest, "to_review")]


def test_a_copy_reads_the_requests_its_send_listed(answered, google):
    """A saved copy's request page and Family links read what its send
    listed (#3151). A copy made before #3151, Testing or not, listed a live
    request and reads it live. A Testing copy reads its rehearsal's, and
    only while that rehearsal counts: once it ended, its request page says
    No longer available and links nothing."""
    harness, current, morning = answered
    with campaign_clock(morning):
        report = full_report(harness)
        preparation = allocated(harness, identifier=report)
    assert preparation.mode == "testing"
    snapshot = ReportEmailSnapshot.objects.get(preparation=preparation)
    browser, _ = signed_in()
    path = reverse("admin:report_email_send", args=[preparation.pk])

    def pages(key):
        """The copy's page and its request ``key``'s page, as text."""
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            found = [browser.get(path), browser.get(f"{path}items/{key}/")]
        assert [page.status_code for page in found] == [200, 200]
        return [unescape(page.content.decode()) for page in found]

    def keep(blocks):
        """Give the copy these blocks, as only the schema owner could."""
        with unguarded(), connection.cursor() as cursor:
            cursor.execute(
                "UPDATE stewardship_report_email_snapshot SET blocks=%s::jsonb "
                "WHERE id=%s",
                [json.dumps(blocks), snapshot.pk],
            )

    # Before #3151 a Testing send listed a live request, and its entries did
    # not say whose answers they counted.
    live = (
        Submission.objects.filter(campaign=harness.campaign, mode="live")
        .order_by("family__family_duid")
        .first()
    )
    with unguarded():
        request = AdditionalInformationItem.objects.create(
            submission=live, text=LIVE, disposition="current_actionable"
        )
        blocks = [
            {key: value for key, value in entry.items() if key != "answers"}
            for entry in json.loads(json.dumps(snapshot.blocks))
        ]
        (requests,) = [b for b in blocks if b["block"] == "additional_information"]
        requests["data"]["items"][0][0] = str(request.pk)
    keep(blocks)
    page, item = pages(request.pk)
    assert f"/{live.family_id}/" in page and f"/{live.family_id}/" in item
    assert "Current actionable request" in item
    assert reverse("admin:information_item", args=[request.pk]) in item

    keep(snapshot.blocks)
    asked = request_of(current)
    page, item = pages(asked)
    assert f"/{current.family_id}/" in page and "Current actionable request" in item
    invalidate_rehearsal(campaign_id=harness.campaign.pk, admit=lambda *args: True)
    release_rehearsal_gate(campaign_id=harness.campaign.pk, admit=lambda *args: True)
    rehearse(harness.campaign)
    page, item = pages(asked)
    assert "No longer available" in item
    assert f"/{current.family_id}/" not in page + item
    assert reverse("admin:information_item", args=[asked]) not in item


def post_send_now(browser, harness, report, **headers):
    """Post a row's Send now as the page's form does."""
    definition = ScheduleDefinition.objects.get(pk=report)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        return browser.post(
            reverse("admin:report_email_send_now"),
            {
                "report": str(report),
                "revision": str(definition.current_revision_id),
                "command_id": str(uuid4()),
                "configuration_id": str(
                    SystemConfiguration.objects.get().active_configuration_id
                ),
            },
            HTTP_X_CSRFTOKEN=browser.cookies["pk_admin_csrf"].value,
            **headers,
        )


def test_no_report_email_is_queued_while_go_live_runs(answered, google, monkeypatch):
    """From Start go-live until Confirm Production or Stop, Send a test to me
    and Send now are refused with the reason, posted by the page script or as
    a page (as pk-admin posts), both while the cleanup runs and after it. So
    the cleanup finishes and leaves nothing for the final check to refuse.
    The database refuses a test by itself too. Once go-live is stopped, a
    test is queued again."""
    harness, _current, morning = answered
    campaign_id = harness.campaign.pk
    with campaign_clock(morning):
        report = full_report(harness)
    browser, _ = signed_in()
    system = SystemConfiguration.objects.get()
    (values,) = (
        row["values"]
        for row in report_records(system, campaign_id)
        if row["id"] == str(report)
    )
    administrator = user("admin@example.org")

    def refused():
        """Every way to queue a send or a test is refused, and nothing is kept."""
        with campaign_clock(morning):
            test = post_test(browser, report)
            with task_login(ServiceRole.WEB, exact=True, reconnect=True):
                page = browser.post(
                    reverse("admin:report_email_test"),
                    {"report": str(report)},
                    HTTP_X_CSRFTOKEN=browser.cookies["pk_admin_csrf"].value,
                    HTTP_ACCEPT="text/html",
                )
            now = post_send_now(browser, harness, report)
            for answer, reason in (
                (test, "Go-live is in progress, so no test was sent."),
                (page, "Go-live is in progress, so no test was sent."),
                (now, "Go-live is in progress, so this report email was not sent."),
            ):
                assert answer.status_code == 409, answer.content[:400]
                body = unescape(answer.content.decode())
                assert reason in body
                assert "Try again once go-live has finished or been stopped." in body
            with (
                monkeypatch.context() as patched,
                task_login(ServiceRole.WEB, exact=True, reconnect=True),
                pytest.raises(IntegrityError, match="refused during go-live"),
            ):
                patched.setattr(
                    report_email_test, "refuse_during_go_live", lambda *args: None
                )
                report_email_test.request_test(
                    administrator.pk, values, definition_id=report
                )
        assert not ReportEmailTest.objects.exists()
        assert not ReportEmailPreparation.objects.exists()

    cleanup = queued(harness)
    refused()
    assert run(cleanup)
    refused()
    with work_transaction():
        assert not any_testing_record_left(campaign_id)
    finished = ProductionTransitionRequest.objects.get(pk=cleanup.request_id)
    assert finished.state == "cleanup_complete"
    request_cancellation(
        request_id=finished.pk,
        command_id=uuid4(),
        expected_version=finished.version,
        actor_id=uuid4(),
        correlation_id=uuid4(),
        admit=lambda *args: True,
    )
    rehearse(harness.campaign)
    with campaign_clock(morning):
        assert post_test(browser, report).status_code == 200
    assert ReportEmailTest.objects.get().state == "queued"


def test_a_preview_counts_the_rehearsal_and_its_images_draw_again(answered, google):
    """Preview draws the current rehearsal's answers without a fact
    generation, and redraws its chart from the same ones; once another
    rehearsal counts, its image address draws nothing."""
    harness, current, morning = answered
    with campaign_clock(morning):
        report = full_report(harness)
        browser, _ = signed_in()
        preview = render_row(browser, report)
        assert preview.status_code == 200, preview.content[:400]
        body = unescape(preview.content.decode())
        assert "1 out of 5 (20%)" in body and WRITTEN in body
        assert EARLIER not in body and LIVE not in body
        assert "Updating" not in body
        assert not CampaignDailyFactSet.objects.exists()
        (image,) = re.findall(r'src="([^"]*participation[^"]*)"', body)

        def fetched():
            """The preview's chart image, as the dialog fetches it."""
            with task_login(ServiceRole.WEB, exact=True, reconnect=True):
                return browser.get(image)

        drawn = fetched()
        assert drawn.status_code == 200
        assert drawn.content.startswith(b"\x89PNG")
    invalidate_rehearsal(campaign_id=harness.campaign.pk, admit=lambda *args: True)
    release_rehearsal_gate(campaign_id=harness.campaign.pk, admit=lambda *args: True)
    rehearse(harness.campaign)
    with campaign_clock(morning):
        assert fetched().status_code == 404


def test_each_login_reads_only_the_scope_it_names(answered, google):
    """The observed watermark and the open requests of each scope: the
    current rehearsal's, the live ones, and neither's beside the other. The
    worker, which may not read answers, reads the Testing requests through
    the function made for it, and no other login may."""
    harness, current, _morning = answered
    campaign_id = harness.campaign.pk
    testing = counted_now(campaign_id)
    source = SourceCurrent.objects.get(singleton=True).snapshot_id
    later = database_now() + timedelta(hours=1)
    # Its stored request (0238), read before the worker, which may not.
    asked = request_of(current)
    for role in (ServiceRole.WEB, ServiceRole.WORKER):
        with task_login(role, exact=True, reconnect=True), transaction.atomic():
            rows = open_requests(testing, source, later)
            assert [(row.item_id, row.text) for row in rows] == [(asked, WRITTEN)]
            assert open_requests(testing, source, current.submitted_at) == rows
            before = current.submitted_at - timedelta(seconds=1)
            assert open_requests(testing, source, before) == ()
            assert observe(testing)[2] == current.campaign_sequence
            assert observe(ResponseScope(campaign_id))[2] > 1000
    with (
        pytest.raises(DatabaseError, match="denied"),
        task_login(ServiceRole.SCHEDULER, exact=True, reconnect=True),
        transaction.atomic(),
    ):
        open_requests(testing, source, later)


def test_testing_figures_count_the_latest_pledge_of_one_rehearsal(response_service):
    """A Family's pledge in two rehearsals: only the current one's counts,
    and the figures begin at its answer's day when a draft took it before the
    campaign's first day."""
    harness = response_service
    financial_source(
        harness, modules=["census", "financial"], options=map(asdict, OPTIONS)
    )
    campaign_id = harness.campaign.pk
    with web_login():
        pledge(harness, load_form(harness), annual_pledge="1,111.00")
    invalidate_rehearsal(campaign_id=campaign_id, admit=lambda *args: True)
    release_rehearsal_gate(campaign_id=campaign_id, admit=lambda *args: True)
    rehearse(harness.campaign)
    scope = counted_now(campaign_id)
    harness.campaign.refresh_from_db()
    projection = harness.campaign.active_configuration
    early = projection.start_date - timedelta(days=3)

    def figures():
        """The rehearsal's days to the campaign's second day, as a send has them."""
        instant, source, watermark, _reviews = observe(scope)
        return testing_figures.testing_participation(
            scope,
            projection,
            source_id=source,
            watermark=watermark,
            start=early,
            through=projection.start_date + timedelta(days=1),
            parish_name="P",
            at=instant,
        )

    assert {day.cumulative_responses for day in figures().days} == {0}
    client, response = login(harness.code)
    harness = replace(harness, client=client, request=response.wsgi_request)
    with web_login():
        pledge(harness, load_form(harness), annual_pledge="2,222.00")
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        document = figures()
    assert document.first_date == early and len(document.days) == 5
    assert [str(day.pledge_total) for day in document.days[-2:]] == ["2222.00"] * 2
    assert document.days[-1].cumulative_responses == 1


@pytest.mark.parametrize("as_of", ["send_time", "previous_day_end"])
def test_send_now_before_the_start_counts_the_draft_answers(early, as_of):
    """Before the campaign starts, a Testing draft already takes answers
    (#3143). A report made the next day covers the rehearsal's days so far,
    where it would say that no campaign day has ended, and the database's
    guard computes the same days."""
    harness = early
    first = harness.campaign.active_configuration.start_date - timedelta(days=21)
    rehearse(harness.campaign)
    client, response = login(harness.code)
    assert response.status_code == 302
    harness = replace(harness, client=client, request=response.wsgi_request)
    current = respond(harness, *with_answers(load_form(harness)))
    assert current.submitted_on == first
    full_report(harness, as_of=as_of)
    instant = harness.campaign.active_configuration.starts_at - timedelta(days=20)
    command = uuid4()
    with campaign_clock(instant):
        execute(send_now(harness, user("admin@example.org"), command))
    preparation = ReportEmailPreparation.objects.get(pk=command)
    last = first if as_of == "previous_day_end" else first + timedelta(days=1)
    assert preparation.report_day == preparation.through_date == last
    days = kept(ReportEmailSnapshot.objects.get(preparation=preparation))[
        "participation_charts"
    ]["days"]
    assert [row["local_date"] for row in days] == [
        (first + timedelta(days=index)).isoformat() for index in range(len(days))
    ]
    assert (days[0]["first_responses"], days[-1]["cumulative_responses"]) == (1, 1)
    # Its saved copy derives the same report day, and links its Families only
    # while the rehearsal it counted is the one that counts.
    assert reported_day(preparation) == last
    snapshot = ReportEmailSnapshot.objects.get(preparation=preparation)
    assert _linkable(snapshot, preparation)
    invalidate_rehearsal(campaign_id=harness.campaign.pk, admit=lambda *args: True)
    release_rehearsal_gate(campaign_id=harness.campaign.pk, admit=lambda *args: True)
    rehearse(harness.campaign)
    assert not _linkable(snapshot, preparation)


def with_answers(form):
    """A form and its unchanged answers."""
    return form, answers_for(form)


def reported_day(preparation):
    """The last day the saved copy says the send covered."""
    snapshot = ReportEmailSnapshot.objects.select_related("configuration__parish").get(
        preparation=preparation
    )
    projection = CampaignConfiguration.objects.get(
        pk=preparation.timezone_configuration_id
    )
    return copy_document(snapshot, preparation, projection, "manual:x").last_day


def test_ministry_leader_emails_count_the_rehearsals_requests(response_service, google):
    """In Testing the Email Ministry leaders counts, which the review shows
    and each email states, are of the current rehearsal's requests; a live
    request beside them is not counted, nor is an ended rehearsal's."""
    harness, join, _leave = rehearsed_requests(response_service)
    store = harness.service.store
    users_form(store)
    add_users(
        store, *((email, name, "ministry_leader") for email, name in LEADER_USERS)
    )
    one = {
        "leader-9@example.org": [(9, 1, 0)],
        "leader-4-9@example.org": [(4, 0, 1), (9, 1, 0)],
        "nobody@example.org": [],
    }
    assert counted(facts()) == one
    other = (
        FamilyCampaign.objects.filter(campaign=harness.campaign)
        .exclude(pk=join.submission.family_id)
        .first()
    )
    with unguarded():
        live = live_submission(join.submission, other)
        clone("stewardship_ministry_request", join.pk, submission_id=live.pk)
    assert counted(facts()) == one

    invalidate_rehearsal(campaign_id=harness.campaign.pk, admit=lambda *args: True)
    release_rehearsal_gate(campaign_id=harness.campaign.pk, admit=lambda *args: True)
    rehearse(harness.campaign)
    none = {
        email: [(duid, 0, 0) for duid, _join, _leave in rows]
        for email, rows in one.items()
    }
    assert counted(facts()) == none


MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
# Each part of 0236 as it was before it, which its closing check must refuse.
STALE = {
    "requests-missing": lambda: (
        "DROP FUNCTION public.stewardship_report_email_requests_v3"
        "(uuid,uuid,timestamptz,uuid)"
    ),
    "requests-invoker": lambda: (
        "ALTER FUNCTION public.stewardship_report_email_requests_v3"
        "(uuid,uuid,timestamptz,uuid) SECURITY INVOKER"
    ),
    "preparation-0192": lambda: frozen_body(
        "0192_late_report_totals.sql", "stewardship_report_email_preparation_guard_v1"
    ),
    "snapshot-0196": lambda: frozen_body(
        "0196_report_email_population.sql", "stewardship_report_email_snapshot_guard_v1"
    ),
    "leader-counts-0179": lambda: (
        frozen_body("0179_definer_operators.sql", "stewardship_leader_email_facts_v1")
        + "ALTER FUNCTION public.stewardship_leader_email_facts_v1(jsonb) "
        "SECURITY DEFINER"
    ),
    "leader-counts-invoker": lambda: (
        "ALTER FUNCTION public.stewardship_leader_email_facts_v1(jsonb) "
        "SECURITY INVOKER"
    ),
    "relation-0232": lambda: frozen_body(
        "0232_testing_review_cleanup.sql", "stewardship_cleanup_relation_v1"
    ),
    "inventory-0232": lambda: frozen_body(
        "0232_testing_review_cleanup.sql", "stewardship_cleanup_inventory_v1"
    ),
    "guard-owns-delete": lambda: (
        "DROP TRIGGER report_email_test_guard ON stewardship_report_email_test;"
        "CREATE TRIGGER report_email_test_guard BEFORE INSERT OR UPDATE OR DELETE "
        "ON stewardship_report_email_test FOR EACH ROW "
        "EXECUTE FUNCTION stewardship_report_email_test_guard_v1()"
    ),
    "go-live-refusal-missing": lambda: (
        "DROP TRIGGER report_email_test_open ON stewardship_report_email_test"
    ),
    "go-live-refusal-empty": lambda: (
        "CREATE OR REPLACE FUNCTION public.stewardship_report_email_test_open_v1() "
        "RETURNS trigger LANGUAGE plpgsql SET search_path TO pg_catalog,public,pg_temp "
        "AS 'BEGIN RETURN NEW; END'"
    ),
    "retention-missing": lambda: (
        "DROP TRIGGER report_email_test_retention ON stewardship_report_email_test"
    ),
    "protect-missing": lambda: (
        "DROP TRIGGER production_cleanup_protect ON stewardship_report_email_test"
    ),
    "grants-changed": lambda: (
        "GRANT EXECUTE ON FUNCTION public.stewardship_leader_email_facts_v1(jsonb) "
        "TO PUBLIC"
    ),
}


@pytest.mark.parametrize("stale", STALE)
@pytest.mark.usefixtures("before_0276")
def test_migration_0236_self_check_refuses_a_stale_install(stale):
    """0236's DO block passes on the installed schema and refuses each part as
    it was before. Each runs in a rolled-back transaction, after the file's
    own ACL capture."""
    text = (MIGRATIONS / "0236_testing_report_emails.sql").read_text(encoding="utf-8")
    acl = re.search(r"^SELECT set_config\(.*?, true\);", text, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?\$check\$;", text, re.M | re.S)[0]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute(acl)
        cursor.execute(check)
        cursor.execute(STALE[stale]())
        with pytest.raises(DatabaseError, match="Migration 0236"), transaction.atomic():
            cursor.execute(check)
        transaction.set_rollback(True)
