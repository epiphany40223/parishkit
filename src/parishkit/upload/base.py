"""The FileUpload interface shared by every drive back-end."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


class UploadError(Exception):
    """A drive refused or failed an operation; the message is for people."""


class FileMissing(UploadError):
    """The file does not exist, or is not shared with the account in use.

    For a configured reference this is a broken reference to report, not a
    transient failure.
    """


@dataclass(frozen=True)
class StoredFile:
    """One file in a drive: its durable ID and what it is called now.

    ``can_replace`` says whether the account in use may replace the file's
    contents and rename it (only ``lookup`` reports it; search results leave
    it ``False``). ``is_spreadsheet`` says whether it is the drive's own
    spreadsheet type, which ``replace_spreadsheet`` needs.
    """

    id: str
    title: str
    is_spreadsheet: bool = False
    can_replace: bool = False


@dataclass(frozen=True)
class SearchResults:
    """Files found by ``search``; ``complete`` is false when the drive said
    some places could not be searched, so a file may be missing from the list.
    """

    files: list[StoredFile]
    complete: bool = True


class FileUpload(ABC):
    """Look up, find and replace files in a drive.

    Only what generated outputs (such as ministry rosters) need: files are
    chosen once by an administrator and then replaced on every run. A caller
    that replaces several files checks each with ``lookup`` first, so a bad
    later target is found before any file is changed. Every operation raises
    ``FileMissing`` or ``UploadError``, never a back-end library's errors.
    """

    @abstractmethod
    def lookup(self, file_id: str) -> StoredFile:
        """Return one file's current title and whether it can be replaced."""

    @abstractmethod
    def search(
        self, text: str = "", *, spreadsheets_only: bool = False, limit: int = 50
    ) -> SearchResults:
        """Find files for a picker, newest first.

        Matching is the drive's own title search, which may match whole
        words or word starts rather than any part of the title (Google Drive
        matches the start of words).
        """

    @abstractmethod
    def replace_spreadsheet(
        self, file_id: str, xlsx: Path, *, title: str
    ) -> StoredFile:
        """Replace a spreadsheet's contents with an ``.xlsx`` file and title it."""
