"""The directory's Response filters read the dashboard's own funnel rows (#933).

The campaign is ``quality_funnel`` below (five eligible
Families, Family 11 with a blank mailing name and 12 with envelope number 0),
taken through the real paths into Production: Family 14 submits before its
invitation is sent (so it is skipped), the other four are invited, Family 1
opens its form and gets past the first step, Family 11 submits twice, 12
only follows its link and 13 does nothing. Family 2 is the corpus' memberless
Family: a campaign Family that is never active and registered.

Checked here, as the restricted web login:

- ``stewardship_family_response_v1`` returns exactly what the inline
  statement it replaced returned, in Production and Testing and at earlier
  cutoffs (the parity the dashboard depends on);
- each Response choice lists the Families the removed response list of the
  same rule chose from the same rows, so its count is the dashboard's;
- the data checks, the response columns, the response sort orders and the
  "no longer active" population;
- an export capture selects the same rows through v2, keeps the envelope for
  the code list and its response instants.
"""

import csv
import html
import io
import json
import re
from collections import Counter
from datetime import timedelta
from urllib.parse import urlencode
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from openpyxl import load_workbook

from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.audit.models import AuditContext
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.read_guards import DownloadPool, ReadLimits
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.campaigns.work_locks import (
    read_transaction,
    work_transaction,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import execute_hint
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.reports import (
    directory_exports,
    directory_views,
    pdf_design,
)
from parishkit.stewardship.reports.directories import (
    RESPONSES,
    DirectoryQuery,
    selection_parameters,
)
from parishkit.stewardship.reports.directory_exports import create_directory_export
from parishkit.stewardship.reports.directory_query import DIRECTORY
from parishkit.stewardship.reports.export_models import (
    DirectoryExportSnapshot,
    ExportRequest,
)
from parishkit.stewardship.reports.export_services import TASK_TYPE, retry_export
from parishkit.stewardship.reports.export_tasks import export_handler, load_document
from parishkit.stewardship.reports.response_dashboard import read_metrics
from parishkit.stewardship.reports.response_metrics import MODES
from parishkit.stewardship.responses.models import Submission
from parishkit.stewardship.source.leases import release_source
from parishkit.stewardship.source.snapshots import promote_snapshot
from parishkit.stewardship.web.dates import display_text

from ..directory_samples import RESPONSE_LIST_PRESETS
from ..export_urls import export_action
from ..policy_factory import address
from . import test_response_metrics_postgresql as metrics_tests
from .auth_builders import signed_in
from .campaign_builders import campaign_clock, change, complete_empty_catchup
from .response_builders import activate_response_service
from .source_builders import permit, prepare, promote
from .task_logins import task_login
from .test_directories_postgresql import page
from .test_export_views_postgresql import post, restricted_download_pool
from .test_financial_exports_postgresql import staff_entered
from .test_information_followup_postgresql import search
from .test_policy_postgresql import user
from .test_report_workspace_postgresql import read as read_page
from .test_response_dashboard_postgresql import site_mode
from .test_response_metrics_postgresql import (
    dispatch_all,
    funnel,  # noqa: F401
    live_login,
    open_form,
    prepare_all,
    progress_to,
    read,
    respond,
)

pytestmark = pytest.mark.django_db(transaction=True)

BLANK_MAILING, ENVELOPE_ZERO = 11, 12


@pytest.fixture
def quality_funnel(monkeypatch, request):
    """The funnel campaign with two Families' ParishSoft data to check."""
    original = metrics_tests.funnel_source

    def source():
        """The funnel's source with a blank mailing name and an envelope 0."""
        data = original()
        # The corpus has no mailing names; give every Family one but one.
        for duid, family in data.families.items():
            data.families[duid] = dict(family, mailingName=f"Household {duid}")
        # The blank-mailing Family also has an envelope number to search by.
        data.families[BLANK_MAILING] = dict(
            data.families[BLANK_MAILING], mailingName="  ", envelopeNumber=4711
        )
        data.families[ENVELOPE_ZERO] = dict(
            data.families[ENVELOPE_ZERO], envelopeNumber=0
        )
        return data

    monkeypatch.setattr(metrics_tests, "funnel_source", source)
    return request.getfixturevalue("funnel")


# The statement response_metrics ran inline before migration 0050, verbatim:
# the function must return exactly its rows.
LEGACY = """
WITH lifetime AS (
    SELECT e.created_at AS started_at,
        coalesce(e.invalidated_at, 'infinity'::timestamptz) AS ended_at
    FROM stewardship_rehearsal_epoch e WHERE e.id=%(epoch)s
    UNION ALL
    SELECT '-infinity'::timestamptz, 'infinity'::timestamptz
    WHERE %(epoch)s::uuid IS NULL
), invited AS (
    SELECT m.family_id, min(m.finished_at) AS at
    FROM stewardship_outbox_message m
    WHERE m.campaign_id=%(campaign)s AND m.purpose='initial'
      AND m.mode=%(mail_mode)s
      AND m.rehearsal_epoch_id IS NOT DISTINCT FROM %(epoch)s
      AND m.state='delivered' AND m.finished_at<=%(as_of)s
    GROUP BY m.family_id
), skipped AS (
    SELECT DISTINCT o.target
    FROM stewardship_schedule_definition d
    JOIN stewardship_schedule_occurrence o ON o.definition_id=d.id
    JOIN stewardship_occurrence_transition t ON t.occurrence_id=o.id
    JOIN lifetime l ON t.created_at>=l.started_at AND t.created_at<l.ended_at
    WHERE d.campaign_id=%(campaign)s AND d.kind='initial'
      AND o.mode=%(mail_mode)s
      AND t.after_state='skipped' AND t.reason='family_responded'
      AND t.created_at<=%(as_of)s
), responded AS (
    SELECT s.family_id, min(s.submitted_at) AS at, count(*) AS submissions,
        max(s.submitted_at) AS last_at
    FROM stewardship_submission s
    WHERE s.campaign_id=%(campaign)s AND s.mode=%(response_mode)s
      AND s.rehearsal_epoch_id IS NOT DISTINCT FROM %(epoch)s
      AND s.submitted_at<=%(as_of)s
    GROUP BY s.family_id
)
SELECT f.id, f.family_duid, i.at, k.target IS NOT NULL,
    CASE WHEN e.first_link_at<=%(as_of)s THEN e.first_link_at END,
    CASE WHEN e.first_form_at<=%(as_of)s THEN e.first_form_at END,
    CASE WHEN e.first_progress_at<=%(as_of)s THEN e.first_progress_at END,
    r.at, coalesce(r.submissions, 0), r.last_at
FROM stewardship_family_campaign f
LEFT JOIN invited i ON i.family_id=f.id
LEFT JOIN skipped k ON k.target='family:'||f.id::text
LEFT JOIN stewardship_family_engagement e ON e.family_id=f.id
    AND e.mode=%(response_mode)s
    AND e.rehearsal_epoch_id IS NOT DISTINCT FROM %(epoch)s
LEFT JOIN responded r ON r.family_id=f.id
WHERE f.campaign_id=%(campaign)s
ORDER BY f.family_duid, f.id
"""
FUNCTION = (
    "SELECT * FROM stewardship_family_response_v1(%(campaign)s, %(mode)s, "
    "%(epoch)s, %(as_of)s) ORDER BY family_duid, family_id"
)


def parity(harness, as_of, mode="production", epoch=None):
    """The function's rows and the legacy statement's, read as the web login."""
    values = {
        "campaign": harness.campaign.pk,
        "mode": mode,
        "epoch": epoch,
        "as_of": as_of,
        "response_mode": MODES[mode][0],
        "mail_mode": MODES[mode][1],
    }
    with (
        task_login(ServiceRole.WEB, exact=True),
        read_transaction(),
        connection.cursor() as cursor,
    ):
        cursor.execute(LEGACY, values)
        legacy = cursor.fetchall()
        cursor.execute(FUNCTION, values)
        installed = cursor.fetchall()
    return legacy, installed


def duids(report):
    """The listed Family DUIDs, in the page's order."""
    return [row["family_duid"] for row in report["rows"]]


def legacy_parameters(response):
    """Parameters as the release before v2 built them, with its yes or no.

    No data check, response columns, mode or epoch: an application rolled
    back to that release still captures exports through v2 (#933 M2).
    """
    return {
        "filters": {
            "search": "",
            "reason": "any",
            "phone": "any",
            "response": response,
            "sort": "duid",
            "reach": "any",
        },
        "postal": False,
        "exact": False,
        "family_id": None,
    }


def legacy_duids(harness, response):
    """The DUIDs v2 lists for the earlier release's yes or no, as the web login."""
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            DIRECTORY,
            (harness.campaign.pk, json.dumps(legacy_parameters(response)), None),
        )
        return duids(json.loads(cursor.fetchone()[0]))


def test_directory_response_filters_follow_the_dashboard_rows(
    quality_funnel,  # noqa: F811
    monkeypatch,
    google,
):
    """Every Response choice lists the dashboard's Families, as the lists did."""
    harness, epoch = quality_funnel
    families = {
        duid: pk
        for duid, pk in FamilyCampaign.objects.values_list("family_duid", "pk")
        if duid in metrics_tests.EVERYONE
    }
    initial = ScheduleDefinition.objects.get(kind="initial")
    due = initial.current_revision.due_at

    # Testing: the rehearsal Family opens its form and submits; the function
    # reads it for that epoch only, exactly as the inline statement did.
    open_form(harness)
    respond(harness)
    testing = parity(harness, database_now(), "testing", epoch)
    assert testing[0] == testing[1] and any(row[7] for row in testing[1])
    # Another epoch sees none of it, in both.
    legacy, installed = parity(harness, database_now(), "testing", uuid4())
    assert legacy == installed and installed
    assert all(
        row[2:] == (None, False, None, None, None, None, 0, None) for row in installed
    )
    # Production saw nothing yet, in both.
    legacy, installed = parity(harness, database_now())
    assert legacy == installed and not any(row[7] for row in installed)

    # Production, through the real paths (see the module docstring).
    harness = activate_response_service(harness)
    complete_empty_catchup(harness.campaign, uuid4())
    with campaign_clock(due):
        messages = prepare_all(harness, "production")
    early = live_login(harness, 14)
    open_form(early)
    respond(early)
    before_dispatch = database_now()
    dispatch_all(harness, messages, families, due)
    open_form(harness)
    progress_to(harness, "ministry")
    second = live_login(harness, 11)
    open_form(second)
    respond(second)
    respond(live_login(harness, 11))
    live_login(harness, 12)
    settled = database_now()

    # The function is the inline statement, now and at earlier cutoffs.
    for as_of in (before_dispatch, settled):
        legacy, installed = parity(harness, as_of)
        assert legacy == installed and len(installed) == 6
    metrics = read(harness, settled)
    # The response presets' lengths (the dashboard's former panel showed them).
    assert list_counts(metrics.families) == {
        "submitted": 2,
        "started": 1,
        "not-opened": 2,
        "more-than-once": 1,
    }
    assert metrics.stage("submitted") == 2 and metrics.submitted_again == 1

    # Each Response choice lists what the removed response list of the same
    # rule listed (#933), so its count equals the dashboard's figure; nothing
    # else changes the rows.
    expected = {
        "submitted": {11, 14},
        "more-than-once": {11},
        "started": {1},
        "progressed": {1},
        "opened-only": set(),
        "never-opened": {12, 13},
        "link-followed": {12},
        "link-not-followed": {13},
    }
    for response in RESPONSES:
        report = page(harness, response=response)
        if response in expected:
            assert set(duids(report)) == expected[response], response
            assert report["total"] == len(expected[response])
        assert report["metadata"]["counted_at"] is not None
    # No invitation delivered: active with a campaign record, no delivered invitation,
    # form never opened. Family 14 submitted (so opened) and Family 2 is not active,
    # so none here. Not submitted is every active Family without a submission, and
    # Started, Invited never opened and No invitation delivered split it with no
    # overlap.
    assert page(harness, response="not-invited")["total"] == 0
    assert set(duids(page(harness, response="not-submitted"))) == {1, 12, 13}
    assert expected["started"] | expected["never-opened"] == {1, 12, 13}
    assert not expected["started"] & expected["never-opened"]
    # The earlier release's yes and no still select (M2), as Submitted and
    # Not submitted over the active Families.
    assert legacy_duids(harness, "yes") == [11, 14]
    assert legacy_duids(harness, "no") == [1, 12, 13]
    assert page(harness)["metadata"]["counted_at"] is None
    assert page(harness)["total"] == 5
    list_links_open_the_directory(harness, google)

    # The response columns carry the funnel instants and sort both ways,
    # missing values last; the default order is still by name.
    report = page(harness, response="submitted", responses="yes", sort="submitted")
    assert duids(report) == [14, 11]
    first = {row["family_duid"]: row for row in report["rows"]}
    assert first[11]["submissions"] == 2 and first[14]["submissions"] == 1
    assert first[11]["submitted_at"] < first[11]["last_submitted_at"]
    assert first[14]["invited_at"] is None and first[11]["invited_at"]
    assert duids(
        page(harness, response="submitted", responses="yes", sort="submitted_desc")
    ) == [11, 14]
    assert duids(
        page(harness, response="submitted", responses="yes", sort="submissions_desc")
    ) == [11, 14]
    everyone = page(harness, responses="yes", sort="invited")
    assert duids(everyone)[-1] == 14  # never invited: last either way
    assert duids(page(harness, responses="yes", sort="invited_desc"))[-1] == 14
    assert everyone["metadata"]["counted_at"] is not None
    # A response column orders the rows only while it is shown: with the
    # columns off, or a column the choice does not show, it is by name.
    assert page(harness, sort="invited_desc")["metadata"]["counted_at"] is None
    by_name = duids(page(harness))
    assert duids(page(harness, sort="invited_desc")) == by_name
    hidden = page(harness, response="submitted", responses="yes", sort="invited_desc")
    assert duids(hidden) == duids(page(harness, response="submitted"))

    # ParishSoft data to check: the launch-day problems, active Families only.
    assert duids(page(harness, check="mailing-name")) == [BLANK_MAILING]
    assert duids(page(harness, check="envelope")) == [ENVELOPE_ZERO]
    assert set(duids(page(harness, check="anything"))) == {
        BLANK_MAILING,
        ENVELOPE_ZERO,
    }
    combined = page(harness, check="anything", response="never-opened")
    assert duids(combined) == [ENVELOPE_ZERO]

    # An export captures the same selection through v2, with the response
    # instants, and keeps the envelope number for the code list.
    actor = user("admin@example.org").pk
    query = DirectoryQuery(response="never-opened", responses="yes", sort="duid")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        request = create_directory_export(
            harness.service.store,
            actor,
            campaign_id=harness.campaign.pk,
            query=query,
            postal=False,
            mac=harness.rings.mac,
            format="csv",
            browser_timezone="UTC",
            request_key=uuid4(),
        )
        captured = DirectoryExportSnapshot.objects.get(pk=request.directory_snapshot_id)
    assert captured.row_count == 2 and captured.parameters["responses"] is True
    assert [row["family_duid"] for row in captured.document["rows"]] == [12, 13]
    assert captured.document["metadata"]["counted_at"]
    by_duid = {row["family_duid"]: row for row in captured.document["rows"]}
    assert by_duid[12]["link_at"] and by_duid[13]["link_at"] is None
    assert by_duid[12]["envelope"] == "0" and by_duid[12]["address"] == {}

    # The previous release's application, restored after this migration,
    # still captures its yes and no through the replaced trigger (M2).
    for response, expected_rows in (("yes", [11, 14]), ("no", [1, 12, 13])):
        monkeypatch.setattr(
            directory_exports,
            "selection_parameters",
            lambda *args, response=response, **kwargs: legacy_parameters(response),
        )
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            request = create_directory_export(
                harness.service.store,
                actor,
                campaign_id=harness.campaign.pk,
                query=DirectoryQuery(),
                postal=False,
                mac=harness.rings.mac,
                format="csv",
                browser_timezone="UTC",
                request_key=uuid4(),
            )
            legacy = DirectoryExportSnapshot.objects.get(
                pk=request.directory_snapshot_id
            )
        rows = [row["family_duid"] for row in legacy.document["rows"]]
        assert rows == expected_rows, response

    # A Family the current data no longer has: a Response list still lists
    # it (marked), so the count stays the dashboard's; Any does not.
    data = metrics_tests.funnel_source()
    del data.families[11]
    del data.members[111]
    snapshot, claim = prepare(data)
    # The activation dated eligibility by the pinned campaign clock; the
    # refresh comes after it, as it would in Production.
    with campaign_clock(database_now() + timedelta(days=1)):
        promote(snapshot, claim, harness.campaign, harness.rings)
    submitted = page(harness, response="submitted", responses="yes")
    assert set(duids(submitted)) == {11, 14} and submitted["total"] == 2
    gone = next(row for row in submitted["rows"] if row["family_duid"] == 11)
    assert gone["active"] is False and gone["reason"] == "inactive"
    assert gone["family_name"] is None and gone["display_name"]
    # Its email availability says what its name cell says (#1216).
    assert gone["display_name"] == gone["reason_label"] == "Not in ParishSoft"
    assert not gone["email_deliverable"] and not gone["mailable"]
    assert gone["submissions"] == 2
    assert 11 not in duids(page(harness))
    assert page(harness)["active_total"] == 4
    # The active-only choices leave it out: the earlier yes, Not submitted.
    assert legacy_duids(harness, "yes") == [14]
    assert 11 not in duids(page(harness, response="not-submitted"))
    # Campaign mail reaches an inactive Family neither way.
    assert duids(page(harness, response="submitted", reach="neither")) == [11]
    assert page(harness, response="submitted", reach="email")["total"] <= 1

    # An active Family with no campaign record: ParishSoft lists it, but the
    # source refresh has not given it a Family code for this campaign (the
    # promotion here skips the campaign's reconcile), so no invitation could
    # be sent. Not submitted lists it, as the old Not yet responded did. No
    # invitation delivered is a response status, not a postal list, and
    # leaves it out (#951).
    data.families[30] = dict(
        data.families[1], familyDUID=30, familyID=130, lastName="Family30"
    )
    data.members[130] = dict(
        data.members[3], memberDUID=130, familyDUID=30, firstName="Head30"
    )
    snapshot, claim = prepare(data)
    with work_transaction():
        promote_snapshot(snapshot.pk, claim, admit=permit, reconcile=lambda _: True)
    release_source(claim)
    assert not FamilyCampaign.objects.filter(
        campaign_id=harness.campaign.pk, family_duid=30
    ).exists()
    pending = page(harness, response="not-submitted")
    unrecorded = next(row for row in pending["rows"] if row["family_duid"] == 30)
    assert unrecorded["family_id"] is None and unrecorded["active"] is True
    assert 30 not in duids(page(harness, response="not-invited"))
    assert page(harness, response="not-invited")["total"] == 0


def list_links_open_the_directory(harness, google):
    """Each list's Production link preset opens a matching directory page.

    Each list of Families is a directory link preset in a GET (#933; the
    Response dashboard's Lists of Families panel linked them until #1537),
    for an Administrator and for Staff, and the page it opens counts the
    Families the funnel's list does (``list_counts``); the data-check link
    (no length there) lists the two problems. Each page's
    data-page-address is its own link. A preset with a value outside its
    vocabulary, repeated, or with search text is still refused; a valid sort
    of a column the link does not show opens the page in name order.
    """
    directory = reverse("admin:family_directory")
    # In Production mode the page reads the live responses (#2324); the
    # fixture's rehearsal would otherwise be shown.
    site_mode("production")
    browser, _ = signed_in()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        links = follow_list_links(browser, harness.campaign.pk)
        for refused in (
            "?response=maybe",
            "?response=submitted&search=x",
            "?response=submitted&response=submitted",
            "?page=2",
        ):
            response = read_page(browser, directory + refused)[0]
            assert response.status_code == 400, refused
        response, body = read_page(browser, directory + "?sort=submitted_desc")
        assert response.status_code == 200
        assert f'href="{directory}" data-page-address'.encode() in body
    # Staff (FAMILY_CODES and CAMPAIGN_REPORT) follow the same links.
    store = harness.service.store
    staff = address("staff@example.org", roles=("staff",))
    patch = [{"operation": "add", "section": "login_rules", **staff}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    google[0].update(email="staff@example.org", sub="synthetic-staff")
    browser, login = signed_in()
    assert login.status_code == 302
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        assert follow_list_links(browser, harness.campaign.pk) == links


# The funnel rows (``response_metrics.FamilyResponse``) each list preset
# should select, by key: the oracle for the lengths the directory pages
# show. The data-quality list, chosen by the ParishSoft data rather than by
# the funnel, has none.
LIST_SELECTIONS = {
    "submitted": lambda family: family.submitted_at is not None,
    "started": lambda family: (
        family.form_opened_at is not None and family.submitted_at is None
    ),
    "not-opened": lambda family: (
        family.invited_at is not None and family.form_opened_at is None
    ),
    "more-than-once": lambda family: family.submissions > 1,
}


def list_counts(families):
    """How many of ``families`` each funnel-chosen list holds, by key."""
    return {
        key: sum(1 for family in families if selects(family))
        for key, selects in LIST_SELECTIONS.items()
    }


def list_links(campaign_id, mode="production"):
    """Each list's directory link (escaped, as a page draws it) and length.

    The lengths are the funnel lists' of ``mode`` (``list_counts``); the
    data-quality list has none. No link carries a mode: the site's mode
    decides (#2324).
    """
    directory = reverse("admin:family_directory")
    counts = list_counts(read_metrics(campaign_id, mode).families)
    return [
        (
            html.escape(directory + "?" + urlencode(preset)),
            str(counts[key]) if key in counts else "",
        )
        for key, preset in RESPONSE_LIST_PRESETS.items()
    ]


def follow_list_links(browser, campaign_id):
    """Follow each list's Production link; return the (link, count) pairs."""
    directory = reverse("admin:family_directory")
    links = list_links(campaign_id)
    assert [count for _, count in links] == ["2", "1", "2", "1", ""]
    for href, count in links:
        assert html.unescape(href).startswith(directory + "?")
        response, body = read_page(browser, html.unescape(href))
        assert response.status_code == 200, href
        assert f"Matching Families: {count or 2}.".encode() in body, href
        # The address bar's replacement is the link itself (#536).
        assert f'href="{href}" data-page-address'.encode() in body, href
    return links


def test_directory_testing_mode_reads_the_rehearsal(
    quality_funnel,  # noqa: F811
    google,
    monkeypatch,
):
    """In Testing mode the directory reads one rehearsal, never both (#933,
    #2324): the site's mode decides, with no switch and no mode in any
    address.

    During the rehearsal each list's link opens the directory with the
    Testing list's length for an Administrator; the page is labelled,
    leaves out the Production-only Responded column and audits the mode. A
    mode in a link or form is refused (400). An export queued in Testing
    pins the rehearsal epoch and records the mode. Staff see the
    rehearsal's responses in Testing mode too (#3151); without the Family
    pledges designation their code export is refused, as in Production.
    """
    harness, epoch = quality_funnel
    open_form(harness)
    respond(harness)
    testing = parity(harness, database_now(), "testing", epoch)[1]
    submitted = {row[1] for row in testing if row[7]}
    assert submitted
    # The selection: Testing lists the rehearsal's submission; Production none.
    report = page(harness, response="submitted", mode="testing")
    assert set(duids(report)) == submitted
    assert report["metadata"]["report_mode"] == "testing"
    assert page(harness, response="submitted")["total"] == 0

    site_mode("testing")
    directory = reverse("admin:family_directory")
    browser, _ = signed_in()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        links = list_links(harness.campaign.pk, "testing")
        assert len(links) == 5
        for href, count in links:
            href = html.unescape(href)
            assert href.startswith(directory + "?") and "mode=" not in href
            response, body = read_page(browser, href)
            assert response.status_code == 200, href
            assert f"Matching Families: {count or 2}.".encode() in body, href
            assert b"data-testing-responses" in body
            assert b'data-sort-column="responded"' not in body
            assert b'id="directory-mode"' not in body
            assert f'href="{html.escape(href)}" data-page-address'.encode() in body
        # An old link's or form's mode is refused, whatever its value.
        for refused in (
            read_page(browser, directory + "?response=submitted&mode=testing"),
            search(browser, directory, {"response": "submitted", "mode": "production"}),
        ):
            assert refused[0].status_code == 400
    modes = sorted(
        context["report_mode"]
        for context in AuditContext.objects.filter(
            event__event_type="family_directory_viewed",
            context__outcome="succeeded",
        ).values_list("context", flat=True)
    )
    assert modes == ["testing"] * 5

    # The page's export form names the mode and the rehearsal the page read;
    # the view queues it, and refuses (409, nothing made) a rehearsal that
    # is not the active one.
    export = reverse("admin:family_directory_export")
    query = DirectoryQuery(response="submitted", mode="testing")
    sent = {key: value for key, value in query.form_values().items() if key != "mode"}
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        body = search(browser, directory, sent)[1].decode()
        shown = re.search(r'name="rehearsal" value="([^"]+)"', body).group(1)
        assert shown == str(epoch)
        assert '<input type="hidden" name="mode" value="testing">' in body
        fields = query.form_values() | dict(
            format="csv", browser_timezone="UTC", request_key=str(uuid4())
        )
        before = ExportRequest.objects.count()
        for refused, status in (
            ({"rehearsal": str(uuid4())}, 409),
            ({}, 400),  # a Testing form always names its rehearsal
        ):
            response = post(browser, export, fields | refused)
            assert response.status_code == status, refused
        assert (
            b"no longer active"
            in post(browser, export, fields | {"rehearsal": str(uuid4())}).content
        )
        assert ExportRequest.objects.count() == before
        response = post(browser, export, fields | {"rehearsal": shown})
        assert response.status_code == 302
        queued = ExportRequest.objects.get(request_key=fields["request_key"])
        assert queued.parameters["epoch"] == shown

    # A Testing export pins the rehearsal and says so in its audit.
    actor = user("admin@example.org").pk
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        request = create_directory_export(
            harness.service.store,
            actor,
            campaign_id=harness.campaign.pk,
            query=DirectoryQuery(response="submitted", mode="testing"),
            postal=False,
            mac=harness.rings.mac,
            format="csv",
            browser_timezone="UTC",
            request_key=uuid4(),
        )
        captured = DirectoryExportSnapshot.objects.get(pk=request.directory_snapshot_id)
    assert captured.parameters["mode"] == "testing"
    assert captured.parameters["epoch"] == str(epoch)
    assert captured.document["metadata"]["report_mode"] == "testing"
    assert {row["family_duid"] for row in captured.document["rows"]} == submitted
    requested = AuditContext.objects.get(
        event__event_type="export_requested", event__subject_id=request.pk
    )
    assert requested.context["report_mode"] == "testing"

    # Staff see the rehearsal's responses in Testing mode too (#3151;
    # Administrators only before, #933), as an Administrator does.
    store = harness.service.store
    staff = address("staff@example.org", roles=("staff",))
    patch = [{"operation": "add", "section": "login_rules", **staff}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    google[0].update(email="staff@example.org", sub="synthetic-staff")
    browser, login = signed_in()
    assert login.status_code == 302
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read_page(browser, directory)
        assert response.status_code == 200
        assert b"data-testing-responses" in body
        assert b'data-sort-column="responded"' not in body
        assert b'id="directory-mode"' not in body

    # A load that read Testing before its read guard and finds the site out
    # of Testing inside it (go-live holds the campaign's lock meanwhile) is
    # the page's "no rehearsal" answer, never the access refusal (#3151
    # review).
    shown = directory_views.shown_mode
    monkeypatch.setattr(directory_views, "shown_mode", lambda campaign: "testing")
    site_mode("production")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read_page(browser, directory)
    assert response.status_code == 409
    assert b"That Testing rehearsal is no longer active" in body
    assert b"Access unavailable" not in body
    site_mode("testing")
    monkeypatch.setattr(directory_views, "shown_mode", shown)

    # Exporting the codes needs the Family pledges designation (#3018),
    # whatever the mode: a Staff member without it is refused, and an
    # Administrator who became such a Staff member can no longer retry
    # theirs (authorize, before any other check), as for downloading it.
    second = address("second@example.org")
    patch = [{"operation": "add", "section": "login_rules", **second}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    requester = user("second@example.org").pk
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        theirs = create_directory_export(
            store,
            requester,
            campaign_id=harness.campaign.pk,
            query=DirectoryQuery(mode="testing"),
            postal=False,
            mac=harness.rings.mac,
            format="csv",
            browser_timezone="UTC",
            request_key=uuid4(),
        )
    demoted = address("second@example.org", roles=("staff",))
    # Removed, then added back as Staff: one patch may not name an address
    # twice.
    patch = [{"operation": "remove", "section": "login_rules", "id": second["id"]}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    patch = [{"operation": "add", "section": "login_rules", **demoted}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(PermissionError),
    ):
        retry_export(store, requester, theirs.pk, request_key=uuid4())
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(PermissionError),
    ):
        create_directory_export(
            store,
            user("staff@example.org").pk,
            campaign_id=harness.campaign.pk,
            query=DirectoryQuery(mode="testing"),
            postal=False,
            mac=harness.rings.mac,
            format="csv",
            browser_timezone="UTC",
            request_key=uuid4(),
        )


def test_a_file_says_whether_staff_entered_the_response(funnel, google):  # noqa: F811
    """The file's Entered by Staff is the mark of the page (#4326).

    The latest live response counts: Family 1 answered itself, Family 11 did
    after Staff had, and Staff did after Family 14 had. The others have none.
    A response after the capture changes a file made later in nothing. Read as
    the export worker's own login, which needs its column grant for it.
    """
    harness = activate_response_service(funnel[0])
    complete_empty_catchup(harness.campaign, uuid4())
    site_mode("production")
    actor = user("admin@example.org").pk

    def answer(duid, *, staff):
        """One more live response of a Family, by itself or by Staff."""
        respond(live_login(harness, duid))
        if staff:
            latest = Submission.objects.filter(mode="live", family__family_duid=duid)
            staff_entered(latest.latest("campaign_sequence").pk, actor)

    answer(1, staff=False)
    answer(11, staff=True)
    answer(11, staff=False)
    answer(14, staff=False)
    answer(14, staff=True)

    browser, _ = signed_in()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        body = read_page(browser, reverse("admin:family_directory"))[1].decode()
        requests = {
            postal: create_directory_export(
                harness.service.store,
                actor,
                campaign_id=harness.campaign.pk,
                query=DirectoryQuery(sort="duid"),
                postal=postal,
                mac=harness.rings.mac,
                format="csv",
                browser_timezone="UTC",
                request_key=uuid4(),
            ).pk
            for postal in (False, True)
        }
    assert body.count("(entered by Staff)") == 1

    def document(postal=False):
        """The file's content, as the export worker loads it."""
        with (
            task_login(ServiceRole.WORKER, exact=True, reconnect=True),
            transaction.atomic(),
        ):
            request = ExportRequest.objects.get(pk=requests[postal])
            return load_document(request, general=harness.rings.general)

    def marks(found):
        """Each Family's cell, by DUID."""
        duid, mark = map(found.headings.index, ("Family DUID", "Entered by Staff"))
        return {row[duid]: row[mark] for row in found.rows}

    expected = {"1": "No", "11": "No", "12": "", "13": "", "14": "Yes"}
    assert marks(document()) == expected
    answer(14, staff=False)
    answer(12, staff=True)
    assert marks(document()) == expected
    assert "Entered by Staff" not in document(postal=True).headings


@pytest.mark.parametrize("mode", ["testing", "production"])
def test_a_download_has_the_response_dates_of_the_page(
    mode,
    funnel,  # noqa: F811
    google,
    tmp_path,
    settings,
    monkeypatch,
):
    """Every format holds each response date the page shows (#4314).

    The whole path of a real download: the page's form, the worker and the
    guarded download. The file's times are in the browser's zone: CSV as ISO
    text with the offset, XLSX as native dates, PDF in the parish's format.
    """
    harness, _ = funnel
    if mode == "production":
        harness = activate_response_service(harness)
        complete_empty_catchup(harness.campaign, uuid4())
    families = {
        duid: pk
        for duid, pk in FamilyCampaign.objects.values_list("family_duid", "pk")
        if duid in metrics_tests.EVERYONE
    }
    due = ScheduleDefinition.objects.get(kind="initial").current_revision.due_at
    with campaign_clock(due):
        messages = prepare_all(harness, mode)
    dispatch_all(harness, messages, families, due)
    open_form(harness)
    respond(harness)
    site_mode(mode)
    zone = ZoneInfo("Asia/Tokyo")
    columns = {
        "Invitation delivered": "invited_at",
        "Form opened": "form_opened_at",
        "First submitted": "submitted_at",
    }
    shown = {
        str(row["family_duid"]): [
            row[field] and row[field].astimezone(zone) for field in columns.values()
        ]
        for row in page(harness, responses="yes", mode=mode)["rows"]
    }
    # Family 1 reached every stage; the others were only invited.
    assert len(shown) == 5 and all(shown["1"])
    assert all(
        dates[0] and not any(dates[1:]) for key, dates in shown.items() if key != "1"
    )

    root = tmp_path / "directory-reports"
    root.mkdir(mode=0o700)
    settings.STEWARDSHIP_REPORTS_ROOT = root
    settings.STEWARDSHIP_DOWNLOAD_POOL = DownloadPool(ReadLimits(process_pool_size=1))
    drawn = []
    draw_text = pdf_design.Canvas.text

    def record(canvas, x, y, value, *args, **kwargs):
        """Keep each text the PDF draws."""
        drawn.append(value)
        return draw_text(canvas, x, y, value, *args, **kwargs)

    monkeypatch.setattr(pdf_design.Canvas, "text", record)
    browser, _ = signed_in()

    def download(format):
        """Queue the page's export, let the worker make it, and download it."""
        fields = DirectoryQuery(responses="yes", mode=mode).form_values() | dict(
            format=format, browser_timezone=zone.key, request_key=str(uuid4())
        )
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            if mode == "testing":
                body = read_page(browser, reverse("admin:family_directory"))[1]
                found = re.search(r'name="rehearsal" value="([^"]+)"', body.decode())
                fields["rehearsal"] = found.group(1)
            queued = post(browser, reverse("admin:family_directory_export"), fields)
        assert queued.status_code == 302
        request = ExportRequest.objects.get(request_key=fields["request_key"])
        handler = export_handler(
            store=harness.service.store, root=root, general=harness.rings.general
        )
        with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
            assert execute_hint(
                request.task_id,
                queue=WorkQueue.GENERAL,
                worker_id=uuid4(),
                handlers={TASK_TYPE: handler},
            )
        with restricted_download_pool(settings):
            response, body = search(
                browser, export_action(queued["Location"], "download"), {}
            )
        assert response.status_code == 200
        return body

    def cells(rows):
        """Each Family's date cells of a file's table, by DUID."""
        headings, *rows = rows
        places = [headings.index(name) for name in columns]
        key = headings.index("Family DUID")
        return {str(row[key]): [row[place] for place in places] for row in rows}

    text = download("csv").decode("utf-8-sig")
    # The mark of a live response (#4326), which a rehearsal's isn't.
    assert ("Entered by Staff" in text) is (mode == "production")
    assert cells(list(csv.reader(io.StringIO(text)))) == {
        duid: [
            value.isoformat(sep=" ", timespec="seconds") if value else ""
            for value in values
        ]
        for duid, values in shown.items()
    }

    book = load_workbook(io.BytesIO(download("xlsx")))
    found = cells(list(book.worksheets[0].iter_rows(values_only=True)))
    assert found.keys() == shown.keys()
    for duid, values in shown.items():
        for cell, value in zip(found[duid], values, strict=True):
            # Excel's serial number keeps milliseconds.
            assert (cell is None) == (value is None)
            assert value is None or abs(cell - value.replace(tzinfo=None)) < timedelta(
                seconds=1
            )

    drawn.clear()
    assert download("pdf").startswith(b"%PDF")
    # A cell may wrap, so compare without the spaces and line breaks.
    printed = "".join("".join(drawn).split())
    expected = Counter(
        "".join(display_text(value, compact=True).split())
        for values in shown.values()
        for value in values
        if value
    )
    for text, times in expected.items():
        assert printed.count(text) >= times, text


@pytest.mark.parametrize(
    "change",
    [
        {"filters": {"response": "Submitted"}},
        {"filters": {"response": "maybe"}},
        {"filters": {"check": "blank"}},
        {"filters": {"check": 1}},
        {"filters": {"sort": "-submitted"}},
        {"responses": "yes"},
        {"mode": "live"},
        {"mode": None},
        {"mode": "testing"},
        {"epoch": str(uuid4())},
        {"mode": "testing", "epoch": "not-a-uuid"},
        {"extra": True},
    ],
)
def test_the_selection_refuses_unknown_choices(change):
    """v2's closed vocabulary: unknown choices fail before anything is read."""
    parameters = {
        "filters": {
            "search": "",
            "reason": "any",
            "phone": "any",
            "response": "any",
            "sort": "name",
        },
        "postal": False,
        "exact": False,
        "family_id": None,
    }
    for key, value in change.items():
        if key == "filters":
            parameters["filters"] |= value
        else:
            parameters[key] = value
    with (
        task_login(ServiceRole.WEB, exact=True),
        connection.cursor() as cursor,
        pytest.raises(DatabaseError, match="Invalid directory report parameters"),
        transaction.atomic(),
    ):
        cursor.execute(DIRECTORY, (uuid4(), json.dumps(parameters), 1))


@pytest.mark.parametrize(
    "mode, epoch",
    [("live", None), ("production", uuid4()), ("testing", None), (None, None)],
)
def test_the_funnel_refuses_a_mode_that_does_not_fit(mode, epoch):
    """A Testing read names its epoch; Production has none; nothing else."""
    with (
        task_login(ServiceRole.WEB, exact=True),
        connection.cursor() as cursor,
        pytest.raises(DatabaseError, match="Invalid response funnel parameters"),
        transaction.atomic(),
    ):
        cursor.execute(
            "SELECT * FROM stewardship_family_response_v1(%s, %s, %s, now())",
            (uuid4(), mode, epoch),
        )


@pytest.mark.parametrize("role", [ServiceRole.WEB, ServiceRole.WORKER])
def test_web_and_worker_logins_may_read_the_funnel(role):
    """The pages (web) and the daily digest (worker) both read the function.

    Both are invoker functions, so each login also needs the tables the
    funnel reads; an unknown campaign reads no rows rather than failing.
    """
    with task_login(role, exact=True), connection.cursor() as cursor:
        cursor.execute(
            "SELECT has_function_privilege(current_user, "
            "'stewardship_family_response_v1(uuid,text,uuid,timestamptz)', "
            "'EXECUTE'), has_function_privilege(current_user, "
            "'stewardship_directory_report_v2(uuid,jsonb,integer)', 'EXECUTE')"
        )
        assert cursor.fetchone() == (True, True)
        cursor.execute(
            "SELECT count(*) FROM stewardship_family_response_v1"
            "(%s, 'production', NULL, now())",
            (uuid4(),),
        )
        assert cursor.fetchone() == (0,)


def test_the_funnel_runs_only_when_a_choice_needs_it(response_service):
    """No Response filter, column or order: the directory never reads it.

    Counted by PostgreSQL's per-transaction function statistics, so the
    one-time filter inside the installed selection is what is measured.
    """
    harness = response_service

    def calls(query):
        """How many times one directory read ran the funnel function."""
        parameters = selection_parameters(
            harness.campaign.pk, query, postal=False, mac=None
        )
        counted = (
            "SELECT coalesce(sum(calls), 0) FROM pg_stat_xact_user_functions "
            "WHERE funcname='stewardship_family_response_v1'"
        )
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL track_functions = 'all'")
            # Pending statistics can outlive a transaction until they are
            # flushed, so count the difference this read makes.
            cursor.execute(counted)
            before = cursor.fetchone()[0]
            cursor.execute(DIRECTORY, (harness.campaign.pk, json.dumps(parameters), 1))
            assert json.loads(cursor.fetchone()[0])["active_total"] >= 1
            cursor.execute(counted)
            return cursor.fetchone()[0] - before

    assert calls(DirectoryQuery()) == 0
    assert calls(DirectoryQuery(check="anything", reach="email")) == 0
    assert calls(DirectoryQuery(responses="yes")) == 1
    # A hidden response column's order falls back to the name order.
    assert calls(DirectoryQuery(sort="submitted_desc")) == 0
    assert calls(DirectoryQuery(responses="yes", sort="submitted_desc")) == 1
    assert calls(DirectoryQuery(response="never-opened")) == 1
