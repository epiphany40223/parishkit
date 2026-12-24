"""Restore review guards that need no database (#537, migration 0017).

The hard rule: a restore never creates, replaces or cancels a Family code or
link, so neither the frozen SQL nor the Python owner may write any Family
credential table. The operator command takes only its own options and reads
the backup time without guessing a time zone. The database behavior is
proven in database/test_restore_review_postgresql.py.
"""

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship import cli, operator_commands

PACKAGE = Path(cli.__file__).parent
FROZEN = PACKAGE / "schema" / "migrations" / "0017_restore_review.sql"
OWNER = PACKAGE / "campaigns" / "restore_review.py"

# Every table that holds or binds a Family code or link.
CREDENTIAL_TABLES = (
    "stewardship_family_token",
    "stewardship_family_token_generation",
    "stewardship_family_code_mac",
    "stewardship_credential_deployment",
    "stewardship_campaign_credentials",
    "stewardship_rehearsal_credential",
    "stewardship_rehearsal_code_mac",
    "stewardship_family_session",
)


def test_restore_review_never_writes_a_family_credential():
    """No INSERT, UPDATE or DELETE of a Family credential table, in SQL or Python."""
    sql = FROZEN.read_text(encoding="utf-8")
    for table in CREDENTIAL_TABLES:
        pattern = rf"(INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+(public\.)?{table}\b"
        assert not re.search(pattern, sql, re.I), table
    source = OWNER.read_text(encoding="utf-8")
    for name in ("FamilyAccessToken", "CampaignCredentialState", "FamilySession"):
        assert name not in source
    # The epoch and token pointers are never named, so never rotated.
    assert "family_link_epoch" not in sql and "active_token_generation" not in sql


def test_release_and_decisions_record_the_fresh_sign_in():
    """Both web steps pass the session and its sign-in for the SQL check."""
    source = OWNER.read_text(encoding="utf-8")
    for function in ("settle_held_email", "release_review"):
        body = source.split(f"def {function}(")[1].split("\ndef ")[0]
        assert "session_id=session_id" in body
        assert "authenticated_at=authenticated_at" in body
    sql = FROZEN.read_text(encoding="utf-8")
    assert (
        sql.count(
            "stewardship_restore_decision_admitted_v1(NEW.actor_id,NEW.session_id,"
            "NEW.authenticated_at)"
        )
        >= 2
    )


def test_restore_begin_accepts_only_its_options(monkeypatch):
    """--config, --backup-at and --reason; it runs as an operator command."""
    calls = []
    monkeypatch.setattr(
        "parishkit.stewardship.operator_commands.execute_operator",
        lambda args: calls.append(args) or 0,
    )
    arguments = ["restore-begin", "--config", "x", "--backup-at", "20541005T020000Z"]
    assert cli.main(arguments) == 0
    assert calls[0].backup_at == "20541005T020000Z" and calls[0].reason is None
    with pytest.raises(SystemExit):
        cli.main([*arguments, "--email", "a"])


def test_the_backup_time_is_a_set_name_or_an_instant_with_its_offset():
    """A set's UTC name or ISO 8601 with an offset; a bare local time is refused."""
    instant = datetime(2054, 10, 5, 2, tzinfo=UTC)
    assert operator_commands.parse_backup_time("20541005T020000Z") == instant
    assert operator_commands.parse_backup_time("2054-10-05T02:00:00Z") == instant
    assert operator_commands.parse_backup_time("2054-10-04T22:00:00-04:00") == instant
    for value in (None, "2054-10-05T02:00:00", "yesterday", "20541005T020000"):
        with pytest.raises(ConfigError):
            operator_commands.parse_backup_time(value)


def test_restore_begin_reports_an_open_review_as_already_open(monkeypatch):
    """A re-run for the open review's backup says so and names it (#799)."""
    from contextlib import nullcontext
    from uuid import uuid4

    from parishkit.stewardship import runtime_database
    from parishkit.stewardship.campaigns import restore_review
    from parishkit.stewardship.deployment import ServiceRole

    restore_id, instant = uuid4(), datetime(2054, 10, 5, 2, tzinfo=UTC)
    monkeypatch.setattr(
        operator_commands,
        "admit_offline_service",
        lambda configuration: ServiceRole.ADMIN_RECOVERY,
    )
    monkeypatch.setattr(
        operator_commands, "RuntimeLayout", lambda c: type("L", (), {"interlock": None})
    )
    monkeypatch.setattr(
        operator_commands, "StartupLease", lambda *a, **k: nullcontext()
    )
    monkeypatch.setattr(
        operator_commands, "configure_operator_database", lambda c: None
    )
    monkeypatch.setattr(runtime_database, "admit_offline_database", lambda c: None)
    for started in (True, False):
        monkeypatch.setattr(
            restore_review,
            "begin_review",
            lambda started=started, **values: restore_review.ReviewStart(
                restore_id, instant, started, None
            ),
        )
        assert operator_commands.restore_begin_command(
            object(), backup_at="20541005T020000Z", reason="restore"
        ) == {
            "restore_review_started": started,
            "restore_review_already_open": not started,
            "restore_id": str(restore_id),
            "backup_at": instant.isoformat(),
        }


def test_restore_begin_refuses_a_bad_time_before_any_admission():
    """The time is checked before the profile or the database is touched."""
    with pytest.raises(ConfigError):
        operator_commands.restore_begin_command(object(), backup_at="soon", reason="")


def test_no_pk_admin_session_can_be_approved_during_a_review():
    """The runbook's restore ends every automation session, and the gate
    closes the approval page until the release, so the review is worked in a
    browser and pk-admin is paired again after it (#3754)."""
    from types import SimpleNamespace

    from django.test import RequestFactory
    from django.urls import reverse

    from parishkit.stewardship.accounts import access_gate

    gate = access_gate.AccessGateMiddleware(lambda request: None)
    administrator = SimpleNamespace(roles={"administrator"})
    path = reverse("admin:automation_approval")

    def answer(request):
        """The gate's answer to an Administrator while the review is open."""
        return gate._unavailable(request, "maintenance", True, administrator)

    read = answer(RequestFactory().get(path))
    assert (read.status_code, read["Location"]) == (302, "/admin/maintenance")
    assert answer(RequestFactory().post(path)).status_code == 503
    assert answer(RequestFactory().post("/admin/maintenance")) is None


def test_each_send_offers_pk_admin_two_forms_it_can_tell_apart():
    """A row's two previews share one hidden action, so each has an id of
    its own: pk-admin refuses a name that fits two forms (#3754)."""
    from types import SimpleNamespace

    from django.template.loader import render_to_string

    from parishkit.automation.extract import extract
    from parishkit.stewardship.admin_automation import MARKUP

    group = SimpleNamespace(
        definition_id=7,
        kind="initial",
        due_at=None,
        reachable=2,
        inert=0,
        unreviewed=2,
        assumed=0,
        resend=0,
        reason_id="reason-7",
        resend_blocked="",
    )
    html = render_to_string(
        "stewardship/components/held-email-groups.html",
        {"groups": [group], "step": {}, "page_url": "/admin/maintenance"},
    )
    page = extract(html, markup=MARKUP, resolve_link=lambda href: {"url": href})
    [row] = page["tables"][0]["rows"]
    assert {
        form["id"]: form["hidden"]["group_action"]
        for form in row["forms"]
        if form["hidden"]["action"] == "group-preview"
    } == {"restore-group-assume-7": "assume", "restore-group-resend-7": "resend"}
    assert len(row["forms"]) == 2


def test_the_pages_read_the_sign_in_instant_in_the_decisions_transaction(monkeypatch):
    """A preview only checks it, in a transaction of its own; a confirm hands
    the domain a call to make inside the one that records the decision, and
    a pk-admin command's correlation id with it (#3754)."""
    from contextlib import nullcontext
    from types import SimpleNamespace
    from uuid import uuid4

    from parishkit.stewardship.accounts import restore_review_views as views

    calls, settled = [], {}
    monkeypatch.setattr(views.transaction, "atomic", lambda: nullcontext())
    monkeypatch.setattr(
        views,
        "sign_in_instant",
        lambda request, record=True: calls.append(record) or "the instant",
    )
    monkeypatch.setattr(
        views.review, "settle_group", lambda **values: settled.update(values) or 2
    )
    group = SimpleNamespace(
        definition_id=uuid4(), resend_blocked="", count=lambda action: 2
    )
    request = SimpleNamespace(
        portal_session=SimpleNamespace(pk=uuid4()),
        POST={
            "action": "group-preview",
            "definition": str(group.definition_id),
            "group_action": "assume",
        },
    )
    assert views._group_step(request, [group], uuid4())["group"] is group
    assert calls == [False]
    request.POST |= {"action": "group-confirm", "count": "2", "evidence": "Seen."}
    request.automation_correlation = uuid4()
    assert views._group_step(request, [group], uuid4())["settled"] == 2
    # Not read yet: the domain reads it in its own transaction.
    assert calls == [False]
    assert settled["authenticated_at"]() == "the instant" and calls == [False, True]
    assert settled["correlation_id"] == request.automation_correlation
    # A browser's request carries none, and each step gets a new one.
    del request.automation_correlation
    first, second = views._correlation(request), views._correlation(request)
    assert first != second


def test_the_domain_reads_a_callable_instant_only_before_it_writes():
    """After every refusal and replay, so none of those reports an action."""
    source = OWNER.read_text(encoding="utf-8")
    for function, last_check, write in (
        ("settle_group", "raise RESEND_BLOCKS[", "RestoreHoldResolution.objects"),
        ("release_review", "raise StaleRecordError(", "RuntimeTransition.objects.cr"),
    ):
        body = source.split(f"def {function}(")[1].split("\ndef ")[0]
        read = body.index("authenticated_at = _instant(authenticated_at)")
        assert body.index("with _review_transaction(") < read
        assert body.rindex(last_check) < read
        assert read < body.rindex(write)
