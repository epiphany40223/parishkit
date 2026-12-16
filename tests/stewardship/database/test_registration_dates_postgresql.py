"""The Family's Registration date, from the refresh to the form and hub (#3306).

The refresh runs its real HTTP owner with only the provider's answers
replaced; the form and hub are read as the restricted web login.
"""

import time

import pytest
from django.urls import reverse

from parishkit.parishsoft_source import CoherentParishSoftClient
from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.responses.models import ProposedChange, Submission
from parishkit.stewardship.source.snapshots import promote_snapshot
from parishkit.stewardship.source.version_models import SnapshotFamily

from . import source_builders
from .auth_builders import signed_in
from .response_builders import answers_for, load_form, post, response_source
from .role_grants import web_login
from .source_builders import SUMMARY, fake_provider, pages, permit
from .task_logins import task_login
from .test_member_requests_postgresql import revisit, send
from .test_report_workspace_postgresql import read as get
from .test_source_attempts_postgresql import setup
from .test_source_refreshing_postgresql import (
    listed_full,
    next_full,
    run,
    seed_full,
    source_singletons,  # noqa: F401 (the autouse fixture)
)

pytestmark = pytest.mark.django_db(transaction=True)

# One provider answer for the configured tenant's one Family.
ROW = SUMMARY[0] | {
    "family_DUID": 1,
    "lastName": "PRIVATE",
    "totalContributions": 98765,
}
OTHER = SUMMARY[0] | {"recordCount": 2}


def stored(snapshot):
    """Family 1's membership of ``snapshot``, with its stored record."""
    return SnapshotFamily.objects.select_related("payload").get(
        snapshot=snapshot, source_key="1"
    )


@pytest.mark.parametrize(
    "summary,day,warned",
    [
        # Unchanged, and the Family absent from the answer: the same version.
        ([ROW], "2001-05-06", False),
        (SUMMARY, "2001-05-06", False),
        # A failed, garbled or undated read: the same version, and a WARNING.
        (b"401\n", "2001-05-06", True),
        (b"200\n{}", "2001-05-06", True),
        (b"200\nPRIVATE", "2001-05-06", True),
        ([ROW | {"membership_Date": None}], "2001-05-06", True),
        ([ROW | {"recordCount": 9}] * 2, "2001-05-06", True),
        # A change, and a date taken away while others keep theirs.
        ([ROW | {"membership_Date": "2002-01-01T00:00:00"}], "2002-01-01", False),
        ([ROW | {"recordCount": 2, "membership_Date": None}, OTHER], None, False),
    ],
)
def test_a_refresh_takes_or_keeps_the_date(
    tmp_path, monkeypatch, caplog, summary, day, warned
):
    """The refresh is ready and promotes whatever the summary answers, a date
    that did not change makes no new version of the record, and nothing else
    of the answer is stored or logged."""
    credential, execution, lease, *_ = setup(tmp_path)
    load = listed_full(tmp_path)

    def dated(as_of):
        """A full load that already held the Family's date."""
        loaded = load(as_of)
        loaded.corpus["family"]["1"]["registrationDate"] = "2001-05-06"
        return loaded

    first = seed_full(credential, execution, lease, load=dated)
    execution, lease = next_full()
    remaining, _ = fake_provider(monkeypatch, pages(), summary=summary)
    with (
        caplog.at_level("DEBUG", logger="parishkit"),
        task_login(ServiceRole.WORKER, exact=True, reconnect=True),
    ):
        result = run(credential, execution, lease)
    assert result.state == "ready" and not remaining
    with execution.effect():
        promote_snapshot(result.pk, lease, admit=permit, reconcile=permit)
    before, after = stored(first), stored(result)
    assert after.payload.payload.get("registrationDate") == day
    assert (after.payload_id == before.payload_id) == (day == "2001-05-06")
    assert "PRIVATE" not in after.payload.canonical
    assert "98765" not in after.payload.canonical
    kinds = [
        getattr(record, "extra", {}).get("failure_kind") for record in caplog.records
    ]
    assert kinds.count("registration_dates_unread") == warned
    assert "PRIVATE" not in caplog.text and "98765" not in caplog.text


def test_a_load_out_of_time_at_the_dates_goes_on_and_records_its_limit(
    tmp_path, monkeypatch
):
    """The load's own time bound, met as the summary starts, costs only the
    dates, and leaves the same timeout entry as in any other read."""
    credential, execution, lease, *_ = setup(tmp_path)
    real = CoherentParishSoftClient.post_uncached

    def late(client, path, *args, **options):
        """The load has run 903 of its 900 seconds when the summary starts."""
        if path.endswith("/contribution/summary/list"):
            client.deadline = time.monotonic() - 3
        return real(client, path, *args, **options)

    monkeypatch.setattr(CoherentParishSoftClient, "post_uncached", late)
    remaining, _ = fake_provider(monkeypatch, pages(), summary=[ROW])
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        result = run(credential, execution, lease)
    assert result.state == "ready" and not remaining
    assert "registrationDate" not in stored(result).payload.payload
    entry = OperationalLog.objects.get(event="task_timed_out")
    assert entry.level == "WARNING"
    assert entry.context["what"] == "source_load_budget"
    assert entry.context["task_id"] == str(execution.claim.run_id)
    assert (entry.context["limit_seconds"], entry.context["elapsed_seconds"]) == (
        900,
        903,
    )


def refresh(harness, monkeypatch, day):
    """Promote the sample Family with the Registration date ``day``, or none."""
    real = source_builders.normalize_core

    def dated(*args, **options):
        """The normalized corpus with the date the refresh adds last."""
        corpus = real(*args, **options)
        if day:
            corpus["family"]["1"]["registrationDate"] = day
        return corpus

    with monkeypatch.context() as patch:
        patch.setattr(source_builders, "normalize_core", dated)
        snapshot, claim = source_builders.prepare(response_source())
    with task_login(ServiceRole.WORKER, exact=True):
        source_builders.promote(snapshot, claim, harness.campaign, harness.rings)


def test_an_open_form_meets_a_date_and_keeps_its_edits(
    live_response_service, monkeypatch
):
    """A form drawn from data without dates, as before the upgrade, submits as
    it is. Once a refresh brings the date, an open one is given the fresh
    form, which takes the same edits; the date is never part of an answer."""
    harness = live_response_service
    with web_login():
        form = load_form(harness)
        assert form["family"]["registration_date"] is None
        send(harness, form, answers_for(form))
        form = revisit(harness)
    answers = answers_for(form)
    answers["members"]["3"]["first_name"] = "Edited before"
    refresh(harness, monkeypatch, "2001-05-06")
    with web_login():
        stale = post(
            harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers},
        )
        assert stale.status_code == 409
        assert stale.json()["error"] == "review_required"
        renewed = stale.json()["form"]
        assert renewed["family"]["registration_date"] == "2001-05-06"
        answers = answers_for(renewed)
        answers["members"]["3"]["first_name"] = "Edited before"
        send(harness, renewed, answers)
        assert revisit(harness)["family"]["registration_date"] == "2001-05-06"
    assert [row.field for row in ProposedChange.objects.all()] == ["first_name"]
    assert all(
        "registration_date" not in row.answers["family"]
        for row in Submission.objects.all()
    )


def test_the_hub_shows_the_date_only_when_there_is_one(
    live_response_service, auth_service, google, monkeypatch
):
    """Beside the DUID and envelope number, in the parish's date format."""
    harness = live_response_service
    family = FamilyCampaign.objects.get(family_duid=1)
    admin, login = signed_in()
    assert login.status_code == 302
    for day, shown in ((None, False), ("2001-05-06", True)):
        refresh(harness, monkeypatch, day)
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            response, body = get(admin, reverse("admin:timeline", args=[family.pk]))
        assert response.status_code == 200
        assert (b" \xc2\xb7 Registration date May 6, 2001 " in body) == shown
        assert (b"Registration date" in body) == shown
