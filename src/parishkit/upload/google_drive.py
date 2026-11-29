"""Google Drive back-end for FileUpload, Shared Drives included.

Built on the ``parishkit.google.drive`` helpers that the
``pk-create-ps-ministry-rosters`` CLI uses, so both send the same Drive
requests (``supportsAllDrives`` on every call). Google's errors are turned
into the interface's ``FileMissing`` and ``UploadError``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from parishkit.google.auth import GoogleAPIError, execute_google_request
from parishkit.google.drive import (
    GOOGLE_SHEET_MIME_TYPE,
    build_drive_service,
    search_files,
    update_file_with_xlsx,
)
from parishkit.retry import RetryError
from parishkit.upload.base import (
    FileMissing,
    FileUpload,
    SearchResults,
    StoredFile,
    UploadError,
)

# The roster CLI's preflight fields: what replacing a spreadsheet needs.
LOOKUP_FIELDS = (
    "id,name,mimeType,capabilities/canEdit,capabilities/canModifyContent,"
    "capabilities/canRename"
)
REPLACE_NEEDS = ("canEdit", "canModifyContent", "canRename")


def stored(metadata: Mapping[str, Any]) -> StoredFile:
    """A ``StoredFile`` from Drive file metadata."""
    capabilities = metadata.get("capabilities") or {}
    return StoredFile(
        id=str(metadata["id"]),
        title=str(metadata.get("name", "")),
        is_spreadsheet=metadata.get("mimeType") == GOOGLE_SHEET_MIME_TYPE,
        can_replace=all(capabilities.get(need) for need in REPLACE_NEEDS),
    )


def translated[T](call: Callable[[], T]) -> T:
    """Run ``call``, turning every failure into the interface's errors."""
    try:
        return call()
    except GoogleAPIError as error:
        if error.status_code == 404:
            raise FileMissing(
                "Google Drive has no such file, or it is not shared with the "
                "account ParishKit uses"
            ) from error
        raise UploadError(
            f"Google Drive refused the request (HTTP {error.status_code})"
        ) from error
    except RetryError as error:
        raise UploadError(
            "Google Drive could not be reached; try again later"
        ) from error
    except Exception as error:
        # Anything else (revoked credentials, DNS or TLS failures, an
        # unreadable file, missing Google libraries) is still the
        # interface's error. Only the type is named: library messages can
        # carry URLs or account details.
        raise UploadError(
            f"The Google Drive request failed ({type(error).__name__})"
        ) from error


class GoogleDriveUpload(FileUpload):
    """FileUpload over one authorized Drive v3 service client."""

    def __init__(self, service: Any) -> None:
        """Use ``service``, a Drive v3 client (see ``from_credentials``)."""
        self.service = service

    @classmethod
    def from_credentials(
        cls, credentials: Any, *, build_fn: Any | None = None
    ) -> GoogleDriveUpload:
        """Build the back-end from Google credentials with a Drive scope."""
        return cls(build_drive_service(credentials, build_fn=build_fn))

    def lookup(self, file_id: str) -> StoredFile:
        """Return the file's title, type and whether it can be replaced.

        A missing file is an expected outcome (a broken reference), so it is
        not logged as a warning; ``get_file_metadata`` cannot say that.
        """
        request = self.service.files().get(
            fileId=file_id, fields=LOOKUP_FIELDS, supportsAllDrives=True
        )
        return stored(
            translated(
                lambda: execute_google_request(request, expected_statuses=(404,))
            )
        )

    def search(
        self, text: str = "", *, spreadsheets_only: bool = False, limit: int = 50
    ) -> SearchResults:
        """Find files by title across My Drive, shared files and Shared Drives."""
        files, complete = translated(
            lambda: search_files(
                self.service,
                name_contains=text,
                mime_type=GOOGLE_SHEET_MIME_TYPE if spreadsheets_only else None,
                limit=limit,
            )
        )
        return SearchResults([stored(item) for item in files], complete)

    def replace_spreadsheet(
        self, file_id: str, xlsx: Path, *, title: str
    ) -> StoredFile:
        """Replace the Google Sheet's contents with ``xlsx``, as the roster CLI does."""
        return stored(
            translated(
                lambda: update_file_with_xlsx(self.service, file_id, xlsx, name=title)
            )
        )
