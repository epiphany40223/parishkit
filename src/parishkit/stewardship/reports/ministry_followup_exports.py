"""Export these requests: the worklist's filtered set as a file (#1157, #1684).

The Members joining and Members leaving lists, and their CSV, XLSX and PDF
exports, were retired (Administrator decision, 2026-10-12, option (a)). Their
download moved to the Ministry follow-up queue: every request the queue's
applied filters, search and sort select (not just the page shown), with each
Member's contact details as the request page shows them, leader-scoped
exactly as the queue is.

The file is rendered on request, as Census changes is, rather than queued
as a stored export: a stored capture would need a schema change, since
the export capture trigger accepts only one Ministry's join or leave list
or a packet. The rows come from the queue's
own selection read whole (``followup_page``) and the details from
``ministry_contacts``, all inside one guarded read; the file uses the same
document and writers as the retired lists' exports, so its Report
information sheet, PDF report card and privacy line are theirs. A
Ministry leader's file is leaner: it leaves out the report details in
``LEADER_LEAVES_OUT`` (Administrator decision, 2026-11-09, #2406).

Staff and Administrators have one more format, the List for typing (#4306): a short
table of the requests still to enter by hand (``ministry_typing_list``), from the same
read and with the same audit record.

Like those exports it is not privileged (only the directory, postal,
financial and timeline files are, #547). It holds exact times (Last
contact), so it asks for no time zone: it writes them in the browser's zone
and, in a Staff or Administrator's file, states that zone (#1679). Each
download is audited with its
count, the sorted Ministry DUIDs in the file and whether the
contacts were operational or publish-restricted; never names, contact
values, filters or search text.
"""

import io
from dataclasses import replace
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from parishkit.stewardship.accounts.actor_names import actor_text
from parishkit.stewardship.accounts.authentication import denial, runtime
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.pipeline import TERMS, Stage
from parishkit.stewardship.schema_primitives import timezone_names
from parishkit.stewardship.source.snapshot_names import (
    snapshot_family_names,
    with_data_time,
)
from parishkit.stewardship.source.source_status import NAME_NOT_RECORDED
from parishkit.stewardship.storage import StorageInvariantError
from parishkit.stewardship.web import dates, drawn_answers, pdf_deadline
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    filters,
    validation_response,
)
from parishkit.stewardship.web.exports import (
    DEFAULT_EXPORT_FORMAT,
    download_headers,
    page_download,
)
from parishkit.stewardship.web.presentation import phone as format_phone
from parishkit.stewardship.web.refusals import Refusal
from parishkit.stewardship.web.responses import campaign_response
from parishkit.stewardship.web.review_worklist import LATE, NOT_SEEN
from parishkit.stewardship.workflows.models import MinistryRequest

from . import ministry_worklist, testing_files
from .export_views import SAFE_FAILURES
from .file_commitment import (
    COMMITMENT_PERIOD,
    commitment_period,
    period_details,
    with_period,
)
from .file_filters import filter_line
from .information_rendering import render_information
from .late_answers import mark_late
from .ministries import reads_every_ministry
from .ministry_contacts import current_ministry, request_contacts, scoped
from .ministry_documents import MinistryDocument, new_member_labels
from .ministry_followup import (
    EXPORT_PDF_LIMIT,
    STATES,
    FollowupQuery,
    followup_page,
    request_notes,
)
from .ministry_followup_views import _error, _page_name, _principal
from .ministry_typing_list import new_people, to_type, typing_cells, typing_pdf
from .ministry_worklist import (
    WorklistQuery,
    asked_again,
    chosen,
    is_leader,
    ministry_to_enter,
    place,
    read_rows,
    reviewer_value,
    state_lines,
)
from .pdf_design import FORMAT_LABEL
from .read_admission import admit_report_read
from .response_dashboard import counted_now

FORMATS = {
    "csv": "text/csv",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
    # The List for typing (#4306), a table of its own: ``ministry_typing_list``.
    "typing": "application/pdf",
}
TITLE = "Ministry follow-up requests"
# Named as in the Pledges files.
LAST_DECISION = ("Last decision", "Last decision at")
# The queue's columns in its order (Member, Member DUID, Ministry, Request,
# Status, Last contact), with Status split into Status and Outcome as the
# page's one cell shows them, then each request's contact details from its
# request page (UX conventions, Downloaded files). The join-only and
# leave-only details are blank on the other kind's rows. Submitted follows
# Request, in a leader's file too, as each request's page shows it: once the site
# is gone, nothing else can say when a request came in (#4386, which replaced
# #1157's choice of a file without it). One that the parish added has the time
# of the Family's response that it was added to.
# The roster-entry columns of the retired Roster changes to enter file follow
# (R39 finding 2): the Member's ParishSoft status and Family beside the
# Member, and whether a later response replaced the request and who marked
# it entered, and when, after the Reviewer's value. A Ministry leader's
# file leaves the Family and the marks blank, as their page shows neither.
# Notes holds what the request's own page shows its reader (``request_notes``,
# #4244): once the site is gone, no other file has them.
# Ministry to enter stands before Ministry, the Family's own wish, which an Edit
# leaves as it was: whoever types from a file must not enter that one (#4277).
# Who decided last, and when (``LAST_DECISION``, #4322), stand among the columns that
# a volunteer's copy leaves out, from Last contact on. A leader's file has neither.
HEADINGS = (
    "Member",
    "Member DUID",
    "ParishSoft status",
    "Family",
    "Family DUID",
    "Ministry to enter",
    "Ministry",
    "Request",
    "Submitted",
    "Stage",
    "Decision",
    "Reviewer's value",
    "Replaced by a later response",
    "Entered by",
    "Entered at",
    "Last contact",
    *LAST_DECISION,
    "Notes",
    "Email",
    "Phones",
    "Known primary Family address",
    "Gender",
    "Age",
    "Current Ministry role",
)
# The PDF's card for one request, as a pledge's: what Staff type into ParishSoft
# comes first and together, then the Family's own wish and its review, and the
# contact details last. No heading stands between them as on a pledge: on most cards
# the two Ministries are the same, and it would take a third card off each page.
CARD_LINES = (
    ("Ministry to enter", "Request"),
    ("Family", "Family DUID", "Current Ministry role", "ParishSoft status"),
    ("Ministry", "Submitted", "Reviewer's value", "Last contact"),
    ("Stage", "Decision"),
    LAST_DECISION,
    ("Entered by", "Entered at"),
    ("Replaced by a later response", "Notes"),
    ("Email", "Phones", "Known primary Family address", "Gender", "Age"),
)
# A spreadsheet cell holds 32,767 characters and drops the rest unsaid. One
# note has 5,000 at most, so the newest always fit.
NOTES_LIMIT = 27_000
MORE_NOTES = "Earlier notes are only on the request's page."
# The queue's own words for a request with no recorded contact attempt.
NO_CONTACT = "None recorded"
# A request nobody has decided yet: its Decision reads its Stage's words
# rather than a blank cell (the Administrator, 2026-11-09, #2412).
UNDECIDED = Stage.TO_REVIEW.label
UNAVAILABLE = "Unavailable"
PRIVACY = "Sensitive parish information. Share only with authorized recipients."
# The report details a Ministry leader's file leaves out, in every format
# (Administrator decision, 2026-11-09, #2406): a leader's file holds only
# what a leader needs, while Staff and Administrators keep them to audit a
# file. "Text representation" is the renderers' own note on escaped
# characters (``information_rendering.FORMAT_NOTE``), which the document's
# ``format_note`` turns off. The commitment period (#4334) is for whoever
# types into ParishSoft, which a leader doesn't (#1160).
LEADER_LEAVES_OUT = frozenset(
    {
        COMMITMENT_PERIOD,
        "Display time zone",
        "Age reference date",
        "Matching results",
        "Filters",
        "Privacy",
        "Contacts",
        "Addresses",
        FORMAT_LABEL,
    }
)
# The fix for a PDF above EXPORT_PDF_LIMIT requests; the line below the
# queue's export row says the same while its filters select more
# (ministry-followup.html).
PDF_TOO_LARGE_FIX = _("Choose CSV or XLSX, or narrow the filters.")
# Step 1 of a Ministry leader's My review work posts only these (#2405, the
# #2406 contract), while Review in bulk's form always adds its filters and
# sort (``WorklistQuery.form_values``). That page offers XLSX and PDF and
# has no filters, so its refusal names only its spreadsheet button, as its
# own line does (review-leader-steps.html, #2411).
LANDING_FIELDS = frozenset(
    {"csrfmiddlewaretoken", "stage", "format", "browser_timezone"}
)
LANDING_FIX = _("Choose Download spreadsheet (XLSX).")


class PdfTooLarge(ValueError):
    """A PDF was asked for more requests than one may hold (EXPORT_PDF_LIMIT)."""


def pdf_refusal(principal=None, *, landing=False, message=None):
    """The answer to a PDF above the limit: a typed refusal with a way back.

    The queue page, and a Ministry leader's My review work, offer no PDF
    while the file would hold more than the limit, so the limit answers only a
    stale page or a hand-made form. Its way back names the queue as
    ``principal`` knows it (#2393). ``landing`` is a post from My review
    work's Step 1 (``LANDING_FIELDS``, #2405): its fix names only XLSX and
    its way back is that page. ``message`` replaces the limit's words when
    it was the time that ran out (``pdf_deadline``), which can also answer
    an ordinary click.
    """
    from parishkit.stewardship.accounts.review_work import home_label

    return validation_response(
        [FieldError(ErrorCode.INVALID, "format")],
        refusal=Refusal(
            message
            or format_lazy(
                _("The PDF is limited to {limit} requests."),
                limit=f"{EXPORT_PDF_LIMIT:,}",
            ),
            fix=LANDING_FIX if landing else PDF_TOO_LARGE_FIX,
            link=reverse("admin:index" if landing else "admin:ministry_report"),
            link_label=format_lazy(
                _("Return to {page}"),
                page=home_label(principal) if landing else _page_name(principal),
            ),
        ),
    )


def _contact_values(details, action):
    """A request's contact cells, in HEADINGS order from Email to role.

    ``action`` is the request's kind. No readable details (``details`` is
    None) reads Unavailable only in the cells that apply to that kind; the
    other kind's cells stay blank, as on a readable row.
    """
    if details is None:
        if action == "leave":
            return (UNAVAILABLE, UNAVAILABLE, "", "", "", UNAVAILABLE)
        return (UNAVAILABLE,) * 5 + ("",)
    emails = "\n".join(details["emails"])
    phones = "\n".join(
        f"{key}: {format_phone(value)}"
        for key, value in sorted(details["phones"].items())
    )
    email = (
        "Not published"
        if details["email_visibility"] == "not_published"
        else emails or UNAVAILABLE
    )
    phone = (
        "Not published"
        if details["phone_visibility"] == "not_published"
        else phones or UNAVAILABLE
    )
    if details["kind"] == "leave":
        return (email, phone, "", "", "", details["current_role"] or UNAVAILABLE)
    return (
        email,
        phone,
        "\n".join(details["address_lines"]) or UNAVAILABLE,
        details["gender"] or UNAVAILABLE,
        # A number, so the XLSX's cell is one (#4067).
        details["age"] if details["age"] is not None else UNAVAILABLE,
        "",
    )


def notes_cell(notes, zone):
    """A request's Notes cell: each of ``request_notes``' on a line of its own.

    Newest first, each after its day in ``zone``, in the parish's date format,
    which the caller lends (``dates.using``). A cell too long for a spreadsheet
    ends by saying where the rest is.
    """
    lines, size = [], 0
    for when, note in notes:
        if size > NOTES_LIMIT:
            lines.append(MORE_NOTES)
            break
        day = dates.format_date(when.astimezone(zone).date(), compact=True)
        lines.append(f"{day}: {note}")
        size += len(lines[-1]) + 1
    return "\n".join(lines)


def _decision(row):
    """A row's Decision cell: its decision's words, or To review while the
    request waits for one (#2412).

    Only a request at the To review stage (its ``placement``, from
    ``ministry_worklist.place``) reads To review, decided by the stage
    itself rather than its words, which a reader's view may relabel; a
    History or Confirmed request nobody decided keeps a blank Decision,
    since none is due.
    """
    if row["decision_label"]:
        return row["decision_label"]
    return UNDECIDED if row["placement"].stage is Stage.TO_REVIEW else ""


def stage_cell(row, lines=()):
    """The Stage with the Not seen flag, then the page's ``lines`` about the row's
    state (``ministry_worklist.state_lines``) and whether the request is Late, as
    the other files with a Submitted column say (``late_answers``)."""
    label = row["stage_label"]
    if row.get("late"):
        lines = (*lines, f"{LATE}.")
    if row.get("not_seen"):
        label = f"{label}, {TERMS[NOT_SEEN]}"
    return ". ".join((label, " ".join(lines))) if lines else label


def filter_words(query, ministries):
    """``query``'s filters in words, the Ministry by its name in ``ministries``."""
    names = {str(ministry["duid"]): ministry["name"] for ministry in ministries}
    stage = getattr(query, "stage", "")
    if stage:
        narrowed = query.search or query.kind != "any"
    else:
        # The follow-up queue's older form, which had a Status and no Stage.
        narrowed = query.search or {query.action, query.state, query.outcome} != {"any"}
    return filter_line(
        stage,
        ministry=query.ministry and names.get(query.ministry, f"DUID {query.ministry}"),
        narrowed=bool(narrowed),
    )


def family_keys(rows):
    """Give each follow-up row its Family DUID and Family name, in place.

    One read for the requests' Family DUIDs and one for their names
    (``_family_names``), for the rows given: the roster-entry columns of a
    Staff or Administrator's file name each Family as the worklist does.
    Returns ``rows``.
    """
    families = {
        str(pk): family
        for pk, family in MinistryRequest.objects.filter(
            pk__in=[row["id"] for row in rows]
        ).values_list("pk", "submission__family__family_duid")
    }
    names = _family_names({families.get(str(row["id"])) for row in rows} - {None})
    for row in rows:
        row["family_duid"] = families.get(str(row["id"]))
        row["family_name"] = names.get(row["family_duid"], "")
    return rows


def _family_names(duids):
    """Each Family's surname-and-heads name, from the current ParishSoft data.

    The shared helper names a Family as every Admin table does (#932), and
    one with no usable surname "Name not recorded in ParishSoft" (#1216).
    With no promoted data, or a compacted snapshot, the names are blank and
    the Family DUID still identifies the Family.
    """
    if not duids:
        return {}
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT snapshot_id FROM stewardship_source_current WHERE singleton"
        )
        found = cursor.fetchone()
    return snapshot_family_names(found[0], duids, NAME_NOT_RECORDED) if found else {}


def queue_document(
    result,
    contacts,
    query,
    *,
    parish_name,
    requested_at,
    zone,
    notes=None,
    states=None,
    decisions=None,
    roster=False,
    lean=False,
    testing=False,
    period="",
):
    """The file's one detached document: report details and one row a request.

    ``result`` is the queue's whole filtered selection (``followup_page``),
    ``contacts`` the details by request id (``request_contacts``),
    ``notes`` the Notes cells by request id (``notes_cell``), ``states`` the
    lines beside each Stage by request id (``state_lines``),
    ``decisions`` the last decisions by request id (``last_decisions``) and
    ``zone`` the chosen display ``ZoneInfo``. ``roster`` fills the
    roster-entry columns (Staff and Administrators; the rows then carry
    their Family keys, ``family_keys``) and adds ``LAST_DECISION``'s.
    ``lean`` is a Ministry leader's
    file, whose report details leave out ``LEADER_LEAVES_OUT`` (#2406).
    ``testing`` says the requests are a Testing rehearsal's, which every
    file then says (``testing_files``, #3151). ``period`` is the
    campaign's ``commitment_period``.
    Every value is text, an age or an aware time placed in ``zone``, so the
    CSV, XLSX and PDF writers render the same cells.
    """

    def instant(value):
        """An aware time in the display zone, or blank."""
        return value.astimezone(zone) if value else ""

    def decided(row):
        """The ``LAST_DECISION`` cells, which a leader's file doesn't have."""
        if not roster:
            return ()
        by, at, _note = (decisions or {}).get(str(row["id"]), ("", None, ""))
        return actor_text(by), instant(at)

    rows = result["rows"]
    new_members = new_member_labels(
        [
            {
                "member_name": row["member_name"],
                "member_duid": row["member_duid"],
                "proposed_id": (contacts.get(row["id"]) or {}).get("proposed_id"),
            }
            for row in rows
        ]
    )
    lines = []
    for row in rows:
        details = contacts.get(row["id"])
        proposed = (details or {}).get("proposed_id")
        request = "Join" if row["action"] == "join" else "Leave"
        if row["action"] == "leave" and row.get("cannot_serve"):
            request += " (cannot participate)"
        entered = roster and row.get("roster_entered")
        lines.append(
            (
                row["member_name"],
                str(row["member_duid"])
                if row["member_duid"]
                else new_members.get(proposed, "New Member"),
                # Blank while ParishSoft lists the Member; else #1216's phrase.
                row["source_mark"][0] if row.get("source_mark") else "",
                row.get("family_name", "") if roster else "",
                str(row["family_duid"]) if roster and row.get("family_duid") else "",
                ministry_to_enter(row),
                row["ministry_name"],
                request,
                instant(row["submitted_at"]),
                # The review pipeline's words (#1684), as the worklist shows
                # them to this reader.
                stage_cell(row, (states or {}).get(row["id"], ())),
                _decision(row),
                reviewer_value(row),
                "Yes"
                if roster and row.get("latest") is False and not row.get("set_aside")
                else "",
                (actor_text(row["roster_by"]) or "Former portal user")
                if entered
                else "",
                instant(row["roster_at"]) if entered else "",
                instant(row["last_contact_at"]) or NO_CONTACT,
                *decided(row),
                (notes or {}).get(row["id"], ""),
            )
            + _contact_values(details, row["action"])
        )
    report_dates = {
        details["report_date"] for details in contacts.values() if details
    } - {None}
    filtered = filter_words(query, result.get("ministries", ()))
    metadata = (
        ("Report", TITLE),
        ("Parish", parish_name),
        ("Campaign", result["metadata"]["name"]),
        *period_details(period),
        ("Source as of", instant(result["metadata"]["source_as_of"])),
        ("Requested at", instant(requested_at)),
        ("Display time zone", zone.key),
        *(
            (("Age reference date", date.fromisoformat(min(report_dates))),)
            if report_dates
            else ()
        ),
        ("Matching results", f"{len(rows):,}"),
        ("Filters", filtered),
        ("Privacy", PRIVACY),
        (
            "Contacts",
            "Publication flags and contact values are from the ParishSoft data "
            "as of the source time above. "
            + (
                "In Testing, Ministry leaders receive only published values."
                if testing
                else "Ministry leaders receive the email "
                "and phones of each Member who asked to join or leave their "
                "Ministry, except a Member who cannot participate in any "
                "Ministries, and otherwise only published values."
            ),
        ),
        (
            "Addresses",
            "Known primary Family address, for join requests; separate mailing "
            "address unavailable in source.",
        ),
        # With replaced and withdrawn requests included, an earlier version's
        # row reads like its Member's current data, as the retired lists said.
        *(
            (
                (
                    "Request history",
                    "Replaced and withdrawn requests are included. Replaced and "
                    "cancelled rows are earlier versions, not extra current "
                    "requests. Names and contact details come from the current "
                    "ParishSoft data, not from when each version was submitted.",
                ),
            )
            # The command line's FollowupQuery may ask for every revision;
            # Staff's worklist view lists replaced roster rows (R39).
            if getattr(query, "history", "current") == "all"
            or any(
                row.get("latest") is False and not row.get("set_aside") for row in rows
            )
            else ()
        ),
        *testing_files.details(testing),
    )
    leaves_out = LEADER_LEAVES_OUT if lean else frozenset()
    return MinistryDocument(
        tuple((label, value) for label, value in metadata if label not in leaves_out),
        tuple(lines),
        len(lines),
        requested_at,
        HEADINGS
        if roster
        else tuple(name for name in HEADINGS if name not in LAST_DECISION),
        TITLE,
        sheet_name="Ministry requests",
        format_note=FORMAT_LABEL not in leaves_out,
        header_rows=testing_files.details(testing),
        card_lines=CARD_LINES
        if roster
        else tuple(line for line in CARD_LINES if line != LAST_DECISION),
        # Under every page's title, so that one page of a pile says it too.
        frame_details=()
        if "Filters" in leaves_out
        else (with_period(filtered, period),),
    )


def _choices(parameters):
    """The queue's filters, and the file's format and display zone.

    The form posts the applied queue view's filters, search and sort (the
    page and page size only window the screen, so they are ignored), the
    format (XLSX when none is posted, as every other page download gives,
    #3780) and the browser's zone, posted unasked (an explicit ``timezone``
    from an older tab or ``pk-admin`` wins, #1679); anything else, or a
    repeated value, is a 400.
    So is any Status choice but the queue's own statuses: a Member no longer
    in ParishSoft never goes into the file (Administrator, 2026-10-13), even
    from the Staff-only Status choice that lists them (#1217).
    """
    # The page's form posts the worklist's view (#1684), with its Stage;
    # a post of the queue's Status and Outcome filters (the retired
    # ``pk-admin followup export``'s, #2780) is still read as before.
    worklist = "stage" in parameters or "members" in parameters
    kind = WorklistQuery if worklist else FollowupQuery
    values = filters(
        parameters,
        allowed={
            "csrfmiddlewaretoken",
            "format",
            "timezone",
            "browser_timezone",
            *kind.__dataclass_fields__,
        },
    )
    values.pop("csrfmiddlewaretoken", None)
    fmt = values.pop("format", DEFAULT_EXPORT_FORMAT)
    zone = dates.download_zone(
        values.pop("timezone", None), values.pop("browser_timezone", None)
    )
    if fmt not in FORMATS or (zone != "UTC" and zone not in timezone_names()):
        raise ValueError("Invalid follow-up export choice.")
    # The old filters' default leaves out what is to be typed.
    if fmt == "typing" and not worklist:
        raise ValueError("Invalid follow-up export choice.")
    query = kind.parse(values)
    if worklist and query.members != "current":
        raise ValueError("Invalid follow-up export choice.")
    if not worklist and query.state not in {"any", "unresolved", *STATES}:
        raise ValueError("Invalid follow-up export choice.")
    return replace(query, page=1), fmt, ZoneInfo(zone)


def _audit(principal, campaign_id, outcome, count=0, ministries=(), **extra):
    """Retain the download's count and Ministry scope, never its values.

    ``ministries`` are the sorted Ministry DUIDs actually in the file, so
    the Admin log's Ministry filter finds the download, as it finds a
    Ministry export's result scope; ``ministry_operational`` says whether
    its contacts were operational or publish-restricted. ``extra`` is a
    Testing file's ``report_mode`` (``testing_files.audit_mode``).
    """
    with transaction.atomic():
        system = SystemConfiguration.objects.select_related(
            "active_configuration__parish"
        ).get()
        record_action(
            Action.MINISTRY_FOLLOWUP_EXPORTED,
            actor_kind=ActorKind.PORTAL_USER,
            actor_id=principal.identity,
            subject_id=campaign_id,
            parish_id=system.active_configuration.parish.pk,
            campaign_id=campaign_id,
            context={
                "outcome": outcome,
                "count": count,
                "ministry_duids": sorted(set(ministries)),
                "ministry_operational": reads_every_ministry(principal),
                **extra,
            },
        )


def export_file_name(fmt, now, *, testing=False):
    """The download's file name, stamped with the UTC instant ``now``."""
    stem = "stewardship-ministry-requests"
    if fmt == "typing":
        stem, fmt = f"{stem}-to-type", "pdf"
    return testing_files.download_name(
        stem, now.strftime("%Y%m%d-%H%M%SZ"), fmt, testing
    )


def export_body(campaign_id, query, principal, fmt, zone, progress, *, scope=None):
    """The queue's filtered requests as the chosen file's bytes, times in ``zone``.

    Runs inside the guarded read. ``query``, ``fmt`` and ``zone`` are what
    ``_choices`` returned. ``progress`` is a dict that receives ``count``
    and ``ministries`` (the Ministry DUIDs of the rows) as soon as the
    selection is read, so a file that fails afterwards, a PDF above the
    limit included, is still audited with what it reached. The page's
    download renders through here, which ``pk-admin post`` saves with
    ``--out``. ``scope`` is the answers read (live ones when None); a Testing
    rehearsal's file says so, and a Ministry leader's holds published
    contact details only, as their page does (#3151).

    The List for typing (``typing``, #4306) is of the same rows without those that
    need no typing, so its count, Ministries and limit are of the rest. A Ministry
    leader is refused it here, inside the read, where their role is the fresh one.
    """
    typing = fmt == "typing"
    if typing and is_leader(principal):
        raise PermissionError("The List for typing is for Staff.")
    # The queue's own selection with its default Member presence, so a
    # Member no longer in ParishSoft is left out of the file as from the
    # queue (#1217, Administrator, 2026-10-13).
    if isinstance(query, WorklistQuery):
        result = read_rows(campaign_id, query, principal, **scoped(scope))
        if not is_leader(principal):
            # From every stage, as on the page: the one added is at another (#4322).
            added = ministry_worklist.replacements(result["rows"])
            for row in result["rows"]:
                row["replaced_by"] = added.get(str(row["id"]))
        result["rows"] = chosen(result["rows"], query.stage)
    else:
        result = place(
            followup_page(campaign_id, query, principal, whole=True, **scoped(scope)),
            principal,
        )
    selected = len(result["rows"])
    if typing:
        result["rows"] = to_type(result["rows"])
    progress["count"] = count = len(result["rows"])
    # The Ministries the rows' contacts are read under (#1718).
    progress["ministries"] = tuple(current_ministry(row) for row in result["rows"])
    # Refused before any contact is read or page drawn. The page opens its
    # content before its response is returned, so this reaches the view as
    # an exception, never as a broken download.
    if fmt in ("pdf", "typing") and count > EXPORT_PDF_LIMIT:
        raise PdfTooLarge("Too many requests for one PDF.")
    result["metadata"] = with_data_time(result["metadata"])
    contacts = request_contacts(campaign_id, principal, result["rows"], **scoped(scope))
    # The roster-entry columns are Staff's and Administrators' (R39 finding
    # 2): one read each for the rows' Family DUIDs and names.
    roster = not is_leader(principal)
    if roster:
        family_keys(result["rows"])
    parish = (
        SystemConfiguration.objects.select_related("active_configuration__parish")
        .get()
        .active_configuration.parish
    )
    # Of the configuration in force in this guarded read, as the rows are. A
    # leader's file leaves it out, so it isn't read for one.
    period = ""
    if roster:
        campaign = Campaign.objects.select_related("active_configuration").get(
            pk=campaign_id
        )
        period = commitment_period(
            campaign.active_configuration.values, parish.date_format
        )
    asked = asked_again(result["rows"])
    requested_at = dates.download_instant(database_now())
    testing = testing_files.is_testing(scope)

    def day(when):
        """A time's date, as the notes give theirs."""
        return dates.format_date(when.astimezone(zone).date(), compact=True)

    if typing:
        with dates.using(parish.date_format):
            return typing_pdf(
                typing_cells(
                    result["rows"],
                    contacts,
                    asked,
                    day,
                    people=new_people(result["rows"]),
                    ministries=result.get("ministries", ()),
                ),
                zone,
                parish=parish.name,
                campaign=result["metadata"]["name"],
                as_of=requested_at,
                filters=filter_words(query, result.get("ministries", ())),
                left_out=selected - count,
                data_as_of=result["metadata"]["source_as_of"],
                privacy=PRIVACY,
                period=period,
                testing=testing,
            )
    mark_late(campaign_id, result["rows"])
    if roster:
        ministry_worklist.mark_ends(campaign_id, result["rows"])
    # Their days read as in the PDF, in every format: the cell is text.
    noted = request_notes([row["id"] for row in result["rows"]], leader=not roster)
    with dates.using(parish.date_format):
        notes = {key: notes_cell(found, zone) for key, found in noted.items()}
        states = {
            row["id"]: state_lines(row, asked.get(str(row["id"])), day)
            for row in result["rows"]
        }
    document = queue_document(
        result,
        contacts,
        query,
        parish_name=parish.name,
        # Truncated so Requested at keeps Created's second (#2453).
        requested_at=requested_at,
        zone=zone,
        notes=notes,
        states=states,
        decisions=ministry_worklist.last_decisions(result["rows"], leader=False)
        if roster
        else None,
        roster=roster,
        # A Ministry leader's file is the lean one (#2406).
        lean=not roster,
        testing=testing,
        period=period,
    )
    output = io.BytesIO()
    # The PDF dates itself in the parish's date format, lent explicitly, as
    # the other on-request downloads do.
    with dates.using(parish.date_format):
        render_information(document, output, format=fmt)
    return output.getvalue()


@page_download("ministry_followup")
@require_POST
def export(request, campaign_id):
    """Download the queue's filtered requests as CSV, XLSX or PDF (#1157).

    Admission, the guarded read and failure handling follow the queue's own
    page: a reader the queue would refuse is refused here, and the rows are
    exactly those the queue's selection gives this reader.
    """
    finish, handed_off = None, False
    try:
        service = runtime()
        principal = _principal(request, service.store)
        if request.GET or campaign_id is None:
            raise ValueError("The export takes the queue's form only.")
        query, fmt, zone = _choices(request.POST)
        admit_report_read(campaign_id)
        finalized, progress, scope = False, {}, None

        def finish(completed, unfinished=Outcome.FAILED):
            """Audit completion once, after releasing the read transaction."""
            nonlocal finalized
            if finalized:
                return
            finalized = True
            try:
                _audit(
                    principal,
                    campaign_id,
                    Outcome.SUCCEEDED if completed else unfinished,
                    progress.get("count", 0),
                    progress.get("ministries", ()),
                    **testing_files.audit_mode(scope),
                )
            except (DatabaseError, StorageInvariantError) as error:
                emit_failure(error, event=Event.REPORT_AUDIT_FAILED)

        def authorize(guard):
            """A role change while the file is produced ends it."""
            nonlocal principal
            fresh = _principal(request, service.store, read_only=True)
            if fresh.identity != principal.identity:
                raise PermissionError("Ministry follow-up access changed.")
            principal = fresh
            admit_report_read(campaign_id)

        def content():
            """Read, shape and render the file inside the guarded read.

            The answers that count now (#3151) are chosen here, once, and a
            download from a page drawn with other answers is refused before
            anything is read.
            """
            nonlocal scope
            scope = counted_now(campaign_id)
            drawn_answers.check(request, scope)
            return iter(
                (
                    export_body(
                        campaign_id, query, principal, fmt, zone, progress, scope=scope
                    ),
                )
            )

        response = campaign_response(
            request,
            [campaign_id],
            authorize=authorize,
            open_content=content,
            on_close=finish,
            # No filename: that would route the read through the download pool.
            content_type=FORMATS[fmt],
        )
        if response.status_code == 503 and not response.streaming:
            return _error(request, campaign_id, status=503)
        handed_off = response.status_code == 200 and response.streaming
        if handed_off:
            for name, value in download_headers(
                export_file_name(
                    fmt, datetime.now(UTC), testing=testing_files.is_testing(scope)
                ),
                content_type=FORMATS[fmt],
            ).items():
                response[name] = value
        return response
    except (PermissionError, ObjectDoesNotExist):
        return denial()
    except (*SAFE_FAILURES, StorageInvariantError):
        return _error(request, campaign_id, status=503)
    except PdfTooLarge:
        return pdf_refusal(principal, landing=set(request.POST) <= LANDING_FIELDS)
    except pdf_deadline.PdfTooLong:
        finish(False, Outcome.DENIED)
        return pdf_refusal(
            principal,
            landing=set(request.POST) <= LANDING_FIELDS,
            message=pdf_deadline.TOO_LONG,
        )
    except drawn_answers.AnswersChanged:
        return drawn_answers.refusal(export=True)
    except ValueError:
        return _error(request, campaign_id)
    finally:
        if finish is not None and not handed_off:
            finish(False)
