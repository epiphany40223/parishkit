"""Portal users through ``pk-admin get``/``post`` (#2780).

The retired ``users list`` and ``users timeline`` commands read the Portal
users pages; ``pk-admin`` now reads them through the pages themselves, on
the web's restricted login (``test_admin_generic_postgresql`` runs the
dispatcher): ``get users`` and ``get user_timeline`` (personal data, so
only to ``--out`` from a full-scope session) and the Timeline's filters as
the page's query. New user's and Edit user's Save with their review
dialog's Apply work through ``post`` too, each the pages' own
configuration request; a high-impact change (granting Administrator)
records the automation ``policy_change`` notice and its incident in the
page's own path, as the retired ``users confirm`` did (#2779). Import
Ministry leaders and Email Ministry leaders are proved beside their page
tests (test_leader_import_postgresql.py and
test_leader_emails_cli_postgresql.py).
"""

import json
from uuid import uuid4

import pytest

from parishkit.stewardship.accounts.automation_models import AutomationNotice
from parishkit.stewardship.accounts.configuration_installation import install_request
from parishkit.stewardship.accounts.policy_models import PolicySecurityEvent
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.jobs.operational_models import OperationalIncident

from ..policy_factory import address, domain, user
from .admin_cli_helpers.generic import form, generic, out
from .automation_builders import paired
from .campaign_builders import change
from .user_builders import (
    add_rules,
    convert,
    identity,
    signed_in_before,
    user_id,
    users,
)

pytestmark = pytest.mark.django_db(transaction=True)

ADMIN = "admin@example.org"


def sample(service, google):
    """Users of every role, converted from rules; a full-scope session's secret.

    The deployment's Administrator signs in, as on the approval page.
    """
    add_rules(
        service.store,
        address("second@example.org", ("administrator", "staff")),
        address("leader@example.org", ("ministry_leader",)),
        domain("example.org", ("ministry_leader", "staff")),
    )
    signed_in_before("colleague@example.org", hosted="example.org")
    identity("idle@example.org", hosted="example.org", disabled=True)
    google[0].update(email=ADMIN, sub="synthetic-google-subject")
    convert(service.store)
    _, secret, _ = paired(service)
    return secret


def events(kind):
    """How many audit events of ``kind`` are recorded."""
    return AuditEvent.objects.filter(event_type=kind).count()


def policy_notices():
    """The automation ``policy_change`` notices and incidents recorded."""
    return (
        AutomationNotice.objects.filter(kind="policy_change").count(),
        OperationalIncident.objects.filter(kind="automation_policy_change").count(),
    )


def applied(store, known):
    """Install the one configuration request made since ``known``."""
    [request] = ConfigurationChangeRequest.objects.exclude(pk__in=known)
    receipt = install_request(store, request_id=request.pk, correlation_id=uuid4())
    assert receipt.state == "applied"
    return request


def requests():
    """The configuration requests recorded so far, by id."""
    return set(ConfigurationChangeRequest.objects.values_list("pk", flat=True))


def test_users_and_a_timeline_are_read_through_get(
    auth_service, google, monkeypatch, tmp_path
):
    """``get users`` lists every user; ``get user_timeline`` reads one, and
    its filter form narrows it; a read-only session may read neither."""
    secret = sample(auth_service, google)
    run = generic(auth_service, monkeypatch, tmp_path)
    _, reader, _ = paired(auth_service, scope="read-only")
    viewed = events("portal_users_viewed")
    code, page, summary = out(run, "get", "users", secret=secret)
    assert code == 0, summary
    text = json.dumps(page)
    for email in (ADMIN, "second@example.org", "leader@example.org"):
        assert email in text
    assert events("portal_users_viewed") == viewed + 1
    code, page, summary = out(run, "get", "users", secret=reader)
    assert code == 1 and page is None and summary["error"]["code"] == "denied"

    leader = user_id(auth_service.store, "leader@example.org")
    code, timeline, summary = out(
        run, "get", "user_timeline", f"user_id={leader}", secret=secret
    )
    assert code == 0, summary
    assert timeline["page"]["name"] == "user_timeline"
    assert "Became a user" in json.dumps(timeline)
    assert events("user_timeline_viewed") == 1
    # The filters are the page's query: its GET form's Apply and Clear are
    # both unnamed submitters, so the query is given to get directly.
    [kind] = [
        field
        for field in form(timeline, "table-filters")["fields"]
        if field["name"] == "kind"
    ]
    other = next(
        choice["value"]
        for choice in kind["choices"]
        if not choice.get("disabled") and choice["value"] not in ("all", "")
    )
    code, narrowed, summary = out(
        run, "get", "user_timeline", f"user_id={leader}", f"kind={other}", secret=secret
    )
    assert code == 0, summary
    assert narrowed["page"]["name"] == "user_timeline"
    assert events("user_timeline_viewed") == 2


def test_users_are_added_and_changed_through_post(
    auth_service, google, monkeypatch, tmp_path
):
    """New user and Edit user: Save draws the review, whose Apply records
    the pages' request; granting Administrator raises the portal's security
    event and records the automation policy notice, as demoting another
    Administrator does and a new Ministry leader does not; the same Apply
    again changes nothing."""
    secret = sample(auth_service, google)
    store = auth_service.store
    run = generic(auth_service, monkeypatch, tmp_path)

    # New user.
    code, entry, _ = run("get", "user_new", secret=secret)
    assert code == 0, entry
    # A user somebody else adds after the page was read refuses nothing (#4002).
    values = user("other@example.org", "ministry_leader")
    patch = [{"operation": "add", "section": "login_rules", **values}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    code, review, _ = run(
        "post",
        "--from",
        run.save(entry, "new"),
        "--form",
        "user-entry-form",
        "email=New@Example.org",
        "name=New, Nell",
        "role=ministry_leader",
        secret=secret,
    )
    assert code == 0 and review["outcome"]["result"] == "none", review
    assert "new@example.org" not in users(store)
    known = requests()
    code, landed, _ = run(
        "post",
        "--from",
        run.save(review, "new-review"),
        "--form",
        "user-review-apply",
        secret=secret,
    )
    assert code == 0 and landed["outcome"]["result"] == "saved", landed
    applied(store, known)
    assert users(store)["new@example.org"] == ("New, Nell", "ministry_leader")
    assert "other@example.org" in users(store)
    assert events("user_change_requested") == 1
    # Not a high-impact change: no policy notice.
    assert policy_notices() == (0, 0)

    # Edit user: grant Administrator.
    leader = user_id(store, "leader@example.org")
    code, entry, _ = run("get", "user_edit", f"user_id={leader}", secret=secret)
    assert code == 0, entry
    code, review, _ = run(
        "post",
        "--from",
        run.save(entry, "edit"),
        "--form",
        "user-entry-form",
        "role=administrator",
        secret=secret,
    )
    assert code == 0, review
    known = requests()
    saved = run.save(review, "edit-review")
    code, landed, _ = run(
        "post", "--from", saved, "--form", "user-review-apply", secret=secret
    )
    assert code == 0 and landed["outcome"]["result"] == "saved", landed
    applied(store, known)
    assert users(store)["leader@example.org"][1] == "administrator"
    # The portal's own security event, and the automation policy notice and
    # incident the page's path records for a session (#2779).
    assert PolicySecurityEvent.objects.filter(
        target="leader@example.org", kind="administrator_granted"
    ).exists()
    assert policy_notices() == (1, 1)
    [notice] = AutomationNotice.objects.filter(kind="policy_change")
    assert notice.command_type == "admin_cmd_post"
    # The same Apply again returns the first request and records nothing.
    known = requests()
    code, again, _ = run(
        "post", "--from", saved, "--form", "user-review-apply", secret=secret
    )
    assert code == 0 and again["outcome"]["result"] == "saved", again
    assert requests() == known
    assert policy_notices() == (1, 1)

    # Edit user: demote another Administrator, also high impact.
    second = user_id(store, "second@example.org")
    code, entry, _ = run("get", "user_edit", f"user_id={second}", secret=secret)
    assert code == 0, entry
    code, review, _ = run(
        "post",
        "--from",
        run.save(entry, "demote"),
        "--form",
        "user-entry-form",
        "role=staff",
        secret=secret,
    )
    assert code == 0, review
    known = requests()
    code, landed, _ = run(
        "post",
        "--from",
        run.save(review, "demote-review"),
        "--form",
        "user-review-apply",
        secret=secret,
    )
    assert code == 0 and landed["outcome"]["result"] == "saved", landed
    applied(store, known)
    assert users(store)["second@example.org"][1] == "staff"
    assert AutomationNotice.objects.filter(kind="policy_change").count() == 2


def row_form(page, address):
    """(table id, row index, form) of the Users table row for ``address``."""
    for table in page["tables"]:
        for index, row in enumerate(table["rows"]):
            if address in json.dumps(row["cells"]):
                [found] = row["forms"]
                return table["id"], index, found
    raise AssertionError(address)


def test_a_users_row_is_deleted_through_its_own_form(
    auth_service, google, monkeypatch, tmp_path
):
    """A deletable row's Delete is a server-rendered form of its own, marked
    destructive: refused without --yes, it deletes that one user with it,
    as the dialog's Confirm does; deleting an Administrator records the
    automation policy notice; the reader's own row offers no form."""
    secret = sample(auth_service, google)
    store = auth_service.store
    run = generic(auth_service, monkeypatch, tmp_path)
    code, page, summary = out(run, "get", "users", secret=secret)
    assert code == 0, summary
    for table in page["tables"]:
        for row in table["rows"]:
            if ADMIN in json.dumps(row["cells"]):
                assert row["forms"] == []
    table, index, delete = row_form(page, "second@example.org")
    assert delete["confirm"] == "destructive", delete
    assert delete["target"]["page"] == "user_delete"
    assert delete["hidden"]["user_id"] == user_id(store, "second@example.org")
    saved = run.save(page, "users")
    words = ("--table", table, "--row", str(index), "--form", delete["id"])
    known = requests()
    code, refused, _ = run("post", "--from", saved, *words, secret=secret)
    assert code == 4 and refused["error"]["code"] == "confirmation_required"
    assert requests() == known
    code, landed, err = run("post", "--from", saved, *words, "--yes", secret=secret)
    assert code == 0 and landed["outcome"]["result"] == "saved", (landed, err)
    applied(store, known)
    assert "second@example.org" not in users(store)
    assert events("user_change_requested") == 1
    assert policy_notices() == (1, 1)
