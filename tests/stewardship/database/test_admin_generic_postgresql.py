"""The generic ``pk-admin pages|get|post`` against PostgreSQL (#2779).

Process admission is replaced by the test's own Django assembly, as in the
per-page command suites; everything after it is real: the automation
session and its command session on the web's restricted SQL login, the
web's full middleware stack, Pause and resume mail's own view, its signed
preview token, its SQL guards and its audit. The web's request runtimes
are hidden, so the adapter installs its own, as the command process must
(AUTO-R-003, 009, 010, 012, 013, 014, 018, 019, 021).
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import contextlib
import io
import json
import logging
from uuid import uuid4

import pytest
from django.test import Client, override_settings

from parishkit.automation.document import validate
from parishkit.stewardship import admin_cli
from parishkit.stewardship.accounts import automation_sessions as automation
from parishkit.stewardship.accounts.automation_models import (
    AutomationLogin,
    AutomationSession,
)
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.delivery_control_models import (
    DeliveryControlCommand,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.observability import Event
from parishkit.stewardship.runtime_web import FAMILY_RINGS

from .admin_cli_helpers.go_live import approved
from .admin_cli_helpers.report_email import revoke
from .admin_cli_helpers.status import without_web_runtimes
from .test_background_grants_postgresql import task_login
from .test_withdrawal_postgresql import (  # noqa: F401
    bootstrapped,
    config_role,
    db_snapshots,
    ready_cleanup,
    ready_links,
    scheduled,
    setup_service,
)
from .test_withdrawal_work_postgresql import future_message

pytestmark = pytest.mark.django_db(transaction=True)

ORIGIN = "https://campaign.example.org"


def runner(service, monkeypatch, tmp_path, ring):
    """Run generic commands in this process; ``run`` returns (code, doc, stderr).

    ``ring`` holds the test's Family keyrings, which stand in for the web's
    (``admin_cli.load_keyrings``); ``run.loaded`` lists the names each
    invocation loaded. ``run.save(document)`` writes a document to a file
    for ``--from``.
    """
    rings = {
        "general_encryption": ring.general,
        "family_code_mac": ring.mac,
        "token_public": ring.public,
    }
    loaded = []

    def keyrings(names):
        """The test's rings by name, as ``load_keyrings`` returns the web's."""
        loaded.append(tuple(names))
        return tuple(rings[name] for name in names)

    monkeypatch.setattr(
        "parishkit.stewardship.observability.configure_logging", lambda: None
    )
    monkeypatch.setattr(
        "parishkit.stewardship.deployment.load_deployment", lambda path: object()
    )

    @contextlib.contextmanager
    def admitted(configuration):
        """The test's Django and Valkey stand in for the web's own assembly."""
        yield admin_cli.AdminRuntime(
            store=service.store,
            pairing=automation.PairingStore(
                service.limiter.client, service.limiter.namespace
            ),
            public_origin=ORIGIN,
            setup_complete=service.setup_complete,
            keyrings=keyrings,
        )

    monkeypatch.setattr(admin_cli, "ADMISSION", admitted)
    media, reports = tmp_path / "media", tmp_path / "reports"
    media.mkdir(exist_ok=True)
    reports.mkdir(exist_ok=True)
    outputs = []

    @contextlib.contextmanager
    def command_process():
        """The command's process as the wrapper runs it, for every invocation.

        The restricted web login, no web runtimes, the deployment's own
        host (which its settings allow) and the web's private media and
        reports roots, which the command's own assembly sets
        (``admin_cli.configure_admin_process``).
        """
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            without_web_runtimes(),
            override_settings(
                ALLOWED_HOSTS=["campaign.example.org"],
                STEWARDSHIP_MEDIA_ROOT=media,
                STEWARDSHIP_REPORTS_ROOT=reports,
            ),
        ):
            yield

    def run(*argv, secret, answer=b""):
        """One command as the wrapper runs it, on the restricted web login."""
        out, err = io.StringIO(), io.StringIO()
        with command_process():
            code = admin_cli.main(
                [*argv, "--config", "web.yaml", "--session-stdin"],
                stdin=io.BytesIO(
                    f"pk-admin-session/1 {secret} {'a' * 64}\n".encode() + answer
                ),
                stdout=out,
                stderr=err,
            )
        outputs.append(out.getvalue() + err.getvalue())
        [document] = [json.loads(line) for line in out.getvalue().splitlines()]
        return code, document, err.getvalue()

    def save(document, name):
        """Write a page document for a later ``--from``."""
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        return str(path)

    def raw(*argv, secret, extra=b""):
        """One command whose standard output is bytes (``--out``, ``--html``).

        Returns (code, stdout bytes, stderr text).
        """
        data = io.BytesIO()
        out, err = io.TextIOWrapper(data, encoding="utf-8"), io.StringIO()
        with command_process():
            code = admin_cli.main(
                [*argv, "--config", "web.yaml", "--session-stdin"],
                stdin=io.BytesIO(
                    f"pk-admin-session/1 {secret} {'a' * 64}\n".encode() + extra
                ),
                stdout=out,
                stderr=err,
            )
        out.flush()
        outputs.append(data.getvalue().decode("utf-8", "replace") + err.getvalue())
        return code, data.getvalue(), err.getvalue()

    run.save = save
    run.raw = raw
    run.outputs = outputs
    run.loaded = loaded
    return run


def form(document, identifier):
    """The page's one form with this id."""
    [found] = [item for item in document["forms"] if item["id"] == identifier]
    return found


def page_out(run, *argv, secret):
    """One command under ``--out -``, as a personal-data page is read or
    posted: (exit code, the page document or None, the summary document)."""
    code, payload, err = run.raw(*argv, "--out", "-", secret=secret)
    summary = json.loads(err.splitlines()[-1])
    return code, json.loads(payload) if payload else None, summary


def posts():
    """How many generic POST events have been recorded."""
    return AuditEvent.objects.filter(event_type="admin_cmd_post").count()


def test_get_then_preview_and_confirm_through_from_and_form(
    scheduled, monkeypatch, tmp_path, caplog
):
    """A read, a preview, a refused and an accepted confirmation, end to end."""
    caplog.set_level(logging.INFO)
    item = scheduled
    login, service, campaign_id = item.arguments
    run = runner(service, monkeypatch, tmp_path, scheduled.ring)
    secret = approved(service, login)
    future_message(item)

    code, page, _ = run("get", "delivery_control", secret=secret)
    assert code == 0, page
    assert validate(page) == []
    assert page["page"]["name"] == "delivery_control"
    assert page["page"]["title"] == "Pause and resume mail"
    assert page["status"] == 200 and page["outcome"]["result"] == "none"
    pause = form(page, "preview_pause")
    assert pause["method"] == "post" and pause["available"]
    [reason] = pause["fields"]
    assert reason["name"] == "reason" and reason["required"]
    assert "csrfmiddlewaretoken" not in json.dumps(page)
    controls = run.save(page, "controls")

    # A field error: the page's refusal, a failure document, nothing sent on.
    code, invalid, _ = run(
        "post", "--from", controls, "--form", "preview_pause", "reason=", secret=secret
    )
    assert code == 1, invalid
    assert invalid["ok"] is False and validate(invalid) == []
    # The page's own words, drawn as a page (not a script's JSON).
    assert invalid["outcome"]["result"] == "invalid"
    assert invalid["error"]["code"] == "invalid" and invalid["status"] == 400
    assert invalid["outcome"]["message"] == "Check this value."
    session = AutomationSession.objects.get(
        secret_digest=automation.secret_digest(secret)
    )
    assert page["session"]["id"] == str(session.pk)

    # The preview: answered in place, nothing changed, the confirm offered.
    code, preview, _ = run(
        "post",
        "--from",
        controls,
        "--form",
        "preview_pause",
        "reason=Wrong reminder",
        secret=secret,
    )
    assert code == 0, preview
    assert validate(preview) == []
    assert preview["outcome"] == {
        "result": "none",
        "reason": None,
        "message": None,
        "status": 200,
    }
    confirm = form(preview, "confirm")
    assert confirm["confirm"] == "privileged" and confirm["hidden"]["preview"]
    assert not DeliveryControlCommand.objects.exists()
    assert posts() == 2
    saved = run.save(preview, "preview")

    # Without --yes the dispatcher sends nothing (exit 4).
    code, refused, _ = run("post", "--from", saved, "--form", "confirm", secret=secret)
    assert code == 4 and refused["error"]["code"] == "confirmation_required"
    assert not DeliveryControlCommand.objects.exists() and posts() == 2

    # A confirm the document did not mark is refused where the action is
    # taken (sign_in_instant), inside its transaction (AUTO-R-010).
    unmarked = json.loads(json.dumps(preview))
    form(unmarked, "confirm")["confirm"] = None
    code, refused, _ = run(
        "post",
        "--from",
        run.save(unmarked, "unmarked"),
        "--form",
        "confirm",
        secret=secret,
    )
    assert code == 4 and refused["error"]["code"] == "confirmation_required"
    item.campaign.refresh_from_db()
    assert not item.campaign.delivery_paused
    assert not DeliveryControlCommand.objects.exists()
    assert not AuditEvent.objects.filter(event_type="campaign_pause").exists()

    # With --yes: the view re-checks the token and pauses; the redirect is
    # followed to the page, whose document shows the pause.
    code, landed, _ = run(
        "post", "--from", saved, "--form", "confirm", "--yes", secret=secret
    )
    assert code == 0, landed
    assert validate(landed) == []
    assert landed["outcome"]["result"] == "saved"
    assert landed["outcome"]["status"] == 302 and landed["status"] == 200
    assert landed["page"]["name"] == "delivery_control"
    assert any("paused" in notice["text"] for notice in landed["notices"])
    item.campaign.refresh_from_db()
    assert item.campaign.delivery_paused
    assert item.campaign.pause_reason == "Wrong reminder"
    [control] = DeliveryControlCommand.objects.all()
    assert AutomationLogin.objects.filter(
        portal_session_id=control.session_id, automation_session=session
    ).exists()
    events = AuditEvent.objects.filter(event_type="admin_cmd_post").order_by(
        "created_at"
    )
    # The invalid preview, the preview, the confirm the seam refused, and
    # the confirm.
    assert events.count() == 4
    last = events.last()
    assert last.actor_id == login.portal_session.principal_id
    assert last.subject_id == session.pk
    assert last.auditcontext.context == {"outcome": "succeeded"}
    assert [event.auditcontext.context["outcome"] for event in events] == [
        "denied",
        "succeeded",
        "denied",
        "succeeded",
    ]
    [gate] = AuditEvent.objects.filter(event_type="automation_fresh_gate")
    [paused] = AuditEvent.objects.filter(event_type="campaign_pause")
    # One invocation's effects share its correlation ID.
    assert str(paused.correlation_id) == landed["correlation_id"]
    assert str(gate.correlation_id) == landed["correlation_id"]
    assert str(last.correlation_id) == landed["correlation_id"]

    # No output carries the session secret, a command session's stored key,
    # or a CSRF field (AUTO-R-019, AUTO-R-021).
    stored = list(
        PortalSession.objects.filter(
            pk__in=AutomationLogin.objects.values("portal_session_id")
        ).values_list("session_id", flat=True)
    )
    for output in run.outputs:
        assert secret not in output
        assert "csrfmiddlewaretoken" not in output
        assert not any(key in output for key in stored)

    # The log names the invocation's closed facts and the --yes, never a
    # field value (AUTO-R-020).
    records = [record for record in caplog.records if hasattr(record, "extra")]
    facts = [
        record.extra["automation"]
        for record in records
        if record.msg is Event.TASK_COMPLETED
        and isinstance(record.extra, dict)
        and "automation" in record.extra
    ]
    assert {
        "verb": "post",
        "route": "delivery_control",
        "form": "confirm",
        "submitter": None,
        "outcome": "saved",
        "exit": 0,
    } in facts
    assert any(
        record.msg is Event.TASK_STARTED and record.extra.get("confirmation") == "yes"
        for record in records
    )
    assert not any("Wrong reminder" in repr(vars(record)) for record in caplog.records)


def test_refusals_before_anything_is_sent(scheduled, monkeypatch, tmp_path):
    """Usage, exclusion, personal data, scope, and ended or unknown sessions."""
    item = scheduled
    login, service, _ = item.arguments
    run = runner(service, monkeypatch, tmp_path, scheduled.ring)
    secret = approved(service, login)
    reader = approved(service, login, scope="read-only")

    cases = [
        (("get", "login"), 2, "excluded"),
        (("get", "automation_sessions"), 2, "excluded"),
        # Open form's hand-off answers with a one-use secret: refused for a
        # read and a post alike, before anything is sent (AUTO-R-019).
        (("get", "family_open_form", f"family_id={uuid4()}"), 2, "excluded"),
        (
            (
                "post",
                "family_open_form",
                f"--arg=family_id={uuid4()}",
                "--form",
                "open-form",
            ),
            2,
            "excluded",
        ),
        (("get", "no_such_page"), 2, "usage"),
        # A personal-data page without --out: refused, nothing read.
        (("get", "mail_queue"), 2, "personal_data"),
        (
            ("post", "delivery_control", "--form", "preview_pause", "action=x"),
            2,
            "usage",
        ),
        (("post", "delivery_control", "--form", "nope"), 2, "usage"),
    ]
    for argv, exit_code, error in cases:
        code, document, _ = run(*argv, secret=secret)
        assert (code, document["error"]["code"]) == (exit_code, error), argv
        assert validate(document) == []

    # A read-only session reads, but is refused every POST before sending.
    code, document, _ = run("get", "delivery_control", secret=reader)
    assert code == 0, document
    code, document, _ = run(
        "post",
        "delivery_control",
        "--form",
        "preview_pause",
        "reason=Hold",
        secret=reader,
    )
    assert code == 1 and document["error"]["code"] == "denied"
    assert posts() == 0

    # An unknown secret and a revoked session have no usable session.
    code, document, _ = run("get", "delivery_control", secret="B" * 43)
    assert code == 5 and document["error"]["code"] == "session_missing"
    revoke(service, secret)
    code, document, _ = run("get", "delivery_control", secret=secret)
    assert code == 5 and document["error"]["code"] == "session_ended"
    assert posts() == 0


def test_the_home_page_has_the_menu_and_pages_lists_every_route(
    scheduled, monkeypatch, tmp_path
):
    """``get index`` includes the menu; ``pages`` reads no database.

    ``get`` loads the web's Family keyrings for the views, as the web holds
    them; ``pages`` loads none."""
    item = scheduled
    login, service, _ = item.arguments
    run = runner(service, monkeypatch, tmp_path, scheduled.ring)
    secret = approved(service, login)
    code, home, _ = run("get", "index", secret=secret)
    assert code == 0, home
    labels = [group["label"] for group in home["menu"]]
    assert "Mail and Family portal" in labels
    code, listing, _ = run("pages", "--search", "pause", secret=secret)
    assert code == 0
    assert "delivery_control" in [entry["name"] for entry in listing["pages"]]
    # Open form's hand-off is listed as excluded, with the reason.
    code, listing, _ = run("pages", secret=secret)
    entries = {entry["name"]: entry for entry in listing["pages"]}
    assert entries["family_open_form"]["excluded"] == "returns a secret or token"
    assert run.loaded == [FAMILY_RINGS]


def test_a_web_post_still_needs_its_csrf_token(scheduled):
    """The dispatcher's exemption is per request: a browser POST with any
    header or body but no valid token is refused by the CSRF check (AUTO-R-014)."""
    login = scheduled.arguments[0]
    browser = Client(enforce_csrf_checks=True)
    browser.cookies["pk_admin"] = login.session.session_key
    response = browser.post(
        "/admin/mail/controls/",
        {"action": "preview_pause", "reason": "x", "csrfmiddlewaretoken": "forged"},
        headers={"X-ParishKit-Read": "passive", "X-Automation": "1"},
    )
    assert response.status_code == 403
    assert not DeliveryControlCommand.objects.exists()


def test_rendered_pages_out_files_and_a_settled_watch(scheduled, monkeypatch, tmp_path):
    """--html and --text mask every CSRF token; --out streams a personal-data
    page only from a full-scope session, with its digest in the summary; a
    watch of a page that does not update itself ends after one read
    (AUTO-R-005, 011, 013, 019)."""
    import hashlib
    import re

    from parishkit.automation.render import MASK

    item = scheduled
    login, service, _ = item.arguments
    run = runner(service, monkeypatch, tmp_path, scheduled.ring)
    secret = approved(service, login)
    reader = approved(service, login, scope="read-only")

    code, html, err = run.raw("get", "delivery_control", "--html", secret=secret)
    assert code == 0, err
    text = html.decode()
    tokens = re.findall(r'name="csrfmiddlewaretoken" value="([^"]*)"', text)
    assert tokens and set(tokens) == {MASK}
    assert "Pause and resume mail" in text and secret not in text
    code, plain, err = run.raw("get", "delivery_control", "--text", secret=secret)
    assert code == 0, err
    assert "Pause and resume mail" in plain.decode() and "<" not in plain.decode()

    # Undeclared counts as personal data: only to --out, from full scope.
    code, payload, err = run.raw("get", "mail_queue", "--out", "-", secret=secret)
    assert code == 0, err
    summary = json.loads(err.splitlines()[-1])
    assert summary["file"] == {
        "sha256": hashlib.sha256(payload).hexdigest(),
        "size": len(payload),
    }
    assert json.loads(payload)["page"]["name"] == "mail_queue"
    assert set(summary["page"]) == {"name"}
    code, payload, err = run.raw("get", "mail_queue", "--out", "-", secret=reader)
    assert code == 1 and payload == b""
    assert json.loads(err.splitlines()[-1])["error"]["code"] == "denied"

    code, watched, err = run.raw(
        "get", "delivery_control", "--watch", "2", secret=secret
    )
    [document] = [json.loads(line) for line in watched.decode().splitlines()]
    assert code == 0 and document["final"] is True and document["live"] is False
