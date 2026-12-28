"""Every CSV download opens with UTF-8's byte-order mark, once (#4067).

Excel on Windows needs it to read accented names in a double-clicked file.
"""

import csv
import io
import re
from codecs import BOM_UTF8
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import parishkit.stewardship
from parishkit.stewardship.accounts import ministry_leader_exports
from parishkit.stewardship.audit import log_reads
from parishkit.stewardship.reports import (
    census_changes,
    limitations,
    pledge_review_views,
    questions,
    renewals,
)
from parishkit.stewardship.reports.directory_rendering import directory_csv
from parishkit.stewardship.reports.information_rendering import information_csv
from parishkit.stewardship.reports.participation import participation_csv
from parishkit.stewardship.web.exports import csv_writer

from . import test_ministry_followup_exports as ministry_samples
from .participation_samples import document as participation
from .pledge_samples import SUBMITTED, pledge_row
from .test_directory_rendering import document as directory
from .test_directory_rendering import item as family

ZONE = ZoneInfo("America/Chicago")
NAMES = {"parish": "P", "campaign": "C", "as_of": SUBMITTED}
NO_ANSWERS = {"members": [], "families": []}


def written(write, document):
    """What ``write(document, stream)`` leaves in the caller's open stream."""
    stream = io.BytesIO()
    write(document, stream)
    return stream.getvalue()


FILES = {
    "pledges": lambda: pledge_review_views.pledges_csv(
        [pledge_row(family_name="Garc\u00eda, Zo\u00eb")], ZONE
    ),
    "pledges in Testing": lambda: pledge_review_views.pledges_csv(
        [pledge_row()], ZONE, testing=True
    ),
    "census": lambda: census_changes.census_csv({"rows": []}, ZONE),
    "limitations": lambda: limitations.limitations_csv(NO_ANSWERS, ZONE),
    "limitations in Testing": lambda: limitations.limitations_csv(
        NO_ANSWERS, ZONE, testing=True
    ),
    "renewals": lambda: renewals.renewals_csv([], ZONE),
    "questions": lambda: questions.answers_csv([], ZONE, testing=True),
    "leaders": lambda: ministry_leader_exports.export_body(
        "leaders", [], "csv", ZONE, **NAMES
    ),
    "logs": lambda: log_reads.export_body([], "csv", ZONE, as_of=SUBMITTED),
    "participation": lambda: written(participation_csv, participation()),
    "directory": lambda: written(directory_csv, directory([family()])),
    "information": lambda: written(information_csv, ministry_samples.document()),
}


@pytest.mark.parametrize("name", FILES)
def test_every_csv_opens_with_one_mark(name):
    """Before the first heading, the header block and the Testing row alike."""
    body = FILES[name]()
    assert body.startswith(BOM_UTF8) and body.count(BOM_UTF8) == 1
    first = next(csv.reader(io.StringIO(body.decode("utf-8-sig"))))
    assert first and first[0] and not first[0].startswith("\ufeff")


def test_the_mark_is_all_that_changed():
    """The bytes after it are the plain UTF-8 file of before."""
    assert FILES["pledges"]()[3:].startswith(b"Family,ParishSoft status,Family DUID,")
    assert '\r\n"Garc\u00eda, Zo\u00eb",,101,"$1,200.00",Weekly,'.encode() in (
        FILES["pledges"]()
    )


class Pieces(io.RawIOBase):
    """A stream that keeps each write, as a file written piece by piece."""

    def __init__(self):
        """Nothing written yet."""
        super().__init__()
        self.pieces = []

    def writable(self):
        """Only written to; it can neither seek nor tell."""
        return True

    def write(self, data):
        """Keep one piece."""
        self.pieces.append(bytes(data))
        return len(data)


def test_a_file_written_in_pieces_has_the_mark_only_first():
    """Each row goes straight out, and the caller's stream stays open."""
    stream = Pieces()
    with csv_writer(stream) as writer:
        writer.writerow(("A",))
        assert b"".join(stream.pieces) == BOM_UTF8 + b"A\r\n"
        for number in range(3000):
            writer.writerow((number, "Zo\u00eb"))
    assert not stream.closed
    body = b"".join(stream.pieces)
    assert len(stream.pieces) > 3000 and body.count(BOM_UTF8) == 1
    assert body.endswith("2999,Zo\u00eb\r\n".encode())


def test_no_other_code_writes_a_csv():
    """A new export goes through ``csv_writer`` too, so it has the mark."""
    package = Path(parishkit.stewardship.__file__).parent
    found = {
        path.relative_to(package).as_posix()
        for path in package.rglob("*.py")
        if re.search(r"\bcsv\.(writer|DictWriter)\(", path.read_text("utf-8"))
    }
    assert found == {"web/exports.py"}
