"""What may be in ParishSoft twice is said (#4358), in PostgreSQL.

Two people who type the same row both choose Entered: the second one's notice
says that the row holds the mark already, and only when the locked row does. A
Family that changes its pledge while or after somebody types it is named too, on
the notice and on the pledge's row and files, until the pledge is marked again
(review pipeline spec, "Concurrency"; reports spec, "Pledges").
"""

from uuid import uuid4

import pytest

from parishkit.stewardship.accounts.policy import current_principal
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.pipeline import Action, Stage
from parishkit.stewardship.reports.census_worklist import (
    MEMBER_FIELD,
    CensusDecisions,
    notice_name,
)
from parishkit.stewardship.reports.pledge_review import (
    PledgeDecisions,
    read_items,
    version_of,
)
from parishkit.stewardship.reports.pledge_review_views import (
    CHANGED,
    CHANGED_ENTERED,
    changed_words,
)
from parishkit.stewardship.web.review_worklist import (
    TYPED_TWICE,
    StaleDecision,
    WorklistDecision,
    record,
)

from .task_logins import task_login
from .test_census_add_page_postgresql import worklist
from .test_census_additions_postgresql import add, campaign_of, member_form
from .test_census_pipeline_review_postgresql import decide as decide_census
from .test_census_pipeline_review_postgresql import prepared
from .test_census_refresh_sources_postgresql import answered
from .test_census_review_postgresql import fresh
from .test_ministry_reports_postgresql import actor, setup
from .test_ministry_review_postgresql import decide as decide_ministry
from .test_ministry_review_postgresql import requests
from .test_pledge_refresh_postgresql import refresh as refresh_pledges
from .test_pledge_refresh_postgresql import row as pledge_row
from .test_pledge_review_postgresql import Actor, admin, again, decide, pledged
from .test_published_refresh_postgresql import mark, new_member
from .test_refresh_checks_postgresql import prepared as before_a_refresh
from .test_refresh_checks_postgresql import refresh, view
from .test_refresh_checks_postgresql import started as started  # the fixture
from .test_reviewed_form_postgresql import again as sent_back

pytestmark = pytest.mark.django_db(transaction=True)

TWICE = "Look in ParishSoft: if it is there twice, remove one"


@pytest.mark.parametrize("confirmed", [False, True], ids=["marked", "confirmed"])
def test_a_ministry_request_marked_first_says_so(response_service, started, confirmed):
    """To the second mark alone, a refresh having confirmed the first or not; the
    row says who made it at both stages (#4358)."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    join, _ = requests()
    decide_ministry(harness, staff, "accept", join)
    decide_ministry(harness, staff, "entered_by_hand", join)
    if confirmed:
        refresh(harness, joins=(9,))
    row = view(harness, staff)[str(join.pk)]
    stage = Stage.CONFIRMED if confirmed else Stage.ENTERED_BY_HAND
    assert row["placement"].stage is stage and row["roster_entered"]

    def refused(action):
        """Why ``action``, from a page that shows To enter by hand, is stale."""
        with pytest.raises(StaleDecision) as raised:
            decide_ministry(
                harness, staff, action, join, note="", seen="to_enter_by_hand"
            )
        assert raised.value.name == f"request {join.pk}"
        return raised.value.because

    assert refused("entered_by_hand") is TYPED_TWICE
    assert refused("back_to_review") is None
    # Once the mark is undone, the row holds none.
    old = join.version
    decide_ministry(harness, staff, "back_to_review", join, note="Typo")
    join.version = old
    assert refused("entered_by_hand") is None


def test_several_ministry_requests_marked_first_are_counted(response_service):
    """Both, with nothing left to choose the button for; and the marked one before
    one that only changed, whichever comes first (#4358)."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    first, second = sorted(requests(), key=lambda request: request.pk)

    def refused():
        """What the refusal of a mark on both says."""
        with pytest.raises(StaleDecision) as raised:
            decide_ministry(harness, staff, "entered_by_hand", first, second)
        found = raised.value
        return found.name, found.because, found.count, found.left

    decide_ministry(harness, staff, "accept", first, second)
    decide_ministry(harness, staff, "entered_by_hand", first, second)
    assert refused() == (f"request {first.pk}", TYPED_TWICE, 2, False)
    # The first is changed only, to the page that still shows it accepted.
    old = first.version
    decide_ministry(harness, staff, "back_to_review", first, note="Typo")
    first.version = old
    assert refused() == (f"request {second.pk}", TYPED_TWICE, 1, False)


def pledge_notice(harness, action, drawn):
    """The notice of ``action`` on the pledges ``drawn`` (submission to version)."""
    decision = WorklistDecision(
        Action(action),
        {str(item): version for item, version in drawn.items()},
        "",
        uuid4(),
        bulk=len(drawn) > 1,
    )
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        service = PledgeDecisions(
            harness.service.store, harness.campaign.pk, namer=lambda item: "Smith"
        )
        return record(service, Actor(admin()), decision)


def versions(harness):
    """Every pledge as a page drawn now shows it."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        items = read_items(harness.campaign.pk)
    return {pk: version_of(item) for pk, item in items.items()}


@pytest.mark.parametrize("confirmed", [False, True], ids=["marked", "confirmed"])
def test_a_pledge_marked_first_says_so(response_service, confirmed):
    """Also when a refresh confirmed it, or the Family sent the same again."""
    harness, submission = pledged(response_service)
    decide(harness, admin(), "accept", [submission])
    drawn = versions(harness)
    decide(harness, admin(), "entered_by_hand", [submission])
    if confirmed:
        refresh_pledges(harness, "1000.00", "234.50")
    twice = f"Not recorded: already marked Entered. {TWICE} (Smith)."
    assert pledge_notice(harness, "entered_by_hand", drawn) == twice
    assert pledge_notice(harness, "back_to_review", drawn) == (
        "Smith: not recorded, changed by someone else."
    )
    again(harness)
    assert pledge_notice(harness, "entered_by_hand", drawn) == twice


def test_a_pledge_answered_again_names_the_family(response_service):
    """Not somebody else; with what to correct only when it was being entered and
    the answer is another one."""
    harness, submission = pledged(response_service)
    decide(harness, admin(), "accept", [submission])
    drawn = versions(harness)
    again(harness)
    only = "Smith: not recorded, the Family has answered again."
    assert pledge_notice(harness, "entered_by_hand", drawn) == only
    again(harness, annual_pledge="99")
    wrong = (
        "Not recorded: the Family has answered again. If you typed the earlier "
        "amount, correct it in ParishSoft (Smith)."
    )
    assert pledge_notice(harness, "entered_by_hand", drawn) == wrong
    assert pledge_notice(harness, "back_to_review", drawn) == only


def test_a_changed_pledge_somebody_decided_still_names_the_earlier_amount(
    response_service,
):
    """A colleague decided the new answer first: the pledge to enter is not the one
    the page showed, unless an Edit made it so again."""
    harness, submission = pledged(response_service)
    decide(harness, admin(), "accept", [submission])
    drawn = versions(harness)
    changed = again(harness, annual_pledge="99")
    wrong = "correct it in ParishSoft (Smith)."
    only = "Smith: not recorded, the Family has answered again."
    decide(harness, admin(), "accept", [changed])
    assert pledge_notice(harness, "entered_by_hand", drawn).endswith(wrong)
    decide(harness, admin(), "back_to_review", [changed])
    assert pledge_notice(harness, "entered_by_hand", drawn).endswith(wrong)
    decide(harness, admin(), "ignore", [changed])
    assert pledge_notice(harness, "entered_by_hand", drawn).endswith(wrong)
    decide(harness, admin(), "back_to_review", [changed])
    decide(
        harness,
        admin(),
        "edit",
        [changed],
        value_amount="1,234.50",
        value_frequency="monthly",
    )
    assert pledge_notice(harness, "entered_by_hand", drawn) == only


def test_an_edited_pledge_sent_back_is_not_a_changed_one(response_service):
    """The Family sends the reviewer's amount back, and then the mark is undone or
    the old page marks it again: the Family changed nothing."""
    harness, submission = pledged(response_service)
    value = {"value_amount": "1,300", "value_frequency": "quarterly"}
    decide(harness, admin(), "edit", [submission], **value)
    drawn = versions(harness)
    decide(harness, admin(), "entered_by_hand", [submission])
    _, response = sent_back(harness)
    decide(harness, admin(), "back_to_review", [response], note="Not typed yet")
    found = pledge_row(harness, response)
    assert found["placement"].stage is Stage.TO_ENTER_BY_HAND
    assert changed_words(found) == ""
    assert pledge_notice(harness, "entered_by_hand", drawn) == (
        "Smith: not recorded, the Family has answered again."
    )
    # A real change after it still counts.
    changed = again(harness, annual_pledge="99")
    assert changed_words(pledge_row(harness, changed)) == CHANGED_ENTERED


def test_a_changed_pledge_says_that_the_old_one_may_be_entered(response_service):
    """From the change through its Conflict and its Accept until the next mark,
    also when the mark was undone, or was on an answer before the last."""
    harness, submission = pledged(response_service)

    def words(response):
        """What the pledge's row and files say of the change."""
        found = pledge_row(harness, response)
        return found["placement"].stage, changed_words(found)

    decide(harness, admin(), "accept", [submission])
    first = again(harness, annual_pledge="99")
    # Never marked: only the decision is gone.
    assert words(first) == (Stage.TO_REVIEW, CHANGED)
    decide(harness, admin(), "accept", [first])
    assert words(first) == (Stage.TO_ENTER_BY_HAND, "")
    decide(harness, admin(), "entered_by_hand", [first])
    decide(harness, admin(), "back_to_review", [first], note="Not typed yet")
    # The same answer as the mark's: nothing changed.
    assert words(first) == (Stage.TO_ENTER_BY_HAND, "")
    second = again(harness, annual_pledge="150")
    assert words(second) == (Stage.TO_REVIEW, CHANGED_ENTERED)
    refresh_pledges(harness, "900.00")
    assert words(second) == (Stage.CONFLICT, CHANGED_ENTERED)
    decide(harness, admin(), "accept", [second])
    assert words(second) == (Stage.TO_ENTER_BY_HAND, CHANGED_ENTERED)
    # Another answer since: the last mark is two answers old.
    third = again(harness, annual_pledge="175")
    assert words(third) == (Stage.TO_REVIEW, CHANGED_ENTERED)
    decide(harness, admin(), "accept", [third])
    decide(harness, admin(), "entered_by_hand", [third])
    assert words(third) == (Stage.ENTERED_BY_HAND, "")


def test_a_census_change_marked_first_says_so(response_service):
    """A Family's change and one the parish added, alone and among several; not a
    decision that no mark met."""
    harness, _, staff, rows = prepared(response_service)
    campaign = campaign_of(rows)
    decide_census(harness, staff, [rows["prefix"], rows["home_address"]], "accept")
    prefix, home = fresh(rows["prefix"]), fresh(rows["home_address"])
    added, _ = add(harness, staff, campaign, member_form(rows, "nickname", "Bo"))
    drawn = {str(prefix.pk): prefix.version}
    addition = {f"add-{added.pk}": 1}
    worklist(harness, staff, campaign, "entered_by_hand", drawn | addition)
    for items in (drawn, addition, drawn | {str(home.pk): home.version}):
        with pytest.raises(StaleDecision) as stale:
            worklist(harness, staff, campaign, "entered_by_hand", items)
        assert stale.value.because is TYPED_TWICE
        assert stale.value.name
        assert (stale.value.count, stale.value.left) == (1, len(items) > 1)
    assert fresh(home).execution == "pending"
    # Both kinds are counted together, and before a change that only changed.
    every = drawn | addition | {str(home.pk): home.version}
    with pytest.raises(StaleDecision) as stale:
        worklist(harness, staff, campaign, "entered_by_hand", every)
    assert (stale.value.count, stale.value.left) == (2, True)
    decide_census(harness, staff, [fresh(home)], "back_to_review")
    with pytest.raises(StaleDecision) as stale:
        worklist(harness, staff, campaign, "entered_by_hand", every)
    assert stale.value.because is TYPED_TWICE
    assert (stale.value.count, stale.value.left) == (2, False)
    with pytest.raises(StaleDecision) as stale:
        worklist(harness, staff, campaign, "back_to_review", drawn, note="Typo")
    assert stale.value.because is None
    # Undone since: the row holds no mark.
    decide_census(harness, staff, [fresh(prefix)], "back_to_review", note="Typo")
    with pytest.raises(StaleDecision) as stale:
        worklist(harness, staff, campaign, "entered_by_hand", drawn)
    assert stale.value.because is None


def test_a_member_duid_corrected_first_is_no_second_entry(response_service):
    """Two people correct one New Member's Member DUID: the later typed no second
    person, but one who still saw the row at To enter by hand may have."""
    harness, staff, rows = answered(response_service, new_member)
    change = rows["new_member"]
    before = fresh(change).version
    marked = mark(harness, staff, change, "8").version
    mark(harness, staff, fresh(change), "9")

    def notice(version):
        """The notice of a mark with a Member DUID, on the row at ``version``."""
        decision = WorklistDecision(
            Action.ENTERED_BY_HAND,
            {str(change.pk): version},
            "",
            uuid4(),
            fields={MEMBER_FIELD: ["10"]},
        )
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            principal = current_principal(harness.service.store, staff)
            service = CensusDecisions(harness.service.store, campaign_of(rows))
            return record(service, principal, decision)

    name = notice_name(fresh(change))
    assert notice(marked) == f"{name}: not recorded, changed by someone else."
    # ``mark`` accepts the change first, so that page's version is one on.
    assert marked == before + 2
    assert notice(before + 1) == (
        f"Not recorded: already marked Entered. {TWICE} ({name})."
    )


def test_a_mark_is_said_also_beside_a_change_at_another_stage(response_service):
    """A row that a refresh moved at the same version hides neither the marks of the
    rows sent with it nor that no other row is left (#4406)."""
    harness, staff, rows = before_a_refresh(response_service)
    campaign = campaign_of(rows)
    decide_census(harness, staff, [rows["prefix"]], "accept")
    decide_census(harness, staff, [fresh(rows["prefix"])], "entered_by_hand")
    refresh(harness, member={"salutation": "Rev."})
    decide_census(harness, staff, [rows["first_name"]], "accept")
    added, _ = add(harness, staff, campaign, member_form(rows, "nickname", "Bo"))
    prefix, name = fresh(rows["prefix"]), fresh(rows["first_name"])
    moved = {str(prefix.pk): prefix.version}
    others = {str(name.pk): name.version, f"add-{added.pk}": 1}
    seen = dict.fromkeys(others, "to_enter_by_hand")
    seen |= dict.fromkeys(moved, "entered_incorrectly")

    def notice(items):
        """Its reason, how many are marked and whether a row is left."""
        with pytest.raises(StaleDecision) as stale:
            worklist(harness, staff, campaign, "entered_by_hand", items, seen=seen)
        return stale.value.because, stale.value.count, stale.value.left

    refresh(harness, member={"salutation": "Dr."})
    assert fresh(prefix).version == prefix.version
    assert notice(moved | others) == (None, 1, True)
    worklist(harness, staff, campaign, "entered_by_hand", others, seen=seen)
    assert notice(moved | others) == (TYPED_TWICE, 2, False)
    assert notice(moved) == (None, 1, False)
