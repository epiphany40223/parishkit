"""The FileUpload interface and its Google Drive back-end, with a fake Drive."""

import ast
import json
import logging
import subprocess
import sys
from pathlib import Path

import pytest

import parishkit.upload
from parishkit.google.drive import (
    GOOGLE_SHEET_MIME_TYPE,
    XLSX_MIME_TYPE,
    drive_query_literal,
)
from parishkit.retry import RetryError, TransientRetryError
from parishkit.upload.base import FileMissing, FileUpload, StoredFile, UploadError
from parishkit.upload.google_drive import LOOKUP_FIELDS, GoogleDriveUpload


class FakeHttpError(Exception):
    """Stands in for googleapiclient's HttpError: carries ``resp.status``."""

    def __init__(self, status):
        self.resp = type("Response", (), {"status": status})()
        super().__init__(f"HTTP {status}")


@pytest.fixture(autouse=True)
def fake_http_error(monkeypatch):
    """Make the shared request helper recognise ``FakeHttpError``."""
    monkeypatch.setattr(
        "parishkit.google.auth._import_google_http_error", lambda: FakeHttpError
    )


class Request:
    """A fake Drive request returning a canned response, or raising one."""

    def __init__(self, response):
        self.response = response

    def execute(self):
        if isinstance(response := self.response, Exception):
            raise response
        return response


class Files:
    """A fake Drive files resource: records calls, answers from queues."""

    def __init__(self, pages=(), metadata=None):
        self.calls = []
        self.pages = list(pages)
        self.metadata = metadata or {}

    def list(self, **kwargs):
        self.calls.append(("list", kwargs))
        return Request(self.pages.pop(0))

    def get(self, **kwargs):
        self.calls.append(("get", kwargs))
        return Request(self.metadata)

    def update(self, **kwargs):
        self.calls.append(("update", kwargs))
        return Request(self.metadata)


class Service:
    """A fake Drive v3 service."""

    def __init__(self, files):
        self._files = files

    def files(self):
        return self._files


def drive(**files):
    """A back-end over a fake Drive, and the fake's files resource."""
    resource = Files(**files)
    return GoogleDriveUpload(Service(resource)), resource


EDITABLE = {"canEdit": True, "canModifyContent": True, "canRename": True}


def test_lookup_returns_the_title_and_whether_it_can_be_replaced():
    """Lookup asks for the roster CLI's preflight fields on any drive."""
    upload, files = drive(
        metadata={
            "id": "f1",
            "name": "Lectors",
            "mimeType": GOOGLE_SHEET_MIME_TYPE,
            "capabilities": EDITABLE,
        }
    )
    assert upload.lookup("f1") == StoredFile("f1", "Lectors", True, True)
    assert files.calls == [
        (
            "get",
            {"fileId": "f1", "fields": LOOKUP_FIELDS, "supportsAllDrives": True},
        )
    ]
    assert LOOKUP_FIELDS == (
        "id,name,mimeType,capabilities/canEdit,capabilities/canModifyContent,"
        "capabilities/canRename"
    )


@pytest.mark.parametrize("missing", ["canEdit", "canModifyContent", "canRename"])
def test_any_missing_capability_means_it_cannot_be_replaced(missing):
    """Replacing needs edit, content and rename rights, as the CLI checks."""
    upload, _ = drive(
        metadata={
            "id": "f1",
            "name": "x",
            "mimeType": GOOGLE_SHEET_MIME_TYPE,
            "capabilities": {**EDITABLE, missing: False},
        }
    )
    assert upload.lookup("f1").can_replace is False


def test_a_missing_file_is_file_missing_and_not_a_warning(caplog):
    """A broken reference is an expected outcome, not a logged failure."""
    upload, files = drive()
    files.get = lambda **kwargs: Request(FakeHttpError(404))
    caplog.set_level(logging.DEBUG, logger="parishkit")
    with pytest.raises(FileMissing):
        upload.lookup("gone")
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_other_refusals_are_upload_errors():
    """A refusal is an UploadError, never Google's own exception type."""
    upload, files = drive()
    files.update = lambda **kwargs: Request(FakeHttpError(403))
    with pytest.raises(UploadError) as caught:
        upload.replace_spreadsheet("f1", Path(__file__), title="t")
    assert not isinstance(caught.value, FileMissing)
    assert "HTTP 403" in str(caught.value)


def test_exhausted_retries_are_upload_errors(monkeypatch):
    """A search that keeps failing transiently is an UploadError."""

    def exhausted(request, **kwargs):
        raise RetryError("retry attempts exhausted", TransientRetryError("down"))

    monkeypatch.setattr("parishkit.google.drive.execute_google_request", exhausted)
    upload, _ = drive(pages=[{}])
    with pytest.raises(UploadError, match="could not be reached"):
        upload.search("x")


@pytest.mark.parametrize(
    "failure",
    [OSError("dns"), ValueError("refresh"), type("RefreshError", (Exception,), {})()],
)
def test_any_other_failure_is_an_upload_error(failure):
    """Credential, network or library failures never escape as their own type."""
    upload, files = drive()
    files.get = lambda **kwargs: Request(failure)
    with pytest.raises(UploadError) as caught:
        upload.lookup("f1")
    assert type(failure).__name__ in str(caught.value)
    if str(failure):
        assert str(failure) not in str(caught.value)


def test_an_unreadable_xlsx_is_an_upload_error(tmp_path):
    """A missing generated file is reported through the interface too."""
    upload, _ = drive()
    with pytest.raises(UploadError):
        upload.replace_spreadsheet("f1", tmp_path / "missing.xlsx", title="t")


def test_search_covers_shared_drives_and_follows_pages():
    """A title search reaches every drive and reads pages until the limit."""
    upload, files = drive(
        pages=[
            {"files": [{"id": "a", "name": "Roster A"}], "nextPageToken": "p2"},
            {"files": [{"id": "b", "name": "Roster B"}]},
        ]
    )
    found = upload.search("Roster", spreadsheets_only=True)
    assert [f.id for f in found.files] == ["a", "b"]
    assert found.complete is True
    first, second = (kwargs for _, kwargs in files.calls)
    assert first == {
        "q": "trashed = false and name contains 'Roster' and mimeType = "
        f"'{GOOGLE_SHEET_MIME_TYPE}'",
        "corpora": "allDrives",
        "includeItemsFromAllDrives": True,
        "supportsAllDrives": True,
        "orderBy": "modifiedTime desc",
        "pageSize": 50,
        "pageToken": None,
        "fields": "nextPageToken,incompleteSearch,files(id,name,mimeType,modifiedTime)",
    }
    assert second["pageToken"] == "p2"


def test_search_stops_at_the_limit():
    """No page is requested beyond the limit, and no more files are returned."""
    upload, files = drive(
        pages=[
            {
                "files": [{"id": str(n), "name": "x"} for n in range(3)],
                "nextPageToken": "more",
            }
        ]
    )
    assert len(upload.search(limit=2).files) == 2
    assert len(files.calls) == 1
    assert files.calls[0][1]["pageSize"] == 2
    assert files.calls[0][1]["q"] == "trashed = false"


def test_an_incomplete_drive_search_is_reported():
    """When Drive could not search everywhere, the results say so."""
    upload, _ = drive(
        pages=[{"files": [{"id": "a", "name": "A"}], "incompleteSearch": True}]
    )
    assert upload.search("A").complete is False


@pytest.mark.parametrize(
    "text, literal",
    [("Bob's", r"'Bob\'s'"), ("a\\b", r"'a\\b'"), ("plain", "'plain'")],
)
def test_search_text_is_quoted_for_drive(text, literal):
    """Quotes and backslashes in a search cannot change the query."""
    assert drive_query_literal(text) == literal


def test_replace_spreadsheet_sends_what_the_roster_cli_sends(tmp_path):
    """The same converting, shared-drive-aware update the CLI uses today."""
    xlsx = tmp_path / "roster.xlsx"
    xlsx.write_bytes(b"fake xlsx")
    upload, files = drive(
        metadata={"id": "f1", "name": "Lectors", "mimeType": GOOGLE_SHEET_MIME_TYPE}
    )
    assert upload.replace_spreadsheet("f1", xlsx, title="Lectors").title == "Lectors"
    [(operation, call)] = files.calls
    assert operation == "update"
    assert call["fileId"] == "f1"
    assert call["body"] == {"name": "Lectors", "mimeType": GOOGLE_SHEET_MIME_TYPE}
    assert call["media_body"].mimetype() == XLSX_MIME_TYPE
    assert call["media_body"].resumable() is False
    assert call["supportsAllDrives"] is True
    assert call["fields"] == "id,name,mimeType"


def test_from_credentials_builds_a_drive_v3_client():
    """The back-end builds its Drive client with the shared builder."""
    built = {}

    def build(**kwargs):
        built.update(kwargs)
        return "service"

    upload = GoogleDriveUpload.from_credentials("creds", build_fn=build)
    assert upload.service == "service"
    assert (built["serviceName"], built["version"], built["credentials"]) == (
        "drive",
        "v3",
        "creds",
    )


def test_the_interface_requires_every_operation():
    """A back-end missing an operation cannot be built."""

    class Partial(FileUpload):
        def lookup(self, file_id):
            return StoredFile(file_id, "")

    with pytest.raises(TypeError):
        Partial()


# --- the import pin ------------------------------------------------------------

PACKAGE = Path(parishkit.upload.__file__).parent
# Everything parishkit.upload may import: shared code only. It must never
# import parishkit.sync, parishkit.stewardship or Django, so both products
# (and the CLI tools) can use it.
ALLOWED_IMPORTS = {
    "__future__",
    "abc",
    "collections.abc",
    "dataclasses",
    "pathlib",
    "typing",
    "parishkit.google.auth",
    "parishkit.google.drive",
    "parishkit.retry",
    "parishkit.upload.base",
}


def imported_modules():
    """Every module named by an import statement in parishkit.upload."""
    names = set()
    for path in PACKAGE.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.add(node.module)
    return names


def test_the_upload_package_imports_only_shared_code():
    """Pin the import set; widening it is a deliberate change to this test."""
    assert imported_modules() == ALLOWED_IMPORTS


def test_importing_the_back_end_loads_no_product_or_django_code():
    """At run time too, nothing from either product or Django is loaded."""
    script = (
        "import json, sys; import parishkit.upload.google_drive; "
        "print(json.dumps(sorted(sys.modules)))"
    )
    loaded = json.loads(
        subprocess.run(
            [sys.executable, "-c", script],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )
    forbidden = ("parishkit.sync", "parishkit.stewardship", "django")
    assert [
        m for m in loaded if m.split(".")[0] == "django" or m.startswith(forbidden)
    ] == []
