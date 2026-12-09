"""Coherent shared-loader contract tests using wholly synthetic provider responses."""

import json
import logging
import time

import pytest
from test_parishsoft import Session

from parishkit import parishsoft_source
from parishkit.parishsoft import ParishSoftConfig, load_families_and_members
from parishkit.parishsoft_pagination import (
    IncompleteSourceCollection,
    ShiftedSourceScan,
    SourceLoadBudgetExceeded,
)
from parishkit.parishsoft_source import (
    MAXIMUM_ORGANIZATION_NAME,
    CoherentParishSoftClient,
    organization_name,
    organization_records,
)
from parishkit.parishsoft_transport import ExactSourceResponse


def response(value):
    """Use the actual strict JSON decoder without making any network request."""
    result = ExactSourceResponse()
    result.status_code, result.url, result.encoding = (
        200,
        "https://example.invalid",
        "utf-8",
    )
    result._content = json.dumps(value).encode()
    result._content_consumed = True
    return result


def source(tmp_path, values=(), **options):
    """Start with one exact synthetic organization and no other inherited authority."""
    return CoherentParishSoftClient(
        ParishSoftConfig(api_key="SYNTHETIC", cache_dir=tmp_path / "unused-cache"),
        organization_id=5,
        session=Session([response(value) for value in values]),
        **options,
    )


def initialized(tmp_path, values=(), **options):
    """Validation is real client logic; only the HTTP Session is replaced."""
    client = source(tmp_path, [[{"organizationID": 5}], *values], **options)
    assert client.validate_organization() == 5
    return client


def family(identifier=1, *, total=1, row=1):
    """Include the documented matching-total/row ordinal fields."""
    return {"familyDUID": identifier, "totalResults": total, "rowNumber": row}


def member(identifier=1, *, total=1, row=1):
    """A member search row uses different count and ordinal field names."""
    return {"memberDUID": identifier, "recordCount": total, "rowNum": row}


def page(rows, *, position=1, size=500, total=None):
    """Create a complete published paging envelope with no permissive defaults."""
    total = len(rows) if total is None else total
    return {
        "data": rows,
        "pagingInfo": {
            "pageNumber": position,
            "pageSize": size,
            "totalRecords": total,
            "totalPages": (total + size - 1) // size,
        },
    }


def test_family_search_uses_actual_wire_names_and_disables_all_cache(tmp_path):
    """Shared loader options cannot send obsolete Limit/PageNumber spellings."""
    client = initialized(tmp_path, [[family()], []])
    assert client.post_paginated(
        "families/search",
        {"organizationIDs": [5]},
        offset_name="PageNumber",
        offset_type="page",
    ) == [family()]
    calls = [call[2]["json"] for call in client.session.calls[1:]]
    assert calls == [
        {"organizationIDs": [5], "pageSize": 500, "pageNumber": 1},
        {"organizationIDs": [5], "pageSize": 500, "pageNumber": 2},
    ]
    assert not client.config.cache_enabled
    assert not client.config.cache_dir.exists()


@pytest.mark.parametrize(
    "endpoint,rows,size_name,position_name",
    [
        ("members/search", [member()], "maximumRows", "startRowIndex"),
        ("members/contact/list", [{"memberDUID": 1}], "limit", "offset"),
    ],
)
def test_zero_origin_searches_probe_without_skipping_first_record(
    tmp_path, endpoint, rows, size_name, position_name
):
    """Documented default-zero fields do not inherit the legacy one-origin loop."""
    client = initialized(tmp_path, [rows, []])
    assert client.post_paginated(endpoint, offset_type="page") == rows
    assert [call[2]["json"] for call in client.session.calls[1:]] == [
        {"organizationIDs": [5], size_name: 500, position_name: position}
        for position in (0, 1)
    ]


@pytest.mark.parametrize(
    "endpoint,row",
    [
        ("families/workgroup/4/list", {"familyId": 1}),
        ("members/workgroup/lookup/list", {"id": 1}),
        ("members/workgroup/4/list", {"memberId": 1}),
        ("ministry/type/list", {"id": 1}),
        ("offering/pledge/list", {"pledgeID": 1}),
        ("offering/contributiondetail/list", {"contributionID": 1}),
    ],
)
def test_get_collections_use_exact_envelope_and_identity_contract(
    tmp_path, endpoint, row
):
    """Default legacy parameter names cannot undermine envelope completeness."""
    client = initialized(tmp_path, [page([row])])
    assert client.get_paginated(endpoint, offset_name="PageNumber") == [row]
    parameters = client.session.calls[-1][2]["params"]
    assert parameters["PageSize"] == 500 and parameters["PageNumber"] == 1
    assert "Limit" not in parameters
    if endpoint in {"ministry/type/list", "members/workgroup/lookup/list"}:
        assert parameters["organizationId"] == 5


def test_family_workgroup_array_requires_its_own_total_and_ordinal(tmp_path):
    """An array endpoint is not falsely treated as a paging envelope."""
    row = {"workgroupDUID": 9, "recordCount": 1, "rowNum": 1}
    client = initialized(tmp_path, [[row], []])
    assert client.get_paginated("families/workgroup/list") == [row]


@pytest.mark.parametrize("identifier", [None, True, "1", 0, 2**31])
def test_invalid_primary_identity_cannot_be_coerced_or_overwritten(
    tmp_path, identifier
):
    """Provider DTO primary identities must be actual positive int32 values."""
    client = initialized(tmp_path, [[family(identifier)]])
    with pytest.raises(IncompleteSourceCollection):
        client.post_paginated("families/search")


@pytest.mark.parametrize(
    "endpoint,key",
    [("families/group/lookup/list", "famGroupID"), ("offering/5/funds", "fundId")],
)
def test_whole_lookup_duplicates_are_rejected_before_dictionary_indexing(
    tmp_path, endpoint, key
):
    """Non-paged lookups receive the same unique-identity protection."""
    client = initialized(tmp_path, [[{key: 1}, {key: 1}]])
    with pytest.raises(IncompleteSourceCollection, match="repeats"):
        client.get(endpoint)


def test_ministry_roster_identity_includes_role_event_and_start_date(tmp_path):
    """Multiple valid memberships for one Member are not mistaken for duplicates."""
    rows = [
        {
            "memberId": 1,
            "ministryTypeId": 5,
            "ministryRoleId": role,
            "ministryEventId": 7,
            "startDate": "2025-01-01",
        }
        for role in (1, 2)
    ]
    client = initialized(tmp_path, [page(rows)])
    assert client.get_paginated("ministry/5/minister/list") == rows


@pytest.mark.parametrize(
    "row",
    [
        {"memberId": True},
        {"memberId": 1, "ministryRoleId": True},
        {"memberId": 1, "startDate": []},
    ],
)
def test_invalid_roster_identity_fails_closed(tmp_path, row):
    """Malformed role/event/date identity cannot disappear during roster indexing."""
    client = initialized(tmp_path, [page([row])])
    with pytest.raises(IncompleteSourceCollection):
        client.get_paginated("ministry/5/minister/list")


def test_unvalidated_client_cannot_read_any_scoped_collection(tmp_path):
    """A configured ID is not proof that the source API key belongs to that tenant."""
    client = source(tmp_path)
    for read in (
        lambda: client.get("families/group/lookup/list"),
        lambda: client.get_paginated("ministry/type/list"),
        lambda: client.post_paginated("families/search"),
        lambda: client.post_uncached("families/search"),
    ):
        with pytest.raises(IncompleteSourceCollection, match="not been validated"):
            read()
    assert not client.session.calls


@pytest.mark.parametrize(
    "endpoint,parameters",
    [
        ("offering/pledge/list", {"OrganizationID": 6}),
        ("offering/pledge/list", {"organizationId": 5}),
        ("offering/contributiondetail/list", {"OrganizationId": "5"}),
        ("ministry/type/list", {"organizationId": 6}),
        ("ministry/type/list", {"OrganizationId": 5}),
        ("families/workgroup/4/list", {"organizationId": 5}),
    ],
)
def test_ambiguous_or_wrong_tenant_query_cannot_be_silently_overridden(
    tmp_path, endpoint, parameters
):
    """Canonical tenant binding cannot coexist with another provider query alias."""
    client = initialized(tmp_path)
    with pytest.raises(IncompleteSourceCollection, match="tenant"):
        client.get_paginated(endpoint, parameters)
    assert len(client.session.calls) == 1


def test_nonstring_query_keys_are_rejected_before_transport(tmp_path):
    """Malformed internal options have a static error, not an incidental exception."""
    client = initialized(tmp_path)
    with pytest.raises(ValueError, match="mapping"):
        client.get_paginated("ministry/type/list", {1: "PRIVATE"})
    assert len(client.session.calls) == 1


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{"organizationID": 6}],
        # A key may reach several organizations (#1554), but never the
        # configured one twice, nor one malformed record among them.
        [{"organizationID": 5}, {"organizationID": 5}],
        [{"organizationID": 5}, {"organizationID": "6"}],
        [{"organizationID": 6}, {"organizationID": 7}],
        [{"organizationID": True}],
    ],
)
def test_organization_guard_is_exact_and_not_a_cache_shortcut(tmp_path, rows):
    """Another/ambiguous tenant invalidates even a previously successful guard."""
    client = initialized(tmp_path, [rows])
    with pytest.raises(IncompleteSourceCollection):
        client.validate_organization()
    assert client._organization_id is None
    assert len(client.session.calls) == 2


def test_wrong_tenant_or_caller_paging_filters_are_rejected_before_http(tmp_path):
    """Caller-supplied pagination cannot shadow the validated scan contract."""
    client = initialized(tmp_path)
    with pytest.raises(IncompleteSourceCollection):
        client.post_paginated("families/search", {"organizationIDs": [6]})
    with pytest.raises(IncompleteSourceCollection):
        client.get("offering/6/funds")
    with pytest.raises(ValueError):
        client.post_paginated("families/search", {"PAGEsize": 2})
    with pytest.raises(ValueError):
        client.get_paginated("ministry/type/list", unsafe_option=True)
    with pytest.raises(IncompleteSourceCollection):
        client.get_paginated("unknown/list")
    assert len(client.session.calls) == 1


def test_aggregate_request_byte_and_time_bounds_are_not_partial_success(tmp_path):
    """Many individually small pages still cannot accumulate unbounded data."""
    client = initialized(tmp_path, maximum_requests=1)
    with pytest.raises(IncompleteSourceCollection, match="request bound") as error:
        client.post_paginated("families/search")
    assert not isinstance(error.value, SourceLoadBudgetExceeded)
    assert len(client.session.calls) == 1
    client = source(tmp_path, [[{"organizationID": 5}]], maximum_bytes=1)
    with pytest.raises(IncompleteSourceCollection, match="byte bound") as error:
        client.validate_organization()
    assert not isinstance(error.value, SourceLoadBudgetExceeded)
    # Only running out of time is a slow provider rather than bad data (#387).
    client = initialized(tmp_path)
    client.deadline = 0
    with pytest.raises(SourceLoadBudgetExceeded, match="time bound") as error:
        client.get("families/group/lookup/list")
    # It carries the bound and how long the load ran, for the timeout log
    # (#834): started at deadline - maximum_seconds, so well past 900 here.
    assert error.value.limit_seconds == 900
    assert type(error.value.elapsed_seconds) is int
    assert error.value.elapsed_seconds >= 900


def test_shared_full_loader_uses_coherent_contracts_and_retains_inactive_source(
    tmp_path,
):
    """Exercise the existing aggregation path with the opt-in strict source client."""
    family_row = family() | {
        "familyParticipationStatus": "Inactive",
        "lastName": "Example",
    }
    member_row = member() | {
        "familyDUID": 1,
        "firstName": "Example",
        "memberStatus": "Inactive",
    }
    client = source(
        tmp_path,
        [
            [{"organizationID": 5}],
            [family_row],
            [],
            [],
            [member_row],
            [],
            [],
            [{"memberDUID": 1}],
            [],
            page([]),
            page([]),
        ],
    )
    corpus = load_families_and_members(
        client,
        active_only=False,
        parishioners_only=False,
        include_deceased=True,
    )
    assert set(corpus.families) == {1} and set(corpus.members) == {1}
    assert corpus.members[1]["py family"] is corpus.families[1]
    assert not corpus.funds and not corpus.pledges and not corpus.contributions
    assert not client.session.responses


@pytest.mark.parametrize("retain_empty", [False, True])
def test_source_load_can_retain_empty_families_without_changing_tool_defaults(
    tmp_path, retain_empty
):
    """An inactive empty household must remain observable to source reconciliation."""
    family_rows = [
        family(identifier, total=2, row=identifier) | {"lastName": "Example"}
        for identifier in (1, 2)
    ]
    member_row = member() | {"familyDUID": 1, "firstName": "Example"}
    client = source(
        tmp_path,
        [
            [{"organizationID": 5}],
            family_rows,
            [],
            [],
            [member_row],
            [],
            [],
            [],
            [],
            page([]),
            page([]),
        ],
    )
    corpus = load_families_and_members(
        client,
        active_only=False,
        parishioners_only=False,
        include_deceased=True,
        retain_empty_families=retain_empty,
    )
    assert set(corpus.families) == ({1, 2} if retain_empty else {1})
    if retain_empty:
        assert corpus.families[2]["py members"] == []


@pytest.mark.parametrize(
    "value,expected",
    [
        ("St. Example Parish", "St. Example Parish"),
        ("  St.\tExample\n\n Parish  ", "St. Example Parish"),
        ("St.\x00 Exa\x7fmple", "St. Example"),
        ("   ", None),
        ("\x01\x02", None),
        (None, None),
        (1234, None),
        ("x" * 300, "x" * MAXIMUM_ORGANIZATION_NAME),
    ],
)
def test_organization_name_is_cleaned_display_text(value, expected):
    """Trimmed, single-spaced, without controls, at most 200 characters (#1554)."""
    assert organization_name(value) == expected


def test_organization_records_are_bounded_and_may_be_empty_for_the_lookup():
    """The load needs at least one; the setup lookup reports none itself."""
    rows = [{"organizationID": 2}, {"organizationID": 1}]
    assert organization_records(rows) == [(2, rows[0]), (1, rows[1])]
    assert organization_records([], allow_empty=True) == []
    for bad in ([], {}, [{"organizationID": 1}, {"organizationID": 1}], [[]]):
        with pytest.raises(IncompleteSourceCollection):
            organization_records(bad)


def test_every_paged_endpoint_names_its_collection():
    """Each POST contract and GET pattern has a closed collection name (#2911)."""
    from parishkit.parishsoft_pagination import SOURCE_COLLECTIONS
    from parishkit.parishsoft_source import (
        COLLECTIONS,
        GET_CONTRACTS,
        POST_CONTRACTS,
        collection_name,
    )

    patterns = [pattern for pattern, _name in COLLECTIONS]
    assert set(patterns) == set(POST_CONTRACTS) | {
        pattern for pattern, _contract, _identity in GET_CONTRACTS
    }
    assert {name for _pattern, name in COLLECTIONS} == SOURCE_COLLECTIONS
    assert collection_name("ministry/12/minister/list") == "ministry_roster"
    assert collection_name("families/workgroup/7/list") == (
        "family_workgroup_memberships"
    )
    assert collection_name("organizations/search") is None


@pytest.mark.parametrize(
    ("method", "endpoint", "pages", "collection"),
    [
        (
            "post",
            "families/search",
            [[family(1, total=2)], [family(2, total=3, row=2)]],
            "families",
        ),
        (
            "post",
            "members/search",
            [[member(1, total=1)], [member(1, total=2)]],
            "members",
        ),
        (
            "get",
            "offering/contributiondetail/list",
            [
                page([{"contributionID": 1}], size=1, total=2),
                page([{"contributionID": 2}], position=2, size=1, total=3),
            ],
            "contributions",
        ),
        (
            "get",
            "ministry/4/minister/list",
            [
                page([{"memberId": 1}], size=1, total=2),
                page([{"memberId": 1}], position=2, size=1, total=2),
            ],
            "ministry_roster",
        ),
    ],
)
def test_a_shifted_read_is_stamped_with_its_collection(
    tmp_path, pauses, method, endpoint, pages, collection
):
    """The client names the collection a shifted scan was reading (#2911).

    The scan shifts on its first read and on each of its 3 re-reads
    (#2910), so the last scan's own error is raised, stamped, and every
    re-read report carries the same check and collection.
    """
    client, reports = reporting(tmp_path, pages * 4)
    read = client.post_paginated if method == "post" else client.get_paginated
    options = {"limit": 1} if method == "get" else {}
    with pytest.raises(ShiftedSourceScan) as raised:
        read(endpoint, **options)
    assert raised.value.collection == collection
    assert raised.value.check is not None
    shifted = (raised.value.check, collection)
    assert reports == [
        *[(*shifted, n, 3) for n in (1, 2, 3)],
        (*shifted, 3, 3, {"stop": "collection_cap"}),
    ]


# A Family search whose total moves between its two pages (#2910), and a
# clean, complete scan of the same collection.
SHIFTED_FAMILIES = [[family(1, total=2)], [family(2, total=3, row=2)]]
# The check word and collection its re-read reports carry (#2911).
FAMILIES_SHIFTED = ("total_changed", "families")
CLEAN_FAMILIES = [
    [family(1, total=2) | {"lastName": "Clean"}, family(2, total=2, row=2)],
    [],
]


@pytest.fixture
def pauses(monkeypatch):
    """Record each re-read's pause instead of sleeping."""
    waited = []
    monkeypatch.setattr(parishsoft_source, "_pause", waited.append)
    return waited


def reporting(tmp_path, values, **options):
    """An initialized client whose re-read reports are recorded in order.

    A re-read is recorded as (check, collection, n, m); a stop as (check,
    collection, re-reads made, m, its stop keywords).
    """
    reports = []
    client = initialized(
        tmp_path,
        values,
        on_shift_reread=lambda *report, **stopped: reports.append(
            (*report, stopped) if stopped else report
        ),
        **options,
    )
    return client, reports


def size(values):
    """The bytes the fake Session's responses for ``values`` count."""
    return sum(len(json.dumps(value).encode()) for value in values)


def family_positions(client):
    """The ``pageNumber`` of every Family search request, in order."""
    return [call[2]["json"]["pageNumber"] for call in client.session.calls[1:]]


@pytest.mark.parametrize("shifts", [1, 2])
def test_a_shifted_collection_is_read_again_whole_from_its_first_page(
    tmp_path, pauses, shifts
):
    """#2910: only a clean, complete re-read is kept; a shifted scan never is."""
    client, reports = reporting(tmp_path, [*SHIFTED_FAMILIES * shifts, *CLEAN_FAMILIES])
    assert client.post_paginated("families/search") == CLEAN_FAMILIES[0]
    # Every scan starts again at page 1; nothing resumes mid-collection.
    assert family_positions(client) == [1, 2] * (shifts + 1)
    assert reports == [(*FAMILIES_SHIFTED, n, 3) for n in range(1, shifts + 1)]
    assert pauses == [2.0, 5.0][:shifts]
    assert client.shift_rereads == {"families": shifts}
    assert not client.session.responses


def test_a_clean_first_read_makes_no_extra_request(tmp_path, pauses):
    """No shift, no re-read: the request count is the collection's pages."""
    client, reports = reporting(tmp_path, CLEAN_FAMILIES)
    assert client.post_paginated("families/search") == CLEAN_FAMILIES[0]
    assert client.request_count == 1 + len(CLEAN_FAMILIES)
    assert reports == pauses == [] and client.shift_rereads == {}


def test_a_collection_that_keeps_shifting_raises_after_three_rereads(tmp_path, pauses):
    """The scan's own error ends the read, so the refresh's retries apply.

    The request bound for one collection is its pages times four (one read
    and three re-reads).
    """
    client, reports = reporting(tmp_path, SHIFTED_FAMILIES * 4)
    with pytest.raises(ShiftedSourceScan, match="total changed"):
        client.post_paginated("families/search")
    assert client.request_count == 1 + 4 * len(SHIFTED_FAMILIES)
    assert reports == [
        *[(*FAMILIES_SHIFTED, n, 3) for n in (1, 2, 3)],
        (*FAMILIES_SHIFTED, 3, 3, {"stop": "collection_cap"}),
    ]
    assert pauses == [2.0, 5.0, 10.0]
    assert client.shift_rereads == {"families": 3}


def test_a_shifted_zero_origin_search_probes_again(tmp_path, pauses):
    """A total that moves between the two probes restarts from the probe."""
    client, reports = reporting(
        tmp_path,
        [[member(1, total=2)], [member(2, total=3, row=2)], [member()], []],
    )
    assert client.post_paginated("members/search") == [member()]
    assert [call[2]["json"]["startRowIndex"] for call in client.session.calls[1:]] == [
        0,
        1,
        0,
        1,
    ]
    assert reports == [("total_changed", "members", 1, 3)]


def test_other_failures_are_never_read_again(tmp_path, pauses):
    """Malformed data fails at once, with no report and no pause."""
    client, reports = reporting(tmp_path, [[{"familyDUID": 1}]])
    with pytest.raises(IncompleteSourceCollection, match="total is unavailable"):
        client.post_paginated("families/search")
    assert client.request_count == 2
    assert reports == pauses == []


def test_a_reread_that_would_pass_the_request_bound_is_not_started(tmp_path, pauses):
    """The retryable shift is raised, not the never-retried request bound.

    One more read is costed as the shifted scan's own 2 requests: with 3
    made (the organization and the scan), a bound of 4 cannot fit it.
    """
    client, reports = reporting(
        tmp_path, [*SHIFTED_FAMILIES, *CLEAN_FAMILIES], maximum_requests=4
    )
    with pytest.raises(ShiftedSourceScan):
        client.post_paginated("families/search")
    assert client.request_count == 3
    assert reports == [(*FAMILIES_SHIFTED, 0, 3, {"stop": "requests"})]
    assert pauses == [] and client.shift_rereads == {}
    # A bound that fits the estimate re-reads; the bound itself still applies
    # to a re-read that turns out longer than the shifted scan.
    longer = [[family(1, total=2)], [family(2, total=2, row=2)], []]
    client, reports = reporting(
        tmp_path, [*SHIFTED_FAMILIES, *longer], maximum_requests=5
    )
    with pytest.raises(IncompleteSourceCollection, match="request bound") as error:
        client.post_paginated("families/search")
    assert not isinstance(error.value, ShiftedSourceScan)
    assert reports == [(*FAMILIES_SHIFTED, 1, 3)]


def test_a_reread_that_would_pass_the_byte_bound_is_not_started(tmp_path, pauses):
    """One more read is costed as the shifted scan's bytes (#2910)."""
    organization = size([[{"organizationID": 5}]])
    scan = size(SHIFTED_FAMILIES)
    client, reports = reporting(
        tmp_path,
        [*SHIFTED_FAMILIES, *SHIFTED_FAMILIES],
        maximum_bytes=organization + 2 * scan - 1,
    )
    with pytest.raises(ShiftedSourceScan):
        client.post_paginated("families/search")
    assert reports == [(*FAMILIES_SHIFTED, 0, 3, {"stop": "bytes"})]
    assert pauses == [] and client.request_count == 3
    # One byte more fits the estimate, so the collection is read again.
    client, reports = reporting(
        tmp_path,
        [*SHIFTED_FAMILIES, *SHIFTED_FAMILIES],
        maximum_bytes=organization + 2 * scan,
    )
    with pytest.raises(ShiftedSourceScan):
        client.post_paginated("families/search")
    assert reports == [
        (*FAMILIES_SHIFTED, 1, 3),
        (*FAMILIES_SHIFTED, 1, 3, {"stop": "bytes"}),
    ]


def test_a_shift_with_no_time_left_is_not_read_again(tmp_path, pauses):
    """Out of time after a shift: no pause, the shift raised, the stop logged.

    The first pause is 2 seconds and one second is left. The stop names the
    load's time limit and the time it ran (every timeout logs both).
    """
    client, reports = reporting(tmp_path, SHIFTED_FAMILIES)
    client.deadline = time.monotonic() + 1
    with pytest.raises(ShiftedSourceScan):
        client.post_paginated("families/search")
    ((check, collection, made, rereads, stopped),) = reports
    assert (check, collection, made, rereads) == (*FAMILIES_SHIFTED, 0, 3)
    assert stopped["stop"] == "time" and stopped["limit_seconds"] == 900
    assert 898 <= stopped["elapsed_seconds"] <= 899
    assert pauses == [] and client.shift_rereads == {}


def test_the_load_bound_caps_rereads_and_their_count(tmp_path, pauses, monkeypatch):
    """A load re-reads at most its bound, and "of m" says what is left of it."""
    monkeypatch.setattr(parishsoft_source, "MAXIMUM_LOAD_SHIFT_REREADS", 2)
    client, reports = reporting(
        tmp_path,
        [
            *SHIFTED_FAMILIES,
            *CLEAN_FAMILIES,
            *SHIFTED_FAMILIES * 2,
            *SHIFTED_FAMILIES,
        ],
    )
    client.post_paginated("families/search")
    for _ in range(2):
        with pytest.raises(ShiftedSourceScan):
            client.post_paginated("families/search")
    assert reports == [
        (*FAMILIES_SHIFTED, 1, 2),
        (*FAMILIES_SHIFTED, 1, 1),
        (*FAMILIES_SHIFTED, 1, 1, {"stop": "load_cap"}),
        (*FAMILIES_SHIFTED, 0, 0, {"stop": "load_cap"}),
    ]
    assert client.shift_rereads == {"families": 2} and not client.session.responses


def test_a_reread_is_logged_at_warning_without_a_reporter(tmp_path, pauses, caplog):
    """Shared callers with no hook still see which collection was read again."""
    client = initialized(tmp_path, [*SHIFTED_FAMILIES, *CLEAN_FAMILIES])
    with caplog.at_level(logging.WARNING, logger="parishkit.parishsoft_source"):
        client.post_paginated("families/search")
    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert "families changed while it was being read (total_changed)" in (
        record.getMessage()
    )
    assert "re-read 1 of 3" in record.getMessage()
    # A stop is logged too, with a time stop's limit and elapsed seconds.
    caplog.clear()
    client = initialized(tmp_path, SHIFTED_FAMILIES)
    client.deadline = time.monotonic() + 1
    with (
        caplog.at_level(logging.WARNING, logger="parishkit.parishsoft_source"),
        pytest.raises(ShiftedSourceScan),
    ):
        client.post_paginated("families/search")
    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert "(total_changed); not reading it again (stopped: time after 0 re-reads" in (
        record.getMessage()
    )
    assert "limit_seconds 900, elapsed_seconds " in record.getMessage()


def test_the_reread_hook_must_be_callable(tmp_path):
    """A hook that cannot be called is refused when the client is made."""
    with pytest.raises(ValueError):
        source(tmp_path, on_shift_reread="not callable")
