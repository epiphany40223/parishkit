"""Streamed exports and the log tail endpoint (#2215, task 3.3).

Logging spec, Search and export. The checkpoint test runs on a database
file (``test_logs.database_file``) in WAL mode, as Sync runs.
"""

import csv
import io
import json
import logging
import sqlite3
import time
import types
from contextlib import contextmanager
from urllib.parse import quote_from_bytes

import pytest
from django.http import QueryDict
from django.utils import timezone

from parishkit.sync import audit, logbook
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.logbook import export, query, search, writer
from parishkit.sync.logbook.models import LogRecord
from parishkit.sync.logbook.query import AUDIT, Filters

from .leaks import leaked
from .test_logs import database_file  # noqa: F401 (a fixture)
from .test_logs_query import fuzz_strings

SCRIPT = {"X-ParishKit-Inplace": "1"}
SECRET = b"zq7hunter2wombatq9"


def body(response) -> str:
    """A streamed response's whole text."""
    return b"".join(response.streaming_content).decode()


def csv_rows(response) -> list[list[str]]:
    """A CSV export's rows, header first."""
    return list(csv.reader(io.StringIO(body(response))))


@pytest.fixture
def now_log():
    """Add log records stamped now (the export reads the real clock)."""

    def add(message="m", **kw):
        """Add one record stamped now; return it."""
        row = {"level": 20, "logger": "t", "source": "web", **kw}
        return LogRecord.objects.create(at=timezone.now(), message=message, **row)

    return add


# The generator and its reads.


@pytest.mark.django_db
def test_chunks_are_read_lazily_one_short_read_each(now_log, monkeypatch):
    """Nothing is read until the response asks, then one read per chunk."""
    for n in range(10):
        now_log(f"r{n}")
    reads = []
    real = query.short_read

    @contextmanager
    def counted(using="default"):
        """Count each short read."""
        reads.append(using)
        with real(using):
            yield

    monkeypatch.setattr(query, "short_read", counted)
    monkeypatch.setattr(query, "CHUNK", 3)
    count, chunks = query.export(Filters())
    assert count == 10 and reads == ["default"]  # the count
    assert isinstance(chunks, types.GeneratorType)
    lines = export.lines("logs", "jsonl", chunks)
    assert isinstance(lines, types.GeneratorType) and len(reads) == 1
    sizes = [text.count("\n") for text in lines]
    assert sizes == [3, 3, 3, 1]
    assert len(reads) == 1 + 4


@pytest.mark.django_db
def test_a_search_export_walks_the_index_a_chunk_at_a_time(now_log, monkeypatch):
    """With search text, each chunk asks FTS5 for at most ``CHUNK`` matches
    below the last one, never the whole match, and a chunk whose matches
    the other filters all leave out does not end the walk."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    # Newest first: 3 matches the level filter leaves out, then 4 kept,
    # interleaved with records the search does not match.
    for n in range(4):
        now_log(f"needle kept {n}", level=40)
        now_log(f"other {n}", level=40)
    for n in range(3):
        now_log(f"needle quiet {n}", level=20)
    monkeypatch.setattr(query, "CHUNK", 3)
    filters = Filters.from_query(QueryDict("q=needle&level=error"))
    count, chunks = query.export(filters)
    with CaptureQueriesContext(connection) as seen:
        rows = [row.message for chunk in chunks for row in chunk]
    assert count == 4
    assert rows == [f"needle kept {n}" for n in (3, 2, 1, 0)]
    lookups = [q["sql"] for q in seen.captured_queries if "MATCH" in q["sql"]]
    assert lookups and all(
        "rowid <" in sql and "LIMIT 3" in sql and " IN (SELECT" not in sql
        for sql in lookups
    )


@pytest.mark.django_db
def test_the_tail_bounds_its_index_lookup(now_log):
    """The tail asks FTS5 only for matches after its id."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    first = now_log("needle one")
    now_log("needle two")
    with CaptureQueriesContext(connection) as seen:
        found = query.tail(Filters.from_query(QueryDict("q=needle")), first.id)
    assert [r.message for r in found] == ["needle two"]
    (sql,) = [q["sql"] for q in seen.captured_queries if "MATCH" in q["sql"]]
    assert "MATCH" in sql and "AND rowid >" in sql


@pytest.mark.django_db
def test_an_export_holds_what_was_counted(now_log, monkeypatch):
    """Records added while it streams are left out, so the count holds."""
    for n in range(5):
        now_log(f"r{n}")
    monkeypatch.setattr(query, "CHUNK", 2)
    count, chunks = query.export(Filters())
    first = next(chunks)
    now_log("added meanwhile")
    rest = [row for chunk in chunks for row in chunk]
    assert count == len(first) + len(rest) == 5
    assert "added meanwhile" not in [r.message for r in first + rest]


def test_a_checkpoint_completes_between_chunks(database_file, monkeypatch):  # noqa: F811
    """No read transaction is open between chunks, so a passive checkpoint
    on another connection copies the whole WAL back (``log ==
    checkpointed``). Inside a read it cannot, which shows the check works."""
    rows = [
        writer.make_row(
            at=time.time(), level=20, logger="t", message=f"r{n}", fields={}
        )
        for n in range(25)
    ]
    other = sqlite3.connect(database_file, isolation_level=None)
    try:
        other.executemany(writer.insert_sql("?"), rows)
        monkeypatch.setattr(query, "CHUNK", 10)
        _, chunks = query.export(Filters(), using="logfile")

        def checkpoint() -> tuple[int, int, int]:
            """Write a record, then run a passive checkpoint."""
            other.executemany(writer.insert_sql("?"), rows[:1])
            return other.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()

        streamed = 0
        for chunk in chunks:
            streamed += len(chunk)
            busy, frames, copied = checkpoint()
            assert busy == 0 and frames == copied > 0
        assert streamed == 25
        with query.short_read("logfile"):
            LogRecord.objects.using("logfile").first()
            _, frames, copied = checkpoint()
        assert copied < frames
    finally:
        other.close()


# The CSV cells.


@pytest.mark.parametrize("start", ["=", "+", "-", "@", "\t", "\r"])
def test_every_formula_start_is_protected(start):
    """A cell that could start a formula gets a leading quote."""
    assert export.protect(f"{start}HYPERLINK(1)") == f"'{start}HYPERLINK(1)"


def test_safe_cells_and_json_cells():
    """Other text is left alone; fields and details are JSON."""
    assert export.protect("Added Ana") == "Added Ana"
    assert export.protect(42) == "42"
    assert export.protect({"group": "=x"}) == '{"group": "=x"}'
    assert export.protect(["-1"]) == '["-1"]'


@pytest.mark.django_db
def test_every_cell_of_both_exports_is_protected(signed_in, now_log):
    """Message, logger, module, job and step; actor, action, target and
    outcome: each protected in the CSV a person downloads."""
    now_log("=1+1", logger="@t", module="-m", job="+j", step="\tstep")
    audit.record("@a", actor="=pat", target="+t", outcome="-o", module="\rm")
    # The audit export first, so it holds only the record above.
    trail = csv_rows(signed_in.get("/audit/export.csv"))
    assert trail[0] == list(export.COLUMNS[AUDIT])
    (row,) = trail[1:]
    assert row[2:7] == ["'=pat", "'@a", "'+t", "'-o", "'\rm"]
    logs = csv_rows(signed_in.get("/logs/export.csv"))
    assert logs[0] == list(export.COLUMNS["logs"])
    (row,) = logs[1:]
    assert [row[i] for i in (3, 4, 5, 7, 9)] == [
        "'@t",
        "'-m",
        "'+j",
        "'\tstep",
        "'=1+1",
    ]


# The endpoints.


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["logs", "audit"])
@pytest.mark.parametrize("fmt", ["csv", "jsonl"])
def test_exports_are_named_no_store_and_audited_without_content(
    signed_in, now_log, kind, fmt
):
    """The filename has the kind and the parish's date; the answer is
    ``no-store``; the audit record holds the format, filters and count."""
    now_log("uniquecontentword")
    audit.record("allowlist.add", actor="x@example.org", target="uniquetarget")
    response = signed_in.get(f"/{kind}/export.{fmt}?range=all&q=unique*")
    assert response.status_code == 200
    assert response["Content-Type"] == export.FORMATS[fmt]
    day = timezone.localdate()
    assert response["Content-Disposition"] == (
        f'attachment; filename="sync-{kind}-{day.isoformat()}.{fmt}"'
    )
    assert "no-store" in response["Cache-Control"]
    text = body(response)
    assert ("uniquecontentword" in text) == (kind == "logs")
    assert ("uniquetarget" in text) == (kind == AUDIT)
    exported = AuditRecord.objects.get(action=f"{kind}.exported")
    level = "&level=info" if kind == "logs" else ""
    assert exported.actor == "admin@example.org"
    assert exported.details == {
        "format": fmt,
        "filters": f"range=all{level}&q=unique%2A",
        "records": 1,
    }
    stored = repr(AuditRecord.objects.filter(action=f"{kind}.exported").values())
    assert "uniquecontentword" not in stored and "uniquetarget" not in stored


@pytest.mark.django_db
def test_jsonl_has_one_record_per_line(signed_in, now_log):
    """Each line is one record's JSON, newest first."""
    now_log("first", fields={"count": 1})
    now_log("second")
    lines = body(signed_in.get("/logs/export.jsonl")).splitlines()
    records = [json.loads(line) for line in lines]
    assert [r["message"] for r in records] == ["second", "first"]
    assert records[1]["fields"] == {"count": 1} and records[1]["level"] == "INFO"
    assert records[1]["at"].endswith("Z")


@pytest.mark.django_db
@pytest.mark.parametrize("fmt", ["csv", "jsonl"])
def test_a_lone_surrogate_never_cuts_an_export_short(signed_in, fmt):
    """A stored lone surrogate is written as its escape, so the whole
    streamed answer encodes and the records after it arrive too."""
    audit.record("test.surrogate", details={"name": "bad\ud800name"})
    audit.record("test.after", details={"name": "café"})
    text = body(signed_in.get(f"/audit/export.{fmt}"))
    assert "test.surrogate" in text and "test.after" in text
    assert "\\ud800" in text and "café" in text


@pytest.mark.django_db
def test_exports_carry_no_secret(signed_in):
    """Log fields (redacted by the handler) and audit details (redacted by
    the safety net) never reach an export, in any encoding."""
    value = SECRET.decode()
    logging.getLogger("parishkit.sync.tests").warning(
        "stored", extra={"fields": {"password": value, "nested": {"api_key": value}}}
    )
    assert logbook.flush()
    audit.record("credential.set", details={"token": value, "value": value})
    texts = [
        body(signed_in.get(f"/{kind}/export.{fmt}?range=all"))
        for kind in ("logs", "audit")
        for fmt in ("csv", "jsonl")
    ]
    assert all("redacted" in text for text in texts)
    assert leaked(SECRET, *texts) == []


@pytest.mark.django_db
def test_the_tail_endpoint(signed_in, now_log):
    """Records after ``after``, oldest first, with the next cursor."""
    first = now_log("first")
    later = [now_log(f"later {n}", level=30) for n in range(3)]
    response = signed_in.get(f"/logs/tail.json?after={first.id}&level=warning")
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    answer = response.json()
    assert [r["id"] for r in answer["records"]] == [r.id for r in later]
    assert (answer["last"], answer["more"]) == (later[-1].id, False)
    empty = signed_in.get(f"/logs/tail.json?after={later[-1].id}").json()
    assert empty == {"records": [], "last": later[-1].id, "more": False}


@pytest.mark.django_db
def test_the_tail_says_when_more_are_waiting(signed_in, now_log, monkeypatch):
    """At most ``TAIL_LIMIT`` records; ``more`` says others wait."""
    monkeypatch.setattr(query, "TAIL_LIMIT", 2)
    made = [now_log(f"r{n}") for n in range(3)]
    answer = signed_in.get("/logs/tail.json?after=0").json()
    assert [r["id"] for r in answer["records"]] == [made[0].id, made[1].id]
    assert (answer["last"], answer["more"]) == (made[1].id, True)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "url",
    [
        "/logs/export.csv?q=%22open",
        "/audit/export.jsonl?range=2w",
        "/logs/tail.json?after=1&q=%22open",
        "/logs/tail.json?after=x",
        "/logs/tail.json",
    ],
)
def test_bad_filters_are_400_with_the_message(signed_in, url):
    """Never a 500: the script, and the tail, get JSON with the message."""
    response = signed_in.get(url, headers=SCRIPT)
    assert response.status_code == 400
    assert "no-store" in response["Cache-Control"]
    answer = response.json()
    assert answer["error"] == "bad_filters"
    assert answer["message"] == next(iter(answer["fields"].values()))
    assert not AuditRecord.objects.filter(action__endswith=".exported").exists()


@pytest.mark.django_db
def test_a_browser_export_with_bad_filters_gets_a_page(signed_in):
    """A download the browser asked for itself gets a page in Sync's frame."""
    response = signed_in.get("/logs/export.csv?q=%22open")
    assert response.status_code == 400
    assert response["Content-Type"].startswith("text/html")
    assert "The filters weren&#x27;t applied" in response.content.decode()
    assert search.UNBALANCED.replace('"', "&quot;") in response.content.decode()


@pytest.mark.django_db
def test_a_refused_search_is_400_not_500(signed_in, monkeypatch):
    """SQLite refusing the expression is the plain message, for both."""
    monkeypatch.setattr(search, "to_match", lambda text: '"unterminated')
    for url in ("/logs/export.csv?q=x", "/logs/tail.json?after=0&q=x"):
        response = signed_in.get(url, headers=SCRIPT)
        assert response.status_code == 400
        assert response.json()["message"] == search.FAILED


@pytest.mark.django_db
def test_fuzzed_search_text_never_gives_a_server_error(signed_in, now_log):
    """The endpoints answer 200 or 400 for any search text."""
    now_log("salt and pepper")
    for text in fuzz_strings(150, seed=30):
        # As a browser or a hand-made address could send it: lone
        # surrogates as the invalid UTF-8 bytes they would be.
        q = quote_from_bytes(text.encode("utf-8", "surrogatepass"))
        for url in ("/logs/tail.json?after=0", "/audit/export.jsonl?range=all"):
            response = signed_in.get(f"{url}&q={q}", headers=SCRIPT)
            assert response.status_code in (200, 400), repr(text)
            if response.status_code == 200 and url.endswith("jsonl"):
                body(response)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "url", ["/logs/export.csv", "/audit/export.jsonl", "/logs/tail.json?after=0"]
)
def test_sign_in_is_required(client, url):
    """Signed out: a browser is sent to sign in; a script gets 401."""
    response = client.get(url)
    assert response.status_code == 302 and "/sign-in/" in response["Location"]
    response = client.get(url, headers=SCRIPT)
    assert response.status_code == 401
    assert response.json()["error"] == "signed_out"


@pytest.mark.django_db
def test_only_reads_are_answered(signed_in):
    """GET only (and HEAD); a POST is refused."""
    assert signed_in.post("/logs/export.csv").status_code == 405


@pytest.mark.django_db
def test_exports_and_the_tail_work_during_maintenance(signed_in, settings, tmp_path):
    """Reads are never refused by the maintenance barrier."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.touch()
    assert signed_in.get("/logs/export.csv").status_code == 200
    assert signed_in.get("/logs/tail.json?after=0").status_code == 200
