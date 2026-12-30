"""Exports while Testing answers count, and their deletion at go-live (#3151).

In Testing mode every page's export holds the current rehearsal's answers,
for the people the Production one is for, and says Testing in its name and
in the file: the four review lists read on request, Financial stewardship,
Additional information, the Timeline and the Response dashboard queued and
rendered by the real worker. An ended rehearsal's answers and (forged) live
ones are there too and reach no file. A stored one names its rehearsal, is
refused once that rehearsal no longer counts, and go-live deletes its
request, its capture, every record hanging off it and its file. Start go-live
cancels the ones still being made, whatever state they are in. Pages are
posted over HTTP as the restricted web login and files served through the
restricted download login. Production exports' own tests pass unedited.
"""

# ruff: noqa: F811 -- imported fixtures are injected by pytest name.
import io
import json
import re
from codecs import BOM_UTF8
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, timedelta
from functools import partial
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from parishkit.stewardship.accounts import go_live_commands, go_live_views
from parishkit.stewardship.accounts.models import PortalUser
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.admin_automation import StewardshipAdapter
from parishkit.stewardship.audit.models import AuditContext
from parishkit.stewardship.campaigns import cleanup_tasks
from parishkit.stewardship.campaigns.cleanup_batches import apply_checkpoint
from parishkit.stewardship.campaigns.cleanup_catalog import (
    EXPORT_CAPTURES,
    any_testing_record_left,
    iter_inventory,
)
from parishkit.stewardship.campaigns.cleanup_tasks import TASK_TYPE as CLEANUP
from parishkit.stewardship.campaigns.cleanup_tasks import cleanup_handler
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.production_models import (
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.read_guards import (
    READ_NAMESPACE,
    campaign_lock_key,
)
from parishkit.stewardship.campaigns.rehearsals import (
    invalidate_rehearsal,
    release_rehearsal_gate,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import claim_hint, execute_hint
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.storage import change_run, enqueue
from parishkit.stewardship.reports import export_tasks
from parishkit.stewardship.reports.directories import NoRehearsal
from parishkit.stewardship.reports.export_models import (
    ExportAttempt,
    ExportCancellation,
    ExportDiscard,
    ExportDownloadGrant,
    ExportDownloadUse,
    ExportPublication,
    ExportRequest,
    InformationExportSnapshot,
    ParticipationExportSnapshot,
)
from parishkit.stewardship.reports.export_services import cancel_export
from parishkit.stewardship.reports.export_tasks import export_handler
from parishkit.stewardship.reports.financial import FinancialQuery
from parishkit.stewardship.reports.financial_exports import create_financial_export
from parishkit.stewardship.reports.information import InformationQuery
from parishkit.stewardship.reports.information_exports import (
    create_information_export,
)
from parishkit.stewardship.reports.response_dashboard import counted_now
from parishkit.stewardship.reports.response_metrics import ResponseScope
from parishkit.stewardship.reports.testing_files import (
    DETAIL,
    NOTE,
    RehearsalEnded,
    unfinished_exports,
)
from parishkit.stewardship.responses.models import AdditionalInformationItem
from parishkit.stewardship.source.snapshot_models import SourceCurrent
from parishkit.stewardship.web.dates import format_instant, parish_zone
from parishkit.stewardship.workflows.models import MinistryRequest

from ..family_pages_cases import asked, tick
from ..policy_factory import address
from .auth_builders import signed_in, unguarded
from .campaign_builders import change
from .cleanup_builders import queued, run
from .credential_builders import rehearse
from .response_builders import answers_for, load_form, login, respond
from .role_grants import web_login
from .snapshots import db_snapshots  # noqa: F401
from .task_logins import task_login
from .test_bootstrap_postgresql import bootstrapped  # noqa: F401
from .test_configuration_service_postgresql import config_role  # noqa: F401
from .test_export_views_postgresql import post, restricted_download_pool
from .test_family_questions_postgresql import install
from .test_go_live_cleanup_postgresql import ready_cleanup  # noqa: F401
from .test_information_followup_postgresql import search
from .test_policy_postgresql import user
from .test_report_workspace_postgresql import read as get
from .test_setup_staging_postgresql import setup_service  # noqa: F401
from .test_testing_census_postgresql import DRAWN, in_place
from .test_testing_pledges_postgresql import (
    browser_for,
    decide,
    rehearsals,  # noqa: F401 (the fixture)
)
from .test_testing_review_cleanup_postgresql import clone, live_submission

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
WRITTEN, EARLIER, LIVE = "Rehearsal words", "Earlier words", "Live words"
MARK = f'{DETAIL},"{NOTE}"\r\n'.encode()
ZONE = {"browser_timezone": "UTC"}
# What each on-request download is posted with, and what its file holds.
ON_REQUEST = {
    "census_changes_export": ("stewardship-census-changes", b"Rehearsed"),
    "ministry_followup_export": ("stewardship-ministry-requests", b"Leave"),
    "pledges_to_enter_export": ("stewardship-pledges", b"$2,222.00"),
    "limitations_export": ("stewardship-limitations", b"Cannot attend Mass"),
    # The rehearsal's answer leaves its one Ministry, so the file holds no
    # row: its name and first row say Testing, and no live answer reaches it.
    "memberships_to_renew_export": (
        "stewardship-memberships-to-renew",
        b"End date in ParishSoft",
    ),
    "question_answers_export": (
        "stewardship-answers-to-your-questions",
        b"I want a visit,Ticked,",
    ),
}
# The downloads whose form has no Stage.
NO_STAGE = {
    "pledges_to_enter_export",
    "memberships_to_renew_export",
    "question_answers_export",
}


def whole_answer(harness):
    """The corpus Family's answer in the rehearsal with something for every
    list: a changed first name, a pledge, words, limits, a question's answer and a
    Ministry leave."""
    client, response = login(harness.code)
    harness = replace(harness, client=client, request=response.wsgi_request)
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        offered = [o["id"] for o in form["financial"]["options"] if not o["free_text"]]
        answers["members"]["3"]["first_name"] = "Rehearsed"
        answers["financial"] = {
            "annual_pledge": "2,222.00",
            "frequency": "monthly",
            "shares": {offered[0]: ""},
        }
        answers["additional_information"] = WRITTEN
        answers["cannot_attend"] = True
        answers["questions"] = {"1": True}
        answers["ministries"]["members"]["3"] = {"join": [], "leave": [4]}
        return respond(harness, form, answers)


@pytest.fixture
def found(rehearsals):  # noqa: F811
    """The active rehearsal's answer (a pledge, words, limits, a Ministry
    leave, a census change), the earlier rehearsal's, and a forged live one
    of another Family beside them."""
    value = rehearsals
    install(value.harness, asked(tick(1)))
    value.sent = whole_answer(value.harness)
    other = (
        FamilyCampaign.objects.filter(campaign=value.harness.campaign)
        .exclude(pk=value.sent.family_id)
        .order_by("family_duid")
        .first()
    )
    with unguarded():
        value.live = live_submission(value.sent, other)
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE stewardship_submission SET annual_pledge=3333, "
                "answers=answers||%s::jsonb WHERE id=%s",
                [json.dumps({"additional_information": LIVE}), value.live.pk],
            )
        # The stored request a live response makes.
        AdditionalInformationItem.objects.create(
            submission=value.live, text=LIVE, disposition="current_actionable"
        )
    return value


def stored_posts(found):
    """Each queued export as (kind, route, the form its page posts)."""
    stored = InformationQuery(disposition="all").form_values()
    information = {
        key: value
        for key, value in stored.items()
        if key not in ("start", "end", "zone")
    }
    timeline = reverse("admin:timeline_export", args=[found.sent.family_id])
    return (
        ("additional_information", reverse("admin:information_export"), information),
        (
            "financial",
            reverse("admin:financial_export"),
            FinancialQuery(scope="historical").form_values(),
        ),
        ("family_timeline", timeline, {}),
        (
            "participation",
            reverse("admin:report_export_create"),
            {"rehearsal": str(found.scope.rehearsal_epoch_id), "scope": "historical"},
        ),
    )


def queue(browser, route, form, fmt="csv"):
    """Post one page's export form; the request it made."""
    key = str(uuid4())
    response = post(browser, route, form | ZONE | {"format": fmt, "request_key": key})
    assert response.status_code == 302, (route, response.status_code, response.content)
    return ExportRequest.objects.get(request_key=key)


def render(found, root, request):
    """The real worker's render of one queued export."""
    harness = found.harness
    work(harness.service.store, root, request, general=harness.rings.general)


def work(store, root, request, general=None):
    """Run one export's task as the real worker, with these owners."""
    handler = export_handler(store=store, root=root, general=general)
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert execute_hint(
            request.task_id,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={"report_export": handler},
        )


def download(browser, settings, request):
    """The published file, served as its page serves it: (response, body)."""
    with restricted_download_pool(settings):
        return search(
            browser, reverse("admin:report_export_download", args=[request.pk]), {}
        )


@pytest.fixture
def root(tmp_path, settings):
    """The deployment's private reports storage."""
    from parishkit.stewardship.campaigns.read_guards import DownloadPool, ReadLimits

    path = tmp_path / "reports"
    path.mkdir(mode=0o700)
    settings.STEWARDSHIP_REPORTS_ROOT = path
    settings.STEWARDSHIP_DOWNLOAD_POOL = DownloadPool(ReadLimits(process_pool_size=1))
    return path


def files(root):
    """Every file in the reports storage."""
    return [path for path in root.rglob("*") if path.is_file()]


def contexts(action):
    """Each ``action`` entry's context, oldest first."""
    return list(
        AuditContext.objects.filter(event__event_type=action)
        .order_by("event__created_at", "event__id")
        .values_list("context", flat=True)
    )


def test_the_review_lists_download_the_rehearsals_answers(found, google):
    """Each on-request download holds the active rehearsal's answers alone,
    says Testing in its name and its first row, and is audited as Testing; a
    page drawn with other answers downloads nothing."""
    admin, signed = signed_in()
    assert signed.status_code == 302
    page = reverse("admin:pledges_to_enter")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for name, (stem, words) in ON_REQUEST.items():
            form = {"stage": "all", "format": "csv"} | ZONE
            if name in NO_STAGE:
                form.pop("stage")
            response, body = search(admin, reverse(f"admin:{name}"), form)
            assert response.status_code == 200, (name, body)
            assert f'filename="{stem}-testing-2' in response["Content-Disposition"]
            assert body.startswith(BOM_UTF8 + MARK + b"\r\n"), name
            assert words in body, name
            for other in (b"1111", b"3333", EARLIER.encode(), LIVE.encode()):
                assert other not in body, (name, other)
        # The buttons are the Production ones, under the page's notice.
        response, body = get(admin, page)
        assert response.status_code == 200 and b"data-testing-answers" in body
        buttons = re.findall(rb'<button[^>]*name="format"[^>]*>', body)
        assert len(buttons) == 3 and not any(b" disabled" in b for b in buttons)
        drawn = DRAWN.search(body).group(1)
        other = b"0" * len(drawn)
        response, body = search(
            admin,
            reverse("admin:pledges_to_enter_export"),
            {"format": "csv"} | ZONE,
            **in_place(other),
        )
        assert response.status_code == 409 and b"nothing was exported" in body
        response, _body = search(
            admin,
            reverse("admin:pledges_to_enter_export"),
            {"format": "csv"} | ZONE,
            **in_place(drawn),
        )
        assert response.status_code == 200
    for action in (
        "census_changes_exported",
        "ministry_followup_exported",
        "pledges_to_enter_exported",
        "talents_report_exported",
        "memberships_to_renew_exported",
        "question_answers_exported",
    ):
        assert contexts(action), action
    assert contexts("census_changes_exported")[0]["report_mode"] == "testing"
    assert contexts("memberships_to_renew_exported")[0]["report_mode"] == "testing"
    assert contexts("question_answers_exported")[0]["report_mode"] == "testing"
    # The refused one read nothing and is no download.
    assert [
        (row["outcome"], row.get("report_mode"))
        for row in contexts("pledges_to_enter_exported")
    ] == [("succeeded", "testing")] * 2


def shown_times(body):
    """Each distinct "Source as of" of an XLSX file's sheets, in UTC."""
    return {
        row[1].replace(tzinfo=UTC)
        for sheet in load_workbook(io.BytesIO(body)).worksheets
        for row in sheet.iter_rows(max_col=2, values_only=True)
        if row[0] == "Source as of"
    }


def is_start_of_refresh(times):
    """Whether an XLSX file's one time (in milliseconds) is the start of the
    current data's refresh, not its end."""
    source = SourceCurrent.objects.select_related("snapshot").get().snapshot
    near = timedelta(milliseconds=1)
    assert source.promoted_at - source.started_at > 2 * near
    return len(times) == 1 and abs(times.pop() - source.started_at) <= near


def test_every_page_shows_when_the_refresh_started(found, google):
    """The pages that name the ParishSoft data's time, and the Ministry requests
    file, show when its refresh started, as Home does, never when it ended
    (#4248)."""
    admin, _signed = signed_in()
    source = SourceCurrent.objects.select_related("snapshot").get().snapshot
    leave = MinistryRequest.objects.get(submission=found.sent)
    asked = AdditionalInformationItem.objects.get(submission=found.sent)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for route in (
            reverse("admin:family_directory"),
            reverse("admin:ministry_report"),
            reverse("admin:ministry_followup_item", args=[leave.pk]),
            reverse("admin:information_queue"),
            reverse("admin:information_item", args=[asked.pk]),
            reverse("admin:financial_report"),
        ):
            response, body = get(admin, route)
            assert response.status_code == 200, route
            assert source.started_at.isoformat().encode() in body, route
            assert source.promoted_at.isoformat().encode() not in body, route
        form = {"stage": "all", "format": "xlsx"} | ZONE
        response, body = search(admin, reverse("admin:ministry_followup_export"), form)
        assert response.status_code == 200
    assert is_start_of_refresh(shown_times(body))


def test_a_ministry_leaders_testing_file_keeps_published_contacts(
    response_service, google
):
    """A leader's Step 1 file in Testing lists their own Ministries'
    requests with published contact details only, as their page does; Staff's
    holds the Member's own (#3151, rule M2)."""
    from .test_ministry_exports_postgresql import leader
    from .test_testing_ministry_postgresql import EMAIL, rehearsed_requests

    harness, _join, _leave = rehearsed_requests(response_service)
    route = reverse("admin:ministry_followup_export")
    step_one = {"stage": "all", "format": "csv"} | ZONE
    admin, _signed = signed_in()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, whole = search(admin, route, step_one)
        assert response.status_code == 200 and EMAIL.encode() in whole
    browser, *_ = leader(harness, google)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = search(browser, route, step_one)
        assert response.status_code == 200 and body.startswith(BOM_UTF8 + MARK)
        assert "-testing-" in response["Content-Disposition"]
        assert EMAIL.encode() not in body and b"Not published" in body
        # Their Ministry's join, not the other Ministry's leave.
        assert b",Join," in body and b",Leave" in whole and b",Leave" not in body
        # The page offers it (no greyed button).
        _, page = get(browser, reverse("admin:index"))
        form = re.search(rb'<form id="leader-export".*?</form>', page, re.S).group()
        assert b" disabled" not in form


@pytest.mark.parametrize("fmt", ["csv", "xlsx"])
def test_stored_exports_hold_the_rehearsal_and_say_so(
    found, google, root, settings, fmt
):
    """Additional information, Financial stewardship, the Timeline and the
    Response dashboard each queue a file of the active rehearsal, marked in
    the request, the name and the file, with its status page saying so."""
    admin, _signed = signed_in()
    made = {}
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for kind, route, form in stored_posts(found):
            made[kind] = queue(admin, route, form, fmt)
    epoch = str(found.scope.rehearsal_epoch_id)
    for kind, request in made.items():
        assert request.report == kind
        assert request.parameters["mode"] == "testing"
        assert epoch in (
            request.parameters.get("epoch"),
            request.parameters.get("rehearsal_epoch_id"),
        )
        render(found, root, request)
        response, body = download(admin, settings, request)
        assert response.status_code == 200, (kind, body)
        assert f"{kind}-testing.{fmt}" in response["Content-Disposition"]
        if fmt == "xlsx":
            book = load_workbook(io.BytesIO(body))
            cells = [
                str(cell.value or "")
                for sheet in book.worksheets
                for row in sheet.iter_rows()
                for cell in row
            ]
            text = "\n".join(cells)
            # The worker lends the parish's zone to the printed footer (#4239).
            created = book.properties.created.replace(tzinfo=UTC)
            stamp = format_instant(created, parish_zone())
            assert parish_zone() != "UTC"
            assert all(sheet.oddFooter.left.text.endswith(stamp) for sheet in book)
            assert NOTE in [
                row[1].value for row in book["Report information"].iter_rows()
            ]
            # The Timeline names no ParishSoft data time.
            if kind != "family_timeline":
                assert is_start_of_refresh(shown_times(body)), kind
        else:
            text = body.decode()
            assert NOTE in text.split("\r\n\r\n")[0], kind
        if kind == "additional_information":
            assert WRITTEN in text
        if kind == "financial":
            assert "2222" in text
        if kind == "participation":
            # One Family of the rehearsal's, whose pledge is the latest; the
            # Summary is the rehearsal's as well as the daily rows.
            assert "2222" in text
            if fmt == "csv":
                assert "Summary,Population,Annual pledges,2222.00" in text, text
        for other in ("1111", "3333", EARLIER, LIVE):
            assert other not in text, (kind, other)
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            response, page = get(
                admin, reverse("admin:report_export", args=[request.pk])
            )
            assert response.status_code == 200 and b"Testing rehearsal" in page
    assert [row.get("report_mode") for row in contexts("export_requested")] == [
        "testing"
    ] * 4
    # No calculation is stored or pinned for the dashboard's.
    assert made["participation"].fact_set_id is None


def test_testing_exports_have_the_production_readers(found, google):
    """Staff export what they export in Production: the Timeline too, and
    money only with the Family pledges designation; a leader none of them."""
    store = found.harness.service.store
    for email, roles in (
        ("staff@example.org", ("staff",)),
        ("leader@example.org", ("ministry_leader",)),
    ):
        rule = {"operation": "add", "section": "login_rules"} | address(
            email, roles=roles
        )
        assert change(store, store.active(), uuid4(), [rule]).state == "applied"
    staff = browser_for(google, "staff@example.org", "synthetic-staff")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for kind, route, form in stored_posts(found):
            form = form | ZONE | {"format": "csv", "request_key": str(uuid4())}
            status = post(staff, route, form).status_code
            assert status == (403 if kind == "financial" else 302), kind
    timeline = ExportRequest.objects.get(report="family_timeline")
    assert timeline.requester_id != user("admin@example.org").pk
    # No pledge line reaches Staff without the designation.
    assert "2,222" not in json.dumps(timeline.timeline_snapshot.document)
    leader = browser_for(google, "leader@example.org", "synthetic-leader")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for kind, route, form in stored_posts(found):
            form = form | ZONE | {"format": "csv", "request_key": str(uuid4())}
            assert post(leader, route, form).status_code == 403, kind


def test_the_dashboard_counts_the_rehearsal(found, google):
    """The Response dashboard's statistics, daily chart and export follow the
    rehearsal, for both populations; nothing is stored as a calculation."""
    from parishkit.stewardship.reports.models import CampaignDailyFactSet

    # An ended rehearsal's answer of the Family with the live one, which no
    # answer of the current rehearsal hides.
    other = found.live.family_id
    epoch = found.earlier.rehearsal_epoch_id
    with unguarded():
        clone(
            "stewardship_submission",
            found.sent.pk,
            family_id=other,
            baseline_id=clone(
                "stewardship_family_form_baseline",
                found.sent.baseline_id,
                family_id=other,
                rehearsal_epoch_id=epoch,
                prior_submission_id=None,
            ),
            rehearsal_epoch_id=epoch,
            prior_submission_id=None,
            annual_pledge=4444,
            campaign_sequence=2000,
        )
    admin, _signed = signed_in()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for population in ("historical", "current"):
            route = reverse("admin:response_dashboard") + f"?scope={population}"
            response, body = get(admin, route)
            assert response.status_code == 200 and b"data-testing-answers" in body
            assert b'aria-label="Population"' in body
            assert b'id="participation-chart"' in body
            assert b"2,222" in body and b"1,111" not in body and b"3,333" not in body
            assert b"4,444" not in body and b"6,666" not in body
            assert b'name="rehearsal"' in body and b"fact_set_id" not in body
            assert b"data-live-url" not in body
    # The page reads the statistics and the chart, so it records that too.
    assert [row["outcome"] for row in contexts("participation_viewed")] == [
        "started",
        "succeeded",
    ] * 2
    assert not CampaignDailyFactSet.objects.filter(
        campaign_id=found.campaign_id, submission_watermark=found.sent.campaign_sequence
    ).exists()


def go_live(found, root):
    """Start go-live's cleanup with the files' storage, and run its worker."""
    status = queued(found.harness)
    assert run(status, handlers={CLEANUP: cleanup_handler(root)})
    return ProductionTransitionRequest.objects.get(pk=status.request_id)


def records():
    """How many rows each export table holds, the captures among them."""
    return {
        model.__name__: model.objects.count()
        for model in (
            ExportRequest,
            ExportAttempt,
            ExportPublication,
            ExportCancellation,
            ExportDownloadGrant,
            ExportDownloadUse,
            ExportDiscard,
            ParticipationExportSnapshot,
            *EXPORT_CAPTURES,
        )
    }


def test_go_live_deletes_testing_exports_and_keeps_production_ones(
    found, google, root, settings
):
    """Every request, capture, receipt, download grant, discard and file made
    from a rehearsal goes; a Production export in the same campaign, with
    its file, stays; Python and SQL select the same requests."""
    admin, _signed = signed_in()
    actor = user("admin@example.org").pk
    store = found.harness.service.store
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        made = {
            kind: queue(admin, route, form) for kind, route, form in stored_posts(found)
        }
        kept = create_financial_export(
            store,
            actor,
            campaign_id=found.campaign_id,
            query=FinancialQuery(scope="historical"),
            format="csv",
            browser_timezone="UTC",
            request_key=uuid4(),
        )
        stopped = queue(admin, *stored_posts(found)[0][1:])
        post(admin, reverse("admin:report_export_cancel", args=[stopped.pk]))
    for request in (*made.values(), kept, stopped):
        if request != stopped:
            render(found, root, request)
    # A capture two requests share goes with the last of them.
    shared = made["additional_information"]
    with unguarded():
        twin = clone(
            "stewardship_export_request",
            shared.pk,
            request_key=uuid4(),
            task_id=uuid4(),
        )
    # One was downloaded, one's saved data was discarded.
    response, _body = download(admin, settings, made["financial"])
    assert response.status_code == 200
    with unguarded():
        ExportDiscard.objects.create(
            request=made["family_timeline"], documents=1, pins=0, by_deploy=False
        )
    assert len(files(root)) == 5
    assert ExportCancellation.objects.exists() and ExportDownloadUse.objects.exists()

    with work_transaction():
        assert any_testing_record_left(found.campaign_id)
        python = {
            target.identifier
            for target in iter_inventory(found.campaign_id)
            if target.category == "report_exports"
        }
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT target_id FROM stewardship_cleanup_inventory_v1(%s) "
                "WHERE category='report_exports'",
                [found.campaign_id],
            )
            assert python == {row[0] for row in cursor.fetchall()}
    assert python == {row.pk for row in made.values()} | {stopped.pk, twin}
    # Only the cleanup worker deletes one: the rule itself says no outside its
    # checkpoint, whatever the records made from the request answer.
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT bool_or(stewardship_export_record_purged_v1("
            "'stewardship_export_request',to_jsonb(r))) "
            "FROM stewardship_export_request r"
        )
        assert cursor.fetchone() == (False,)
    with (
        pytest.raises(IntegrityError, match="Export history is immutable"),
        work_transaction(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "DELETE FROM stewardship_export_request WHERE id=%s", [shared.pk]
        )

    assert go_live(found, root).state == "cleanup_complete"
    # The cancelled one's waiting task ended with it, not left behind.
    assert TaskRun.objects.get(pk=stopped.task_id).state == "cancelled"
    left = records()
    assert (left["ExportRequest"], left["FinancialExportSnapshot"]) == (1, 1)
    assert (left["ExportAttempt"], left["ExportPublication"]) == (1, 1)
    for name in left.keys() - {
        "ExportRequest",
        "FinancialExportSnapshot",
        "ExportAttempt",
        "ExportPublication",
    }:
        assert left[name] == 0, name
    assert ExportRequest.objects.get() == kept
    assert [path.name for path in files(root)] == [ExportAttempt.objects.get().pk.hex]
    with work_transaction():
        assert not any_testing_record_left(found.campaign_id)


def test_every_record_of_an_export_goes_with_it(found, google, root):
    """Each table whose foreign key names an export, its attempt, its file's
    receipt or its download grant is one the purge deletes: a new one has to
    be placed."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT DISTINCT c.conrelid::regclass::text FROM pg_constraint c "
            "WHERE c.contype='f' AND c.confrelid IN ("
            "'stewardship_export_request'::regclass,"
            "'stewardship_export_attempt'::regclass,"
            "'stewardship_export_publication'::regclass,"
            "'stewardship_export_download_grant'::regclass)"
        )
        referring = {name for (name,) in cursor.fetchall()}
        cursor.execute(
            "SELECT prosrc FROM pg_proc "
            "WHERE proname='stewardship_testing_export_purge_v1'"
        )
        (purge,) = cursor.fetchone()
    deleted = set(re.findall(r"DELETE FROM (\w+)", purge))
    assert referring <= deleted
    assert {model._meta.db_table for model in EXPORT_CAPTURES} <= deleted
    assert "stewardship_export_download_grant" in deleted


def test_an_ended_rehearsals_export_is_refused(found, google, root, settings):
    """Once the rehearsal no longer counts, its exports' pages, downloads and
    retries say so (409), and no page still showing it exports anything."""
    admin, _signed = signed_in()
    posts = stored_posts(found)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        request = queue(admin, *posts[1][1:])
        drawn = DRAWN.search(get(admin, reverse("admin:financial_report"))[1]).group(1)
    render(found, root, request)
    invalidate_rehearsal(campaign_id=found.campaign_id, admit=lambda *args: True)
    release_rehearsal_gate(campaign_id=found.campaign_id, admit=lambda *args: True)
    rehearse(found.harness.campaign)
    ended = b"The Testing rehearsal this export was made from has ended"
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, page = get(admin, reverse("admin:report_export", args=[request.pk]))
        assert response.status_code == 409 and ended in page
        # pk-admin's get does not say "read it again" (#3762).
        assert StewardshipAdapter().read_refusal(response) == "not_available"
    response, page = download(admin, settings, request)
    assert response.status_code == 409 and ended in page
    before = ExportRequest.objects.count()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for kind, route, form in posts:
            form = form | ZONE | {"format": "csv", "request_key": str(uuid4())}
            response = post(admin, route, form, **in_place(drawn))
            assert response.status_code == 409, kind
        # The dashboard's form names its rehearsal, so even a post without
        # the page's answers is refused.
        kind, route, form = posts[3]
        form = form | ZONE | {"format": "csv", "request_key": str(uuid4())}
        assert post(admin, route, form).status_code == 409
    assert ExportRequest.objects.count() == before


def test_a_capture_outlives_all_but_its_last_request(found, google, root, monkeypatch):
    """Requests sharing a capture can fall in different batches: the capture
    goes with the last of them, so no batch breaks the others' reference."""
    admin, _signed = signed_in()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        first = queue(admin, *stored_posts(found)[0][1:])
    render(found, root, first)
    with unguarded():
        for _ in range(2):
            clone(
                "stewardship_export_request",
                first.pk,
                request_key=uuid4(),
                task_id=uuid4(),
            )
    # Two records a batch, so three requests are never all in one.
    monkeypatch.setattr(
        cleanup_tasks, "apply_checkpoint", partial(apply_checkpoint, maximum=2)
    )
    assert go_live(found, root).state == "cleanup_complete"
    assert not any(records().values())


def ready_export(request, service, campaign):
    """An Additional information export of a ready campaign's rehearsal,
    queued by its signed-in Administrator."""
    return create_information_export(
        service.store,
        request.portal_session.principal_id,
        campaign_id=campaign.pk,
        query=InformationQuery(disposition="all"),
        history=False,
        format="csv",
        browser_timezone="UTC",
        request_key=uuid4(),
        scope=counted_now(campaign.pk),
    )


def checked(ready):
    """Start go-live's preview, which Check gives with nothing left to fix."""
    request, service, campaign = ready
    inputs, _, token = go_live_commands.verify_preview(request, service, campaign.pk)
    assert not inputs.problems
    return token


def start(ready, token=None):
    """Start go-live from that preview."""
    token = token or checked(ready)
    request, service, campaign = ready
    return go_live_commands.start_cleanup(
        request, service, campaign.pk, preview_token=token, acknowledge=True
    )


def clean(status, root):
    """Run the cleanup's worker now, whatever its retry's wait; its state."""
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_task_run SET not_before=now() WHERE id=%s",
            [status.task_id],
        )
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert run(status, handlers={CLEANUP: cleanup_handler(root)})
    return ProductionTransitionRequest.objects.get(pk=status.request_id)


def test_start_go_live_cancels_exports_that_could_never_finish(ready_cleanup, root):
    """One whose requester lost access is refused at every claim, and one of
    an ended rehearsal can't be cancelled on its own page: neither holds
    Start go-live, which cancels both, and the cleanup deletes them."""
    request, service, campaign = ready_cleanup
    actor = request.portal_session.principal_id
    lost, ended = (ready_export(*ready_cleanup) for _ in range(2))
    outsider = PortalUser.objects.create(
        email="outsider@example.org", verified_at=timezone.now()
    )
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_export_request SET requester_id=%s WHERE id=%s",
            [outsider.pk, lost.pk],
        )
    with pytest.raises(PermissionError):
        work(service.store, root, lost)
    invalidate_rehearsal(campaign_id=campaign.pk, admit=lambda *args: True)
    release_rehearsal_gate(campaign_id=campaign.pk, admit=lambda *args: True)
    rehearse(campaign)
    with pytest.raises(RehearsalEnded):
        cancel_export(service.store, actor, ended.pk)
    assert unfinished_exports(campaign.pk).count() == 2
    with web_login():
        status = start(ready_cleanup)
    assert {row.request_id for row in ExportCancellation.objects.all()} == {
        lost.pk,
        ended.pk,
    }
    assert [row["report_mode"] for row in contexts("export_cancelled")] == [
        "testing"
    ] * 2
    assert clean(status, root).state == "cleanup_complete"
    assert not any(records().values())
    assert not files(root)
    assert set(
        TaskRun.objects.filter(task_type="report_export").values_list(
            "state", flat=True
        )
    ) == {"cancelled"}


def test_an_export_being_rendered_notices_start_go_live(
    ready_cleanup, root, monkeypatch
):
    """Start go-live during a render waits for nothing: the cleanup deletes
    nothing until the worker has noticed the cancellation and published no
    file, then deletes its record and the file it had written."""
    _request, service, _campaign = ready_cleanup
    export = ready_export(*ready_cleanup)
    with web_login():
        token = checked(ready_cleanup)
    write, made = export_tasks.write_artifact, []

    def meanwhile():
        """Start go-live and its cleanup's first try, on their own connection."""
        try:
            with connection.cursor() as cursor:
                cursor.execute("RESET SESSION AUTHORIZATION")
            status = start(ready_cleanup, token)
            assert run(status, handlers={CLEANUP: cleanup_handler(root)})
            return status
        finally:
            connection.close()

    def rendering(*args):
        """The file's write, with go-live started while its worker is in it."""
        with ThreadPoolExecutor(1) as pool:
            made.append(pool.submit(meanwhile).result(timeout=60))
        return write(*args)

    monkeypatch.setattr(export_tasks, "write_artifact", rendering)
    work(service.store, root, export)
    (status,) = made
    waiting = ProductionTransitionRequest.objects.get(pk=status.request_id)
    assert (waiting.state, waiting.failure_reason, waiting.processed_count) == (
        "cleanup_retry_wait",
        "cleanup_export_running",
        0,
    )
    assert TaskRun.objects.get(pk=export.task_id).state == "cancelled"
    assert not ExportPublication.objects.exists() and len(files(root)) == 1
    assert clean(status, root).state == "cleanup_complete"
    assert not any(records().values()) and not files(root)


def test_a_dead_workers_export_ends_with_its_lease(ready_cleanup, root):
    """A worker that died while rendering holds the cleanup only until its
    lease is over, and no other worker renders the cancelled export again."""
    _request, service, _campaign = ready_cleanup
    export = ready_export(*ready_cleanup)
    handler = export_handler(store=service.store, root=root)
    with task_login(ServiceRole.WORKER, exact=True):
        assert claim_hint(
            export.task_id,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={"report_export": handler},
        )
    with web_login():
        status = start(ready_cleanup)
    assert clean(status, root).failure_reason == "cleanup_export_running"
    assert ExportRequest.objects.filter(pk=export.pk).exists()
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_task_run SET lease_expires_at=now() WHERE id=%s",
            [export.task_id],
        )
    with work_transaction():
        row = TaskRun.objects.get(pk=export.task_id)
        change_run(
            run_id=row.pk,
            action="lease_expired",
            expected_version=row.version,
            actor_id=None,
            correlation_id=uuid4(),
            admit=export_tasks.admit_export,
        )
    assert clean(status, root).state == "cleanup_complete"
    assert TaskRun.objects.get(pk=export.task_id).state == "cancelled"
    assert not any(records().values())


def test_start_waits_only_for_a_file_being_removed(ready_cleanup, root):
    """Check names an ended export's removal under way, with a link to
    Background work, and nothing about the export once it ends."""
    request, service, campaign = ready_cleanup
    export = ready_export(*ready_cleanup)
    work(service.store, root, export)
    attempt = ExportAttempt.objects.get()
    task = enqueue(
        task_type="report_export_cleanup",
        domain_request_id=attempt.pk,
        actor_id=None,
        correlation_id=attempt.pk,
        idempotency_key=attempt.pk,
        admit=lambda *args: True,
    )
    with web_login():
        inputs, _, token = go_live_commands.verify_preview(
            request, service, campaign.pk
        )
        assert inputs.problems == ("testing_export_removal",) and token is None
        (line,) = go_live_views._problems(inputs)
    assert "is being deleted" in line["text"]
    assert [url for url, _label in line["links"]] == [reverse("admin:background")]
    with work_transaction():
        change_run(
            run_id=task.run_id,
            action="safe_cancel",
            expected_version=task.version,
            actor_id=uuid4(),
            correlation_id=uuid4(),
            admit=lambda *args: True,
        )
    with web_login():
        assert start(ready_cleanup).state == "cleanup_queued"


def test_a_download_being_read_holds_its_files_removal(found, google, root):
    """The cleanup waits for a reader of the campaign's files, such as a
    download, before it removes any; nothing is deleted meanwhile."""
    admin, _signed = signed_in()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        request = queue(admin, *stored_posts(found)[0][1:])
    render(found, root, request)
    reader = connection.copy()
    try:
        with reader.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_lock_shared(%s,%s)",
                [READ_NAMESPACE, campaign_lock_key(found.campaign_id)],
            )
        transition = go_live(found, root)
    finally:
        reader.close()
    assert transition.state == "cleanup_retry_wait" and files(root)
    assert ExportRequest.objects.filter(pk=request.pk).exists()


def test_a_financial_export_names_the_open_rehearsal(found):
    """An ended rehearsal's scope is refused with the reason the page shows,
    before SQL refuses the capture."""
    with web_login(), pytest.raises(NoRehearsal):
        create_financial_export(
            found.harness.service.store,
            user("admin@example.org").pk,
            campaign_id=found.campaign_id,
            query=FinancialQuery(scope="historical"),
            format="csv",
            browser_timezone="UTC",
            request_key=uuid4(),
            scope=found.earlier,
        )


def test_no_record_goes_before_its_file(found, google, root, tmp_path):
    """A file the worker cannot remove stops the cleanup before it deletes
    anything; once it can, the next try finishes."""
    admin, _signed = signed_in()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        request = queue(admin, *stored_posts(found)[0][1:])
    render(found, root, request)
    folder = files(root)[0].parent
    folder.chmod(0o755)
    status = queued(found.harness)
    run(status, handlers={CLEANUP: cleanup_handler(root)})
    transition = ProductionTransitionRequest.objects.get(pk=status.request_id)
    assert transition.state == "cleanup_retry_wait"
    assert transition.failure_reason == "cleanup_file_failure"
    assert transition.processed_count == 0
    assert ExportRequest.objects.filter(pk=request.pk).exists() and files(root)
    folder.chmod(0o700)


def test_the_final_check_finds_an_export_or_a_capture_left(found, google, root):
    """Confirm Production's check names a Testing export made after the
    cleanup, and a capture left without its request."""
    actor = user("admin@example.org").pk
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        request = create_information_export(
            found.harness.service.store,
            actor,
            campaign_id=found.campaign_id,
            query=InformationQuery(disposition="all"),
            history=False,
            format="csv",
            browser_timezone="UTC",
            request_key=uuid4(),
            scope=found.scope,
        )
    capture = InformationExportSnapshot.objects.get()
    rows = (
        ("stewardship_export_request", request),
        ("stewardship_information_export_snapshot", capture),
    )
    for table, row in rows:
        erase(table, "id", row.pk)
    assert go_live(found, root).state == "cleanup_complete"
    with work_transaction():
        assert not any_testing_record_left(found.campaign_id)
    for table, row in rows:
        with unguarded():
            type(row).objects.bulk_create([row])
        with work_transaction():
            assert any_testing_record_left(found.campaign_id), table
        erase(table, "id", row.pk)


def erase(table, column, value):
    """Delete one record as only the schema owner could."""
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(f"DELETE FROM {table} WHERE {column}=%s", [value])


def test_sql_admits_only_the_open_rehearsals_rows(found):
    """The web supplies a rehearsal's requests, so SQL checks each is the
    open rehearsal's: another answer's row, an ended rehearsal, a document
    that does not add up, and a request named by its response when its
    Family has a stored request in the rehearsal (only a text sent before
    0238 is named so), are refused, as the web login."""
    from parishkit.stewardship.reports.information_testing import testing_document

    actor = user("admin@example.org").pk
    configuration = SystemConfiguration.objects.get().active_configuration_id
    query = InformationQuery(disposition="all")
    good = testing_document(found.scope, query, history=False)
    stored = AdditionalInformationItem.objects.get(submission=found.sent)
    assert [(row["id"], row["text"]) for row in good["rows"]] == [
        (str(stored.pk), WRITTEN)
    ]
    ended = testing_document(found.earlier, query, history=False)
    assert [row["text"] for row in ended["rows"]] == [EARLIER]

    def capture(document, scope=found.scope):
        """Insert one capture, rolled back; its deferred binding never runs."""
        with transaction.atomic():
            InformationExportSnapshot.objects.create(
                campaign_id=found.campaign_id,
                configuration_id=configuration,
                actor_id=actor,
                correlation_id=uuid4(),
                parameters={
                    "filters": query.form_values(),
                    "history": False,
                    "mode": "testing",
                    "epoch": str(scope.rehearsal_epoch_id),
                },
                document=document,
            )
            transaction.set_rollback(True)

    live = good | {"rows": [good["rows"][0] | {"id": str(found.live.pk)}]}
    derived = good | {"rows": [good["rows"][0] | {"id": str(found.sent.pk)}]}
    with web_login():
        capture(good)
        for document, scope in (
            (ended, found.scope),
            (ended, found.earlier),
            (live, found.scope),
            (derived, found.scope),
            (good | {"total": 2}, found.scope),
            (good | {"extra": 1}, found.scope),
            ({}, found.scope),
        ):
            with pytest.raises(DatabaseError):
                capture(document, scope)


def test_a_decision_on_a_testing_request_is_exported_as_a_live_ones_is(
    found, google, root, settings
):
    """Since 0238 a Testing response makes a stored request, and the export
    reads the rehearsal's as a live export reads the live ones (#3151): with
    the decision Staff made on it, its notes and its history. A text sent
    before 0238, which made no stored request, is exported as before: named
    by its response, To review, with no decision."""
    admin, _signed = signed_in()
    with unguarded():
        AdditionalInformationItem.objects.filter(submission=found.sent).delete()
    with web_login():
        create_information_export(
            found.harness.service.store,
            user("admin@example.org").pk,
            campaign_id=found.campaign_id,
            query=InformationQuery(disposition="all"),
            history=True,
            format="csv",
            browser_timezone="UTC",
            request_key=uuid4(),
            scope=found.scope,
        )
    (row,) = InformationExportSnapshot.objects.get().document["rows"]
    assert (row["id"], row["text"], row["disposition"]) == (
        str(found.sent.pk),
        WRITTEN,
        "current_actionable",
    )
    assert (row["follow_up_needed"], row["notes"], row["history"]) == (False, "", [])
    # As a stored request without a decision (0300, #4321).
    decided = ("review_decision", "decided_at", "decided_by")
    assert [row[key] for key in decided] == [None, None, None]

    # The Family's next response makes the request, which Staff accept.
    again = whole_answer(found.harness)
    item = AdditionalInformationItem.objects.get(submission=again)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, _body = search(
            admin,
            reverse("admin:information_queue"),
            decide(item.pk, str(item.version), note="We will call"),
        )
    assert response.status_code == 200
    (form,) = [
        values
        for kind, _route, values in stored_posts(found)
        if kind == "additional_information"
    ]
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        route = reverse("admin:information_export")
        request = queue(admin, route, form | {"history": "yes"})
    capture = InformationExportSnapshot.objects.get(pk=request.information_snapshot_id)
    (row,) = capture.document["rows"]
    assert (row["id"], row["text"], row["follow_up_needed"]) == (
        str(item.pk),
        WRITTEN,
        True,
    )
    assert row["notes"] == "We will call" and len(row["history"]) == 1
    render(found, root, request)
    response, body = download(admin, settings, request)
    assert response.status_code == 200
    text = body.decode()
    assert NOTE in text and WRITTEN in text and "We will call" in text
    assert ",To handle," in text and f",{row['decided_by']}," in text
    assert LIVE not in text and EARLIER not in text


def test_a_response_between_the_reads_is_never_left_out(found, monkeypatch):
    """A Testing export reads the texts sent before 0238 before the stored
    requests. The Family's next response, committed between the two reads,
    is then in both, which the capture refuses (the page says retry), never
    in neither, which would leave its request out of the file unnoticed."""
    from parishkit.stewardship.reports import information_testing

    query = InformationQuery(disposition="all")
    actor = user("admin@example.org").pk
    configuration = SystemConfiguration.objects.get().active_configuration_id
    original = information_testing.changes

    def earlier_text():
        """The Family's text from before 0238: no stored request."""
        with unguarded():
            AdditionalInformationItem.objects.filter(
                submission__family_id=found.sent.family_id
            ).delete()

    def answered(before):
        """Read the texts with the next response just before or after."""

        def read(*args):
            """``changes``, with the Family's next response around it."""
            if before:
                whole_answer(found.harness)
            rows = original(*args)
            if not before:
                whole_answer(found.harness)
            return rows

        monkeypatch.setattr(information_testing, "changes", read)
        document = information_testing.testing_document(
            found.scope, query, history=False
        )
        monkeypatch.setattr(information_testing, "changes", original)
        return document

    earlier_text()
    document = answered(before=True)
    newest = AdditionalInformationItem.objects.get(
        submission__family_id=found.sent.family_id
    )
    assert [(row["id"], row["text"]) for row in document["rows"]] == [
        (str(newest.pk), WRITTEN)
    ]

    earlier_text()
    document = answered(before=False)
    assert [row["text"] for row in document["rows"]] == [WRITTEN, WRITTEN]
    with web_login(), pytest.raises(DatabaseError), transaction.atomic():
        InformationExportSnapshot.objects.create(
            campaign_id=found.campaign_id,
            configuration_id=configuration,
            actor_id=actor,
            correlation_id=uuid4(),
            parameters={
                "filters": query.form_values(),
                "history": False,
                "mode": "testing",
                "epoch": str(found.scope.rehearsal_epoch_id),
            },
            document=document,
        )


def test_a_family_gone_from_the_data_sorts_as_sql_sorts_it(found):
    """A stored request whose Family the ParishSoft data no longer has comes
    last by name and first by name descending, as PostgreSQL puts NULLs; a
    text sent before 0238 is placed among the stored ones by that order."""
    from parishkit.stewardship.reports.information_testing import testing_document

    other = (
        FamilyCampaign.objects.filter(campaign=found.harness.campaign)
        .exclude(pk=found.sent.family_id)
        .order_by("family_duid")
        .first()
    )
    with unguarded(), connection.cursor() as cursor:
        # Another Family's response in the rehearsal, from before 0238: it
        # made no stored request.
        baseline = clone(
            "stewardship_family_form_baseline",
            found.sent.baseline_id,
            family_id=other.pk,
        )
        before = clone(
            "stewardship_submission",
            found.sent.pk,
            family_id=other.pk,
            baseline_id=baseline,
            prior_submission_id=None,
            family_version=1,
            campaign_sequence=1000 + found.sent.campaign_sequence,
        )
        cursor.execute(
            "UPDATE stewardship_submission SET answers=answers||%s::jsonb WHERE id=%s",
            [json.dumps({"additional_information": EARLIER}), before],
        )
        cursor.execute(
            "DELETE FROM stewardship_snapshot_family WHERE source_key=%s AND "
            "snapshot_id=(SELECT snapshot_id FROM stewardship_source_current)",
            [str(found.sent.family.family_duid)],
        )
    for sort, texts in (
        ("name", [EARLIER, WRITTEN]),
        ("name_desc", [WRITTEN, EARLIER]),
    ):
        query = InformationQuery(disposition="all", sort=sort)
        rows = testing_document(found.scope, query, history=False)["rows"]
        assert [(row["text"], row["family_name"] is None) for row in rows] == [
            (text, text == WRITTEN) for text in texts
        ], sort


def test_a_production_capture_is_what_it_was(found):
    """Beside the rehearsal, an export of live answers reads the live ones,
    with parameters and a document of the shape it always had."""
    with web_login():
        request = create_information_export(
            found.harness.service.store,
            user("admin@example.org").pk,
            campaign_id=found.campaign_id,
            query=InformationQuery(disposition="all"),
            history=False,
            format="csv",
            browser_timezone="UTC",
            request_key=uuid4(),
            scope=ResponseScope(found.campaign_id),
        )
    assert set(request.parameters) == {"filters", "history"}
    document = InformationExportSnapshot.objects.get().document
    assert [row["text"] for row in document["rows"]] == [LIVE]
    assert counted_now(found.campaign_id) == found.scope
    assert "report_mode" not in contexts("export_requested")[0]


def parts():
    """0237's ACL capture and its closing self-check, as two statements."""
    text = (MIGRATIONS / "0237_testing_exports.sql").read_text(encoding="utf-8")
    acl = re.search(r"^SELECT set_config\(.*?, true\);", text, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?\$check\$;", text, re.M | re.S)[0]
    return acl, check


def earlier(name, file):
    """``name`` as ``file``, its latest copy before 0237, installed it."""
    text = (MIGRATIONS / file).read_text(encoding="utf-8")
    start = [
        match.start()
        for match in re.finditer(
            rf"^CREATE OR REPLACE FUNCTION (?:public\.)?{name}\(", text, re.M
        )
    ][-1]
    quote = re.compile(r"\bAS\s+(\$\w*\$)").search(text, start)
    return text[start : text.index(quote[1] + ";", quote.end()) + len(quote[1]) + 1]


OLD = {
    "stewardship_export_immutable_v1": "0109_point_in_time_exports.sql",
    "stewardship_information_export_capture_v2": "0109_point_in_time_exports.sql",
    "stewardship_directory_export_capture_v1": "0228_family_pledges.sql",
    "stewardship_financial_export_capture_v1": "0228_family_pledges.sql",
    "stewardship_timeline_export_capture_v1": "0144_staff_timeline_export.sql",
    "stewardship_participation_export_capture_v1": (
        "0224_participation_unattributed_row.sql"
    ),
    "stewardship_export_request_guard_v1": "0144_staff_timeline_export.sql",
    "stewardship_export_pin_guard_v1": "0084_campaign_archive_exports.sql",
    "stewardship_export_publication_guard_v1": "0084_campaign_archive_exports.sql",
    "stewardship_cleanup_relation_v1": "0236_testing_report_emails.sql",
    "stewardship_cleanup_inventory_v1": "0236_testing_report_emails.sql",
}
CHANGED = {
    "purge": "DROP TRIGGER export_testing_purge ON stewardship_export_request",
    "protect": "DROP TRIGGER production_cleanup_protect ON stewardship_export_request",
    "definer": "ALTER FUNCTION stewardship_testing_export_purge_v1() SECURITY INVOKER",
    "granted": "GRANT EXECUTE ON FUNCTION stewardship_export_immutable_v1() "
    "TO pg_monitor",
    "marker": "CREATE OR REPLACE FUNCTION public.stewardship_export_rehearsal_v1("
    "parameters jsonb) RETURNS uuid LANGUAGE sql IMMUTABLE AS "
    "$$SELECT (parameters->>'epoch')::uuid$$",
}


@pytest.mark.parametrize("stale", [*OLD, *CHANGED])
@pytest.mark.usefixtures("before_0276")
def test_migration_0237_self_check_refuses_a_stale_install(db, stale):
    """0237's DO block passes on the installed schema and refuses each
    replaced function as it was, a missing trigger, a purge that is not its
    owner's and a changed grant, each in a rolled-back transaction."""
    acl, check = parts()
    statement = CHANGED.get(stale) or earlier(stale, OLD[stale])
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute("SET LOCAL search_path = public")
        cursor.execute(acl)
        cursor.execute(check)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match="Migration 0237"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)


def test_the_marker_names_either_kinds_rehearsal():
    """The Timeline's parameters spell the rehearsal another way; a
    Production export names none, in Python as in SQL."""
    from parishkit.stewardship.reports.testing_files import marker, rehearsal_of

    epoch = uuid4()
    scope = ResponseScope(uuid4(), "testing", epoch)
    cases = (
        (marker(scope), epoch),
        ({"mode": "testing", "rehearsal_epoch_id": str(epoch)}, epoch),
        ({"mode": "production", "rehearsal_epoch_id": None}, None),
        ({"filters": {}}, None),
        (marker(ResponseScope(uuid4())), None),
    )
    with connection.cursor() as cursor:
        for parameters, expected in cases:
            cursor.execute(
                "SELECT stewardship_export_rehearsal_v1(%s::jsonb)",
                [json.dumps(parameters)],
            )
            assert cursor.fetchone()[0] == expected == rehearsal_of(parameters)
