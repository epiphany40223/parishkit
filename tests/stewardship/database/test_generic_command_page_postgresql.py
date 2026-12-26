"""A generic pk-admin command's failure and refusal entries name its page (#2892).

A failing ``pk-admin get`` or ``post`` recorded its command as the verb and
the page in one value (``post delivery_control``), which the command key's
word shape refuses, so its durable ``admin_command_failed`` entry was never
written. Migration 0220 lets the ``failure`` and ``refusal`` schemas of
``stewardship_safe_context_v1`` hold the page on its own ``page`` key, only
with a generic verb's ``command``. These tests prove a failing ``get`` and
``post`` and a refused ``post`` leave their durable entries on the web's
restricted login, that System logs reads them, that SQL admits what Python
builds and refuses other pages, and that the file's closing DO block
refuses the definition it replaces (0219's), rights it should not have and
changed grants.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import json
from pathlib import Path

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship import admin_automation, admin_cli
from parishkit.stewardship.accounts.automation_models import AutomationSession
from parishkit.stewardship.accounts.automation_sessions import secret_digest
from parishkit.stewardship.accounts.policy_models import PortalUser
from parishkit.stewardship.audit.log_details import explain
from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.audit.schemas import ContextKind, sanitize
from parishkit.stewardship.observability import FailureKind

from .admin_cli_helpers.generic import runner
from .admin_cli_helpers.go_live import approved
from .earlier_guards import CONTEXT_BEFORE_0272
from .snapshots import db_snapshots  # noqa: F401
from .test_withdrawal_postgresql import (  # noqa: F401
    bootstrapped,
    config_role,
    ready_cleanup,
    ready_links,
    scheduled,
    setup_service,
)

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
FROZEN = (MIGRATIONS / "0220_generic_command_page.sql").read_text(encoding="utf-8")
SNAPSHOT_START = FROZEN.index("SELECT set_config('stewardship.migration_0220_acl'")
# The file's grants snapshot and its closing DO block, run together, on the whole
# body of the audit check, which 0272 (#3904) split.
SNAPSHOT = (
    CONTEXT_BEFORE_0272
    + FROZEN[SNAPSHOT_START : FROZEN.index(";\n", SNAPSHOT_START) + 1]
)
CHECK = FROZEN[FROZEN.index("DO $check$") :]
# The text the forced error carries; no row may show it.
PRIVATE = "private-value jane@example.org"


def safe(schema, context):
    """Whether ``stewardship_safe_context_v1`` admits ``context``."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.stewardship_safe_context_v1(%s, %s::jsonb)",
            [schema, json.dumps(context)],
        )
        return cursor.fetchone()[0]


def failures():
    """Every ``admin_command_failed`` row, read as the schema owner."""
    return list(OperationalLog.objects.filter(event="admin_command_failed"))


def test_failing_get_and_post_leave_their_entries(scheduled, monkeypatch, tmp_path):
    """Each unexpected failure writes one ERROR entry naming the verb and the
    page, under the document's correlation id, with no exception text, and
    System logs reads it as the operator typed the command."""
    login, service, _ = scheduled.arguments
    run = runner(service, monkeypatch, tmp_path, scheduled.ring)
    secret = approved(service, login)

    def broken(self, invocation, request):
        """Fail before the request is dispatched: nothing is sent."""
        raise RuntimeError(PRIVATE)

    monkeypatch.setattr(admin_automation.StewardshipAdapter, "prepare", broken)
    for argv in (
        ("get", "delivery_control"),
        ("post", "delivery_control", "--form", "preview_pause", "reason=Hold"),
    ):
        code, document, _ = run(*argv, secret=secret)
        assert (code, document["error"]["code"]) == (3, "internal"), argv
        # This invocation's one entry (the log keeps every row for good).
        [row] = [
            row
            for row in failures()
            if str(row.correlation_id) == document["correlation_id"]
        ]
        assert (row.level, row.schema, row.actor_id) == ("ERROR", "failure", None)
        assert row.context == {
            "failure": "admin_command",
            "failure_kind": "unexpected_failure",
            "command": argv[0],
            "page": "delivery_control",
        }
        assert "private" not in json.dumps(row.context)
        assert (
            f"Details: command: {argv[0]} delivery_control; "
            "category: unexpected failure." in explain(row.schema, row.context)
        )
    assert len(failures()) == 2


def test_a_refused_generic_post_leaves_its_refusal_entry(
    scheduled, monkeypatch, tmp_path
):
    """A read-only session's post is refused (exit 1) before anything is
    sent; its durable refusal names the verb and the page, with the session's
    Administrator as actor."""
    login, service, _ = scheduled.arguments
    run = runner(service, monkeypatch, tmp_path, scheduled.ring)
    reader = approved(service, login, scope="read-only")
    code, document, _ = run(
        "post",
        "delivery_control",
        "--form",
        "preview_pause",
        "reason=Hold",
        secret=reader,
    )
    assert code == 1 and document["error"]["code"] == "denied"
    [row] = OperationalLog.objects.filter(event="admin_input_refused")
    # The Administrator who signed in and approved the session, whose
    # PortalUser the session acts as.
    session = AutomationSession.objects.get(secret_digest=secret_digest(reader))
    administrator = login.portal_session.principal_id
    assert session.principal_id == administrator
    assert PortalUser.objects.filter(pk=administrator).exists()
    assert row.schema == "refusal" and row.actor_id == administrator
    assert str(row.correlation_id) == document["correlation_id"]
    assert row.context["command"] == "post"
    assert row.context["page"] == "delivery_control"
    assert "route" not in row.context
    assert explain(row.schema, row.context).startswith(
        "pk-admin post delivery_control: "
    )


def test_sql_admits_what_python_builds():
    """Python's own contexts pass SQL: a failure and a refusal with a page,
    a catalog command without one, and an action's page number."""
    for verb in ("pages", "get", "post", "help"):
        spec = admin_automation.StewardshipAdapter._spec(verb, "delivery_control")
        context = admin_cli.failure_context(
            spec, RuntimeError(PRIVATE), changed=False, committed=False
        )
        assert context["page"] == "delivery_control"
        assert safe("failure", context)
        record = admin_cli.refusal_record(spec, None, "usage")
        assert safe("refusal", record.context())
    assert safe(
        "failure",
        sanitize(
            ContextKind.FAILURE,
            {
                "failure": "admin_command",
                "failure_kind": FailureKind.UNEXPECTED,
                "command": "login wait",
            },
        ),
    )
    assert safe("action", sanitize(ContextKind.ACTION, {"page": 3}))


@pytest.mark.parametrize(
    ("schema", "context"),
    [
        # The old combined value, which the command shape refuses.
        ("failure", {"failure": "admin_command", "command": "post delivery_control"}),
        # A page outside an Admin URL name's shape.
        ("failure", {"command": "post", "page": "Delivery_Control"}),
        ("failure", {"command": "post", "page": "delivery-control"}),
        ("failure", {"command": "post", "page": "admin:delivery_control"}),
        ("failure", {"command": "post", "page": "x" * 65}),
        ("failure", {"command": "post", "page": 2}),
        ("refusal", {"command": "get", "page": "Index", "reason": "denied"}),
        # A page only with a generic verb.
        ("failure", {"command": "whoami", "page": "index"}),
        ("failure", {"page": "index"}),
        ("refusal", {"command": "whoami", "page": "index", "reason": "denied"}),
        ("refusal", {"route": "admin:index", "page": "index", "reason": "denied"}),
        # Only the failure and refusal schemas hold a named page; an
        # action's page is a page number.
        ("action", {"page": "index"}),
        ("timeout", {"page": "index"}),
    ],
)
def test_sql_refuses_other_pages(schema, context):
    """SQL holds the shape and the verb rule; Python the registered names."""
    assert safe(schema, context) is False


def test_the_do_block_passes_installed_and_refuses_each_missing_part():
    """Installed it passes; 0219's body, definer rights or a grant change fail."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(SNAPSHOT)
        cursor.execute(CHECK)
        transaction.set_rollback(True)
    old = (MIGRATIONS / "0219_origin_check_timeout.sql").read_text(encoding="utf-8")
    start = old.index("CREATE OR REPLACE FUNCTION public.stewardship_safe_context_v1(")
    before = old[start : old.index("END $_$;", start) + len("END $_$;")]
    for change in (
        before,
        "ALTER FUNCTION public.stewardship_safe_context_v1(text,jsonb) "
        "SECURITY DEFINER",
        "ALTER FUNCTION public.stewardship_safe_context_v1(text,jsonb) VOLATILE",
        "ALTER FUNCTION public.stewardship_safe_context_v1(text,jsonb) "
        "RESET search_path",
    ):
        with (
            pytest.raises(DatabaseError, match="Migration 0220"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(SNAPSHOT)
            cursor.execute(change)
            cursor.execute(CHECK)
    with (
        pytest.raises(DatabaseError, match="Migration 0220: .* grants"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(SNAPSHOT)
        cursor.execute(
            "REVOKE ALL ON FUNCTION public.stewardship_safe_context_v1(text,jsonb) "
            "FROM PUBLIC"
        )
        cursor.execute(CHECK)
