"""Pledges, Limitations and Additional information are reviewed in Testing (#3151).

While the site is in Testing mode, every action of these three streams works
on the current rehearsal's answers as it does on live ones, over HTTP as the
restricted web login: from the stream's page, from the Family hub's tabs and
from Review one at a time. Each item here has a live answer of the same
Family beside it, with decisions of its own, so a decision that landed on the
wrong one would show. The same actions are refused on an earlier rehearsal's
item, while go-live deletes the Testing answers and in Production, by the
services and by each SQL guard. A whole rehearsal leaves nothing behind after
go-live's cleanup. Frozen migration 0238's closing check refuses each
definition it replaced.
"""

import json
import re
from dataclasses import asdict, replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from parishkit.stewardship.accounts import admin_context
from parishkit.stewardship.accounts.review_work import read_counts
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.cleanup_catalog import any_testing_record_left
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.pipeline import Stage, Stream
from parishkit.stewardship.reports.financial import FinancialQuery, financial_page
from parishkit.stewardship.reports.information_worklist import (
    EVERY_STAGE as EVERY_REQUEST,
)
from parishkit.stewardship.reports.information_worklist import (
    WorklistQuery as InformationWorklist,
)
from parishkit.stewardship.reports.information_worklist import requests
from parishkit.stewardship.reports.limitation_worklist import answer_rows
from parishkit.stewardship.reports.limitations import (
    LimitationsQuery,
    limitations_report,
)
from parishkit.stewardship.reports.pledge_models import (
    PledgeOpenCheck,
    PledgeRefreshCheck,
    PledgeReview,
)
from parishkit.stewardship.reports.pledge_review import version_of
from parishkit.stewardship.reports.pledge_review_views import pledge_rows
from parishkit.stewardship.reports.response_dashboard import counted_now
from parishkit.stewardship.reports.response_metrics import ResponseScope
from parishkit.stewardship.reports.review_run_models import ReviewRun
from parishkit.stewardship.reports.timeline_reviews import read_reviews
from parishkit.stewardship.reports.timelines import scope_values
from parishkit.stewardship.responses.limitation_review import (
    answer_id,
    decide_limitations,
)
from parishkit.stewardship.responses.models import (
    AdditionalInformationItem,
    AdditionalInformationRevision,
    LimitationReview,
    ProposalReview,
    Submission,
)
from parishkit.stewardship.workflows.models import (
    MinistryRequest,
    MinistryWorkflowRevision,
)

from ..test_financial_answers import OPTIONS
from .auth_builders import signed_in, unguarded
from .cleanup_builders import queued, run
from .earlier_guards import (
    DERIVED_BEFORE_0308,
    definition_before,
    put_back_0238,
)
from .plan_work import analyze_all, nested_plans, rows_visited
from .response_builders import (
    activate_response_service,
    answers_for,
    load_form,
    login,
    respond,
)
from .role_grants import web_login
from .task_logins import task_login
from .test_financial_source_postgresql import financial_source
from .test_hub_actions_postgresql import dialog_fields, icon, tab
from .test_information_followup_postgresql import search
from .test_ministry_reports_postgresql import actor
from .test_pledge_refresh_postgresql import refresh
from .test_report_workspace_postgresql import read as get
from .test_review_wizard_postgresql import START, location
from .test_review_wizard_postgresql import start as start_review
from .test_testing_census_postgresql import CENSUS, DRAWN, in_place, web
from .test_testing_pledges_postgresql import (
    LIMITATIONS,
    MODULES,
    PLEDGES,
    answer,
    bulk,
    decide,
)
from .test_testing_review_actions_postgresql import all_ids, end_rehearsal, rows_of
from .test_testing_review_cleanup_postgresql import live_submission

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
FROZEN = MIGRATIONS / "0238_testing_review_streams.sql"
QUEUE = "/admin/reports/information/"
# Everything a decision of these streams writes or reads.
TOUCHED = (
    "stewardship_submission",
    "stewardship_pledge_review",
    "stewardship_pledge_refresh_check",
    "stewardship_pledge_open_check",
    "stewardship_limitation_review",
    "stewardship_additional_information",
    "stewardship_information_revision",
)


def every_row():
    """Every row of every table in ``TOUCHED``, as text."""
    return {table: rows_of(table, all_ids(table)) for table in TOUCHED}


def live_twin(submission):
    """A live answer of the SAME Family, its effective one, with a decision on
    each stream; returns its rows, to compare after a Testing decision.

    A draft has none, so it is forged, as only the schema owner could. Its
    pledge is Ignored, its limitations Ignored and its request Handled, so no
    live item is at the stage its Testing twin starts at.
    """
    before = {table: all_ids(table) for table in TOUCHED}
    staff = uuid4()
    common = {"actor_id": staff}
    with unguarded():
        live = live_submission(submission, submission.family)
        FamilyCampaign.objects.filter(pk=submission.family_id).update(
            effective_submission_id=live.pk, first_live_submission_id=live.pk
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT stewardship_pledge_answer_v1(answers,annual_pledge)::text "
                "FROM stewardship_submission WHERE id=%s",
                [live.pk],
            )
            (pledged,) = cursor.fetchone()
        review = PledgeReview.objects.create(
            family_id=live.family_id,
            submission=live,
            sequence=1,
            request_key=uuid4(),
            action="ignore",
            decision="ignored",
            entered=False,
            answer={},
            marked_pledge_known=False,
            **common,
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE stewardship_pledge_review SET answer=%s::jsonb WHERE id=%s",
                [pledged, review.pk],
            )
        for kind, key in (("family", ""), ("member", "3")):
            LimitationReview.objects.create(
                family_id=live.family_id,
                submission=live,
                kind=kind,
                member_key=key,
                expected_version=0,
                request_key=uuid4(),
                decision="ignored",
                **common,
            )
        item = AdditionalInformationItem.objects.create(
            submission=live,
            text=live.answers["additional_information"],
            follow_up_needed=True,
            followed_up_at=live.submitted_at,
        )
        AdditionalInformationRevision.objects.create(
            item=item,
            expected_version=1,
            request_key=uuid4(),
            follow_up_needed=True,
            followed_up=True,
            review_decision="accepted",
            followed_up_at=live.submitted_at,
            followed_up_by_id=staff,
            **common,
        )
    made = {table: all_ids(table) - before[table] for table in TOUCHED}
    return SimpleNamespace(
        submission=live,
        item=item,
        rows={table: rows_of(table, ids) for table, ids in made.items()},
    )


def unchanged(twin):
    """Whether every row ``live_twin`` made reads exactly as it did."""
    return all(
        rows_of(table, [row[0] for row in rows]) == rows
        for table, rows in twin.rows.items()
    )


@pytest.fixture
def rehearsal(response_service, google):
    """A Testing answer of each stream, its live twin, an Administrator's
    browser and principal: the answer pledges $2,222.00, asks for a call and
    says that the Family can't attend and Member 3 can't serve."""
    harness = response_service
    financial_source(
        harness, modules=MODULES, options=map(asdict, OPTIONS), selected=(4, 9)
    )
    sent = answer(harness, "2,222.00", "Please call us", attend=False, serve=False)
    twin = live_twin(sent)
    browser, signed = signed_in()
    assert signed.status_code == 302
    return SimpleNamespace(
        harness=harness,
        campaign_id=harness.campaign.pk,
        sent=sent,
        twin=twin,
        browser=browser,
        admin=actor(harness, ("administrator",), ()),
        scope=counted_now(harness.campaign.pk),
    )


def items(found, scope=None):
    """Each page's rows in ``scope`` (the rehearsal's when None), as the web
    login reads them: {name: (item id, version, stage)}."""
    scope = scope or found.scope

    def read():
        """The three streams' own page reads."""
        pledges, _ = pledge_rows(found.campaign_id, found.admin, scope=scope)
        limited = answer_rows(
            limitations_report(
                found.campaign_id,
                LimitationsQuery(),
                found.admin,
                contributions=False,
                scope=scope,
            ),
            scope=scope,
        )
        _, asked, _ = requests(
            found.campaign_id,
            InformationWorklist(stage=EVERY_REQUEST),
            history=True,
            scope=scope,
        )
        return (
            {
                name: (row["id"], version_of(row["item"]), row["stage"])
                for name, row in zip(("pledge",), pledges, strict=False)
            }
            | {
                row["kind"]: (row["id"], row["version"], row["placement"].stage.value)
                for row in limited
            }
            | {
                f"request {row['text']}": (
                    str(row["id"]),
                    row["version"],
                    row["placement"].stage.value,
                )
                for row in asked
            }
        )

    return web(read)


ASKED = "request Please call us"
PAGES = {"pledge": PLEDGES, "family": LIMITATIONS, "member": LIMITATIONS, ASKED: QUEUE}


def send(browser, route, form):
    """Post one decision as the web login; its (status, body)."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = search(browser, route, form)
    return response.status_code, body


def act(found, name, action, stage, *, as_bulk=False, **fields):
    """Decide the rehearsal's item ``name`` as its page's button does, and
    check the stage it reaches."""
    item, version, _ = items(found)[name]
    form = (
        bulk(item, version, action)
        if as_bulk
        else decide(item, str(version), action, **fields)
    )
    status, body = send(found.browser, PAGES[name], form)
    assert status == 200, (name, action, body[:400])
    assert items(found)[name][2] == stage, (name, action)
    if action == "back_to_review":
        # The notice names the stage that the undo leaves (#4447).
        where = "review" if stage == "to_review" else Stage(stage).label
        assert f" sent back to {where}.".encode() in body, (name, stage)
    return body


EDIT = {"value_amount": "1500.00", "value_frequency": "quarterly"}
LIVE_STAGES = {
    "pledge": "ignored",
    "family": "ignored",
    "member": "ignored",
    ASKED: "handled",
}


def stages(found, scope=None):
    """Each item's stage alone."""
    return {name: row[2] for name, row in items(found, scope).items()}


def test_every_pledge_action_works_on_a_testing_pledge(rehearsal):
    """Accept, Back to review, Edit, Ignore, a bulk Accept, Entered by hand
    and its undo record what they record on a live pledge, audited; Financial
    stewardship counts an Edit in force; the same Family's live pledge and
    its decision are never read or changed."""
    found = rehearsal
    audited = AuditEvent.objects.filter(event_type="pledge_review_updated")
    assert items(found)["pledge"] == (str(found.sent.pk), 1, "to_review")
    body = act(found, "pledge", "accept", "to_enter_by_hand")
    assert b"data-testing-answers" in body and b"data-row-action=" in body
    act(found, "pledge", "back_to_review", "to_review")
    act(found, "pledge", "edit", "to_enter_by_hand", **EDIT)

    def total(scope):
        """Financial stewardship's total of one scope, as an Administrator."""
        values = found.harness.campaign.active_configuration.values
        page = web(
            lambda: financial_page(
                found.campaign_id,
                FinancialQuery(scope="historical"),
                found.admin,
                proof=None,
                parish_name="P",
                configuration=values,
                page_size=50,
                scope=scope,
            )
        )
        (row,) = page["rows"]
        return page["summary"]["annual_total"].display, row["edited"]

    live = ResponseScope(found.campaign_id)
    assert total(found.scope) == ("$1,500.00", True)
    assert total(live) == ("$2,222.00", False)
    act(found, "pledge", "back_to_review", "to_review")
    assert total(found.scope) == ("$2,222.00", False)
    act(found, "pledge", "ignore", "ignored")
    act(found, "pledge", "back_to_review", "to_review")
    act(found, "pledge", "accept", "to_enter_by_hand", as_bulk=True)
    act(found, "pledge", "entered_by_hand", "entered_by_hand")
    act(found, "pledge", "back_to_review", "to_enter_by_hand", note="Not yet")
    made = PledgeReview.objects.filter(submission=found.sent).order_by("sequence")
    # The Family's decisions share one row of numbers; the live one is 1.
    assert [row.sequence for row in made] == list(range(2, 11))
    assert audited.count() == len(made) == 9
    # The stored report figures count decisions on live pledges only.
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_pledge_review_watermark_v1(%s)", [found.campaign_id]
        )
        assert cursor.fetchone() == (1,)
    assert stages(found, live) == LIVE_STAGES and unchanged(found.twin)


def test_every_limitation_action_lands_on_the_testing_answer(rehearsal):
    """Accept, Handled, its undo, Ignore, Back to review and a bulk decision
    work on both kinds of answer. The page names a Testing answer with its
    rehearsal, so a decision on it never lands on the live answer of the same
    DUIDs, nor one on the live answer on it."""
    found = rehearsal
    shown = items(found)
    epoch = found.scope.rehearsal_epoch_id
    assert shown["family"][0] == answer_id(1, "family", epoch=epoch) != "f1"
    assert shown["member"][0] == answer_id(1, "member", "3", epoch=epoch) != "m1-3"
    for name in ("family", "member"):
        # Version 1: the live answer's decision is the first on these DUIDs.
        assert shown[name][1:] == (1, "to_review")
        act(found, name, "accept", "to_handle")
        act(found, name, "handled", "handled")
        act(found, name, "back_to_review", "to_handle", note="Not yet")
        act(found, name, "back_to_review", "to_review")
        act(found, name, "ignore", "ignored", as_bulk=True)
    live = ResponseScope(found.campaign_id)
    assert stages(found, live) == LIVE_STAGES and unchanged(found.twin)
    made = LimitationReview.objects.filter(submission=found.sent)
    assert made.count() == 10
    # A decision that names the live answer lands on it alone.
    kept = rows_of("stewardship_limitation_review", [row.pk for row in made])
    item, version, _ = items(found, live)["family"]
    assert item == "f1"
    status, body = send(
        found.browser, LIMITATIONS, decide(item, str(version), "back_to_review")
    )
    assert status == 200, body[:400]
    assert stages(found, live)["family"] == "to_review"
    assert stages(found)["family"] == "ignored"
    assert kept == rows_of("stewardship_limitation_review", [row.pk for row in made])


def test_every_request_action_works_on_a_testing_request(rehearsal):
    """A Testing form's text makes a request, which takes each decision; a new
    text replaces it and no text withdraws it, as live ones do, in its own
    rehearsal only."""
    found = rehearsal
    made = AdditionalInformationItem.objects.get(submission=found.sent)
    assert items(found)[ASKED] == (str(made.pk), made.version, "to_review")
    act(found, ASKED, "accept", "to_handle")
    act(found, ASKED, "handled", "handled")
    act(found, ASKED, "back_to_review", "to_handle", note="Not yet")
    act(found, ASKED, "back_to_review", "to_review")
    act(found, ASKED, "ignore", "ignored", as_bulk=True)
    # Its own page reads it, its history and where to decide it.
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = get(
            found.browser, reverse("admin:information_item", args=[made.pk])
        )
    assert response.status_code == 200 and b"data-testing-answers" in body
    assert b"Decide this request" in body and b"be decided: it was" not in body
    # The same text again keeps the request and its decision.
    again = {"attend": False, "serve": False}
    answer(found.harness, "2,222.00", "Please call us", **again)
    assert items(found)[ASKED][::2] == (str(made.pk), "ignored")
    second = answer(found.harness, "2,222.00", "Write to us", **again)
    made.refresh_from_db()
    assert made.disposition == "superseded"
    assert made.replacement.submission_id == second.pk
    assert stages(found)[ASKED] == "history"
    assert stages(found)["request Write to us"] == "to_review"
    answer(found.harness, "2,222.00", "", **again)
    made.replacement.refresh_from_db()
    assert made.replacement.disposition == "withdrawn"
    assert stages(found, ResponseScope(found.campaign_id)) == LIVE_STAGES
    assert unchanged(found.twin)


def test_a_later_testing_answer_reopens_only_its_own_items(rehearsal):
    """A Testing response that answers the other way ends the Testing
    decisions only: the live ones stay in force, and the other way round a
    live decision never places a Testing item."""
    found = rehearsal
    for name, stage in (
        ("pledge", "to_enter_by_hand"),
        ("family", "to_handle"),
        ("member", "to_handle"),
    ):
        act(found, name, "accept", stage)
    # Sent again as it was, each decision holds.
    again = {"attend": False, "serve": False}
    answer(found.harness, "2,222.00", "Please call us", **again)
    held = stages(found)
    assert (held["pledge"], held["family"], held["member"]) == (
        "to_enter_by_hand",
        "to_handle",
        "to_handle",
    )
    answer(found.harness, "3,000.00", "Please call us")
    changed = stages(found)
    assert changed["pledge"] == "to_review"
    assert "family" not in changed and "member" not in changed
    answer(found.harness, "3,000.00", "Please call us", **again)
    back = stages(found)
    assert (back["family"], back["member"]) == ("to_review", "to_review")
    # The live answer was saved after this one and pledges another amount,
    # which does not reopen the Testing pledge.
    act(found, "pledge", "accept", "to_enter_by_hand")
    assert stages(found, ResponseScope(found.campaign_id)) == LIVE_STAGES
    assert unchanged(found.twin)


def test_the_testing_form_shows_the_reviewed_pledge(rehearsal):
    """A Family that signs in again in the rehearsal sees the reviewer's
    pledge, as on a live form, and sending it back as shown keeps the Edit."""
    found = rehearsal
    act(found, "pledge", "edit", "to_enter_by_hand", **EDIT)
    client, response = login(found.harness.code)
    harness = replace(found.harness, client=client, request=response.wsgi_request)
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        shown = answers["financial"]
        assert Decimal(shown["annual_pledge"].replace(",", "")) == 1500
        assert shown["frequency"] == "quarterly"
        sent = respond(harness, form, answers)
    assert sent.mode == "test" and sent.reviewed_view
    item, _, stage = items(found)["pledge"]
    assert (item, stage) == (str(sent.pk), "to_enter_by_hand")


def test_a_text_sent_before_0238_is_read_only_until_the_next_response(rehearsal):
    """A Testing answer saved by an earlier release has no stored request: the
    list and its page show it with the reason and no action, the menu does not
    count it and a decision sent anyway is refused. The Family's next
    response, the same text included, makes the request."""
    found = rehearsal
    with unguarded():
        AdditionalInformationItem.objects.filter(submission=found.sent).delete()
    assert items(found)[ASKED] == (str(found.sent.pk), 0, "to_review")
    reason = b"This can&#x27;t be decided: it was sent before Testing requests"
    page = reverse("admin:information_item", args=[found.sent.pk])
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        _, listed = search(found.browser, QUEUE, {"stage": "all"})
        _, alone = get(found.browser, page)
        assert start_review(found.browser, stream="information")[0].status_code == 200
    assert reason in listed and b"data-row-action=" not in listed
    # The reason is the line under the row's stage, once: not in the
    # Family's clamped words, nor in their Show all bubble.
    assert listed.count(reason) == 1
    stage = listed.split(b'class="stage-cell"')[1].split(b"</td>")[0]
    assert reason in stage
    assert reason in alone and b"Decide this request" not in alone
    assert not ReviewRun.objects.exists()
    panel = tab(found.browser, found.sent.family_id, "other")
    assert "Please call us" in panel and "hub-other-information-row" not in panel
    # The hub's Additional tab says why after the row's stage.
    assert panel.count(reason.decode()) == 1
    assert menu(found).get("information_queue", 0) == 0
    before = every_row()
    for version, refused in (("0", 400), ("1", 403)):
        form = decide(found.sent.pk, version)
        assert send(found.browser, QUEUE, form)[0] == refused
    assert before == every_row()
    again = answer(
        found.harness, "2,222.00", "Please call us", attend=False, serve=False
    )
    made = AdditionalInformationItem.objects.get(submission=again)
    assert items(found)[ASKED] == (str(made.pk), made.version, "to_review")
    act(found, ASKED, "accept", "to_handle")
    assert menu(found)["information_queue"] == 0


STREAMS = (
    Stream.FINANCIAL,
    Stream.CANNOT_PARTICIPATE,
    Stream.ADDITIONAL_INFORMATION,
)
ENTRIES = ("information_queue", "limitations_report", "pledges_to_enter")


def menu(found, mode="testing"):
    """The three entries' open counts, as the web login reads them."""
    offered = [SimpleNamespace(name=name, url="/x/") for name in ENTRIES]
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        counts = admin_context._open_counts(
            SimpleNamespace(), found.admin, offered, found.harness.campaign, mode
        )
    return {name: counts.get(name, 0) for name in ENTRIES}


def test_the_menu_and_my_review_work_count_the_rehearsals_items(rehearsal):
    """The badges and the cards count what the pages list in each mode, and
    move as the items are decided."""
    found = rehearsal

    def cards(scope):
        """My review work's counts of the three streams."""
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            counts = read_counts(found.admin, found.campaign_id, scope)
        return {
            stream: {key: n for key, n in (counts[stream] or {}).items() if n}
            for stream in STREAMS
        }

    assert menu(found) == dict(zip(ENTRIES, (1, 2, 1), strict=True))
    assert menu(found, "production") == dict.fromkeys(ENTRIES, 0)
    first = cards(found.scope)
    act(found, "pledge", "accept", "to_enter_by_hand")
    act(found, "family", "accept", "to_handle")
    act(found, ASKED, "accept", "to_handle")
    assert menu(found) == dict(zip(ENTRIES, (0, 1, 0), strict=True))
    now = cards(found.scope)
    assert now != first
    assert now[Stream.FINANCIAL]["to_enter_by_hand"] == 1
    assert (
        "to_enter_by_hand"
        not in cards(ResponseScope(found.campaign_id))[Stream.FINANCIAL]
    )
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        _, body = get(found.browser, reverse("admin:index"))
    text = body.decode()
    assert "reviewed one at a time yet" not in text
    assert "data-review-wizard-link" in text


def test_the_hub_decides_the_financial_and_additional_tabs(rehearsal):
    """Each tab's own dialog decides its Testing item, and the live answers
    beside them stay."""
    found = rehearsal
    family = found.sent.family_id
    shown = items(found)
    for key, prefix, name, reached in (
        ("financial", "hub-financial-pledges", "pledge", "to_enter_by_hand"),
        ("other", "hub-other-limitations", "family", "to_handle"),
        ("other", "hub-other-limitations", "member", "to_handle"),
        ("other", "hub-other-information", ASKED, "to_handle"),
    ):
        panel = tab(found.browser, family, key)
        row = f"{prefix}-row-{shown[name][0]}"
        action, fields = dialog_fields(panel, f"{prefix}-decide")
        assert action == PAGES[name]
        chosen = fields | icon(panel, row, "accept") | {"note": ""}
        status, body = send(found.browser, action, chosen)
        assert status == 200 and b"accepted." in body, (name, body[:400])
        assert items(found)[name][2] == reached
        drawn = tab(found.browser, family, key).split(f'id="{row}"')[1]
        assert 'aria-pressed="true"' in re.split(r"</tr>|</p>", drawn)[0]
    assert unchanged(found.twin)


def test_review_one_at_a_time_runs_on_testing_items(rehearsal):
    """A run of each stream holds the rehearsal's items, its pages draw them
    under the notice with their actions, and one is decided from its page. A
    run left open when the rehearsal ends lists nothing, its in-place redraw
    is refused and its item can't be decided."""
    found = rehearsal
    shown = items(found)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        _, body = get(found.browser, START)
    assert b"data-testing-answers" in body and b'id="review-wizard-start"' in body
    left = []
    for stream, names, prefix in (
        ("pledges", ("pledge",), "hub-financial-pledges"),
        ("limitations", ("family", "member"), "hub-other-limitations"),
        ("information", (ASKED,), "hub-other-information"),
    ):
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            response, _ = start_review(found.browser, stream=stream)
        assert response.status_code == 303, stream
        stored = ReviewRun.objects.get(pk=location(response)[1]["run"])
        assert [item for subject in stored.subjects for item in subject["items"]] == [
            shown[name][0] for name in names
        ]
        for position, name in enumerate(names, start=1):
            address = f"{START}{position}/?run={stored.pk}"
            with task_login(ServiceRole.WEB, exact=True, reconnect=True):
                response, body = get(found.browser, address)
            page = body.decode()
            assert response.status_code == 200 and "data-testing-answers" in page
            row = f"{prefix}-row-{shown[name][0]}"
            action, fields = dialog_fields(page, f"{prefix}-decide")
            chosen = fields | icon(page, row, "accept") | {"note": ""}
            status, body = send(found.browser, action, chosen)
            assert status == 200, (name, body[:400])
            assert items(found)[name][2] != "to_review"
            left.append((chosen, action))
        # The page's own name for its answers, which its redraws send back.
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            _, body = get(found.browser, address)
            token = DRAWN.search(body).group(1)
            redraw = get(found.browser, address, **in_place(token))
        assert redraw[0].status_code == 200
    assert unchanged(found.twin)
    end_rehearsal(found.harness)
    before = every_row()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = get(found.browser, address)
        assert b"data-row-action=" not in body and b"Please call us" not in body
        assert b"No longer listed" in body
        assert get(found.browser, address, **in_place(token))[0].status_code == 410
        refused = start_review(found.browser, stream="pledges")
    assert refused[0].status_code == 409 and b"Going live is under way" in refused[1]
    chosen, action = left[-1]
    assert send(found.browser, action, chosen | {"request_key": str(uuid4())})[0] == 403
    assert before == every_row()


def attempts(shown):
    """Every decision's form on these items, by page."""
    forms = []
    for name, actions in (
        ("pledge", ("accept", "edit", "ignore", "entered_by_hand", "back_to_review")),
        ("family", ("accept", "ignore", "handled", "back_to_review")),
        ("member", ("accept", "ignore", "handled", "back_to_review")),
        (ASKED, ("accept", "ignore", "handled", "back_to_review")),
    ):
        item, version, _ = shown[name]
        for action in actions:
            fields = EDIT if action == "edit" else {"note": "Again"}
            forms.append(
                (PAGES[name], decide(item, str(version), action, **fields)),
            )
        forms.append((PAGES[name], bulk(item, version, "accept")))
    return forms


def forged(found, staff):
    """Each record a decision writes, sent straight to its SQL guard."""
    sent = found.sent
    item = AdditionalInformationItem.objects.get(submission=sent)
    common = {"request_key": uuid4(), "actor_id": staff}
    return (
        lambda: PledgeReview.objects.create(
            family_id=sent.family_id,
            submission=sent,
            sequence=2,
            action="ignore",
            decision="ignored",
            entered=False,
            answer={},
            marked_pledge_known=False,
            **common,
        ),
        lambda: LimitationReview.objects.create(
            family_id=sent.family_id,
            submission=sent,
            kind="family",
            expected_version=1,
            decision="ignored",
            **common,
        ),
        lambda: AdditionalInformationRevision.objects.create(
            item=item,
            expected_version=item.version,
            follow_up_needed=False,
            followed_up=False,
            review_decision="ignored",
            **common,
        ),
    )


def guarded(write, *, admitted):
    """Send one forged record as the web login, rolled back; whether its own
    guard answered as expected."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        if admitted:
            with transaction.atomic():
                with work_transaction():
                    write()
                transaction.set_rollback(True)
            return True
        with pytest.raises(DatabaseError, match="authority"), work_transaction():
            write()
            transaction.set_rollback(True)
    return True


@pytest.mark.parametrize("ended", ["gate", "again", "production"])
def test_an_ended_rehearsals_items_take_no_decision(rehearsal, ended):
    """With the go-live gate closed, once a new rehearsal follows a stopped
    go-live, and in Production, every decision on the rehearsal's items is
    refused by the pages, the service and each SQL guard, and nothing is
    recorded. A ParishSoft refresh doesn't check its pledge either."""
    found = rehearsal
    shown = items(found)
    writes = forged(found, found.admin.identity)
    for write in writes:
        assert guarded(write, admitted=True)
    if ended == "production":
        with unguarded(), connection.cursor() as cursor:
            cursor.execute(
                "UPDATE stewardship_system_configuration SET mode=%s", [ended]
            )
    else:
        end_rehearsal(found.harness, again=ended == "again")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM stewardship_pledge_refresh_items_v2(%s,NULL,NULL) "
            "WHERE submission_id=%s",
            [found.campaign_id, found.sent.pk],
        )
        assert cursor.fetchone() == (0,)
    before = every_row()
    for route, form in attempts(shown):
        assert send(found.browser, route, form)[0] == 403, (route, form)
    for write in writes:
        assert guarded(write, admitted=False)
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(PermissionError),
    ):
        decide_limitations(
            found.harness.service.store,
            found.admin.identity,
            found.campaign_id,
            "accept",
            {shown["family"][0]: shown["family"][1]},
            note="",
            request_key=uuid4(),
        )
    assert before == every_row()


def test_rehearsals_never_share_their_decisions(rehearsal):
    """The current rehearsal's items start To review whatever an earlier one
    decided, and its decisions leave the earlier ones as they were."""
    found = rehearsal
    for name, action, stage in (
        ("pledge", "ignore", "ignored"),
        ("family", "ignore", "ignored"),
        ("member", "ignore", "ignored"),
        (ASKED, "ignore", "ignored"),
    ):
        act(found, name, action, stage)
    earlier, kept, stale = found.scope, every_row(), items(found)
    end_rehearsal(found.harness, again=True)
    found.scope = counted_now(found.campaign_id)
    assert found.scope.rehearsal_epoch_id != earlier.rehearsal_epoch_id
    found.sent = answer(
        found.harness, "2,222.00", "Please call us", attend=False, serve=False
    )
    assert set(stages(found).values()) == {"to_review"}
    # A page left open since the earlier rehearsal names its own answers: the
    # decision is refused, even at the version the same DUIDs are now at.
    for name in ("family", "member"):
        now, version, _ = items(found)[name]
        assert now != stale[name][0]
        for action in ("accept", "back_to_review"):
            form = decide(stale[name][0], str(version), action, note="Again")
            assert send(found.browser, LIMITATIONS, form)[0] == 403
    assert set(stages(found).values()) == {"to_review"}
    for name in ("pledge", "family", "member", ASKED):
        reached = "to_enter_by_hand" if name == "pledge" else "to_handle"
        act(found, name, "accept", reached)
    assert set(stages(found, earlier).values()) == {"ignored"}
    now = every_row()
    for table, rows in kept.items():
        assert rows_of(table, [row[0] for row in rows]) == rows
        assert len(now[table]) >= len(rows)


def timeline_lines(found, subject):
    """The hub Timeline's review lines in the rehearsal's scope whose
    details start with ``subject``, as (What happened, Details), read as
    the restricted web login."""
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        transaction.atomic(),
    ):
        values = scope_values(found.scope, found.sent.family_id)
        lines, _ = read_reviews(values, found.admin)
    return [
        (str(what), detail) for _at, what, detail in lines if detail.startswith(subject)
    ]


def test_the_timeline_words_a_decision_from_its_own_rehearsal(rehearsal):
    """A limitation's Accept reads as the undo of a Handled only when the
    newest earlier decision on its own rehearsal's answers is that Handled
    (#3151, review of slice 3 part 2). An answer's decisions are numbered
    across rehearsals, so the one numbered just before can be an earlier
    rehearsal's: there an Accept, then Handled; a new rehearsal's first
    Accept reads Accepted, and its own undo of Handled Back to review."""
    found = rehearsal
    act(found, "family", "accept", "to_handle")
    act(found, "family", "handled", "handled")
    end_rehearsal(found.harness, again=True)
    found.scope = counted_now(found.campaign_id)
    found.sent = answer(
        found.harness, "2,222.00", "Please call us", attend=False, serve=False
    )
    assert stages(found)["family"] == "to_review"
    act(found, "family", "accept", "to_handle")
    attend = "Cannot attend Mass or prayer services for the Family; "
    assert [what for what, _ in timeline_lines(found, attend)] == ["Accepted"]
    act(found, "family", "handled", "handled")
    act(found, "family", "back_to_review", "to_handle", note="Not yet")
    assert [what for what, _ in timeline_lines(found, attend)] == [
        "Accepted",
        "Handled",
        "Back to review",
    ]


def test_a_refresh_checks_testing_pledges_until_go_live(rehearsal):
    """A refresh checks a To review pledge and an entered one among the
    rehearsal's answers, and confirms the entered one. Once Start go-live
    closed the gate it checks neither, and the open check's guard refuses
    the worker itself."""
    found = rehearsal
    refresh(found.harness, "50.00")
    opened = PledgeOpenCheck.objects.get(submission=found.sent)
    assert (opened.outcome, opened.observed) == ("conflict", Decimal("50.00"))
    assert items(found)["pledge"][2] == "conflict"
    act(found, "pledge", "accept", "to_enter_by_hand")
    act(found, "pledge", "entered_by_hand", "entered_by_hand")
    refresh(found.harness, "2222.00")
    checked = PledgeRefreshCheck.objects.get(review__submission=found.sent)
    assert checked.outcome == "confirmed"
    assert items(found)["pledge"][2] == "confirmed"
    act(found, "pledge", "back_to_review", "to_enter_by_hand", note="Not yet")
    with unguarded():
        FamilyCampaign.objects.filter(pk=found.sent.family_id).update(
            effective_submission_id=None, first_live_submission_id=None
        )
    status = queued(found.harness)
    testing = (PledgeOpenCheck.objects.count(), PledgeRefreshCheck.objects.count())
    refresh(found.harness, "75.00")
    assert testing == (
        PledgeOpenCheck.objects.count(),
        PledgeRefreshCheck.objects.count(),
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM stewardship_pledge_refresh_items_v2(%s,NULL,NULL)",
            [found.campaign_id],
        )
        assert cursor.fetchone() == (0,)
    assert run(status)


def everything(harness):
    """An answer with an item of every stream: Member 3's first name, their
    leaving Ministry 4, a pledge, a request for a call and a Family
    that can't attend."""
    client, response = login(harness.code)
    harness = replace(harness, client=client, request=response.wsgi_request)
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        offered = [o["id"] for o in form["financial"]["options"] if not o["free_text"]]
        answers["members"]["3"]["first_name"] = "Requested"
        answers["ministries"]["members"]["3"] = {"join": [], "leave": [4]}
        answers["financial"] = {
            "annual_pledge": "2,222.00",
            "frequency": "monthly",
            "shares": {offered[0]: ""},
        }
        answers["additional_information"] = "Please call us"
        answers["cannot_attend"] = True
        return respond(harness, form, answers)


def test_a_whole_rehearsal_leaves_nothing_after_go_live(response_service, google):
    """Submit, start a review one at a time, decide every stream's item,
    refresh and go live: no Testing answer or record made from one is
    left, and the same Family's live answer and its decisions stay."""
    harness = response_service
    financial_source(
        harness, modules=MODULES, options=map(asdict, OPTIONS), selected=(4, 9)
    )
    sent = everything(harness)
    twin = live_twin(sent)
    browser, _ = signed_in()
    found = SimpleNamespace(
        harness=harness,
        campaign_id=harness.campaign.pk,
        sent=sent,
        twin=twin,
        browser=browser,
        admin=actor(harness, ("administrator",), ()),
        scope=counted_now(harness.campaign.pk),
    )
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        assert start_review(browser, stream="pledges")[0].status_code == 303
    change = sent.proposedchange_set.get(field="first_name")
    leave = MinistryRequest.objects.get(submission=sent)
    ministries = reverse("admin:ministry_report")
    for route, item in ((CENSUS, change), (ministries, leave)):
        form = decide(item.pk, str(item.version))
        assert send(browser, route, form)[0] == 200
    refresh(harness, "50.00")
    for steps in (
        ("pledge", "edit", "to_enter_by_hand", EDIT),
        ("pledge", "entered_by_hand", "entered_by_hand", {}),
        ("family", "accept", "to_handle", {}),
        ("family", "handled", "handled", {}),
        (ASKED, "accept", "to_handle", {}),
    ):
        name, action, stage, fields = steps
        act(found, name, action, stage, **fields)
    refresh(harness, "75.00")
    made = {
        PledgeReview: "submission",
        PledgeOpenCheck: "submission",
        PledgeRefreshCheck: "review__submission",
        LimitationReview: "submission",
        AdditionalInformationItem: "submission",
        AdditionalInformationRevision: "item__submission",
        ProposalReview: "proposal__submission",
        MinistryWorkflowRevision: "request__submission",
    }
    for model, path in made.items():
        assert model.objects.filter(**{path: sent}).exists(), model
    assert ReviewRun.objects.exists()
    assert run(queued(harness))
    assert not Submission.objects.filter(mode="test").exists()
    for model, path in made.items():
        assert not model.objects.filter(**{f"{path}__mode": "test"}).exists(), model
    assert not ReviewRun.objects.exists()
    assert unchanged(twin)
    with work_transaction():
        assert not any_testing_record_left(harness.campaign.pk)


# --------------------------------------------------------- frozen file 0238

TEXT = FROZEN.read_text(encoding="utf-8")
REPLACED = re.findall(r"^CREATE OR REPLACE FUNCTION public\.(\w+)\(", TEXT, re.M)
ADDED = {
    "stewardship_pledge_review_states_v2": "uuid,text,uuid,uuid",
    "stewardship_pledge_stages_v2": "uuid,text,uuid,uuid",
    "stewardship_information_report_v3": "uuid,jsonb,text,uuid,integer,uuid,integer",
}
# The live selections, which 0238 makes read through its scoped ones (not
# its two readers of Testing requests, which read no live answers).
SELECTIONS = [
    name
    for name in REPLACED
    if not re.search("_guard_|_successor_|_effects_|_capture_|_requests_", name)
]
REFRESH_ITEMS = "public.stewardship_pledge_refresh_items_v2(uuid,uuid,uuid)"
REQUESTS = "public.stewardship_report_email_requests_v3(uuid,uuid,timestamptz,uuid)"


def earlier_successor():
    """The successor guard as the fresh-install baseline held it before 0238,
    the one definition no earlier frozen file has."""
    name = "stewardship_response_successor_v1"
    start = TEXT.index(f"CREATE OR REPLACE FUNCTION public.{name}(")
    body = TEXT[start : TEXT.index("\n$$;", start) + len("\n$$;")]
    # The second such comparison: the first is a census change's, from before.
    scoped = re.compile(
        r"later\.mode=earlier\.mode\s+AND later\.rehearsal_epoch_id "
        r"IS NOT DISTINCT FROM earlier\.rehearsal_epoch_id"
    )
    _, found = scoped.finditer(body)
    live = "later.mode='live' AND earlier.mode='live'"
    return body[: found.start()] + live + body[found.end() :]


# The selections 0238 first wrote with each Family's response joined
# through a CASE (#3151, integrated review), and the lookups that replaced
# those joins.
JOINED = (
    "stewardship_pledge_review_states_v2",
    "stewardship_financial_report_v2",
    "stewardship_limitations_report_v3",
)
LOOKUP = re.compile(
    r"JOIN LATERAL \(SELECT [^\n]*? FROM stewardship_submission (s|first)\n"
    r"\s+WHERE (s|first)\.id="
)
LOOKUP_END = re.compile(r"\n\s+LIMIT 1\) (s|first) ON true")


def joined_through_case(name):
    """``name`` as 0238 first wrote it: each per-Family response lookup
    back as the plain join through the CASE, which the planner turned
    into a scan of every Family per response."""
    start = TEXT.index(f"FUNCTION public.{name}(")
    end = min(
        found + len(marker)
        for marker in ("\n$$;", "END $$;")
        if (found := TEXT.find(marker, start)) >= 0
    )
    body = "CREATE OR REPLACE " + TEXT[start:end]
    body, joins = LOOKUP.subn(r"JOIN stewardship_submission \1 ON \1.id=", body)
    body, ends = LOOKUP_END.subn("", body)
    assert joins == ends == (2 if name == "stewardship_financial_report_v2" else 1)
    return body


@pytest.mark.parametrize(
    "stale",
    [
        *REPLACED,
        *ADDED,
        *(f"{name} joined" for name in JOINED),
        "rights",
        "requests rights",
        "grants",
        "jit",
    ],
)
@pytest.mark.usefixtures("before_0276")
def test_migration_0238_self_check_refuses_the_old_definitions(db, stale):
    """0238's DO block passes on the schema before 0308, and refuses each
    function as it was before (the report emails' and the export's readers
    of Testing requests included), a missing new one, a definer function
    that lost its rights, one whose grants changed, a pledge selection
    that runs with JIT and a selection that joins each Family's response
    through a CASE again."""
    acl = re.search(r"^SELECT set_config\(.*?, true\);", TEXT, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?\$check\$;", TEXT, re.M | re.S)[0]
    if stale.endswith(" joined"):
        statement = joined_through_case(stale.removesuffix(" joined"))
    elif stale in ADDED:
        statement = f"DROP FUNCTION public.{stale}({ADDED[stale]})"
    elif stale == "stewardship_response_successor_v1":
        statement = earlier_successor()
    elif stale in REPLACED:
        statement = definition_before("0238", stale)
    else:
        statement = {
            "rights": f"ALTER FUNCTION {REFRESH_ITEMS} SECURITY INVOKER",
            "requests rights": f"ALTER FUNCTION {REQUESTS} SECURITY INVOKER",
            "grants": f"GRANT EXECUTE ON FUNCTION {REFRESH_ITEMS} TO PUBLIC",
            "jit": "ALTER FUNCTION public.stewardship_pledge_stages_v2"
            "(uuid,text,uuid,uuid) RESET jit",
        }[stale]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute(DERIVED_BEFORE_0308)
        cursor.execute(acl)
        cursor.execute(check)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match="Migration 0238"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)


@pytest.mark.usefixtures("before_0276")
def test_live_selections_read_as_they_did_before_0238(response_service, google):
    """On one live campaign with decisions of every stream in force, each
    selection 0238 replaced returns exactly what its earlier body returns."""
    harness = response_service
    financial_source(
        harness, modules=MODULES, options=map(asdict, OPTIONS), selected=(4, 9)
    )
    harness = activate_response_service(harness)
    sent = everything(harness)
    assert sent.mode == "live"
    browser, _ = signed_in()
    found = SimpleNamespace(
        browser=browser,
        campaign_id=harness.campaign.pk,
        admin=actor(harness, ("administrator",), ()),
        scope=ResponseScope(harness.campaign.pk),
    )
    for name, action, stage, fields in (
        ("pledge", "edit", "to_enter_by_hand", EDIT),
        ("pledge", "entered_by_hand", "entered_by_hand", {}),
        ("family", "accept", "to_handle", {}),
        ("family", "handled", "handled", {}),
        (ASKED, "accept", "to_handle", {}),
    ):
        act(found, name, action, stage, **fields)
    refresh(harness, "75.00")
    filters = FinancialQuery(scope="historical").sql_filters()
    asked = InformationWorklist(stage=EVERY_REQUEST).information.form_values()
    reads = {
        "pledge_review_states_v1(%(c)s)": {},
        "pledge_stages_v1(%(c)s)": {},
        "pledge_refresh_items_v2(%(c)s,NULL,NULL)": {},
        "pledge_review_watermark_v1(%(c)s)": {},
        "financial_report_v2(%(c)s,%(p)s::jsonb,'live',NULL,NULL,NULL)": {
            "filters": filters,
            "proof": None,
        },
        "limitations_report_v2(%(c)s,%(p)s::jsonb)": LimitationsQuery().form_values(),
        "information_report_v2(%(c)s,%(p)s::jsonb)": {
            "filters": asked,
            "history": False,
        },
    }

    def read(cursor):
        """Every selection's result, without the time it was read."""
        results = {}
        for call, parameters in reads.items():
            cursor.execute(
                f"SELECT to_jsonb(r)::text FROM stewardship_{call} r",
                {"c": harness.campaign.pk, "p": json.dumps(parameters)},
            )
            rows = [json.loads(row[0]) for row in cursor.fetchall()]
            for row in rows:
                if isinstance(row, dict) and "metadata" in row:
                    row["metadata"].pop("observed_at", None)
                    # 0246 (#3300) has said the order of the heads since.
                    row["metadata"].pop("heads_order", None)
                if call.startswith("information_report"):
                    # 0300 (#4321) has said each request's last decision since.
                    for request in row["rows"]:
                        for key in ("review_decision", "decided_at", "decided_by"):
                            request.pop(key, None)
            results[call] = rows
        return results

    with transaction.atomic(), connection.cursor() as cursor:
        now = read(cursor)
        put_back_0238(cursor, SELECTIONS)
        for name, arguments in ADDED.items():
            cursor.execute(f"DROP FUNCTION public.{name}({arguments})")
        before = read(cursor)
        transaction.set_rollback(True)
    assert now == before
    assert now["pledge_stages_v1(%(c)s)"][0]["stage"] == "entered_incorrectly"
    assert all(rows and rows != [None] for rows in now.values())


# Families seeded for the pledge read's plan check below: enough that a scan
# per Family costs a thousand times one Family's rows.
SEEDED = 1000

# Copies of one Family and its live response, each new Family with its own
# effective response and, for three in five of them, one or two decisions.
SEED = """
INSERT INTO stewardship_family_campaign
SELECT (jsonb_populate_record(f, jsonb_build_object(
    'id', md5('family' || g)::uuid, 'family_duid', 900000 + g,
    'correlation_id', gen_random_uuid(),
    'effective_submission_id', md5('response' || g)::uuid,
    'first_live_submission_id', md5('response' || g)::uuid))).*
FROM stewardship_family_campaign f, generate_series(1, %(n)s) g
WHERE f.id = %(family)s;
INSERT INTO stewardship_submission
SELECT (jsonb_populate_record(s, jsonb_build_object(
    'id', md5('response' || g)::uuid, 'family_id', md5('family' || g)::uuid,
    'baseline_id', gen_random_uuid(), 'correlation_id', gen_random_uuid(),
    'campaign_sequence', 100000 + g, 'prior_submission_id', NULL))).*
FROM stewardship_submission s, generate_series(1, %(n)s) g
WHERE s.id = %(response)s;
INSERT INTO stewardship_pledge_review (id, correlation_id, actor_id, family_id,
    submission_id, sequence, request_key, action, decision, entered, answer,
    marked_pledge_known, note)
SELECT gen_random_uuid(), gen_random_uuid(), gen_random_uuid(),
    md5('family' || g)::uuid, md5('response' || g)::uuid, k, gen_random_uuid(),
    'accept', 'accepted', false,
    stewardship_pledge_answer_v1(s.answers, s.annual_pledge), false, ''
FROM stewardship_submission s, generate_series(1, %(n)s) g,
    generate_series(1, 1 + g %% 2) k
WHERE s.id = %(response)s AND g %% 5 < 3;
"""


def test_a_pledge_read_finds_each_familys_decision_by_itself(response_service, google):
    """The pledge selection's rows grow with the campaign's Families, not
    with their square (#3151, review of slice 3 part 2).

    0238's first body found each Family's latest decision with a DISTINCT ON
    over every Family's decisions. The planner took the scoped current
    response for one row and rescanned that sorted set once per Family, so
    every pledge read (the menu, Home, a refresh and each decision's guard)
    slowed with the square of the Families. A rescan of sorted rows reads no
    table, so neither rows read nor wall-clock time on a loaded host tells
    the bodies apart; the rows each executed plan visits do. Over 1,000
    Families the first body visits about a million; one lookup per Family
    visits a few dozen each.
    """
    harness = response_service
    financial_source(
        harness, modules=MODULES, options=map(asdict, OPTIONS), selected=(4, 9)
    )
    harness = activate_response_service(harness)
    sent = everything(harness)
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            SEED, {"n": SEEDED, "family": sent.family_id, "response": sent.pk}
        )
    analyze_all()
    plans = nested_plans(
        "SELECT count(*) FROM stewardship_pledge_review_states_v1(%s)",
        [harness.campaign.pk],
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FILTER (WHERE in_force) FROM "
            "stewardship_pledge_review_states_v1(%s)",
            [harness.campaign.pk],
        )
        (decided,) = cursor.fetchone()
    # The seeded decisions are read: three in five Families have one.
    assert decided == SEEDED * 3 // 5
    visited = sum(rows_visited(plan) for plan in plans)
    assert visited <= 50 * SEEDED, visited


# An earlier live response of each seeded Family, which its effective one
# (SEED's, now its second) replaced: the scope's responses then outnumber
# the Families, as in a campaign where Families answer again.
EARLIER = """
UPDATE stewardship_submission SET family_version = 2
WHERE id IN (SELECT md5('response' || g)::uuid FROM generate_series(1, %(n)s) g);
INSERT INTO stewardship_submission
SELECT (jsonb_populate_record(s, jsonb_build_object(
    'id', md5('earlier' || g)::uuid, 'family_id', md5('family' || g)::uuid,
    'baseline_id', gen_random_uuid(), 'correlation_id', gen_random_uuid(),
    'campaign_sequence', 50000 + g, 'family_version', 1,
    'prior_submission_id', NULL))).*
FROM stewardship_submission s, generate_series(1, %(n)s) g
WHERE s.id = %(response)s;
UPDATE stewardship_family_campaign SET first_live_submission_id = md5('earlier'
    || (family_duid - 900000))::uuid
WHERE family_duid > 900000;
"""


def test_live_reads_find_each_familys_response_by_itself(response_service, google):
    """The menu's counts, the live Limitations read and the scoped
    Financial selection grow with the campaign's Families, not with their
    square (#3151, integrated review).

    0238's first bodies joined each Family to its response with
    ``s.id=CASE WHEN answers_mode='live' THEN ... END``. The planner cannot
    estimate the scope's ``IS NOT DISTINCT FROM``, took the scope's
    responses for one row and scanned every Family once per response; the
    menu runs the Limitations read on every Admin page, so in Production
    each one slowed with the square of the campaign. Over 1,000 Families
    with two responses each the first bodies visit four to eight million
    rows per read; one lookup per Family keeps each within 200 rows per
    Family, the 200,000 the test allows (the menu's read, the largest,
    measured 93,698).

    The test rewrites every response twice, once in the load's transaction
    and once after it, to leave dead rows beside the live ones, as a
    campaign's table has once its responses have changed. On a freshly
    loaded table the planner's costs favour a hash join even for the first
    bodies, so they stayed under the bound and the test would not catch
    them; with the dead rows they take the per-response scan and fail it.

    At the end every response has a "cannot participate" answer, so the
    Limitations read asks for each Family's current answers (0259, #3497). Twice
    the bound allows for that work, still far below a scan per Family.
    """
    harness = response_service
    financial_source(
        harness, modules=MODULES, options=map(asdict, OPTIONS), selected=(4, 9)
    )
    harness = activate_response_service(harness)
    sent = everything(harness)
    seeded = {"n": SEEDED, "family": sent.family_id, "response": sent.pk}
    # The two rewrites the docstring explains: the responses' table grows
    # to about 1,170 pages instead of 830.
    rewrite = "UPDATE stewardship_submission SET mode = mode"
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(SEED, seeded)
        cursor.execute(EARLIER, seeded)
        cursor.execute(rewrite)
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(rewrite)
    analyze_all()
    found = SimpleNamespace(
        harness=harness, admin=actor(harness, ("administrator",), ())
    )
    statements = []

    def record(execute, sql, params, many, context):
        """Keep the menu's counts statement as it ran."""
        if "stewardship_limitations_report_v3(" in sql:
            statements.append((sql, params))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(record):
        counts = menu(found, mode="production")
    # Every seeded Family's Cannot attend answer is counted, and Pledges.
    assert counts["limitations_report"] == SEEDED + 1
    assert counts["pledges_to_enter"] > 0
    assert len(statements) == 1
    filters = {"filters": FinancialQuery().sql_filters(), "proof": None}
    reads = {
        "menu": statements[0],
        "limitations": (
            "SELECT stewardship_limitations_report_v3(%s,%s::jsonb,'live',NULL)",
            [harness.campaign.pk, json.dumps(LimitationsQuery().form_values())],
        ),
        "financial": (
            "SELECT stewardship_financial_report_v2(%s,%s::jsonb,'live',NULL,NULL,50)",
            [harness.campaign.pk, json.dumps(filters)],
        ),
    }
    visited = {
        name: sum(map(rows_visited, nested_plans(statement, params)))
        for name, (statement, params) in reads.items()
    }
    assert max(visited.values()) <= 200 * SEEDED, visited
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_submission SET answers=jsonb_set(answers,'{service}',"
            """'{"members":{"3":{"cannot_serve":true}},"proposed_members":{}}')"""
        )
    analyze_all()
    statement, params = reads["limitations"]
    with connection.cursor() as cursor:
        cursor.execute(f"{statement}->'summary'->>'cannot_serve'", params)
        assert cursor.fetchone() == (str(SEEDED + 1),)
    worst = sum(map(rows_visited, nested_plans(statement, params)))
    assert worst <= 400 * SEEDED, worst
