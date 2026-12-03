"""The Ministries page's Leaders tabs as CSV and XLSX (#2523).

admin-portal specification, "Ministry leaders tabs": each leaders tab's
export row downloads every row of that tab, in its applied sort, under the
page's columns and words. The rows come from the tab's own functions
(``ministry_views.tab_rows`` and the definer behind ``read_leader_list``,
which audits the read itself), so the file cannot list anybody the tab does
not. The file is rendered in memory, as the System logs download is:
nothing is stored. There is no PDF, no Ministry DUID and no open requests
column (Administrator, 2026-12-02).
"""

import csv
import io
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from django.db import DatabaseError, transaction
from django.http import HttpResponse
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from parishkit.config import ConfigError
from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.work_locks import read_transaction
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.storage import StorageInvariantError
from parishkit.stewardship.web import dates
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.exports import (
    DEFAULT_EXPORT_FORMAT,
    csv_cell,
    download_headers,
    page_download,
)
from parishkit.stewardship.web.refusals import UserFacingUnavailable

from . import ministry_views
from .admin_editing import error_response
from .admin_editing import principal as admin_principal
from .authentication import runtime
from .limiting import LimiterUnavailable
from .ministry_leaders import LEADER_SORTING, MINISTRY_SORTING, read_leader_list
from .policy import Capability, allows
from .role_refusal import role_denied
from .sessions import authenticated_admin

FORMATS = {
    "csv": "text/csv",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
FIELDS = frozenset({"csrfmiddlewaretoken", "tab", "sort", "format", "browser_timezone"})
# Each tab's report title (also its sheet's name), file name and columns,
# which are the page's, in its order.
TITLES = {"leaders": "Ministry leaders", "by-ministry": "Leaders by Ministry"}
FILE_NAMES = {"leaders": "ministry-leaders", "by-ministry": "leaders-by-ministry"}
HEADINGS = {
    "leaders": (
        "Member",
        "Member DUID",
        "Email",
        "User",
        "Last successful sign-in",
        "Ministries led",
    ),
    "by-ministry": ("Ministry", "Leaders"),
}
SORTINGS = {"leaders": LEADER_SORTING, "by-ministry": MINISTRY_SORTING}
PRIVACY = "Sensitive parish information. Share only with authorized recipients."


def _leader_cells(row, zone):
    """A Leaders row's cells, in the page's words; each Ministry on a line."""
    if row["last_login"]:
        last_login = row["last_login"].astimezone(zone)
    else:
        last_login = "Never" if row["user"] else ""
    return (
        str(row["name"]),
        "" if row["member_duid"] is None else str(row["member_duid"]),
        "No usable email in ParishSoft" if row["no_email"] else row["email"],
        str(row["role_label"]),
        last_login,
        "\n".join(row["ministry_names"]) or "None in ParishSoft",
    )


def _ministry_cells(row, zone):
    """A Leaders by Ministry row's cells: a line per leader, then its note."""
    lines = [f"{leader['name']}: {leader['status']}" for leader in row["leaders"]]
    return (row["name"], "\n".join([*lines, str(row["note"] or "")]).strip())


def table(tab, rows, zone):
    """The file's cells of one tab's rows, its times in ``zone``."""
    cells = _leader_cells if tab == "leaders" else _ministry_cells
    return [cells(row, zone) for row in rows]


def export_body(tab, rows, fmt, zone, *, parish, campaign, as_of):
    """One tab's rows as the chosen file's bytes.

    ``parish`` and ``campaign`` are names and ``as_of`` the download time,
    for the XLSX's "Report information" sheet, as the Limitations download
    words it; the CSV holds only the table (#966). Every text is literal in
    both formats, never a formula (``csv_cell``, ``xlsx_cell``).
    """
    headings, lines = HEADINGS[tab], table(tab, rows, zone)
    if fmt == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\r\n")
        writer.writerow(headings)
        writer.writerows([csv_cell(value) for value in line] for line in lines)
        return buffer.getvalue().encode("utf-8")
    # Imported here, like the other export writers, to keep web startup light.
    from parishkit.stewardship.reports.xlsx_design import table_workbook

    counted = "Leaders" if tab == "leaders" else "Ministries"
    return table_workbook(
        headings,
        lines,
        sheet_title=TITLES[tab],
        freeze_first_column=True,
        wrap_lines=True,
        information=(
            ("Report", TITLES[tab]),
            ("Parish", parish),
            ("Campaign", campaign),
            ("Downloaded at", as_of.astimezone(zone)),
            ("Display time zone", zone.key),
            (f"{counted} in this file", f"{len(lines):,}"),
            ("Privacy", PRIVACY),
        ),
        created=as_of,
    )


def _choices(parameters):
    """The posted tab, sort, format and display zone, each a closed choice.

    The zone is the browser's, posted unasked, else the parish's (#1679).
    """
    chosen = filters(parameters, allowed=FIELDS)
    tab, fmt = chosen.get("tab"), chosen.get("format", DEFAULT_EXPORT_FORMAT)
    if tab not in SORTINGS or fmt not in FORMATS:
        raise ValueError("Invalid leaders export choice.")
    sort = SORTINGS[tab].parse(chosen)
    zone = dates.download_zone(None, chosen.get("browser_timezone"))
    return tab, sort, fmt, ZoneInfo(zone)


def _nothing():
    """The refusal of a post with nothing to download, from an earlier page."""
    return UserFacingUnavailable(
        _("There is nothing to download now."),
        fix=_("Open this tab again to see why."),
        link=reverse("admin:ministries"),
        link_label=_("Return to Ministries"),
    )


def _audit(actor, outcome, count):
    """Record the download by its row count only: never an address or a name."""
    with transaction.atomic():
        record_action(
            Action.MINISTRY_LEADERS_EXPORTED,
            actor_kind=ActorKind.PORTAL_USER,
            actor_id=actor.identity,
            context={"outcome": outcome, "count": count},
        )


def _audit_failure(actor, count):
    """Record a download that failed once its rows were read, as the Ministry
    requests export does; a record that cannot be written is only logged, so
    the failure itself is what is answered."""
    try:
        _audit(actor, Outcome.FAILED, count)
    except (DatabaseError, StorageInvariantError) as error:
        emit_failure(error, event=Event.REPORT_AUDIT_FAILED)


@page_download("ministry_leaders")
@require_POST
def export(request):
    """Download one leaders tab as CSV or XLSX.

    Admitted as the tab is (the page's configuration access, and user
    management), recording activity as any post does. The leaders are read
    once, outside the snapshot, since the definer writes its own audit
    event. Access is checked again once the file is made, and the download
    recorded with its row count only, as failed when making the file or that
    check fails.
    """
    try:
        service = runtime()
        actor = admin_principal(request, service)
        if not allows(actor, Capability.MANAGE_USERS):
            raise role_denied(Capability.MANAGE_USERS)
        if request.GET:
            raise ValueError("The export takes its form only.")
        tab, sort, fmt, zone = _choices(request.POST)
        with read_transaction():
            configuration, _current, catalog, campaign = ministry_views._state(service)
            people = ministry_views.page_people(service)
            parish = configuration.active_configuration.parish
        rows = []
        if ministry_views.asks_about_ministries(campaign):
            listed = read_leader_list(request.session.session_key)
            rows = ministry_views.tab_rows(tab, listed, catalog, people)
        if not rows:
            raise _nothing()
        # One instant names the file and dates its Report information,
        # truncated so its cell cannot round into the next second (#2453).
        now = dates.download_instant(datetime.now(UTC))
        name = f"stewardship-{FILE_NAMES[tab]}-{now.strftime('%Y%m%d-%H%M%SZ')}.{fmt}"
        try:
            body = export_body(
                tab,
                SORTINGS[tab].sort_rows(rows, sort),
                fmt,
                zone,
                parish=parish.name,
                campaign=campaign["name"],
                as_of=now,
            )
            fresh = authenticated_admin(request, store=service.store, read_only=True)
            if fresh is None or fresh.identity != actor.identity:
                raise PermissionError("The leaders reader changed.")
            if not all(
                allows(fresh, needed)
                for needed in (Capability.CONFIGURE, Capability.MANAGE_USERS)
            ):
                raise PermissionError("Ministry leaders access was revoked.")
            _audit(fresh, Outcome.SUCCEEDED, len(rows))
        except Exception:
            _audit_failure(actor, len(rows))
            raise
        return HttpResponse(
            body, headers=download_headers(name, content_type=FORMATS[fmt])
        )
    except (
        ConfigError,
        DatabaseError,
        LimiterUnavailable,
        PermissionError,
        ValueError,
        LookupError,
        UserFacingUnavailable,
    ) as error:
        return error_response(error)
