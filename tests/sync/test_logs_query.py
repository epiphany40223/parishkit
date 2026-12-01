"""Filters, pages, the tail and the search syntax (#2215, tasks 3.1 and 3.2).

Logging spec, Search and export. Most tests use the in-memory database;
the short read transaction is checked on a database file
(``test_logs.database_file``), where no test transaction hides it.
"""

import ast
import logging
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.db import connections
from django.http import QueryDict
from django.test.utils import CaptureQueriesContext

from parishkit.sync import audit
from parishkit.sync.logbook import query, search
from parishkit.sync.logbook.models import LogRecord
from parishkit.sync.logbook.query import AUDIT, LOGS, Filters

from .test_logs import database_file  # noqa: F401 (a fixture)

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
# The query module's own clock during these tests: well AFTER NOW, so a call
# that leaves out now= finds none of the records made around NOW and fails
# on any day, not only once they age out of a preset in real time (three
# tests here passed until 2026-12-01 12:00 UTC, then failed everywhere).
# It must be after, not merely far: a preset only bounds a record's time
# from below (at >= now - reach), so a clock before NOW finds everything.
STRAY_CLOCK = NOW + timedelta(days=30)
# The query functions whose answer depends on the time (their presets).
CLOCKED = {"page", "tail", "export", "records"}


@pytest.fixture(autouse=True)
def stray_clock(monkeypatch):
    """Sets the query module's clock to STRAY_CLOCK (see there)."""
    monkeypatch.setattr(query, "timezone", SimpleNamespace(now=lambda: STRAY_CLOCK))


def log(message="m", *, ago=timedelta(minutes=1), level=20, using="default", **kw):
    """Add one log record ``ago`` before ``NOW``; return it."""
    return LogRecord.objects.using(using).create(
        at=NOW - ago, level=level, logger="t", source="web", message=message, **kw
    )


def ids(filters: Filters, **kw) -> list[int]:
    """The ids of the first page ``filters`` gives, newest first."""
    found = query.page(filters, now=NOW, **kw)
    assert not found.error
    return [row.id for row in found.rows]


def parsed(text: str, kind: str = LOGS) -> Filters:
    """``Filters.from_query`` for a query string."""
    return Filters.from_query(QueryDict(text), kind=kind)


# Reading and writing the filters.


def test_defaults_per_kind():
    """Logs: the last 24 hours at info and above; audit: the last 7 days."""
    assert parsed("") == Filters()
    assert (parsed("").range, parsed("").level, parsed("").size) == ("24h", "info", 50)
    assert parsed("", AUDIT).range == "7d"
    assert parsed("").to_query() == "range=24h&level=info"
    assert parsed("", AUDIT).to_query() == "range=7d"


def test_filters_round_trip_through_the_address():
    """Every filter survives ``to_query`` and ``from_query``."""
    logs = Filters(
        range="custom",
        start=datetime(2026, 11, 28, 18, 5, tzinfo=UTC),
        end=datetime(2026, 11, 29, 18, 5, tzinfo=UTC),
        level="warning",
        module="groups",
        job="sync",
        run="42",
        step="2",
        q='"lectors list" memb*',
        size=100,
    )
    assert parsed(logs.to_query()) == logs
    assert "from=2026-11-28T18%3A05%3A00Z" in logs.to_query()
    trail = Filters(kind=AUDIT, range="all", actor="pat@example.org", module="core")
    assert parsed(trail.to_query(), AUDIT) == trail


@pytest.mark.parametrize(
    "text, field, message",
    [
        ("range=2w", "range", "Choose a time range."),
        ("level=loud", "level", "Choose a level."),
        ("run=4x", "run", "Enter a run number, such as 42."),
        ("run=%C2%B2", "run", "Enter a run number, such as 42."),
        ("size=10", "size", "Choose 25, 50 or 100 rows per page."),
        ("range=custom&from=yesterday", "from", "Enter a date and time."),
        ("range=custom&to=2026-11-28T13:05", "to", "Enter a date and time."),
        (
            "range=custom&from=2026-11-29T09:00Z&to=2026-11-28T09:00Z",
            "to",
            "Choose a time after From.",
        ),
        ("q=%22lectors+ldr", "q", search.UNBALANCED),
        ("q=-+%5E+*", "q", search.NOTHING),
    ],
)
def test_bad_values_are_field_errors_not_exceptions(text, field, message):
    """Each bad value is a field error in words the page shows; the field
    keeps its default."""
    filters = parsed(text)
    assert filters.errors == {field: message}
    attribute = {"from": "start", "to": "end", "q": "match"}.get(field, field)
    default = {"start": None, "end": None, "match": ""}.get(attribute)
    assert getattr(filters, attribute) == getattr(Filters(), attribute, default)


def test_audit_ignores_log_only_filters():
    """Level, job, run and step mean nothing on the Audit page."""
    filters = parsed("level=loud&job=x&run=x&step=1&actor=pat", AUDIT)
    assert filters.errors == {}
    assert (filters.job, filters.run, filters.actor) == ("", "", "pat")
    assert parsed("actor=pat").actor == ""


@pytest.mark.parametrize(
    "typed, utc",
    [
        # A datetime-local value with the browser's offset (DST or not).
        ("2026-11-28T13:05-05:00", "2026-11-28T18:05:00+00:00"),
        ("2026-07-28T13:05-04:00", "2026-07-28T17:05:00+00:00"),
        ("2026-11-28T13:05:30.250+01:00", "2026-11-28T12:05:30.250000+00:00"),
        ("2026-11-28T13:05Z", "2026-11-28T13:05:00+00:00"),
        # A hand-typed address whose "+" became a space.
        ("2026-11-28T13:05 01:00", "2026-11-28T12:05:00+00:00"),
    ],
)
def test_custom_times_arrive_with_the_browsers_offset(typed, utc):
    """``from`` and ``to`` are ISO 8601 with an offset, stored as UTC."""
    assert query.parse_time(typed).isoformat() == utc


def test_a_time_without_an_offset_is_refused():
    """Only the browser knows its zone (UI-R-018), so it must say it."""
    assert query.parse_time("2026-11-28T13:05") is None
    assert query.parse_time("0001-01-01T00:00+05:00") is None


# Each filter, on the log table.


@pytest.mark.django_db
def test_each_log_filter():
    """Time range, level and above, module (and Sync itself), job, run and
    step each narrow the records."""
    old = log("old", ago=timedelta(hours=30))
    debug = log("debug", level=10)
    warn = log("warn", level=30, module="groups", job="sync", run="7", step="2")
    core = log("core", level=40, module="core")
    plain = log("plain")
    assert ids(Filters()) == [plain.id, core.id, warn.id]
    assert ids(Filters(range="all", level="debug")) == [
        plain.id,
        core.id,
        warn.id,
        debug.id,
        old.id,
    ]
    assert ids(Filters(range="1h", level="warning")) == [core.id, warn.id]
    assert ids(Filters(level="error")) == [core.id]
    assert ids(Filters(module="groups")) == [warn.id]
    assert ids(Filters(module="core")) == [plain.id, core.id]
    assert ids(Filters(job="sync", run="7", step="2")) == [warn.id]
    assert ids(Filters(run="8")) == []
    custom = Filters(range="custom", start=NOW - timedelta(hours=31))
    assert ids(custom) == [plain.id, core.id, warn.id, old.id]
    custom = Filters(range="custom", end=NOW - timedelta(hours=29))
    assert ids(custom) == [old.id]


@pytest.mark.django_db
def test_search_covers_message_and_fields():
    """Search finds words in the message and in the JSON fields."""
    by_message = log("Added Ana Diaz to lectors")
    by_field = log("added", fields={"group": "ushers@example.org"})
    assert ids(Filters(q="lectors")) == [by_message.id]
    assert ids(Filters(q="ushers")) == [by_field.id]
    assert ids(Filters(q="added")) == [by_field.id, by_message.id]


@pytest.mark.django_db
def test_each_audit_filter():
    """Actor, module (and Sync itself), time and search, on the audit table."""
    audit.record("allowlist.add", actor="pat@example.org", target="sam@example.org")
    audit.record("config.save", actor="sam@example.org", module="groups")
    # audit.record stamps the time itself: the queries' now is the newest
    # record's, whatever clock that came from.
    made = query.model(AUDIT).objects.latest("at").at
    every = Filters(kind=AUDIT, range="all")
    page = query.page(every, now=made)
    assert [r.action for r in page.rows] == ["config.save", "allowlist.add"]
    one = query.page(Filters(kind=AUDIT, actor="pat@example.org"), now=made)
    assert [r.action for r in one.rows] == ["allowlist.add"]
    core = query.page(Filters(kind=AUDIT, module="core"), now=made)
    assert [r.action for r in core.rows] == ["allowlist.add"]
    sam = query.page(Filters(kind=AUDIT, q="sam"), now=made)
    assert [r.action for r in sam.rows] == ["allowlist.add"]
    later = query.page(Filters(kind=AUDIT), now=made + timedelta(days=8))
    assert later.rows == []


# Pages and the tail.


@pytest.mark.django_db
def test_keyset_pages_with_the_count_and_position():
    """Newest first; Next and Previous by cursor; "Showing 51–100 of 120"."""
    made = [log(f"r{n}").id for n in range(120)]
    newest = made[::-1]
    first = query.page(Filters(), now=NOW)
    assert [r.id for r in first.rows] == newest[:50]
    assert (first.count, first.start, first.end) == (120, 1, 50)
    assert not first.has_previous and first.has_next
    second = query.page(Filters(), before=first.next_before, now=NOW)
    assert [r.id for r in second.rows] == newest[50:100]
    assert (second.start, second.end, second.has_previous) == (51, 100, True)
    last = query.page(Filters(), before=second.next_before, now=NOW)
    assert [r.id for r in last.rows] == newest[100:]
    assert (last.start, last.end, last.has_next) == (101, 120, False)
    back = query.page(Filters(), after=last.previous_after, now=NOW)
    assert [r.id for r in back.rows] == newest[50:100]


@pytest.mark.django_db
def test_pages_stay_put_while_records_are_added():
    """New records move the count and position, never a page's rows."""
    made = [log(f"r{n}").id for n in range(60)]
    second = query.page(Filters(size=25), before=made[-25], now=NOW)
    for n in range(10):
        log(f"new {n}")
    again = query.page(Filters(size=25), before=made[-25], now=NOW)
    assert [r.id for r in again.rows] == [r.id for r in second.rows]
    assert (again.count, again.start) == (second.count + 10, second.start + 10)


@pytest.mark.django_db
def test_a_short_or_empty_cursor_page_gives_the_first_page():
    """Previous with less than a page above, or a cursor past the end."""
    made = [log(f"r{n}").id for n in range(30)]
    first = [r.id for r in query.page(Filters(size=25), now=NOW).rows]
    assert [
        r.id for r in query.page(Filters(size=25), after=made[10], now=NOW).rows
    ] == first
    assert [
        r.id for r in query.page(Filters(size=25), before=made[0], now=NOW).rows
    ] == first


@pytest.mark.django_db
def test_the_tail_returns_newer_records_oldest_first():
    """After an id, matching the filters, at most ``limit``."""
    first = log("first")
    later = [log(f"later {n}", level=30 if n % 2 else 20) for n in range(5)]
    assert [r.id for r in query.tail(Filters(), first.id, now=NOW)] == [
        r.id for r in later
    ]
    assert [r.id for r in query.tail(Filters(level="warning"), first.id, now=NOW)] == [
        later[1].id,
        later[3].id,
    ]
    assert [r.id for r in query.tail(Filters(), first.id, 2, now=NOW)] == [
        later[0].id,
        later[1].id,
    ]
    assert query.tail(Filters(), later[-1].id, now=NOW) == []


def test_each_page_is_one_short_read_transaction(database_file):  # noqa: F811
    """A page's counts and rows share one deferred read transaction, which
    is over when ``page`` returns (no lock held, the WAL not pinned)."""
    for n in range(30):
        log(f"r{n}", using="logfile")
    database = connections["logfile"]
    with CaptureQueriesContext(database) as seen:
        found = query.page(Filters(size=25), before=29, using="logfile", now=NOW)
    statements = [q["sql"] for q in seen.captured_queries]
    assert statements[0] == "BEGIN DEFERRED" and statements[-1] == "COMMIT"
    assert len(statements) == 5  # BEGIN, count, rows, position, COMMIT
    assert not database.connection.in_transaction
    assert (found.count, found.start, len(found.rows)) == (30, 3, 25)


@pytest.mark.django_db(transaction=True)
def test_a_short_read_joins_any_transaction_already_open():
    """Nested, or inside Django's manual transaction, a short read joins
    the open transaction and leaves ending it to its owner."""
    database = connections["default"]
    with query.short_read():
        with query.short_read():
            query.page(Filters(), now=NOW)
        assert database.connection.in_transaction
    assert not database.connection.in_transaction
    database.set_autocommit(False)
    try:
        LogRecord.objects.create(
            at=NOW, level=20, logger="x", message="pending", fields={}
        )
        with query.short_read():
            assert query.page(Filters(), now=NOW).count == 1
        assert database.connection.in_transaction
        database.rollback()
    finally:
        database.set_autocommit(True)
    assert not LogRecord.objects.filter(message="pending").exists()


# The search syntax.


@pytest.mark.parametrize(
    "typed, match",
    [
        ("lectors", '"lectors"'),
        ("Ana  Diaz", '"Ana" AND "Diaz"'),
        ('"lectors list" ushers', '"lectors list" AND "ushers"'),
        ("memb*", '"memb"*'),
        ('"lectors li"*', '"lectors li"*'),
        ('O"Brien', '"O""Brien"'),
        ("a OR b", '"a" AND "OR" AND "b"'),
        ("NEAR(a b)", '"NEAR(a" AND "b)"'),
        ("message:x", '"message:x"'),
        ("- ^ + * lone", '"lone"'),
        ("tab\there\x00nul", '"tab" AND "here" AND "nul"'),
        ('"broken \ud800 surrogate"', '"broken   surrogate"'),
    ],
)
def test_every_term_is_quoted(typed, match):
    """Words and phrases are quoted (embedded quotes doubled), joined with
    AND; a trailing ``*`` is a prefix; operators are plain words."""
    assert search.to_match(typed) == match


@pytest.mark.parametrize("typed", ['"lectors', 'a "b c', '"a" "'])
def test_an_unbalanced_quote_gets_a_message(typed):
    """A phrase never closed is refused in words the person can act on."""
    with pytest.raises(search.SearchError, match="A quote is not closed"):
        search.to_match(typed)


@pytest.mark.parametrize(
    "typed", ["", "   ", "-", "^", "+", "*", '""', "- + *", "\x00"]
)
def test_nothing_searchable_gets_a_message(typed):
    """No letter or digit: nothing to search for."""
    with pytest.raises(search.SearchError, match="Type a word or number"):
        search.to_match(typed)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "typed, found",
    [
        ("AND", True),
        ("OR", True),
        ("NOT", True),
        ("NEAR(", True),
        ("col:", True),
        ("salt NOT pepper", True),
        ('O"Brien', True),
        ("pepp*", True),
        ('"salt and"', True),
        ('"and salt"', False),
        ("^", None),
        ("-", None),
        ("+", None),
        ("*", None),
    ],
)
def test_fts_operators_are_found_literally_or_get_a_message(typed, found):
    """FTS5's operators, typed, are words to find (or nothing searchable)."""
    record = log('salt and pepper, or not; near( col: O"Brien')
    log("something else")
    filters = Filters(q=typed)
    if found is None:
        assert filters.errors == {"q": search.NOTHING}
    else:
        assert ids(filters) == ([record.id] if found else [])


@pytest.mark.django_db
def test_a_search_sqlite_refuses_is_a_message_and_a_log_record(caplog):
    """Should SQLite refuse the expression all the same, the page says so
    and the error is logged; never a server error."""
    log("anything")
    broken = Filters(q="x", match='"unterminated')
    with caplog.at_level(logging.WARNING, "parishkit.sync.logbook.query"):
        found = query.page(broken, now=NOW)
    assert (found.rows, found.error) == ([], search.FAILED)
    assert "SQLite refused a logs search" in caplog.text
    with pytest.raises(query.SearchFailed, match="couldn't search"):
        query.tail(broken, 0, now=NOW)
    with pytest.raises(query.SearchFailed):
        query.export(broken, now=NOW)


@pytest.mark.parametrize(
    "message, about_the_words",
    [
        ('fts5: syntax error near ""', True),
        ("unterminated string", True),
        ("database is locked", False),
        ("disk I/O error", False),
        ("no such table: sync_logs_logrecord_fts", False),
    ],
)
def test_only_fts5_refusing_the_query_is_blamed_on_the_words(message, about_the_words):
    """FTS5 refusing the expression becomes the plain message; a locked or
    damaged database propagates as the failure it is, search text or not."""
    from django.db.utils import OperationalError

    expected = query.SearchFailed if about_the_words else OperationalError
    with pytest.raises(expected), query.searching(Filters(q="x", match='"x"')):
        raise OperationalError(message)


def fuzz_strings(count: int, seed: int = 2215) -> list[str]:
    """Seeded random search text: words, quotes, FTS5 syntax, control
    characters, lone surrogates and other awkward code points."""
    pieces = [
        '"',
        '""',
        "*",
        "-",
        "+",
        "^",
        ":",
        "(",
        ")",
        "{",
        "}",
        "AND",
        "OR",
        "NOT",
        "NEAR(",
        "NEAR/2",
        "col:",
        "message:",
        "\x00",
        "\t",
        "\n",
        "\r",
        "\x1b",
        "\ud800",
        "\udfff",
        "﻿",
        "‍",
        "é",
        "ß",
        "名前",
        "🙂",
        "'",
        "\\",
        "%",
        "_",
        ";",
        " ",
        "salt",
        "pepper",
        "a",
        "9",
    ]
    rng = random.Random(seed)
    made = []
    for _ in range(count):
        parts = [rng.choice(pieces) for _ in range(rng.randint(1, 8))]
        if rng.random() < 0.3:
            parts.append(chr(rng.randint(0, 0x10FFFF)))
        made.append(rng.choice(("", " ")).join(parts))
    return made


@pytest.mark.django_db
def test_fuzz_no_search_text_raises():
    """Arbitrary text never raises: the search runs, or there is a message."""
    log('salt and pepper "quoted" 名前 🙂')
    for text in fuzz_strings(3000):
        filters = Filters(q=text)
        if filters.errors:
            assert filters.errors["q"] in (search.UNBALANCED, search.NOTHING)
            continue
        found = query.page(filters, now=NOW)
        assert found.error in ("", search.FAILED), repr(text)


@pytest.mark.django_db
def test_a_query_without_now_meets_the_stray_clock():
    """The guard behind every test here: the module's clock is away from
    NOW, so a record made a minute before NOW is found only through
    now=NOW, and a call that leaves it out fails the day it is written."""
    assert query.timezone.now() == STRAY_CLOCK
    record = log("one")
    assert [r.id for r in query.page(Filters(), now=NOW).rows] == [record.id]
    assert query.page(Filters()).rows == []
    assert query.tail(Filters(), 0) == []
    assert query.export(Filters(), now=NOW)[0] == 1
    assert query.export(Filters())[0] == 0


def test_every_clocked_query_here_names_its_now():
    """Every page, tail, export or records call in this file passes a real
    now= (never None), in any function but the guard above, which leaves
    it out on purpose; so none depends on the day the suite runs."""
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    guard = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and node.name == test_a_query_without_now_meets_the_stray_clock.__name__
    )
    exempt = {id(node) for node in ast.walk(guard)}

    def pinned(call):
        """Whether ``call`` passes now= with something other than None."""
        return any(
            keyword.arg == "now"
            and not (
                isinstance(keyword.value, ast.Constant) and keyword.value.value is None
            )
            for keyword in call.keywords
        )

    unpinned = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and id(node) not in exempt
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "query"
        and node.func.attr in CLOCKED
        and not pinned(node)
    ]
    assert unpinned == []
