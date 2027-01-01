"""The shared loaders read every row, whatever page size ParishSoft uses (#2729).

Each loader runs against a fake that honours the page size it is asked for,
one that ignores it and one that caps it, and against one whose rows change
between pages. The rows must be the same each time: a loader that stops early
would make a sync tool remove the missing people from their groups.
"""

from __future__ import annotations

import inspect
import math
import re

import pytest
from test_parishsoft import Response

from parishkit import parishsoft
from parishkit.parishsoft import (
    ROW_TOTAL_FIELDS,
    ParishSoftAPIError,
    ParishSoftClient,
    ParishSoftConfig,
)
from parishkit.parishsoft_pagination import read_pages
from parishkit.parishsoft_source import (
    GET_CONTRACTS,
    MAXIMUM_LOAD_SHIFT_REREADS,
    POST_CONTRACTS,
    SHIFT_REREAD_POLICY,
)

BASE = "https://example/api"
GROUP = {5: {"id": 5, "name": "Group"}}
# Each paged loader as (endpoint, call, identities of what it returned).
LOADERS = {
    "families": (
        "families/search",
        lambda client: parishsoft.load_families(client, 7),
        list,
    ),
    "members": (
        "members/search",
        lambda client: parishsoft.load_members(client, 7),
        list,
    ),
    "contacts": (
        "members/contact/list",
        lambda client: parishsoft.load_member_contactinfos(client, 7),
        list,
    ),
    "family workgroups": (
        "families/workgroup/list",
        parishsoft.load_family_workgroups,
        list,
    ),
    "family workgroup roster": (
        "families/workgroup/5/list",
        lambda client: parishsoft.load_family_workgroup_memberships(client, GROUP),
        lambda found: [row.get("familyId") for row in found[5]["membership"]],
    ),
    "member workgroups": (
        "members/workgroup/lookup/list",
        parishsoft.load_member_workgroups,
        list,
    ),
    "member workgroup roster": (
        "members/workgroup/5/list",
        lambda client: parishsoft.load_member_workgroup_memberships(client, GROUP),
        lambda found: [row.get("memberId") for row in found[5]["membership"]],
    ),
    "ministries": ("ministry/type/list", parishsoft.load_ministry_types, list),
    "ministry roster": (
        "ministry/5/minister/list",
        lambda client: parishsoft.load_ministry_type_memberships(client, GROUP),
        lambda found: [row.get("memberId") for row in found[5]["membership"]],
    ),
    "pledges": (
        "offering/pledge/list",
        lambda client: parishsoft.load_pledges(client, {}),
        list,
    ),
    "contributions": (
        "offering/contributiondetail/list",
        lambda client: parishsoft.load_contribution_details(client, {}, {}),
        list,
    ),
}
# The contact list is the one collection ParishSoft gives no total for; the
# other bare lists give it on every row.
ENVELOPED = [
    name
    for name, (endpoint, _, _) in LOADERS.items()
    if name != "contacts" and endpoint not in ROW_TOTAL_FIELDS
]
# The lists that may hold one person twice; every other record has its own ID.
ROSTERS = [name for name in LOADERS if name.endswith("roster")]


def contract(endpoint):
    """The published paging contract, as the coherent client holds it."""
    if endpoint in POST_CONTRACTS:
        return POST_CONTRACTS[endpoint][0]
    return next(row[1] for row in GET_CONTRACTS if re.fullmatch(row[0], endpoint))


FAMILY = {"familyDUID", "familyId"}
MEMBER = {"memberDUID", "memberId"}


def record(identifier):
    """One row that serves as a record of any of the collections."""
    fields = ["workgroupDUID", "workgroupID", "id", "pledgeID", "contributionID"]
    return dict.fromkeys([*fields, *FAMILY, *MEMBER], identifier) | {
        "workgroupName": f"Group {identifier}",
        "name": f"Group {identifier}",
    }


def named(endpoint, row):
    """The row as ``endpoint`` sends it: a roster names its own kind only."""
    roster = re.fullmatch(r"(families|members|ministry)/.*\d/.*list", endpoint)
    others = (MEMBER if roster[1] == "families" else FAMILY) if roster else set()
    return {key: value for key, value in row.items() if key not in others}


class Server:
    """A Session standing in for ParishSoft's paged endpoints.

    ``size(asked)`` is the page size used for the size asked, which is None
    when the request did not use the published field name; names match without
    regard to case, as ParishSoft's do. ``edit(request, rows)`` changes the
    rows just before that request (from 1) is answered. ``paging(info,
    asked)`` may rewrite an envelope's ``pagingInfo``.
    """

    def __init__(self, count, size, *, edit=None, paging=None):
        self.headers = {}
        self.rows = [record(number) for number in range(1, count + 1)]
        self.size, self.edit, self.paging = size, edit, paging
        self.sent = []

    def get(self, url, *, params, timeout):
        return self.answer(url, params)

    def post(self, url, *, json, timeout):
        return self.answer(url, json)

    def answer(self, url, values):
        """One page in the endpoint's published shape."""
        self.sent.append(values)
        if self.edit is not None:
            self.edit(len(self.sent), self.rows)
        endpoint = url.removeprefix(BASE + "/")
        published = contract(endpoint)
        sent = {name.casefold(): value for name, value in values.items()}
        asked = sent.get(published.size_field.casefold())
        size = self.size(asked)
        number = sent[published.position_field.casefold()]
        rows = self.rows[(number - 1) * size : number * size]
        rows = [named(endpoint, row) for row in rows]
        total = len(self.rows)
        if published.envelope:
            info = {
                "totalRecords": total,
                "totalPages": math.ceil(total / size),
                "pageSize": size,
                "pageNumber": number,
            }
            if self.paging is not None:
                info = self.paging(info, asked)
            return Response({"data": rows, "pagingInfo": info})
        if published.total_field is not None:
            rows = [row | {published.total_field: total} for row in rows]
        return Response([dict(row) for row in rows])


SIZES = {
    "honours": lambda asked: asked or 50,
    "ignores": lambda asked: 50,
    "caps": lambda asked: min(asked or 50, 40),
}


@pytest.fixture(autouse=True)
def pauses(monkeypatch):
    """The pauses before rereads, recorded instead of waited for."""
    waited = []
    monkeypatch.setattr(parishsoft, "_pause", waited.append)
    return waited


def connect(tmp_path, server, **settings):
    """The tools' own client on a fake server."""
    return ParishSoftClient(
        ParishSoftConfig(
            api_key="key", cache_dir=tmp_path, api_base_url=BASE, **settings
        ),
        session=server,
    )


def load(tmp_path, name, server):
    """The identities one loader returns from ``server``."""
    _, call, identities = LOADERS[name]
    return identities(call(connect(tmp_path, server)))


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("name", LOADERS)
def test_every_row_is_read_at_any_page_size(tmp_path, name, size, pauses):
    """Short, exactly full and absent last pages all end with every row read."""
    for count in (0, 1, 499, 500, 1000, 1001):
        found = load(tmp_path / str(count), name, Server(count, SIZES[size]))
        assert found == list(range(1, count + 1)), count
    assert pauses == []


@pytest.mark.parametrize("name", ENVELOPED)
def test_a_page_count_for_the_size_asked_does_not_end_a_capped_read(tmp_path, name):
    """The total decides: 1,001 rows are not 3 pages when a page holds 40."""

    def asked_pages(info, asked):
        return info | {"totalPages": math.ceil(info["totalRecords"] / asked)}

    server = Server(1001, SIZES["caps"], paging=asked_pages)
    assert load(tmp_path, name, server) == list(range(1, 1002))


@pytest.mark.parametrize("name", ENVELOPED)
@pytest.mark.parametrize("left", [(), ("pageNumber", "totalPages")])
def test_without_a_total_pages_are_read_until_one_is_empty(tmp_path, name, left):
    """A missing total, or no paging information at all, never means done."""

    def without_total(info, asked):
        return {key: info[key] for key in left} or None

    server = Server(1000, SIZES["honours"], paging=without_total)
    assert load(tmp_path, name, server) == list(range(1, 1001))
    assert len(server.sent) == 3


@pytest.mark.parametrize("name", ENVELOPED)
@pytest.mark.parametrize("total", [0, 400, 500])
def test_a_total_that_counts_too_few_rows_is_an_error(tmp_path, name, total):
    """It does not cut the list short, and a total of 0 is a total."""

    def undercount(info, asked):
        return info | {"totalRecords": total}

    with pytest.raises(ParishSoftAPIError, match=f"00 rows .* a total of {total}, "):
        load(tmp_path, name, Server(1001, SIZES["honours"], paging=undercount))


@pytest.mark.parametrize("name", ENVELOPED)
def test_an_empty_list_may_call_its_page_number_0(tmp_path, name):
    """Only when its total is 0; a list with rows needs the page asked for."""

    def page_0(info, asked):
        return info | {"pageNumber": 0}

    server = Server(0, SIZES["honours"], paging=page_0)
    assert load(tmp_path / "empty", name, server) == []
    assert len(server.sent) == 1
    with pytest.raises(ParishSoftAPIError, match="page 0 came back for page 1"):
        load(tmp_path / "rows", name, Server(3, SIZES["honours"], paging=page_0))

    def no_rows(info, asked):
        return info | {"pageNumber": 0, "totalRecords": 3}

    with pytest.raises(ParishSoftAPIError, match="0 rows so far of a total of 3"):
        load(tmp_path / "lost", name, Server(0, SIZES["honours"], paging=no_rows))


@pytest.mark.parametrize("name", ENVELOPED)
def test_null_data_is_refused_even_with_a_total_of_0(tmp_path, name):
    """Null is not a list, as before; nothing is taken for an empty one."""
    server = Server(0, SIZES["honours"])
    answer = server.answer
    server.answer = lambda url, values: Response(
        answer(url, values).json() | {"data": None}
    )
    with pytest.raises(ParishSoftAPIError, match="unexpected page shape"):
        load(tmp_path, name, server)


def added(rows):
    rows.insert(0, record(2000))


def removed(rows):
    del rows[9]


def moved(rows):
    """Row 701 is edited and now sorts first; the total stays the same."""
    rows.insert(0, rows.pop(700))


CHANGES = {"added": added, "removed": removed, "moved": moved}


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize(
    "name,change",
    [
        (name, change)
        for name in LOADERS
        for change in CHANGES
        # With no total, a removal leaves no trace in the contact list.
        if (name, change) != ("contacts", "removed")
    ],
)
def test_rows_changed_between_pages_are_read_again(
    tmp_path, name, size, change, pauses
):
    """Nobody is lost when a row moves across the page being read."""

    def edit(request, rows):
        if request == 2:
            CHANGES[change](rows)

    server = Server(1001, SIZES[size], edit=edit)
    found = load(tmp_path, name, server)
    assert found == [row["id"] for row in server.rows]
    assert pauses == [2.0]


@pytest.mark.parametrize("name", LOADERS)
def test_a_list_that_keeps_moving_fails_and_is_not_cached(tmp_path, name, pauses):
    """Rows repeat in every read, never the same ones, and the total holds."""
    server = Server(
        1001, SIZES["honours"], edit=lambda request, rows: rows.insert(0, rows.pop())
    )
    with pytest.raises(ParishSoftAPIError, match="probably changed .* try again later"):
        load(tmp_path, name, server)
    assert pauses == [2.0, 5.0, 10.0]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", LOADERS)
def test_a_record_on_two_pages_in_every_read(tmp_path, name, pauses):
    """Two equal reads accept a roster's genuine double, and nothing else."""
    server = Server(1001, SIZES["honours"])
    server.rows[700] = record(3)
    if name in ROSTERS:
        assert load(tmp_path, name, server) == [row["id"] for row in server.rows]
        assert len(server.sent) == 2 * 3
        assert pauses == [2.0]
    else:
        with pytest.raises(ParishSoftAPIError, match="1 rows of page 2 had already"):
            load(tmp_path, name, server)
        assert pauses == [2.0, 5.0, 10.0]


@pytest.mark.parametrize("name", ROSTERS)
def test_a_double_does_not_hide_a_row_that_moved(tmp_path, name, pauses):
    """The first read repeats two people; the next two agree on the one."""

    def edit(request, rows):
        if request == 2:
            moved(rows)

    server = Server(1001, SIZES["honours"], edit=edit)
    server.rows[800] = record(3)
    assert load(tmp_path, name, server) == [row["id"] for row in server.rows]
    assert pauses == [2.0, 5.0]


@pytest.mark.parametrize("name", ROSTERS)
def test_a_double_passes_when_every_read_has_another_order(tmp_path, name, pauses):
    """Rows that tie may swap places each time, and nobody is missing."""

    def edit(request, rows):
        if request % 3 == 1:  # The first page of each read.
            rows[request], rows[900] = rows[900], rows[request]

    server = Server(1001, SIZES["honours"], edit=edit)
    server.rows[700] = record(3) | {"role": "a second one"}
    people = sorted(row["id"] for row in server.rows)
    assert sorted(load(tmp_path, name, server)) == people
    assert pauses == [2.0]


@pytest.mark.parametrize("hidden", [(5001, 5002), (3, 4)])
@pytest.mark.parametrize("name", ROSTERS)
def test_a_double_needs_two_reads_of_the_same_people(tmp_path, name, hidden, pauses):
    """Another person, or another number of rows for one, is another list."""

    def edit(request, rows):
        rows[800] = record(hidden[request > 3])

    server = Server(1001, SIZES["honours"], edit=edit)
    server.rows[700] = record(3)
    assert load(tmp_path, name, server) == [row["id"] for row in server.rows]
    assert server.rows[800]["id"] == hidden[1]
    assert pauses == [2.0, 5.0]


@pytest.mark.parametrize("name", [name for name in LOADERS if name not in ROSTERS])
def test_rows_without_their_id_are_an_error_at_once(tmp_path, name, pauses):
    """Absent or null, it is no repeat; the error holds no row's content."""
    endpoint = LOADERS[name][0]
    field = parishsoft.UNIQUE_IDS[endpoint]
    server = Server(1001, SIZES["honours"])
    del server.rows[600][field]
    server.rows[700][field] = None
    with pytest.raises(ParishSoftAPIError) as error:
        load(tmp_path, name, server)
    assert str(error.value).endswith(
        f"on {endpoint}: HTTP 200: 2 of the 500 rows on page 2 have no {field}; "
        "trying again will not help"
    )
    assert len(server.sent) == 2 and pauses == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", ROSTERS)
def test_a_roster_keeps_its_rows_that_name_nobody(tmp_path, name):
    """The loaders link them to nobody, as before."""
    server = Server(1001, SIZES["honours"])
    for index in (10, 700):
        for field in FAMILY | MEMBER:
            del server.rows[index][field]
    found = load(tmp_path, name, server)
    assert found == [row.get("memberId") for row in server.rows]
    assert found.count(None) == 2


@pytest.mark.parametrize("name", ROSTERS)
def test_someone_edited_onto_a_later_page_hides_nobody(tmp_path, name):
    """Their two rows differ, so the person is compared and not the row."""

    def edit(request, rows):
        if request == 2:
            rows.insert(900, rows.pop(0) | {"email": "new@example.org"})

    server = Server(1001, SIZES["honours"], edit=edit)
    assert load(tmp_path, name, server) == [row["id"] for row in server.rows]


@pytest.mark.parametrize("name", LOADERS)
def test_a_repeat_within_one_page_needs_no_second_read(tmp_path, name, pauses):
    """One answer cannot have moved against itself."""
    server = Server(20, SIZES["honours"])
    server.rows[10] = record(3)
    assert set(load(tmp_path, name, server)) == {row["id"] for row in server.rows}
    assert pauses == []


def test_one_client_rereads_a_bounded_number_of_times(tmp_path):
    """Lists that all change once use up ten rereads; the next one fails.

    A roster's double can still be confirmed after that.
    """
    server = Server(1001, SIZES["honours"])
    client = connect(tmp_path, server, cache_enabled=False)

    def edit(request, rows):
        if request % 5 == 2:  # Two requests to fail, three to read it whole.
            added(rows)
            rows[0]["id"] = 5000 + request

    server.edit = edit
    for _ in range(parishsoft.MAXIMUM_REREADS):
        parishsoft.load_ministry_types(client)
    with pytest.raises(ParishSoftAPIError, match="last of 1 unusable reads"):
        parishsoft.load_ministry_types(client)
    server.edit = None
    server.rows = [record(number) for number in range(1, 1002)]
    server.rows[700] = record(3)
    found = parishsoft.load_member_workgroup_memberships(client, GROUP)
    assert len(found[5]["membership"]) == 1001


def test_reading_a_double_twice_uses_up_no_reread(tmp_path):
    """A parish with many doubles keeps its rereads for lists that change."""
    server = Server(1001, SIZES["honours"])
    client = connect(tmp_path, server, cache_enabled=False)
    server.rows[700] = record(3)
    for _ in range(parishsoft.MAXIMUM_REREADS + 1):
        parishsoft.load_member_workgroup_memberships(client, GROUP)
    server.rows = [record(number) for number in range(1, 1002)]
    start = len(server.sent)

    def edit(request, rows):
        if request == start + 2:
            added(rows)

    server.edit = edit
    assert len(parishsoft.load_ministry_types(client)) == 1002


@pytest.mark.parametrize("name", ["contacts", *ENVELOPED])
def test_a_list_without_an_end_is_an_error(tmp_path, name, monkeypatch, pauses):
    """New rows for ever, and no total: stop at the page limit, with no list."""
    monkeypatch.setattr(parishsoft, "MAXIMUM_PAGES", 5)
    server = Server(
        100,
        SIZES["ignores"],
        edit=lambda request, rows: rows.extend(
            [record(number) for number in range(len(rows) + 1, len(rows) + 51)]
        ),
        paging=lambda info, asked: None,
    )
    with pytest.raises(ParishSoftAPIError, match="did not end after 5 pages and 250"):
        load(tmp_path, name, server)
    assert len(server.sent) == 5 and pauses == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("paging", ["with", "without"])
@pytest.mark.parametrize("name", LOADERS)
def test_a_server_that_repeats_its_first_page_is_refused(
    tmp_path, name, paging, monkeypatch
):
    """The same page over and over is an error, never an endless read."""
    monkeypatch.setattr(parishsoft, "MAXIMUM_PAGES", 5)
    hide = None if paging == "with" else lambda info, asked: None
    server = Server(200, SIZES["ignores"], paging=hide)
    answer = server.answer
    position = contract(LOADERS[name][0]).position_field.casefold()

    def first_page(url, values):
        first = {key: 1 for key in values if key.casefold() == position}
        return answer(url, values | first)

    server.answer = first_page
    with pytest.raises(ParishSoftAPIError):
        load(tmp_path, name, server)
    assert len(server.sent) <= 8


def test_the_error_says_what_is_wrong_and_whether_to_try_again(tmp_path):
    """The list, its total, the rows received, and a fault that will not pass."""

    def overcount(info, asked):
        return info | {"totalRecords": 9}

    server = Server(3, SIZES["honours"], paging=overcount)
    with pytest.raises(ParishSoftAPIError) as error:
        load(tmp_path, "member workgroup roster", server)
    assert str(error.value).endswith(
        "on members/workgroup/5/list: HTTP 200: the list cannot be read whole: "
        "3 rows came back of a total of 9, the same in each of 4 reads; "
        "trying again will not help"
    )
    # Different counts in each read are a change, which may pass.
    server.rows = [record(number) for number in range(1, 9)]
    server.edit = lambda request, rows: rows.pop()
    with pytest.raises(ParishSoftAPIError, match="1 rows came back .* try again later"):
        load(tmp_path, "member workgroup roster", server)


@pytest.mark.parametrize("name", LOADERS)
def test_each_loader_asks_for_its_page_size_by_the_published_name(tmp_path, name):
    """A server that honours the size gets it, and needs the fewest requests."""
    server = Server(1001, SIZES["honours"])
    load(tmp_path, name, server)
    published = contract(LOADERS[name][0])
    wanted = {published.size_field.casefold(), published.position_field.casefold()}
    for request, values in enumerate(server.sent, 1):
        paging = {key.casefold(): value for key, value in values.items()}
        paging.pop("organizationids", None)
        assert paging.keys() == wanted
        assert paging[published.size_field.casefold()] == 500
        assert paging[published.position_field.casefold()] == request
    # A bare list also takes one request to find the empty page after the last.
    assert len(server.sent) == 3 + (not published.envelope)


def test_the_rules_match_the_strict_clients():
    """Totals, IDs, rereads and the page limit follow Stewardship's client."""
    endpoints = {endpoint for endpoint, _, _ in LOADERS.values()}
    published = {name: contract(name) for name in endpoints}
    assert {
        name: found.total_field
        for name, found in published.items()
        if found.total_field is not None and not found.envelope
    } == ROW_TOTAL_FIELDS
    strict = {name: found[1] for name, found in POST_CONTRACTS.items()} | {
        name: found[2]
        for name in endpoints
        for found in GET_CONTRACTS
        if re.fullmatch(found[0], name)
    }
    rosters = {LOADERS[name][0] for name in ROSTERS}
    assert {
        name: field for name, field in strict.items() if name not in rosters
    } == parishsoft.UNIQUE_IDS
    limits = inspect.signature(read_pages).parameters
    assert limits["maximum_pages"].default == parishsoft.MAXIMUM_PAGES == 2000
    assert limits["page_size"].default == parishsoft.PAGE_SIZE == 500
    assert parishsoft.REREAD_POLICY == SHIFT_REREAD_POLICY
    assert parishsoft.MAXIMUM_REREADS == MAXIMUM_LOAD_SHIFT_REREADS
