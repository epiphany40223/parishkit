"""The Families' Registration dates from ParishSoft's contribution summary (#3306)."""

import json
import threading
from uuid import uuid4

import pytest
import requests
from test_parishsoft_source import initialized, response

from parishkit.parishsoft_pagination import (
    IncompleteSourceCollection,
    ShiftedSourceScan,
)
from parishkit.parishsoft_transport import InvalidSourceResponse
from parishkit.retry import RetryPolicy
from parishkit.stewardship.local.fake_parishsoft import FakeParishSoft, start_server
from parishkit.stewardship.local.synthetic_parish import membership_date
from parishkit.stewardship.observability import SafeJsonFormatter
from parishkit.stewardship.source import registration_dates as module
from parishkit.stewardship.source.errors import SourceScopeChanged
from parishkit.stewardship.storage import StorageInvariantError

from .test_fake_parishsoft import ANCHOR, client, configuration

URL = "/offering/5/contribution/summary/list"


def summary(duid, day="1997-01-01T00:00:00", *, total=1, organization=5):
    """One row as ParishSoft sends it, with data that must go no further."""
    return {
        "recordCount": total,
        "organizationID": organization,
        "family_DUID": duid,
        "membership_Date": day,
        "lastName": "PRIVATE",
        "address_1": "PRIVATE",
        "totalContributions": 987654,
    }


def test_every_page_is_read_once_and_only_the_date_is_kept(tmp_path, monkeypatch):
    """Page numbers start at 1, the total ends the read without another call,
    and no more of a row than the four fields reaches the page reader."""
    held = []
    real = module.read_pages

    def spied(fetch, **options):
        """Keep what the reader is handed."""

        def page(paging):
            held.extend(rows := fetch(paging))
            return rows

        return real(page, **options)

    monkeypatch.setattr(module, "read_pages", spied)
    source = initialized(
        tmp_path, [[summary(1, total=3), summary(2, total=3)], [summary(3, total=3)]]
    )
    assert module.read_registration_dates(source) == dict.fromkeys(
        ("1", "2", "3"), "1997-01-01"
    )
    calls = source.session.calls[1:]
    assert [call[1].endswith(URL) for call in calls] == [True, True]
    assert [call[2]["json"] for call in calls] == [
        module.REQUEST | {"maximumRows": 500, "startRowIndex": number}
        for number in (1, 2)
    ]
    assert len(held) == 3 and all(set(row) == set(module.FIELDS) for row in held)
    assert not source.config.cache_dir.exists()


@pytest.mark.parametrize(
    "value,day",
    [
        ("1997-01-01T00:00:00", "1997-01-01"),
        # A calendar date, never moved by a zone.
        ("1997-01-01T00:00:00Z", "1997-01-01"),
        ("1997-01-01T23:30:00-05:00", "1997-01-01"),
        (None, None),
        ("", None),
        ("0001-01-01T00:00:00", None),
        ("1900-01-01T00:00:00", None),
    ],
)
def test_a_date_is_the_calendar_date_or_none(tmp_path, value, day):
    """The values that mean "no date" are known answers, not missing ones."""
    source = initialized(tmp_path, [[summary(1, value, total=2), summary(2, total=2)]])
    assert module.read_registration_dates(source) == {"1": day, "2": "1997-01-01"}


@pytest.mark.parametrize(
    "pages,error",
    [
        ([[]], IncompleteSourceCollection),
        ([{"data": []}], IncompleteSourceCollection),
        ([["PRIVATE"]], IncompleteSourceCollection),
        # A repeated page stops the read at once.
        ([[summary(1, total=3)], [summary(1, total=3)]], ShiftedSourceScan),
        ([[summary(1, total=3)], [summary(2, total=4)]], ShiftedSourceScan),
        # It ends before its total.
        ([[summary(1, total=3)], []], ShiftedSourceScan),
        ([[summary(1, total="3")]], IncompleteSourceCollection),
        # No Family has a date, as when ParishSoft stops sending the field.
        ([[summary(1, None)]], IncompleteSourceCollection),
        ([[{"recordCount": 1, "family_DUID": 1}]], IncompleteSourceCollection),
        # An organization that is neither a number nor missing.
        ([[summary(1, organization=[5])]], IncompleteSourceCollection),
        ([[summary(1, organization={"id": 5})]], IncompleteSourceCollection),
        ([[summary(1, organization="5")]], IncompleteSourceCollection),
    ],
)
def test_an_incomplete_read_is_refused(tmp_path, pages, error):
    """Nothing partial is returned, and no more pages are asked for."""
    source = initialized(tmp_path, pages)
    with pytest.raises(error) as caught:
        module.read_registration_dates(source)
    assert "PRIVATE" not in str(caught.value)
    assert not source.session.responses


def test_the_number_of_pages_is_bounded(tmp_path, monkeypatch):
    """An answer that never ends stops at the bound."""
    monkeypatch.setattr(module, "MAXIMUM_PAGES", 3)
    source = initialized(tmp_path, [[summary(duid, total=99)] for duid in range(1, 9)])
    with pytest.raises(IncompleteSourceCollection, match="page bound"):
        module.read_registration_dates(source)
    assert len(source.session.responses) == 5


def test_only_the_configured_organizations_rows_count(tmp_path):
    """With a key that reaches several, another's row for the same Family is
    dropped, whatever its order."""
    rows = [
        summary(1, "1980-01-01T00:00:00", total=3, organization=6),
        summary(1, total=3),
        summary(2, "1980-01-01T00:00:00", total=3, organization=6),
    ]
    source = initialized(tmp_path, [rows])
    source.organizations_reached = 2
    assert module.read_registration_dates(source) == {"1": "1997-01-01"}


def add(source, families, monkeypatch, *, base=None):
    """Add dates over the dates ``base`` held; the base is read when needed."""
    monkeypatch.setattr(module, "known_registration_dates", lambda snapshot_id: base)
    module.add_registration_dates(source, families, base_id=uuid4(), task_id=uuid4())
    return {key: row.get(module.FIELD) for key, row in families.items()}


def test_a_read_changes_clears_and_keeps_dates(tmp_path, monkeypatch, caplog):
    """A Family the read answers for takes the answer, "no date" included; one
    it has no answer for keeps its date. A Family not loaded is ignored."""
    rows = [summary(1), summary(2, None), summary(3, "nonsense"), summary(9)]
    source = initialized(tmp_path, [[row | {"recordCount": 4} for row in rows]])
    families = {key: {} for key in "12345"}
    base = dict.fromkeys("1234", "1960-02-03")
    with caplog.at_level("WARNING"):
        assert add(source, families, monkeypatch, base=base) == {
            "1": "1997-01-01",
            "2": None,
            "3": "1960-02-03",
            "4": "1960-02-03",
            "5": None,
        }
    assert families["2"] == families["5"] == {} and not caplog.records


class Failing:
    """A Session that answers the organization, then fails."""

    def __init__(self, error):
        """``error`` is raised, or returned when it is a response."""
        self.error, self.headers, self.calls = error, {}, 0

    def post(self, url, **options):
        """The organization check passes; every later request fails."""
        if url.endswith("organizations/search"):
            return response([{"organizationID": 5}])
        self.calls += 1
        if isinstance(self.error, Exception):
            raise self.error
        return self.error


def status(code):
    """An error answer with a private body."""
    result = response("PRIVATE")
    result.status_code = code
    return result


@pytest.mark.parametrize(
    "error,calls,named",
    [
        (status(401), 1, "parishkit.parishsoft.ParishSoftAPIError"),
        (status(500), 2, "parishkit.parishsoft.ParishSoftAPIError"),
        # Tried again, then named by what stopped the last attempt.
        (requests.ConnectionError("PRIVATE"), 2, "requests.exceptions.ConnectionError"),
        (requests.Timeout("PRIVATE"), 2, "requests.exceptions.Timeout"),
        (
            InvalidSourceResponse("PRIVATE"),
            1,
            "parishkit.parishsoft_http_worker.InvalidSourceResponse",
        ),
    ],
)
def test_a_failed_read_keeps_the_known_dates_and_logs_it(
    tmp_path, monkeypatch, caplog, error, calls, named
):
    """The load goes on; the WARNING names the error's type, not its text."""
    source = initialized(
        tmp_path, retry_policy=RetryPolicy(attempts=2, initial_delay=0.001)
    )
    source.session = Failing(error)
    with caplog.at_level("WARNING", logger="parishkit.stewardship"):
        shown = add(source, {"1": {}, "2": {}}, monkeypatch, base={"1": "1997-01-01"})
    assert shown == {"1": "1997-01-01", "2": None}
    assert source.session.calls == calls
    (record,) = [r for r in caplog.records if r.name == "parishkit.stewardship"]
    line = SafeJsonFormatter().format(record)
    logged = json.loads(line)["extra"]
    assert logged["failure_kind"] == "registration_dates_unread"
    assert logged["error_class"] == named and "PRIVATE" not in line


@pytest.mark.parametrize(
    "error", [SourceScopeChanged("x"), StorageInvariantError("x"), RuntimeError("x")]
)
def test_lost_authority_still_stops_the_refresh(tmp_path, monkeypatch, error):
    """Only a failed ParishSoft read is absorbed."""
    source = initialized(tmp_path)
    source.session = Failing(error)
    with pytest.raises(type(error)):
        add(source, {"1": {}}, monkeypatch, base={})


@pytest.mark.parametrize("others", [0, 2])
def test_the_local_fake_gives_dates_and_some_without(tmp_path, others):
    """The synthetic parish over loopback HTTP, alone and among others."""
    fake = FakeParishSoft(configuration(other_organizations=others, families=600))
    server = start_server(fake)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        source = client(server, tmp_path)
        source.validate_organization()
        dates = module.read_registration_dates(source)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    families = {str(row["familyDUID"]) for row in fake.view().families}
    assert dates.keys() == families and len(families) == 600
    without = {key for key, day in dates.items() if day is None}
    assert 0 < len(without) < 100
    assert source.request_count == 3
    for key in families - without:
        assert membership_date(int(key), ANCHOR) == dates[key] + "T00:00:00"
        assert dates[key] < ANCHOR.isoformat()
