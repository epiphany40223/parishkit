"""An Administrator's choice of colours reaches pages, emails and files (#3012)."""

import json
import re
from uuid import uuid4

import pytest
from django.db import IntegrityError, connection, transaction
from django.test import Client
from django.urls import reverse

from parishkit.stewardship.accounts.branding_context import active_palette
from parishkit.stewardship.accounts.configuration_installation import install_request
from parishkit.stewardship.accounts.parish_views import PALETTE_NOTE
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.deployment import ServiceRole, ValkeyConfiguration
from parishkit.stewardship.jobs import broker as broker_module
from parishkit.stewardship.jobs.broker import HINT_TASK, build_broker
from parishkit.stewardship.jobs.dispatch import execute_hint
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.mail_layout import email_document
from parishkit.stewardship.reports import information_rendering
from parishkit.stewardship.reports.export_services import TASK_TYPE
from parishkit.stewardship.reports.export_tasks import export_handler
from parishkit.stewardship.reports.information import InformationQuery
from parishkit.stewardship.reports.information_exports import create_information_export
from parishkit.stewardship.web.design_tokens import PALETTES, TEAL, current_palette

from .auth_builders import signed_in, unguarded
from .campaign_builders import change
from .task_logins import task_login
from .test_parish_views_postgresql import URL, fields, post, requested, token
from .test_policy_postgresql import user
from .test_weekly_observation_postgresql import respond

pytestmark = pytest.mark.django_db(transaction=True)
ACCENT = re.compile(rb'href="/static/(stewardship/\S*accent\S*\.css)"')
TEAL_SHEET = [b"stewardship/stewardship-accent.css"]


def choose(store, code):
    """Apply one palette through the real configuration installer."""
    record = store.active().document()["sections"]["parish"][0]
    change(
        store,
        store.active(),
        uuid4(),
        [
            {
                "operation": "update",
                "section": "parish",
                "id": record["id"],
                "values": {"palette": code},
            }
        ],
    )


def sheet(code):
    """The one accent sheet a page in palette ``code`` loads."""
    return [f"stewardship/palettes/accent-{code}.css".encode()]


def test_an_administrator_chooses_the_colours_for_both_portals(auth_service, google):
    """Reviewed by name, applied and audited like any Parish setting; then
    each portal's pages have them, signed in or not, drawn with the request
    or without. Until then nothing is stored and all of it is teal."""
    store = auth_service.store
    browser, _ = signed_in()
    page = browser.get(URL)
    assert ACCENT.findall(page.content) == TEAL_SHEET
    assert re.findall(rb'value="(\w+)"[^>]* checked', page.content) == [b"teal"]
    assert active_palette() is None
    # Teal, posted while none is stored, is no change.
    assert post(browser, fields(store, palette="teal")).status_code == 400
    assert post(browser, fields(store, palette="pink")).status_code == 400
    assert not ConfigurationChangeRequest.objects.exists()

    review = post(browser, fields(store, palette="purple"))
    shown = review.content.decode()
    assert "Colors" in shown and "Teal" in shown and "Purple" in shown
    assert shown.count("<li>") == 1 and str(PALETTE_NOTE) in shown
    response = post(browser, {"action": "confirm", "preview": token(review)})
    request = ConfigurationChangeRequest.objects.get(pk=requested(response))
    install_request(store, request_id=request.pk, correlation_id=uuid4())
    values = store.active().document()["sections"]["parish"][0]["values"]
    assert values["palette"] == "purple" == active_palette()
    assert AuditEvent.objects.filter(
        event_type="config_request_applied", subject_id=request.pk
    ).exists()

    page = browser.get(URL)
    assert ACCENT.findall(page.content) == sheet("purple")
    assert re.findall(rb'value="(\w+)"[^>]* checked', page.content) == [b"purple"]
    anyone = Client()
    # The sign-in page; a missing file's page and a refused sign-in's.
    for path, status in (
        (reverse("admin:login"), 200),
        ("/files/none", 404),
        ("/admin/oauth/callback?state=none&code=none", 403),
    ):
        answer = anyone.get(path, headers={"accept": "text/html"})
        assert answer.status_code == status, (path, answer.status_code)
        assert ACCENT.findall(answer.content) == sheet("purple"), path
    # Back to the default.
    choose(store, "teal")
    assert ACCENT.findall(anyone.get(reverse("admin:login")).content) == TEAL_SHEET


def test_an_email_and_an_export_follow_the_choice(
    live_response_service, google, tmp_path, settings, monkeypatch
):
    """Mail dispatch may read the palette with its own login. An export is
    drawn in the palette of the configuration it was requested under, even
    when another is chosen before it runs."""
    harness = live_response_service
    respond(harness, "A request")
    store = harness.service.store
    choose(store, "purple")
    family = Client().get("/")
    assert family.status_code == 200
    assert ACCENT.findall(family.content) == sheet("purple")
    drawn = []

    def send(*_, **__):
        """Draw an email where a task would send one."""
        drawn.append(
            email_document('<p><a href="https://a.org/">A</a></p>', family=True)
        )

    monkeypatch.setattr(broker_module, "consume_hint", send)
    mail = build_broker(
        endpoint=ValkeyConfiguration("valkey", 6379, 0, None),
        password="synthetic-password",
        service=ServiceRole.MAIL_DISPATCH,
        handlers={},
    )
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
        mail.app.tasks[HINT_TASK].run(str(uuid4()))
    [email] = drawn
    assert PALETTES["purple"].light["link"] in email
    assert TEAL.light["link"] not in email

    signed_in()
    root = tmp_path / "reports"
    root.mkdir(mode=0o700)
    settings.STEWARDSHIP_REPORTS_ROOT = root
    seen = []
    original = information_rendering.information_pdf

    def capture(document, output):
        """Record the palette, then render normally."""
        seen.append(current_palette().code)
        return original(document, output)

    monkeypatch.setattr(information_rendering, "information_pdf", capture)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        request = create_information_export(
            store,
            user("admin@example.org").pk,
            campaign_id=harness.campaign.pk,
            query=InformationQuery(),
            history=False,
            format="pdf",
            browser_timezone="America/Detroit",
            request_key=uuid4(),
        )
    choose(store, "green")
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert active_palette() == "green"
        assert execute_hint(
            request.task_id,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={TASK_TYPE: export_handler(store=store, root=root)},
        )
    assert seen == ["purple"] and current_palette() is TEAL


def test_the_database_knows_the_six_palettes_and_no_other(auth_service):
    """The table's own check, past the form's and the configuration's."""
    update = (
        "UPDATE stewardship_configuration_version SET canonical_document="
        "jsonb_set(canonical_document, '{sections,parish,0,values,palette}', "
        "%s::jsonb) WHERE id=%s"
    )
    active = auth_service.store.active().version_id
    with unguarded(), connection.cursor() as cursor:
        for code in PALETTES:
            cursor.execute(update, [json.dumps(code), active])
            assert cursor.rowcount == 1
        for value in ("pink", None):
            with pytest.raises(IntegrityError), transaction.atomic():
                cursor.execute(update, [json.dumps(value), active])
