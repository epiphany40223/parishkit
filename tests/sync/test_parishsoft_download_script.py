"""scripts/smoke-tests/parishsoft-download.py, with a made-up ParishSoft (#2219)."""

import importlib.util
import json
import logging
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from .fake_module import parish

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/smoke-tests/parishsoft-download.py"
OWN, KEY = 5, "made-up-key"
# A name and an address that would be seen if anything of a person were shown.
PEOPLE = ("Ann", "Bob", "Cleo", "Dan", "example.org", "Example St", "555", "Annie")
GROUPS = ("Ushers", "Council", "Readers", "Nobody")


@pytest.fixture
def script(monkeypatch):
    """The script as a module. It turns the log off for the whole process."""
    spec = importlib.util.spec_from_file_location("parishsoft_download", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)  # for its dataclass
    spec.loader.exec_module(module)
    yield module
    logging.disable(logging.NOTSET)


@pytest.fixture
def asked(monkeypatch):
    """ParishSoft, answering as the real one does: with totals, in pages, and
    with each row's organization. Returns the requests it got."""
    monkeypatch.setattr(parish, "ANSWERS", parish.answers())
    parish.ANSWERS["organizations/search"] = [
        {"organizationID": OWN, "organizationReportName": "St. Example Parish"}
    ]
    for name, field in (
        ("members/search", "organizationID"),
        ("members/contact/list", "ownerOrganizationID"),
        ("families/workgroup/list", "ownerOrganizationID"),
        ("members/workgroup/lookup/list", "ownerOrganizationId"),
        ("ministry/type/list", "organizationId"),
    ):
        for row in parish.ANSWERS[name]:
            row[field] = OWN
    got = []

    def send(session, request, **options):
        """One answer."""
        assert request.headers["x-api-key"] == KEY
        assert options["allow_redirects"] is False
        got.append(request)
        answer = requests.Response()
        answer.status_code, answer.url = 200, request.url
        name = urlsplit(request.url).path.partition("/api/v2/")[2]
        body = json.loads(request.body or b"{}")
        asks = {k: v[0] for k, v in parse_qs(urlsplit(request.url).query).items()}
        pages = ("PageNumber", "startRowIndex", "Offset")
        page = next((int(v) for k, v in {**asks, **body}.items() if k in pages), 1)
        rows = parish.ANSWERS[name]
        if isinstance(rows, int):
            answer.status_code = rows
            answer._content = b"Ann Example wrote this"
            return answer
        total, shown = len(rows), rows if page == 1 else []
        if name in ("families/search", "members/search", "families/workgroup/list"):
            field = "totalResults" if name == "families/search" else "recordCount"
            shown = [row | {field: total} for row in shown]
        elif re.search(r"^ministry|workgroup/(\d+|lookup)/list", name):
            paging = {"totalRecords": total, "pageNumber": page, "totalPages": 1}
            shown = {"data": shown, "pagingInfo": paging}
        answer._content = json.dumps(shown).encode()
        return answer

    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr("parishkit.parishsoft._pause", lambda seconds: None)
    return got


@pytest.fixture
def run(script, asked, tmp_path, capsys, caplog, monkeypatch):
    """Run it in an empty directory. Returns its exit code and what it said,
    which never has the key, a person or a group."""
    key = tmp_path / "key.txt"
    key.write_text(f"{KEY}\n")
    place = tmp_path / "empty"
    place.mkdir()
    monkeypatch.chdir(place)

    def go(*more, number=OWN):
        given = ["--organization-id", str(number)] if number else []
        code = script.main(["--api-key-file", str(key), *given, *more])
        said = "".join(capsys.readouterr())
        assert caplog.messages == []  # the log would name a ministry
        for each in (KEY, *PEOPLE, *GROUPS):
            assert each not in said
        assert list(place.iterdir()) == []
        return code, said

    return go


def test_it_asks_nothing_unless_told(run, asked):
    """It says what it would ask."""
    code, said = run()
    assert (code, asked) == (0, [])
    assert "GET ministry/{}/minister/list" in said


def test_without_a_number_nothing_is_loaded(run, asked):
    """However many organizations the key opens. It shows which they are."""
    for more in ([], [{"organizationID": 6, "organizationReportName": "Other"}]):
        asked.clear()
        parish.ANSWERS["organizations/search"] += more
        code, said = run("--send", number=None)
        assert code == 0
        assert "  St. Example Parish: --organization-id 5" in said
        assert ("  Other: --organization-id 6" in said) == bool(more)
        assert [r.url.rpartition("/v2/")[2] for r in asked] == ["organizations/search"]


def test_another_parishs_key_loads_nothing(run, asked):
    """Only the first request is sent."""
    code, said = run("--send", number=6)
    assert code == 1 and len(asked) == 1
    assert "the ParishSoft key does not reach organization 6" in said


def test_a_key_that_opens_two_loads_the_one_that_was_named(run, asked):
    """Rows of the other one are told."""
    both = {"organizationID": 6, "organizationReportName": "Other"}
    parish.ANSWERS["organizations/search"].insert(0, both)
    other = parish.member(15, 1, "Ann") | {"organizationID": 6}
    parish.ANSWERS["members/search"].append(other)
    parish.ANSWERS["ministry/301/minister/list"][0]["endDate"] = "2999-01-01"
    code, said = run("--send")
    assert "Parish: St. Example Parish" in said and "Other" not in said
    assert "Active: 2 families, 3 members" in said
    assert "  members/search (organizationID): 4, 1, 0" in said
    assert all(
        b"6" not in r.body for r in asked if b"organizationIDs" in (r.body or b"")
    )
    assert code == 1  # the rows of two parishes are for a person to look at


def test_a_parish_as_sync_expects_it(run, asked):
    """Every roster is read, with no request but a read."""
    parish.ANSWERS["ministry/301/minister/list"][0]["endDate"] = "2999-01-01"
    code, said = run("--send")
    assert code == 0, said
    for line in (
        "Parish: St. Example Parish",
        "Organizations that the key reaches: 1",
        "  members/search (organizationID): 4, 0, 0",
        "  members/search emailAddress: 3, 1, 0",
        "  ministry/{}/minister/list: {0: 1}",
        "  ministry/{}/minister/list, rows that name nobody: 0",
        "Active: 2 families, 3 members",
        "  Members without a contact row: 2",
        "  ps_ministry: 3 rosters, 4 rows, 0",
        "  Most in one roster: 0",
        "All is as Sync expects.",
    ):
        assert line in said.splitlines(), line
    assert {request.method for request in asked} == {"GET", "POST"}
    assert all("search" in r.url or "contact" in r.url for r in asked if r.body)


def test_it_tells_the_empty_from_the_missing(run):
    """And it keeps the row of somebody whose family was another one."""
    parish.ANSWERS["families/search"].append(parish.family(3))
    parish.ANSWERS[ROSTER][0]["familyId"] = 3
    for row, phone in zip(parish.ANSWERS["members/search"], ("", None), strict=False):
        row["mobilePhone"] = phone
    del parish.ANSWERS["members/search"][2]["mobilePhone"]
    _, said = run("--send")
    assert "  members/search mobilePhone: 1, 2, 1" in said
    assert "  Rows that name a former family: 1" in said


def change(name, **values):
    """Give every row of a list other values. None takes the field away."""
    for row in parish.ANSWERS[name]:
        for field, value in values.items():
            row[field] = value
            if value is None:
                del row[field]


ROSTER = "ministry/300/minister/list"
TYPES = "ministry/{}/minister/list"


@pytest.mark.parametrize(
    ("broken", "said"),
    [
        (
            lambda: change("members/search", organizationID=6),
            "members/search: not every row names this organization",
        ),
        (
            lambda: change("ministry/type/list", organizationId=None),
            "ministry/type/list: not every row names this organization",
        ),
        (
            lambda: change("members/search", mobilePhone=None),
            "members/search: no row has mobilePhone",
        ),
        (
            lambda: change("members/workgroup/201/list", memberId=None),
            "members/workgroup/{}/list: rows that name nobody",
        ),
        (
            lambda: parish.ANSWERS[ROSTER][0].update(memberId=None),
            "The load failed with TypeError",
        ),
        (
            lambda: parish.ANSWERS[ROSTER][0].update(startDate="Ann"),
            "The load failed with ConfigError",
        ),
        (
            lambda: parish.ANSWERS.update({ROSTER: 403}),
            "The load failed with HTTP 403",
        ),
        (
            lambda: parish.ANSWERS.update({"organizations/search": []}),
            "The load failed with ConfigError: the ParishSoft key does not reach "
            "organization 5",
        ),
    ],
)
def test_what_is_not_as_sync_expects(run, broken, said):
    """It says so at the end, without anybody's data, and with what it had seen."""
    broken()
    code, text = run("--send")
    end = text.partition("Not as Sync expects:\n")[2].splitlines()
    assert code == 1 and f"  {said}" in end, text
    assert "Requests that failed: " in text


def test_an_empty_roster_without_a_total(run, script, asked):
    """Sync takes a roster for empty only if ParishSoft says that it is."""
    session = script.Watched("https://x.example")
    for answer in ([], {"data": [], "pagingInfo": {}}, {"data": []}):
        session.count(TYPES, session.seen[TYPES], answer, {"PageNumber": 1})
    session.count(TYPES, session.seen[TYPES], [], {"PageNumber": 2})
    assert session.seen[TYPES].no_rows == {"a bare list": 1, None: 2}
    wrong = script.report(session, OWN)
    assert f"{TYPES}: an empty roster without a total of 0" in wrong


def test_it_counts_strangers(run):
    """By these numbers the limits are set."""
    parish.ANSWERS[ROSTER] = [
        parish.term(who, "", "2000-01-01") for who in (11, *range(1000, 1012))
    ]
    code, said = run("--send")
    assert code == 1
    assert "  ps_ministry: 3 rosters, 14 rows, 12" in said
    assert "  Most in one roster: 12 of 13" in said
    assert "  Rosters that Sync would not use: 1" in said
    assert "Sync's download would fail: ParishSoft's ministries name people" in said


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("PUT", "members/11/contact"),
        ("POST", "members/workgroup/200/list"),
        ("GET", "members/11"),
        ("DELETE", "families/search"),
        ("GET", "https://other.example/ministry/type/list"),
    ],
)
def test_it_can_do_nothing_but_read(script, asked, method, url):
    """Whatever the loader may ask for one day."""
    session = script.Watched("https://x.example/api/v2")
    full = url if url.startswith("https") else f"https://x.example/api/v2/{url}"
    with pytest.raises(script.Refused):
        session.request(method, full)
    assert asked == []
