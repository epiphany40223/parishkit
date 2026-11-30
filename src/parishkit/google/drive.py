"""Google Drive helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from parishkit.config import ConfigError
from parishkit.google.auth import build_service, execute_google_request
from parishkit.retry import RetryPolicy

GOOGLE_SHEET_MIME_TYPE = "application/vnd.google-apps.spreadsheet"
XLSX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_WRITE_POLICY = RetryPolicy(attempts=1)


def build_drive_service(credentials: Any, *, build_fn: Any | None = None) -> Any:
    """Build a Drive API v3 service client from the given credentials."""
    return build_service("drive", "v3", credentials=credentials, build_fn=build_fn)


def get_file_metadata(
    service: Any,
    file_id: str,
    *,
    fields: str = "id,name,mimeType,modifiedTime",
) -> dict[str, Any]:
    """Fetch metadata for a single Drive file by ID.

    ``fields`` is a Drive partial-response field list controlling which metadata
    keys come back; the default keeps the response small (id, name, MIME type,
    modified time). Returns the parsed metadata mapping.
    """
    request = service.files().get(
        fileId=file_id,
        fields=fields,
        supportsAllDrives=True,
    )
    return execute_google_request(request)


def update_file_with_xlsx(
    service: Any,
    file_id: str,
    xlsx_path: str | Path,
    *,
    name: str,
) -> dict[str, Any]:
    """Replace a Drive file with an XLSX upload converted to Google Sheets.

    The old Epiphany roster workflow generated a complete workbook locally and
    uploaded it over the existing Drive file ID, asking Drive to keep the file
    as a native Google spreadsheet. That is one Drive update per roster target,
    instead of several Sheets API calls for values and formatting. The
    ``supportsAllDrives`` flag keeps the helper usable with shared drives.
    """
    try:
        from googleapiclient.http import MediaFileUpload
    except ImportError as exc:
        raise ConfigError(
            "Google Drive media uploads require the optional google dependencies; "
            "install parishkit[google]"
        ) from exc

    media = MediaFileUpload(
        str(Path(xlsx_path)),
        mimetype=XLSX_MIME_TYPE,
        resumable=False,
    )
    request = service.files().update(
        fileId=file_id,
        body={"name": name, "mimeType": GOOGLE_SHEET_MIME_TYPE},
        media_body=media,
        supportsAllDrives=True,
        fields="id,name,mimeType",
    )
    return execute_google_request(request, policy=_WRITE_POLICY)


def drive_query_literal(text: str) -> str:
    """Quote ``text`` as a Drive search string literal.

    Drive's query language takes single-quoted strings in which a backslash
    and a single quote must be backslash-escaped.
    """
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def search_files(
    service: Any,
    *,
    name_contains: str = "",
    mime_type: str | None = None,
    limit: int = 50,
    fields: str = "id,name,mimeType,modifiedTime",
) -> tuple[list[dict[str, Any]], bool]:
    """Find non-trashed files by title in every drive the user can reach.

    Searches My Drive, files shared with the user and Shared Drives
    (``corpora=allDrives``), following pages until ``limit`` files are
    found. ``name_contains`` uses Drive's ``name contains``, which matches
    the start of words in the title, not any substring. ``mime_type`` keeps
    one kind of file (for example :data:`GOOGLE_SHEET_MIME_TYPE`).
    Newest-modified files come first, so a short list shows the likeliest
    choices. Read-only, so transient failures are retried under the shared
    policy.

    Returns the files and whether the search was complete: Drive reports
    ``incompleteSearch`` when some drives could not be searched.
    """
    terms = ["trashed = false"]
    if name_contains:
        terms.append(f"name contains {drive_query_literal(name_contains)}")
    if mime_type:
        terms.append(f"mimeType = {drive_query_literal(mime_type)}")
    found: list[dict[str, Any]] = []
    complete = True
    page_token = None
    while len(found) < limit:
        response = execute_google_request(
            service.files().list(
                q=" and ".join(terms),
                corpora="allDrives",
                includeItemsFromAllDrives=True,
                supportsAllDrives=True,
                orderBy="modifiedTime desc",
                pageSize=min(limit - len(found), 100),
                pageToken=page_token,
                fields=f"nextPageToken,incompleteSearch,files({fields})",
            )
        )
        found.extend(response.get("files", []))
        complete = complete and not response.get("incompleteSearch")
        page_token = response.get("nextPageToken")
        if not page_token:
            break
    return found[:limit], complete
