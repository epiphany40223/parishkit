"""The names behind a chosen-Family test review, as an export file (#817).

The Try this email as real Families page shows each DUID with its Family's name so
the Administrator recognizes the Families before real Family data goes to
the Testing recipient. ``pk-admin test families-preview --names`` captured
those names (``FamilyTestNamesSnapshot``) and requested a
``family_test_names`` export of them through the shared export lifecycle.
That command was retired by #2780: the page's review, read with ``pk-admin
post campaign_mail_families ... --out FILE`` (a personal-data page), shows
the names. The worker still renders an existing request's CSV, XLSX or PDF
(``information_rendering``, as the other captured reports; all three carry
the same columns, #966), so a retained export stays downloadable.

SQL checks that a capture is one row per reviewed DUID, in order, by an
Administrator, for the current Testing draft.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar
from zoneinfo import ZoneInfo

from parishkit.stewardship.campaigns.models import CampaignConfiguration

# The page's Reviewed Families columns, names and order (#932).
HEADINGS = ("Family", "Family DUID")
# Every data export offers CSV, XLSX and PDF (#966).
FORMATS = ("csv", "xlsx", "pdf")


@dataclass(frozen=True, repr=False)
class FamilyTestNamesDocument:
    """The captured names as the shared CSV, XLSX and PDF writers render them."""

    metadata: tuple[tuple[str, str], ...]
    rows: tuple[tuple[str, ...], ...]
    item_count: int
    requested_at: datetime
    headings: ClassVar[tuple[str, ...]] = HEADINGS
    title: ClassVar[str] = "Chosen-Family test names"
    sheet_name: ClassVar[str] = "Families"


def campaign_name(request):
    """The campaign's name in the configuration the capture was taken under."""
    return CampaignConfiguration.objects.values_list("name", flat=True).get(
        configuration_id=request.family_test_names_snapshot.configuration_id,
        record_id=request.campaign_id,
    )


def names_document(request):
    """The retained capture of one export, with its provenance as metadata.

    Every row is the name the review showed ("" for a DUID the source does
    not know, as the page shows none) and the Family's DUID, in the page's
    order.
    """
    snapshot = request.family_test_names_snapshot
    zone = ZoneInfo(request.browser_timezone)
    rows = snapshot.document["rows"]
    if len(rows) != snapshot.row_count:
        raise ValueError("The names export requires every reviewed Family.")
    metadata = (
        ("Report", FamilyTestNamesDocument.title),
        ("Parish", request.configuration.parish.name),
        # Named like every other report's, so the PDF eyebrow shows it.
        ("Campaign", campaign_name(request)),
        ("Captured at", snapshot.created_at.astimezone(zone)),
        ("Requested at", request.created_at.astimezone(zone)),
        ("Display time zone", request.browser_timezone),
        ("Families", f"{snapshot.row_count:,}"),
        (
            "Privacy",
            "Real Family names. Share only with authorized recipients, and "
            "delete the file once used.",
        ),
    )
    return FamilyTestNamesDocument(
        metadata,
        tuple((row["name"], str(row["duid"])) for row in rows),
        snapshot.row_count,
        request.created_at,
    )
