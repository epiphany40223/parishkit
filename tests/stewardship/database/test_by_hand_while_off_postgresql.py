"""A Member's contact changes while the ParishSoft update is off (#3713).

The ``parishsoft_publication`` setting says who carries a name, birth date,
language, email or phone change into ParishSoft: the update, or, while it is off
(the default, in tests too), staff, as for every other change. The stored change
is the same either way. These tests take the steps as Staff do, over HTTP or
through the service on the restricted web login, and move the setting between
them. A refresh after the mark is ``test_removed_value_refresh_postgresql``'s,
and a mark before an update run ``test_publication_worker_postgresql``'s.
"""

import csv
import io
from uuid import uuid4

import pytest

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.pipeline import Stage, Stream
from parishkit.stewardship.reports.census_publication import waiting
from parishkit.stewardship.reports.review_run_models import ReviewRun
from parishkit.stewardship.responses.models import ProposalResolution
from parishkit.stewardship.responses.publication_tasks import approved_changes

from .census_decisions import decide, fresh, mark
from .task_logins import task_login
from .test_census_bulk_review_postgresql import prepared as two_names
from .test_census_pipeline_review_postgresql import prepared, state
from .test_census_taken_back_postgresql import begin, noted
from .test_census_worklist_page_postgresql import ROUTE, staff_browser
from .test_census_worklist_page_postgresql import decide as decision
from .test_information_followup_postgresql import search
from .test_publication_plans_postgresql import owner
from .test_refresh_checks_postgresql import census_row, refresh
from .test_refresh_checks_postgresql import prepared as before_a_refresh
from .test_removed_value_refresh_postgresql import SOURCES, MemberCase
from .test_review_wizard_postgresql import location
from .test_review_wizard_postgresql import start as start_review
from .test_review_work_postgresql import matches, principal_of

pytestmark = pytest.mark.django_db(transaction=True)

REFUSED = "cannot be resolved that way"


def drawn(body, proposal):
    """The change's table row in a Census changes page."""
    page = body.decode()
    return page.split(f'id="census-row-{proposal.pk}"')[1].split("</tr>")[0]


def posted(browser, form):
    """Post ``form`` to Census changes as the restricted web login, the only one
    the census guard lets undo a mark; its (response, body)."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        return search(browser, ROUTE, form)


def test_staff_accept_mark_and_undo_a_name_over_http(response_service, google):
    """Each step answers with the row at its next stage: To enter by hand,
    Entered by hand, and back again with the undo's note."""
    _, _, _, rows = prepared(response_service)
    name = rows["first_name"]
    assert name.handling == "api"
    browser = staff_browser(google)
    for action, note, stage, execution in (
        ("accept", "", "To enter by hand", "pending"),
        ("entered_by_hand", "", "Entered by hand", "resolved_external"),
        ("back_to_review", "Not typed in yet", "To enter by hand", "pending"),
    ):
        response, body = posted(browser, decision(fresh(name), action, note=note))
        assert response.status_code == 200, action
        assert f'<span class="status-word">{stage}</span>' in drawn(body, name)
        assert state(name)[:2] == ("approved", execution)


def test_a_bulk_mark_covers_names_and_other_changes_alike(response_service, google):
    """Staff tick a name with a prefix, mark both at once and undo both at once."""
    harness, _, staff, rows = prepared(response_service)
    chosen = [rows["first_name"], rows["prefix"]]
    decide(harness, staff, chosen, "accept")
    browser = staff_browser(google)
    for action, note, execution in (
        ("entered_by_hand", "", "resolved_external"),
        ("back_to_review", "Not typed in yet", "pending"),
    ):
        form = {
            "stage": "all",
            "bulk": action,
            "bulk_key": str(uuid4()),
            "bulk_note": note,
            "item": [f"{row.pk}:{fresh(row).version}" for row in chosen],
        }
        response, _ = posted(browser, form)
        assert response.status_code == 200, action
        assert {state(row)[:2] for row in chosen} == {("approved", execution)}


def test_with_the_update_on_the_page_and_the_service_refuse_a_first_mark(
    response_service, google, settings
):
    """The update sends the change, so nobody marks it. SQL would take the
    mark: only these two checks refuse it."""
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = True
    harness, _, staff, rows = prepared(response_service)
    name = rows["first_name"]
    browser = staff_browser(google)
    response, body = search(browser, ROUTE, decision(name, "accept"))
    assert response.status_code == 200
    row = drawn(body, name)
    assert '<span class="status-word">Ready to update</span>' in row
    assert 'data-row-action="entered_by_hand"' not in row
    accepted = fresh(name)
    response, _ = search(browser, ROUTE, decision(accepted, "entered_by_hand"))
    assert response.status_code == 400
    with pytest.raises(ValueError, match=REFUSED):
        decide(harness, staff, [accepted], "entered_by_hand")
    assert not ProposalResolution.objects.exists()
    # The setting alone decides: the same stored change is marked without it.
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = False
    decide(harness, staff, [accepted], "entered_by_hand")
    assert state(name)[1] == "resolved_external"


def test_a_name_found_wrong_is_marked_again_with_the_update_on(
    response_service, settings
):
    """It was marked while the update was off, so staff finish it. Its undo then
    leaves it to whoever carries it now."""
    harness, staff, rows = before_a_refresh(response_service)
    name = rows["first_name"]
    mark(harness, staff, [name])
    refresh(harness, member={"firstName": "Someone else"})
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = True
    assert census_row(harness, name)["stage"] == Stage.ENTERED_INCORRECTLY
    decide(harness, staff, [fresh(name)], "entered_by_hand")
    assert census_row(harness, name)["stage"] == Stage.ENTERED_BY_HAND
    decide(harness, staff, [fresh(name)], "back_to_review", note="Send it")
    assert census_row(harness, name)["stage"] == Stage.READY_TO_UPDATE
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = False
    assert census_row(harness, name)["stage"] == Stage.TO_ENTER_BY_HAND


def test_switched_on_later_the_update_sends_only_what_nobody_marked(
    response_service, settings
):
    """A marked change stays Entered by hand and is never planned; the other goes
    to Ready to update by itself."""
    harness, _, staff, _, names = two_names(response_service)
    marked, waits = names
    decide(harness, staff, names, "accept")
    mark(harness, staff, [marked])
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = True
    assert census_row(harness, marked)["stage"] == Stage.ENTERED_BY_HAND
    assert census_row(harness, waits)["stage"] == Stage.READY_TO_UPDATE
    assert set(approved_changes(harness.campaign.pk)) == {waits}
    assert waiting(harness.campaign.pk)["changes"] == 1


@pytest.mark.parametrize("execution", ["failed", "queued"])
def test_a_change_an_earlier_run_left_is_not_marked(response_service, execution):
    """The known limit: a change whose last update attempt failed, or whose run
    never finished, takes no mark, with the update off too."""
    harness, _, staff, rows = prepared(response_service)
    decide(harness, staff, [rows["first_name"]], "accept")
    owner(
        "UPDATE stewardship_proposed_change SET execution=%s WHERE id=%s",
        [execution, rows["first_name"].pk],
    )
    with pytest.raises(ValueError, match=REFUSED):
        decide(harness, staff, [fresh(rows["first_name"])], "entered_by_hand")


@pytest.mark.parametrize(
    ("execution", "stage"),
    [("failed", Stage.TO_ENTER_BY_HAND), ("queued", Stage.CONFIRMED)],
)
def test_typing_it_into_parishsoft_finishes_what_an_earlier_run_left(
    response_service, execution, stage
):
    """The way out of that limit: the refresh that reads the value moves it on."""
    harness, staff, rows = before_a_refresh(response_service)
    name = rows["first_name"]
    decide(harness, staff, [name], "accept")
    owner(
        "UPDATE stewardship_proposed_change SET execution=%s WHERE id=%s",
        [execution, name.pk],
    )
    refresh(harness, member={"firstName": "Requested"})
    assert census_row(harness, name)["stage"] == stage


@pytest.mark.parametrize(
    ("field", "answer"), [("nickname", "Bobby"), ("email", "new@example.org")]
)
def test_the_family_answers_again_after_the_mark(response_service, field, answer):
    """The same answer makes no change; the old value back is one To review that
    says the Family withdrew what was entered."""
    _, old, third = SOURCES[field]
    case = MemberCase(response_service, field, old, answer, third)
    begin(response_service, case)
    entered = case.answer(answer)
    case.enter(entered)
    case.leave()
    assert case.changes() == [entered]
    back = case.answer(old)
    assert back.pk != entered.pk
    row = case.row(back)
    assert row["stage"] == Stage.TO_REVIEW and noted(row, case)
    assert fresh(entered).execution == "resolved_external"


def test_another_answer_after_the_mark_is_a_new_change(response_service):
    """The Family changes its mind once more: To review, the mark kept."""
    _, old, third = SOURCES["email"]
    case = MemberCase(response_service, "email", old, "new@example.org", third)
    begin(response_service, case)
    entered = case.answer(case.new)
    case.enter(entered)
    another = case.answer(third)
    assert another.pk != entered.pk
    assert case.row(another)["stage"] == Stage.TO_REVIEW
    assert fresh(entered).execution == "resolved_external"


@pytest.mark.parametrize("updates", [False, True], ids=["update off", "update on"])
def test_counts_the_wizard_and_the_download_follow_the_setting(
    response_service, google, settings, updates
):
    """While the update is off an accepted name waits on Staff everywhere: My
    review work's card (which agrees with Home and the menu), Review one at a
    time's Waiting and the download. While it is on, it waits in none."""
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = updates
    harness, _, staff, rows = prepared(response_service)
    name = rows["first_name"]
    decide(harness, staff, [name], "accept")
    cards = matches(harness, principal_of(harness, staff))[Stream.CENSUS]
    assert cards["To review"] == 3
    assert cards["To enter by hand"] == (0 if updates else 1)
    browser = staff_browser(google)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, _ = start_review(browser)
        assert response.status_code == 303
        run = ReviewRun.objects.get(pk=location(response)[1]["run"])
        items = {item for page in run.subjects for item in page["items"]}
        response, body = search(
            browser,
            ROUTE + "exports/",
            {"format": "csv", "timezone": "UTC", "stage": "to_enter_by_hand"},
        )
    assert (str(name.pk) in items) is not updates
    assert response.status_code == 200
    heading, *listed = csv.reader(io.StringIO(body.decode("utf-8-sig")))
    route = heading.index("How it reaches ParishSoft")
    assert [row[route] for row in listed] == ([] if updates else ["By hand"])
