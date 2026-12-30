"""Additional information's file beside its page (#4321, frozen migration 0300).

The file is asked for with the page's own form, captured by the web login and drawn by
the worker's. It lists the requests in the page's order, and says of each its stage, who
decided last and when. What the file makes of each stage and sort is in
``test_information_rendering.py``.
"""

import csv
import io
import re
from contextlib import contextmanager
from dataclasses import asdict
from html import unescape
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import execute_hint
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.reports.export_models import ExportRequest
from parishkit.stewardship.reports.export_services import TASK_TYPE
from parishkit.stewardship.reports.export_tasks import export_handler
from parishkit.stewardship.reports.migrations import __path__ as migrations_path
from parishkit.stewardship.responses.models import (
    AdditionalInformationItem,
    AdditionalInformationRevision,
)

from ..export_urls import export_action
from ..test_financial_answers import OPTIONS
from .auth_builders import signed_in
from .earlier_guards import definition_before
from .response_builders import activate_response_service, answers_for, load_form
from .response_builders import respond as answer
from .role_grants import web_login
from .task_logins import task_login
from .test_export_views_postgresql import post, restricted_download_pool
from .test_financial_report_postgresql import family_session, head
from .test_financial_source_postgresql import financial_source
from .test_information_followup_postgresql import search
from .test_information_worklist_page_postgresql import ROUTE, decision

pytestmark = pytest.mark.django_db(transaction=True)

NAME = "stewardship_information_report_v3"
SIGNATURE = f"public.{NAME}(uuid,jsonb,text,uuid,integer,uuid,integer)"
FROZEN = (
    Path(migrations_path[0]).parents[1]
    / "schema/migrations/0300_information_decisions.sql"
).read_text(encoding="utf-8")
ADMIN = "admin@example.org"
# Surnames that SQL's order and the page's put differently.
FAMILIES = {6: "Smith", 7: "Smith Jones", 8: "Éclair", 9: "Zeta"}


@pytest.fixture
def requests(response_service, google):
    """Four Families' requests: one ignored, one accepted, one handled, one not read.

    Returns the harness and the signed-in browser."""
    people = {
        20 + duid: head(20 + duid, duid) | {"lastName": surname}
        for duid, surname in FAMILIES.items()
    }
    financial_source(
        response_service,
        options=map(asdict, OPTIONS),
        extra_families={
            duid: dict(familyDUID=duid, registeredOrganizationID=5, lastName=surname)
            for duid, surname in FAMILIES.items()
        },
        extra_members=people,
    )
    harness = activate_response_service(response_service)
    with web_login():
        for duid in FAMILIES:
            session = family_session(harness, duid)
            form = load_form(session)
            answers = answers_for(form) | {"additional_information": f"Request {duid}"}
            answers["financial"] = dict(annual_pledge="0", frequency="", shares={})
            answer(session, form, answers)
    browser, _ = signed_in()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for duid, actions in {
            6: ["ignore"],
            7: ["accept"],
            8: ["accept", "handled"],
        }.items():
            item = AdditionalInformationItem.objects.get(text=f"Request {duid}")
            for action in actions:
                assert (
                    search(browser, ROUTE, decision(item, action))[0].status_code == 200
                )
    return harness, browser


def ask(browser, history=False, **view):
    """The page's texts in order for ``view``, and the export its own form asks for."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = search(browser, ROUTE, view)
        assert response.status_code == 200
        page = body.decode()
        table = page.split("<tbody>")[1].split("</tbody>")[0]
        form = page.split('id="table-export"')[1].split("</form>")[0]
        fields = {
            name: unescape(value)
            for name, value in re.findall(
                r'<input type="hidden" name="(\w+)" value="([^"]*)"', form
            )
            if name != "csrfmiddlewaretoken"
        } | {"browser_timezone": "UTC", "format": "csv"}
        if history:
            fields["history"] = "yes"
        route = unescape(re.search(r'action="([^"]+)"', form)[1])
        answered = post(browser, route, fields)
        assert answered.status_code == 302
    request = ExportRequest.objects.get(request_key=fields["request_key"])
    shown = re.findall(r">(Request \d+)</a>", table)
    return shown, request, answered["Location"]


def drawn(harness, browser, settings, root, asked):
    """The rows of the CSV that the worker draws for ``asked``."""
    root.mkdir(mode=0o700, exist_ok=True)
    _, request, job = asked
    settings.STEWARDSHIP_REPORTS_ROOT = root
    handler = export_handler(store=harness.service.store, root=root)
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert execute_hint(
            request.task_id,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={TASK_TYPE: handler},
        )
    settings.STEWARDSHIP_DOWNLOAD_POOL = None
    with restricted_download_pool(settings):
        response, body = search(browser, export_action(job, "download"), {})
    assert response.status_code == 200
    return list(csv.DictReader(io.StringIO(body.decode("utf-8-sig"))))


def test_page_and_file_can_be_ticked_off_side_by_side(requests, settings, tmp_path):
    """One order for each sort, and the file tells an ignored request from one that
    nobody has read, with who decided and when."""
    harness, browser = requests
    order = [f"Request {duid}" for duid in (8, 7, 6, 9)]
    for number, (sort, expected) in enumerate(
        (("family", order), ("-family", order[::-1]))
    ):
        asked = ask(browser, stage="all", sort=sort)
        rows = drawn(harness, browser, settings, tmp_path / str(number), asked)
        assert asked[0] == [row["Submitted text"] for row in rows] == expected
    found = {row["Submitted text"]: row for row in rows}
    assert {text: row["Stage"] for text, row in found.items()} == {
        "Request 6": "Ignored",
        "Request 7": "To handle",
        "Request 8": "Handled",
        "Request 9": "To review",
    }
    for text, row in found.items():
        latest = (
            AdditionalInformationRevision.objects.filter(item__text=text)
            .order_by("-expected_version")
            .first()
        )
        assert (latest is None) == (text == "Request 9")
        assert row["Last decision"] == (ADMIN if latest else "")
        assert row["Last decision at"] == (
            latest.created_at.isoformat(sep=" ", timespec="seconds") if latest else ""
        )


def test_a_stages_file_says_which_requests_are_of_another(requests, settings, tmp_path):
    """To review's file still holds the ignored request, as the pane says."""
    harness, browser = requests
    asked = ask(browser, stage="to_review")
    rows = drawn(harness, browser, settings, tmp_path / "file", asked)
    assert asked[0] == ["Request 9"]
    assert [(row["Submitted text"], row["Stage"]) for row in rows] == [
        ("Request 6", "Ignored"),
        ("Request 9", "To review"),
    ]


def test_a_request_taken_back_says_what_was_decided_before(
    requests, settings, tmp_path
):
    """It is to review again, with who took it back; its earlier rows say that it was
    ignored, and that this was undone."""
    harness, browser = requests
    item = AdditionalInformationItem.objects.get(text="Request 6")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, _ = search(browser, ROUTE, decision(item, "back_to_review"))
        assert response.status_code == 200
    asked = ask(browser, history=True, stage="to_review")
    rows = drawn(harness, browser, settings, tmp_path / "file", asked)
    assert [
        (row["Submitted text"], row["Stage"], row["Last decision"], row["Changed to"])
        for row in rows
    ] == [
        ("Request 6", "To review", ADMIN, ""),
        ("Request 6", "To review", "", "Ignored"),
        ("Request 6", "To review", "", "Back to review"),
        ("Request 9", "To review", "", ""),
    ]
    assert rows[0]["Last decision at"] == rows[2]["Changed at"] != ""


@contextmanager
def before_0300():
    """The selection as the previous release installed it, then today's again."""
    # A cursor for each: the logins in between connect anew.
    with connection.cursor() as cursor:
        cursor.execute(definition_before("0300", NAME))
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute(definition_before("9999", NAME))


def test_a_file_asked_for_before_the_update_is_still_drawn(
    requests, settings, tmp_path
):
    """Its capture has no decision: it says no more than that, in the page's order."""
    harness, browser = requests
    with before_0300():
        asked = ask(browser, stage="all")
    assert "decided_at" not in asked[1].information_snapshot.document["rows"][0]
    rows = drawn(harness, browser, settings, tmp_path / "file", asked)
    assert [(row["Submitted text"], row["Stage"]) for row in rows] == [
        ("Request 8", "Handled"),
        ("Request 7", "To handle"),
        ("Request 6", "To review or Ignored"),
        ("Request 9", "To review or Ignored"),
    ]
    assert not any(row["Last decision"] or row["Last decision at"] for row in rows)


def installed(cursor):
    """The selection, whole, with its owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname=%s",
        [NAME],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_a_fresh_install():
    """Over the selection before it, the whole file installs what an empty database's
    migrations did."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute(definition_before("0300~", NAME))
        fresh = installed(cursor)
        cursor.execute(definition_before("0300", NAME))
        assert len(fresh) == 1 and installed(cursor) != fresh
        cursor.execute(FROZEN)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


OTHER = f"other_{uuid4().hex[:8]}"
WRITTEN, CHANGED = "not installed as written", "changed the replaced"
REFUSED = {
    "older": (definition_before("0300", NAME), WRITTEN),
    "definer": (f"ALTER FUNCTION {SIGNATURE} SECURITY DEFINER", WRITTEN),
    "jit": (f"ALTER FUNCTION {SIGNATURE} RESET jit", WRITTEN),
    "gone": (f"ALTER FUNCTION {SIGNATURE} RENAME TO other", WRITTEN),
    "grant": (f"GRANT EXECUTE ON FUNCTION {SIGNATURE} TO {OTHER}", CHANGED),
    "owner": (f"ALTER FUNCTION {SIGNATURE} OWNER TO {OTHER}", CHANGED),
}


@pytest.mark.parametrize("change", REFUSED)
def test_the_closing_check_refuses(change):
    """It passes on the file's own function, and refuses each other state."""
    statement, message = REFUSED[change]
    acl = re.search(r"^SELECT set_config\(.*?, true\);", FROZEN, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?\$check\$;", FROZEN, re.M | re.S)[0]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"CREATE ROLE {OTHER}")
        cursor.execute(FROZEN)
        cursor.execute(acl)
        cursor.execute(check)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0300.*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
