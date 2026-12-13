"""Email Ministry leaders through ``pk-admin get``/``post`` (#1622, #2780).

Over #1592's deployments (``test_leader_emails_postgresql``), on the web's
restricted login: the Users page's Email leaders tab (``tab=emails``, #3146;
personal data, so only to ``--out``) lists the Ministry leaders; Email
selected posts the chosen ones and draws the page's review, audited by count
by the review definer; its Apply records the page's request through the same
guard, once. In Testing, the emails it queues go only to the Testing
recipient. The retired ``users email-leaders`` command did the same through
its own options; the page's own refusals are tested in
test_leader_emails_postgresql.py.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import json

import pytest

from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.audit.models import AuditContext, AuditEvent
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.leader_email_models import (
    LeaderEmailRecipient,
    LeaderEmailRequest,
)

from .admin_cli_helpers.generic import form, generic, out
from .admin_cli_helpers.status import admin, one  # noqa: F401
from .automation_builders import paired
from .task_logins import task_login
from .test_leader_emails_postgresql import (  # noqa: F401
    admin_id,
    begin,
    claim,
    consume,
    mail_ready,
    prepared,
    production,
    schedule,
    testing,
)

pytestmark = pytest.mark.django_db(transaction=True)


def events(event_type):
    """How many audit events of this type have been recorded."""
    return AuditEvent.objects.filter(event_type=event_type).count()


def test_leaders_are_emailed_through_get_and_post_in_testing(
    testing, auth_service, monkeypatch, tmp_path
):
    """The page's review and Apply; Testing mail reaches only its recipient."""
    store, _browser = testing
    run = generic(auth_service, monkeypatch, tmp_path)
    _, secret, _ = paired(auth_service)
    runtime = SystemConfiguration.objects.get()
    assert runtime.mode == "testing" and runtime.testing_recipient
    code, page, summary = out(run, "get", "users", "tab=emails", secret=secret)
    assert code == 0, summary
    chosen = form(page, "leader-emails")
    assert chosen["target"]["page"] == "user_leader_emails"
    reviewed = events("user_leader_emails_reviewed")
    code, review, summary = out(
        run,
        "post",
        "--from",
        run.save(page, "users"),
        "--form",
        "leader-emails",
        "email=ann@example.org",
        "email=both@example.org",
        secret=secret,
    )
    assert code == 0 and review["outcome"]["result"] == "none", summary
    text = json.dumps(review)
    assert "Ann, Leader" in text and "Both, Leader" in text
    # The definer audited the read by count; the review alone records nothing.
    assert events("user_leader_emails_reviewed") == reviewed + 1
    event = AuditEvent.objects.filter(event_type="user_leader_emails_reviewed").latest(
        "created_at"
    )
    assert AuditContext.objects.get(event_id=event.pk).context == {
        "outcome": "succeeded",
        "count": 2,
    }
    assert not LeaderEmailRequest.objects.exists()
    apply = form(review, "emails-review-apply")
    # Its Apply sends email to real people, which cannot be recalled, so it
    # needs --yes (#2779): without it nothing is sent.
    assert apply["hidden"]["preview"] and apply["confirm"] == "destructive"
    saved = run.save(review, "emails-review")
    code, _, summary = out(
        run, "post", "--from", saved, "--form", apply["id"], secret=secret
    )
    assert code == 4 and summary["error"]["code"] == "confirmation_required"
    assert not LeaderEmailRequest.objects.exists()
    code, _, summary = out(
        run, "post", "--from", saved, "--form", apply["id"], "--yes", secret=secret
    )
    assert code == 0 and summary["outcome"]["result"] == "saved", summary
    request = LeaderEmailRequest.objects.get()
    assert request.actor_id == admin_id() and request.mode == "testing"
    assert request.testing_recipient == runtime.testing_recipient
    assert sorted(request.addresses) == ["ann@example.org", "both@example.org"]
    requested = AuditEvent.objects.get(event_type="user_leader_emails_requested")
    assert AuditContext.objects.get(event_id=requested.pk).context == {
        "outcome": "succeeded",
        "count": 2,
    }
    # The same Apply again returns the first request and records nothing more.
    code, _, summary = out(
        run, "post", "--from", saved, "--form", apply["id"], "--yes", secret=secret
    )
    assert code == 0 and summary["outcome"]["result"] == "saved", summary
    assert LeaderEmailRequest.objects.count() == 1
    assert events("user_leader_emails_requested") == 1

    # The background engine prepares one email per leader, each routed to
    # the Testing recipient alone; the leaders' own addresses get nothing.
    (identifier,) = schedule()
    assert consume(identifier, store)
    rows = {
        row.address: row
        for row in LeaderEmailRecipient.objects.select_related("outbox__render")
    }
    assert set(rows) == {"ann@example.org", "both@example.org"}
    for address, row in rows.items():
        message = row.outbox
        assert message.routing == "testing_override" and message.mode == "testing"
        assert message.render.intended_recipients == [address]
        assert message.render.routed_recipients == [runtime.testing_recipient]
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = claim(message, store)
            mail, _, _ = begin(message, execution, store)
        assert mail.recipients == (runtime.testing_recipient,)


def test_sent_mail_takes_the_ministry_leader_purpose(
    production,  # noqa: F811
    admin,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    """``pk-admin get deliveries purpose=leader_email`` lists the Ministry
    leader emails, as Sent mail's Purpose filter does (#1562, #2780)."""
    from .admin_cli_helpers.generic import runner
    from .test_admin_generic_postgresql import page_out
    from .test_admin_generic_test_sends_postgresql import rings

    harness, _browser = production
    rows = prepared(harness.service.store, ["leader-9@example.org"])
    _, secret, _ = paired(admin.service)
    run = runner(admin.service, monkeypatch, tmp_path, rings())
    code, listed, summary = page_out(
        run, "get", "deliveries", "purpose=leader_email", secret=secret
    )
    assert code == 0, summary
    assert str(rows["leader-9@example.org"].outbox_id) in json.dumps(listed)
    code, others, summary = page_out(
        run, "get", "deliveries", "purpose=initial", secret=secret
    )
    assert code == 0, summary
    assert str(rows["leader-9@example.org"].outbox_id) not in json.dumps(others)
