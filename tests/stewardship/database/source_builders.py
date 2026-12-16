"""Synthetic source task/corpus builders shared by the Phase 2 database suites."""

import json
from dataclasses import replace
from itertools import batched
from unittest.mock import patch
from uuid import uuid4

from django.db import connection

from parishkit import parishsoft_transport
from parishkit.stewardship.accounts.authority import AuthorityStore
from parishkit.stewardship.accounts.configuration_installation import (
    prepare_initial_configuration,
)
from parishkit.stewardship.accounts.configuration_schema import validate_sections
from parishkit.stewardship.campaigns import campaign_families
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.dispatch import execute_hint
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.storage import change_run, enqueue
from parishkit.stewardship.source import requests
from parishkit.stewardship.source.corpus import normalize_core
from parishkit.stewardship.source.credentials import SourceCredential
from parishkit.stewardship.source.families import reconcile_source_families
from parishkit.stewardship.source.leases import acquire_source, release_source
from parishkit.stewardship.source.refresh_models import REFRESH_CAUSES
from parishkit.stewardship.source.requests import TASK_TYPE, request_refresh
from parishkit.stewardship.source.snapshots import (
    begin_snapshot,
    finish_snapshot,
    promote_snapshot,
    stage_entities,
)
from parishkit.stewardship.source.version_models import ENTITY_MODELS

from ..configuration_factory import configuration_document, configuration_version
from ..policy_factory import address
from ..source_samples import TODAY, provider_pages, source


def running_source_task():
    """Create an admitted synthetic execution without a broker or provider."""
    status = enqueue(
        task_type="source_probe",
        domain_request_id=uuid4(),
        actor_id=None,
        correlation_id=uuid4(),
        admit=lambda *args: True,
    )
    worker = uuid4()
    status = change_run(
        run_id=status.run_id,
        expected_version=status.version,
        action="claim",
        actor_id=worker,
        correlation_id=uuid4(),
        lease_seconds=60,
        admit=lambda *args: True,
    )
    return dict(task_id=status.run_id, task_fence=status.fence, worker_id=worker)


def source_corpus(name="Synthetic"):
    """Every collection is explicit, including valid empty optional collections."""
    return {
        **{kind: {} for kind in ENTITY_MODELS},
        "family": {"1": {"name": name}},
        "member": {"2": {"name": "Member", "family_key": "1"}},
        "contact": {
            "member:2:email": {
                "owner_kind": "member",
                "owner_key": "2",
                "email": "example@example.invalid",
            }
        },
        "address": {
            "family:1:home": {
                "owner_kind": "family",
                "owner_key": "1",
                "street": "1 Example St",
            }
        },
        "ministry": {"3": {"name": "Synthetic Ministry"}},
        "roster": {
            "2:3": {"member_key": "2", "ministry_key": "3", "role": "Chairperson"}
        },
        "fund": {"4": {"name": "Synthetic Fund"}},
        "pledge": {"5": {"family_key": "1", "fund_key": "4", "amount": "100.00"}},
        "contribution": {"6": {"family_key": "1", "fund_key": "4", "amount": "25.00"}},
        # An anonymous gift, which no current Family holds (#2922).
        "unattributed": {
            "contribution:7": {
                "kind": "contribution",
                "fund_key": "4",
                "amount": "10.00",
                "effective_date": "2026-01-15",
                "reason": "anonymous",
            }
        },
    }


def permit(*args):
    """Synthetic owning admission; runtime consumers supply concrete policy checks."""
    return True


def prepared(corpus=None, claim=None):
    """Stage complete synthetic provider evidence under a real source fence."""
    corpus = source_corpus() if corpus is None else corpus
    claim = claim or acquire_source(**running_source_task(), phase="full")
    snapshot = begin_snapshot(claim, organization_id=100, admit=permit)
    for kind, entities in corpus.items():
        # Staging accepts bounded batches, as the real refresh sends them.
        for batch in batched(entities.items(), 500) if entities else [()]:
            stage_entities(
                snapshot.pk, claim, kind=kind, entities=dict(batch), admit=permit
            )
    snapshot = finish_snapshot(
        snapshot.pk,
        claim,
        expected_counts={kind: len(rows) for kind, rows in corpus.items()},
        cursor={"watermark": "synthetic-1"},
        admit=permit,
    )
    return snapshot, claim


def publish(snapshot, claim, reconcile=permit):
    """Keep synthetic reconciliation explicit instead of a production bypass default."""
    return promote_snapshot(snapshot.pk, claim, admit=permit, reconcile=reconcile)


def prepare(data=None, *, as_of=None, families=None):
    """Stage actual normalized output for the configured synthetic tenant.

    ``as_of`` normalizes the data as of that day and records it as the
    load's ``as_of_date``, as a refresh made that day does; by default the
    data is read as of ``TODAY`` and the cursor records no load.
    ``families`` is the campaign's Families rule (#1393; ``None`` is the
    legacy rule): the rows are normalized under it and the load records it,
    as a refresh for that campaign does.
    """
    data = replace(source() if data is None else data, organization_id=12345)
    for family in data.families.values():
        if family.get("registeredOrganizationID") == 5:
            family["registeredOrganizationID"] = 12345
    corpus = normalize_core(
        data, as_of=TODAY if as_of is None else as_of, families=families
    )
    claim = acquire_source(**running_source_task(), phase="full")
    snapshot = begin_snapshot(claim, organization_id=12345, admit=permit)
    for kind, values in corpus.items():
        items = list(values.items())
        for offset in range(0, len(items), 500):
            stage_entities(
                snapshot.pk,
                claim,
                kind=kind,
                entities=dict(items[offset : offset + 500]),
                admit=permit,
            )
    finish_snapshot(
        snapshot.pk,
        claim,
        expected_counts={kind: len(rows) for kind, rows in corpus.items()},
        cursor=_cursor(as_of, families, data.family_groups),
        admit=permit,
    )
    return snapshot, claim


def _cursor(as_of, families, family_groups):
    """``prepare``'s cursor: its load's day and Families rule, when given."""
    load = {} if as_of is None else {"as_of_date": as_of.isoformat()}
    if families is not None:
        load[campaign_families.KEY] = campaign_families.evidence(
            families, family_groups
        )
    return {"load": load} if load else {}


def reconcile(snapshot, claim, campaign, ring, **overrides):
    """Call the source owner with a current explicit suppression evaluation."""
    return reconcile_source_families(
        snapshot.pk,
        claim,
        campaign_id=campaign.pk,
        general=ring.general,
        mac=ring.mac,
        public=ring.public,
        **dict(suppressed_addresses=frozenset(), admit=permit) | overrides,
    )


def promote(snapshot, claim, campaign, ring, **overrides):
    """The real pointer owner invokes Family effects before its transaction commits."""

    def effects(value):
        """Other owning effects would also execute before reporting completion."""
        reconcile(value, claim, campaign, ring, **overrides)
        return True

    with work_transaction():
        result = promote_snapshot(snapshot.pk, claim, admit=permit, reconcile=effects)
    release_source(claim)
    return result


def configured(tmp_path):
    """Install a real nonsecret document matching the synthetic private file bytes."""
    credential = SourceCredential(b"SYNTHETIC-PRIVATE-KEY")
    document = configuration_document()
    document["sections"]["login_rules"] = [address()]
    document["sections"]["integrations"][0]["values"]["credential_fingerprint"] = (
        credential.fingerprint
    )
    version = configuration_version(document)
    store, actor = AuthorityStore(tmp_path, validate_sections), uuid4()
    prepare_initial_configuration(
        store,
        version,
        testing_recipient="test@example.org",
        actor_id=actor,
        correlation_id=uuid4(),
    )
    return credential, store, version, actor


def run(receipt, compiled):
    """The real hint dispatcher owns the Task and independent renewal lifetime."""
    return execute_hint(
        receipt.task_root_id,
        queue=WorkQueue.SOURCE,
        worker_id=uuid4(),
        handlers={TASK_TYPE: compiled},
    )


def delay(seconds):
    """Exercise server-clock expiry without weakening persistent SQL guards."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_sleep(%s)", (seconds,))


def pages(**options):
    """Scope the complete shared loader fixture to the configured synthetic tenant."""
    values = provider_pages(**options)
    values[0][0]["organizationID"] = 12345
    values[1][0]["registeredOrganizationID"] = 12345
    return values


# The contribution summary of a parish whose only dated Family is not loaded,
# so a scripted load stores no Registration date (#3306).
SUMMARY = [
    {
        "recordCount": 1,
        "organizationID": 5,
        "family_DUID": 999,
        "membership_Date": "2001-05-06T00:00:00",
    }
]


def summary_reply(summary=SUMMARY):
    """The contribution summary's reply: rows, or ``bytes`` as they are."""
    if type(summary) is bytes:
        return summary
    return b"200\n" + json.dumps(summary).encode()


def fake_provider(monkeypatch, values, *, summary=SUMMARY):
    """Every actual transport preflight still runs, including closed-SQL checks.

    The contribution summary is answered with ``summary``, apart from the
    scripted ``values`` and the calls; a ``bytes`` summary is the whole reply.
    """
    remaining, calls = list(values), []

    def exchange(payload, **kwargs):
        """Only this private pipe exchange is faked; no real API credential is used."""
        assert connection.connection is None and not connection.in_atomic_block
        url = json.loads(payload)["url"]
        if url.endswith("/contribution/summary/list"):
            return summary_reply(summary)
        calls.append(url)
        return b"200\n" + json.dumps(remaining.pop(0)).encode()

    monkeypatch.setattr(parishsoft_transport, "_exchange", exchange)
    return remaining, calls


def command(**overrides):
    """Explicit synthetic producer admission, with no browser/provider authority.

    A ``delta`` cause stands for a request recorded before quick updates were
    removed (#1147), which ``request_refresh`` now refuses; the records and
    their guards remain, so these tests record one the old way, with the
    removed cause allowed again for that one call.
    """
    with patch.object(requests, "NEW_CAUSES", REFRESH_CAUSES):
        return request_refresh(
            **dict(
                command_id=uuid4(),
                cause="manual",
                actor_id=uuid4(),
                correlation_id=uuid4(),
                authorize=lambda scope: True,
            )
            | overrides
        )
