"""One Family's Members in household order, end to end (#3259).

The Family's oldest ParishSoft record is a child's. The form, its name
placeholders, the Family's email, the hub, the review reads and the Timeline
all list the heads of household first, while the form's projection, the
stored answers and the pages' identities stay as they were.
"""

from datetime import date

import pytest
from django.db import transaction

from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.family_mail_inputs import load_family_mail_source
from parishkit.stewardship.reports.census_changes import census_rows
from parishkit.stewardship.reports.information_contacts import family_contacts
from parishkit.stewardship.reports.limitations import (
    LimitationsQuery,
    limitations_report,
)
from parishkit.stewardship.reports.review_streams import _census, _limitations
from parishkit.stewardship.reports.review_wizard import sequence
from parishkit.stewardship.responses.models import FamilyFormBaseline, Submission

from ..census_factory import member
from .response_builders import (
    activate_response_service,
    answers_for,
    configure,
    load_form,
    ministry_source,
    post,
)
from .role_grants import web_login
from .source_builders import prepare, promote
from .task_logins import task_login
from .test_hub_census_postgresql import hub
from .test_limitations_report_postgresql import STAFF
from .test_member_requests_postgresql import revisit, send
from .test_timeline_reviews_postgresql import read as read_timeline

pytestmark = pytest.mark.django_db(transaction=True)

PEOPLE = {
    3: ("Cy", "Child", date(2015, 1, 2)),
    4: ("Wanda", "Wife", date(1980, 1, 2)),
    5: ("Hal", "Husband", date(1981, 1, 2)),
    6: ("Dot", "Daughter", date(2011, 1, 2)),
    7: ("Ann", "Adult", date(1950, 1, 2)),
}
ORDER = ["5", "4", "7", "6", "3"]
# Two Members the Family adds, the later one first: their local ids begin
# with the time they were added.
LATER = "019c0000-0000-7000-8000-000000000000"
EARLIER = "019b0000-0000-7000-8000-000000000000"


def household(**types):
    """The parish data with Family 1's five Members, some types replaced."""
    data = ministry_source()
    base = data.members[3]
    for duid, (first, kind, born) in PEOPLE.items():
        data.members[duid] = base | {
            "memberDUID": duid,
            "firstName": first,
            "memberType": types.get(first, kind),
            "birthdate": born,
            "emailAddress": f"{first.lower()}@example.org",
        }
    return data


def load(harness, data):
    """Make ``data`` the current ParishSoft data, as a refresh does."""
    snapshot, claim = prepare(data)
    with task_login(ServiceRole.WORKER, exact=True):
        harness.snapshot = promote(snapshot, claim, harness.campaign, harness.rings)


def first_names(form):
    """Each listed Member's id and first name, in page order."""
    return [
        (
            row["id"],
            next(f["value"] for f in row["fields"] if f["name"] == "first_name"),
        )
        for row in form["members"]
    ]


@pytest.fixture
def family(response_service):
    """The live harness whose Family 1 has the five Members."""
    snapshot, claim = prepare(household())
    promote(snapshot, claim, response_service.campaign, response_service.rings)
    configure(response_service)
    return activate_response_service(response_service)


def test_every_list_of_a_familys_members_starts_with_its_heads(family):
    """The form, the email, the hub, Census changes, Limitations, the wizard
    and the Timeline give one order; added Members come last, as added."""
    with web_login():
        form = load_form(family)
        assert [key for key, _name in first_names(form)] == ORDER
        answers = answers_for(form)
        for key, entry in answers["members"].items():
            entry["nickname"] = f"Nick {key}"
        # Moved out and died: they keep their places.
        answers["members"]["4"] = {"moved_household": True, "confirmed": True}
        answers["members"]["5"] = {
            "deceased_status": True,
            "death_date": "2026-01-01",
            "confirmed": True,
        }
        for key in ("4", "5"):
            del answers["ministries"]["members"][key]
        for key, name in ((LATER, "Late"), (EARLIER, "Early")):
            answers["proposed_members"][key] = member(first_name=name)
            answers["ministries"]["proposed_members"][key] = {"join": []}
        answers["service"] = {
            group: {key: {"cannot_serve": True, "talents": {}} for key in entries}
            for group, entries in answers["ministries"].items()
        }
        answers["ministries"]["members"]["3"]["leave"] = [4]
        send(family, form, answers)
        assert [key for key, _ in first_names(revisit(family))] == ORDER
    submission = Submission.objects.get()
    everyone = [*ORDER, EARLIER, LATER]
    # Their cards' Ministries and Limitations leave out who moved or died.
    present = [key for key in everyone if key not in {"4", "5"}]

    with work_transaction():
        names = load_family_mail_source(
            FamilyCampaign.objects.get(pk=submission.family_id)
        ).names
    assert names["head_salutation"] == "Hal and Wanda Example"
    assert names["all_family_member_names"] == "Hal, Wanda, Ann, Dot and Cy Example"

    with task_login(ServiceRole.WEB, exact=True, reconnect=True), transaction.atomic():
        contacts = family_contacts(STAFF, submission.reviewed_source_id, 1)
    labels = [str(owner["label"]) for owner in contacts["owners"]]
    assert labels == ["Family record", "Hal Example", "Wanda Example"]

    census, _statements = hub(family, submission.family_id)
    assert [item.entity[1] for item in census.members] == everyone
    assert [item.key for item in census.members][:5] == [
        "member-3",
        "member-2",
        "member-5",
        "member-4",
        "member-1",
    ]
    (_reviews, asked), _statements = read_timeline(
        family.campaign.pk, submission.family_id
    )
    words = [detail.rsplit(", ", 1)[-1].split(";")[0] for _at, _what, detail in asked]
    seen = list(dict.fromkeys(words))
    assert seen == ["Hal", "Wanda", "Ann", "Dot", "Cy", "Early", "Late"]

    with task_login(ServiceRole.WEB, exact=True, reconnect=True), transaction.atomic():
        rows = census_rows(family.campaign.pk)
        limits = limitations_report(family.campaign.pk, LimitationsQuery(), STAFF)
        runs = [
            sequence(read(family.campaign.pk, {}, STAFF), grouped=True, sort="name")
            for read in (_census, _limitations)
        ]
    assert list(dict.fromkeys(row["entity_key"] for row in rows)) == everyone
    assert not any("member_type" in row or "member_birthdate" in row for row in rows)
    assert [row["member_key"] for row in limits["members"]] == present
    assert [[page.key for page in run] for run in runs] == [everyone, present]


def test_a_type_that_changes_under_an_open_form_moves_no_answer(family):
    """A refresh that makes the child an adult reorders the refreshed form;
    every field and answer is still its own Member's, and it submits."""
    with web_login():
        form = load_form(family)
    digest = FamilyFormBaseline.objects.get(pk=form["baseline"]).projection_digest
    load(family, household(Cy="Young Adult", Hal="Adult"))
    with web_login():
        answers = answers_for(form)
        for key, entry in answers["members"].items():
            entry["nickname"] = f"Nick {key}"
        sent = {"baseline": form["baseline"], "answers": answers}
        result = post(family.client, "/family/submit", sent).json()
        assert result["error"] == "review_required"
        fresh = result["form"]
        assert [key for key, _ in first_names(fresh)] == ["4", "3", "5", "7", "6"]
        assert dict(first_names(fresh)) == dict(first_names(form))
        again = FamilyFormBaseline.objects.get(pk=fresh["baseline"])
        assert again.projection_digest != digest
        send(family, fresh, answers)
    stored = Submission.objects.get().answers["members"]
    assert {key: entry["nickname"] for key, entry in stored.items()} == {
        str(duid): f"Nick {duid}" for duid in PEOPLE
    }
