"""Additional information and Limitations review decisions (#1685, migration 0126).

The worklists' services record each decision as the stream's own immutable
row under the real web login; SQL admits only what the services may record,
and an Additional information revision saved before 0126 reads by its
follow-up flags. Back to review undoes Handled with a note (#1840,
migrations 0150 and 0151). A No that nobody gave ends no limitation decision
(#3495, migration 0258).
"""

import json
import re
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.accounts.models import PortalUser
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.models import FamilyCampaign
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.pipeline import Action, Stage
from parishkit.stewardship.reports.limitations import (
    LimitationsQuery,
    limitations_report,
)
from parishkit.stewardship.reports.response_dashboard import counted_now
from parishkit.stewardship.responses.census_review import KeyRebound
from parishkit.stewardship.responses.information import (
    StaleItem,
    UndoNeedsNote,
    decide_information,
    information_stage,
    latest_revision,
)
from parishkit.stewardship.responses.limitation_review import (
    answer_id,
    decide_limitations,
    limitation_stage,
)
from parishkit.stewardship.responses.models import (
    AdditionalInformationItem,
    AdditionalInformationRevision,
    LimitationReview,
)

from .auth_builders import signed_in
from .earlier_guards import definition_before, put_back_delete_guards
from .response_builders import activate_response_service, answers_for, respond, start
from .role_grants import web_login
from .task_logins import task_login
from .test_hide_gone_members_postgresql import definition
from .test_limitations_report_postgresql import STAFF, submit_live
from .test_ministry_responses_postgresql import revisit
from .test_ministry_submit_postgresql import BOTH, Home
from .test_stale_submit_postgresql import Device
from .test_weekly_observation_postgresql import respond as respond_text

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema"


def staff_actor():
    """The signed-in fixture Administrator's portal user id."""
    _, login = signed_in()
    assert login.status_code == 302
    return PortalUser.objects.get(email="admin@example.org").pk


def stage_of(item_id):
    """One request's current stage, read as the worklist reads it."""
    item = AdditionalInformationItem.objects.get(pk=item_id)
    return information_stage(item, latest_revision(item_id)).stage


def decide(harness, actor, action, item, *, note="", key=None, bulk=False):
    """One worklist decision on one request, under the real web login."""
    item.refresh_from_db()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        return decide_information(
            harness.service.store,
            actor,
            harness.campaign.pk,
            action,
            {item.pk: item.version},
            note=note,
            request_key=key or uuid4(),
            bulk=bulk,
        )


def test_information_decisions_follow_the_pipeline(live_response_service, google):
    """Accept, Handled, Ignore and Back to review, replays, races and the guard."""
    harness = live_response_service
    actor = staff_actor()
    item = AdditionalInformationItem.objects.get(
        submission=respond_text(harness, "Please call us about the choir")
    )
    assert stage_of(item.pk) is Stage.TO_REVIEW
    key = uuid4()
    (accepted,) = decide(harness, actor, Action.ACCEPT, item, note="Will call", key=key)
    assert accepted.review_decision == "accepted" and accepted.notes == "Will call"
    assert stage_of(item.pk) is Stage.TO_HANDLE
    # The same post again replays its revision; the key with another choice
    # is rebound.
    item.refresh_from_db()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        replay = decide_information(
            harness.service.store,
            actor,
            harness.campaign.pk,
            Action.ACCEPT,
            {item.pk: item.version - 1},
            note="Will call",
            request_key=key,
        )
    assert [row.pk for row in replay] == [accepted.pk]
    with pytest.raises(KeyRebound):
        decide(harness, actor, Action.IGNORE, item, key=key)
    # A stage that no longer offers the action is a race, never a write.
    with pytest.raises(StaleItem):
        decide(harness, actor, Action.ACCEPT, item)
    (handled,) = decide(harness, actor, Action.HANDLED, item)
    assert handled.followed_up and handled.followed_up_by_id == actor
    # A decision with no note keeps the request's Staff notes.
    assert handled.notes == "Will call"
    assert stage_of(item.pk) is Stage.HANDLED
    # Handled is not ignored; its undo needs a note (below).
    with pytest.raises(StaleItem):
        decide(harness, actor, Action.IGNORE, item)
    events = AuditEvent.objects.filter(
        event_type="information_updated", subject_id__in=[accepted.pk, handled.pk]
    )
    assert events.count() == 2


def test_ignore_reopens_with_an_optional_note(live_response_service, google):
    """Ignored goes back to review with no note (#1889), in Python and in SQL
    (the service's revision passes the guard), keeping the notes it had; a
    note given becomes the request's Staff notes."""
    harness = live_response_service
    actor = staff_actor()
    item = AdditionalInformationItem.objects.get(
        submission=respond_text(harness, "Just letting you know")
    )
    (ignored,) = decide(harness, actor, Action.IGNORE, item, note="Only news")
    assert ignored.review_decision == "ignored"
    assert stage_of(item.pk) is Stage.IGNORED
    (back,) = decide(harness, actor, Action.BACK_TO_REVIEW, item)
    assert (back.review_decision, back.notes) == ("none", "Only news")
    assert stage_of(item.pk) is Stage.TO_REVIEW
    decide(harness, actor, Action.IGNORE, item)
    (back,) = decide(harness, actor, Action.BACK_TO_REVIEW, item, note="Misread it")
    assert (back.review_decision, back.notes) == ("none", "Misread it")
    assert stage_of(item.pk) is Stage.TO_REVIEW


def handled_request(harness, actor, text):
    """A request Accepted with a note and then marked Handled on the worklist."""
    item = AdditionalInformationItem.objects.get(submission=respond_text(harness, text))
    decide(harness, actor, Action.ACCEPT, item, note="Will call")
    decide(harness, actor, Action.HANDLED, item)
    item.refresh_from_db()
    assert stage_of(item.pk) is Stage.HANDLED
    return item


def undo_row(actor, item, notes):
    """Handled's undo written directly, as the worklist's service writes it."""
    item.refresh_from_db()
    return AdditionalInformationRevision.objects.create(
        actor_id=actor,
        item_id=item.pk,
        expected_version=item.version,
        request_key=uuid4(),
        follow_up_needed=True,
        followed_up=False,
        confirm_clear=True,
        notes=notes,
        review_decision="accepted",
    )


def test_back_to_review_undoes_handled_with_a_note(live_response_service, google):
    """Handled's undo (#1840): a note, To handle again, completion cleared.

    The worklist and the guard both need a new note (the request's earlier
    notes, carried forward, are not one); a Ministry leader and a stale
    version are refused. The undo keeps the Accept, so the request is To
    handle, follow-up still needed, with the completion (who and when)
    cleared; every revision stays as history, the item's version advances,
    the request's history and Timeline read Back to review, and the counts,
    My review work and the export's To handle selection place it as To
    handle. A repeat of the undo's key replays it.
    """
    from parishkit.stewardship.accounts import admin_context
    from parishkit.stewardship.reports.information import (
        InformationQuery,
        information_page,
    )
    from parishkit.stewardship.reports.information_views import decision_label
    from parishkit.stewardship.reports.information_worklist import (
        WorklistQuery,
        requests,
    )

    from .test_census_resolution_postgresql import leader
    from .test_ministry_reports_postgresql import actor as principal_for

    harness = live_response_service
    actor = staff_actor()
    item = handled_request(harness, actor, "Please call about the picnic")
    for note in ("", "  ", "Will call"):
        with pytest.raises(UndoNeedsNote):
            decide(harness, actor, Action.BACK_TO_REVIEW, item, note=note)
    for notes in ("", "Will call"):
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            pytest.raises(DatabaseError, match="Undoing a handled request"),
            work_transaction(),
        ):
            undo_row(actor, item, notes)
    # A Ministry leader is refused by the service and by the guard.
    head = leader(harness, actor)
    with pytest.raises(PermissionError):
        decide(harness, head, Action.BACK_TO_REVIEW, item, note="Mistake")
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(DatabaseError, match="lacks current authority"),
        work_transaction(),
    ):
        undo_row(head, item, "Mistake")
    # A stale version is a race, never a write.
    item.refresh_from_db()
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(StaleItem),
    ):
        decide_information(
            harness.service.store,
            actor,
            harness.campaign.pk,
            Action.BACK_TO_REVIEW,
            {item.pk: item.version - 1},
            note="Mistake",
            request_key=uuid4(),
        )
    before = item.version
    key = uuid4()
    (undone,) = decide(
        harness, actor, Action.BACK_TO_REVIEW, item, note="Not called yet", key=key
    )
    assert (undone.follow_up_needed, undone.followed_up) == (True, False)
    assert undone.review_decision == "accepted" and undone.confirm_clear
    assert undone.followed_up_at is None and undone.followed_up_by_id is None
    assert undone.notes == "Not called yet"
    item.refresh_from_db()
    assert item.version == before + 1
    assert item.follow_up_needed and item.followed_up_at is None
    assert stage_of(item.pk) is Stage.TO_HANDLE
    assert decision_label(undone) == "Back to review"
    history = AdditionalInformationRevision.objects.filter(item_id=item.pk)
    assert [
        (row.review_decision, row.followed_up)
        for row in history.order_by("expected_version")
    ] == [("accepted", False), ("accepted", True), ("accepted", False)]
    assert history.get(followed_up=True).followed_up_by_id == actor
    assert AuditEvent.objects.filter(
        event_type="information_updated", subject_id=undone.pk
    ).exists()
    # The repeated post replays the undo, even now the request is To handle.
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        replay = decide_information(
            harness.service.store,
            actor,
            harness.campaign.pk,
            Action.BACK_TO_REVIEW,
            {item.pk: before},
            note="Not called yet",
            request_key=key,
        )
    assert [row.pk for row in replay] == [undone.pk]
    # Counted as To handle: the worklist's stage counts, My review work and
    # the selection the To handle export reads; the menu counts To review
    # only, so the request is not in it.
    staff = principal_for(harness, ("staff",), ())
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        _, rows, counts = requests(
            harness.campaign.pk, WorklistQuery.parse({"stage": "to_handle"})
        )
        assert counts == {"to_handle": 1}
        assert [row["id"] for row in rows] == [str(item.pk)]
        # My review work's cards show the menu's read by stage (#2101).
        menu = SimpleNamespace()
        items = [SimpleNamespace(name="information_queue", url="/information/")]
        with transaction.atomic():
            admin_context._open_counts(menu, staff, items, harness.campaign)
        assert menu._stewardship_open_stages["information_queue"] == {"to_handle": 1}
        page = information_page(
            harness.campaign.pk, InformationQuery(needed="yes", completed="no")
        )
        assert [row["id"] for row in page["rows"]] == [str(item.pk)]
    # Handled again marks it afresh, by its new completer.
    (again,) = decide(harness, actor, Action.HANDLED, item)
    assert again.followed_up_at is not None and again.followed_up_at > undone.created_at


def test_migration_0150_check_refuses_the_previous_guard(live_response_service, google):
    """0150's DO block passes as installed and fails on 0126's guard, which
    admitted Handled's undo with no note (the Python service alone refused
    it); rolled back, the installed guard refuses it again."""
    harness = live_response_service
    actor = staff_actor()
    item = handled_request(harness, actor, "Please call about the bake sale")
    text = (MIGRATIONS / "migrations/0150_information_handled_undo.sql").read_text(
        encoding="utf-8"
    )
    check = text[text.index("DO $check$") : text.index("$check$;") + len("$check$;")]
    old = (MIGRATIONS / "migrations/0126_information_limitation_review.sql").read_text(
        encoding="utf-8"
    )
    start = old.index(
        "CREATE OR REPLACE FUNCTION public.stewardship_information_revision_guard_v1()"
    )
    previous = old[start : old.index("END $$;", start) + len("END $$;")]
    own = text[
        text.index("CREATE OR REPLACE FUNCTION public.stewardship_information_rev") : (
            text.index("END $$;") + len("END $$;")
        )
    ]
    with transaction.atomic(), connection.cursor() as cursor:
        # 0158 (#1889) has since replaced the guard without the Ignored
        # reopening's note this check looks for, so it runs on 0150's own
        # body, rolled back with the rest.
        cursor.execute(own)
        cursor.execute(check)  # 0150's definition passes.
        with pytest.raises(DatabaseError, match="Migration 0150"), transaction.atomic():
            cursor.execute(previous)
            cursor.execute(check)
        with transaction.atomic():
            cursor.execute(previous)
            with work_transaction():
                undo_row(actor, item, "Will call")  # 0126's guard admits it.
            transaction.set_rollback(True)
        cursor.execute(check)  # Rolled back to 0150's definition.
        transaction.set_rollback(True)
    assert stage_of(item.pk) is Stage.HANDLED


def test_new_revisions_state_a_decision_and_old_ones_read_by_flags(
    live_response_service, google
):
    """The guard needs a decision; a revision saved before 0126 reads as Ignored.

    The older revision is written with the triggers off, as only a database
    from before migration 0126 holds one; its follow-up was left not needed,
    so it is Ignored, while a request no Staff member saved is To review.
    """
    harness = live_response_service
    actor = staff_actor()
    item = AdditionalInformationItem.objects.get(
        submission=respond_text(harness, "We moved last spring")
    )
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(DatabaseError),
        work_transaction(),
    ):
        AdditionalInformationRevision.objects.create(
            actor_id=actor,
            item_id=item.pk,
            expected_version=item.version,
            request_key=uuid4(),
            follow_up_needed=False,
            followed_up=False,
            notes="",
        )
    # The CHECK ties a decision to the flags.
    with (
        pytest.raises(DatabaseError),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute("SET LOCAL session_replication_role = replica")
        AdditionalInformationRevision.objects.create(
            actor_id=actor,
            item_id=item.pk,
            expected_version=item.version,
            request_key=uuid4(),
            follow_up_needed=True,
            followed_up=False,
            notes="",
            review_decision="ignored",
        )
    assert stage_of(item.pk) is Stage.TO_REVIEW
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        AdditionalInformationRevision.objects.create(
            actor_id=actor,
            item_id=item.pk,
            expected_version=item.version,
            request_key=uuid4(),
            follow_up_needed=False,
            followed_up=False,
            notes="Nothing to do",
        )
        AdditionalInformationItem.objects.filter(pk=item.pk).update(
            version=item.version + 1
        )
    assert latest_revision(item.pk).review_decision is None
    assert stage_of(item.pk) is Stage.IGNORED
    # Out of Ignored with the notes it already has (#1889): no new note is
    # needed, in Python and in SQL (the service's revision passes the guard).
    (reopened,) = decide(harness, actor, Action.BACK_TO_REVIEW, item)
    assert reopened.review_decision == "none" and reopened.notes == "Nothing to do"
    assert stage_of(item.pk) is Stage.TO_REVIEW
    (needed,) = decide(harness, actor, Action.ACCEPT, item, note="Call them")
    assert needed.review_decision == "accepted"
    assert stage_of(item.pk) is Stage.TO_HANDLE
    # The guard ignores only a request To review: a To handle one goes back
    # to review first.
    item.refresh_from_db()
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(DatabaseError, match="Only a request to review"),
        work_transaction(),
    ):
        AdditionalInformationRevision.objects.create(
            actor_id=actor,
            item_id=item.pk,
            expected_version=item.version,
            request_key=uuid4(),
            follow_up_needed=False,
            followed_up=False,
            notes="",
            review_decision="ignored",
        )
    (cleared,) = decide(harness, actor, Action.BACK_TO_REVIEW, item)
    assert cleared.review_decision == "none"
    assert stage_of(item.pk) is Stage.TO_REVIEW


def test_bulk_information_decisions_are_all_or_none(live_response_service, google):
    """A bulk decision records every request or, after a race, none."""
    harness = live_response_service
    actor = staff_actor()
    item = AdditionalInformationItem.objects.get(
        submission=respond_text(harness, "Bulk one")
    )
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        with pytest.raises(StaleItem):
            decide_information(
                harness.service.store,
                actor,
                harness.campaign.pk,
                Action.ACCEPT,
                {item.pk: item.version + 1},
                note="",
                request_key=uuid4(),
                bulk=True,
            )
        with pytest.raises(PermissionError):
            decide_information(
                harness.service.store,
                actor,
                harness.campaign.pk,
                Action.ACCEPT,
                {uuid4(): 1},
                note="",
                request_key=uuid4(),
                bulk=True,
            )
        bulk = uuid4()
        first = decide_information(
            harness.service.store,
            actor,
            harness.campaign.pk,
            Action.ACCEPT,
            {item.pk: item.version},
            note="All of these",
            request_key=bulk,
            bulk=True,
        )
        again = decide_information(
            harness.service.store,
            actor,
            harness.campaign.pk,
            Action.ACCEPT,
            {item.pk: item.version},
            note="All of these",
            request_key=bulk,
            bulk=True,
        )
    assert [row.pk for row in again] == [row.pk for row in first]
    assert first[0].request_key != bulk


def limitation_rows(harness, scope=None):
    """The Limitations report's rows, read under the restricted web login."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True), transaction.atomic():
        return limitations_report(
            harness.campaign.pk, LimitationsQuery.parse({}), STAFF, scope=scope
        )


def decide_answer(harness, actor, action, item, version, *, note="", key=None):
    """One worklist decision on one answer, under the real web login."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        return decide_limitations(
            harness.service.store,
            actor,
            harness.campaign.pk,
            action,
            {item: version},
            note=note,
            request_key=key or uuid4(),
        )


def resubmit(harness, *, cannot_serve, cannot_attend=True):
    """The Family answers again, giving or clearing its two limitations."""
    with web_login():
        form = revisit(harness)
        answers = answers_for(form)
        answers["cannot_attend"] = cannot_attend
        answers["service"] = {
            "members": {"3": {"cannot_serve": cannot_serve}},
            "proposed_members": {},
        }
        return respond(harness, form, answers)


def test_limitation_decisions_follow_the_resubmission_rule(response_service, google):
    """A decision holds while the Family keeps its answer, and only then.

    Answering again unchanged keeps it; clearing the answer removes the row,
    and giving it again later is a new To review row. The guard admits only
    the steps the decision in force allows, at the current version, on the
    Family's effective response.
    """
    harness = response_service
    start(harness)
    harness = activate_response_service(harness)
    first = submit_live(harness, cannot_serve=True)
    actor = staff_actor()
    family = FamilyCampaign.objects.get(pk=first.family_id)
    member = answer_id(family.family_duid, "member", "3")
    whole = answer_id(family.family_duid, "family")
    rows = limitation_rows(harness)
    assert [row["version"] for row in rows["members"] + rows["families"]] == [0, 0]
    (accepted,) = decide_answer(harness, actor, Action.ACCEPT, member, 0)
    assert accepted.decision == "accepted" and accepted.submission_id == first.pk
    assert limitation_stage(accepted).stage is Stage.TO_HANDLE
    assert AuditEvent.objects.filter(
        event_type="limitation_reviewed", subject_id=accepted.pk
    ).exists()
    (ignored,) = decide_answer(harness, actor, Action.IGNORE, whole, 0)
    with pytest.raises(StaleItem):
        decide_answer(harness, actor, Action.IGNORE, member, 0)
    # Reopening it takes an optional note (#1889); it is ignored again.
    (back,) = decide_answer(harness, actor, Action.BACK_TO_REVIEW, whole, 1)
    assert limitation_stage(back).stage is Stage.TO_REVIEW
    decide_answer(harness, actor, Action.IGNORE, whole, 2)
    # Answering again unchanged keeps both decisions in force.
    resubmit(harness, cannot_serve=True)
    rows = limitation_rows(harness)
    assert [
        (row["decision"], row["in_force"], row["version"]) for row in rows["members"]
    ] == [("accepted", True, 1)]
    assert [(row["decision"], row["in_force"]) for row in rows["families"]] == [
        ("ignored", True)
    ]
    (handled,) = decide_answer(harness, actor, Action.HANDLED, member, 1)
    assert limitation_stage(handled).stage is Stage.HANDLED
    # The guard refuses a step the decision in force does not allow, and an
    # earlier response, written directly.
    current = FamilyCampaign.objects.get(pk=family.pk).effective_submission_id
    for decision, version, submission in (
        ("none", 2, current),
        ("accepted", 1, current),
        ("handled", 2, first.pk),
    ):
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            pytest.raises(DatabaseError, match="Limitation review lacks"),
            work_transaction(),
        ):
            LimitationReview.objects.create(
                actor_id=actor,
                family_id=family.pk,
                submission_id=submission,
                kind="member",
                member_key="3",
                expected_version=version,
                request_key=uuid4(),
                decision=decision,
            )
    # Clearing the answer withdraws the Member's row; giving it again is a
    # new To review row, whatever the earlier decision was.
    resubmit(harness, cannot_serve=False)
    assert limitation_rows(harness)["members"] == []
    resubmit(harness, cannot_serve=True)
    (row,) = limitation_rows(harness)["members"]
    assert (row["decision"], row["in_force"], row["version"]) == ("handled", False, 2)
    (again,) = decide_answer(harness, actor, Action.ACCEPT, member, 2)
    assert limitation_stage(again).stage is Stage.TO_HANDLE
    # Reviews are history: never changed or removed.
    for statement in (
        "UPDATE stewardship_limitation_review SET note='changed' WHERE id=%s",
        "DELETE FROM stewardship_limitation_review WHERE id=%s",
    ):
        with (
            pytest.raises(DatabaseError, match="immutable"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(statement, [again.pk])


def answer_undo_row(actor, family, note):
    """Handled's undo of Member 3's answer written directly, at its version."""
    latest = (
        LimitationReview.objects.filter(family_id=family.pk, kind="member")
        .order_by("-expected_version")
        .first()
    )
    return LimitationReview.objects.create(
        actor_id=actor,
        family_id=family.pk,
        submission_id=FamilyCampaign.objects.get(pk=family.pk).effective_submission_id,
        kind="member",
        member_key="3",
        expected_version=latest.expected_version + 1,
        request_key=uuid4(),
        decision="accepted",
        note=note,
    )


def test_back_to_review_undoes_a_handled_answer(response_service, google):
    """Handled's undo (#1840): an accepted row with a note, To handle again.

    The service and the guard both need a note; a Ministry leader and a
    stale version are refused. The undo is one more immutable row, so the
    history keeps the Handled one, the answer's version advances and the
    counts place it as To handle; Handled again marks it afresh, and an
    answer given again unchanged keeps its Handled, which can be undone
    the same way. A repeat of the undo's key replays it.
    """
    from types import SimpleNamespace

    from parishkit.stewardship.accounts import admin_context
    from parishkit.stewardship.accounts.policy import Principal
    from parishkit.stewardship.reports.limitation_worklist import (
        answer_rows,
        at_stage,
    )

    from .test_census_resolution_postgresql import leader

    harness = response_service
    start(harness)
    harness = activate_response_service(harness)
    first = submit_live(harness, cannot_serve=True)
    actor = staff_actor()
    family = FamilyCampaign.objects.get(pk=first.family_id)
    member = answer_id(family.family_duid, "member", "3")
    accept_key = uuid4()
    decide_answer(harness, actor, Action.ACCEPT, member, 0, key=accept_key)
    # Accept's key sent again as Back to review at the same version: both
    # store accepted, but Accept stored it on To review, so it is no repeat.
    with pytest.raises(KeyRebound):
        decide_answer(
            harness,
            actor,
            Action.BACK_TO_REVIEW,
            member,
            0,
            note="Oops",
            key=accept_key,
        )
    (handled,) = decide_answer(harness, actor, Action.HANDLED, member, 1)
    assert limitation_stage(handled).stage is Stage.HANDLED
    for note in ("", "  "):
        with pytest.raises(UndoNeedsNote):
            decide_answer(harness, actor, Action.BACK_TO_REVIEW, member, 2, note=note)
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(DatabaseError, match="Limitation review lacks"),
        work_transaction(),
    ):
        answer_undo_row(actor, family, " ")
    head = leader(harness, actor)
    with pytest.raises(PermissionError):
        decide_answer(harness, head, Action.BACK_TO_REVIEW, member, 2, note="Oops")
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(DatabaseError, match="Limitation review lacks"),
        work_transaction(),
    ):
        answer_undo_row(head, family, "Oops")
    with pytest.raises(StaleItem):
        decide_answer(harness, actor, Action.BACK_TO_REVIEW, member, 1, note="Oops")
    key = uuid4()
    (undone,) = decide_answer(
        harness, actor, Action.BACK_TO_REVIEW, member, 2, note="Not yet", key=key
    )
    assert (undone.decision, undone.note) == ("accepted", "Not yet")
    assert limitation_stage(undone).stage is Stage.TO_HANDLE
    assert AuditEvent.objects.filter(
        event_type="limitation_reviewed", subject_id=undone.pk
    ).exists()
    assert list(
        LimitationReview.objects.filter(family_id=family.pk, kind="member")
        .order_by("expected_version")
        .values_list("decision", flat=True)
    ) == ["accepted", "handled", "accepted"]
    (replay,) = decide_answer(
        harness, actor, Action.BACK_TO_REVIEW, member, 2, note="Not yet", key=key
    )
    assert replay.pk == undone.pk
    # The undo's key is no Accept, though it stored accepted too.
    with pytest.raises(KeyRebound):
        decide_answer(harness, actor, Action.ACCEPT, member, 2, key=key)
    (row,) = limitation_rows(harness)["members"]
    assert (row["decision"], row["in_force"], row["version"]) == ("accepted", True, 3)
    # Counted as To handle on the page; the menu counts To review only, so
    # only the Family's cannot-attend answer is in it.
    _, counts = at_stage(answer_rows(limitation_rows(harness)), "to_handle")
    assert (counts.get("to_handle"), counts.get("to_review")) == (1, 1)
    items = [
        SimpleNamespace(name="limitations_report", url="/admin/reports/limitations/")
    ]
    reader = Principal(actor, frozenset({"staff"}), frozenset())
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        menu = admin_context._open_counts(
            SimpleNamespace(), reader, items, harness.campaign
        )
    assert menu.get("limitations_report") == 1
    # Handled again, kept by an unchanged answer, and undone again.
    decide_answer(harness, actor, Action.HANDLED, member, 3)
    resubmit(harness, cannot_serve=True)
    (row,) = limitation_rows(harness)["members"]
    assert (row["decision"], row["in_force"]) == ("handled", True)
    (again,) = decide_answer(
        harness, actor, Action.BACK_TO_REVIEW, member, 4, note="Still not done"
    )
    assert limitation_stage(again).stage is Stage.TO_HANDLE


def test_migration_0151_check_refuses_the_previous_guard(response_service, google):
    """0151's DO block passes as installed and fails on 0126's guard, which
    refused any step from Handled; rolled back, the installed guard admits
    the undo again."""
    harness = response_service
    start(harness)
    harness = activate_response_service(harness)
    first = submit_live(harness, cannot_serve=True)
    actor = staff_actor()
    family = FamilyCampaign.objects.get(pk=first.family_id)
    member = answer_id(family.family_duid, "member", "3")
    decide_answer(harness, actor, Action.ACCEPT, member, 0)
    decide_answer(harness, actor, Action.HANDLED, member, 1)
    text = (MIGRATIONS / "migrations/0151_limitation_handled_undo.sql").read_text(
        encoding="utf-8"
    )
    check = text[text.index("DO $check$") : text.index("$check$;") + len("$check$;")]
    old = (MIGRATIONS / "migrations/0126_information_limitation_review.sql").read_text(
        encoding="utf-8"
    )
    start_at = old.index(
        "CREATE FUNCTION public.stewardship_limitation_review_guard_v1()"
    )
    previous = (
        "CREATE OR REPLACE FUNCTION"
        + old[start_at + len("CREATE FUNCTION") : old.index("END $$;", start_at) + 7]
    )
    own = text[
        text.index(
            "CREATE OR REPLACE FUNCTION public.stewardship_limitation_review_guard_v1()"
        ) : text.index("END $$;") + len("END $$;")
    ]
    with transaction.atomic(), connection.cursor() as cursor:
        # 0158 (#1889) has since replaced the guard without the Ignored
        # answer's note this check looks for, so it runs on 0151's own body,
        # rolled back with the rest, and with the guard's DELETE (0232,
        # #3151, moved it).
        put_back_delete_guards(cursor)
        cursor.execute(own)
        cursor.execute(check)  # 0151's definition passes.
        with pytest.raises(DatabaseError, match="Migration 0151"), transaction.atomic():
            cursor.execute(previous)
            cursor.execute(check)
        with transaction.atomic():
            cursor.execute(previous)
            with (
                pytest.raises(DatabaseError, match="Limitation review lacks"),
                work_transaction(),
            ):
                answer_undo_row(actor, family, "Not yet")
            transaction.set_rollback(True)
        cursor.execute(check)  # Rolled back to the installed definition.
        with work_transaction():
            answer_undo_row(actor, family, "Not yet")  # The new guard admits it.
            transaction.set_rollback(True)
        transaction.set_rollback(True)


def submit_everyone(harness):
    """A live response in which Member 3, a Member the Family adds on the
    form and the Family itself each give their limitation."""
    from ..census_factory import member
    from .response_builders import load_form

    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        added = str(uuid4())
        answers["proposed_members"][added] = member(
            first_name="New", last_name="Person"
        )
        answers["ministries"]["proposed_members"][added] = {"join": []}
        answers["cannot_attend"] = True
        answers["service"] = {
            "members": {"3": {"cannot_serve": True}},
            "proposed_members": {added: {"cannot_serve": True}},
        }
        # A Member who cannot participate leaves every Ministry, as
        # submit_live's does.
        answers["ministries"]["members"]["3"] = {"join": [], "leave": [4]}
        return respond(harness, form, answers), added


def test_limitation_bulk_proposed_members_and_the_sql_checks(response_service, google):
    """Bulk decisions cover every kind of answer, a proposed Member's too,
    all or none; replays and rebound keys behave as on the page; a Ministry
    leader may not decide; SQL admits a reopening with no note (#1889); and
    SQL alone refuses a row without its audit event, and a change of
    history."""
    from .test_ministry_reports_postgresql import actor as policy_actor

    harness = response_service
    start(harness)
    harness = activate_response_service(harness)
    response, added = submit_everyone(harness)
    actor = staff_actor()
    duid = FamilyCampaign.objects.get(pk=response.family_id).family_duid
    items = [
        answer_id(duid, "member", "3"),
        answer_id(duid, "proposed_member", added),
        answer_id(duid, "family"),
    ]
    rows = limitation_rows(harness)
    assert {row["kind"] for row in rows["members"] + rows["families"]} == {
        "member",
        "proposed_member",
        "family",
    }

    def bulk(action, versions, key, note=""):
        """One bulk decision under the real web login."""
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            return decide_limitations(
                harness.service.store,
                actor,
                harness.campaign.pk,
                action,
                versions,
                note=note,
                request_key=key,
                bulk=True,
            )

    # One stale answer and nothing is recorded.
    with pytest.raises(StaleItem):
        bulk(Action.ACCEPT, dict(zip(items, (0, 0, 5), strict=True)), uuid4())
    assert not LimitationReview.objects.exists()
    key = uuid4()
    first = bulk(Action.ACCEPT, dict.fromkeys(items, 0), key)
    assert len(first) == 3 and all(row.decision == "accepted" for row in first)
    again = bulk(Action.ACCEPT, dict.fromkeys(items, 0), key)
    assert [row.pk for row in again] == [row.pk for row in first]
    with pytest.raises(KeyRebound):
        bulk(Action.IGNORE, dict.fromkeys(items, 0), key)
    proposed = next(row for row in first if row.kind == "proposed_member")
    assert proposed.member_key == added
    assert limitation_stage(proposed).stage is Stage.TO_HANDLE
    # A Ministry leader may not decide.
    leader = policy_actor(harness, ("ministry_leader",), (4,))
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(PermissionError),
    ):
        decide_limitations(
            harness.service.store,
            leader.identity,
            harness.campaign.pk,
            Action.HANDLED,
            {items[0]: 1},
            note="",
            request_key=uuid4(),
        )
    # Back to review, then Ignore, on the Family's answer; the guard admits
    # reopening it with no note (#1889), so only the missing audit event
    # refuses the row written directly.
    family = FamilyCampaign.objects.get(pk=response.family_id)
    decide_answer(harness, actor, Action.BACK_TO_REVIEW, items[2], 1)
    decide_answer(harness, actor, Action.IGNORE, items[2], 2)
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(DatabaseError, match="requires its audit"),
        work_transaction(),
    ):
        LimitationReview.objects.create(
            actor_id=actor,
            family_id=family.pk,
            submission_id=response.pk,
            kind="family",
            member_key="",
            expected_version=3,
            request_key=uuid4(),
            decision="none",
        )
    # A row the guard admits still needs its audit event to commit.
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(DatabaseError, match="requires its audit"),
        work_transaction(),
    ):
        LimitationReview.objects.create(
            actor_id=actor,
            family_id=family.pk,
            submission_id=response.pk,
            kind="member",
            member_key="3",
            expected_version=1,
            request_key=uuid4(),
            decision="handled",
        )
    assert LimitationReview.objects.count() == 5


def test_an_answer_the_form_left_out_keeps_its_decision():
    """Only an answer stated the other way ends a decision (rule 5): one a
    later form left out is not stated at all."""
    cases = (
        ({"service": {"members": {}}}, "member", "3", False),
        ({"service": {"members": {"3": {"cannot_serve": False}}}}, "member", "3", True),
        ({"service": {}}, "proposed_member", str(uuid4()), False),
        ({"cannot_attend": False}, "family", "", True),
        ({}, "family", "", False),
    )
    with connection.cursor() as cursor:
        for answers, kind, key, stated in cases:
            cursor.execute(
                "SELECT stewardship_limitation_stated_v1(%s::jsonb,%s,%s),"
                "stewardship_limitation_answer_v1(%s::jsonb,%s,%s)",
                [json.dumps(answers), kind, key] * 2,
            )
            assert cursor.fetchone() == (stated, False), (answers, kind)


def test_the_menu_counts_the_answers_to_review(response_service, google):
    """The menu's Limitations count is the worklist's To review count (R39
    finding 10), for Staff and an Administrator alike: a decision moves an
    answer out of it, Back to review brings it back, none left counts 0
    (no number drawn), and a viewer the page refuses gets no count."""
    from types import SimpleNamespace

    from parishkit.stewardship.accounts import admin_context
    from parishkit.stewardship.accounts.policy import Principal
    from parishkit.stewardship.reports.limitation_worklist import (
        answer_rows,
        at_stage,
    )

    harness = response_service
    start(harness)
    harness = activate_response_service(harness)
    first = submit_live(harness, cannot_serve=True)
    actor = staff_actor()
    readers = [
        Principal(actor, frozenset({role}), frozenset())
        for role in ("staff", "administrator")
    ]
    items = [
        SimpleNamespace(name="limitations_report", url="/admin/reports/limitations/")
    ]
    family = FamilyCampaign.objects.get(pk=first.family_id)
    member = answer_id(family.family_duid, "member", "3")
    whole = answer_id(family.family_duid, "family")

    def count(principal):
        """The menu's count, read as the web role reads it (0 draws no number)."""
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            return admin_context._open_counts(
                SimpleNamespace(), principal, items, harness.campaign
            ).get("limitations_report")

    def to_review():
        """The page's own To review count, from the page's own rows."""
        _, counts = at_stage(answer_rows(limitation_rows(harness)), "to_review")
        return counts.get("to_review", 0)

    def check(expected):
        """Every reader's menu count is the page's To review count."""
        assert to_review() == expected
        for principal in readers:
            assert count(principal) == expected, principal.roles

    # The Member's answer and the Family's cannot-attend answer.
    check(2)
    decide_answer(harness, actor, Action.ACCEPT, member, 0)
    check(1)
    decide_answer(harness, actor, Action.BACK_TO_REVIEW, member, 1)
    check(2)
    # Nothing left to review: 0, which the menu draws as no number.
    decide_answer(harness, actor, Action.ACCEPT, member, 2)
    decide_answer(harness, actor, Action.IGNORE, whole, 0)
    check(0)
    leader = Principal(actor, frozenset({"ministry_leader"}), frozenset({1}))
    assert count(leader) is None


# --- A No that nobody gave (#3495, frozen 0258) ----------------------------------

FOUR = "4"
RULE = "stewardship_limitation_in_force_v1"
MIGRATION = (MIGRATIONS / "migrations/0258_keep_limitation_decision.sql").read_text(
    encoding="utf-8"
)
CHECK = MIGRATION[MIGRATION.index("DO $check$") :]
ACL = re.search(r"^SELECT set_config\(.*?\), true\);", MIGRATION, re.M | re.S)[0]
EARLIER = definition_before("0258", RULE)


def says(unable):
    """A change that answers "Cannot participate" for Member 4, who is in no
    Ministry, and that the Family cannot attend."""

    def apply(answers):
        """Give the answers as the form does."""
        answers["cannot_attend"] = True
        answers["service"] = {
            "members": {FOUR: {"cannot_serve": unable}},
            "proposed_members": {},
        }

    return apply


def submit_unasked(home):
    """Two Submits in a row that each store a No for Member 4 that nobody gave.

    ParishSoft leaves the Member out, and so does the Family's next response. Two
    pages opened then are submitted after ParishSoft lists the Member again. On
    both, and only there, the Family says that it can attend.
    """
    home.refresh(missing=(FOUR,))
    left_out = home.submit(lambda answers: answers.update(cannot_attend=True)).answers
    assert left_out["cannot_attend"] and FOUR not in left_out["service"]["members"]
    pages = [Device.open(home.harness) for _ in range(2)]
    home.refresh()
    for page in pages:
        page.answers["cannot_attend"] = False
        response, _ = page.submit()
        assert response.answers["service"]["members"][FOUR]["cannot_serve"] is False
        assert response.card_answers["not_asked"] == [FOUR]


@BOTH
def test_a_no_nobody_gave_ends_no_decision(response_service, live):
    """Staff's Handled on Member 4's answer stands when the Family says Yes again
    after such a No, on the list and for the guard. A No that the Family gives ends
    it, and so does its own answer, on those same pages, that it can attend."""
    home = Home(response_service, live=live, members=(FOUR,))
    first = home.submit(says(True))
    scope = counted_now(home.harness.campaign.pk)
    member, whole = (
        answer_id(first.family.family_duid, *answer, epoch=first.rehearsal_epoch_id)
        for answer in (("member", FOUR), ("family",))
    )

    def decide_on(action, item, version, **options):
        """One decision by Staff."""
        staff = home.staff.identity
        return decide_answer(home.harness, staff, action, item, version, **options)[0]

    def listed():
        """Each listed answer's decision, whether it holds, and its version."""
        rows = limitation_rows(home.harness, scope)
        return {
            row["kind"]: (row["decision"], row["in_force"], row["version"])
            for row in rows["members"] + rows["families"]
        }

    decide_on(Action.ACCEPT, member, 0)
    handled = decide_on(Action.HANDLED, member, 1)
    decide_on(Action.IGNORE, whole, 0)
    submit_unasked(home)
    # The Member's answer stays listed (#3497); the Family said that it can attend.
    assert listed() == {"member": ("handled", True, 2)}
    home.submit(says(True))
    assert listed() == {"member": ("handled", True, 2), "family": ("ignored", False, 1)}
    assert limitation_stage(handled).stage is Stage.HANDLED
    # The earlier rule took that No for the Family's answer.
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(EARLIER)
        assert limitation_stage(handled).stage is Stage.TO_REVIEW
        transaction.set_rollback(True)
    # The guard admits what only a Handled in force allows.
    decide_on(Action.BACK_TO_REVIEW, member, 2, note="Not yet")
    decide_on(Action.HANDLED, member, 3)
    home.submit(says(False))
    home.submit(says(True))
    assert listed()["member"] == ("handled", False, 4)
    decide_on(Action.ACCEPT, member, 4)


CONDITION = (
    "          -- A No stored for a person the submitted page did not ask about, whom\n"
    "          -- the response names under 'not_asked', is nobody's answer (#3495).\n"
    "          AND (later.card_answers->'not_asked' OPERATOR(pg_catalog.?)"
    " r.member_key) IS NOT TRUE"
)


def installed(cursor):
    """The rule as installed: its whole text, owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname=%s",
        [RULE],
    )
    return cursor.fetchall()


def test_only_the_condition_of_0258_is_new():
    """The frozen body is the newest earlier one with the condition added."""
    new = definition(MIGRATION, RULE)
    assert new.count(CONDITION) == 1
    assert new.replace(f"\n{CONDITION}", "").strip() == EARLIER.strip()


def test_0258_upgrades_to_what_a_fresh_install_has():
    """On the earlier body, the whole file installs exactly what migrating an empty
    database installed."""
    with transaction.atomic(), connection.cursor() as cursor:
        fresh = installed(cursor)
        cursor.execute(EARLIER)
        assert len(fresh) == 1 and installed(cursor) != fresh
        cursor.execute(MIGRATION)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


SIGNATURE = f"public.{RULE}(uuid)"
BODY, KEPT = "a limitation decision still ends", "the replaced function lost or changed"
REFUSED = {
    "earlier": (EARLIER, BODY),
    "definer": (f"ALTER FUNCTION {SIGNATURE} SECURITY DEFINER", BODY),
    "volatile": (f"ALTER FUNCTION {SIGNATURE} VOLATILE", BODY),
    "search path": (f"ALTER FUNCTION {SIGNATURE} SET search_path TO public", BODY),
    "gone": (f"ALTER FUNCTION {SIGNATURE} RENAME TO stewardship_other", BODY),
    "setting": (f"ALTER FUNCTION {SIGNATURE} SET jit TO off", KEPT),
    "grant": (f"GRANT EXECUTE ON FUNCTION {SIGNATURE} TO other_3495", KEPT),
    "revoke": (f"REVOKE EXECUTE ON FUNCTION {SIGNATURE} FROM PUBLIC", KEPT),
    "owner": (f"ALTER FUNCTION {SIGNATURE} OWNER TO other_3495", KEPT),
    "second definition": (
        f"CREATE FUNCTION public.{RULE}(text) RETURNS int LANGUAGE sql AS 'SELECT 1'",
        KEPT,
    ),
}


@pytest.mark.parametrize("change", REFUSED)
def test_the_closing_check_of_0258_refuses(change):
    """The check passes as installed, and refuses each other state."""
    statement, message = REFUSED[change]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("CREATE ROLE other_3495")
        cursor.execute(ACL)
        cursor.execute(CHECK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0258: {message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
