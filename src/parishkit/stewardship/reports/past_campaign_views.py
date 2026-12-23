"""Past campaigns (#1018, slice 4): the Administrator's archive import page.

The page lists the imported past campaigns and adds one archive workbook at
a time through Review and Apply in the shared review dialog (UX conventions,
"Review dialog", #750), with the import service the command line uses
(``archive.imports``; campaign-history spec, "Past campaigns page"):

- ``page`` (GET) draws the table of imported years and the Add an archive
  file form, whose region the dialog redraws once Apply has answered. It
  takes no query but the table's sort.
- ``review`` (POST, ``review/``) takes one upload of at most 20 MB. It is
  the second route allowed a body over the ingress default (21 MB,
  ``runtime_ingress``), so it refuses everything it can before anything
  reads the body: the CSRF token comes from the X-CSRFToken header only
  (``csrf_header_only``), the role is checked, a missing or oversize
  ``Content-Length`` is refused, and the deployment-wide Review lock is
  taken, so the web container's ``/tmp`` spool holds at most one file. The
  spooled file is closed (and deleted) inside the lock, before the isolated
  check runs. A stored preview answers with the dialog's Review card (its
  preview id, an import's own, never a Family's, is what Apply posts); a
  refused file with its located problems (never a value) as the dialog's
  refusal.
- ``apply`` (POST, ``imports/``, the dialog's Apply with ``action=confirm``)
  makes the preview active, with the replace acknowledgement when the year
  already has an import, then redirects to the page; a refusal is the
  dialog's.
- ``remove`` (POST, ``removal/``) is the table's Remove row action, which
  the shared confirmation dialog posts as ``<year>:<version>``; it leaves a
  tombstone and redirects back.
- ``archive`` (POST, ``archive/``) is This campaign's archive's Download
  campaign archive (#1018 part (a)): it queues the current campaign's
  archive workbook (``archive_exports.create_archive_export``) and answers
  with a redirect to the export's status address, which the page follows
  in place to download the file (#1778).

Every route needs an Administrator (``CONFIGURE`` and ``FINANCIAL_DETAIL``);
the service checks again. Every answer is ``no-store``. Note texts appear
only here, escaped; audit events come from the service.
"""

import re
from dataclasses import replace
from datetime import timedelta
from urllib.parse import urlencode
from uuid import UUID, uuid4

from django.core import signing
from django.db import DatabaseError
from django.http import HttpResponseRedirect
from django.http.multipartparser import MultiPartParserError
from django.shortcuts import render
from django.urls import reverse
from django.utils.html import format_html
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.admin_editing import error_response, principal
from parishkit.stewardship.accounts.authentication import runtime
from parishkit.stewardship.accounts.policy import Capability
from parishkit.stewardship.accounts.role_refusal import require
from parishkit.stewardship.accounts.sessions import csrf_header_only
from parishkit.stewardship.archive import imports
from parishkit.stewardship.archive.workbook import note_flagged
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.dates import format_date
from parishkit.stewardship.web.presentation import number
from parishkit.stewardship.web.refusals import (
    UserFacingStale,
    nothing_changed,
    unexpected_fields,
    with_default_code,
)
from parishkit.stewardship.web.tables import Sorting, whole_table

from .archive_exports import archive_offer, create_archive_export
from .archive_models import MAX_ARCHIVE_BYTES
from .comparison import money_text

# The Review route's body limit: one 20 MiB file plus form overhead. Caddy
# admits a larger body on this route only, up to one MiB more
# (runtime_ingress, #2435), so this view is the one that refuses and explains.
MAX_REVIEW_REQUEST = 21 * 1024 * 1024
REVIEW_FIELDS = {"keep_family_rows", "csrfmiddlewaretoken"}
APPLY_FIELDS = {"action", "preview", "replace", "csrfmiddlewaretoken"}
# A Remove row action's value: the year and the version it was shown at.
REMOVE_VALUE = re.compile(r"([0-9]{4}):([0-9]{1,9})")
# The longest provenance shown in the table's toggletip.
TIP_LIMIT = 500
ERRORS = (
    ConfigError,
    DatabaseError,
    LookupError,
    PermissionError,
    StaleRecordError,
    ValueError,
    signing.BadSignature,
)

# A file over the limit is the file field's error, shown on the form (UX
# conventions, "Review dialog", Uploads), not a refusal in the dialog.
TOO_LARGE = "This file is larger than 20 MB. Choose a file no larger than 20 MB."
# Problems the page words itself, in the import service's problem shape.
BUSY = {
    "code": "busy",
    "sheet": None,
    "cell": None,
    "rule": "another archive is being checked; try again in a minute",
}
EXPIRED = {
    "code": "stale",
    "sheet": None,
    "cell": None,
    "rule": "this review expired or was already applied; choose Review again",
}

# The table of imported years sorts on the server over every active import
# (a short table shown whole); newest year first by default. When and by
# whom a year was imported is a line of its Campaign cell, not a column, so
# it has no sort (#3423).
SORTING = Sorting.by_column(
    {
        "year": lambda row: row["archive"].campaign_year,
        "campaign": lambda row: row["archive"].campaign_name.casefold(),
        "final": lambda row: row["archive"].is_final,
        "start": lambda row: row["archive"].start_date,
        "days": lambda row: row["archive"].days,
        "families": lambda row: row["archive"].families_responded,
        "pledged": lambda row: row["archive"].annual_pledged,
        "active": lambda row: row["archive"].active_families,
        "kept": lambda row: row["archive"].family_rows_kept,
    },
    default="-year",
    descending_first={"year", "days", "families", "pledged", "active"},
)


def _no_store(response):
    """The page holds giving totals; browsers keep no copy."""
    response["Cache-Control"] = "no-store"
    return response


def _administrator(request):
    """The signed-in Administrator: ``CONFIGURE`` and ``FINANCIAL_DETAIL``."""
    actor = principal(request, runtime())
    return require(actor, Capability.FINANCIAL_DETAIL)


def _emails(ids):
    """Who imported, by portal user id (as text), for the "by whom" (#2259).

    Each an ``actor_names.Actor``: the user's Name, else the address. One
    query for the page.
    """
    from parishkit.stewardship.accounts.actor_names import actor_names

    return actor_names(ids)


def _compact(value):
    """A calendar date in the parish format's compact variant."""
    return format_date(value, compact=True)


def _split_email(email):
    """An email as (local part, "@domain"), or None for no email."""
    if not email:
        return None
    local, at, domain = email.rpartition("@")
    return (local, at + domain) if at else ("", email)


def _by(actor):
    """An importer for the table: the ``Actor`` of a current user, else the
    address as ``_split_email`` splits it, or None for no account.

    A current user with no Name is labelled by their address, which the
    narrow Campaign cell may break only before its "@" (#3423), as it
    breaks a former user's: the label is then the escaped address with a
    line-break opportunity there, which ``actor_link`` draws as it is.
    """
    if actor is None:
        return None
    if not actor.user_id:
        return _split_email(actor.email)
    if actor.email and str(actor.label) == actor.email:
        label = format_html("{}<wbr>{}", *_split_email(actor.email))
        return replace(actor, label=label)
    return actor


def _row(archive, emails):
    """One table row: the import and its display texts."""
    provenance = archive.active_families_provenance
    if len(provenance) > TIP_LIMIT:
        provenance = provenance[: TIP_LIMIT - 1] + "…"
    return {
        "archive": archive,
        "day_1": _compact(archive.start_date),
        "days": number(archive.days),
        "families": number(archive.families_responded),
        "pledged": money_text(archive.annual_pledged),
        "active": number(archive.active_families),
        "provenance": provenance,
        # A current user by name (``actor_link``); an address that is no
        # user split before the "@", where the narrow column may break it.
        "imported_by": _by(emails.get(str(archive.imported_by_id))),
        "label": str(archive.campaign_year),
        "remove_value": f"{archive.campaign_year}:{archive.version}",
    }


def note_rows(archive):
    """The Review card's notes in full: (label, text, flagged) triples.

    These become the report's data notes. A note longer than 500
    characters, or holding a dollar amount or five digits in a row, is
    flagged for a look before Apply, as the helper flags it
    (``workbook.flagged_notes``); kept ``count.*`` values are not notes the
    file's author wrote, so they are listed without a flag.
    """
    rows = [
        (
            _("Campaign Families counted from"),
            archive.active_families_provenance,
            note_flagged(archive.active_families_provenance),
        ),
        (_("Source system"), archive.source_system, False),
        (
            _("Repeat submissions"),
            archive.dedup_rule,
            note_flagged(archive.dedup_rule),
        ),
    ]
    for key, value in sorted(archive.notes.items()):
        text = str(value)
        rows.append((key, text, key.startswith("note.") and note_flagged(text)))
    return rows


def _card(actor, preview):
    """The Review card of this Administrator's pending preview, or None.

    What Apply will do is worked out again from the imports now (another
    Administrator may have imported or removed the year since the Review):
    ``already`` (the same file is active), ``replace`` (the year has another
    import) or ``add``. An expired, applied or someone else's preview gives
    None.
    """
    from .archive_models import CampaignArchive

    pending = CampaignArchive.objects.filter(
        pk=preview, state="pending", actor_id=actor.identity
    ).first()
    if pending is None:
        return None
    expires = pending.created_at + timedelta(seconds=imports.PREVIEW_SECONDS)
    if expires <= imports._now():
        return None
    active = CampaignArchive.objects.filter(state="active")
    already = active.filter(checksum=pending.checksum).first()
    current = already or active.filter(campaign_year=pending.campaign_year).first()
    action = "already" if already else "replace" if current else "add"
    emails = _emails([current.imported_by_id] if current else [])
    return {
        "archive": pending,
        "action": action,
        "current": current,
        "current_by": emails.get(str(current.imported_by_id), "") if current else "",
        "replace_blocked": bool(
            action == "replace" and current.is_final and not pending.is_final
        ),
        "day_1": format_date(pending.start_date),
        "last_day": format_date(pending.last_submission_date),
        "families": number(pending.families_responded),
        "pledged": money_text(pending.annual_pledged),
        "active": number(pending.active_families),
        "notes": note_rows(pending),
        "family_rows": number(
            pending.family_rows.count() if pending.family_rows_kept else 0
        ),
        "expires_at": expires,
    }


def _year_problem():
    """The year refusal every import would get now, or None.

    Without a single four-digit stewardship year for the current campaign
    every Review is refused, so the page shows Review unavailable with the
    reason and a link to Campaign settings rather than letting it refuse.
    """
    try:
        imports.stewardship_year()
    except imports.ArchiveRefusal as refusal:
        return refusal.problems[0]
    return None


def _archive_offer():
    """This campaign's archive section: what Download would make now."""
    from parishkit.stewardship.web.admin_routes import _current_campaign_id

    from .archive_exports import campaign_now

    return archive_offer(_current_campaign_id(), now=campaign_now())


def _page_url(selected=None):
    """This page's address, keeping the given query values."""
    query = urlencode(selected or {})
    return reverse("admin:past_campaigns") + (f"?{query}" if query else "")


def _render(request, actor, selected, *, status=200, file_error=""):
    """Draw the page: the table, the upload form and This campaign's archive.

    ``selected`` holds the validated query (the table's sort only).
    ``file_error`` is the upload's refusal for the file itself (too large),
    drawn on the file field with the page's error summary, so the review
    dialog marks the field and stays shut.
    """
    # Removed imports are not listed on the page (#2199).
    active = [row for row in imports.archives() if row.state == "active"]
    emails = _emails([row.imported_by_id for row in active])
    table = whole_table(
        [_row(archive, emails) for archive in active],
        sorting=SORTING,
        sort=SORTING.parse(selected),
    )
    response = render(
        request,
        "stewardship/past-campaigns.html",
        {
            "table": table,
            "refresh_url": _page_url(selected),
            "year_problem": _year_problem(),
            "max_bytes": MAX_ARCHIVE_BYTES,
            "archive": _archive_offer(),
            "request_key": uuid4(),
            "file_error": file_error,
            "errors": (
                [{"field_id": "archive-file", "message": file_error}]
                if file_error
                else []
            ),
        },
        status=status,
    )
    if status != 200:
        response.stewardship_safe_error = True
        # The refusal log's code for this page's own refusal (#1444).
        with_default_code(response)
    return _no_store(response)


def _answer(request, *, card=None, status=200, problems=(), more=0, applying=False):
    """The review dialog's answer: a Review card, or a refusal's problems.

    ``card`` is the pending preview's Review card (``_card``), which the
    dialog shows with Apply when there is something to apply. Otherwise
    ``problems`` (the import service's problem shape) are listed by place
    ("families!J17"), never by the value found there, as the dialog's
    refusal (``data-review-refusal``); ``more`` counts those cut off, and
    ``applying`` says they refused an Apply rather than the file's Review.
    """
    problems = [dict(problem, place=imports.place(problem)) for problem in problems]
    response = render(
        request,
        "stewardship/past-campaigns-review.html",
        {
            "card": card,
            "problems": problems,
            "more_problems": more,
            "applying": applying,
        },
        status=status,
    )
    if status != 200:
        response.stewardship_safe_error = True
        # The refusal log's code for this answer's refusal (#1444).
        with_default_code(response)
    return _no_store(response)


@require_http_methods(["GET", "HEAD"])
def page(request):
    """The imported years, the upload form and This campaign's archive."""
    try:
        actor = _administrator(request)
        selected = filters(request.GET, allowed={"sort"})
        return _render(request, actor, selected)
    except ERRORS as error:
        return error_response(error)


def _close_uploads(request):
    """Close every uploaded file, which deletes a spooled one from ``/tmp``."""
    for values in request.FILES.lists():
        for upload in values[1]:
            upload.close()


def _read_upload(request):
    """The one workbook's bytes, Keep Family rows and the file's name.

    Exactly one ``file`` and at most the Keep Family rows box (and the
    form's token) are accepted. The spool is closed before returning, so
    the lock that bounds it covers the whole time it exists.
    """
    try:
        try:
            files = request.FILES.lists()
        except MultiPartParserError:
            # A malformed multipart body: Django leaves POST and FILES empty.
            # No sources: a malformed body, which Django leaves unread.
            raise unexpected_fields() from None
        fields = request.POST.lists()
        if (
            set(request.POST) - REVIEW_FIELDS
            or set(request.FILES) != {"file"}
            or any(len(values) != 1 for _, values in fields)
            or any(len(values) != 1 for _, values in files)
        ):
            raise unexpected_fields(
                request.POST, request.FILES, allowed=REVIEW_FIELDS | {"file"}
            )
        upload = request.FILES["file"]
        keep = request.POST.get("keep_family_rows") == "yes"
        if upload.size > MAX_ARCHIVE_BYTES:
            return None, keep, upload.name
        return upload.read(MAX_ARCHIVE_BYTES + 1), keep, upload.name
    finally:
        _close_uploads(request)


@csrf_header_only
@require_http_methods(["POST"])
def review(request):
    """Check one uploaded workbook and keep it as a pending preview.

    Everything that can refuse without the body does so first: the token in
    the X-CSRFToken header (middleware), the role, the ``Content-Length``
    and the deployment-wide lock. Only then is ``request.FILES`` read. The
    answer is the review dialog's: the stored preview's Review card, or the
    refusal's problems with the refusal's status; a file over the limit is
    instead the page again (400) with the file field marked.
    """
    try:
        actor = _administrator(request)
        filters(request.GET, allowed=set())
        length = request.META.get("CONTENT_LENGTH") or ""
        if not length.isdecimal():
            raise ValueError("A Review needs its Content-Length.")
        if int(length) > MAX_REVIEW_REQUEST:
            return _render(request, actor, {}, status=400, file_error=TOO_LARGE)
        try:
            with imports.ReviewLock():
                data, keep, name = _read_upload(request)
                if data is None or len(data) > MAX_ARCHIVE_BYTES:
                    return _render(request, actor, {}, status=400, file_error=TOO_LARGE)
                outcome = imports.review(
                    runtime().store,
                    actor.identity,
                    data,
                    keep_family_rows=keep,
                    file_name=name,
                )
        except imports.ReviewBusy:
            # Refused at the lock, before the file was read.
            return nothing_changed(_answer(request, status=503, problems=[BUSY]))
        except imports.ArchiveRefusal as refusal:
            return _answer(
                request, status=400, problems=refusal.problems, more=refusal.more
            )
        card = _card(actor, outcome.archive.pk)
        if card is None:
            return _answer(request, status=409, problems=[EXPIRED])
        return _answer(request, card=card)
    except ERRORS as error:
        return error_response(error)


@require_http_methods(["POST"])
def apply(request):
    """Apply one pending preview: add, replace (acknowledged) or already.

    The review dialog's Apply posts the card's preview id, the replacement
    box and ``action=confirm``. Applied, it redirects to the page, which the
    dialog then redraws in place; a refusal is the dialog's to show.
    """
    try:
        actor = _administrator(request)
        filters(request.GET, allowed=set())
        if (
            request.FILES
            or set(request.POST) - APPLY_FIELDS
            or any(len(values) != 1 for _, values in request.POST.lists())
        ):
            raise unexpected_fields(request.POST, request.FILES, allowed=APPLY_FIELDS)
        if request.POST.get("action") != "confirm":
            # No sources: the fields were allowed; a value is missing or wrong.
            raise unexpected_fields()
        preview = UUID(request.POST.get("preview") or "")
        try:
            imports.apply(
                runtime().store,
                actor.identity,
                preview,
                replace_acknowledged=request.POST.get("replace") == "yes",
            )
        except imports.ArchiveRefusal as refusal:
            return _answer(
                request, status=400, problems=refusal.problems, applying=True
            )
        except StaleRecordError:
            return _answer(request, status=409, problems=[EXPIRED], applying=True)
        return _no_store(HttpResponseRedirect(_page_url()))
    except ERRORS as error:
        return error_response(error)


@require_http_methods(["POST"])
def remove(request):
    """Remove one year's import, leaving its tombstone; then redirect back.

    The confirmation dialog posts ``archive=<year>:<version>``; a year no
    longer imported, or changed since the page was drawn, is refused with
    nothing changed, and the dialog shows why.
    """
    try:
        actor = _administrator(request)
        filters(request.GET, allowed=set())
        allowed = {"archive", "csrfmiddlewaretoken"}
        values = request.POST.getlist("archive")
        if request.FILES or set(request.POST) - allowed or len(values) != 1:
            raise unexpected_fields(request.POST, request.FILES, allowed=allowed)
        match = REMOVE_VALUE.fullmatch(values[0])
        if match is None:
            # No sources: the fields were allowed; a value is malformed.
            raise unexpected_fields()
        try:
            imports.remove(
                runtime().store,
                actor.identity,
                int(match.group(1)),
                expected_version=int(match.group(2)),
            )
        except (LookupError, StaleRecordError):
            raise UserFacingStale(
                _("That year's import changed since the page was shown."),
                fix=_("Reload the page to see the imports now."),
            ) from None
        return _no_store(HttpResponseRedirect(_page_url()))
    except ERRORS as error:
        return error_response(error)


@require_http_methods(["POST"])
def archive(request):
    """Queue the current campaign's archive workbook; redirect to its status.

    The form posts only its one-time ``request_key``. The file holds each
    Family's giving. A download unavailable now (or a reused form) redraws
    the page, whose section says why, with 409.
    """
    from parishkit.stewardship.web.admin_routes import _current_campaign_id

    from .export_services import ExportRequestBound
    from .export_ui import _redirect
    from .facts import FactUnavailable
    from .privileged_exports import privileged_export
    from .read_admission import admit_report_read

    try:
        actor = _administrator(request)
        if (
            request.GET
            or set(request.POST) - {"csrfmiddlewaretoken"} != {"request_key"}
            or len(request.POST.getlist("request_key")) != 1
        ):
            raise unexpected_fields(
                request.GET,
                request.POST,
                allowed={"request_key", "csrfmiddlewaretoken"},
            )
        request_key = UUID(request.POST["request_key"])
        campaign_id = _current_campaign_id()
        if campaign_id is None:
            return _render(request, actor, {}, status=409)
        admit_report_read(campaign_id)
        try:
            # A privileged action (#547): an automation session's post needs
            # --yes and records its fresh-gate event and notice here, rolled
            # back with a refused export (#2780).
            with privileged_export(request, campaign_id):
                result = create_archive_export(
                    runtime().store,
                    actor.identity,
                    campaign_id=campaign_id,
                    request_key=request_key,
                )
        except (ExportRequestBound, FactUnavailable):
            return _render(request, actor, {}, status=409)
        return _redirect(result.pk)
    except ERRORS as error:
        return error_response(error)
