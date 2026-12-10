"""Watch ParishSOFT's published API documents and release notes (#2088).

ParishSOFT changes its API without telling its customers; the changes show
up only in the published OpenAPI documents and in the help center's "What's
New" articles. This command fetches both, keeps normalized snapshots under
the cache root (never in git), and reports what changed since the last run:

- for each OpenAPI document, a SHA-256 of the normalized document and a
  structured diff (paths, operations, parameters, responses and schemas
  added, removed or changed), with the operations ParishKit calls
  (``parishsoft.PARISHKIT_V2_OPERATIONS``) and the schemas they reference
  listed first;
- for the release notes, each article's dated entries, added, changed or
  removed, each linked to the API paths its text names.

All sources are public and need no credentials. The exit code tells cron
or a timer what happened (``EXIT_*`` below). Behavior is specified in
``docs/specs/parishsoft-api-watch/spec.md``.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser
from importlib.metadata import version
from pathlib import Path
from typing import Any

import requests

from parishkit.cli import (
    default_cache_dir,
    parser_with_common_options,
    resolve_common_options,
    run_user_facing,
)
from parishkit.config import (
    ConfigData,
    ConfigError,
    load_yaml_config,
    reject_unknown_keys,
)
from parishkit.files import atomic_write_text
from parishkit.logging import setup_logging
from parishkit.parishsoft import PARISHKIT_V2_OPERATIONS
from parishkit.retry import RetryError, RetryPolicy, TransientRetryError, retry_call

TOOL_NAME = "pk-parishsoft-api-watch"
LOGGER = logging.getLogger("parishkit.parishsoft_api_watch")

EXIT_UNCHANGED = 0
EXIT_CHANGED = 1
# 2 is the shared CLI's code for bad configuration (run_user_facing).
EXIT_FETCH_FAILED = 3

DEFAULT_OPENAPI_URLS = {
    "openapi-v2": "https://ps-fs-external-api-prod.azurewebsites.net/swagger/v2/swagger.json",
    "openapi-v1": "https://fsapi.parishsoft.app/swagger/v1/swagger.json",
}
# Only v2 is the API ParishKit calls, so only its report marks used items.
PARISHKIT_SOURCE = "openapi-v2"
DEFAULT_HELP_CENTER_URL = "https://support.parishsoft.com"
DEFAULT_RELEASE_NOTES_QUERY = "What's New in ParishSOFT Family Suite"
DEFAULT_RELEASE_NOTES_TITLE = r"^What.s New in ParishSOFT Family Suite\b"
RELEASE_NOTES = "release-notes"
# Raw SHA-256 of each document as fetched on 2026-12-05 for the #2087
# evaluation. A first run with no snapshot compares against these, so a
# change since that evaluation is still reported.
REFERENCE_RAW_SHA256 = {
    "openapi-v2": "2841b02659ec5abbf6ffc58068617be6b436795bddab031943aeb389b114c6d0",
    "openapi-v1": "127cc5583bff07686c21ce01899f30bc8c9ba74f1a4aceed69e08a8feae21e02",
}
REFERENCE_DATE = "2026-12-05"
# Dotted keys removed from each document before hashing because they change
# without the API changing. None were found on 2026-10-23 or 2026-12-05; the
# documents carry no timestamps, build numbers or ETags.
VOLATILE_FIELDS: tuple[str, ...] = ()
HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
SLACK_TEXT_LIMIT = 3500
# History copies kept per source; a weekly run keeps about a year.
DEFAULT_HISTORY_KEEP = 52
STATE_VERSION = 1

Fetcher = Callable[[str, Mapping[str, str] | None], bytes]


class FetchError(RuntimeError):
    """A source could not be fetched or did not have the expected shape."""


@dataclass(frozen=True)
class WatchSettings:
    """Resolved settings for one run, from the CLI, YAML and defaults."""

    cache_dir: Path
    openapi_urls: Mapping[str, str]
    help_center_url: str
    release_notes_query: str
    release_notes_title: re.Pattern[str]
    article_ids: tuple[int, ...] = ()
    timeout: int = 60
    notify_slack: bool = False
    history_keep: int = DEFAULT_HISTORY_KEEP


# ---------------------------------------------------------------------------
# Fetching


def http_fetcher(timeout: int, sleep: Callable[[float], None] | None = None):
    """Return a fetcher that GETs a URL with retries and size and time caps.

    429 and 5xx answers and connection errors are retried (three attempts);
    any other non-200 answer, an oversized body, an attempt slower than
    ``timeout`` seconds or an exhausted retry raises FetchError so the run
    reports the source as failed. ``requests`` applies ``timeout`` to the
    connection and to each socket read; the deadline check between reads
    also stops a body that trickles in slowly.
    """
    headers = {
        "Accept": "application/json",
        "User-Agent": f"{TOOL_NAME}/{version('parishkit')}",
    }

    def attempt(url: str, params: Mapping[str, str] | None) -> bytes:
        """Make one request and return its body, or raise."""
        started = time.monotonic()
        with requests.get(
            url, params=params, headers=headers, timeout=timeout, stream=True
        ) as response:
            if response.status_code == 429 or response.status_code >= 500:
                raise TransientRetryError(f"HTTP {response.status_code}")
            if response.status_code != 200:
                raise FetchError(f"{url} answered HTTP {response.status_code}")
            body = bytearray()
            for chunk in response.iter_content(64 * 1024):
                body.extend(chunk)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise FetchError(
                        f"{url} answered more than {MAX_RESPONSE_BYTES} bytes"
                    )
                elapsed = time.monotonic() - started
                if elapsed > timeout:
                    raise FetchError(
                        f"{url} stopped after {elapsed:.0f} s: the limit is "
                        f"{timeout} s per request"
                    )
            return bytes(body)

    def fetch(url: str, params: Mapping[str, str] | None = None) -> bytes:
        """Fetch ``url`` (with query ``params``), converting failures to FetchError."""
        kwargs = {} if sleep is None else {"sleep": sleep}
        try:
            return retry_call(
                lambda: attempt(url, params),
                policy=RetryPolicy(attempts=3, initial_delay=5.0),
                **kwargs,
            )
        except RetryError as exc:
            raise FetchError(f"{url} failed: {exc.last_exception}") from exc
        except requests.RequestException as exc:
            raise FetchError(f"{url} failed: {exc}") from exc

    return fetch


def _json(raw: bytes, what: str) -> Any:
    """Decode a JSON body, raising FetchError on anything else."""
    try:
        return json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FetchError(f"{what} is not JSON: {exc}") from exc


def _absent_or(value: Any, kind: type) -> bool:
    """Whether an optional field is missing (None) or of the given type."""
    return value is None or isinstance(value, kind)


def check_spec_shape(doc: Any, name: str) -> None:
    """Raise FetchError unless every container the diff reads has its type.

    The diff walks paths, operations, parameters, responses and schemas; a
    document with, say, a list where a mapping belongs is reported as a
    malformed source instead of crashing the run.
    """

    def bad(where: str) -> None:
        """Report the first misshapen part."""
        raise FetchError(f"{name} is not an OpenAPI document: {where}")

    if not isinstance(doc, dict) or not ("openapi" in doc or "swagger" in doc):
        bad("no openapi or swagger field")
    if not isinstance(doc.get("paths"), dict):
        bad("paths is not a mapping")
    for key in ("info", "components", "definitions"):
        if not _absent_or(doc.get(key), dict):
            bad(f"{key} is not a mapping")
    for schemas in (
        (doc.get("components") or {}).get("schemas"),
        doc.get("definitions"),
    ):
        if not _absent_or(schemas, dict):
            bad("the schemas are not a mapping")
        for schema_name, schema in (schemas or {}).items():
            if not isinstance(schema, dict):
                continue
            required = schema.get("required")
            if not _absent_or(schema.get("properties"), dict) or not (
                _absent_or(required, list)
                and all(isinstance(item, str) for item in required or [])
            ):
                bad(f"schema {schema_name}")
    for path, item in doc["paths"].items():
        if not isinstance(item, dict) or not _absent_or(item.get("parameters"), list):
            bad(f"path {path}")
        for method in HTTP_METHODS:
            operation = item.get(method)
            if operation is not None and not (
                isinstance(operation, dict)
                and _absent_or(operation.get("parameters"), list)
                and _absent_or(operation.get("responses"), dict)
            ):
                bad(f"{method.upper()} {path}")


def parse_spec(raw: bytes, name: str) -> dict[str, Any]:
    """Decode an OpenAPI (or Swagger 2) document and check its shape."""
    doc = _json(raw, name)
    check_spec_shape(doc, name)
    return doc


def check_notes_shape(notes: Any, name: str) -> None:
    """Raise ConfigError unless a stored release-notes snapshot is well formed."""
    entry_fields = ("heading", "sha256", "text")
    if not isinstance(notes, dict) or not all(
        isinstance(article, dict)
        and isinstance(article.get("title"), str)
        and isinstance(article.get("entries"), list)
        and all(
            isinstance(entry, dict)
            and all(isinstance(entry.get(key), str) for key in entry_fields)
            for entry in article["entries"]
        )
        for article in notes.values()
    ):
        raise ConfigError(f"{name} is not a release-notes snapshot")


def fetch_articles(fetch: Fetcher, settings: WatchSettings) -> list[dict[str, Any]]:
    """Find the release-note articles through the help center's public API.

    One search request finds the "What's New" articles by title (they rank
    first; only the first 100 results are read). Configured article IDs are
    fetched one by one. Finding no article at all is a failure, so a moved
    or renamed API cannot pass as "every note was removed".
    """
    api = settings.help_center_url.rstrip("/") + "/api/v2/help_center"
    search = _json(
        fetch(
            f"{api}/articles/search.json",
            {"query": settings.release_notes_query, "per_page": "100"},
        ),
        "the article search",
    )
    results = search.get("results") if isinstance(search, dict) else None
    if not isinstance(results, list):
        raise FetchError("the article search has no results list")
    articles = [
        item
        for item in results
        if isinstance(item, dict)
        and isinstance(item.get("title"), str)
        and settings.release_notes_title.search(item["title"])
    ]
    found = {item.get("id") for item in articles}
    for article_id in settings.article_ids:
        if article_id in found:
            continue
        body = _json(
            fetch(f"{api}/en-us/articles/{article_id}.json", None),
            f"article {article_id}",
        )
        article = body.get("article") if isinstance(body, dict) else None
        if not isinstance(article, dict):
            raise FetchError(f"article {article_id} has no article object")
        articles.append(article)
    if not articles:
        raise FetchError("no release-note article matched the search")
    for article in articles:
        if not isinstance(article.get("id"), int) or not isinstance(
            article.get("body"), str
        ):
            raise FetchError("a release-note article has no id or body")
    return articles


def confirm_gone(
    fetch: Fetcher, settings: WatchSettings, keys: Iterable[str]
) -> set[str]:
    """Return the article IDs among ``keys`` that a direct fetch finds gone.

    The search is relevance-ranked and capped, so an article missing from it
    may still exist. Only an HTTP 404 on ``articles/<id>.json`` confirms a
    removal; any other answer or failure leaves the article "not in the
    search results" (the safe wording, and it costs nothing to be wrong).
    """
    api = settings.help_center_url.rstrip("/") + "/api/v2/help_center"
    gone = set()
    for key in sorted(keys):
        try:
            fetch(f"{api}/en-us/articles/{key}.json", None)
        except FetchError as exc:
            if "HTTP 404" in str(exc):
                gone.add(key)
    return gone


# ---------------------------------------------------------------------------
# Normalizing


def canonical_json(value: Any) -> str:
    """Serialize with sorted keys so equal documents give equal text."""
    return json.dumps(value, sort_keys=True, indent=1, ensure_ascii=False) + "\n"


def sha256_text(text: str) -> str:
    """Return the hex SHA-256 of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_spec(
    doc: Mapping[str, Any], drop: Iterable[str] = VOLATILE_FIELDS
) -> dict[str, Any]:
    """Return a copy of ``doc`` without the dotted ``drop`` keys.

    Key order is made stable later by canonical_json; list order is kept,
    because in OpenAPI it can carry meaning (parameters, enums).
    """
    copy = json.loads(json.dumps(doc))
    for dotted in drop:
        *parents, last = dotted.split(".")
        node = copy
        for part in parents:
            node = node.get(part) if isinstance(node, dict) else None
        if isinstance(node, dict):
            node.pop(last, None)
    return copy


class _ArticleText(HTMLParser):
    """Turn article HTML into (heading level, heading, body text) sections."""

    SKIPPED = {"script", "style"}
    BLOCKS = {"p", "li", "br", "div", "tr", "ul", "ol", "table", "blockquote"}

    def __init__(self) -> None:
        """Start with an untitled section for text before the first heading."""
        super().__init__(convert_charrefs=True)
        self.sections: list[list[Any]] = [[0, "", []]]
        self.heading: list[str] | None = None
        self.level = 0
        self.skipping = 0  # depth inside <script>/<style>

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Begin a heading, or break the line at a block element."""
        if tag in self.SKIPPED:
            self.skipping += 1
        elif re.fullmatch(r"h[1-6]", tag):
            self.heading, self.level = [], int(tag[1])
        elif tag in self.BLOCKS:
            self.sections[-1][2].append("\n")

    def handle_endtag(self, tag: str) -> None:
        """Close a heading into a new section, or break the line."""
        if tag in self.SKIPPED:
            self.skipping = max(0, self.skipping - 1)
        elif re.fullmatch(r"h[1-6]", tag) and self.heading is not None:
            self.sections.append([self.level, _squash("".join(self.heading)), []])
            self.heading = None
        elif tag in self.BLOCKS:
            self.sections[-1][2].append("\n")

    def handle_data(self, data: str) -> None:
        """Collect text into the open heading or the current section.

        Script and style content is code, not release-note text, so skip it.
        """
        if self.skipping:
            return
        (self.heading if self.heading is not None else self.sections[-1][2]).append(
            data
        )


def _squash(text: str) -> str:
    """Collapse runs of whitespace (including no-break spaces) to one space."""
    return " ".join(text.split())


MONTH = r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
DATE = re.compile(rf"\b{MONTH}\s+(\d{{1,2}}),\s*(\d{{4}})\b", re.IGNORECASE)
VERSION = re.compile(r"\bVersion\s+(\d+(?:\.\d+)+)", re.IGNORECASE)


def _dates(text: str) -> list[str]:
    """Return the ISO dates written like "Nov. 6, 2024" in ``text``."""
    found = []
    for month, day, year in DATE.findall(text):
        try:
            found.append(
                dt.datetime.strptime(f"{month[:3]} {day} {year}", "%b %d %Y")
                .date()
                .isoformat()
            )
        except ValueError:
            continue
    return found


def split_entries(html: str) -> list[dict[str, Any]]:
    """Split an article into entries at its top heading level.

    In the "What's New" articles each release is an ``h2`` such as
    "November 4, 2026 - Version 5.0.82", with lower headings (Enhancements,
    Fixes) inside it, so the entries are the sections of the highest heading
    level present; lower headings stay in their entry's text. Text before
    the first such heading is the "(introduction)" entry. Each entry keeps
    its heading, the dates and versions in the heading, a SHA-256 of its
    text and the text itself.
    """
    parser = _ArticleText()
    parser.feed(html)
    parser.close()
    levels = [level for level, _heading, _parts in parser.sections if level]
    top = min(levels, default=0)
    entries: list[dict[str, Any]] = []
    for level, heading, parts in parser.sections:
        text = "\n".join(
            line for line in (_squash(x) for x in "".join(parts).split("\n")) if line
        )
        if level and level != top and entries:
            # A lower heading belongs to the entry above it.
            entries[-1]["text"] += f"\n{heading}\n{text}".rstrip()
            continue
        if not level and not text:
            continue
        entries.append({"heading": heading or "(introduction)", "text": text})
    seen: dict[str, int] = {}
    for entry in entries:
        heading = entry["heading"]
        seen[heading] = seen.get(heading, 0) + 1
        if seen[heading] > 1:
            entry["heading"] = f"{heading} ({seen[heading]})"
        entry["text"] = entry["text"].strip()
        entry["dates"] = _dates(heading)
        entry["versions"] = VERSION.findall(heading)
        entry["sha256"] = sha256_text(entry["text"])
    return entries


def normalize_articles(articles: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Return the stored form of the release notes, keyed by article ID."""
    return {
        str(article["id"]): {
            "title": _squash(str(article.get("title", ""))),
            "html_url": article.get("html_url"),
            "updated_at": article.get("updated_at"),
            "entries": split_entries(article["body"]),
        }
        for article in articles
    }


def notes_hash(notes: Mapping[str, Any]) -> str:
    """Hash the notes' content: titles and entries, not ``updated_at``.

    The help center bumps ``updated_at`` for edits that change no text, so
    it is stored and shown but is not a change by itself.
    """
    content = {
        key: {"title": value["title"], "entries": value["entries"]}
        for key, value in notes.items()
    }
    return sha256_text(canonical_json(content))


# ---------------------------------------------------------------------------
# Comparing OpenAPI documents


def endpoint_key(path: str) -> str:
    """Return a path below the API base, lowercased, parameters as ``{}``."""
    path = re.sub(r"^/api(?:/v\d+)?/", "", path)
    return re.sub(r"\{[^}]*\}", "{}", path).lower()


def _schemas(doc: Mapping[str, Any]) -> dict[str, Any]:
    """Return the named schemas of an OpenAPI 3 or Swagger 2 document."""
    schemas = (doc.get("components") or {}).get("schemas") or doc.get("definitions")
    return schemas if isinstance(schemas, dict) else {}


def _operations(doc: Mapping[str, Any]) -> dict[str, tuple[Any, list[Any]]]:
    """Map "METHOD /path" to (operation, path-level parameters)."""
    found = {}
    for path, item in doc.get("paths", {}).items():
        if not isinstance(item, dict):
            continue
        shared = item.get("parameters") or []
        for method in HTTP_METHODS:
            if isinstance(item.get(method), dict):
                found[f"{method.upper()} {path}"] = (item[method], shared)
    return found


def used_operations(doc: Mapping[str, Any]) -> set[str]:
    """Return the document's operations that ParishKit calls."""
    return {
        label
        for label in _operations(doc)
        if (label.split(" ", 1)[0], endpoint_key(label.split(" ", 1)[1]))
        in PARISHKIT_V2_OPERATIONS
    }


def _refs(value: Any) -> set[str]:
    """Return the schema names a JSON value references through ``$ref``."""
    if isinstance(value, dict):
        found = set()
        ref = value.get("$ref")
        if isinstance(ref, str):
            match = re.fullmatch(r"#/(?:components/schemas|definitions)/(.+)", ref)
            if match:
                found.add(match.group(1))
        for child in value.values():
            found |= _refs(child)
        return found
    if isinstance(value, list):
        return set().union(*(_refs(child) for child in value)) if value else set()
    return set()


def referenced_schemas(doc: Mapping[str, Any], labels: Iterable[str]) -> set[str]:
    """Return every schema the given operations reach, directly or nested."""
    operations = _operations(doc)
    schemas = _schemas(doc)
    pending = set()
    for label in labels:
        if label in operations:
            pending |= _refs(list(operations[label]))
    found: set[str] = set()
    while pending:
        name = pending.pop()
        if name not in found:
            found.add(name)
            pending |= _refs(schemas.get(name)) - found
    return found


def _changed_keys(old: Mapping[str, Any], new: Mapping[str, Any]) -> list[str]:
    """Return the sorted keys whose values differ between two mappings."""
    return sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))


def _parameters(operation: Mapping[str, Any], shared: list[Any]) -> dict[str, Any]:
    """Index an operation's parameters (path-level first) by "in:name"."""
    indexed = {}
    for parameter in [*shared, *(operation.get("parameters") or [])]:
        if isinstance(parameter, dict):
            key = parameter.get("$ref") or (
                f"{parameter.get('in')}:{parameter.get('name')}"
            )
            indexed[key] = parameter
    return indexed


def _added_removed_changed(
    what: str, old: Mapping[str, Any], new: Mapping[str, Any]
) -> list[str]:
    """Describe the keys added, removed and changed between two mappings."""
    details = []
    for verb, names in (
        ("added", sorted(set(new) - set(old))),
        ("removed", sorted(set(old) - set(new))),
        ("changed", sorted(k for k in set(old) & set(new) if old[k] != new[k])),
    ):
        if names:
            details.append(f"{what} {verb}: {', '.join(names)}")
    return details


def _operation_details(old: tuple[Any, list], new: tuple[Any, list]) -> list[str]:
    """Summarize how one operation changed."""
    (old_op, old_shared), (new_op, new_shared) = old, new
    old_params = _parameters(old_op, old_shared)
    new_params = _parameters(new_op, new_shared)
    details = _added_removed_changed("parameters", old_params, new_params)
    if old_params == new_params and list(old_params) != list(new_params):
        # Same parameters in another order: the document changed, so say so
        # rather than leave the operation with no detail lines.
        details.append("parameter order changed")
    if old_op.get("requestBody") != new_op.get("requestBody"):
        details.append("request body changed")
    details += _added_removed_changed(
        "responses", old_op.get("responses") or {}, new_op.get("responses") or {}
    )
    other = [
        key
        for key in _changed_keys(old_op, new_op)
        if key not in ("parameters", "requestBody", "responses")
    ]
    if other:
        details.append(f"other fields changed: {', '.join(other)}")
    return details or ["changed (no detail available)"]


def _enum_details(label: str, old: Any, new: Any) -> list[str]:
    """Describe the enum values added to or removed from one schema.

    Values are compared by their JSON text, so 1 and "1" stay distinct, and
    shown that way. A reorder alone gives nothing here; the caller reports
    it as an "other field" change instead.
    """

    def values(schema: Any) -> list[str]:
        """Return the schema's enum values as JSON text, or none."""
        enum = schema.get("enum") if isinstance(schema, dict) else None
        if not isinstance(enum, list):
            return []
        return [json.dumps(value, sort_keys=True) for value in enum]

    old_values, new_values = values(old), values(new)
    details = []
    for verb, found in (
        ("added", [v for v in new_values if v not in old_values]),
        ("removed", [v for v in old_values if v not in new_values]),
    ):
        if found:
            details.append(f"{label} values {verb}: {', '.join(found)}")
    return details


def _schema_details(old: Any, new: Any) -> list[str]:
    """Summarize how one named schema changed.

    Besides the properties added, removed or changed, enum values added or
    removed are listed for the schema itself and for each changed property,
    because a new or dropped enum value is a typical silent API change.
    """
    if not isinstance(old, dict) or not isinstance(new, dict):
        return ["replaced"]
    old_props = old.get("properties") or {}
    new_props = new.get("properties") or {}
    details = _added_removed_changed("properties", old_props, new_props)
    for name in sorted(set(old_props) & set(new_props)):
        details.extend(
            _enum_details(f"property {name} enum", old_props[name], new_props[name])
        )
    enum_changes = _enum_details("enum", old, new)
    details.extend(enum_changes)
    old_list, new_list = old.get("required") or [], new.get("required") or []
    old_required, new_required = set(old_list), set(new_list)
    if old_required == new_required and old_list != new_list:
        details.append("required order changed")
    if new_required - old_required:
        details.append(
            f"now required: {', '.join(sorted(new_required - old_required))}"
        )
    if old_required - new_required:
        details.append(
            f"no longer required: {', '.join(sorted(old_required - new_required))}"
        )
    # "enum" counts as another field only when it changed in some way the
    # added/removed lines above do not show, such as a reorder.
    handled = {"properties", "required"} | ({"enum"} if enum_changes else set())
    other = [key for key in _changed_keys(old, new) if key not in handled]
    if other:
        details.append(f"other fields changed: {', '.join(other)}")
    return details or ["changed (no detail available)"]


@dataclass
class SpecDiff:
    """What changed between two snapshots of one OpenAPI document."""

    version: tuple[Any, Any] | None = None
    paths_added: list[str] = field(default_factory=list)
    paths_removed: list[str] = field(default_factory=list)
    paths_changed: dict[str, list[str]] = field(default_factory=dict)
    operations_added: list[str] = field(default_factory=list)
    operations_removed: list[str] = field(default_factory=list)
    operations_changed: dict[str, list[str]] = field(default_factory=dict)
    schemas_added: list[str] = field(default_factory=list)
    schemas_removed: list[str] = field(default_factory=list)
    schemas_changed: dict[str, list[str]] = field(default_factory=dict)
    other_changed: list[str] = field(default_factory=list)
    used_operations: set[str] = field(default_factory=set)
    used_schemas: set[str] = field(default_factory=set)

    def summary_lines(self) -> list[str]:
        """Render the diff, items ParishKit uses first and marked "*"."""
        lines = []
        if self.version is not None:
            lines.append(f"info.version: {self.version[0]!r} -> {self.version[1]!r}")
        groups: list[tuple[str, Iterable[str], Mapping[str, list[str]], set[str]]] = [
            ("paths added", self.paths_added, {}, set()),
            ("paths removed", self.paths_removed, {}, set()),
            ("paths changed", self.paths_changed, self.paths_changed, set()),
            ("operations added", self.operations_added, {}, self.used_operations),
            ("operations removed", self.operations_removed, {}, self.used_operations),
            (
                "operations changed",
                self.operations_changed,
                self.operations_changed,
                self.used_operations,
            ),
            ("schemas added", self.schemas_added, {}, self.used_schemas),
            ("schemas removed", self.schemas_removed, {}, self.used_schemas),
            (
                "schemas changed",
                self.schemas_changed,
                self.schemas_changed,
                self.used_schemas,
            ),
        ]
        for title, names, details, used in groups:
            ordered = sorted(names, key=lambda name: (name not in used, name))
            if not ordered:
                continue
            lines.append(f"{title} ({len(ordered)}):")
            for name in ordered:
                mark = "*" if name in used else "-"
                lines.append(f"  {mark} {name}")
                lines.extend(f"      {detail}" for detail in details.get(name, []))
        if self.other_changed:
            lines.append(
                f"other top-level fields changed: {', '.join(self.other_changed)}"
            )
        return lines


def diff_specs(
    old: Mapping[str, Any], new: Mapping[str, Any], *, parishkit: bool = False
) -> SpecDiff:
    """Compare two normalized documents.

    ``parishkit`` marks the operations ParishKit calls, and the schemas they
    reach in either version, so the report lists them first.
    """
    diff = SpecDiff()
    old_version = (old.get("info") or {}).get("version")
    new_version = (new.get("info") or {}).get("version")
    if old_version != new_version:
        diff.version = (old_version, new_version)
    old_paths, new_paths = set(old.get("paths", {})), set(new.get("paths", {}))
    diff.paths_added = sorted(new_paths - old_paths)
    diff.paths_removed = sorted(old_paths - new_paths)
    for path in sorted(old_paths & new_paths):
        # Path-item fields outside the operations (summary, servers, shared
        # parameters); shared parameters also show under each operation.
        fields = _changed_keys(
            {k: v for k, v in old["paths"][path].items() if k not in HTTP_METHODS},
            {k: v for k, v in new["paths"][path].items() if k not in HTTP_METHODS},
        )
        if fields:
            diff.paths_changed[path] = [f"path fields changed: {', '.join(fields)}"]
    old_ops, new_ops = _operations(old), _operations(new)
    diff.operations_added = sorted(set(new_ops) - set(old_ops))
    diff.operations_removed = sorted(set(old_ops) - set(new_ops))
    for label in sorted(set(old_ops) & set(new_ops)):
        if old_ops[label] != new_ops[label]:
            diff.operations_changed[label] = _operation_details(
                old_ops[label], new_ops[label]
            )
    old_schemas, new_schemas = _schemas(old), _schemas(new)
    diff.schemas_added = sorted(set(new_schemas) - set(old_schemas))
    diff.schemas_removed = sorted(set(old_schemas) - set(new_schemas))
    for name in sorted(set(old_schemas) & set(new_schemas)):
        if old_schemas[name] != new_schemas[name]:
            diff.schemas_changed[name] = _schema_details(
                old_schemas[name], new_schemas[name]
            )
    # Everything outside paths and schemas (servers, security, other info
    # fields, other components) is reported by key only.
    rest_old = {k: v for k, v in old.items() if k != "paths"}
    rest_new = {k: v for k, v in new.items() if k != "paths"}
    for doc in (rest_old, rest_new):
        if isinstance(doc.get("components"), dict):
            doc["components"] = {
                k: v for k, v in doc["components"].items() if k != "schemas"
            }
        doc.pop("definitions", None)
        if isinstance(doc.get("info"), dict):
            doc["info"] = {k: v for k, v in doc["info"].items() if k != "version"}
    diff.other_changed = _changed_keys(rest_old, rest_new)
    if parishkit:
        diff.used_operations = used_operations(old) | used_operations(new)
        diff.used_schemas = referenced_schemas(
            old, diff.used_operations
        ) | referenced_schemas(new, diff.used_operations)
    return diff


# ---------------------------------------------------------------------------
# Comparing release notes


def linked_paths(text: str, path_keys: Iterable[str]) -> list[str]:
    """Return the API paths (as endpoint keys) that a note's text names.

    A release note names an endpoint like ``members/quick-search`` or
    ``/api/v2/members/{memberDUID}/contact``; parameters are compared as
    ``{}``. Keys without a slash ("test") would match ordinary words, so
    only paths with at least two segments are linked.
    """
    normalized = re.sub(r"\{[^}]*\}", "{}", text.lower())
    found = []
    for key in sorted(set(path_keys)):
        if "/" not in key:
            continue
        pattern = rf"(?<![a-z0-9_-]){re.escape(key)}(?![a-z0-9_{{}}/-])"
        if re.search(pattern, normalized):
            found.append(key)
    return found


def diff_notes(
    old: Mapping[str, Any],
    new: Mapping[str, Any],
    path_keys: Iterable[str],
    gone: Collection[str] = (),
) -> list[str]:
    """Describe new, removed and edited articles and entries.

    An article missing from ``new`` is "removed" only when its key is in
    ``gone`` (a direct fetch said 404); otherwise it merely fell out of this
    run's search results, which are relevance-ranked and capped.

    Entries are matched by heading; an entry whose text hash moved is
    "changed". Each added or changed entry lists the API paths it names.
    """
    path_keys = list(path_keys)
    lines = []

    def entry_line(mark: str, entry: Mapping[str, Any]) -> list[str]:
        """Render one entry with its linked paths."""
        rendered = [f"  {mark} {entry['heading']}"]
        links = linked_paths(entry["text"], path_keys)
        if links:
            rendered.append(f"      names: {', '.join(links)}")
        return rendered

    for key in sorted(
        set(old) | set(new), key=lambda k: new.get(k, old.get(k))["title"]
    ):
        before, after = old.get(key), new.get(key)
        if after is None:
            if key in gone:
                lines.append(f"article removed: {before['title']}")
            else:
                lines.append(
                    f"article not in this run's search results: {before['title']}"
                )
            continue
        old_entries = {e["heading"]: e for e in (before or {}).get("entries", [])}
        new_entries = {e["heading"]: e for e in after["entries"]}
        added = [e for h, e in new_entries.items() if h not in old_entries]
        changed = [
            e
            for h, e in new_entries.items()
            if h in old_entries and old_entries[h]["sha256"] != e["sha256"]
        ]
        removed = [h for h in old_entries if h not in new_entries]
        title_changed = before is not None and before["title"] != after["title"]
        reordered = [h for h in old_entries if h in new_entries] != [
            h for h in new_entries if h in old_entries
        ]
        if not (
            before is None or added or changed or removed or title_changed or reordered
        ):
            continue
        status = "new article" if before is None else "article changed"
        lines.append(f"{status}: {after['title']} (updated {after['updated_at']})")
        if title_changed:
            lines.append(f"  title was: {before['title']}")
        for entry in added:
            lines.extend(entry_line("+", entry))
        for entry in changed:
            lines.extend(entry_line("~", entry))
        lines.extend(f"  - {heading}" for heading in removed)
        if reordered:
            lines.append("  entries reordered")
    return lines


# ---------------------------------------------------------------------------
# The run


@dataclass
class SourceResult:
    """The outcome of checking one source, and what to store for it.

    ``snapshot`` is the new current snapshot text, or None to keep the old
    one; ``history`` says whether it also gets a history copy.
    """

    name: str
    status: str  # "unchanged", "changed", "baseline" or "failed"
    lines: list[str] = field(default_factory=list)
    snapshot: str | None = None
    history: bool = False


class SnapshotStore:
    """Normalized snapshots and their state under one cache directory.

    ``<name>.json`` holds the latest snapshot of each source, ``state.json``
    the hashes and times, ``history/`` a copy of each new snapshot (the
    newest ``history_keep`` per source), and
    ``last-report.txt`` the last report. A file that does not decode or has
    the wrong shape is a ConfigError (exit 2), never a crash that could
    read as a change.
    """

    def __init__(self, root: Path) -> None:
        """Use ``root`` (created on first write) for every file."""
        self.root = root
        self.state_path = root / "state.json"

    def _read(self, path: Path) -> Any:
        """Decode one stored JSON file, turning corruption into ConfigError."""
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ConfigError(
                f"{path} is corrupt ({exc}); remove it to record a new baseline"
            ) from exc

    def load_state(self) -> dict[str, Any]:
        """Return the stored state, or an empty one on a first run."""
        if not self.state_path.exists():
            return {"version": STATE_VERSION, "sources": {}}
        state = self._read(self.state_path)
        if not isinstance(state, dict) or not isinstance(state.get("sources"), dict):
            raise ConfigError(f"{self.state_path} is not a watch state file")
        if not all(isinstance(entry, dict) for entry in state["sources"].values()):
            raise ConfigError(f"{self.state_path} is not a watch state file")
        return state

    def load(self, name: str) -> Any | None:
        """Return the latest snapshot of ``name``, checked, or None."""
        path = self.root / f"{name}.json"
        if not path.exists():
            return None
        snapshot = self._read(path)
        if name == RELEASE_NOTES:
            check_notes_shape(snapshot, str(path))
        else:
            try:
                check_spec_shape(snapshot, str(path))
            except FetchError as exc:
                raise ConfigError(str(exc)) from exc
        return snapshot

    def write_history(self, name: str, text: str, stamp: str) -> None:
        """Keep a dated copy of a new snapshot."""
        atomic_write_text(
            self.root / "history" / f"{stamp}-{name}.json", text, mode=0o640
        )

    def prune_history(self, name: str, keep: int) -> list[Path]:
        """Delete all but the newest ``keep`` history copies of ``name``.

        The UTC stamp that starts each file name sorts in time order. Only
        files this tool names are touched, so anything else a person puts
        in ``history/`` stays. Returns the files removed.
        """
        pattern = re.compile(r"\d{8}T\d{6}Z-" + re.escape(name) + r"\.json")
        directory = self.root / "history"
        if not directory.is_dir():
            return []
        copies = sorted(p for p in directory.iterdir() if pattern.fullmatch(p.name))
        removed = copies[:-keep] if len(copies) > keep else []
        for path in removed:
            path.unlink()
        return removed

    def write_current(self, name: str, text: str) -> None:
        """Replace the latest snapshot of ``name``."""
        atomic_write_text(self.root / f"{name}.json", text, mode=0o640)

    def write_state(self, state: Mapping[str, Any]) -> None:
        """Store the state after every snapshot is written."""
        atomic_write_text(self.state_path, canonical_json(state), mode=0o640)

    def write_report(self, report: str) -> None:
        """Keep the last report next to the snapshots."""
        atomic_write_text(self.root / "last-report.txt", report, mode=0o640)


@contextlib.contextmanager
def locked(cache_dir: Path) -> Iterator[None]:
    """Hold ``<cache_dir>/lock`` so overlapping runs cannot race.

    The lock is an advisory ``flock`` that the kernel drops when the process
    ends, so a killed run leaves nothing to clean up. A second run gives up
    at once with a ConfigError rather than wait.
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(cache_dir / "lock", os.O_CREAT | os.O_RDWR, 0o640)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ConfigError(f"another {TOOL_NAME} run is using {cache_dir}") from exc
        yield
    finally:
        os.close(fd)


def check_spec(
    name: str,
    url: str,
    fetch: Fetcher,
    store: SnapshotStore,
    state: dict[str, Any],
    now: str,
    failure_level: int = logging.ERROR,
) -> tuple[SourceResult, dict[str, Any] | None]:
    """Fetch and compare one OpenAPI document, without writing anything.

    Returns the result (with the snapshot to store, if any) and the current
    normalized document (the previous snapshot when the fetch failed),
    which the release notes use to link entries to paths. ``state`` is
    updated in memory only.
    """
    previous = store.load(name)
    try:
        raw = fetch(url, None)
        doc = normalize_spec(parse_spec(raw, name))
    except FetchError as exc:
        LOGGER.log(failure_level, "%s: fetch failed: %s", name, exc)
        return SourceResult(name, "failed", [f"fetch failed: {exc}"]), previous
    text = canonical_json(doc)
    digest = sha256_text(text)
    raw_digest = hashlib.sha256(raw).hexdigest()
    counts = f"{len(doc['paths'])} paths, {len(_schemas(doc))} schemas"
    entry = state["sources"].setdefault(name, {})
    entry.update(checked_at=now, raw_sha256=raw_digest, sha256=digest)
    if previous is not None and sha256_text(canonical_json(previous)) == digest:
        return SourceResult(name, "unchanged", [f"unchanged ({counts})"]), doc
    entry["changed_at"] = now
    if previous is None:
        reference = REFERENCE_RAW_SHA256.get(name)
        if reference is None or reference == raw_digest:
            note = (
                f"matches the {REFERENCE_DATE} reference"
                if reference
                else "no reference to compare"
            )
            lines = [f"first run: baseline recorded ({counts}); {note}"]
            return SourceResult(name, "baseline", lines, text, True), doc
        lines = [
            f"first run: differs from the {REFERENCE_DATE} reference "
            f"({counts}); no earlier snapshot to diff"
        ]
        return SourceResult(name, "changed", lines, text, True), doc
    diff = diff_specs(previous, doc, parishkit=name == PARISHKIT_SOURCE)
    lines = [f"changed ({counts}; sha256 {digest[:12]})", *diff.summary_lines()]
    if diff.used_operations or diff.used_schemas:
        lines.append("(* = used by ParishKit)")
    return SourceResult(name, "changed", lines, text, True), doc


def check_notes(
    fetch: Fetcher,
    settings: WatchSettings,
    store: SnapshotStore,
    state: dict[str, Any],
    path_keys: Iterable[str],
    now: str,
    failure_level: int = logging.ERROR,
) -> SourceResult:
    """Fetch and compare the release notes, without writing anything."""
    previous = store.load(RELEASE_NOTES)
    try:
        notes = normalize_articles(fetch_articles(fetch, settings))
    except FetchError as exc:
        LOGGER.log(failure_level, "%s: fetch failed: %s", RELEASE_NOTES, exc)
        return SourceResult(RELEASE_NOTES, "failed", [f"fetch failed: {exc}"])
    gone = confirm_gone(fetch, settings, set(previous or {}) - set(notes))
    text = canonical_json(notes)
    digest = notes_hash(notes)
    entries = sum(len(article["entries"]) for article in notes.values())
    counts = f"{len(notes)} articles, {entries} entries"
    entry = state["sources"].setdefault(RELEASE_NOTES, {})
    entry.update(checked_at=now, sha256=digest)
    if previous is not None and notes_hash(previous) == digest:
        # Keep the latest updated_at values without calling it a change.
        snapshot = text if previous != notes else None
        lines = [f"unchanged ({counts})"]
        return SourceResult(RELEASE_NOTES, "unchanged", lines, snapshot)
    entry["changed_at"] = now
    if previous is None:
        lines = [f"first run: baseline recorded ({counts})"]
        return SourceResult(RELEASE_NOTES, "baseline", lines, text, True)
    lines = [f"changed ({counts})", *diff_notes(previous, notes, path_keys, gone)]
    return SourceResult(RELEASE_NOTES, "changed", lines, text, True)


def run_watch(
    settings: WatchSettings,
    fetch: Fetcher,
    *,
    now: dt.datetime | None = None,
) -> tuple[int, str]:
    """Check every source and return (exit code, report text).

    Each source is checked on its own: a failed fetch keeps that source's
    previous snapshot and the others are still compared and stored. A
    failure outranks a change in the exit code, because the check is
    incomplete; the report shows both.

    Nothing is written until every source is compared. Then the history
    copies and the report are written, and the current snapshots and the
    state come last, so an error part-way (a full disk, say) leaves the
    old snapshots in place and the next run reports the change again.
    """
    moment = (now or dt.datetime.now(dt.UTC)).astimezone(dt.UTC)
    now_text = moment.isoformat(timespec="seconds").replace("+00:00", "Z")
    stamp = moment.strftime("%Y%m%dT%H%M%SZ")
    # With a Slack notice of its own, a failure is logged as a warning so
    # an ERROR-level Slack log handler does not post it a second time.
    failure_level = logging.WARNING if settings.notify_slack else logging.ERROR
    with locked(settings.cache_dir):
        store = SnapshotStore(settings.cache_dir)
        state = store.load_state()
        results = []
        path_keys: set[str] = set()
        for name, url in settings.openapi_urls.items():
            result, doc = check_spec(
                name, url, fetch, store, state, now_text, failure_level
            )
            results.append(result)
            if doc is not None:
                path_keys |= {endpoint_key(path) for path in doc.get("paths", {})}
        results.append(
            check_notes(
                fetch, settings, store, state, path_keys, now_text, failure_level
            )
        )
        state["version"] = STATE_VERSION
        state["checked_at"] = now_text

        statuses = {result.status for result in results}
        if "failed" in statuses:
            code, verdict = EXIT_FETCH_FAILED, "FETCH FAILED"
        elif "changed" in statuses:
            code, verdict = EXIT_CHANGED, "CHANGED"
        else:
            code, verdict = EXIT_UNCHANGED, "no change"
        lines = [f"ParishSOFT API watch, {now_text}: {verdict}"]
        for result in results:
            lines.append("")
            lines.append(f"{result.name}: {result.lines[0]}")
            lines.extend(f"  {line}" for line in result.lines[1:])
        report = "\n".join(lines) + "\n"

        for result in results:
            if result.snapshot is not None and result.history:
                store.write_history(result.name, result.snapshot, stamp)
        store.write_report(report)
        for result in results:
            if result.snapshot is not None:
                store.write_current(result.name, result.snapshot)
        store.write_state(state)
        # Pruning comes last and only logs a failure: an extra old copy is
        # harmless, and the report and snapshots are already safe.
        for result in results:
            try:
                store.prune_history(result.name, settings.history_keep)
            except OSError as exc:
                LOGGER.warning("Could not prune %s history: %s", result.name, exc)
    return code, report


# ---------------------------------------------------------------------------
# Command line


def _settings(
    config: ConfigData,
    config_path: Path | None,
    *,
    cli_cache_dir: Path | None = None,
    cli_notify: bool | None = None,
) -> WatchSettings:
    """Resolve the tool's settings: CLI, then YAML, then defaults.

    The cache directory defaults to ``<cache root>/parishsoft-api``, where
    the cache root follows ``PARISHKIT_ROOT`` (``/opt/parishkit/cache``
    without it). A relative YAML path is read from the config file's
    directory, like the shared paths.
    """
    section = config.get("parishsoft_api_watch") or {}
    if not isinstance(section, dict):
        raise ConfigError("parishsoft_api_watch configuration must be a mapping")
    reject_unknown_keys(
        section,
        {
            "cache_dir",
            "openapi_urls",
            "help_center_url",
            "release_notes_query",
            "release_notes_title_pattern",
            "article_ids",
            "timeout_seconds",
            "notify_slack",
            "history_keep",
        },
        "parishsoft_api_watch",
    )

    def text(key: str, default: str) -> str:
        """Read an optional non-empty string setting."""
        value = section.get(key, default)
        if not isinstance(value, str) or not value:
            raise ConfigError(f"parishsoft_api_watch.{key} must be a non-empty string")
        return value

    cache_dir = cli_cache_dir.expanduser() if cli_cache_dir is not None else None
    if cache_dir is None and section.get("cache_dir") is not None:
        cache_dir = Path(text("cache_dir", "")).expanduser()
        if not cache_dir.is_absolute() and config_path is not None:
            cache_dir = config_path.parent / cache_dir
    urls = section.get("openapi_urls", DEFAULT_OPENAPI_URLS)
    if (
        not isinstance(urls, dict)
        or not urls
        or not all(
            isinstance(k, str)
            and re.fullmatch(r"[a-z0-9-]+", k)
            and isinstance(v, str)
            and v
            for k, v in urls.items()
        )
    ):
        raise ConfigError(
            "parishsoft_api_watch.openapi_urls must map lowercase names to URLs"
        )
    if RELEASE_NOTES in urls:
        raise ConfigError(
            f"parishsoft_api_watch.openapi_urls may not name {RELEASE_NOTES}"
        )
    try:
        title = re.compile(
            text("release_notes_title_pattern", DEFAULT_RELEASE_NOTES_TITLE),
            re.IGNORECASE,
        )
    except re.error as exc:
        raise ConfigError(
            "parishsoft_api_watch.release_notes_title_pattern is not a valid regex"
        ) from exc
    article_ids = section.get("article_ids", [])
    if not isinstance(article_ids, list) or not all(
        type(item) is int and item > 0 for item in article_ids
    ):
        raise ConfigError("parishsoft_api_watch.article_ids must be positive integers")
    timeout = section.get("timeout_seconds", 60)
    if type(timeout) is not int or not 1 <= timeout <= 600:
        raise ConfigError(
            "parishsoft_api_watch.timeout_seconds must be a whole number from 1 to 600"
        )
    history_keep = section.get("history_keep", DEFAULT_HISTORY_KEEP)
    if type(history_keep) is not int or history_keep < 1:
        raise ConfigError(
            "parishsoft_api_watch.history_keep must be a whole number of at least 1"
        )
    notify = section.get("notify_slack", False)
    if not isinstance(notify, bool):
        raise ConfigError("parishsoft_api_watch.notify_slack must be a boolean")
    if cli_notify is not None:
        notify = cli_notify
    return WatchSettings(
        cache_dir=cache_dir or default_cache_dir() / "parishsoft-api",
        openapi_urls=dict(urls),
        help_center_url=text("help_center_url", DEFAULT_HELP_CENTER_URL),
        release_notes_query=text("release_notes_query", DEFAULT_RELEASE_NOTES_QUERY),
        release_notes_title=title,
        article_ids=tuple(article_ids),
        timeout=timeout,
        notify_slack=notify,
        history_keep=history_keep,
    )


def _notify_slack(
    token_file: Path, channel: str, report: str, report_path: Path
) -> None:
    """Post the report to Slack through the shared notifier.

    Slack shows long messages badly, so a long report is cut and points at
    the full copy in the cache directory. A delivery failure is logged and
    does not change the exit code: the report is already printed and saved.
    """
    from parishkit.notify.slack import SlackNotifier

    text = report
    if len(text) > SLACK_TEXT_LIMIT:
        text = (
            text[:SLACK_TEXT_LIMIT].rsplit("\n", 1)[0]
            + f"\n… (full report in {report_path})"
        )
    try:
        token = token_file.expanduser().read_text(encoding="utf-8").strip()
        SlackNotifier(token=token, channel=channel).send(text)
    except Exception as exc:  # Any Slack failure: a notice must not hide the result.
        LOGGER.error("Slack notification failed: %s", exc)


def main(
    argv: Sequence[str] | None = None,
    *,
    fetcher: Fetcher | None = None,
) -> int:
    """Run the command; ``fetcher`` replaces HTTP in tests."""
    parser = parser_with_common_options(
        TOOL_NAME,
        description=(
            "Snapshot ParishSOFT's public OpenAPI documents and release notes "
            "and report what changed since the last run. Exit 0: no change; "
            "1: changed; 2: configuration error; 3: a fetch failed."
        ),
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help="show that the console entry point is installed",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        help="snapshot directory (default: <cache root>/parishsoft-api)",
    )
    parser.add_argument(
        "--notify-slack",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="post the report to Slack when something changed or a fetch failed",
    )
    args = parser.parse_args(argv)
    if args.version:
        print(f"{TOOL_NAME} {version('parishkit')}")
        return 0
    return run_user_facing(lambda: _run(args, fetcher))


def _run(args: Any, fetcher: Fetcher | None) -> int:
    """Resolve options, set up logging, check every source, report."""
    common = resolve_common_options(args)
    settings = _settings(
        load_yaml_config(common.config),
        common.config,
        cli_cache_dir=args.cache_dir,
        cli_notify=args.notify_slack,
    )
    if settings.notify_slack and not (common.slack_token_file and common.slack_channel):
        raise ConfigError("notify_slack needs slack.token_file and slack.channel")
    setup_logging(
        verbose=common.verbose,
        debug=common.debug,
        log_file=common.log_file,
        log_dir=common.log_dir,
        logger_name="parishkit",
        slack_token_file=common.slack_token_file,
        slack_channel=common.slack_channel,
        slack_level=common.slack_log_level,
    )
    code, report = run_watch(settings, fetcher or http_fetcher(settings.timeout))
    print(report, end="")
    LOGGER.info("ParishSOFT API watch finished with exit code %s", code)
    if settings.notify_slack and code != EXIT_UNCHANGED:
        _notify_slack(
            common.slack_token_file,
            common.slack_channel,
            report,
            settings.cache_dir / "last-report.txt",
        )
    return code
