"""Answers to your questions under the real web login (#1063).

In Testing the page lists the rehearsal's answers, a second Submit replaces the first,
and a choice the parish removed reads "A choice since removed"; live, only the live
answers. One statement reads every Family's answers, whatever their number. The
downloads hold what the page's filters list, on the restricted web login. A Ministry
leader is refused both. The audit names the count and the snapshot, never a question,
an answer or a filter, and neither do the logs. The Family's hub lists the answers too.
"""

import io
import re
from uuid import uuid4

import pytest
from django.db.models import F
from django.urls import reverse
from openpyxl import load_workbook

from parishkit.stewardship.audit.models import AuditContext, AuditEvent
from parishkit.stewardship.campaigns.models import FamilyCampaign
from parishkit.stewardship.reports.questions import read_answers
from parishkit.stewardship.reports.response_metrics import ResponseScope
from parishkit.stewardship.source.models import SourceCurrent
from parishkit.stewardship.source.snapshot_names import current_snapshot
from parishkit.stewardship.web import pdf_deadline

from ..family_pages_cases import THREE, asked, choice, tick, written
from ..policy_factory import address
from .auth_builders import signed_in, unguarded
from .campaign_builders import change
from .leader_builders import grant_role
from .response_builders import activate_response_service
from .test_export_views_postgresql import restricted_download_pool
from .test_family_questions_postgresql import answered, install
from .test_hub_streams_postgresql import as_web
from .test_information_followup_postgresql import search
from .test_report_workspace_postgresql import read as get
from .test_testing_review_cleanup_postgresql import live_submission

pytestmark = pytest.mark.django_db(transaction=True)

ROUTE = "/admin/reports/question-answers/"
EXPORT = ROUTE + "exports/"
SECRET = "Our own secret"
GIVEN = {"1": True, "2": 2, "3": SECRET}
FORM = {"question": "", "answer": "", "browser_timezone": "UTC"}


def staff_browser(harness, google):
    """A signed-in Staff member's browser."""
    grant_role(harness.service.store, "staff@example.org", "staff")
    google[0]["email"] = "staff@example.org"
    browser, login = signed_in()
    assert login.status_code == 302
    return browser


def answers_of(body):
    """Each listed row's question and answer, as the page draws them."""
    table = body.decode().split("<tbody>")[1].split("</tbody>")[0]
    cells = [
        re.sub(r"<[^>]+>", "", cell)
        for cell in re.findall(r"<td>(.*?)</td>", table, re.S)
    ]
    return list(zip(cells[::2], cells[1::2], strict=True))


def test_the_page_lists_the_latest_answers(response_service, google, caplog):
    """In Testing, then live. The menu entry comes with the first question."""
    harness = response_service
    browser = staff_browser(harness, google)
    link = f'href="{ROUTE}"'
    _, body = get(browser, reverse("admin:index"))
    assert link not in body.decode()
    response, body = get(browser, ROUTE)
    assert response.status_code == 200
    assert b"asks no questions of the parish" in body and b"<table" not in body
    install(harness, THREE)
    _, body = get(browser, ROUTE)
    assert b"No Family has submitted the form yet." in body
    assert link in body.decode()

    row = answered(harness, GIVEN)
    assert row.mode == "test"
    response, body = get(browser, ROUTE)
    assert response.status_code == 200 and response["Cache-Control"] == "no-store"
    assert b"data-testing-answers" in body
    assert answers_of(body) == [
        ("I want a visit", "Ticked"),
        ("How do you come to Mass?", "Way 2"),
        ("What should we ask?", SECRET),
    ]
    duid = FamilyCampaign.objects.get(pk=row.family_id).family_duid
    assert f">{duid}<" in body.decode()
    # A second Submit replaces the first.
    answered(harness, {"2": 1, "3": "Another"})
    _, body = get(browser, ROUTE)
    assert [answer for _question, answer in answers_of(body)] == [
        "Not ticked",
        "Way 1",
        "Another",
    ]
    # The choice goes, the text is reworded, the tick box goes and a question comes.
    install(
        harness,
        asked(choice(2, 2, 3), written(3, words="Who?"), written(4), last=4),
    )
    _, body = get(browser, ROUTE)
    assert answers_of(body) == [
        ("How do you come to Mass?", "A choice since removed"),
        ("Who?", "Another"),
        ("What should we ask?", "No answer"),
    ]
    _, body = get(browser, ROUTE + "?question=2&answer=2-removed")
    assert len(answers_of(body)) == 1
    # A question that went, in an address: everything.
    _, body = get(browser, ROUTE + "?question=1&answer=1-given")
    assert len(answers_of(body)) == 3
    for bad in ("?question=x", "?answer=Another", "?search=Another", "?sort=words"):
        assert get(browser, ROUTE + bad)[0].status_code == 400, bad

    harness = activate_response_service(harness)
    browser, login = signed_in()
    assert login.status_code == 302
    _, body = get(browser, ROUTE)
    assert b"data-testing-answers" not in body
    assert b"No Family has submitted the form yet." in body
    assert answered(harness, {"2": 3, "3": SECRET}).mode == "live"
    _, body = get(browser, ROUTE + "?answer=given")
    assert answers_of(body) == [("How do you come to Mass?", "Way 3"), ("Who?", SECRET)]

    events = AuditEvent.objects.filter(event_type="question_answers_viewed")
    contexts = [event.auditcontext.context for event in events]
    assert {frozenset(context) for context in contexts} <= {
        frozenset({"outcome", "count", "snapshot_id"}),
        frozenset({"outcome", "count", "snapshot_id", "report_mode"}),
    }
    assert contexts[-1]["count"] == 2
    assert contexts[-1]["snapshot_id"] == str(SourceCurrent.objects.get().snapshot_id)
    everything = str(list(AuditContext.objects.values_list("context", flat=True)))
    for words in (SECRET, "Another", "Who?", "Way 3"):
        assert words not in everything and words not in caplog.text


def test_one_statement_reads_every_familys_answers(response_service):
    """The same statements for one Family and for more: no query per row."""
    harness = response_service
    install(harness, asked(*(tick(number) for number in range(1, 11))))
    sent = answered(harness, {"1": True})
    families = FamilyCampaign.objects.filter(campaign=harness.campaign)
    assert families.count() == 2
    read = (read_answers, harness.campaign.pk, ResponseScope(harness.campaign.pk))
    seen = []
    for number, family in enumerate(families.order_by("family_duid"), 1):
        sent.campaign_sequence += 1
        with unguarded():
            live_submission(sent, family)
        (questions, rows), statements = as_web(*read, current_snapshot())
        assert len(questions) == 10 and len(rows) == 10 * number
        assert sum(not row["blank"] for row in rows) == number
        seen.append(statements)
    assert seen[0] == seen[1]


def test_the_downloads_hold_what_the_page_lists(
    response_service, google, settings, monkeypatch
):
    """CSV, XLSX and PDF, on the web login; a filter that no longer fits makes no
    file, and neither does a campaign without questions."""
    settings.STEWARDSHIP_DOWNLOAD_POOL = None  # restricted_download_pool sets it
    harness = response_service
    install(harness, THREE)
    browser = staff_browser(harness, google)
    row = answered(harness, GIVEN | {"3": f"=1+1 {SECRET}"})
    get(browser, ROUTE)
    with restricted_download_pool(settings):
        response, body = search(browser, EXPORT, FORM | {"format": "csv"})
        assert response.status_code == 200, body
        assert (
            'filename="stewardship-answers-to-your-questions-testing-'
            in response["Content-Disposition"]
        )
        text = body.decode("utf-8-sig")
        head = "Family,ParishSoft status,Family DUID,Question,Answer,Submitted"
        assert head in text
        assert ",I want a visit,Ticked," in text and f",'=1+1 {SECRET}," in text
        one = FORM | {"question": "2", "answer": "2-2"}
        _, body = search(browser, EXPORT, one | {"format": "csv"})
        assert b",Way 2," in body and SECRET.encode() not in body
        # A Family that left keeps its name, and the file says so (#4315).
        assert b"No longer in this campaign" not in body
        sent = FamilyCampaign.objects.filter(pk=row.family_id)
        sent.update(portal_eligible=False, version=F("version") + 1)
        _, body = search(browser, EXPORT, one | {"format": "csv"})
        duid = sent.get().family_duid
        assert f",No longer in this campaign,{duid},".encode() in body
        _, body = search(browser, EXPORT, one | {"format": "xlsx"})
        book = load_workbook(io.BytesIO(body))
        assert book.sheetnames == ["Answers to your questions", "Report information"]
        response, body = search(browser, EXPORT, one | {"format": "pdf"})
        assert response["Content-Type"] == "application/pdf"
        assert body.startswith(b"%PDF-")
        for bad in ({"format": "png"}, {"question": "x"}, {"answer": SECRET}):
            response, _ = search(browser, EXPORT, FORM | {"format": "csv"} | bad)
            assert response.status_code == 400, bad
        # A PDF whose time is up is refused, with the way back, and audited so.
        with monkeypatch.context() as patch:
            patch.setattr(pdf_deadline, "SPARE_SECONDS", 60)
            response, body = search(browser, EXPORT, one | {"format": "pdf"})
        assert response.status_code == 400
        assert b"This list is too long for a PDF." in body
        install(harness, asked(tick(1), last=3))
        response, body = search(browser, EXPORT, one | {"format": "csv"})
        assert response.status_code == 409
        assert body.startswith(b"A question or choice changed, so nothing was exported")
        install(harness, asked(last=3))
        response, body = search(browser, EXPORT, FORM | {"format": "csv"})
        assert response.status_code == 409 and b"nothing was exported" in body
    exported = AuditEvent.objects.filter(event_type="question_answers_exported")
    contexts = [event.auditcontext.context for event in exported]
    done = [row for row in contexts if row["outcome"] == "succeeded"]
    assert [row["count"] for row in done] == [3, 1, 1, 1, 1]
    assert [row["count"] for row in contexts if row["outcome"] == "denied"] == [1]
    assert SECRET not in str(contexts) and "Way 2" not in str(contexts)


def test_a_ministry_leader_is_refused_the_page_and_download(response_service, google):
    """Free text may be private: no Ministry leader reads it, and nothing is audited
    as read."""
    harness = response_service
    install(harness, THREE)
    answered(harness, GIVEN)
    store = harness.service.store
    rule = address("leader@example.org", roles=("ministry_leader",))
    patch = [{"operation": "add", "section": "login_rules", **rule}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    google[0].update(email="leader@example.org", sub="leader-subject")
    browser, login = signed_in()
    assert login.status_code == 302
    _, body = get(browser, reverse("admin:index"))
    assert ROUTE not in body.decode()
    assert get(browser, ROUTE)[0].status_code == 403
    response, body = search(browser, EXPORT, FORM | {"format": "csv"})
    assert response.status_code == 403 and SECRET.encode() not in body
    assert not AuditEvent.objects.filter(
        event_type__startswith="question_answers"
    ).exists()


def test_the_hub_lists_the_familys_answers(response_service, google):
    """Its Additional tab, in the page's words; no table before a response."""
    harness = response_service
    install(harness, THREE)
    browser = staff_browser(harness, google)
    row = answered(harness, {"2": 2, "3": SECRET})
    page = reverse("admin:timeline", args=[row.family_id]) + "?tab=other"
    _, body = get(browser, page)
    drawn = body.decode().split('id="hub-other-questions-caption"')[1]
    drawn = drawn.split("</table>")[0]
    assert re.findall(r'<th scope="row">(.*?)</th><td>(.*?)</td>', drawn) == [
        ("I want a visit", '<span class="cell-blank">Not ticked</span>'),
        ("How do you come to Mass?", "Way 2"),
        ("What should we ask?", SECRET),
    ]
    other = FamilyCampaign.objects.filter(campaign=harness.campaign).exclude(
        pk=row.family_id
    )
    page = reverse("admin:timeline", args=[other.first().pk]) + "?tab=other"
    _, body = get(browser, page)
    assert b"hub-other-questions" not in body
