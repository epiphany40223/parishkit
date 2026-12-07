"""``pk-admin users preview`` and ``users confirm`` (#952).

Process admission is replaced by the test's own Django assembly, as in
test_admin_status_cli_postgresql.py; everything after it is the real command
line on the restricted web login with exactly its grants, including the
upgrade's names definer the web reads. ``users preview`` and ``users
confirm`` change users through the Users page's own code (slice 5); the
Users page itself is read with ``pk-admin get users`` (#2780).
"""

import json
from uuid import UUID, uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship import admin_cli
from parishkit.stewardship.accounts.policy_models import PortalUser
from parishkit.stewardship.deployment import ServiceRole

from ..policy_factory import address, domain
from .admin_cli_helpers.status import admin, one, views  # noqa: F401
from .automation_builders import paired
from .test_background_grants_postgresql import task_login
from .user_builders import add_rules, identity, signed_in_before

pytestmark = pytest.mark.django_db(transaction=True)

ADMIN = "admin@example.org"


def sample(service, google):
    """Rules of every kind, a domain colleague who signed in, a disabled one.

    Returns an approved full-scope session's browser and secret, signed in
    as the deployment's Administrator.
    """
    add_rules(
        service.store,
        address("second@example.org", ("administrator", "staff")),
        address("leader@example.org", ("ministry_leader",)),
        address("blocked@example.org", ()),
        domain("example.org", ("ministry_leader", "staff")),
    )
    # A colleague with no exact rule signed in through the domain rule before
    # the users swap (#952).
    signed_in_before("colleague@example.org", hosted="example.org")
    identity("idle@example.org", hosted="example.org", disabled=True)
    google[0].update(email=ADMIN, sub="synthetic-google-subject")
    browser, secret, _ = paired(service)
    return browser, secret


def test_web_reads_parishsoft_names_only_for_the_upgrade_addresses(
    admin,  # noqa: F811
    google,
):
    """The names definer discloses nothing beyond the upgrade's addresses.

    Called directly under the web login, it takes no address and answers
    only for the active rules' and recorded identities' addresses, with
    their ParishSoft Names (the fixture's "Example N, Leader", unlike any
    local part): a Member address outside them yields nothing.
    """
    from parishkit.stewardship.source.models import SourceCurrent, SourceMutationLease

    from .leader_builders import leader, with_leaders
    from .response_builders import response_source
    from .test_source_families_postgresql import publish

    sample(admin.service, google)
    SourceMutationLease.objects.get_or_create(singleton=True)
    SourceCurrent.objects.get_or_create(singleton=True)
    publish(
        with_leaders(
            response_source(),
            [
                leader("leader@example.org", 9),
                leader("blocked@example.org", 9),
                leader("colleague@example.org", 9),
                # A Member address no rule or identity names.
                leader("outside@example.org", 9),
            ],
        )
    )
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "SELECT address, names FROM public.stewardship_member_names_v1()"
        )
        names = {
            address: json.loads(value) if isinstance(value, str) else value
            for address, value in cursor.fetchall()
        }
        # There is no form that takes an address to look up.
        with pytest.raises(DatabaseError), transaction.atomic():
            cursor.execute(
                "SELECT public.stewardship_member_names_v1(%s)",
                ["outside@example.org"],
            )
    assert names == {
        "leader@example.org": ["Example 0, Leader"],
        "blocked@example.org": ["Example 1, Leader"],
        "colleague@example.org": ["Example 2, Leader"],
    }


def _changes(*entries):
    """A ``users preview`` change document."""
    return json.dumps({"users": list(entries)})


def test_users_preview_and_confirm_change_users_as_the_page(admin, google):  # noqa: F811
    """Add, change and delete users from the command line, through the page's code.

    The preview prints each user's Name and role before and after and
    changes nothing; confirming records the request with the command's and
    the page's audit events. Granting Administrator is high impact: it leaves
    the automation policy-change notice and the usual security event.
    """
    from parishkit.stewardship.accounts.automation_models import AutomationNotice
    from parishkit.stewardship.accounts.configuration_installation import (
        install_request,
    )
    from parishkit.stewardship.accounts.policy_models import PolicySecurityEvent
    from parishkit.stewardship.audit.models import AuditEvent

    from .user_builders import convert, user_id, users

    _, secret = sample(admin.service, google)
    store = admin.service.store
    convert(store)
    version = store.active().digest
    leader = user_id(store, "leader@example.org")
    second = user_id(store, "second@example.org")
    changes = _changes(
        {"email": "New@Example.org", "name": "New, Nell"},
        {"id": leader, "role": "administrator"},
        {"id": second, "delete": True},
    )
    code, document = one(
        admin,
        "users",
        "preview",
        "--expected-version",
        version,
        "--changes",
        changes,
        secret=secret,
    )
    assert code == 0 and document["ok"], document
    result = document["result"]
    assert set(result) == set(admin_cli.BY_NAME["users preview"].result_fields)
    assert result["high_impact"] is True
    by_email = {change["email"]: change for change in result["changes"]}
    assert by_email["new@example.org"]["after"] == {
        "name": "New, Nell",
        "role": "ministry_leader",
    }
    assert by_email["new@example.org"]["other_names"] == 0
    assert by_email["leader@example.org"]["after"]["role"] == "administrator"
    assert by_email["second@example.org"]["operation"] == "remove"
    # Nothing changed yet.
    assert "new@example.org" not in users(store)
    code, document = one(
        admin,
        "users",
        "confirm",
        "--token",
        result["preview"]["token"],
        secret=secret,
    )
    assert code == 0 and document["ok"] and document["result"]["created"], document
    request_id = document["result"]["request"]["request_id"]
    receipt = install_request(
        store, request_id=UUID(request_id), correlation_id=uuid4()
    )
    assert receipt.state == "applied"
    assert users(store)["new@example.org"] == ("New, Nell", "ministry_leader")
    assert users(store)["leader@example.org"][1] == "administrator"
    assert "second@example.org" not in users(store)
    for event_type in ("admin_cmd_users_confirm", "user_change_requested"):
        assert AuditEvent.objects.filter(event_type=event_type).count() == 1
    assert AutomationNotice.objects.filter(kind="policy_change").count() == 1
    assert PolicySecurityEvent.objects.filter(
        target="leader@example.org", kind="administrator_granted"
    ).exists()
    # A stale version, and a change that leaves no Administrator, are refused.
    code, document = one(
        admin,
        "users",
        "preview",
        "--expected-version",
        version,
        "--changes",
        _changes({"id": leader, "name": "Lee"}),
        secret=secret,
    )
    assert code != 0 and document["error"]["code"] == "stale_version", document
    code, document = one(
        admin,
        "users",
        "preview",
        "--expected-version",
        store.active().digest,
        "--changes",
        _changes(
            {"id": user_id(store, ADMIN), "delete": True},
            {"id": user_id(store, "leader@example.org"), "role": "staff"},
        ),
        secret=secret,
    )
    assert code == 1 and document["error"]["code"] == "invalid", document
    assert "users" in json.dumps(document["error"])
    # The session acts as its Administrator, who may not demote or delete
    # their own user even while another Administrator (leader) remains.
    for entry in (
        {"id": user_id(store, ADMIN), "delete": True},
        {"id": user_id(store, ADMIN), "role": "staff"},
    ):
        code, document = one(
            admin,
            "users",
            "preview",
            "--expected-version",
            store.active().digest,
            "--changes",
            _changes(entry),
            secret=secret,
        )
        assert code == 1 and document["error"]["code"] == "invalid", document
        assert "your own Administrator role" in json.dumps(document["error"])
    assert users(store)[ADMIN][1] == "administrator"


def test_users_preview_looks_up_a_new_users_name_for_a_live_session(
    admin,  # noqa: F811
    google,
    monkeypatch,
):
    """A new user without a Name gets the ParishSoft default, under the session.

    The lookup definer receives the command session's key
    (``caller.session.session_key``, its portal-session row's
    ``session_id``). Within the idle limit it answers and audits the lookup;
    once that row is past the 60-minute idle limit (aged by another
    connection after admission, so only the definer sees it) it refuses,
    and the preview is ``session_ended`` (exit 5) with nothing audited.
    """
    import psycopg

    from parishkit.stewardship import admin_users
    from parishkit.stewardship.audit.models import AuditEvent
    from parishkit.stewardship.source.models import SourceCurrent, SourceMutationLease

    from .leader_builders import leader, with_leaders
    from .response_builders import response_source
    from .test_source_families_postgresql import publish
    from .user_builders import convert

    _, secret = sample(admin.service, google)
    store = admin.service.store
    convert(store)
    SourceMutationLease.objects.get_or_create(singleton=True)
    SourceCurrent.objects.get_or_create(singleton=True)
    publish(with_leaders(response_source(), [leader("Nell@Example.org", 9)]))
    admin_id = PortalUser.objects.get(email=ADMIN).pk
    lookups = AuditEvent.objects.filter(
        event_type="user_names_looked_up", actor_id=admin_id
    )
    version = store.active().digest
    preview = (
        "users",
        "preview",
        "--expected-version",
        version,
        "--changes",
        _changes({"email": "nell@example.org"}),
    )
    code, document = one(admin, *preview, secret=secret)
    assert code == 0 and document["ok"], document
    (change,) = document["result"]["changes"]
    assert change["after"] == {"name": "Example 0, Leader", "role": "ministry_leader"}
    assert change["other_names"] == 0
    assert lookups.count() == 1

    owner = dict(connection.settings_dict)
    real_parse = admin_users.parse_users

    def idle(text):
        """After admission, age this Administrator's sessions past idle."""
        with psycopg.connect(
            host=owner["HOST"],
            port=owner["PORT"],
            user=owner["USER"],
            password=owner["PASSWORD"],
            dbname=owner["NAME"],
        ) as other:
            other.execute("SET lock_timeout = '10s'")
            other.execute("SET session_replication_role = replica")
            other.execute(
                # A row's activity is never before its sign-in (a CHECK).
                "UPDATE stewardship_portal_session SET authenticated_at="
                "least(authenticated_at, clock_timestamp()-interval '61 minutes'),"
                " last_activity_at=clock_timestamp()-interval '61 minutes' "
                "WHERE principal_id=%s AND revoked_at IS NULL",
                [admin_id],
            )
        return real_parse(text)

    monkeypatch.setattr(admin_users, "parse_users", idle)
    code, document = one(admin, *preview, secret=secret)
    assert code == 5 and document["error"]["code"] == "session_ended", document
    assert lookups.count() == 1
