"""Census changes and Ministry requests are reviewed in Testing (#3151).

While the site is in Testing mode, every census and Ministry review action
works on the current rehearsal's answers as it does on live ones, over HTTP as
the restricted web login: each records what a live one records, leaves every
live row as it was, and is counted by the menu and My review work. The same
action on an earlier rehearsal's item, or while go-live deletes the Testing
answers (the gate closed), is refused by the services and by each SQL guard.
A ParishSoft refresh checks and reconciles a Testing item only while its
rehearsal is open, Update ParishSoft plans its accepted changes and writes
nothing, and a whole rehearsal, from the form's submission through its review
to go-live's cleanup, leaves nothing behind. A review started beside a refresh
or Start go-live waits for it, and neither is lost to a deadlock. Frozen
migration 0235's closing check refuses each guard it replaced.
"""

import contextlib
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models import Q
from django.urls import reverse

from parishkit.stewardship.accounts import admin_context
from parishkit.stewardship.accounts.policy_models import PortalUser
from parishkit.stewardship.accounts.review_work import read_counts
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.cleanup_catalog import any_testing_record_left
from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    FamilyCampaign,
)
from parishkit.stewardship.campaigns.rehearsals import (
    invalidate_rehearsal,
    release_rehearsal_gate,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.admission import require_source_refresh
from parishkit.stewardship.pipeline import Stream
from parishkit.stewardship.reports.census_publication import plan_view, waiting
from parishkit.stewardship.reports.ministry_followup import my_ministries
from parishkit.stewardship.reports.response_dashboard import counted_now
from parishkit.stewardship.reports.review_run_models import ReviewRun
from parishkit.stewardship.responses import refresh_checks
from parishkit.stewardship.responses.census_additions import resolve_census_additions
from parishkit.stewardship.responses.census_review import decide_census_changes
from parishkit.stewardship.responses.models import (
    CensusAddition,
    CensusAdditionResolution,
    ProposalResolution,
    ProposalReview,
    ProposedChange,
    Submission,
)
from parishkit.stewardship.responses.publication_models import (
    PublicationEntity,
    PublicationField,
    PublicationPlan,
)
from parishkit.stewardship.responses.publication_tasks import (
    approved_changes,
)
from parishkit.stewardship.source.snapshot_models import SourceSnapshotPin
from parishkit.stewardship.workflows.models import (
    MinistryRequest,
    MinistryRosterEntry,
    MinistryWorkflowRevision,
    RefreshCheck,
)

from ..census_factory import address
from ..census_factory import member as new_member
from . import source_builders
from .auth_builders import signed_in, unguarded
from .cleanup_builders import queued, run
from .credential_builders import rehearse
from .lock_observer import wait_for_lock
from .response_builders import (
    answers_for,
    load_form,
    login,
    ministry_source,
    respond,
    start,
)
from .role_grants import web_login
from .source_builders import prepare, promote
from .task_logins import task_login
from .test_export_views_postgresql import post
from .test_hub_actions_postgresql import dialog_fields, icon, tab
from .test_information_followup_postgresql import search
from .test_ministry_exports_postgresql import leader
from .test_ministry_reports_postgresql import actor
from .test_ministry_reports_postgresql import prepare as with_leaders
from .test_publication_tasks_postgresql import World
from .test_report_workspace_postgresql import read as get
from .test_response_concurrency_postgresql import contender
from .test_testing_census_postgresql import (
    CENSUS,
    bulk_form,
    census,
    decide_form,
)
from .test_testing_review_cleanup_postgresql import (
    clone,
    live_submission,
    review_records,
)

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
# What a census or Ministry decision could touch, each with the column that
# leads to its submission (through the item it decides).
DECIDED = (
    "stewardship_submission",
    "stewardship_proposed_change",
    "stewardship_ministry_request",
    "stewardship_proposal_review",
    "stewardship_proposal_resolution",
    "stewardship_census_addition",
    "stewardship_census_addition_resolution",
    "stewardship_ministry_revision",
    "stewardship_ministry_roster_entry",
    "stewardship_refresh_check",
)


def rows_of(table, ids):
    """``table``'s rows ``ids`` as JSON text, by id."""
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT id, to_jsonb(t)::text FROM {table} t WHERE id=ANY(%s) ORDER BY id",
            [list(ids)],
        )
        return cursor.fetchall()


def all_ids(table):
    """Every row id of ``table``."""
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT id FROM {table}")
        return {row[0] for row in cursor.fetchall()}


def answer(harness, *, name="Requested", leave=(4,), added=False):
    """The Family's Testing response: Member 3's first name (Automatic) and
    prefix, a new home address (both By hand), and Member 3 asking to join
    Food pantry (9) and, with ``leave``, leave Ministry 4; with ``added``, a
    New Member too."""
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        answers["members"]["3"] |= {"first_name": name, "prefix": "Dr."}
        answers["family"]["home_address"] = address(line1="9 Census Way")
        answers["ministries"]["members"]["3"] = {"join": [9], "leave": list(leave)}
        if added:
            key = str(uuid4())
            answers["proposed_members"][key] = new_member(
                first_name="New", last_name="Person", birth_date="2010-01-01"
            )
            answers["ministries"]["proposed_members"][key] = {"join": []}
        return respond(harness, form, answers)


def rehearsed(harness, **answers):
    """Testing answers to review: (harness, changes by field, join, leave)."""
    start(harness)
    data = ministry_source()
    data.members[3]["salutation"] = "Mr."
    snapshot, claim = with_leaders(data)
    harness.snapshot = promote(snapshot, claim, harness.campaign, harness.rings)
    submission = answer(harness, **answers)
    assert submission.mode == "test" and submission.rehearsal_epoch_id
    changes = {row.field: row for row in submission.proposedchange_set.all()}
    requests = {
        row.ministry_duid: row
        for row in MinistryRequest.objects.filter(submission=submission)
    }
    return harness, changes, requests[9], requests.get(4)


def beside(harness, submission):
    """A live answer of another Family in the same campaign, with every review
    record; returns {table: its rows as text}, to compare after a decision.

    A draft has none, so it is forged, as only the schema owner could.
    """
    before = {table: all_ids(table) for table in DECIDED}
    other = (
        FamilyCampaign.objects.filter(campaign=harness.campaign)
        .exclude(pk=submission.family_id)
        .order_by("family_duid")
        .first()
    )
    with unguarded():
        live = live_submission(submission, other)
        change = submission.proposedchange_set.get(field="first_name")
        copied = clone("stewardship_proposed_change", change.pk, submission_id=live.pk)
        review_records(
            live,
            ProposedChange.objects.get(pk=copied),
            snapshot=harness.snapshot,
            testing=False,
        )
    made = {table: all_ids(table) - before[table] for table in DECIDED}
    assert all(made.values())
    return {table: rows_of(table, ids) for table, ids in made.items()}


def unchanged(live):
    """Whether every row ``beside`` made reads exactly as it did."""
    return all(
        rows_of(table, [row[0] for row in rows]) == rows for table, rows in live.items()
    )


def end_rehearsal(harness, *, again=False):
    """Close the go-live gate, as Start go-live does; ``again`` then stops the
    go-live and opens a new rehearsal, the earlier one waiting for cleanup."""
    campaign_id = harness.campaign.pk
    invalidate_rehearsal(campaign_id=campaign_id, admit=lambda *args: True)
    if again:
        release_rehearsal_gate(campaign_id=campaign_id, admit=lambda *args: True)
        rehearse(harness.campaign)
        assert counted_now(campaign_id).mode == "testing"


def decide(browser, route, form):
    """Post one decision as the web login; its (status, body)."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = search(browser, route, form)
    return response.status_code, body


def add_form(field="nickname", **values):
    """Census changes' Add of ``field`` for Member 3."""
    return {
        "stage": "all",
        "decide": "add",
        "request_key": str(uuid4()),
        "note": "",
        "value_field": field,
        "value_family": "1",
        "value_member": "3",
        f"value_{field}": "Bo",
        "value_in_place_of": "",
    } | values


def add_request(**values):
    """Ministry requests' Add of a leave of Ministry 4 for Member 3."""
    return {
        "stage": "all",
        "decide": "add",
        "request_key": str(uuid4()),
        "note": "",
        "value_member": "3",
        "value_action": "leave",
        "value_ministry": "4",
        "value_in_place_of": "",
    } | values


def follow_form(request, **values):
    """The request page's follow-up save."""
    return {
        "expected_version": str(request.version),
        "request_key": str(uuid4()),
        "state": "in_progress",
        "outcome": "",
        "notes": "Called",
        "contact_channel": "",
        "contact_date": "",
        "contact_time": "",
        "contact_zone": "UTC",
        "contact_notes": "",
    } | values


def test_every_census_action_works_on_a_testing_change(response_service, google):
    """Accept, Edit, Ignore, Back to review, Entered by hand, a bulk decision
    and Add with its later steps, as Staff's buttons send them, each record
    what they record on a live change, audited, and touch no live row."""
    harness, changes, _join, _leave = rehearsed(response_service)
    live = beside(harness, changes["first_name"].submission)
    browser, _ = signed_in()
    audited = AuditEvent.objects.filter(event_type="census_change_updated")
    name, home, prefix = (
        changes["first_name"],
        changes["home_address"],
        changes["prefix"],
    )

    def act(change, action, expected, **fields):
        """Decide and check the change's (decision, execution)."""
        before = audited.count()
        status, body = decide(browser, CENSUS, decide_form(change, action, **fields))
        assert status == 200, body[:400]
        change.refresh_from_db()
        assert (change.decision, change.execution) == expected, action
        assert audited.count() == before + 1
        return body

    body = act(name, "accept", ("approved", "pending"))
    # The page that answers is Testing's, with the actions a live one has.
    assert b"data-testing-answers" in body and b"data-row-action=" in body
    assert b"data-bulk-action" in body and b"can't be reviewed yet" not in body
    act(name, "back_to_review", ("unreviewed", "pending"))
    act(name, "edit", ("approved", "pending"), value="Corrected")
    assert name.admin_value == "Corrected"
    act(home, "ignore", ("ignored", "pending"))
    act(home, "back_to_review", ("unreviewed", "pending"))
    for change in (home, prefix):
        status, _ = decide(browser, CENSUS, bulk_form(change, "accept"))
        assert status == 200
        change.refresh_from_db()
        assert change.decision == "approved"
    act(home, "entered_by_hand", ("approved", "resolved_external"))
    act(home, "back_to_review", ("approved", "pending"), note="Not yet")
    assert ProposalReview.objects.filter(proposal__submission__mode="test").count() == 7
    assert (
        ProposalResolution.objects.filter(proposal__submission__mode="test").count()
        == 2
    )

    # Add: one open addition of a field, then its own steps.
    status, body = decide(browser, CENSUS, add_form())
    assert status == 200, body[:400]
    addition = CensusAddition.objects.get(field="nickname", value="Bo")
    assert decide(browser, CENSUS, add_form())[0] == 400
    for action, version, fields in (
        ("entered_by_hand", 1, {}),
        ("back_to_review", 2, {"note": "Not yet"}),
        ("withdraw", 3, {}),
    ):
        item = SimpleNamespace(pk=f"add-{addition.pk}", version=version)
        status, body = decide(browser, CENSUS, decide_form(item, action, **fields))
        assert status == 200, (action, body[:400])
    assert list(
        CensusAdditionResolution.objects.filter(addition=addition)
        .order_by("sequence")
        .values_list("action", flat=True)
    ) == ["entered", "reopened", "withdrawn"]

    # The list shows the additions of its own scope only.
    staff = actor(harness, ("staff",), ())
    rows = census(harness, staff, counted_now(harness.campaign.pk))
    assert {row["id"] for row in rows} == {
        *(str(change.pk) for change in changes.values()),
        f"add-{addition.pk}",
    }
    assert unchanged(live)
    family = addition.family
    family.refresh_from_db()
    assert family.effective_submission_id is None
    assert family.first_live_submission_id is None


def test_every_ministry_action_works_on_a_testing_request(response_service, google):
    """Accept, Ignore, Back to review, Entered by hand, a bulk decision and
    the request page's follow-up each record what they record on a live
    request; a leader decides their own Ministry's requests only."""
    harness, changes, join, leave = rehearsed(response_service)
    live = beside(harness, join.submission)
    route = reverse("admin:ministry_report")
    detail = reverse("admin:ministry_followup_item", args=[join.pk])
    update = reverse("admin:ministry_followup_update", args=[join.pk])
    browser, _ = signed_in()

    # The request's page: its form works, under the notice.
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = get(browser, detail)
    assert response.status_code == 200 and b"data-testing-answers" in body
    assert b"<fieldset disabled>" not in body and b"followup-locked" not in body
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        assert post(browser, update, follow_form(join)).status_code == 302
    join.refresh_from_db()
    assert (join.state, join.version) == ("in_progress", 2)

    def act(request, action, state, outcome, **fields):
        """Decide and check the request's state and outcome."""
        status, body = decide(browser, route, decide_form(request, action, **fields))
        assert status == 200, body[:400]
        request.refresh_from_db()
        assert (request.state, request.outcome) == (state, outcome), action
        return body

    body = act(join, "accept", "resolved", "joined")
    assert b"data-row-action=" in body and b"can't be reviewed yet" not in body
    act(join, "entered_by_hand", "resolved", "joined")
    assert MinistryRosterEntry.objects.get(request=join).entered
    act(join, "back_to_review", "resolved", "joined", note="Not yet")
    act(join, "back_to_review", "in_progress", None)
    act(join, "ignore", "resolved", "declined")
    status, _ = decide(browser, route, bulk_form(leave, "ignore"))
    leave.refresh_from_db()
    assert status == 200 and leave.outcome == "declined"
    # Ministry 4 has the Family's own request already.
    assert decide(browser, route, add_request())[0] == 400
    assert unchanged(live)

    # Food pantry's leader decides its request, never Ministry 4's.
    lead, *_ = leader(harness, google)
    status, _ = decide(lead, route, decide_form(join, "back_to_review"))
    join.refresh_from_db()
    assert status == 200 and join.state == "in_progress"
    assert decide(lead, route, decide_form(leave, "back_to_review"))[0] == 403
    assert unchanged(live)


def test_edit_and_add_work_on_a_testing_request(response_service, google):
    """Edit carries a Testing request into another Ministry; Add goes on the
    Family's latest response of the rehearsal, in place of the same Member's
    ignored Testing request, accepted."""
    harness, _changes, join, _ = rehearsed(response_service, leave=())
    route = reverse("admin:ministry_report")
    browser, _ = signed_in()
    # Edit first: into Ministry 4, then back.
    for action, fields, ministry in (
        ("edit", {"value": "4"}, 4),
        ("back_to_review", {}, None),
        ("ignore", {}, None),
    ):
        form = decide_form(join, action, **fields)
        assert decide(browser, route, form)[0] == 200, action
        join.refresh_from_db()
        assert join.reviewed_ministry_duid == ministry
    status, body = decide(browser, route, add_request(value_in_place_of=str(join.pk)))
    assert status == 200, body[:400]
    added = MinistryRequest.objects.get(parish_added=True, ministry_duid=4)
    assert (added.state, added.outcome) == ("resolved", "leave_confirmed")
    assert added.submission_id == join.submission_id
    assert added.added_in_place_of_id == join.pk


def test_the_testing_form_shows_reviewed_values(response_service, google):
    """A Family that signs in again in the rehearsal sees what staff decided,
    as on a live form: an Edit's value, the parish's added one, ParishSoft's
    for an ignored change and no declined request; sent back as shown, it
    makes no new work."""
    harness, changes, join, _ = rehearsed(response_service, leave=())
    browser, _ = signed_in()
    for page, form in (
        (CENSUS, decide_form(changes["first_name"], "edit", value="Corrected")),
        (CENSUS, decide_form(changes["prefix"], "ignore")),
        (CENSUS, add_form()),
        (reverse("admin:ministry_report"), decide_form(join, "ignore")),
    ):
        assert decide(browser, page, form)[0] == 200
    client, response = login(harness.code)
    harness = replace(harness, client=client, request=response.wsgi_request)
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        shown = answers["members"]["3"]
        assert (shown["first_name"], shown["nickname"]) == ("Corrected", "Bo")
        assert shown["prefix"] == "Mr."
        assert answers["ministries"]["members"]["3"]["join"] == []
        again = respond(harness, form, answers)
    assert again.mode == "test" and again.reviewed_view
    assert not again.proposedchange_set.exists()
    assert not MinistryRequest.objects.filter(submission=again).exists()
    for change in (changes["first_name"], changes["prefix"]):
        change.refresh_from_db()
        assert change.execution == "pending"


def attempts(changes, join, addition):
    """Every decision's form on these items, by page."""
    name, home = changes["first_name"], changes["home_address"]
    added = SimpleNamespace(pk=f"add-{addition.pk}", version=1)
    return {
        CENSUS: [
            decide_form(name, "accept"),
            decide_form(name, "edit", value="Other"),
            decide_form(name, "ignore"),
            decide_form(name, "back_to_review", note="Again"),
            decide_form(home, "entered_by_hand"),
            bulk_form(name, "accept"),
            decide_form(added, "entered_by_hand"),
            decide_form(added, "withdraw"),
        ],
        reverse("admin:ministry_report"): [
            decide_form(join, "accept"),
            decide_form(join, "edit", value="4"),
            decide_form(join, "ignore"),
            decide_form(join, "entered_by_hand"),
            decide_form(join, "back_to_review", note="Again"),
            bulk_form(join, "accept"),
        ],
        reverse("admin:ministry_followup_update", args=[join.pk]): [follow_form(join)],
        reverse("admin:ministry_followup_roster", args=[join.pk]): [
            {"sequence": "1", "entered": "yes", "request_key": str(uuid4())}
        ],
    }


def guarded(changes, join, addition, staff):
    """Each record a decision writes, sent straight to its SQL guard."""
    name = changes["first_name"]
    common = {"request_key": uuid4(), "actor_id": staff}
    return (
        lambda: ProposalReview.objects.create(
            proposal=name, expected_version=name.version, decision="ignored", **common
        ),
        lambda: ProposalResolution.objects.create(
            proposal=changes["home_address"],
            expected_version=changes["home_address"].version,
            action="entered",
            **common,
        ),
        lambda: CensusAddition.objects.create(
            family=name.submission.family,
            entity_kind="member",
            entity_key="3",
            field="middle_name",
            value="Q",
            **common,
        ),
        lambda: CensusAdditionResolution.objects.create(
            addition=addition, sequence=1, action="entered", **common
        ),
        lambda: MinistryWorkflowRevision.objects.create(
            request=join, expected_version=join.version, state="in_progress", **common
        ),
        lambda: MinistryRosterEntry.objects.create(
            request=join, sequence=1, entered=True, **common
        ),
        lambda: MinistryRequest.objects.create(
            submission=join.submission,
            entity_kind="member",
            entity_key="3",
            ministry_duid=4,
            action="leave",
            state="new",
            parish_added=True,
            actor_id=staff,
        ),
    )


@pytest.mark.parametrize("again", [False, True])
def test_an_ended_rehearsals_items_take_no_decision(response_service, google, again):
    """While go-live deletes the Testing answers (the gate closed), and once a
    new rehearsal follows a stopped go-live, every decision on the earlier
    rehearsal's items is refused by the services and by each SQL guard, and
    nothing is recorded."""
    harness, changes, join, _ = rehearsed(response_service, leave=())
    browser, _ = signed_in()
    home = changes["home_address"]
    route = reverse("admin:ministry_report")
    for page, item in ((CENSUS, home), (route, join)):
        assert decide(browser, page, decide_form(item, "accept"))[0] == 200
        item.refresh_from_db()
    assert decide(browser, CENSUS, add_form())[0] == 200
    addition = CensusAddition.objects.get()
    staff = actor(harness, ("staff",), ())
    forged = guarded(changes, join, addition, staff.identity)

    def refused(act):
        """Whether the act, as the web login, meets its guard (rolled back if
        not, so no later check of the whole decision answers in its place)."""
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            pytest.raises(DatabaseError),
            transaction.atomic(),
        ):
            with work_transaction():
                act()
            transaction.set_rollback(True)
        return True

    # Each is admitted while its rehearsal is open (rolled back).
    for act in forged:
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            transaction.atomic(),
        ):
            with work_transaction():
                act()
            transaction.set_rollback(True)
    end_rehearsal(harness, again=again)
    kept = {table: rows_of(table, all_ids(table)) for table in DECIDED}
    for route, forms in attempts(changes, join, addition).items():
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            statuses = [search(browser, route, form)[0].status_code for form in forms]
        assert statuses == [403] * len(forms), route
    # The census services refuse them themselves, without the page's check.
    store, name = harness.service.store, changes["first_name"]
    for service, arguments in (
        (decide_census_changes, ("accept", {name.pk: name.version})),
        (
            resolve_census_additions,
            (harness.campaign.pk, {addition.pk: 1}, "entered"),
        ),
    ):
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            pytest.raises((ObjectDoesNotExist, PermissionError)) as refusal,
        ):
            service(store, staff.identity, *arguments, note="", request_key=uuid4())
        assert not again or refusal.type is not PermissionError
    # Add needs an answer that may be reviewed.
    status, body = decide(browser, CENSUS, add_form("middle_name"))
    assert status in ((403,) if not again else (400,)), body[:200]
    # One addition is refused by its Family's lack of an open answer, the
    # others by their own item.
    assert all(refused(act) for act in forged)
    assert kept == {table: rows_of(table, all_ids(table)) for table in DECIDED}
    if not again:
        return
    # The new rehearsal lists, and takes decisions on, its own answers only,
    # and the earlier addition no longer holds its field.
    scope = counted_now(harness.campaign.pk)
    assert census(harness, staff, scope) == []
    client, response = login(harness.code)
    harness = replace(harness, client=client, request=response.wsgi_request)
    second = answer(harness, name="Second", leave=())
    change = second.proposedchange_set.get(field="first_name")
    assert decide(browser, CENSUS, decide_form(change, "accept"))[0] == 200
    status, body = decide(browser, CENSUS, add_form())
    assert status == 200, body[:400]
    assert CensusAddition.objects.count() == 2


def test_rehearsals_never_share_their_items(response_service, google):
    """What a decision compares its item with, or is made in place of, is of
    its own rehearsal. An ended rehearsal's ignored items are never replaced
    by the current one's Add, and its request for a Ministry and its New
    Member's Member ID never block the current one's: each of the four SQL
    guards that compares them says so."""
    harness, before, join_before, _leave = rehearsed(response_service, added=True)
    browser, _ = signed_in()
    route = reverse("admin:ministry_report")

    def decided(page, item, *steps):
        """Take ``steps`` (an action, its fields) on ``item`` over HTTP."""
        for action, fields in steps:
            status, body = decide(browser, page, decide_form(item, action, **fields))
            assert status == 200, (action, body[:400])
            item.refresh_from_db()

    entered = (("accept", {}), ("entered_by_hand", {"value_member": "8"}))
    decided(CENSUS, before["home_address"], ("ignore", {}))
    decided(CENSUS, before["new_member"], *entered)
    decided(route, join_before, ("ignore", {}))
    end_rehearsal(harness, again=True)
    client, response = login(harness.code)
    harness = replace(harness, client=client, request=response.wsgi_request)
    second = answer(harness, name="Second", leave=(), added=True)
    now = {row.field: row for row in second.proposedchange_set.all()}
    join = MinistryRequest.objects.get(submission=second)
    assert now["new_member"].entity_key != before["new_member"].entity_key

    # The ended rehearsal's New Member keeps Member ID 8, and its open leave
    # of Ministry 4 stays: neither stands in the way.
    decided(CENSUS, now["new_member"], *entered)
    assert now["new_member"].execution == "resolved_external"
    decided(route, join, ("edit", {"value": "4"}))
    assert join.reviewed_ministry_duid == 4
    decided(route, join, ("back_to_review", {}), ("ignore", {}))
    decided(CENSUS, now["home_address"], ("ignore", {}))

    staff = actor(harness, ("staff",), ()).identity
    for replaced, message in (
        ((now["home_address"], join), None),
        (
            (before["home_address"], join),
            "Census addition replaces no ignored change",
        ),
        (
            (now["home_address"], join_before),
            "replaces only the same Member's ignored request",
        ),
    ):
        change, request = replaced
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            pytest.raises(DatabaseError, match=message)
            if message
            else contextlib.nullcontext(),
            transaction.atomic(),
        ):
            with work_transaction():
                CensusAddition.objects.create(
                    family=second.family,
                    entity_kind="member",
                    entity_key="3",
                    field="nickname",
                    value="Bo",
                    in_place_of=change,
                    request_key=uuid4(),
                    actor_id=staff,
                )
                MinistryRequest.objects.create(
                    submission=second,
                    entity_kind="member",
                    entity_key="3",
                    ministry_duid=4,
                    action="leave",
                    state="new",
                    parish_added=True,
                    added_in_place_of=request,
                    actor_id=staff,
                )
            transaction.set_rollback(True)


def refresh(harness, *, joined=False, **member):
    """Promote a full refresh of the fixture with Member 3 changed, and with
    ``joined`` on Food pantry's roster."""
    data = ministry_source()
    data.members[3].update({"salutation": "Mr."} | member)
    if joined:
        data.ministry_type_memberships[9]["membership"].append(
            {
                "memberId": 3,
                "ministryRoleId": 7,
                "ministryRoleName": "Member",
                "startDate": "2026-01-01",
                "endDate": None,
            }
        )
    snapshot, claim = prepare(data)
    return promote(snapshot, claim, harness.campaign, harness.rings)


def test_a_refresh_checks_and_reconciles_testing_items_until_go_live(
    response_service, google
):
    """A refresh confirms a Testing change Entered by hand and stores
    ParishSoft's new value on an open one, as for live ones. Once Start
    go-live closed the gate it does neither, so nothing joins the sealed
    inventory, and the checks' guard refuses the worker itself."""
    harness, changes, _join, _leave = rehearsed(response_service)
    browser, _ = signed_in()
    prefix, name = changes["prefix"], changes["first_name"]
    for action in ("accept", "entered_by_hand"):
        assert decide(browser, CENSUS, decide_form(prefix, action))[0] == 200
        prefix.refresh_from_db()
    refresh(harness, salutation="Dr.", firstName="Newer")
    assert RefreshCheck.objects.get(proposal=prefix).outcome == "confirmed"
    name.refresh_from_db()
    assert name.current_value == "Newer" and name.execution == "conflict"

    # A second entered change, still unconfirmed, for the closed gate.
    home = changes["home_address"]
    for action in ("accept", "entered_by_hand"):
        assert decide(browser, CENSUS, decide_form(home, action))[0] == 200
        home.refresh_from_db()
    status = queued(harness)
    checks = RefreshCheck.objects.count()
    pins = set(SourceSnapshotPin.objects.values_list("pk", flat=True))
    version = name.version
    refresh(
        harness, salutation="Dr.", firstName="Newest", primaryAddress1="9 Census Way"
    )
    name.refresh_from_db()
    assert (name.version, name.current_value) == (version, "Newer")
    assert RefreshCheck.objects.count() == checks
    added = set(SourceSnapshotPin.objects.values_list("pk", flat=True)) - pins
    assert not SourceSnapshotPin.objects.filter(
        pk__in=added, parent_kind="submission"
    ).exists()
    assert run(status)
    with work_transaction():
        assert not any_testing_record_left(harness.campaign.pk)


@pytest.mark.parametrize("stream", ["census", "ministry"])
def test_the_check_guard_refuses_an_ended_rehearsals_item(
    response_service, google, monkeypatch, stream
):
    """The refresh checks' own guard refuses a check of an earlier rehearsal's
    item, should the worker's filter ever let one through: the refresh that
    brought it is rolled back whole."""
    harness, changes, join, _leave = rehearsed(response_service)
    browser, _ = signed_in()
    route, item = {
        "census": (CENSUS, changes["prefix"]),
        "ministry": (reverse("admin:ministry_report"), join),
    }[stream]
    for action in ("accept", "entered_by_hand"):
        assert decide(browser, route, decide_form(item, action))[0] == 200
        item.refresh_from_db()
    end_rehearsal(harness, again=True)
    monkeypatch.setattr(refresh_checks, "answers_open", lambda prefix="": Q())
    with pytest.raises(DatabaseError, match="refresh check requires a"):
        refresh(harness, joined=True, salutation="Dr.")
    assert not RefreshCheck.objects.exists()


def test_the_plan_guard_refuses_an_ended_rehearsals_change(response_service, google):
    """A plan of the current rehearsal can't name an earlier one's change."""
    harness, changes, _join, _leave = rehearsed(response_service)
    signed_in()
    admin = PortalUser.objects.get(email="admin@example.org").pk
    home = changes["home_address"]

    def plan():
        """Record a plan holding the home address, left to be entered by hand,
        rolled back (it has no audit event)."""
        with transaction.atomic():
            with work_transaction():
                made = PublicationPlan.objects.create(
                    campaign=harness.campaign,
                    source_snapshot=harness.snapshot,
                    organization_id=harness.snapshot.organization_id,
                    request_key=uuid4(),
                    actor_id=admin,
                )
                entity = PublicationEntity.objects.create(
                    plan=made, entity_kind="family", entity_key="1", blocked=False
                )
                PublicationField.objects.create(
                    entity=entity,
                    proposal=home,
                    proposal_version=home.version,
                    field="home_address",
                    outcome="by_hand",
                )
            transaction.set_rollback(True)

    plan()
    end_rehearsal(harness, again=True)
    with pytest.raises(DatabaseError, match="differs from its census change"):
        plan()


def test_update_parishsoft_plans_testing_changes(response_service, google, settings):
    """Accepted Testing changes wait on Update ParishSoft as live ones do, its
    page opens from Census changes, and its check plans them, marked Testing:
    nothing is written and the change stays Ready to update."""
    harness, changes, _join, _leave = rehearsed(response_service)
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = True
    browser, _ = signed_in()
    name = changes["first_name"]
    assert waiting(harness.campaign.pk)["changes"] == 0
    _, body = decide(browser, CENSUS, decide_form(name, "accept"))
    assert f'<a href="{reverse("admin:update_parishsoft")}">'.encode() in body
    assert waiting(harness.campaign.pk) == {"changes": 1, "members": 1, "away": 0}
    assert set(approved_changes(harness.campaign.pk)) == {name}
    name.refresh_from_db()
    admin = PortalUser.objects.get(email="admin@example.org").pk
    world = World((harness, admin, None, None, name, None))
    plan = world.planned(uuid4())
    assert plan.testing
    assert PublicationField.objects.get(entity__plan=plan).proposal_id == name.pk
    assert world.gateway.reads and world.gateway.writes == []
    name.refresh_from_db()
    assert (name.decision, name.execution) == ("approved", "pending")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        view = plan_view(plan)
    assert [row["label"] for row in view["rows"]] == ["First name"]
    assert view["offer"].kind is None
    # While go-live deletes them, nothing waits.
    end_rehearsal(harness)
    assert waiting(harness.campaign.pk)["changes"] == 0


def test_the_menu_and_my_review_work_count_testing_items(response_service, google):
    """In Testing the badges and My review work count the rehearsal's open
    census changes and Ministry requests, as their pages list them, and the
    parish's additions; in the live scope they count none of them."""
    harness, _changes, join, _leave = rehearsed(response_service)
    beside(harness, join.submission)
    browser, _ = signed_in()
    assert decide(browser, CENSUS, add_form())[0] == 200
    assert (
        decide(browser, reverse("admin:ministry_report"), decide_form(join, "accept"))[
            0
        ]
        == 200
    )
    scope = counted_now(harness.campaign.pk)
    staff = actor(harness, ("staff",), ())
    items = [
        SimpleNamespace(name=name, url="/x/")
        for name in ("census_changes", "ministry_report")
    ]

    def menu(mode):
        """The menu's counts as the web login reads them."""
        request = SimpleNamespace()
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            counts = admin_context._open_counts(
                request, staff, items, harness.campaign, mode
            )
        return counts

    assert menu("testing") == {
        "census_changes": 3,
        "ministry_report": 1,
        admin_context.ENTRY_COUNT: 1,
    }
    # The live scope counts only the live answer forged beside them.
    assert menu("production")["census_changes"] == 1
    lead = actor(harness, ("ministry_leader",), (4,))
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        counts = read_counts(staff, harness.campaign.pk, scope)
        mine = my_ministries(harness.campaign.pk, lead, scope)
        live = my_ministries(harness.campaign.pk, lead)
    assert counts[Stream.CENSUS] == {"to_enter_by_hand": 1}
    assert [(row["duid"], row["leave"]) for row in mine["ministries"]] == [(4, 1)]
    assert [row["leave"] for row in live["ministries"]] == [0]


def test_the_hub_decides_testing_items(response_service, google):
    """The Family and Member tabs offer a Testing item the actions a live one
    has, and each tab's own dialog decides it."""
    harness, changes, join, _leave = rehearsed(response_service)
    live = beside(harness, join.submission)
    browser, _ = signed_in()
    family = join.submission.family_id
    _, body = get(browser, reverse("admin:timeline", args=[family]))
    assert b"data-testing-answers" in body and b"reviewed yet" not in body
    for key, prefix, item in (
        ("family", "hub-family-census", changes["home_address"]),
        ("member-1", "hub-member-1-census", changes["first_name"]),
        ("member-1", "hub-member-1-ministry", join),
    ):
        panel = tab(browser, family, key)
        row = f"{prefix}-row-{item.pk}"
        action, fields = dialog_fields(panel, f"{prefix}-decide")
        chosen = fields | icon(panel, row, "accept") | {"note": ""}
        status, body = decide(browser, action, chosen)
        assert status == 200 and b"accepted." in body, body[:400]
        drawn = tab(browser, family, key).split(f'id="{row}"')[1].split("</tr>")[0]
        assert 'aria-pressed="true"' in drawn
        item.refresh_from_db()
    assert changes["home_address"].decision == "approved"
    assert changes["first_name"].decision == "approved"
    assert join.outcome == "joined"
    assert unchanged(live)


def test_review_work_pages_offer_both_ways_to_review(response_service, google):
    """A Ministry leader's My review work counts their Testing requests on
    Review one at a time and Review in bulk alike, as the page loads and as
    its live read redraws it; Admin Home's pane links the first too. Their
    review then holds the rehearsal's request, and not the live one."""
    harness, _changes, join, _leave = rehearsed(response_service)
    beside(harness, join.submission)
    admin, _ = signed_in()
    index = reverse("admin:index")
    start_page = reverse("admin:review_wizard")
    _, body = get(admin, index)
    pane = body.decode().split("data-review-wizard-card")[1].split("</section>")[0]
    assert f'href="{start_page}"' in pane
    browser, *_ = leader(harness, google)

    def choices(body):
        """Each choice's count line in words ("1 to review", or "Nothing to
        review" at zero, #3418), once its button is checked to be a link."""
        one, bulk = body.decode().split('data-leader-choice="')[1:]
        assert f'href="{start_page}"' in one
        assert f'href="{reverse("admin:ministry_report")}"' in bulk
        return [
            re.sub(
                r"<[^>]+>",
                "",
                re.search(r'class="leader-choice-count">(.*?)</p>', choice, re.S)[1],
            )
            for choice in (one, bulk)
        ]

    response, body = get(browser, index)
    assert response.status_code == 200
    assert choices(body) == ["1 to review", "1 to review"]
    [(key, token)] = re.findall(
        r'data-live-item="([^"]+)" data-live-token="([^"]+)"', body.decode()
    )
    # A leader's review of the one request, with the line about contacts.
    form = {"stream": "ministry", "mode": "basic", "sort": "name"}
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, _ = search(browser, start_page, form)
        assert response.status_code == 303
        _, page = get(browser, response["Location"])
    assert [item for s in ReviewRun.objects.get().subjects for item in s["items"]] == [
        str(join.pk)
    ]
    assert b"data-testing-answers" in page and b"data-testing-contacts" in page
    assert b"data-row-action=" in page
    # Nothing changed, so the live read sends nothing; then it counts anew.
    live = f"{index}?live={key}.{token}"
    assert get(browser, live)[1] == b""
    ministries = reverse("admin:ministry_report")
    assert decide(admin, ministries, decide_form(join, "accept"))[0] == 200
    _, body = get(browser, live)
    assert choices(body) == ["Nothing to review", "Nothing to review"]


def test_data_to_fix_counts_what_its_menu_counts(response_service, google):
    """Data to fix in ParishSoft counts the rehearsal's census changes and
    requests To enter by hand, the numbers beside the menu's entries and on
    the lists its links open, and says not to enter them in ParishSoft; the
    live answers beside them are not counted."""
    harness, changes, join, _leave = rehearsed(response_service)
    beside(harness, join.submission)
    browser, _ = signed_in()
    page = reverse("admin:parishsoft_fixes")
    ministries = reverse("admin:ministry_report")

    def counted(census, entries):
        """Check both sections' numbers, on the page and its live fragment."""
        for path in (page, reverse("admin:parishsoft_fixes_status")):
            with task_login(ServiceRole.WEB, exact=True, reconnect=True):
                _, body = get(browser, path)
            text = body.decode()
            assert f"{census} census changes that Families reported are" in text
            assert (
                f"{entries} accepted Ministry request is still" in text
                if entries
                else "None: every accepted Ministry request has been" in text
            )
            assert text.count("Testing answers are counted here:") == 2
            assert "Fix: enter each change" not in text
            assert "Fix: accept or ignore each change" not in text

    counted(3, 0)
    staff = actor(harness, ("staff",), ())
    items = [SimpleNamespace(name="census_changes", url="/x/")]
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        menu = admin_context._open_counts(
            SimpleNamespace(), staff, items, harness.campaign, "testing"
        )
    assert menu == {"census_changes": 3}
    assert decide(browser, ministries, decide_form(join, "accept"))[0] == 200
    name = changes["first_name"]
    assert decide(browser, CENSUS, decide_form(name, "ignore"))[0] == 200
    counted(2, 1)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        _, body = get(browser, f"{ministries}?stage=to_enter_by_hand")
    assert str(join.pk).encode() in body


def made_run(harness):
    """A review run of one census subject, stored as the start view stores it."""
    return ReviewRun.objects.create(
        user=PortalUser.objects.first(),
        campaign=harness.campaign,
        stream="census",
        sort="name",
        subjects=[{"family": str(uuid4()), "items": [str(uuid4())]}],
    )


@pytest.fixture
def competing():
    """Start an act on a second connection and return its future once it
    waits for a lock this test's own transaction holds."""
    with ThreadPoolExecutor(max_workers=1) as executor:

        def start_act(act):
            """Run ``act`` in the thread, to its first lock wait."""
            ready = Queue()
            future = executor.submit(contender, ready, act)
            wait_for_lock(ready.get(timeout=10))
            return future

        yield start_act


def test_a_review_started_beside_a_refresh_waits_for_it(
    response_service, google, monkeypatch, competing
):
    """A ParishSoft refresh's promotion locks the campaign and then its
    credentials; a review started between the two takes them in that order
    too, so it waits and both succeed (taken the other way round, PostgreSQL
    aborted one of the two). The order is the same in Production."""
    harness, *_ = rehearsed(response_service)
    signed_in()
    started = []

    def admit(*args):
        """The worker's own promotion admission, then a review starting."""
        if args[0] == "promote" and not started:
            require_source_refresh(campaign_id=harness.campaign.pk)
            started.append(competing(lambda: made_run(harness)))
        return True

    monkeypatch.setattr(source_builders, "permit", admit)
    refresh(harness, salutation="Dr.")
    [review] = started
    assert ReviewRun.objects.get() == review.result(timeout=30)


def test_start_go_live_beside_a_started_review(response_service, google, competing):
    """Start go-live waits for a review being stored. It had counted its
    inventory without that review, so it is refused whole, the gate still
    open; started again it deletes the review with everything else. The
    other way round, the review waits and is refused."""
    harness, *_ = rehearsed(response_service)
    signed_in()
    with transaction.atomic():
        made_run(harness)
        going = competing(lambda: queued(harness))
    with pytest.raises(IntegrityError, match="Cleanup manifest does not match"):
        going.result(timeout=30)
    credentials = CampaignCredentialState.objects.filter(campaign=harness.campaign)
    assert not credentials.get().go_live_gate and ReviewRun.objects.count() == 1
    with transaction.atomic():
        status = queued(harness)
        review = competing(lambda: made_run(harness))
    with pytest.raises(IntegrityError, match="cannot start during go-live"):
        review.result(timeout=30)
    assert run(status) and not ReviewRun.objects.exists()


def test_no_review_run_starts_while_go_live_deletes(response_service, google):
    """Starting a review while the go-live gate is closed is refused (409) and
    stores no run, so the cleanup completes; the run's guard refuses it too."""
    harness, _changes, _join, _leave = rehearsed(response_service)
    browser, _ = signed_in()
    form = {"stream": "census", "mode": "basic", "sort": "name"}
    status = queued(harness)
    code, body = decide(browser, reverse("admin:review_wizard"), form)
    assert code == 409 and b"Going live is under way" in body
    with pytest.raises(IntegrityError, match="cannot start during go-live"):
        made_run(harness)
    assert not ReviewRun.objects.exists()
    assert run(status)


def test_a_reviewed_rehearsal_leaves_nothing_after_go_live(response_service, google):
    """From the form's submission, through every census and Ministry decision
    and a refresh's checks, to go-live's cleanup: no Testing answer or record
    made from one is left, and the live ones beside them stay."""
    harness, changes, join, leave = rehearsed(response_service)
    live = beside(harness, join.submission)
    browser, _ = signed_in()
    route = reverse("admin:ministry_report")
    for item, steps in (
        (changes["first_name"], (("edit", {"value": "Corrected"}),)),
        (changes["prefix"], (("accept", {}), ("entered_by_hand", {}))),
        (changes["home_address"], (("ignore", {}),)),
    ):
        for action, fields in steps:
            assert (
                decide(browser, CENSUS, decide_form(item, action, **fields))[0] == 200
            )
            item.refresh_from_db()
    status, body = decide(
        browser,
        CENSUS,
        add_form(value_in_place_of=str(changes["home_address"].pk)),
    )
    assert status == 200, body[:400]
    added = SimpleNamespace(
        pk=f"add-{CensusAddition.objects.get(value='Bo').pk}", version=1
    )
    assert decide(browser, CENSUS, decide_form(added, "entered_by_hand"))[0] == 200
    for action in ("accept", "entered_by_hand"):
        assert decide(browser, route, decide_form(join, action))[0] == 200
        join.refresh_from_db()
    assert decide(browser, route, decide_form(leave, "ignore"))[0] == 200
    refresh(harness, salutation="Dr.")
    used = (
        ProposalReview,
        ProposalResolution,
        CensusAddition,
        CensusAdditionResolution,
        MinistryWorkflowRevision,
        MinistryRosterEntry,
        RefreshCheck,
    )
    epoch = counted_now(harness.campaign.pk).rehearsal_epoch_id
    kept = {
        model: {str(row[0]) for row in live[model._meta.db_table]} for model in used
    }
    for model in used:
        assert model.objects.exclude(pk__in=kept[model]).exists(), model
    assert run(queued(harness))
    assert not Submission.objects.filter(rehearsal_epoch_id=epoch).exists()
    for model in used:
        assert {str(key) for key in model.objects.values_list("pk", flat=True)} == (
            kept[model]
        ), model
    assert unchanged(live)
    with work_transaction():
        assert not any_testing_record_left(harness.campaign.pk)


def test_the_open_answers_rule(response_service):
    """SQL's one rule: live answers always; a rehearsal's only while it is the
    active one of a draft in Testing with the gate open."""
    harness = response_service
    campaign = harness.campaign.pk
    epoch = counted_now(campaign).rehearsal_epoch_id

    def is_open(value):
        """The rule's answer for one rehearsal epoch."""
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT stewardship_answers_open_v1(%s,%s)", [value, campaign]
            )
            return cursor.fetchone()[0]

    assert is_open(None) and is_open(epoch) and not is_open(uuid4())
    for table, change in (
        ("stewardship_system_configuration", "mode='production'"),
        ("stewardship_campaign", "state='active'"),
        ("stewardship_campaign_credentials", "go_live_gate=true"),
        (
            "stewardship_rehearsal_epoch",
            "state='invalidated', invalidated_at=now()",
        ),
    ):
        with transaction.atomic():
            with unguarded(), connection.cursor() as cursor:
                cursor.execute(f"UPDATE {table} SET {change}")
                assert not is_open(epoch), table
                assert is_open(None), table
            transaction.set_rollback(True)
    assert is_open(epoch)


# --------------------------------------------------------- frozen file 0235

# Each guard 0235 replaced, with the file that held its definition before.
REPLACED = {
    "stewardship_proposal_review_guard_v1": "0158_ignored_note_optional.sql",
    "stewardship_proposal_resolution_guard_v1": "0159_strict_phase_order.sql",
    "stewardship_census_addition_guard_v1": "0147_census_addition_undo.sql",
    "stewardship_census_addition_resolution_guard_v1": "0147_census_addition_undo.sql",
    "stewardship_ministry_request_guard_v1": "0159_strict_phase_order.sql",
    "stewardship_ministry_revision_guard_v1": "0180_added_undo_to_review.sql",
    "stewardship_ministry_roster_entry_guard_v1": "0148_ministry_terminal_undo.sql",
    "stewardship_publication_field_guard_v1": "0087_publication_plans.sql",
    "stewardship_refresh_check_guard_v1": "0189_commitment_roster_date.sql",
    "stewardship_review_run_guard_v1": "0178_review_run.sql",
}


def definition(file, name):
    """``name``'s definition in a frozen file, as one that replaces it."""
    text = (MIGRATIONS / file).read_text(encoding="utf-8")
    start = re.search(
        rf"^CREATE (?:OR REPLACE )?FUNCTION public\.{name}\(", text, re.M
    ).start()
    quote = re.compile(r"\bAS\s+(\$\w*\$)").search(text, start)
    end = text.index(quote[1] + ";", quote.end()) + len(quote[1]) + 1
    return "CREATE OR REPLACE FUNCTION" + text[text.index(" public.", start) : end]


def credentials_first():
    """The review run guard without its campaign lock, which deadlocked."""
    name = "stewardship_review_run_guard_v1"
    text = definition("0235_testing_review_actions.sql", name)
    found, count = re.subn(
        r"\n +PERFORM 1 FROM public\.stewardship_campaign c\s[^;]*;", "", text
    )
    assert count == 1
    return found


@pytest.mark.parametrize("stale", [*REPLACED, "missing", "definer", "unordered"])
def test_migration_0235_self_check_refuses_the_old_definitions(db, stale):
    """0235's DO block passes on the installed schema, and refuses each guard
    as it was before, a missing rule, a guard whose rights changed and a run
    guard that locks the credentials before the campaign."""
    text = (MIGRATIONS / "0235_testing_review_actions.sql").read_text(encoding="utf-8")
    acl = re.search(r"^SELECT set_config\(.*?, true\);", text, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?\$check\$;", text, re.M | re.S)[0]
    statement = {
        "missing": "DROP FUNCTION stewardship_addition_rehearsal_v1(uuid,timestamptz)",
        "definer": "ALTER FUNCTION stewardship_proposal_review_guard_v1() "
        "SECURITY DEFINER",
        "unordered": credentials_first(),
    }.get(stale) or definition(REPLACED[stale], stale)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute(acl)
        cursor.execute(check)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match="Migration 0235"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
