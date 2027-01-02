"""scripts/smoke-tests/parishsoft-download.py, with a made-up ParishSoft (#2219)."""

import importlib.util
import json
import logging
import os
import re
import subprocess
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
        if isinstance(rows, BaseException):
            raise rows
        if isinstance(rows, bytes | dict):
            answer._content = (
                rows if isinstance(rows, bytes) else json.dumps(rows).encode()
            )
            return answer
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
    assert "The load failed: the key doesn't open organization 6." in said


def test_a_key_that_opens_two_loads_the_one_that_was_named(run, asked):
    """Rows of the other one are told, and dropped, so they are no fault."""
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
    assert code == 0 and "All is as Sync expects." in said
    assert (
        "  The key opens 2 organizations. Rows of others were dropped; the tables of "
        "sizes and fields still count them.\n" in said
    )


def test_a_parish_as_sync_expects_it(run, asked):
    """Every roster is read, with no request but a read."""
    parish.ANSWERS["ministry/301/minister/list"][0]["endDate"] = "2999-01-01"
    code, said = run("--send")
    assert code == 0, said
    assert "The key opens" not in said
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
LAST = TYPES = "ministry/{}/minister/list"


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
            f"The load failed: TypeError. The last list asked was {LAST}",
        ),
        (
            lambda: parish.ANSWERS[ROSTER][0].update(startDate="Ann"),
            f"The load failed: ConfigError. The last list asked was {LAST}",
        ),
        (
            lambda: parish.ANSWERS.update({ROSTER: 403}),
            f"The load failed: HTTP 403. The last list asked was {LAST}",
        ),
        (
            lambda: parish.ANSWERS.update({"organizations/search": []}),
            "The load failed: the key doesn't open organization 5. The last list "
            "asked was organizations/search",
        ),
        (
            lambda: parish.ANSWERS.update({ROSTER: {"data": "Ann Example"}}),
            "The load failed: an answer had an unexpected shape. The last list asked "
            f"was {LAST}",
        ),
        (
            lambda: parish.ANSWERS.update({ROSTER: b"<p>Ann Example</p>"}),
            "The load failed: HTTP 200, invalid JSON response from ParishSoft: "
            "Expecting value: line 1 column 1 (char 0). The last list asked was "
            f"{LAST}",
        ),
        (
            lambda: parish.ANSWERS.update({ROSTER: requests.ConnectTimeout("Ann")}),
            f"The load failed: ConnectTimeout. The last list asked was {LAST}",
        ),
        (
            lambda: parish.ANSWERS.update({ROSTER: KeyboardInterrupt("Ann")}),
            "Stopped: the numbers are of what had come by then. The last list asked "
            f"was {LAST}",
        ),
    ],
)
def test_what_is_not_as_sync_expects(run, broken, said):
    """It says so at the end, without anybody's data, and with what it had seen."""
    broken()
    code, text = run("--send")
    end = text.partition("Not as Sync expects:\n")[2].splitlines()
    assert code == 1 and f"  {said}." in end, text
    assert "Requests that failed: " in text


def test_an_empty_roster_without_a_total(run, script, asked):
    """Sync takes a roster for empty only if ParishSoft says that it is."""
    session = script.Watched("https://x.example")
    for n, answer in enumerate(([], {"data": [], "pagingInfo": {}}, {"data": []})):
        rows = session.seen[TYPES].lists[str(n)] = script.Rows()
        session.count(TYPES, rows, answer, True)
        session.count(TYPES, rows, [], False)
    assert session.seen[TYPES].all().no_rows == {"a bare list": 1, "something else": 2}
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
    end = said.partition("Not as Sync expects:\n")[2]
    assert "  1 rosters that Sync would not use.\n" in end
    assert (
        "With every roster chosen, Sync's download would fail: ParishSoft's "
        "ministries name people" in end
    )


def test_a_roster_that_sync_would_not_use_is_a_fault(run):
    """Even if the download as a whole would succeed."""
    parish.ANSWERS["ministry/301/minister/list"] = [
        parish.term(14, "", "2000-01-01", "2999-01-01") for _ in range(900)
    ]
    parish.ANSWERS[ROSTER] = [
        parish.term(who, "", "2000-01-01") for who in range(1000, 1012)
    ]
    code, said = run("--send")
    assert code == 1
    assert "With every roster chosen, Sync's download would succeed, and keep" in said
    assert said.endswith("Not as Sync expects:\n  1 rosters that Sync would not use.\n")


def test_what_it_counts(run):
    """Terms without a date, and people who are gone but still in a family."""
    parish.ANSWERS[ROSTER][2]["startDate"] = None
    parish.ANSWERS["families/search"][1]["registeredOrganizationID"] = 77
    _, said = run("--send")
    assert "  Ministry terms without a date: 1" in said
    assert "Active: 2 families, 3 members" in said  # also one registered elsewhere
    size = re.search(r"  ministry/type/list: 1, 3, ([\d.]+) MB", said)
    assert size


def test_sizes_and_failures(run, monkeypatch):
    """Each request counts, also one that is tried again."""
    for row in parish.ANSWERS["members/search"]:
        row["notes"] = "x" * 100_000
    parish.ANSWERS[ROSTER] = 503
    monkeypatch.setattr("parishkit.retry.time.sleep", lambda seconds: None)
    code, said = run("--send")
    assert "  members/search: 2, 4, 0.4 MB, 0.4 MB, 0.0" in said
    assert "  Requests that failed: {'HTTP 503': 3}" in said
    assert code == 1 and "The load failed: HTTP 503. " in said


@pytest.mark.parametrize(
    ("name", "fields"),
    [
        ("families/workgroup/100/list", ("familyDUID", "familyId")),
        ("members/workgroup/201/list", ("memberDUID", "memberId")),
        (ROSTER, ("memberDUID", "memberId")),
    ],
)
def test_a_person_by_either_name(run, name, fields):
    """ParishSoft uses both, and neither is missed."""
    for field in fields:
        for row in parish.ANSWERS[name]:
            person = row.pop(fields[0], None) or row.pop(fields[1], None)
            row[field] = person
        _, said = run("--send")
        assert "rows that name nobody: 0" in said
        assert not re.search(r"rows that name nobody: [1-9]", said)


def test_a_row_without_a_person_names_no_roster(run, script, monkeypatch):
    """Not by its number either."""
    monkeypatch.setattr(script, "load_families_and_members", without_a_person)
    code, said = run("--send")
    assert code == 1 and "  Rosters with a row that names nobody: 1" in said
    assert "ParishSoft's list of who is in one of them has a row" in said
    assert "300" not in said


def without_a_person(client, *args, **options):
    """What the shared loader makes of a row without an ID."""
    loaded = parish.loaded(
        rosters=None, **{k: v for k, v in options.items() if k == "today"}
    )
    del loaded.ministry_type_memberships[300]["membership"][0]["py member duid"]
    return loaded


def test_a_list_that_was_read_again_counts_once(run, script):
    """The client reads it again when it changed meanwhile."""
    session = script.Watched("https://x.example/api/v2")
    parish.ANSWERS["ministry/type/list"] = [{"id": 1, "organizationId": OWN}]
    for page in (1, 2, 1, 2):
        session.get(
            "https://x.example/api/v2/ministry/type/list",
            params={"PageNumber": page},
            headers={"x-api-key": KEY},
        )
    seen = session.seen["ministry/type/list"]
    assert (seen.requests, seen.all().rows) == (4, 1)


@pytest.mark.parametrize(
    ("content", "words"),
    [
        (None, "The key's file can't be read."),
        (b"", "The key's file is empty."),
        (b" \n", "The key's file is empty."),
        (b"\xff\xfe\x00", "The key's file isn't a text file."),
        (b"made-up-key\nmade-up-key", "The key's file has more in it than a key."),
        ("made-up-k\u0113y".encode(), "The key's file has more in it than a key."),
    ],
)
def test_a_key_file_that_cannot_be_used(
    script, asked, tmp_path, capsys, content, words
):
    """In fixed words, without its path."""
    path = tmp_path / "secret-place"
    if content is not None:
        path.write_bytes(content)
    assert script.main(["--api-key-file", str(path), "--send"]) == 2
    said = "".join(capsys.readouterr())
    assert said.startswith(words) and "secret-place" not in said and KEY not in said
    assert asked == []


@pytest.mark.parametrize(
    "given",
    [
        ["--api-key-file", KEY, "--send"],
        ["--api-key-file", KEY * 400, "--send"],
        ["--api-key-file", "FILE", "--organization-id", KEY, "--send"],
        ["--api-key-file", "FILE", "--organization-id", "0", "--send"],
        ["--api-key-file", "FILE", "--organization-id", "2147483648", "--send"],
        ["--api-key-file", "FILE", "--send", KEY],
        ["--send", KEY],
        ["--api-key-file", "FILE", f"--{KEY}", "--send"],
    ],
)
def test_the_key_typed_in_the_wrong_place(script, asked, tmp_path, capsys, given):
    """It isn't repeated, and nothing is asked."""
    path = tmp_path / "secret-place"
    path.write_text(KEY)
    given = [str(path) if each == "FILE" else each for each in given]
    assert script.main(given) == 2
    said = "".join(capsys.readouterr())
    assert said and KEY not in said and "secret-place" not in said
    assert asked == []


@pytest.mark.parametrize(
    ("error", "words"),
    [
        (KeyboardInterrupt("Ann"), "Stopped."),
        (OSError("Ann"), "It ended with OSError."),
    ],
)
def test_an_end_that_nobody_foresaw(run, script, monkeypatch, error, words):
    """Its kind alone, also where no request is made."""

    def ends(*args):
        """Fail."""
        raise error

    monkeypatch.setattr(script, "judge", ends)
    code, said = run("--send")
    assert code == 1 and said.endswith(f"\n{words}\n")
    script.quietly(type(error), error, None)  # before or after all of that


@pytest.mark.parametrize(
    ("paging", "shown"),
    [
        ({"totalRecords": 0}, 0),
        ({"totalRecords": 12}, 12),
        ({"totalRecords": "Ann Example"}, "something else"),
        ({"totalRecords": True}, "something else"),
        ({"totalRecords": ["Ann"]}, "something else"),
        ("Ann Example", "something else"),
        (None, "something else"),
    ],
)
def test_the_total_of_a_roster_without_rows(script, paging, shown):
    """A whole number, or nothing of what came."""
    session = script.Watched("https://x.example/api/v2")
    rows = script.Rows()
    session.count(TYPES, rows, {"data": [], "pagingInfo": paging}, True)
    assert rows.no_rows == {shown: 1}


def started(place, lines):
    """Start the script as a program, with these lines in the place of the
    package that it imports first after Django. It asks nothing."""
    (place / "requests.py").write_text(lines)
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--api-key-file", "none"],
        env=os.environ | {"PYTHONPATH": f"{place}{os.pathsep}{ROOT / 'src'}"},
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_an_import_that_breaks_shows_its_kind_alone(tmp_path):
    """Python would show a traceback, with paths and the error's words."""
    ended = started(tmp_path, 'raise OSError("Ann Example")')
    assert (ended.returncode, ended.stderr) == (1, "")
    assert ended.stdout == "\nIt ended with OSError.\n"


def test_a_warning_of_an_import_is_not_shown(tmp_path):
    """It has a path in it. The real package is imported after it."""
    warns = (
        "import sys, warnings\n"
        'warnings.warn("Ann Example")\n'
        f"sys.path.remove({str(tmp_path)!r})\n"
        'del sys.modules["requests"]\n'
        "import requests\n"
    )
    ended = started(tmp_path, warns)
    assert (ended.returncode, ended.stderr) == (0, "")
    assert ended.stdout.startswith("Nothing was asked.")


def test_the_words_of_what_python_shows_itself(script, capsys):
    """While the program's own lines are still read."""
    script.quietly(ImportError, ImportError("Ann"), None)
    script.quietly(KeyboardInterrupt, KeyboardInterrupt(), None)
    assert capsys.readouterr().out == "\nIt ended with ImportError.\n\nStopped.\n"


def test_a_request_that_is_no_known_read(run, script, monkeypatch):
    """Should the loader ask for something new one day."""
    monkeypatch.setattr(script, "READS", script.READS - {("GET", "ministry/type/list")})
    code, said = run("--send")
    assert code == 1
    assert (
        "The load failed: it wanted GET ministry/type/list, which isn't a known read"
        in said
    )


def test_what_may_be_asked_is_no_more_than_this(script):
    """Eleven, and a change of the list shows here."""
    assert len(script.READS) == 11
    assert {name for method, name in script.READS if method != "GET"} == {
        "organizations/search",
        "families/search",
        "members/search",
        "members/contact/list",
    }
    assert {method for method, _ in script.READS} == {"GET", "POST"}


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
