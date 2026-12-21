"""Memberships to renew under the real web login (#3361).

Member 3 is in Choir (Ministry 4) with an end date. The Family keeps it
(Continue stores nothing), so the page lists it To renew; a refresh with a
later end date moves it to Renewed, and a later answer, checked against the
renewed data, does not undo that: the end date to beat is the first
answer's. A Family that stops the Ministry has no row, and a membership
ParishSoft no longer sends stays To renew. In Testing mode the page reads
the rehearsal's answers alone, and once the rehearsal ends the live ones. A
Ministry leader is refused the page and its download. The downloads read on
the restricted web login, and the audit names the count and the snapshot,
never a name.
"""

import io
from dataclasses import replace
from uuid import uuid4

import pytest
from openpyxl import load_workbook

from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.models import FamilyCampaign
from parishkit.stewardship.source.models import SourceCurrent

from ..policy_factory import address
from .auth_builders import signed_in
from .campaign_builders import change
from .leader_builders import grant_role
from .response_builders import (
    activate_response_service,
    answers_for,
    configure,
    load_form,
    login,
    ministry_source,
    respond,
)
from .role_grants import web_login
from .source_builders import prepare, promote
from .test_export_views_postgresql import restricted_download_pool
from .test_information_followup_postgresql import search
from .test_report_workspace_postgresql import read as get

pytestmark = pytest.mark.django_db(transaction=True)

ROUTE = "/admin/reports/memberships-to-renew/"
EXPORT = ROUTE + "exports/"
CSV = {"status": "to_renew", "ministry": "", "format": "csv", "timezone": "UTC"}


def refresh(harness, end, *, lapsed=False, **member):
    """Promote the Ministry fixture with Member 3's Choir end date ``end``.

    ``lapsed`` drops that membership, as ParishSoft does once its end date
    has passed; ``member`` changes Member 3's ParishSoft record.
    """
    data = ministry_source()
    data.ministry_type_memberships[4]["membership"][0]["endDate"] = end
    if lapsed:
        data.ministry_type_memberships[4]["membership"] = []
    data.members[3].update(member)
    snapshot, claim = prepare(data)
    return promote(snapshot, claim, harness.campaign, harness.rings)


def keep(harness, *, leave=()):
    """The Family answers from a fresh sign-in: Member 3 keeps Choir unless
    ``leave``. Returns the stored response."""
    client, response = login(harness.code)
    assert response.status_code == 302
    harness = replace(harness, client=client, request=response.wsgi_request)
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        answers["ministries"]["members"]["3"] = {"join": [], "leave": list(leave)}
        return respond(harness, form, answers)


def answered(harness, *, leave=()):
    """The Family's live response: Member 3 keeps Choir unless ``leave``."""
    harness.snapshot = refresh(harness, "2099-12-31")
    configure(harness)
    harness = activate_response_service(harness)
    submission = keep(harness, leave=leave)
    return harness, FamilyCampaign.objects.get(pk=submission.family_id).family_duid


def staff_browser(harness, google):
    """A signed-in Staff member's browser."""
    grant_role(harness.service.store, "staff@example.org", "staff")
    google[0]["email"] = "staff@example.org"
    browser, login = signed_in()
    assert login.status_code == 302
    return browser


def rows_of(body):
    """The page's table body, as text."""
    return body.decode().split("<tbody>")[1].split("</tbody>")[0]


def test_a_kept_membership_is_to_renew_then_renewed(response_service, google):
    """Continue lists the membership To renew; a later end date renews it."""
    harness, duid = answered(response_service)
    browser = staff_browser(harness, google)
    response, body = get(browser, ROUTE)
    page = body.decode()
    assert response.status_code == 200 and response["Cache-Control"] == "no-store"
    assert "<h1>Memberships to renew</h1>" in page
    assert ">To renew (1)</option>" in page and ">Renewed (0)</option>" in page
    row = rows_of(body)
    assert f">{duid}<" in row and ">3<" in row and "Choir" in row
    assert "Chairperson" in row and "To renew</span>" in row
    # The Family's name opens its Timeline (#1570).
    assert '<th scope="row"><a href="/admin/reports/families/' in row
    # Staff enter a later end date in ParishSoft; a refresh brings it in.
    refresh(harness, "2100-12-31")
    _, body = get(browser, ROUTE)
    assert b">To renew (0)</option>" in body and b">Renewed (1)</option>" in body
    assert b"Nothing to renew" in body
    _, body = get(browser, ROUTE + "?status=renewed&ministry=4")
    assert "Renewed</span>" in rows_of(body)
    # Closed choices only: anything else is the page's 400.
    for bad in ("?status=lapsed", "?ministry=x", "?search=Smith", "?sort=roles"):
        assert get(browser, ROUTE + bad)[0].status_code == 400, bad
    events = AuditEvent.objects.filter(event_type="memberships_to_renew_viewed")
    contexts = [event.auditcontext.context for event in events]
    snapshot = str(SourceCurrent.objects.get().snapshot_id)
    assert contexts and all("count" in context for context in contexts)
    [chosen] = [context for context in contexts if "ministry_duid" in context]
    assert chosen["ministry_duid"] == 4 and chosen["snapshot_id"] == snapshot
    assert chosen["count"] == 1


def test_a_later_answer_keeps_the_renewal(response_service, google):
    """Answer, renew, answer again: still Renewed, one row, the Member named
    as the latest answer's snapshot has them. The two answers were checked
    against two snapshots, both read. A third answer that stops the
    Ministry leaves no row: the latest answer says what was kept."""
    harness, _duid = answered(response_service)
    browser = staff_browser(harness, google)
    refresh(harness, "2100-12-31", firstName="Renamed")
    keep(harness)
    _, body = get(browser, ROUTE + "?status=all")
    assert b">Renewed (1)</option>" in body and b">Every status (1)</option>" in body
    row = rows_of(body)
    assert "Example, Renamed" in row and "Renewed</span>" in row
    keep(harness, leave=[4])
    _, body = get(browser, ROUTE + "?status=all")
    assert b">Every status (0)</option>" in body


def test_a_stopped_membership_has_no_row(response_service, google):
    """A Ministry the Family stops is a Ministry request, not a renewal."""
    harness, _duid = answered(response_service, leave=[4])
    browser = staff_browser(harness, google)
    _, body = get(browser, ROUTE + "?status=all")
    assert b">Every status (0)</option>" in body
    assert b"No memberships yet." in body


def test_a_lapsed_membership_stays_to_renew(response_service, google):
    """ParishSoft stops sending a membership past its end date; its row
    stays To renew and its End date cell says so."""
    harness, _duid = answered(response_service)
    browser = staff_browser(harness, google)
    refresh(harness, "2099-12-31", lapsed=True)
    _, body = get(browser, ROUTE)
    assert b">To renew (1)</option>" in body
    assert "Not in ParishSoft" in rows_of(body)


def test_testing_reads_the_rehearsals_answers_alone(response_service, google):
    """While the rehearsal is open the page lists its answer under the
    Testing notice; once it ends, the live one. A rehearsal answer given
    before the parish moved every end date shows the membership Renewed; a
    live answer given after it does not, since its end date to beat is the
    moved one (review P2-1)."""
    harness = response_service
    harness.snapshot = refresh(harness, "2099-12-31")
    configure(harness)
    rehearsed = keep(harness)
    assert rehearsed.mode == "test" and rehearsed.rehearsal_epoch_id
    browser = staff_browser(harness, google)
    refresh(harness, "2100-02-28")
    _, body = get(browser, ROUTE)
    assert b"data-testing-answers" in body
    assert b">To renew (0)</option>" in body and b">Renewed (1)</option>" in body
    harness = activate_response_service(harness)
    live = keep(harness)
    assert live.mode == "live"
    browser, login = signed_in()
    assert login.status_code == 302
    _, body = get(browser, ROUTE)
    assert b"data-testing-answers" not in body
    assert b">To renew (1)</option>" in body and b">Renewed (0)</option>" in body


def test_a_ministry_leader_is_refused_the_page_and_download(response_service, google):
    """The rows span every Ministry: no Ministry leader may read them, on
    the page or in a file, and nothing is audited as read."""
    harness, _duid = answered(response_service)
    store = harness.service.store
    rule = address("leader@example.org", roles=("ministry_leader",))
    result = change(
        store,
        store.active(),
        uuid4(),
        [{"operation": "add", "section": "login_rules", **rule}],
    )
    assert result.state == "applied"
    google[0].update(email="leader@example.org", sub="leader-subject")
    browser, login = signed_in()
    assert login.status_code == 302
    assert get(browser, ROUTE)[0].status_code == 403
    response, body = search(browser, EXPORT, CSV)
    assert response.status_code == 403 and b"Family DUID" not in body
    assert not AuditEvent.objects.filter(
        event_type__startswith="memberships_to_renew"
    ).exists()


def test_downloads_carry_the_rows(response_service, google, settings):
    """CSV, XLSX and PDF hold the filtered rows, read on the web login."""
    settings.STEWARDSHIP_DOWNLOAD_POOL = None  # restricted_download_pool sets it
    harness, duid = answered(response_service)
    browser = staff_browser(harness, google)
    get(browser, ROUTE)
    with restricted_download_pool(settings):
        response, body = search(browser, EXPORT, CSV)
        assert response.status_code == 200
        assert (
            'filename="stewardship-memberships-to-renew-'
            in (response["Content-Disposition"])
        )
        lines = body.decode().splitlines()
        assert lines[0] == (
            "Family,Family DUID,Member,Member DUID,Ministry,Status,Role,"
            "End date in ParishSoft,Answered"
        )
        assert f",{duid},".encode() in body
        assert b",3,Choir,To renew,Chairperson,2099-12-31," in body
        form = {key: value for key, value in CSV.items() if key != "timezone"}
        response, body = search(browser, EXPORT, form | {"format": "xlsx"})
        book = load_workbook(io.BytesIO(body))
        assert book.sheetnames == ["Memberships to renew", "Report information"]
        response, body = search(browser, EXPORT, form | {"format": "pdf"})
        assert response["Content-Type"] == "application/pdf"
        assert body.startswith(b"%PDF-")
        assert search(browser, EXPORT, form | {"format": "png"})[0].status_code == 400
        assert search(browser, EXPORT, form | {"status": "x"})[0].status_code == 400
    exported = AuditEvent.objects.filter(event_type="memberships_to_renew_exported")
    assert exported.count() == 3
