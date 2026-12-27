"""Bulk Family send (#430, the only path since #2520): settings, Compose, scans."""

import json
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship.deployment import (
    BULK_SEND_BATCH_VARIABLE,
    load_deployment,
)
from parishkit.stewardship.jobs import family_mail_bulk
from parishkit.stewardship.jobs.family_mail_bulk import BulkSettings
from parishkit.stewardship.jobs.scanning import RecentHints
from parishkit.stewardship.runtime_process import drained_task_types
from parishkit.stewardship.runtime_topology import render_runtime

from .test_deployment import config_file
from .test_runtime_topology import IMAGE, configuration_at

# The retired switch (#2520) and its variable, as a v1.33.0 deployment's
# rendered documents, operator YAML and upgrade environment may carry them.
RETIRED = "bulk_family_send"
RETIRED_VARIABLE = "PARISHKIT_STEWARDSHIP_BULK_FAMILY_SEND"


def test_the_batch_size_is_the_only_bulk_setting(tmp_path):
    """B defaults to 20; YAML or the environment sets it; the document keeps it."""
    from parishkit.stewardship.deployment_documents import deployment_document

    default = load_deployment(environ={})
    assert default.bulk_send_batch == 20
    assert not hasattr(default, RETIRED)
    path = config_file(tmp_path, {"bulk_send_batch": 10})
    configuration = load_deployment(path, environ={})
    assert configuration.bulk_send_batch == 10
    (tmp_path / "rendered").mkdir()
    rendered = config_file(
        tmp_path / "rendered", deployment_document(configuration)["deployment"]
    )
    assert load_deployment(rendered, environ={}).bulk_send_batch == 10
    batch = BULK_SEND_BATCH_VARIABLE
    assert load_deployment(environ={batch: "100"}).bulk_send_batch == 100
    # Empty means unset, as for the other rendered variables.
    assert load_deployment(path, environ={batch: ""}).bulk_send_batch == 10


@pytest.mark.parametrize("value", [True, False, "yes", 1, None])
def test_an_old_document_with_the_retired_switch_still_loads(tmp_path, value):
    """A v1.33.0 render (or operator YAML) keeps its switch: accepted, ignored."""
    from parishkit.stewardship.deployment_documents import deployment_document

    path = config_file(tmp_path, {RETIRED: value, "bulk_send_batch": 25})
    configuration = load_deployment(path, environ={})
    assert configuration.bulk_send_batch == 25
    # Re-rendered, the switch is gone and B stays.
    document = deployment_document(configuration)["deployment"]
    assert RETIRED not in document and document["bulk_send_batch"] == 25


@pytest.mark.parametrize("value", ["0", "1", "", "yes"])
def test_the_retired_variable_is_accepted_and_ignored(value):
    """Neither the old quick-stop "0" nor "1" changes anything, nor is refused."""
    configuration = load_deployment(environ={RETIRED_VARIABLE: value})
    assert configuration == load_deployment(environ={})


@pytest.mark.parametrize("value", ["0", "101", "x"])
def test_a_send_batch_outside_one_to_a_hundred_is_rejected(value):
    """B is bounded: every message in a crashed batch needs manual settling."""
    with pytest.raises(ConfigError, match="bulk_send_batch"):
        load_deployment(environ={BULK_SEND_BATCH_VARIABLE: value})


def _bytes(value):
    """A rendered document as bytes, whatever form the renderer returned."""
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        return value.encode()
    return json.dumps(value, sort_keys=True).encode()


# The deployment document's keys before #430, which a default deployment
# still renders: the bulk send needs no key unless B is not the default.
PRE_BULK_KEYS = {
    "schema_version",
    "profile",
    "service_role",
    "public_origin",
    "trusted_proxy_hops",
    "paths",
    "postgres",
    "valkey",
    "secrets",
    "authentication_limits",
    "runtime_budget",
    "runtime_network",
    "operational_alerts",
    "family_mail_transport",
    "mail_consumers",
}


def test_a_default_render_mentions_no_bulk_setting(tmp_path):
    """No rendered byte of a default deployment names a bulk key or variable."""
    from parishkit.stewardship.deployment_documents import deployment_document

    configuration = configuration_at(tmp_path, production=True)
    for mode in ("configured", "initial", "configured-slack"):
        compose, documents = render_runtime(
            configuration, image=IMAGE, provider_mode=mode
        )
        rendered = [json.dumps(compose).encode()] + [
            _bytes(value) for value in documents.values()
        ]
        assert not any(
            b"bulk" in value.lower() or b"BULK" in value for value in rendered
        )
    document = deployment_document(configuration)["deployment"]
    assert set(document) - {"credential_target"} == PRE_BULK_KEYS


def test_a_chosen_batch_is_rendered_into_documents_not_compose(tmp_path):
    """B reaches every service through its document; Compose passes no bulk
    variable, so there is nothing a recreation could switch (#2520)."""
    configuration = replace(
        configuration_at(tmp_path, production=True), bulk_send_batch=10
    )
    compose, documents = render_runtime(configuration, image=IMAGE)
    assert not any(
        "BULK" in name
        for service in compose["services"].values()
        for name in service.get("environment", {})
    )
    rendered = [_bytes(value) for value in documents.values()]
    assert any(b"bulk_send_batch" in value for value in rendered)
    assert not any(RETIRED.encode() in value for value in rendered)


def test_the_provisioning_record_never_holds_the_batch_size(tmp_path):
    """Whatever B is, the recorded inputs (and a rollback's) are the same."""
    from parishkit.stewardship.deployment_documents import deployment_document

    configuration = configuration_at(tmp_path, production=True)
    chosen = replace(configuration, bulk_send_batch=10)
    assert deployment_document(chosen, switches=False) == deployment_document(
        configuration, switches=False
    )
    assert deployment_document(chosen)["deployment"]["bulk_send_batch"] == 10


def test_bulk_settings_are_validated():
    """A malformed batch size fails before any task runs."""
    assert BulkSettings() == BulkSettings(20)
    for batch in (0, 101, "20", True):
        with pytest.raises(ValueError):
            BulkSettings(batch)


def test_a_send_goes_on_past_a_batch_that_finishes_nothing(monkeypatch):
    """Emails a batch skips (their Families just answered) do not end a real
    send while others are due; each email is tried once (#3933)."""
    monkeypatch.setattr(family_mail_bulk, "IDLE_POLL_SECONDS", 0)
    due = ["answered", "answered too", "waiting"]
    seen = []

    def step(exclude):
        """One batch of one email; only the last can be sent."""
        left = [name for name in due if name not in exclude]
        if not left:
            stop.set()
            return 0, ()
        seen.append(left[0])
        return int(left[0] == "waiting"), left[:1]

    stop = Event()
    assert family_mail_bulk._drain(step, stop, None) == 1
    assert seen == due


def test_the_scheduler_drains_delivery_only_with_the_batched_transport():
    """Preparation is always drained; per_message mail is hinted per Task."""
    batched = SimpleNamespace(family_mail_transport="batched")
    per_message = SimpleNamespace(family_mail_transport="per_message")
    assert drained_task_types(batched) == {"family_mail_prepare", "outbox_delivery"}
    assert drained_task_types(per_message) == {"family_mail_prepare"}


def row(task_type="outbox_delivery"):
    """A due TaskRun stand-in for the scan's in-memory hint bookkeeping."""
    return SimpleNamespace(pk=uuid4(), version=1, task_type=task_type)


def test_a_scan_hints_only_a_few_bulk_rows_per_type_and_page():
    """Bulk consumers find their own rows: two hints per type wake them."""
    recent = RecentHints(drained=frozenset({"outbox_delivery"}))
    recent.start_page()
    rows = [row() for _ in range(4)]
    assert not recent.fresh(rows[0], bulk=True)
    recent.admitted(rows[0], bulk=True)
    recent.admitted(rows[1], bulk=True)
    # Further bulk rows of the type count as fresh; others are untouched.
    assert recent.fresh(rows[2], bulk=True)
    assert not recent.fresh(rows[3], bulk=False)
    assert not recent.fresh(row("family_mail_prepare"), bulk=True)
    # The next page starts counting again.
    recent.start_page()
    assert not recent.fresh(rows[2], bulk=True)


def test_without_bulk_rows_the_scan_is_unchanged():
    """Nothing drained, only the 45 s republication window applies."""
    recent = RecentHints()
    recent.start_page()
    first = row()
    for _ in range(5):
        recent.admitted(first)
    assert not recent.fresh(row())
    recent.published(first.pk)
    assert recent.fresh(first)
