"""A response is kept when the database refuses only its Ministry part (#3307).

Background-processing spec, "A response kept without its Ministry changes". Real
HTTP submits under the restricted web login, with the product's own rule made to ask
for a request that no answer has, which the request guard refuses after some of the
work is done; and refusals by anything else, which lose the whole response as before.
"""

import logging

import pytest
from django.db import DatabaseError, connection

from parishkit.stewardship.audit.log_details import explain
from parishkit.stewardship.audit.models import CriticalEventAcknowledgement
from parishkit.stewardship.jobs.operational_models import OperationalIncident
from parishkit.stewardship.responses import submit_failures
from parishkit.stewardship.responses.models import ProposedChange, Submission
from parishkit.stewardship.workflows.models import MinistryRequest

from .response_builders import answers_for, post
from .role_grants import web_login
from .test_ministry_submit_postgresql import (
    MEMBER,
    Home,
    drawn,
    joins,
    removed,
    unable,
)
from .test_ministry_submit_replay_postgresql import ministry_part_refused
from .test_submit_failure_postgresql import (
    banner,
    collect,
    current,
    entries,
    lines,
)

pytestmark = pytest.mark.django_db(transaction=True)

BOTH = pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])


def submit(home, *changes):
    """Sign in, change the answers and press Submit; the reply and its status."""
    form = home.open()
    answers = answers_for(form)
    for change in changes:
        change(answers)
    client = home.harness.client
    client.raise_request_exception = False
    with web_login():
        reply = post(
            client, "/family/submit", {"baseline": form["baseline"], "answers": answers}
        )
    return reply.status_code, reply.json() if reply.status_code == 200 else None


def phoned(answers):
    """Another mobile phone for Member 3."""
    answers["members"][MEMBER]["mobile_phone"] = "202-555-0155"


@BOTH
def test_the_rest_is_kept_and_administrators_are_told(
    response_service, caplog, monkeypatch, live
):
    """The other answers are stored, and no request is made or ended. One entry and
    one incident name the Family, until an Administrator acknowledges it: a later
    submit says nothing of what was lost."""
    home = Home(response_service, live=live)
    key = home.add(9)
    home.submit(joins(MEMBER, 9))
    before = list(MinistryRequest.objects.order_by("pk").values())
    with caplog.at_level(logging.INFO), ministry_part_refused():
        status, reply = submit(home, phoned, joins(MEMBER, 11), joins(key, 12))
    assert (status, reply["accepted"], reply["unsaved"]) == (200, True, "ministry")
    assert reply["told"] is True
    response = Submission.objects.latest("family_version")
    assert response.answers["ministries"]["members"][MEMBER]["join"] == [11]
    assert ProposedChange.objects.filter(
        submission=response, field="mobile_phone"
    ).exists()
    assert list(MinistryRequest.objects.order_by("pk").values()) == before
    mode = "production" if live else "testing"
    facts = {
        "route": "family:submit:ministry",
        "sqlstate": "23514",
        "mode": mode,
        "family_duid": 1,
    }
    (line,) = lines(caplog)
    assert line["extra"]["submit"] == facts
    (entry,) = entries()
    assert {key: entry.context[key] for key in facts} == facts
    assert "saved, except their Ministry changes" in explain(
        entry.schema, entry.context
    )
    problem = current()
    assert (problem.count, problem.family_duid, problem.kept) == (1, 1, True)
    collect(monkeypatch)
    # The next form shows what stands, so the Family can ask again, or not.
    form = home.open()
    assert drawn(form, MEMBER) == [9] and drawn(form, key) == [9]
    home.send(form, joins(MEMBER, 11), joins(key, 9, 12))
    assert home.states(MEMBER) == [(9, "cancelled"), (11, "new")]
    assert home.states(key) == [(9, "new"), (12, "new")]
    collect(monkeypatch)
    incident = OperationalIncident.objects.get(kind="family_submit_failed")
    assert incident.resolved_at is None and current().count == 1
    CriticalEventAcknowledgement.objects.create(log_id=entry.pk)
    collect(monkeypatch)
    incident.refresh_from_db()
    assert incident.resolved_at is not None and current().count == 0


def test_the_reply_says_when_nobody_could_be_told(
    response_service, monkeypatch, caplog
):
    """The response is kept all the same, but the Family must not read that the
    parish knows. Once an entry stands, a later reply says so again."""
    home = Home(response_service, live=False)

    def broken(*_, **__):
        """The log takes no entry."""
        raise DatabaseError

    with monkeypatch.context() as patch, caplog.at_level(logging.INFO):
        patch.setattr(submit_failures, "operational", broken)
        with ministry_part_refused():
            status, reply = submit(home, phoned, joins(MEMBER, 9))
    assert (status, reply["unsaved"], reply["told"]) == (200, "ministry", False)
    assert Submission.objects.count() == 1 and not entries()
    assert [line["level"] for line in lines(caplog)] == ["ERROR", "WARNING"]
    with ministry_part_refused():
        for _ in range(2):
            assert submit(home, joins(MEMBER, 9))[1]["told"] is True
    assert len(entries()) == 1


def test_the_two_failures_are_two_entries(response_service):
    """A response kept without its Ministry changes never hides that a later one was
    lost whole, and however often either repeats there is one entry of each."""
    home = Home(response_service, live=False)
    with ministry_part_refused():
        for _ in range(2):
            assert submit(home, joins(MEMBER, 9))[0] == 200
    assert len(entries()) == 1
    assert (current().kept, current().also_kept) == (True, False)
    stored = Submission.objects.count()
    with refusing("stewardship_submission", "23514"):
        for _ in range(2):
            assert submit(home)[0] == 500
    assert Submission.objects.count() == stored
    assert [entry.context["route"] for entry in entries()] == [
        "family:submit:ministry",
        "family:submit",
    ]
    assert (current().kept, current().also_kept) == (False, True)
    assert banner()[0] == {"family_submit_failed": 2}


def test_a_removed_new_member_and_the_checkbox(response_service):
    """Nothing is lost for good: the person goes, their request stays for Staff; and
    "Cannot participate" left checked asks what never got its request."""
    home = Home(response_service)
    key = home.add(9)
    with ministry_part_refused():
        assert submit(home, removed(key), unable)[1]["unsaved"] == "ministry"
    assert home.person(key).execution == "cancelled"
    assert home.states(key) == [(9, "new")] and home.states(MEMBER) == []
    home.decide_request(home.request(key, 9), "ignore")
    home.submit(unable)
    assert home.states(MEMBER) == [(4, "new")]


class refusing:
    """The database refuses every row of ``table`` with ``sqlstate``, from a trigger
    function that is not the request guard."""

    def __init__(self, table, sqlstate):
        self.table, self.sqlstate = table, sqlstate

    def __enter__(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "CREATE FUNCTION test_refuse() RETURNS trigger LANGUAGE plpgsql AS $$ "
                "BEGIN RAISE EXCEPTION 'stewardship_ministry_request_guard_v1()' "
                f"USING ERRCODE='{self.sqlstate}'; END $$"
            )
            cursor.execute(
                f"CREATE TRIGGER aa_test_refuse BEFORE INSERT ON {self.table} "
                "FOR EACH ROW EXECUTE FUNCTION test_refuse()"
            )

    def __exit__(self, *_):
        with connection.cursor() as cursor:
            cursor.execute("DROP FUNCTION test_refuse() CASCADE")


@pytest.mark.parametrize(
    "sqlstate",
    ["23514", "23505", "40P01", "40001", "55P03", "57014"],
    ids=["check", "unique", "deadlock", "serialization", "lock", "timeout"],
)
def test_any_other_error_loses_the_response_as_before(response_service, sqlstate):
    """In the Ministry part too, also one whose text names the guard. The entry says
    that the whole response was lost."""
    home = Home(response_service, live=False)
    home.submit()
    with refusing("stewardship_ministry_request", sqlstate):
        status, _ = submit(home, phoned, joins(MEMBER, 9))
    assert status in (500, 503)
    assert Submission.objects.count() == 1 and not MinistryRequest.objects.exists()
    (entry,) = entries()
    assert (entry.context["route"], entry.context["sqlstate"]) == (
        "family:submit",
        sqlstate,
    )


def test_a_python_fault_in_the_ministry_part_loses_it_too(
    response_service, monkeypatch
):
    """Only the guard's refusal is foreseen."""
    from parishkit.stewardship.responses import ministry_requests

    def broken(*_, **__):
        """A fault of the rule's own."""
        raise RuntimeError

    home = Home(response_service, live=False)
    monkeypatch.setattr(ministry_requests, "judge", broken)
    assert submit(home, joins(MEMBER, 9))[0] == 500
    assert not Submission.objects.exists()
