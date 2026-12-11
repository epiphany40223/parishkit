"""Review dialogs, page downloads and values to copy through ``pk-admin`` (#2779).

The generic ``post`` previews and applies the Admin portal's review
dialogs end to end, as a person's Review and Apply do: the review answer
carries its own server-rendered Apply form (``{% reviewapply %}``) with the
signed review among its hidden fields, and ``post --from`` that answer's
Apply form applies it, with ``--yes`` where the form is marked. Covered
here: Parish settings (a settings page), the Backup encryption key change
(its challenge read from the page document's ``outputs``), Start go-live
(irreversible, so its notice and incident are recorded for the automation
session; its passed Check carries between invocations as the session's
view state), Update ParishSoft's confirmation (a fake ParishSoft) and
System health's Take a backup now (a preview needs no ``--yes``; Apply
answers in place and reads as saved). A page download that the System
logs' Export form posts is saved with ``post --out``. Process admission is
replaced by the test's own Django assembly; everything after it is real
(AUTO-R-009, 010, 011, 016, 017, 018). Every answer's Apply is paired with
its dialog in test_review_apply_pairs.py.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import base64
import hashlib
import json
from uuid import UUID, uuid4

import pytest

from parishkit.automation.document import validate
from parishkit.stewardship.accounts.authentication import AuthRuntime, runtime
from parishkit.stewardship.accounts.automation_models import AutomationNotice
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.accounts.setup_completion import setup_is_complete
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.production_models import (
    ProductionTransitionRequest,
)
from parishkit.stewardship.jobs.backup_models import BackupRequest
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.responses import publication_tasks as tasks
from parishkit.stewardship.responses.models import PublicationConfirmation

from ..backup_keys import proof_code
from . import test_go_live_cleanup_postgresql as cleanup_tests
from .admin_cli_helpers.census import approved as census_approved
from .admin_cli_helpers.generic import form, runner
from .admin_cli_helpers.go_live import approved
from .auth_builders import signed_in
from .credential_builders import keys
from .snapshots import db_snapshots  # noqa: F401
from .test_backup_key_postgresql import keypair
from .test_publication_plans_postgresql import owner, ready  # noqa: F401
from .test_publication_tasks_postgresql import world  # noqa: F401
from .test_withdrawal_postgresql import (  # noqa: F401
    bootstrapped,
    config_role,
    ready_cleanup,
    ready_links,
    scheduled,
    setup_service,
)

pytestmark = pytest.mark.django_db(transaction=True)


def frame(tag, value):
    """One tagged frame, as the host wrapper sends a --secret value."""
    return tag + b" " + base64.b64encode(value) + b"\n"


def out(run, *argv, secret, extra=b""):
    """One command under ``--out -``: (exit, payload bytes, summary document)."""
    code, payload, err = run.raw(*argv, "--out", "-", secret=secret, extra=extra)
    return code, payload, json.loads(err.splitlines()[-1])


def notices(kind):
    """How many automation notices of ``kind`` were recorded."""
    return AutomationNotice.objects.filter(kind=kind).count()


def events(event_type):
    """How many audit events of this type were recorded."""
    return AuditEvent.objects.filter(event_type=event_type).count()


def test_settings_and_backup_key_reviews_apply_through_post(
    scheduled, monkeypatch, tmp_path
):
    """Parish settings' Save and the Backup encryption key change: each
    review answer offers its Apply form with the signed review, and posting
    that form applies the change as the page's Apply does."""
    login, service, _ = scheduled.arguments
    run = runner(service, monkeypatch, tmp_path, scheduled.ring)
    secret = approved(service, login)

    # Parish settings: Save is the review; its answer's Apply applies.
    code, page, _ = run("get", "parish_settings", secret=secret)
    assert code == 0, page
    save = form(page, "settings-form")
    phone = next(item for item in save["fields"] if item["name"] == "phone")
    new_phone = "(212) 555-0199" if "0199" not in (phone["value"] or "") else ""
    code, review, _ = run(
        "post",
        "parish_settings",
        "--form",
        "settings-form",
        f"phone={new_phone}",
        secret=secret,
    )
    assert code == 0, review
    assert validate(review) == []
    assert review["outcome"]["result"] == "none" and review["status"] == 200
    apply = form(review, "parish-review-apply")
    # The same address the page's dialog posts its Apply to.
    assert apply["target"] == form(page, "parish-review-apply")["target"]
    assert apply["method"] == "post" and apply["confirm"] is None
    assert apply["target"]["page"] == "parish_settings"
    assert apply["hidden"]["action"] == "confirm" and apply["hidden"]["preview"]
    assert "csrfmiddlewaretoken" not in json.dumps(review)
    known = set(ConfigurationChangeRequest.objects.values_list("pk", flat=True))
    code, applied, _ = run(
        "post",
        "--from",
        run.save(review, "parish-review"),
        "--form",
        "parish-review-apply",
        secret=secret,
    )
    assert code == 0, applied
    assert applied["outcome"]["result"] == "saved"
    [request] = ConfigurationChangeRequest.objects.exclude(pk__in=known)
    # The same Apply again returns the original request, changing nothing.
    code, again, _ = run(
        "post",
        "--from",
        run.save(review, "parish-review"),
        "--form",
        "parish-review-apply",
        secret=secret,
    )
    assert code == 0 and again["outcome"]["result"] == "saved", again
    assert list(ConfigurationChangeRequest.objects.exclude(pk__in=known)) == [request]

    # The Backup encryption key change: paste the public key; the challenge
    # is in the next step's document, as the page shows it.
    private, public = keypair()
    code, step, _ = run(
        "post",
        "integration_settings",
        "--arg",
        "target=backup_key",
        "--form",
        "backup-key-form",
        "--secret",
        "public_key=-",
        secret=secret,
        answer=frame(b"pk-admin-public-key/1", public.encode()),
    )
    assert code == 0, step
    assert validate(step) == []
    [challenge] = step["outputs"]
    assert challenge["name"] == "challenge" and len(challenge["value"]) == 2092
    proof = proof_code(challenge["value"], private)
    code, review, _ = run(
        "post",
        "--from",
        run.save(step, "backup-step"),
        "--form",
        "backup-key-proof",
        "--secret",
        "code=-",
        secret=secret,
        answer=frame(b"pk-admin-proof/1", proof.encode()),
    )
    assert code == 0, review
    apply = form(review, "backup-key-review-apply")
    # The same address the page's dialog posts its Apply to.
    assert apply["target"] == form(step, "backup-key-review-apply")["target"]
    assert apply["confirm"] == "privileged" and apply["hidden"]["preview"]
    saved = run.save(review, "backup-review")
    before = ConfigurationChangeRequest.objects.count()
    # Without --yes the dispatcher sends nothing (exit 4).
    code, refused, _ = run(
        "post", "--from", saved, "--form", "backup-key-review-apply", secret=secret
    )
    assert code == 4 and refused["error"]["code"] == "confirmation_required"
    assert ConfigurationChangeRequest.objects.count() == before
    code, applied, _ = run(
        "post",
        "--from",
        saved,
        "--form",
        "backup-key-review-apply",
        "--yes",
        secret=secret,
    )
    assert code == 0, applied
    assert applied["outcome"]["result"] == "saved"
    assert ConfigurationChangeRequest.objects.count() == before + 1
    assert events("automation_fresh_gate") == 1 and notices("fresh_gated") == 1
    # Replacing the backup key is a policy change: the page's own path
    # records the automation notice (#2779); Parish settings recorded none.
    assert notices("policy_change") == 1
    for output in run.outputs:
        assert proof not in output and secret not in output


def test_a_page_download_is_saved_with_post_out(scheduled, monkeypatch, tmp_path):
    """System logs' Export posts to a page download, which the view answers
    with the file itself: ``post --out`` writes its bytes and only them, with
    their size and digest; without --out, or from a read-only session,
    nothing is posted; ``get`` of the download says to post its form."""
    login, service, _ = scheduled.arguments
    run = runner(service, monkeypatch, tmp_path, scheduled.ring)
    secret = approved(service, login)
    reader = approved(service, login, scope="read-only")

    exported = events("system_logs_exported")
    code, payload, summary = out(
        run,
        "post",
        "logs",
        "--form",
        "table-export",
        "--submit",
        "format=csv",
        secret=secret,
    )
    assert code == 0, summary
    assert payload.startswith(b"\xef\xbb\xbf") or b"," in payload.splitlines()[0]
    assert summary["file"] == {
        "sha256": hashlib.sha256(payload).hexdigest(),
        "size": len(payload),
    }
    assert summary["outcome"]["result"] == "none"
    assert events("system_logs_exported") == exported + 1

    # From a saved page, without --out: the download's bytes would be lost,
    # so nothing is posted.
    code, payload, _ = out(run, "get", "logs", secret=secret)
    assert code == 0
    saved = run.save(json.loads(payload), "logs")
    code, document, _ = run(
        "post",
        "--from",
        saved,
        "--form",
        "table-export",
        "--submit",
        "format=csv",
        secret=secret,
    )
    assert code == 2 and document["error"]["code"] == "usage"
    code, payload, summary = out(
        run,
        "post",
        "logs",
        "--form",
        "table-export",
        "--submit",
        "format=csv",
        secret=reader,
    )
    assert code == 1 and payload == b"" and summary["error"]["code"] == "denied"
    code, payload, summary = out(run, "get", "logs_export", secret=secret)
    assert code == 2 and payload == b"" and summary["error"]["code"] == "usage"
    assert events("system_logs_exported") == exported + 1


@pytest.fixture
def startable(request, monkeypatch, settings, real_limiter):
    """A Testing campaign ready to go live, with the setup's key ring."""
    rings = []

    def capture_keys():
        """Keep the ring setup installs, for the command's Family keyrings."""
        ring = keys()
        rings.append(ring)
        return ring

    monkeypatch.setattr(cleanup_tests, "keys", capture_keys)
    login, service, campaign = request.getfixturevalue("ready_cleanup")
    settings.STEWARDSHIP_AUTH_RUNTIME = AuthRuntime(
        service.store, real_limiter, setup_is_complete
    )
    return login, runtime(), campaign, rings[0]


def test_start_go_live_reviews_and_applies_and_records_the_irreversible_step(
    startable, monkeypatch, tmp_path
):
    """Check passes; Start go-live's review offers its Apply, marked
    irreversible; without --yes nothing starts; with it Testing cleanup
    starts and lands on Prepare, and the automation session's irreversible
    notice is recorded beside its privileged one (#2779 slice 2d, gap 6)."""
    login, service, campaign, ring = startable
    run = runner(service, monkeypatch, tmp_path, ring)
    secret = approved(service, login)

    code, page, _ = run("get", "go_live", secret=secret)
    assert code == 0, page
    # The Check step waits for the Administrator, so a watch of it ends
    # after one read (#2830).
    code, watched, err = run.raw("get", "go_live", "--watch", "2", secret=secret)
    [once] = [json.loads(line) for line in watched.decode().splitlines()]
    assert code == 0 and once["final"] and once["live"] is False, err
    code, checked, _ = run("post", "go_live", "--form", "verify", secret=secret)
    assert code == 0, checked
    assert checked["outcome"]["result"] == "saved"
    start = form(checked, "review")
    assert start["available"] and start["hidden"] == {"action": "review"}
    # The page keeps its passed check in the session, which this next
    # invocation reads from the view state the last one kept (the
    # admin-automation spec's "Django session reuse").
    code, review, _ = run(
        "post",
        "--from",
        run.save(checked, "checked"),
        "--form",
        "review",
        secret=secret,
    )
    assert code == 0, review
    assert validate(review) == []
    apply = form(review, "go-live-start-review-apply")
    # The same address the page's dialog posts its Apply to.
    assert apply["target"] == form(checked, "go-live-start-review-apply")["target"]
    assert apply["confirm"] == "irreversible" and apply["hidden"]["preview_token"]
    assert apply["target"]["page"] == "go_live"
    saved = run.save(review, "start-review")
    code, refused, _ = run(
        "post", "--from", saved, "--form", "go-live-start-review-apply", secret=secret
    )
    assert code == 4 and refused["error"]["code"] == "confirmation_required"
    assert not ProductionTransitionRequest.objects.exists()

    code, started, _ = run(
        "post",
        "--from",
        saved,
        "--form",
        "go-live-start-review-apply",
        "--yes",
        secret=secret,
    )
    assert code == 0, started
    assert started["outcome"]["result"] == "saved"
    assert started["page"]["name"] == "go_live_prepare"
    [transition] = ProductionTransitionRequest.objects.all()
    assert transition.campaign_id == campaign.pk
    assert notices("fresh_gated") == 1 and notices("irreversible") == 1
    irreversible = AutomationNotice.objects.get(kind="irreversible")
    assert str(irreversible.correlation_id) == started["correlation_id"]
    assert irreversible.command_type == "admin_cmd_post"
    # Both notices name the campaign, as the retired command's did.
    gates = AutomationNotice.objects.filter(kind__in=("fresh_gated", "irreversible"))
    assert set(gates.values_list("campaign_id", flat=True)) == {campaign.pk}
    # The same Apply again starts nothing and records nothing more.
    code, again, _ = run(
        "post",
        "--from",
        saved,
        "--form",
        "go-live-start-review-apply",
        "--yes",
        secret=secret,
    )
    assert code == 0 and again["outcome"]["result"] == "saved", again
    assert ProductionTransitionRequest.objects.count() == 1
    assert notices("fresh_gated") == 1 and notices("irreversible") == 1
    # Prepare's work runs by itself (#2830): a watch keeps reading it, here
    # to its timeout.
    code, watched, err = run.raw(
        "get", "go_live_prepare", "--watch", "2", "--timeout", "3", secret=secret
    )
    lines = [json.loads(line) for line in watched.decode().splitlines()]
    assert code == 7 and lines[-1]["error"]["code"] == "watch_timeout", err
    assert lines[0]["live"] is True


def test_update_parishsoft_checks_reviews_and_confirms_through_post(
    world, google, settings, monkeypatch, tmp_path
):
    """Check ParishSoft by its form's stable id, then Update's confirmation:
    its review offers the Apply marked privileged, which queues the run
    with --yes and is read as saved; the fake ParishSoft is written once."""
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = True
    signed_in()
    service = settings.STEWARDSHIP_AUTH_RUNTIME
    run = runner(service, monkeypatch, tmp_path, keys())
    browser = (
        PortalSession.objects.filter(revoked_at__isnull=True)
        .exclude(pk=world.session.pk)
        .get()
    )
    secret = census_approved(service, browser)

    # Update ParishSoft shows personal data: read and posted with --out.
    code, payload, summary = out(run, "get", "update_parishsoft", secret=secret)
    assert code == 0, summary
    page = json.loads(payload)
    check = form(page, "publication-check-form")
    assert check["available"] and check["method"] == "post"
    code, payload, summary = out(
        run,
        "post",
        "update_parishsoft",
        "--form",
        "publication-check-form",
        "--request-key",
        str(uuid4()),
        secret=secret,
    )
    assert code == 0 and summary["outcome"]["result"] == "saved", summary
    (preflight,) = TaskRun.objects.filter(task_type=tasks.PREFLIGHT_TASK_TYPE)
    assert world.execute(preflight.pk)

    code, payload, summary = out(run, "get", "update_parishsoft", secret=secret)
    assert code == 0, summary
    page = json.loads(payload)
    offer = form(page, "update-offer")
    assert offer["target"]["page"] == "update_parishsoft_confirmation"
    code, payload, summary = out(
        run,
        "post",
        "--from",
        run.save(page, "update"),
        "--form",
        "update-offer",
        secret=secret,
    )
    assert code == 0, summary
    review = json.loads(payload)
    assert validate(review) == []
    apply = form(review, "update-review-apply")
    # The same address the page's dialog posts its Apply to.
    assert apply["target"] == form(page, "update-review-apply")["target"]
    assert apply["confirm"] == "privileged"
    assert apply["target"]["page"] == "update_parishsoft_confirmation"
    assert set(apply["hidden"]) == {
        "action",
        "plan",
        "write_entities",
        "write_fields",
        "blocked_entities",
        "request_key",
    }
    saved = run.save(review, "update-review")
    code, payload, summary = out(
        run, "post", "--from", saved, "--form", "update-review-apply", secret=secret
    )
    assert code == 4 and summary["error"]["code"] == "confirmation_required"
    assert not PublicationConfirmation.objects.exists()
    code, payload, summary = out(
        run,
        "post",
        "--from",
        saved,
        "--form",
        "update-review-apply",
        "--yes",
        secret=secret,
    )
    assert code == 0, summary
    # Apply answers in place with 200; its outcome marker says it is saved.
    assert summary["outcome"] == {"result": "saved", "reason": None, "status": 200}
    (confirmation,) = PublicationConfirmation.objects.all()
    assert confirmation.request_key == UUID(apply["hidden"]["request_key"])
    assert events("automation_fresh_gate") == 1
    [notice] = AutomationNotice.objects.filter(kind="fresh_gated")
    assert notice.campaign_id == confirmation.plan.campaign_id
    # The same Apply again returns the same run and records nothing more.
    code, payload, summary = out(
        run,
        "post",
        "--from",
        saved,
        "--form",
        "update-review-apply",
        "--yes",
        secret=secret,
    )
    assert code == 0 and summary["outcome"]["result"] == "saved", summary
    assert PublicationConfirmation.objects.count() == 1
    assert events("automation_fresh_gate") == 1 and notices("fresh_gated") == 1
    (update,) = TaskRun.objects.filter(task_type=tasks.PUBLICATION_TASK_TYPE)
    assert world.execute(update.pk)
    assert len(world.gateway.writes) == 1


def test_system_health_previews_without_yes_and_its_apply_reads_saved(
    scheduled, monkeypatch, tmp_path
):
    """Take a backup now's preview changes nothing, so it needs no --yes;
    its review offers the Apply form, marked privileged; Apply answers in
    place with 200 and its outcome marker reads saved (#2779 slice 2e)."""
    login, service, _ = scheduled.arguments
    run = runner(service, monkeypatch, tmp_path, scheduled.ring)
    secret = approved(service, login)

    code, payload, summary = out(run, "get", "system_health", secret=secret)
    assert code == 0, summary
    page = json.loads(payload)
    assert form(page, "preview")["hidden"] == {"action": "preview"}
    code, payload, summary = out(
        run, "post", "system_health", "--form", "preview", secret=secret
    )
    # Before #2779 slice 2e the preview called the recording privileged
    # check, which refused it without --yes.
    assert code == 0, summary
    review = json.loads(payload)
    assert review["outcome"]["result"] == "none"
    assert not BackupRequest.objects.exists() and not notices("fresh_gated")
    apply = form(review, "backup-review-apply")
    # The same address and action the page's dialog posts its Apply with.
    dialog = form(page, "backup-review-apply")
    assert apply["target"] == dialog["target"]
    assert apply["hidden"]["action"] == dialog["hidden"]["action"] == "confirm"
    assert apply["confirm"] == "privileged" and apply["hidden"]["key"]
    saved = run.save(review, "backup-review")
    code, payload, summary = out(
        run, "post", "--from", saved, "--form", "backup-review-apply", secret=secret
    )
    assert code == 4 and summary["error"]["code"] == "confirmation_required"
    assert not BackupRequest.objects.exists()
    code, payload, summary = out(
        run,
        "post",
        "--from",
        saved,
        "--form",
        "backup-review-apply",
        "--yes",
        secret=secret,
    )
    assert code == 0, summary
    # Applied in place with 200: the answer's outcome marker reads saved.
    assert summary["outcome"]["result"] == "saved", summary
    [request] = BackupRequest.objects.all()
    assert str(request.pk) == apply["hidden"]["key"]
    assert notices("fresh_gated") == 1
