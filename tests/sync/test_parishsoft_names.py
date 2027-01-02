"""Reading the names of ministries and workgroups from ParishSoft (#2217;
modules spec, "Lookups").

Nothing here reaches ParishSoft: ``service`` answers in its place, below
``requests``, with made-up rows. What matters most is that no answer that
isn't the parish's whole list ever makes anything missing.
"""

import io
import json
import logging
import time
import traceback
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from parishkit import parishsoft as client
from parishkit import retry
from parishkit.config import ConfigError
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.modules import lookups, names, parishsoft, references
from parishkit.sync.modules.lookups import Failed, TimedOut
from parishkit.sync.modules.models import EntityName
from parishkit.sync.modules.names import Found
from parishkit.sync.modules.references import Use

KEY = "made-up-key"
OURS, OTHER = 7, 8
KINDS = sorted(parishsoft.KINDS)
# What only ParishSoft said: never in an error or a log.
PRIVATE = "Jane Doe's hospital visits"
OWNERS = {
    "ps_ministry": "organizationId",
    "ps_member_workgroup": "ownerOrganizationId",
    "ps_family_workgroup": "ownerOrganizationID",
}


def organization(number=OURS):
    """One that a key opens."""
    return {"organizationID": number, "organizationReportName": PRIVATE}


def row(kind, number, name=None, owner=OURS):
    """A row of a kind's list, with a field that Sync doesn't read."""
    about = parishsoft.KINDS[kind]
    name = f"Name {number}" if name is None else name
    return {about.id: number, about.name: name, OWNERS[kind]: owner, "note": PRIVATE}


class Service:
    """Answers in ParishSoft's place: ``organizations``, then the pages of
    the one list, each a status and its JSON (or text), or an exception."""

    def __init__(self):
        self.organizations = (200, [organization()])
        self.pages = []
        self.asked = []

    def holds(self, kind, rows, *, said=None, size=2):
        """The list is ``rows``, paged as ParishSoft pages that kind, which
        says that there are ``said`` of them."""
        said = len(rows) if said is None else said
        pages = [rows[at : at + size] for at in range(0, len(rows), size)] or [[]]
        if kind == "ps_family_workgroup":
            counted = [[{**one, "recordCount": said} for one in page] for page in pages]
            self.pages = [(200, page) for page in [*counted, []]]
            return
        self.pages = [
            (
                200,
                {
                    "data": page,
                    "pagingInfo": {
                        "totalRecords": said,
                        "pageNumber": number,
                        "totalPages": len(pages),
                    },
                },
            )
            for number, page in enumerate(pages, 1)
        ]

    def send(self, adapter, request, **options):
        """One request, in place of ``HTTPAdapter.send``."""
        parts = urlsplit(request.url)
        address = f"{parts.scheme}://{parts.netloc}{parts.path}"
        endpoint = address.removeprefix(f"{parishsoft.API}/")
        query = parse_qs(parts.query)
        self.asked.append((request.method, endpoint, query, request))
        if endpoint == parishsoft.ORGANIZATIONS:
            answer = self.organizations
        else:
            number = int(query["PageNumber"][0])
            # The last one again and again, as a broken server would.
            answer = self.pages[min(number, len(self.pages)) - 1]
        if isinstance(answer, Exception):
            raise answer
        status, content = answer
        response = requests.Response()
        response.status_code = status
        response.url, response.request = request.url, request
        if status == 302:
            response.headers["Location"] = "https://elsewhere.example.org/?PageNumber=1"
        text = content if isinstance(content, str) else json.dumps(content)
        response.raw = io.BytesIO(text.encode())
        return response


@pytest.fixture(autouse=True)
def service(monkeypatch):
    """ParishSoft's stand-in. Nothing may sleep: a lookup's time is short."""
    fake = Service()
    monkeypatch.setattr(
        requests.adapters.HTTPAdapter,
        "send",
        lambda adapter, request, **options: fake.send(adapter, request, **options),
    )
    slept = []
    monkeypatch.setattr(client, "_pause", slept.append)
    monkeypatch.setitem(retry.retry_call.__kwdefaults__, "sleep", slept.append)
    yield fake
    assert slept == []


def every(kind, seconds=30):
    """All of a kind."""
    return parishsoft.every(kind, KEY, OURS, time.monotonic() + seconds)


@pytest.mark.parametrize("kind", KINDS)
def test_a_whole_list_is_read(service, kind):
    """Over all its pages, with the key in a header and nowhere else."""
    service.holds(kind, [row(kind, number) for number in range(1, 6)])
    answer = every(kind)
    assert answer.whole and not answer.gone and not answer.unsure
    assert answer.found == {n: Found(f"Name {n}") for n in range(1, 6)}
    first, second = service.asked[:2]
    assert first[:2] == ("POST", "organizations/search")
    assert second[:2] == ("GET", parishsoft.KINDS[kind].endpoint)
    for *_, request in service.asked:
        assert request.url.startswith("https://")
        assert request.headers["x-api-key"] == KEY
        assert KEY not in request.url and KEY not in str(request.body)


def test_check_now_gets_only_what_it_asked_about(service):
    """And what isn't on the list is gone."""
    service.holds("ps_ministry", [row("ps_ministry", n) for n in (1, 2, 3)])
    ends = time.monotonic() + 30
    answer = parishsoft.read("ps_ministry", KEY, OURS, {2, 99}, ends)
    assert answer == lookups.Answer({2: Found("Name 2")}, gone={99})


def test_another_organizations_rows_are_left_out(service):
    """Of a key that opens several."""
    service.organizations = (200, [organization(), organization(OTHER)])
    rows = [row("ps_ministry", 1), row("ps_ministry", 2, owner=OTHER)]
    service.holds("ps_ministry", rows)
    assert list(every("ps_ministry").found) == [1]


@pytest.mark.parametrize("kind", KINDS)
def test_the_list_is_asked_for_by_the_organization(service, kind):
    """So a key that opens several finds ours. ParishSoft takes no such number
    for family workgroups, whose rows alone say whose they are."""
    service.holds(kind, [row(kind, n) for n in (1, 2, 3)])
    every(kind)
    sent = [query.get("organizationId") for *_, query, _ in service.asked[1:]]
    wanted = None if kind == "ps_family_workgroup" else [str(OURS)]
    assert sent and sent == [wanted] * len(sent)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("names", [("Name 1", "Name 1"), ("Name 1", "Other")])
def test_a_row_that_comes_twice_hides_one_that_didnt_come(service, kind, names):
    """ParishSoft says two, and two rows came: of one entity. The other isn't
    missing."""
    service.holds(kind, [row(kind, 1, name) for name in names])
    with pytest.raises(Failed, match="didn't come whole"):
        every(kind)


def test_another_organizations_row_that_comes_twice_hides_one_too(service):
    """Of a key that opens several."""
    service.organizations = (200, [organization(), organization(OTHER)])
    kind = "ps_family_workgroup"
    twice = [row(kind, 2, owner=OTHER)] * 2
    service.holds(kind, [*twice, row(kind, 1)], size=3)
    with pytest.raises(Failed, match="didn't come whole"):
        every(kind)


@pytest.mark.parametrize("several", [False, True])
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("owner", [None, "7", True, 0, "absent"])
def test_a_row_that_doesnt_say_whose_it_is_is_refused(service, kind, several, owner):
    """Were it left out, it would be missing."""
    if several:
        service.organizations = (200, [organization(), organization(OTHER)])
    odd = row(kind, 2, owner=owner)
    if owner == "absent":
        del odd[OWNERS[kind]]
    service.holds(kind, [row(kind, 1), odd])
    with pytest.raises(Failed, match="can't read"):
        every(kind)


@pytest.mark.parametrize("kind", KINDS)
def test_another_organizations_row_is_refused_from_a_key_of_one(service, kind):
    """It can't come, so the list isn't what it seems."""
    service.holds(kind, [row(kind, 1), row(kind, 2, owner=OTHER)])
    with pytest.raises(Failed, match="can't read"):
        every(kind)


def test_no_number_of_the_organizations_answer_counts_the_list(service):
    """Here it says 1, and one row came, of a list that says nothing."""
    service.organizations = (200, [{**organization(), "recordCount": 1}])
    service.pages = [(200, [ONE]), (200, [])]
    with pytest.raises(Failed, match="didn't come whole"):
        every("ps_ministry")


def broken_row(**fields):
    """A list whose second row is changed so."""
    return [row("ps_ministry", 1), {**row("ps_ministry", 2), **fields}]


def page(rows, **paging):
    """One page, with what it says of the list."""
    return (200, {"data": rows, "pagingInfo": paging})


ONE = row("ps_ministry", 1)
# Every answer that isn't the parish's whole list, and what is said of it.
WRONG = {
    "another organization": (
        {"organizations": (200, [organization(OTHER)])},
        parishsoft.ANOTHER,
    ),
    "no organization": ({"organizations": (200, [])}, parishsoft.ANOTHER),
    "the same twice": (
        {"organizations": (200, [organization(), organization()])},
        parishsoft.ANOTHER,
    ),
    "organizations of no shape": (
        {"organizations": (200, {"message": PRIVATE})},
        parishsoft.UNCLEAR,
    ),
    "organizations as a page": (
        {"organizations": (200, f"<html>{PRIVATE}</html>")},
        parishsoft.UNCLEAR,
    ),
    "organizations as nothing": ({"organizations": (200, "")}, parishsoft.UNCLEAR),
    "a refused key": ({"organizations": (401, PRIVATE)}, parishsoft.REFUSED),
    "no permission": ({"pages": [(403, PRIVATE)]}, parishsoft.NOT_ALLOWED),
    "too many requests": ({"pages": [(429, PRIVATE)]}, parishsoft.BUSY),
    "a fault of ParishSoft's": ({"pages": [(503, PRIVATE)]}, parishsoft.BUSY),
    "a redirect": ({"pages": [(302, PRIVATE)]}, parishsoft.UNCLEAR),
    "no such address": ({"pages": [(404, PRIVATE)]}, parishsoft.UNCLEAR),
    "a page of a proxy": (
        {"pages": [(200, f"<html>{PRIVATE}</html>")]},
        parishsoft.UNCLEAR,
    ),
    "an object": ({"pages": [(200, {"message": PRIVATE})]}, parishsoft.UNCLEAR),
    "a row that is none": ({"pages": [page([ONE, 5])]}, parishsoft.UNCLEAR),
    "no connection": (
        {"pages": [requests.ConnectionError(PRIVATE)]},
        "Sync couldn't reach ParishSoft. Check this server's connection.",
    ),
    "a list without its number": ({"pages": [(200, [ONE]), (200, [])]}, "whole"),
    "a number that is none": (  # in Python, True == 1
        {"pages": [page([ONE], totalRecords=True), page([])]},
        "whole",
    ),
    "no more than its first page": (
        {"pages": [page([ONE], totalRecords=3, pageNumber=1), page([])]},
        "whole",
    ),
    "a second page that fails": (
        {"pages": [page([ONE], totalRecords=3, pageNumber=1), (500, PRIVATE)]},
        parishsoft.BUSY,
    ),
    "the same page for ever": (
        {"pages": [page([ONE], totalRecords=3, pageNumber=1)]},
        "whole",
    ),
    "a row too many": ({"pages": [page([ONE], totalRecords=0)]}, "whole"),
    "an empty page": ({"pages": [(200, [])]}, parishsoft.UNCLEAR),
    "an empty list without its number": ({"pages": [page([])]}, parishsoft.UNCLEAR),
    "nothing": ({"pages": [(200, "")]}, parishsoft.UNCLEAR),
    "an empty list that says it has rows": (
        {"pages": [page([], totalRecords=3, pageNumber=1)]},
        "whole",
    ),
    "a row without an ID": ({"rows": broken_row(id=None)}, "whole"),
    "an ID in words": ({"rows": broken_row(id=PRIVATE)}, parishsoft.UNCLEAR),
    "an ID that is no number": ({"rows": broken_row(id="2")}, parishsoft.UNCLEAR),
    "an ID of zero": ({"rows": broken_row(id=0)}, parishsoft.UNCLEAR),
    "a row without a name": ({"rows": broken_row(name=None)}, parishsoft.UNCLEAR),
}


def give(service, wrong):
    """Let it answer so."""
    service.holds("ps_ministry", [ONE])
    if "rows" in wrong:
        service.holds("ps_ministry", wrong["rows"])
    service.pages = wrong.get("pages", service.pages)
    service.organizations = wrong.get("organizations", service.organizations)


@pytest.mark.parametrize("case", WRONG)
def test_a_wrong_answer_is_a_failure(service, case):
    """In Sync's words: never in ParishSoft's, which may name a person."""
    wrong, words = WRONG[case]
    give(service, wrong)
    with pytest.raises(Failed) as raised:
        every("ps_ministry")
    assert words in raised.value.words
    shown = "".join(traceback.format_exception(raised.value))
    assert PRIVATE not in shown and KEY not in shown
    assert "direct cause" not in shown and "During handling" not in shown
    for *_, request in service.asked:  # the key goes nowhere else
        assert request.url.startswith(f"{parishsoft.API}/")


@pytest.mark.parametrize("kind", KINDS)
def test_a_parish_may_have_none(service, kind):
    """ParishSoft then gives an empty list, which is no failure. But it isn't
    taken for the whole truth."""
    service.holds(kind, [])
    assert every(kind) == lookups.Answer({})
    answer = parishsoft.read(kind, KEY, OURS, {1}, time.monotonic() + 30)
    assert answer == lookups.Answer({}, unsure={1})


@pytest.mark.parametrize("content", ["", " ", "{}", "null", "<html></html>"])
def test_no_answer_is_no_empty_list(service, content):
    """Of family workgroups too, whose empty list says nothing else."""
    service.pages = [(200, content)]
    with pytest.raises(Failed, match="can't read"):
        every("ps_family_workgroup")


def test_answers_too_large_together_are_dropped(service, monkeypatch):
    """Not only one by itself: a list may have very many pages."""
    service.holds("ps_ministry", [row("ps_ministry", n) for n in range(1, 40)])
    assert len(every("ps_ministry").found) == 39
    monkeypatch.setattr(parishsoft, "MOST_BYTES", 2000)
    with pytest.raises(Failed, match="can't read"):
        every("ps_ministry")


def test_it_stops_at_the_end_of_its_time(service):
    """And says so, whatever the shared client makes of errors."""
    with pytest.raises(TimedOut):
        every("ps_ministry", seconds=-1)
    assert service.asked == []


def test_only_the_two_addresses_are_asked():
    """Neither a member nor a family can be read through this connection."""
    ends = time.monotonic() + 30
    with parishsoft.Session(ends, "ministry/type/list") as session:
        for path in ("members/search", "ministry/type/list/2", "families/search"):
            with pytest.raises(Failed):
                session.request("GET", f"{parishsoft.API}/{path}")


# ---- Through a lookup ------------------------------------------------------


@pytest.fixture
def ask(db, monkeypatch):
    """Run a picker's or Check now's lookup of ministries, in this thread."""
    monkeypatch.setattr(lookups, "_threads", 0)
    names.register(USES)
    time.sleep(0.001)  # they were there before the question
    CoreSettings.objects.create(pk=1, parishsoft_organization_id=OURS)

    def run(ids):
        """Ask, and return the lookup."""
        source = lookups.source_of("fake", "ps_ministry")
        lookup = lookups.Lookup("fake", "ps_ministry", source)
        lookups.run(lookup, ids, KEY)
        return lookup

    return run


USES = {Use("ps_ministry", 1), Use("ps_ministry", 2)}
BOTH = pytest.mark.parametrize("ids", [None, frozenset({1, 2})])


@BOTH
def test_nothing_is_asked_without_an_organization(ask, service, ids):
    """Nobody has confirmed one, or its confirmation went meanwhile."""
    CoreSettings.objects.update(parishsoft_organization_id=None)
    lookup = ask(ids)
    assert (lookup.state, lookup.words) == (lookups.FAILED, lookups.NO_ORGANIZATION)
    assert service.asked == []


@pytest.mark.parametrize("kind", KINDS)
def test_each_kind_can_be_looked_up(ask, service, kind):
    """A picker's list, and Check now, as ``lookups`` names their readers."""
    service.holds(kind, [row(kind, 1)])
    for ids in (None, frozenset({1})):
        source = lookups.source_of("fake", kind)
        about = "list" if ids is None else ""
        lookup = lookups.Lookup("fake", kind, source, about)
        lookups.run(lookup, ids, KEY)
        assert lookup.state == lookups.DONE, lookup.words


@BOTH
def test_what_the_whole_list_lacks_is_missing(ask, service, ids):
    """In a picker's lookup as in Check now's."""
    service.holds("ps_ministry", [ONE])
    assert ask(ids).state == lookups.DONE
    broken = references.broken(USES)
    assert broken.missing == {Use("ps_ministry", 2)} and not broken.unchecked
    assert references.name(Use("ps_ministry", 1)) == "Name 1"


@BOTH
@pytest.mark.parametrize("case", WRONG)
def test_a_wrong_answer_makes_nothing_missing(ask, service, case, ids):
    """Nor does it change a name, or count as a check."""
    service.holds("ps_ministry", [ONE, row("ps_ministry", 2)])
    assert ask(ids).state == lookups.DONE
    before = list(EntityName.objects.order_by("pk").values())
    assert {each["name"] for each in before} == {"Name 1", "Name 2"}
    give(service, WRONG[case][0])
    lookup = ask(ids)
    assert lookup.state == lookups.FAILED and lookup.words != lookups.BROKEN
    assert list(EntityName.objects.order_by("pk").values()) == before
    assert not references.broken(USES).missing


@BOTH
def test_an_empty_list_makes_nothing_missing(ask, service, ids):
    """It was answered, and the page says what it didn't make clear."""
    service.holds("ps_ministry", [ONE, row("ps_ministry", 2)])
    ask(ids)
    service.holds("ps_ministry", [])
    lookup = ask(ids)
    assert lookup.state == lookups.DONE
    assert not references.broken(USES).missing
    assert references.name(Use("ps_ministry", 2)) == "Name 2"
    if ids:
        assert lookup.words == "ParishSoft gave no clear answer about 2 ministries."


def test_the_log_has_nothing_of_an_answer(ask, service, caplog):
    """The shared client logs the organization's name, and what it asks."""
    service.holds("ps_ministry", [ONE], said=3)
    with caplog.at_level(logging.DEBUG):
        ask(None)
        loggers = {record.name for record in caplog.records}
        assert loggers == {lookups.__name__}
        assert PRIVATE not in caplog.text and KEY not in caplog.text
        logging.getLogger("parishkit.parishsoft").info("afterwards")
    assert "afterwards" in caplog.text


# ---- The organizations of a key, for Settings --------------------------------


def organizations(seconds=30):
    """What the key opens."""
    return parishsoft.organizations(KEY, time.monotonic() + seconds)


def test_the_organizations_of_a_key(service):
    """One request, and nothing but it."""
    service.organizations = (200, [organization(), organization(OTHER)])
    assert organizations() == {OURS: PRIVATE, OTHER: PRIVATE}
    assert [asked[:2] for asked in service.asked] == [
        ("POST", parishsoft.ORGANIZATIONS)
    ]


def test_the_client_takes_each_number_that_is_accepted(service):
    """And no larger one: a confirmed organization can always be asked for."""
    service.organizations = (200, [organization(1), organization(parishsoft.LARGEST)])
    found = organizations()
    assert list(found) == [1, parishsoft.LARGEST]
    with parishsoft.Session(time.monotonic() + 30, "unused") as session:
        for number in found:
            parishsoft.client_for(session, KEY, number)
        with pytest.raises(ConfigError):
            parishsoft.client_for(session, KEY, parishsoft.LARGEST + 1)


@pytest.mark.parametrize(
    "answer, said",
    [
        ((200, []), parishsoft.OPENS_NONE),
        ((200, ""), parishsoft.UNCLEAR),
        ((200, "<html>"), parishsoft.UNCLEAR),
        ((200, {"data": [1]}), parishsoft.UNCLEAR),
        ((200, [7]), parishsoft.UNCLEAR),
        ((200, [{"organizationID": 7}]), parishsoft.UNCLEAR),
        ((200, [organization("7")]), parishsoft.UNCLEAR),
        ((200, [organization(0)]), parishsoft.UNCLEAR),
        ((200, [organization(True)]), parishsoft.UNCLEAR),
        ((200, [organization(2**31)]), parishsoft.UNCLEAR),  # the client refuses it
        ((200, [organization(), organization()]), parishsoft.UNCLEAR),
        (
            (200, [{"organizationID": 7, "organizationReportName": " "}]),
            parishsoft.UNCLEAR,
        ),
        ((401, PRIVATE), parishsoft.REFUSED),
        ((403, PRIVATE), parishsoft.NOT_ALLOWED),
        ((503, PRIVATE), parishsoft.BUSY),
    ],
)
def test_an_answer_that_names_no_organization(service, answer, said):
    """Each is told in Sync's words, without ParishSoft's."""
    service.organizations = answer
    with pytest.raises(Failed) as caught:
        organizations()
    assert caught.value.words == said
    assert PRIVATE not in "".join(traceback.format_exception(caught.value))
