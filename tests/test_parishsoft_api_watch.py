"""Tests for pk-parishsoft-api-watch (#2088).

Every source is a small synthetic document written here and served by a
fake fetcher, so no test touches the network.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import re
from pathlib import Path

import pytest
import requests

from parishkit import parishsoft_api_watch as watch

V2 = watch.DEFAULT_OPENAPI_URLS["openapi-v2"]
V1 = watch.DEFAULT_OPENAPI_URLS["openapi-v1"]
SEARCH = "https://support.parishsoft.com/api/v2/help_center/articles/search.json"
NOW = dt.datetime(2026, 12, 5, 12, 0, tzinfo=dt.UTC)


def v2_spec() -> dict:
    """A tiny OpenAPI 3 document with one used and one unused operation."""
    ok = {"description": "OK"}
    return {
        "openapi": "3.0.1",
        "info": {"title": "Test API", "version": "2.0"},
        "paths": {
            "/api/v2/families/search": {
                "post": {
                    "requestBody": {
                        "content": {
                            "application/json": {
                                "schema": {
                                    "$ref": "#/components/schemas/FamilySearchRequest"
                                }
                            }
                        }
                    },
                    "responses": {
                        "200": {
                            **ok,
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "$ref": "#/components/schemas/FamilyList"
                                    }
                                }
                            },
                        }
                    },
                }
            },
            "/api/v2/test": {"get": {"responses": {"200": ok}}},
        },
        "components": {
            "schemas": {
                "FamilySearchRequest": {
                    "type": "object",
                    "properties": {"pageSize": {"type": "integer"}},
                },
                "FamilyList": {
                    "type": "array",
                    "items": {"$ref": "#/components/schemas/Family"},
                },
                "Family": {
                    "type": "object",
                    "properties": {"familyDUID": {"type": "integer"}},
                },
                "Unused": {"type": "object", "properties": {"x": {"type": "string"}}},
            }
        },
    }


def v1_spec() -> dict:
    """A tiny Swagger-style v1 document."""
    return {
        "openapi": "3.0.1",
        "info": {"title": "Test API v1", "version": "v1"},
        "paths": {"/api/Families": {"get": {"responses": {"200": {}}}}},
        "components": {"schemas": {}},
    }


ARTICLE_BODY = (
    "<p>This article lists recent changes.</p>"
    '<h2 id="a">November 4, 2026 - Version 5.0.82</h2>'
    "<h4>Enhancements</h4><ul><li>Batches can be reversed.</li></ul>"
    "<h2>Oct. 21, 2026&nbsp;– Version 5.0.81</h2>"
    "<p>Fixes to <strong>reports</strong>.</p>"
)


def article(body: str = ARTICLE_BODY, updated_at: str = "2026-11-04T10:00:28Z"):
    """A help-center article object like the public API's."""
    return {
        "id": 101,
        "title": "What's New in ParishSOFT Family Suite - 2026",
        "html_url": "https://support.example/hc/articles/101",
        "updated_at": updated_at,
        "body": body,
    }


class FakeSources:
    """Serve synthetic documents by URL; an exception value is raised."""

    def __init__(self):
        """Start with the base v2 and v1 documents and one article."""
        self.docs = {V2: v2_spec(), V1: v1_spec()}
        self.articles = [article(), {"id": 7, "title": "Other", "body": "<p>x</p>"}]
        self.errors: dict[str, Exception] = {}
        # IDs that exist when fetched directly although the search omits them.
        self.hidden: dict[int, dict] = {}
        self.calls: list[tuple[str, dict | None]] = []

    def __call__(self, url, params=None):
        """Return the bytes for ``url``, as the HTTP fetcher would."""
        self.calls.append((url, params))
        if url in self.errors:
            raise self.errors[url]
        if url == SEARCH:
            return json.dumps({"results": self.articles}).encode()
        if url not in self.docs and url.endswith(".json") and "/articles/" in url:
            article_id = int(url.rsplit("/", 1)[1].removesuffix(".json"))
            if article_id not in self.hidden:
                raise watch.FetchError(f"{url} answered HTTP 404")
            return json.dumps({"article": self.hidden[article_id]}).encode()
        return json.dumps(self.docs[url]).encode()


def settings(tmp_path: Path, **overrides) -> watch.WatchSettings:
    """Default settings with the cache under ``tmp_path``."""
    values = {
        "cache_dir": tmp_path / "cache",
        "openapi_urls": watch.DEFAULT_OPENAPI_URLS,
        "help_center_url": watch.DEFAULT_HELP_CENTER_URL,
        "release_notes_query": watch.DEFAULT_RELEASE_NOTES_QUERY,
        "release_notes_title": re.compile(watch.DEFAULT_RELEASE_NOTES_TITLE, re.I),
    }
    values.update(overrides)
    return watch.WatchSettings(**values)


@pytest.fixture
def references(monkeypatch):
    """Make the synthetic documents match the first-run reference hashes."""
    sources = FakeSources()
    monkeypatch.setattr(
        watch,
        "REFERENCE_RAW_SHA256",
        {
            "openapi-v2": hashlib.sha256(sources(V2)).hexdigest(),
            "openapi-v1": hashlib.sha256(sources(V1)).hexdigest(),
        },
    )


def baseline(tmp_path: Path) -> FakeSources:
    """Record a first-run baseline and return the sources for the next run."""
    sources = FakeSources()
    code, _report = watch.run_watch(settings(tmp_path), sources, now=NOW)
    assert code == watch.EXIT_UNCHANGED
    return sources


def test_first_run_records_a_baseline(tmp_path, references):
    """A first run stores every snapshot and reports no change."""
    code, report = watch.run_watch(settings(tmp_path), FakeSources(), now=NOW)

    assert code == watch.EXIT_UNCHANGED
    assert "no change" in report.splitlines()[0]
    assert "openapi-v2: first run: baseline recorded (2 paths, 4 schemas)" in report
    assert "matches the 2026-12-05 reference" in report
    assert "release-notes: first run: baseline recorded (1 articles, 3 entries)" in (
        report
    )
    cache = tmp_path / "cache"
    stored = json.loads((cache / "openapi-v2.json").read_text())
    assert stored == v2_spec()
    notes = json.loads((cache / "release-notes.json").read_text())
    assert list(notes) == ["101"]  # the title filter drops "Other"
    state = json.loads((cache / "state.json").read_text())
    assert state["sources"]["openapi-v2"]["sha256"] == watch.sha256_text(
        watch.canonical_json(v2_spec())
    )
    assert len(list((cache / "history").iterdir())) == 3
    assert (cache / "last-report.txt").read_text() == report


def test_first_run_reports_a_change_since_the_reference(tmp_path):
    """Without a snapshot, a document unlike the #2087 reference is a change."""
    code, report = watch.run_watch(settings(tmp_path), FakeSources(), now=NOW)

    assert code == watch.EXIT_CHANGED
    assert "differs from the 2026-12-05 reference" in report


def test_no_change(tmp_path, references):
    """Identical sources (in any key order) give exit 0 and no new history."""
    sources = baseline(tmp_path)
    sources.docs[V2] = dict(reversed(list(v2_spec().items())))
    # A new updated_at alone is not a change.
    sources.articles[0] = article(updated_at="2026-12-01T00:00:00Z")

    code, report = watch.run_watch(settings(tmp_path), sources, now=NOW)

    assert code == watch.EXIT_UNCHANGED
    assert "openapi-v2: unchanged (2 paths, 4 schemas)" in report
    assert "release-notes: unchanged" in report
    assert len(list((tmp_path / "cache" / "history").iterdir())) == 3
    notes = json.loads((tmp_path / "cache" / "release-notes.json").read_text())
    assert notes["101"]["updated_at"] == "2026-12-01T00:00:00Z"


def test_path_added(tmp_path, references):
    """A new path and operation are reported; exit 1; a history copy is kept."""
    sources = baseline(tmp_path)
    sources.docs[V2]["paths"]["/api/v2/members/quick-search"] = {
        "post": {"responses": {"200": {"description": "OK"}}}
    }
    sources.docs[V2]["paths"]["/api/v2/families/search"]["post"]["parameters"] = [
        {"in": "query", "name": "debug"}
    ]

    later = NOW + dt.timedelta(days=7)
    code, report = watch.run_watch(settings(tmp_path), sources, now=later)

    assert code == watch.EXIT_CHANGED
    assert "CHANGED" in report.splitlines()[0]
    assert "paths added (1):\n    - /api/v2/members/quick-search" in report
    assert "operations added (1):\n    - POST /api/v2/members/quick-search" in report
    # families/search is in parishsoft.PARISHKIT_V2_OPERATIONS, so it is
    # marked as used by ParishKit.
    assert "* POST /api/v2/families/search\n        parameters added: query:debug" in (
        report
    )
    assert "(* = used by ParishKit)" in report
    assert "openapi-v1: unchanged" in report
    history = tmp_path / "cache" / "history"
    assert (history / "20261212T120000Z-openapi-v2.json").is_file()


def test_schema_changed(tmp_path, references):
    """Schema changes list properties; a schema reached through $ref is used."""
    sources = baseline(tmp_path)
    schemas = sources.docs[V2]["components"]["schemas"]
    schemas["Family"]["properties"]["registrationStatus"] = {"type": "string"}
    schemas["Family"]["required"] = ["familyDUID"]
    schemas["Unused"]["description"] = "now documented"
    del schemas["FamilySearchRequest"]["properties"]["pageSize"]
    sources.docs[V2]["info"]["version"] = "2.1"

    code, report = watch.run_watch(settings(tmp_path), sources, now=NOW)

    assert code == watch.EXIT_CHANGED
    assert "info.version: '2.0' -> '2.1'" in report
    lines = report.splitlines()
    start = lines.index("  schemas changed (3):")
    # Used schemas come first: Family is reached through FamilyList's items.
    assert lines[start + 1 : start + 8] == [
        "    * Family",
        "        properties added: registrationStatus",
        "        now required: familyDUID",
        "    * FamilySearchRequest",
        "        properties removed: pageSize",
        "    - Unused",
        "        other fields changed: description",
    ]


def test_enum_values_added_and_removed(tmp_path, references):
    """Enum values added or removed are named, for a schema and a property."""
    sources = baseline(tmp_path)
    schemas = sources.docs[V2]["components"]["schemas"]
    schemas["Unused"]["enum"] = [0, 1]
    schemas["Family"]["properties"]["status"] = {"type": "string", "enum": ["A"]}
    second = watch.run_watch(settings(tmp_path), sources, now=NOW)
    assert second[0] == watch.EXIT_CHANGED

    schemas["Unused"]["enum"] = [1, 2]
    schemas["Family"]["properties"]["status"]["enum"] = ["A", "B"]
    code, report = watch.run_watch(settings(tmp_path), sources, now=NOW)

    assert code == watch.EXIT_CHANGED
    assert (
        "    * Family\n"
        "        properties changed: status\n"
        '        property status enum values added: "B"\n'
        "    - Unused\n"
        "        enum values added: 2\n"
        "        enum values removed: 0\n"
    ) in report
    assert "other fields changed" not in report


def test_enum_reorder_is_another_field_change():
    """A reordered enum, with no value added or removed, is still reported."""
    assert watch._schema_details({"enum": [1, 2]}, {"enum": [2, 1]}) == [
        "other fields changed: enum"
    ]


def test_history_keeps_the_newest_copies(tmp_path, references):
    """Each source keeps its newest history_keep copies; others stay."""
    sources = baseline(tmp_path)
    history = tmp_path / "cache" / "history"
    (history / "notes.txt").write_text("a person's file")
    for week in range(1, 4):
        sources.docs[V2]["info"]["description"] = f"week {week}"
        later = NOW + dt.timedelta(days=7 * week)
        code, _report = watch.run_watch(
            settings(tmp_path, history_keep=2), sources, now=later
        )
        assert code == watch.EXIT_CHANGED

    assert sorted(p.name for p in history.iterdir()) == [
        "20261205T120000Z-openapi-v1.json",
        "20261205T120000Z-release-notes.json",
        "20261219T120000Z-openapi-v2.json",
        "20261226T120000Z-openapi-v2.json",
        "notes.txt",
    ]


def test_a_failed_prune_only_warns(tmp_path, monkeypatch, caplog, references):
    """A history copy that cannot be removed leaves the result unchanged."""
    sources = baseline(tmp_path)
    sources.docs[V2]["info"]["description"] = "changed"

    def refuse(self, missing_ok=False):
        """Fail like a read-only directory would."""
        raise PermissionError("read-only")

    monkeypatch.setattr(Path, "unlink", refuse)
    code, report = watch.run_watch(
        settings(tmp_path, history_keep=1), sources, now=NOW + dt.timedelta(days=7)
    )

    assert code == watch.EXIT_CHANGED
    assert "Could not prune openapi-v2 history: read-only" in caplog.text
    assert (tmp_path / "cache" / "last-report.txt").read_text() == report


def test_article_updated(tmp_path, references):
    """New and edited entries are reported with the API paths they name."""
    sources = baseline(tmp_path)
    sources.articles[0] = article(
        body=ARTICLE_BODY.replace("Fixes to", "Fixes and members/quick-search to")
        + "<h2>December 2, 2026 - Version 5.0.83</h2>"
        "<p>The <code>/api/v2/families/search</code> endpoint is faster.</p>",
        updated_at="2026-12-02T09:00:00Z",
    )

    code, report = watch.run_watch(settings(tmp_path), sources, now=NOW)

    assert code == watch.EXIT_CHANGED
    assert (
        "  article changed: What's New in ParishSOFT Family Suite - 2026 "
        "(updated 2026-12-02T09:00:00Z)\n"
        "    + December 2, 2026 - Version 5.0.83\n"
        "        names: families/search\n"
        "    ~ Oct. 21, 2026 – Version 5.0.81\n"
    ) in report
    # members/quick-search is in no stored document, so it is not linked.
    assert "names: members/quick-search" not in report


def test_article_removed_and_added(tmp_path, references):
    """A disappearing article and a new one are both reported."""
    sources = baseline(tmp_path)
    sources.articles = [
        {
            **article(),
            "id": 202,
            "title": "What's New in ParishSOFT Family Suite - 2027",
        }
    ]

    code, report = watch.run_watch(settings(tmp_path), sources, now=NOW)

    assert code == watch.EXIT_CHANGED
    assert "article removed: What's New in ParishSOFT Family Suite - 2026" in report
    assert "new article: What's New in ParishSOFT Family Suite - 2027" in report


def test_article_missing_from_search_is_not_called_removed(tmp_path, references):
    """An article the search omits but a direct fetch still finds is not removed."""
    sources = baseline(tmp_path)
    sources.hidden[101] = sources.articles[0]
    sources.articles = [
        {
            **article(),
            "id": 202,
            "title": "What's New in ParishSOFT Family Suite - 2027",
        }
    ]

    code, report = watch.run_watch(settings(tmp_path), sources, now=NOW)

    assert code == watch.EXIT_CHANGED
    assert "article removed" not in report
    assert (
        "article not in this run's search results: "
        "What's New in ParishSOFT Family Suite - 2026"
    ) in report


def test_unconfirmed_removal_when_the_direct_fetch_fails(tmp_path, references):
    """A failure other than 404 does not confirm a removal either."""
    sources = baseline(tmp_path)
    sources.articles = [
        {
            **article(),
            "id": 202,
            "title": "What's New in ParishSOFT Family Suite - 2027",
        }
    ]
    url = "https://support.parishsoft.com/api/v2/help_center/en-us/articles/101.json"
    sources.errors[url] = watch.FetchError(f"{url} answered HTTP 403")

    _code, report = watch.run_watch(settings(tmp_path), sources, now=NOW)

    assert "article removed" not in report
    assert "article not in this run's search results" in report


def test_parameter_and_required_reorders_have_detail_lines():
    """A pure reorder is reported, never as an entry with no detail."""
    one, two = {"in": "query", "name": "a"}, {"in": "query", "name": "b"}
    assert watch._operation_details(
        ({"parameters": [one, two]}, []), ({"parameters": [two, one]}, [])
    ) == ["parameter order changed"]
    assert watch._schema_details(
        {"required": ["a", "b"]}, {"required": ["b", "a"]}
    ) == ["required order changed"]


def test_fetch_failure_keeps_other_sources(tmp_path, references):
    """A failed fetch gives exit 3; other sources are still compared and saved."""
    sources = baseline(tmp_path)
    before = (tmp_path / "cache" / "openapi-v2.json").read_text()
    sources.errors[V2] = watch.FetchError(f"{V2} answered HTTP 403")
    sources.docs[V1]["paths"]["/api/Members"] = {"get": {"responses": {}}}

    code, report = watch.run_watch(settings(tmp_path), sources, now=NOW)

    assert code == watch.EXIT_FETCH_FAILED
    assert "FETCH FAILED" in report.splitlines()[0]
    assert "openapi-v2: fetch failed:" in report
    assert "paths added (1):\n    - /api/Members" in report
    assert (tmp_path / "cache" / "openapi-v2.json").read_text() == before


@pytest.mark.parametrize(
    "body",
    [
        b"<html>blocked</html>",
        b'{"openapi": "3.0.1"}',
        b"[]",
        b'{"openapi": "3", "paths": {"/a": []}}',
        b'{"openapi": "3", "paths": {}, "components": []}',
        b'{"openapi": "3", "paths": {}, "components": {"schemas": []}}',
        b'{"openapi": "3", "paths": {"/a": {"get": {"responses": []}}}}',
        b'{"openapi": "3", "paths": {"/a": {"get": {"parameters": {}}}}}',
        b'{"openapi": "3", "paths": {}, "definitions": {"A": {"required": [{}]}}}',
        b'{"openapi": "3", "paths": {}, "definitions": {"A": {"properties": []}}}',
    ],
)
def test_a_body_that_is_not_an_openapi_document_is_a_fetch_failure(tmp_path, body):
    """HTML, a document without paths and a list all fail that source."""
    sources = FakeSources()
    fetch = lambda url, params=None: body if url == V1 else sources(url, params)  # noqa: E731

    code, report = watch.run_watch(settings(tmp_path), fetch, now=NOW)

    assert code == watch.EXIT_FETCH_FAILED
    assert "openapi-v1: fetch failed:" in report
    assert not (tmp_path / "cache" / "openapi-v1.json").exists()


def test_a_failed_write_loses_no_change(tmp_path, monkeypatch, capsys, references):
    """If storing fails part-way, the next run still reports the change.

    A file where the history directory belongs makes the history write fail
    after every source was compared; the current snapshots and the state
    must stay as they were.
    """
    sources = baseline(tmp_path)
    cache = tmp_path / "cache"
    state_before = (cache / "state.json").read_text()
    snapshot_before = (cache / "openapi-v2.json").read_text()
    sources.docs[V2]["paths"]["/api/v2/members/quick-search"] = {"post": {}}
    (cache / "history").rename(cache / "history-moved")
    (cache / "history").write_text("not a directory")
    args = ["--cache-dir", str(cache)]

    assert watch.main(args, fetcher=sources) == 2
    assert (cache / "openapi-v2.json").read_text() == snapshot_before
    assert (cache / "state.json").read_text() == state_before

    (cache / "history").unlink()
    assert watch.main(args, fetcher=sources) == watch.EXIT_CHANGED
    assert "/api/v2/members/quick-search" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("name", "text", "message"),
    [
        ("state.json", "{not json", "is corrupt"),
        ("state.json", '{"sources": []}', "is not a watch state file"),
        ("openapi-v2.json", "", "is corrupt"),
        ("openapi-v2.json", '{"openapi": "3", "paths": []}', "paths is not"),
        ("release-notes.json", '{"101": {"title": 1}}', "not a release-notes"),
    ],
)
def test_corrupt_stored_files_are_configuration_errors(
    tmp_path, capsys, references, name, text, message
):
    """A damaged cache exits 2 with a message, never 1 ("changed")."""
    baseline(tmp_path)
    (tmp_path / "cache" / name).write_text(text)

    code = watch.main(["--cache-dir", str(tmp_path / "cache")], fetcher=FakeSources())

    assert code == 2
    assert message in capsys.readouterr().err


def test_path_item_fields_and_entry_order(tmp_path, references):
    """Path-level fields and reordered entries each get a detail line."""
    sources = baseline(tmp_path)
    sources.docs[V2]["paths"]["/api/v2/test"]["summary"] = "Availability"
    first, second = re.split(r"(?=<h2>Oct)", ARTICLE_BODY)
    intro, newest = re.split(r"(?=<h2 id)", first)
    sources.articles[0] = article(body=intro + second + newest)

    code, report = watch.run_watch(settings(tmp_path), sources, now=NOW)

    assert code == watch.EXIT_CHANGED
    assert (
        "paths changed (1):\n    - /api/v2/test\n        path fields changed: summary"
    ) in report
    assert "    entries reordered" in report


def test_overlapping_runs_are_refused(tmp_path):
    """A run that finds the lock held stops at once with a ConfigError."""
    import fcntl
    import os

    cache = tmp_path / "cache"
    cache.mkdir()
    fd = os.open(cache / "lock", os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(watch.ConfigError, match="another .* run is using"):
            watch.run_watch(settings(tmp_path), FakeSources(), now=NOW)
    finally:
        os.close(fd)
    assert not (cache / "state.json").exists()


def test_failures_log_as_warnings_when_slack_gets_the_report(tmp_path, caplog):
    """With notify_slack, a fetch failure is not also an ERROR log record."""
    sources = FakeSources()
    sources.errors[V1] = watch.FetchError("refused")
    with caplog.at_level("DEBUG", logger="parishkit.parishsoft_api_watch"):
        watch.run_watch(settings(tmp_path, notify_slack=True), sources, now=NOW)
        watch.run_watch(settings(tmp_path / "b"), sources, now=NOW)
    levels = [r.levelname for r in caplog.records if "refused" in r.getMessage()]
    assert levels == ["WARNING", "ERROR"]


def test_no_matching_article_is_a_fetch_failure(tmp_path):
    """An empty search must not read as "every release note was removed"."""
    sources = FakeSources()
    sources.articles = [{"id": 7, "title": "Other", "body": "<p>x</p>"}]

    code, report = watch.run_watch(settings(tmp_path), sources, now=NOW)

    assert code == watch.EXIT_FETCH_FAILED
    assert "release-notes: fetch failed: no release-note article matched" in report


def test_configured_article_ids_are_fetched(tmp_path):
    """An article ID outside the search results is fetched by itself."""
    sources = FakeSources()
    url = "https://support.parishsoft.com/api/v2/help_center/en-us/articles/55.json"
    extra = {"id": 55, "title": "Family Suite API (V2)", "body": "<h2>A</h2><p>b</p>"}
    sources.docs[url] = {"article": extra}

    watch.run_watch(settings(tmp_path, article_ids=(55, 101)), sources, now=NOW)

    notes = json.loads((tmp_path / "cache" / "release-notes.json").read_text())
    assert sorted(notes) == ["101", "55"]
    assert (url, None) in sources.calls
    query = {"query": watch.DEFAULT_RELEASE_NOTES_QUERY, "per_page": "100"}
    assert sources.calls.count((SEARCH, query)) == 1


def test_split_entries():
    """Entries split at the top heading level and carry dates and versions."""
    entries = watch.split_entries(ARTICLE_BODY)

    assert [e["heading"] for e in entries] == [
        "(introduction)",
        "November 4, 2026 - Version 5.0.82",
        "Oct. 21, 2026 – Version 5.0.81",
    ]
    assert entries[1]["text"] == "Enhancements\nBatches can be reversed."
    assert entries[1]["dates"] == ["2026-11-04"]
    assert entries[2]["dates"] == ["2026-10-21"]
    assert entries[2]["versions"] == ["5.0.81"]
    assert entries[2]["sha256"] == watch.sha256_text("Fixes to reports.")


def test_article_text_skips_script_and_style():
    """Script and style content is not release-note text."""
    entries = watch.split_entries(
        "<style>p { color: red }</style><h2>Oct. 1, 2026</h2>"
        "<p>Real text.</p><script>var x = 1;</script>"
    )

    assert [e["text"] for e in entries] == ["Real text."]
    assert "color" not in json.dumps(entries) and "var x" not in json.dumps(entries)


def test_normalize_spec_drops_volatile_fields():
    """Dropped dotted keys do not reach the snapshot or its hash."""
    doc = v2_spec()
    doc["info"]["x-generated"] = "2026-12-05T00:00:00Z"
    normalized = watch.normalize_spec(doc, drop=("info.x-generated", "no.such"))
    assert normalized == v2_spec()
    assert doc["info"]["x-generated"]  # the input is not modified


def test_linked_paths_needs_whole_path():
    """A path is linked only when the note names it as a whole."""
    keys = ["members/{}", "members/{}/contact", "test", "families/search"]
    text = "Use /api/v2/members/{memberDUID}/contact; families/searches differ."
    assert watch.linked_paths(text, keys) == ["members/{}/contact"]


class FakeResponse:
    """A streamed requests response with a status and a body."""

    def __init__(self, status: int, body: bytes = b"{}"):
        self.status_code, self.body = status, body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, size):
        """Yield the body in one chunk."""
        yield self.body


def test_http_fetcher_retries_server_errors(monkeypatch):
    """5xx and 429 answers are retried, then reported as a fetch failure."""
    answers = [FakeResponse(503), FakeResponse(429), FakeResponse(200, b'{"a": 1}')]
    seen = []

    def fake_get(url, **kwargs):
        seen.append((url, kwargs["params"], kwargs["headers"]["User-Agent"]))
        return answers.pop(0)

    monkeypatch.setattr(requests, "get", fake_get)
    fetch = watch.http_fetcher(5, sleep=lambda seconds: None)
    assert fetch("https://example.test/a", {"q": "1"}) == b'{"a": 1}'
    assert len(seen) == 3
    assert seen[0][2].startswith("pk-parishsoft-api-watch/")

    answers[:] = [FakeResponse(500)] * 3
    with pytest.raises(watch.FetchError, match="HTTP 500"):
        fetch("https://example.test/a")


def test_http_fetcher_stops_a_slow_body(monkeypatch):
    """A body still arriving after the timeout fails, naming limit and time."""
    clock = iter([100.0, 101.0, 107.5])

    class Slow(FakeResponse):
        def iter_content(self, size):
            yield b"{"
            yield b"}"

    monkeypatch.setattr(watch.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(requests, "get", lambda url, **kw: Slow(200))
    fetch = watch.http_fetcher(5, sleep=lambda seconds: None)
    with pytest.raises(watch.FetchError, match="stopped after 8 s: the limit is 5 s"):
        fetch("https://example.test/a")


def test_http_fetcher_does_not_retry_refusals(monkeypatch):
    """A 403 fails at once; so do oversized bodies and request errors."""
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return FakeResponse(403)

    monkeypatch.setattr(requests, "get", fake_get)
    fetch = watch.http_fetcher(5, sleep=lambda seconds: None)
    with pytest.raises(watch.FetchError, match="HTTP 403"):
        fetch("https://example.test/a")
    assert len(calls) == 1

    monkeypatch.setattr(watch, "MAX_RESPONSE_BYTES", 3)
    monkeypatch.setattr(requests, "get", lambda url, **kw: FakeResponse(200, b"long"))
    with pytest.raises(watch.FetchError, match="more than 3 bytes"):
        fetch("https://example.test/a")

    def invalid(url, **kwargs):
        raise requests.exceptions.InvalidURL("bad")

    monkeypatch.setattr(requests, "get", invalid)
    with pytest.raises(watch.FetchError, match="bad"):
        fetch("https://example.test/a")


# --- The command line -------------------------------------------------------


def test_main_stores_snapshots_under_parishkit_root(
    tmp_path, monkeypatch, capsys, references
):
    """Default paths follow PARISHKIT_ROOT; the report is printed."""
    monkeypatch.setenv("PARISHKIT_ROOT", str(tmp_path / "root"))

    code = watch.main([], fetcher=FakeSources())

    assert code == watch.EXIT_UNCHANGED
    cache = tmp_path / "root" / "cache" / "parishsoft-api"
    assert (cache / "openapi-v2.json").is_file()
    assert (cache / "state.json").is_file()
    assert "openapi-v2: first run: baseline recorded" in capsys.readouterr().out


def test_cache_dir_from_cli_and_yaml(tmp_path, monkeypatch, references):
    """--cache-dir wins over YAML; a relative YAML path is beside the config."""
    monkeypatch.setenv("PARISHKIT_ROOT", str(tmp_path / "root"))
    config = tmp_path / "conf" / "watch.yaml"
    config.parent.mkdir()
    config.write_text("parishsoft_api_watch:\n  cache_dir: snapshots\n")

    assert watch.main(["--config", str(config)], fetcher=FakeSources()) == 0
    assert (tmp_path / "conf" / "snapshots" / "openapi-v2.json").is_file()

    cli_dir = tmp_path / "cli"
    args = ["--config", str(config), "--cache-dir", str(cli_dir)]
    assert watch.main(args, fetcher=FakeSources()) == 0
    assert (cli_dir / "openapi-v2.json").is_file()
    assert not (tmp_path / "root" / "cache").exists()


def test_main_exit_code_for_a_fetch_failure_and_slack_notice(
    tmp_path, monkeypatch, capsys, references
):
    """A failure exits 3 and, with notify_slack, posts the report to Slack."""
    import parishkit.logging
    import parishkit.notify.slack as slack

    sent = []

    class FakeNotifier:
        def __init__(self, *, token, channel):
            sent.append((token, channel))

        def send(self, text):
            sent.append(text)

    monkeypatch.setattr(slack, "SlackNotifier", FakeNotifier)
    # The shared log handler must not reach Slack either.
    monkeypatch.setattr(parishkit.logging, "SlackNotifier", lambda **kw: None)
    token = tmp_path / "token"
    token.write_text("xoxb-test\n")
    sources = FakeSources()
    sources.errors[SEARCH] = watch.FetchError("connection refused")
    args = [
        "--cache-dir",
        str(tmp_path / "cache"),
        "--slack-token-file",
        str(token),
        "--slack-channel",
        "#watch",
        "--notify-slack",
    ]

    assert watch.main(args, fetcher=sources) == watch.EXIT_FETCH_FAILED
    assert sent[0] == ("xoxb-test", "#watch")
    assert "release-notes: fetch failed: connection refused" in sent[1]
    capsys.readouterr()

    # Nothing changed and nothing failed: no notice.
    sent.clear()
    assert watch.main(args, fetcher=FakeSources()) == watch.EXIT_UNCHANGED
    assert sent == []


def test_notify_slack_requires_slack_settings(tmp_path, capsys):
    """notify_slack without a token and channel is a configuration error."""
    args = ["--cache-dir", str(tmp_path), "--notify-slack"]
    assert watch.main(args, fetcher=FakeSources()) == 2
    assert "notify_slack needs" in capsys.readouterr().err


@pytest.mark.parametrize(
    "section",
    [
        {"unknown": 1},
        {"article_ids": ["12"]},
        {"timeout_seconds": 0},
        {"timeout_seconds": 601},
        {"timeout_seconds": 1.5},
        {"timeout_seconds": True},
        {"history_keep": 0},
        {"history_keep": "52"},
        {"notify_slack": "yes"},
        {"openapi_urls": {"release-notes": "https://example.test"}},
        {"openapi_urls": {"V2": "https://example.test"}},
        {"release_notes_title_pattern": "("},
    ],
)
def test_bad_settings_are_rejected(section):
    """Each invalid setting raises ConfigError with the key's name."""
    with pytest.raises(watch.ConfigError, match="parishsoft_api_watch"):
        watch._settings({"parishsoft_api_watch": copy.deepcopy(section)}, None)


def test_version(capsys):
    """--version needs no config and no network."""
    assert watch.main(["--version"]) == 0
    assert capsys.readouterr().out.startswith("pk-parishsoft-api-watch ")
