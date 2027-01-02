"""The download's job (#2219): the real client and loader, with ``Service`` in
ParishSoft's place, below ``requests``. Nothing here reaches ParishSoft.

What matters most: no answer that isn't the parish's whole data is ever
published, and nothing that ParishSoft said is ever told.
"""

import datetime as dt
import io
import json
import logging
import re
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
import urllib3
from django.db import OperationalError

from parishkit import parishsoft as client
from parishkit import retry
from parishkit.sync import worker
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.jobs import datasets, missing, protocol, queue
from parishkit.sync.jobs.context import StepFailed
from parishkit.sync.jobs.errors import Stopped
from parishkit.sync.jobs.graph import JobKey
from parishkit.sync.jobs.models import Run, State
from parishkit.sync.jobs.wanted import Wanted
from parishkit.sync.modules import bounded, names
from parishkit.sync.modules.lookups import Failed, TimedOut
from parishkit.sync.modules.models import EntityName, ModuleState
from parishkit.sync.modules.references import Use
from parishkit.sync.parishsoft import data, download, words
from parishkit.sync.secrets import slots

from .fake_module import parish
from .planned_jobs import NOW
from .revisions import plant_revision
from .test_bounded_session import LIMIT, at_once, peer, slow_at_first  # noqa: F401

KEY = "made-up-key-of-nobody"
OURS, OTHER = parish.OURS, 6
# What only ParishSoft said: never in an event, a log or a reason.
PRIVATE = "Jane Doe's hospital visits"
ORGANIZATIONS = "organizations/search"
NOT_WHOLE, UNCLEAR, BUSY = (
    download.in_a_job(each) for each in (words.NOT_WHOLE, words.UNCLEAR, words.BUSY)
)
PAGED = {"PageNumber", "startRowIndex", "Offset"}  # each list's name for it

pytestmark = pytest.mark.django_db


def organization(number=OURS):
    """One that the key opens."""
    return {"organizationID": number, "organizationReportName": PRIVATE}


class Service:
    """Answers in ParishSoft's place, each list in its own shape. ``rows`` is what
    the lists hold, and ``instead`` what an address answers in place of that: for
    each time it is asked, a status, a text and headers, an exception, or None for
    the list after all, and the last of them for ever. ``size`` is
    how many rows a page has."""

    def __init__(self):
        self.rows = {ORGANIZATIONS: [organization()], **parish.answers()}
        for endpoint, field in download.OWNERS.items():
            for row in self.rows.get(endpoint, ()):
                row[field] = OURS
        for rows in self.rows.values():
            for row in rows:
                row["note"] = PRIVATE
        self.instead = {}
        self.asked = []
        self.requests = []
        self.size = 2
        self.meanwhile = lambda endpoint: None

    def send(self, adapter, request, **options):
        """One request, in place of ``HTTPAdapter.send``."""
        parts = urlsplit(request.url)
        address = f"{parts.scheme}://{parts.netloc}{parts.path}"
        endpoint = address.removeprefix(f"{download.API}/")
        self.asked.append(endpoint)
        self.requests.append(request)
        self.meanwhile(endpoint)
        sent = json.loads(request.body) if request.body else {}
        sent |= {name: each[0] for name, each in parse_qs(parts.query).items()}
        answers = self.instead.get(endpoint)
        answer = None
        if answers:
            answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if answer is None:
            page = next((int(sent[each]) for each in PAGED if each in sent), None)
            answer = (200, self.page(endpoint, page), {})
        if isinstance(answer, BaseException):
            raise answer
        status, content, headers = answer
        text = content if isinstance(content, str) else json.dumps(content)
        response = requests.Response()
        response.status_code = status
        response.url, response.request = request.url, request
        response.headers.update(headers)
        response.raw = urllib3.HTTPResponse(
            io.BytesIO(text.encode()), status=status, version=11, preload_content=False
        )
        return response

    def page(self, endpoint, number):
        """One page of a list, or the whole of one that has none."""
        rows = self.rows[endpoint]
        if number is None:
            return rows
        part = rows[(number - 1) * self.size : number * self.size]
        if field := client.ROW_TOTAL_FIELDS.get(endpoint):
            return [{**row, field: len(rows)} for row in part]
        if endpoint == download.CONTACTS:
            return part
        pages = -(-len(rows) // self.size)
        paging = {"totalRecords": len(rows), "pageNumber": number, "totalPages": pages}
        return {"data": part, "pagingInfo": paging}


@pytest.fixture
def slept(monkeypatch):
    """Every wait, which passes at once and moves the clock."""
    waits, clock = [], time.monotonic

    def sleep(seconds):
        """Note it."""
        waits.append(round(seconds, 1))

    monkeypatch.setattr(client, "_pause", sleep)
    monkeypatch.setitem(retry.retry_call.__kwdefaults__, "sleep", sleep)
    now = SimpleNamespace(
        sleep=sleep, monotonic=lambda: clock() + sum(waits), time=time.time
    )
    monkeypatch.setattr(download, "time", now)
    monkeypatch.setattr(bounded, "time", now)
    return waits


@pytest.fixture
def service(monkeypatch, slept):
    """ParishSoft's stand-in."""
    fake = Service()
    monkeypatch.setattr(
        requests.adapters.HTTPAdapter,
        "send",
        lambda adapter, request, **options: fake.send(adapter, request, **options),
    )
    return fake


@pytest.fixture(autouse=True)
def made_up(settings, monkeypatch, tmp_path):
    """The download's job and a module that reads it, both on, with a key and a
    confirmed organization."""
    settings.SYNC_MODULES = parish.REALLY
    for name in ("made-up-parishsoft", "choirs"):
        ModuleState.objects.create(module=name, enabled=True)
    parish.confirm()
    monkeypatch.setattr(datasets, "ROOT", tmp_path / "parishkit-sync")
    monkeypatch.setattr(missing, "_noted", {})
    monkeypatch.setattr(slots, "value_for", lambda owner, name, **options: KEY)


def run(*rules, term=None, number=1):
    """Save the reader's rules, each a choir and a ministry, ask for the reader and
    run the download: its step, its result and all it sent."""
    each = [
        {"id": f"r{n}", "choir": choir, "ministries": [number], "workgroups": []}
        for n, (choir, number) in enumerate(rules or [("Choir", 300)])
    ]
    plant_revision(
        module="choirs",
        number=number,
        actor="pat@example.org",
        config_version=1,
        document={"rules": each},
        kind="save",
        collections=[],
    )
    queue.run_now(JobKey("choirs", "sync"), "pat@example.org", NOW)
    step = queue.start_next(NOW, 1)
    sent = []
    pipe = SimpleNamespace(write=lambda line: sent.append(protocol.decode(line)))
    worker.run(step.pk, pipe, term or worker.Term())
    result = sent[-1]
    queue.finish(step, State(result.status), NOW, reason=result.reason)
    return step, result, sent


def logs(sent):
    """What the run's log got."""
    return [each for each in sent if hasattr(each, "msg")]


EVERY = data.RosterChoice(
    ministries={300, 301, 302},
    member_workgroups={200, 201},
    family_workgroups={100},
)


def failed(**instead):
    """The reason of a download that fails without having written anything."""
    step, result, sent = run()
    assert result.status == "failed" and not result.crashed, result
    given = datasets.Datasets(parish.CHOIRS, step.run_id, lambda: None)
    with pytest.raises(StepFailed):
        list(given.read(data.DATASET, "members"))
    for event in sent:
        assert PRIVATE not in str(event) and KEY not in str(event)
    return result.reason


def session(alive=lambda: None, seconds=60):
    """A connection of its own."""
    return download.Session(time.monotonic() + seconds, alive)


# ---- The way through ---------------------------------------------------------


def test_a_parish_goes_through(service):
    """What a module reads is what the shared loader makes of the same lists."""
    step, result, _ = run(("Choir", 300), ("Choir", 301))
    assert result.status == "succeeded", result.reason
    given = datasets.Datasets(parish.CHOIRS, step.run_id, lambda: None)
    ctx = SimpleNamespace(datasets=given, module="choirs", config_revision=1)
    found = data.load(ctx)
    assert list(found.members) == [11, 12, 14] and list(found.families) == [1, 2]
    roster = found.ministries[300]
    assert [(row.person["memberDUID"], row.role) for row in roster.rows] == [
        (11, "Chairperson"),
        (11, "Minister"),
        (12, ""),
    ]
    with pytest.raises(data.Overlooked):
        found.member_workgroups[200]


def test_only_the_rosters_in_use_are_asked_for(service):
    """Each page once, the organization first, and everything by the key."""
    service.size = 500
    assert run()[1].status == "succeeded"
    assert list(dict.fromkeys(service.asked)) == [
        ORGANIZATIONS,
        "families/search",
        download.GROUPS,
        "members/search",
        download.CONTACTS,
        download.MINISTRIES,
        "ministry/300/minister/list",
    ]
    for request in service.requests:
        assert request.headers["x-api-key"] == KEY
        assert KEY not in request.url and KEY not in str(request.body)


def test_only_what_is_used_of_a_row_is_kept(service, monkeypatch):
    """The data is the same as of whole rows, and a field that was left out is a
    mistake, as it would read as empty. Of every kind of roster."""
    monkeypatch.setattr(data, "choice", lambda wanted: EVERY)
    people = service.rows["members/search"]
    people[0] |= {"emailAddress": "One@example.org; two@example.org"}
    families = service.rows["families/search"]
    families[0] |= {"eMailAddress": "Home@example.org", "famGroupID": 0}
    families[1]["famGroupID"] = None

    def stored(number):
        """All that a download stores."""
        step, result, _ = run(number=number)
        assert result.status == "succeeded", result.reason
        given = datasets.Datasets(parish.CHOIRS, step.run_id, lambda: None)
        # ``settings`` only says which revision was read.
        names = set(data.COLLECTIONS) - {"settings"}
        return {name: list(given.read(data.DATASET, name)) for name in names}

    cut = stored(1)
    assert {row["kind"] for row in cut["rows"]} == {
        data.MINISTRY,
        data.MEMBER_WORKGROUP,
        data.FAMILY_WORKGROUP,
    }
    Run.objects.all().delete()  # the reader still waits in it
    for name in ("cut", "Row"):
        monkeypatch.setattr(download, name, lambda row, used: dict(row))
    assert stored(2) == cut


def test_a_field_that_was_left_out_is_a_mistake():
    """However it is asked for. One that ParishSoft left out isn't, nor one that
    the shared loader adds."""
    content = json.dumps({"data": [{"id": 1, "note": PRIVATE}]}).encode()
    page = download.Page(200, {}, content)
    page.endpoint = download.MINISTRIES
    (row,) = page.json()["data"]
    assert dict(row) == {"id": 1} and "name" not in row and row.get("name") is None
    row["py members"] = [1]
    assert row["py members"] == [1] and "py other" not in row
    for ask in (row.__getitem__, row.get, row.__contains__):
        with pytest.raises(KeyError) as caught:
            ask("note")
        assert PRIVATE not in str(caught.value)


def test_the_run_shows_how_far_it_is(service):
    """A bar for the ministries that there are, and a sign of life each answer."""
    _, _, sent = run(("Choir", 300), ("Choir", 301), ("Choir", 999))
    bars = [each for each in sent if each.__class__.__name__ == "Progress"]
    assert bars[0].phase == "Loading from ParishSoft" and bars[0].total is None
    last = bars[-1]
    assert (last.phase, last.done, last.total) == ("Loading ministries", 2, 2)
    assert last.unit == "ministries"


def test_each_answer_is_a_sign_of_life(service):
    """However little the loader tells of it."""
    signs = []
    with session(lambda: signs.append(1)) as one:
        one.headers["x-api-key"] = KEY
        made = download.Client(one, KEY, OURS)
        made.validate_organization()
        made.get_paginated("members/workgroup/200/list")
    assert len(signs) == len(service.asked) == 2


def test_the_parishs_day_counts_and_not_the_servers(service, monkeypatch):
    """At 11 PM in New York it is tomorrow in UTC, and a term ends today."""
    CoreSettings.objects.update(timezone="America/New_York")
    late = dt.datetime(2031, 5, 5, 3, 0, tzinfo=dt.UTC)
    monkeypatch.setattr(download.timezone, "now", lambda: late)
    asked = []
    monkeypatch.setattr(
        data, "make", lambda ctx, client, source, today, progress: asked.append(today)
    )
    run()
    assert asked == [dt.date(2031, 5, 4)]


# ---- Whose data --------------------------------------------------------------


def test_without_a_confirmed_organization_nothing_is_asked(service):
    """Else the key alone would say whose data is the parish's."""
    CoreSettings.objects.update(parishsoft_organization_id=None)
    assert "No ParishSoft organization is confirmed" in failed()
    assert service.asked == []


@pytest.mark.parametrize("number", [OTHER, None])
def test_a_client_for_another_organization_is_refused(service, number):
    """Whoever calls ``make``, and before the first request."""
    ctx = SimpleNamespace(wanted=None)
    other = SimpleNamespace(config=SimpleNamespace(organization_id=number))
    source = data.source()
    with pytest.raises(ValueError, match="parish's own"):
        data.make(ctx, other, source=source, today=parish.TODAY)
    other.config.organization_id = OURS
    for now, said in ((None, "is confirmed"), (OTHER, "was changed")):
        CoreSettings.objects.update(parishsoft_organization_id=now)
        with pytest.raises(StepFailed, match=said):
            data.make(ctx, other, source=source, today=parish.TODAY)
    assert service.asked == []


def test_another_parishs_key_loads_nothing(service):
    """One request, which says so."""
    service.rows[ORGANIZATIONS] = [organization(OTHER)]
    assert failed() == words.ANOTHER
    assert service.asked == [ORGANIZATIONS]


def test_a_key_that_opens_both_loads_only_ours(service):
    """The other's people are left out, and ours are all there."""
    service.rows[ORGANIZATIONS] = [organization(OTHER), organization()]
    service.rows["members/search"].append(
        parish.member(99, 9, "Eve", organizationID=OTHER)
    )
    service.rows[download.CONTACTS].append(
        {"memberDUID": 99, "nickName": "Evie", "ownerOrganizationID": OTHER}
    )
    step, result, _ = run()
    assert result.status == "succeeded", result.reason
    given = datasets.Datasets(parish.CHOIRS, step.run_id, lambda: None)
    people = [each["id"] for each in given.read(data.DATASET, "members")]
    assert people == [11, 12, 14]


@pytest.mark.parametrize("endpoint", ["members/search", download.MINISTRIES])
def test_a_key_that_opens_both_brings_no_row_of_nobody(service, endpoint):
    """One that doesn't say whose it is can't be left out without a word."""
    service.rows[ORGANIZATIONS] = [organization(OTHER), organization()]
    del service.rows[endpoint][0][download.OWNERS[endpoint]]
    assert "doesn't say whose it is" in failed()


@pytest.mark.parametrize(
    "endpoint", ["members/search", download.CONTACTS, download.MINISTRIES]
)
@pytest.mark.parametrize("owner", [OTHER, None])
def test_a_key_of_one_brings_no_others_row(service, endpoint, owner):
    """It can't, so the list isn't what it seems."""
    service.rows[endpoint][0][download.OWNERS[endpoint]] = owner
    assert "isn't marked as this parish's" in failed()


def test_a_contact_record_of_another_organization(service):
    """Of one of the parish's members, with a key that opens both."""
    service.rows[ORGANIZATIONS] = [organization(OTHER), organization()]
    service.rows[download.CONTACTS][0]["ownerOrganizationID"] = OTHER
    # One of somebody else's, which is left out and so isn't the one to name.
    service.rows[download.CONTACTS].insert(0, {"memberDUID": 99, "nickName": "Evie"})
    _, result, sent = run()
    assert "of another organization for one of the parish's members" in result.reason
    assert logs(sent)[-1].fields["entry"] == 11


@pytest.mark.parametrize("what", ["organization", "key", "none"])
def test_what_was_loaded_is_not_used_after_a_change(service, monkeypatch, what):
    """Of the organization or the key, in the minute that the load takes. Whoever
    would read it gets nothing, and so changes nothing."""
    marks = ["1"]
    monkeypatch.setattr(slots, "version", lambda owner, slot: marks[-1])

    def change(endpoint):
        """Somebody saves another one."""
        if endpoint != "ministry/300/minister/list":
            return
        if what == "key":
            marks.append("2")
        else:
            now = None if what == "none" else OTHER
            CoreSettings.objects.update(parishsoft_organization_id=now)

    service.meanwhile = change
    reason = failed()
    assert ("is confirmed" if what == "none" else "was changed while") in reason


def test_a_key_that_changes_as_it_is_read_is_seen(service, monkeypatch):
    """The mark is the older one then, never the newer with the older key."""
    marks = ["1"]
    monkeypatch.setattr(slots, "version", lambda owner, slot: marks[-1])
    monkeypatch.setattr(
        slots, "value_for", lambda owner, name, **options: marks.append("2") or KEY
    )
    assert "was changed while" in failed()


def test_a_change_is_seen_where_no_name_is_stored_too(service, monkeypatch):
    """As in a Preview, or if no setting names a roster."""
    usual = data.store

    def store(*given, **options):
        """Somebody saves another organization meanwhile."""
        counts = usual(*given, **options)
        CoreSettings.objects.update(parishsoft_organization_id=OTHER)
        return counts

    monkeypatch.setattr(data, "store", store)
    monkeypatch.setattr(data, "store_names", lambda *given: None)
    assert "was changed while" in failed()


def test_a_reader_gets_no_former_organizations_data(service):
    """If it was changed after the load had ended."""
    step, result, _ = run()
    assert result.status == "succeeded"
    ctx = SimpleNamespace(
        datasets=datasets.Datasets(parish.CHOIRS, step.run_id, lambda: None),
        module="choirs",
        config_revision=1,
    )
    assert data.load(ctx).members
    for now in (OTHER, None):
        CoreSettings.objects.update(parishsoft_organization_id=now)
        with pytest.raises(StepFailed):
            data.load(ctx)


# ---- Lists that can't be used ------------------------------------------------


@pytest.mark.parametrize(
    "endpoint",
    [
        "families/search",
        download.GROUPS,
        "members/search",
        download.CONTACTS,
        download.MINISTRIES,
    ],
)
def test_an_empty_list_is_no_data(service, endpoint):
    """Without members everyone would vanish, without family groups the inactive
    families would be active, and without ministries each would be gone."""
    service.rows[endpoint] = []
    assert "came empty" in failed()


def test_an_empty_roster_is_one_only_if_parishsoft_says_so(service):
    """That it has 0 rows."""
    service.instead["ministry/300/minister/list"] = [(200, {"data": []}, {})]
    assert "without saying that nobody is in it" in failed()


def test_an_empty_roster_that_says_so_is_one(service):
    """Nobody is in it."""
    assert run(("Choir", 302))[1].status == "succeeded"


NO_ID = [
    ("families/search", "familyDUID"),
    ("members/search", "memberDUID"),
    ("members/search", "familyDUID"),
    (download.CONTACTS, "memberDUID"),
    (download.GROUPS, "famGroupID"),
    (download.MINISTRIES, "id"),
    ("ministry/300/minister/list", "memberId"),
    ("ministry/300/minister/list", "familyId"),
]


@pytest.mark.parametrize(("endpoint", "field"), NO_ID)
@pytest.mark.parametrize("value", [None, PRIVATE, 1.5, True])
def test_an_id_that_is_none_is_told_by_its_field(service, endpoint, field, value):
    """And by its list, without the row."""
    service.rows[endpoint][0][field] = value
    reason = failed()
    if value is None and client.UNIQUE_IDS.get(endpoint) == field:
        assert reason == (
            f"ParishSoft's {download.LISTS[endpoint].what} have an entry without its "
            f"{field}. Nothing was changed."
        )
        return
    assert field in reason and "can't be read" in reason


@pytest.mark.parametrize(
    ("endpoint", "field"),
    [
        ("families/search", "dateModified"),
        ("members/search", "dateOfDeath"),
        (download.CONTACTS, "dateOfDeath"),
        ("ministry/300/minister/list", "startDate"),
        ("ministry/300/minister/list", "endDate"),
    ],
)
@pytest.mark.parametrize("value", [PRIVATE, 7, ["x"]])
def test_a_date_that_is_none_is_told_by_its_field(service, endpoint, field, value):
    """The loader's own error quotes it."""
    service.rows[endpoint][0][field] = value
    assert field in failed()


@pytest.mark.parametrize("field", ["workgroupID", "workgroupDUID"])
def test_a_family_workgroup_has_both_numbers(service, field, monkeypatch):
    """The loader takes both."""
    monkeypatch.setattr(data, "choice", lambda wanted: EVERY)
    del service.rows["families/workgroup/list"][0][field]
    assert field in failed()


@pytest.mark.parametrize("value", ["0000-00-00", PRIVATE, 7])
@pytest.mark.parametrize(
    ("endpoint", "field"),
    [("members/search", "birthdate"), (download.CONTACTS, "dateOfBirth")],
)
def test_a_birthday_that_is_none_stops_nobody(service, endpoint, field, value):
    """It counts as without one. The log has ParishSoft's number of the member, and
    nothing else does."""
    service.rows[endpoint][0][field] = value
    step, result, sent = run()
    assert result.status == "succeeded", result.reason
    given = datasets.Datasets(parish.CHOIRS, step.run_id, lambda: None)
    first = next(iter(given.read(data.DATASET, "members")))
    assert endpoint == download.CONTACTS or first["record"]["birthdate"] is None
    (line,) = [each for each in logs(sent) if "birthdays" in each.msg]
    assert line.fields == {"members": "11"} and PRIVATE not in str(sent)
    assert "birthday" not in result.summary


@pytest.mark.parametrize("many", [10, 11])
def test_so_many_birthdays_that_are_none(service, many):
    """Are a form that Sync doesn't know. The log says whose all the same."""
    service.rows["members/search"] += [
        parish.member(100 + n, 1, "Eve", organizationID=OURS, birthdate="soon")
        for n in range(many)
    ]
    _, result, sent = run()
    assert (result.status == "succeeded") == (many == 10)
    assert many == 10 or "More than 10 birthdays" in result.reason
    (line,) = [each for each in logs(sent) if "birthdays" in each.msg]
    assert line.fields["members"].startswith("100, 101, ")


def test_the_log_says_which_entry_stopped_it(service):
    """By ParishSoft's number, so that somebody can put it right."""
    service.rows["members/search"][1]["dateOfDeath"] = PRIVATE
    _, result, sent = run()
    assert "12" not in result.reason
    assert logs(sent)[-1].fields["entry"] == 12


def counted(endpoint, rows, number):
    """A page that says how many rows there are, or doesn't if ``number`` is None."""
    if field := client.ROW_TOTAL_FIELDS.get(endpoint):
        return [{**row, field: number} for row in rows]
    return {"data": rows, "pagingInfo": {"totalRecords": number}}


@pytest.mark.parametrize("number", [None, "3", -1])
@pytest.mark.parametrize("opens", [1, 2])
@pytest.mark.parametrize(
    "endpoint",
    [
        "families/search",
        "members/search",
        "families/workgroup/list",
        "members/workgroup/lookup/list",
        download.MINISTRIES,
        "families/workgroup/100/list",
        "members/workgroup/200/list",
        "ministry/300/minister/list",
    ],
)
def test_a_list_without_its_count_may_be_short(
    service, monkeypatch, endpoint, number, opens
):
    """Its first row alone, and then nothing, would take out all others."""
    monkeypatch.setattr(data, "choice", lambda wanted: EVERY)
    if opens == 2:
        service.rows[ORGANIZATIONS] = [organization(OTHER), organization()]
    page = counted(endpoint, service.rows[endpoint][:1], number)
    empty = counted(endpoint, [], None)
    service.instead[endpoint] = [(200, page, {}), (200, empty, {})]
    assert "without saying how many there are" in failed()


def test_the_contacts_have_no_count(service):
    """Which is known. Whoever has none there has no nickname, and nothing else."""
    assert run()[1].status == "succeeded"
    assert all("recordCount" not in row for row in service.rows[download.CONTACTS])


def test_families_that_name_no_group_are_not_used(service):
    """ParishSoft may have renamed the field: the inactive ones would be back."""
    for row in service.rows["families/search"]:
        del row["famGroupID"]
    assert failed() == download.NO_GROUPS


def test_a_familys_group_that_is_none_is_told(service):
    """By its field."""
    service.rows["families/search"][0] |= {"famGroupID": 0, "familyGroupID": PRIVATE}
    assert "familyGroupID" in failed()


def test_a_group_that_is_not_on_the_list_is_told(service):
    """How many families have one: the list may have come short."""
    service.rows["families/search"][0]["famGroupID"] = 12
    service.rows["families/search"][1] |= {"famGroupID": None, "familyGroupID": "0"}
    _, result, sent = run()
    assert result.status == "succeeded"
    said = "1 family has a group that ParishSoft's list lacks: see the log."
    assert result.summary.endswith(said)
    (line,) = [each for each in logs(sent) if "family groups" in each.msg]
    assert line.fields == {"families": 1, "groups": "12"}


def test_a_rosters_row_may_lack_the_family(service):
    """The member alone decides."""
    del service.rows["ministry/300/minister/list"][0]["familyId"]
    assert run()[1].status == "succeeded"


def test_ids_as_text_are_taken(service):
    """As the loader takes them."""
    service.rows["members/search"][0] |= {"memberDUID": "11", "familyDUID": "1"}
    assert run()[1].status == "succeeded"


def test_a_row_that_comes_twice_hides_one_that_didnt_come(service):
    """Both are counted, so the total says nothing."""
    service.size = 500
    members = service.rows["members/search"]
    members[1] = dict(members[0]) | {"memberDUID": "11"}  # as text, too
    assert failed() == NOT_WHOLE


def test_a_list_that_goes_on_changing_is_not_used(service, slept):
    """The shared client reads it again, and gives up."""
    pages = [
        {"data": [{"id": 300, "name": "R", "organizationId": OURS}]}
        | {"pagingInfo": {"totalRecords": n, "pageNumber": 1, "totalPages": 1}}
        for n in (2, 3, 4, 5)
    ]
    service.instead[download.MINISTRIES] = [
        each
        for page in pages
        for each in ((200, page, {}), (200, {"data": [], "pagingInfo": {}}, {}))
    ]
    assert failed() == NOT_WHOLE
    assert slept == [2, 5, 10]


@pytest.mark.parametrize("text", ["", "<html>", "7", '{"data": 7}', f'"{PRIVATE}"'])
@pytest.mark.parametrize(
    "endpoint", ["members/search", download.GROUPS, "ministry/300/minister/list"]
)
def test_what_is_no_list_is_not_used(service, endpoint, text):
    """Of each kind of list."""
    service.instead = {endpoint: [(200, text, {})]}
    failed()


@pytest.mark.parametrize("rows", [[7], [[]], [PRIVATE]])
def test_a_row_that_is_none_is_no_crash(service, rows):
    """Nor is anything else that the loader trips over."""
    service.rows[download.GROUPS] = rows
    failed()


def test_a_mistake_of_syncs_is_logged_by_its_place_and_is_no_crash(
    service, monkeypatch, caplog
):
    """Three crashes would pause every job that reads the data."""

    def wrong(families, members):
        """It knows too much."""
        raise RuntimeError(PRIVATE)

    monkeypatch.setattr(client, "link_families_and_members", wrong)
    step, result, sent = run()
    assert result.reason == download.MISTAKE and not result.crashed
    assert "RuntimeError" in result.where
    logs = [e for e in sent if getattr(e, "level", 0) == logging.ERROR]
    assert logs[-1].fields["exception"] == "RuntimeError"
    assert "parishsoft.py" in logs[-1].fields["where"]
    assert logs[-1].fields["last_asked"] == "ministry/300/minister/list"
    assert PRIVATE not in str(sent) and KEY not in str(sent)


# ---- Refusals and outages ----------------------------------------------------


@pytest.mark.parametrize(
    ("status", "said"),
    [(401, words.REFUSED), (403, words.NOT_ALLOWED), (404, UNCLEAR)],
)
@pytest.mark.parametrize("endpoint", [ORGANIZATIONS, "members/search"])
def test_a_refusal_is_final(service, slept, endpoint, status, said):
    """It isn't asked again."""
    service.instead[endpoint] = [(status, PRIVATE, {})]
    assert failed() == said
    assert service.asked.count(endpoint) == 1 and slept == []


def test_an_outage_that_passes_is_waited_for(service, slept):
    """An error of ParishSoft's, a lost connection, and a limit."""
    service.instead["families/search"] = [
        (503, PRIVATE, {}),
        requests.ConnectionError(PRIVATE),
        (429, PRIVATE, {}),
        None,
    ]
    assert run()[1].status == "succeeded"
    assert slept == [2, 6, 18]


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        ((503, PRIVATE, {}), BUSY),
        ((429, PRIVATE, {}), BUSY),
        (requests.ConnectionError(PRIVATE), bounded.unreachable("ParishSoft")),
    ],
)
def test_an_outage_that_stays_fails_the_download(service, slept, answer, said):
    """After four times."""
    service.instead["members/search"] = [answer]
    assert failed() == said
    assert service.asked.count("members/search") == 4 and slept == [2, 6, 18]


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("name", ["Retry-After", "retry-after"])
def test_parishsofts_own_pause_is_kept_with_signs_of_life(service, slept, name, status):
    """The shared client's two seconds are part of it."""
    signs = []
    service.instead[ORGANIZATIONS] = [
        (status, "", {name: "14"}),
        (200, [organization()], {}),
    ]
    with session(lambda: signs.append(len(slept)), 600) as one:
        assert download.Client(one, KEY, OURS).validate_organization() == OURS
    assert slept == [2, 5, 5, 2]
    assert signs == [0, 2, 3, 4, 4]


@pytest.mark.parametrize(
    ("said", "seconds"),
    [
        ("3600", 60),
        ("0", 0),
        ("-5", 0),
        ("", 0),
        (PRIVATE, 0),
        ("1.5", 0),
        ("Wed, 21 Oct 2015 07:28:00 GMT", 0),
        ("Wed, 21 Oct 2115 07:28:00 GMT", 60),
        ("Wed, 21 Oct 2115 07:28:00 -0000", 0),  # no zone, and so no time
    ],
)
def test_how_long_a_pause_may_be(said, seconds):
    """A number or a time, and a minute at most."""
    assert download.pause(bounded.Reply(429, {"Retry-After": said}, b"")) == seconds


def test_a_pause_does_not_outlast_the_whole(service, slept):
    """It ends with the time of the load."""
    service.instead[ORGANIZATIONS] = [(429, "", {"Retry-After": "60"})]
    with session(seconds=20) as one, pytest.raises(TimedOut):
        download.Client(one, KEY, OURS).validate_organization()
    assert sum(slept) <= 25


def test_the_whole_has_an_end(service, slept, monkeypatch):
    """Ten minutes, after which nothing is asked any more."""

    def late(endpoint):
        """It takes long."""
        if endpoint == "members/search":
            slept.append(download.TIME)

    service.meanwhile = late
    assert failed() == download.TOO_LONG
    assert service.asked.count("members/search") == 1


def test_one_slow_answer_is_asked_for_again(peer, monkeypatch):  # noqa: F811
    """With a real peer, which says nothing the first time."""
    monkeypatch.setattr(download, "SECONDS", 0.5)
    address = peer(slow_at_first)
    with session(seconds=LIMIT) as one:
        one.addresses = (address,)
        with pytest.raises(requests.Timeout) as error:
            one.get(address)
        assert address not in str(error.value)
        assert one.get(address).text == "hello"


def test_all_answers_together_may_be_too_large(service, monkeypatch):
    """Which ends the load."""
    monkeypatch.setattr(download, "MOST_IN_ALL", 300)
    assert failed() == download.TOO_MUCH


def test_an_answer_may_be_too_large(service, monkeypatch):
    """It isn't asked for again."""
    monkeypatch.setattr(download, "MOST_OF_ONE", 100)
    service.instead[ORGANIZATIONS] = [(200, "[" + " " * 200 + "]", {})]
    assert failed() == download.ONE_TOO_LARGE
    assert service.asked == [ORGANIZATIONS]


def test_the_limits():
    """As decided after the first real look."""
    assert download.TIME == 600 and download.SECONDS == 30
    assert download.MOST_OF_ONE == 8 * 2**20 and download.MOST_IN_ALL == 64 * 2**20


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("PUT", "members/11/contact"),
        ("POST", "ministry/300/minister/list"),
        ("DELETE", "members/search"),
        ("GET", "members/search"),
    ],
)
def test_it_only_reads(service, method, path):
    """Whatever the client would ask."""
    with session() as one, pytest.raises(ValueError, match="only reads"):
        one.request(method, f"{download.API}/{path}")
    assert service.asked == []


@pytest.mark.parametrize("path", ["offering/5/funds", "members/11", "families/1"])
def test_it_asks_for_nothing_else(service, path):
    """Giving, and single people."""
    with session() as one, pytest.raises(Failed):
        one.get(f"{download.API}/{path}")
    assert service.asked == []


# ---- Names, and what is told of a load ---------------------------------------


def named(kind="ps_ministry"):
    """The names that Sync keeps of a kind, and whether each is missing."""
    rows = EntityName.objects.filter(kind=kind)
    return {row.key: (row.name, bool(row.missing_since)) for row in rows}


def test_the_names_in_use_are_stored_and_what_is_gone_is_missing(service):
    """As the lists were read whole. 301 isn't used, so it has no row."""
    names.register({Use("ps_ministry", 300), Use("ps_ministry", 999)})
    names.register({Use("ps_member_workgroup", 200)})
    run(("Choir", 300), ("Choir", 999))
    assert named() == {"300": ("Readers", False), "999": ("", True)}
    assert named("ps_member_workgroup") == {"200": ("", False)}  # not loaded


def test_a_load_that_fails_makes_nothing_missing(service):
    """Nor one whose organization was changed meanwhile, whose names would be
    another parish's."""
    names.register({Use("ps_ministry", 300), Use("ps_ministry", 999)})
    service.meanwhile = lambda endpoint: (
        endpoint == "ministry/300/minister/list"
        and CoreSettings.objects.update(parishsoft_organization_id=OTHER)
    )
    assert "was changed while" in failed()
    assert named() == {"300": ("", False), "999": ("", False)}


def test_a_change_just_before_the_names_are_stored_is_seen(service, monkeypatch):
    """They are stored in one transaction with the look at it."""
    names.register({Use("ps_ministry", 999)})
    usual = data.store

    def store(*given, **options):
        """Somebody saves another organization while the dataset is written."""
        counts = usual(*given, **options)
        CoreSettings.objects.update(parishsoft_organization_id=OTHER)
        return counts

    monkeypatch.setattr(data, "store", store)
    assert "was changed while" in failed()
    assert named() == {"999": ("", False)}


def test_names_that_cant_be_stored_stop_no_job(service, monkeypatch):
    """The data is there, and the next run has the names."""

    def locked(*given, **options):
        """The database is busy."""
        raise OperationalError(PRIVATE)

    monkeypatch.setattr(names, "saw", locked)
    _, result, sent = run()
    assert result.status == "succeeded", result.reason
    assert "couldn't store ParishSoft's names" in str(sent)
    assert PRIVATE not in str(sent)


@pytest.mark.parametrize(
    ("endpoint", "field"),
    [(download.GROUPS, "famGroup"), (download.MINISTRIES, "name")],
)
def test_a_name_that_is_none_is_told_by_its_field(service, endpoint, field):
    """A family group without one could be the inactive families'."""
    service.rows[endpoint][0][field] = None
    assert f"whose {field} is missing" in failed()


def test_what_a_load_says(service):
    """The run's page has the totals, and the log all the numbers."""
    _, result, sent = run(("Choir", 300), ("Choir", 301))
    assert result.summary == "Loaded 2 families, 3 members and 2 rosters."
    (fields,) = [e.fields for e in sent if getattr(e, "msg", "").endswith("is loaded.")]
    assert fields["requests"] == len(service.asked) and fields["bytes"] > 1000
    counts = {name: fields[name] for name in ("families", "members", "rosters", "rows")}
    assert counts == {"families": 2, "members": 3, "rosters": 2, "rows": 4}
    assert fields["unknown"] == fields["unusable"] == 0


@pytest.mark.parametrize(
    ("numbers", "said"),
    [
        ((1, 1, 1, 0), "Loaded 1 family, 1 member and 1 roster."),
        ((1272, 2855, 0, 0), "Loaded 1,272 families, 2,855 members and 0 rosters."),
    ],
)
def test_the_words_of_the_summary(numbers, said):
    """One of each, and many."""
    families, members, rosters, unusable = numbers
    counts = data.Counts(
        families=families, members=members, rosters=rosters, unusable=unusable
    )
    assert download.summary(counts) == said


def test_no_word_of_a_job_asks_a_person_to_try_again():
    """It runs again by itself."""
    for name in ("REFUSED", "NOT_ALLOWED", "ANOTHER", "BUSY", "NOT_WHOLE", "UNCLEAR"):
        assert "Try again" not in download.in_a_job(getattr(words, name))


# ---- Stop, and silence -------------------------------------------------------


@pytest.mark.parametrize("endpoint", [ORGANIZATIONS, "ministry/300/minister/list"])
def test_a_stop_passes_through(service, endpoint):
    """In the middle of a request."""
    term = worker.Term()

    def stop(asked):
        """TERM comes."""
        if asked == endpoint:
            term(None, None)

    service.meanwhile = stop
    with pytest.raises(Stopped):
        run(term=term)
    assert service.asked[-1] == endpoint


def test_make_lets_a_stop_through(monkeypatch):
    """It is no failure of the load."""

    def stopped(*given, **options):
        """TERM comes."""
        raise Stopped

    monkeypatch.setattr(data, "load_families_and_members", stopped)
    ctx = SimpleNamespace(wanted=Wanted(frozenset(), {}))
    with pytest.raises(Stopped):
        data.make(ctx, parish.Client, source=data.source(), today=parish.TODAY)


def test_a_stop_in_a_wait_passes_through(service, monkeypatch):
    """And nothing more is asked."""
    term = worker.Term()
    monkeypatch.setitem(
        retry.retry_call.__kwdefaults__, "sleep", lambda seconds: term(None, None)
    )
    service.instead[ORGANIZATIONS] = [(503, "", {})]
    with pytest.raises(Stopped):
        run(term=term)
    assert service.asked == [ORGANIZATIONS]


def test_what_the_shared_code_logs_is_left_out(service, caplog):
    """It logs the organization's name, and an answer's address. What ``store``
    says of a roster is logged."""
    caplog.set_level(logging.DEBUG)
    strangers = [parish.term(n, "x", "2000-01-01") for n in (91, 92, 93)]
    service.rows["ministry/300/minister/list"] = strangers
    _, result, sent = run(("Choir", 300), ("Choir", 301))
    texts = [event.msg for event in sent if hasattr(event, "msg")]
    assert [text.split(" (")[0] for text in texts] == [
        "Ministry 300",
        "The ParishSoft data is loaded.",
    ]
    assert PRIVATE not in str(sent)
    assert result.summary.endswith(" 1 roster can't be used: see the log.")


def test_every_list_has_its_words():
    """One that the client asks for and Sync doesn't know would end as a mistake."""
    asked = {
        path
        for _, path in client.PARISHKIT_V2_OPERATIONS
        if re.match("families|members|ministry", path) and "list" in path
    } | {"families/search", "members/search"}
    assert asked == set(download.LISTS)
