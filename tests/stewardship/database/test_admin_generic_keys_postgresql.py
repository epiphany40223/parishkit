"""Integration key changes through ``pk-admin post`` (#2779 slice 2f).

A settings page's Save with a new key and its Finish switching to the new
key, posted through the generic dispatcher over the same isolated
credential roles and installer as the settings page's own tests
(test_integration_inline_keys_postgresql's ``working``). Both are policy
changes: the page's own path records the automation ``policy_change``
notice and observes ``automation_policy_change`` in the change's durable
transaction, as the retired ``integration key replace`` and
``finish-switching`` commands did; a repeat records none. The key arrives
only as a ``--secret`` frame and never appears in any output.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import base64
from uuid import UUID

import pytest

from parishkit.stewardship.accounts.automation_models import AutomationNotice
from parishkit.stewardship.accounts.integration_credentials import selection_key
from parishkit.stewardship.accounts.key_files import file_fingerprint
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.accounts.secret_models import SecretReplacementRequest
from parishkit.stewardship.jobs.operational_models import OperationalIncident

from . import test_admin_generic_postgresql as generic_tests
from .admin_cli_helpers.generic import generic
from .admin_cli_helpers.integration_keys import existing_web_login
from .automation_builders import paired
from .test_configuration_service_postgresql import (  # noqa: F401
    as_config_installer,
    config_role,
)
from .test_credential_isolation_postgresql import identity, isolated_roles  # noqa: F401
from .test_integration_inline_keys_postgresql import (  # noqa: F401
    CANDIDATE,
    PRIOR,
    _record,
    failed_switch,
    install,
    installed,
    working,
)
from .test_integration_views_postgresql import handoff  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def frame(value):
    """The key frame the host wrapper sends for ``--secret candidate=-``."""
    return b"pk-admin-secret/1 " + base64.b64encode(value) + b"\n"


def policy_notices():
    """The automation ``policy_change`` notices and incidents recorded."""
    return (
        AutomationNotice.objects.filter(kind="policy_change").count(),
        OperationalIncident.objects.filter(kind="automation_policy_change").count(),
    )


@pytest.fixture
def run(working, monkeypatch, tmp_path):
    """Generic commands on the web login the key fixture already owns."""
    monkeypatch.setattr(generic_tests, "task_login", existing_web_login)
    return generic(working["service"], monkeypatch, tmp_path)


def no_key_printed(run):
    """Nothing printed names the key or either fingerprint."""
    for output in run.outputs:
        for value in (
            CANDIDATE.decode(),
            PRIOR.decode(),
            file_fingerprint(CANDIDATE),
            file_fingerprint(PRIOR),
        ):
            assert value not in output


def test_a_key_saved_through_post_records_the_policy_notice(working, run):
    """Save with a pasted key stages it and records its selection request
    with the policy notice and incident, as ``integration key replace``
    did; the key never appears in any output."""
    _, secret, row = paired(working["service"])
    code, page, _ = run(
        "get", "integration_settings", "target=parishsoft", secret=secret
    )
    assert code == 0, page
    # Staging the key is privileged: without --yes the seam refuses it.
    code, refused, _ = run(
        "post",
        "--from",
        run.save(page, "parishsoft"),
        "--form",
        "integration-form",
        "--secret",
        "candidate=-",
        secret=secret,
        answer=frame(CANDIDATE),
    )
    assert code == 4 and refused["error"]["code"] == "confirmation_required"
    assert not SecretReplacementRequest.objects.exists()
    code, landed, err = run(
        "post",
        "--from",
        run.save(page, "parishsoft"),
        "--form",
        "integration-form",
        "--secret",
        "candidate=-",
        "--yes",
        secret=secret,
        answer=frame(CANDIDATE),
    )
    assert code == 0, (landed, err)
    staged = SecretReplacementRequest.objects.get()
    assert staged.automation_session_id == row.pk
    selection = ConfigurationChangeRequest.objects.get(
        request_key=selection_key(staged.pk)
    )
    assert selection.patch[0]["values"] == {
        "credential_fingerprint": file_fingerprint(CANDIDATE)
    }
    assert policy_notices() == (1, 1)
    [notice] = AutomationNotice.objects.filter(kind="policy_change")
    assert notice.automation_session_id == row.pk
    assert notice.command_type == "admin_cmd_post"
    # The installer, then the consumer, then the selection: as for the page.
    assert installed(working).state == "applied"
    assert install(working, selection.pk).state == "applied"
    values = _record(working)["values"]
    assert values["credential_fingerprint"] == file_fingerprint(CANDIDATE)
    no_key_printed(run)


def test_finish_switching_through_post_records_the_policy_notice(working, run):
    """Finish switching's review, then its Apply with ``--yes``, records the
    page's request with the policy notice; the same Apply again returns the
    first request and records no second notice."""
    failed_switch(working)
    _, secret, _ = paired(working["service"])
    code, page, _ = run(
        "get", "integration_settings", "target=parishsoft", secret=secret
    )
    assert code == 0, page
    [finish] = [
        item
        for item in page["forms"]
        if (item.get("hidden") or {}).get("action") == "finish"
    ]
    code, review, err = run(
        "post",
        "--from",
        run.save(page, "parishsoft"),
        "--form",
        finish["id"],
        secret=secret,
    )
    assert code == 0, (review, err)
    [apply] = [
        item
        for item in review["forms"]
        if (item.get("hidden") or {}).get("request_id")
        and (item.get("hidden") or {}).get("action") == "confirm"
    ]
    assert apply["confirm"] == "privileged", apply
    assert policy_notices() == (0, 0)
    saved = run.save(review, "finish-review")
    known = set(ConfigurationChangeRequest.objects.values_list("pk", flat=True))
    code, landed, err = run(
        "post", "--from", saved, "--form", apply["id"], "--yes", secret=secret
    )
    assert code == 0 and landed["outcome"]["result"] == "saved", (landed, err)
    [request] = ConfigurationChangeRequest.objects.exclude(pk__in=known)
    assert policy_notices() == (1, 1)
    code, again, _ = run(
        "post", "--from", saved, "--form", apply["id"], "--yes", secret=secret
    )
    assert code == 0, again
    assert list(ConfigurationChangeRequest.objects.exclude(pk__in=known)) == [request]
    assert policy_notices() == (1, 1)
    assert install(working, UUID(str(request.pk))).state == "applied"
    values = _record(working)["values"]
    assert values["credential_fingerprint"] == file_fingerprint(CANDIDATE)
    no_key_printed(run)
