"""The export request commands' documents and plumbing (ADM-11 PR 8b).

Pure tests: the golden documents of an export's state and of ``export
create``'s change, built through the projections the commands use, with an
exact allowlist of member names; the closed vocabularies kept equal to the
services'; the catalog entries; and a streamed file's chunks reaching
standard output exactly, with its document on standard error. #2780
retired ``export status``, ``cancel``, ``retry`` and ``download``, for the
export's own page; the commands against a real database are in
database/test_admin_export_cli_postgresql.py.
"""

import hashlib
import json
from types import SimpleNamespace
from uuid import UUID

import pytest

from parishkit.stewardship import admin_cli, admin_exports
from parishkit.stewardship.admin_cli import write_stream

from .admin_cli_helpers.exports import CAMPAIGN, CREATED, EXPORT, queued, status
from .admin_cli_helpers.reads import FORBIDDEN, members
from .admin_cli_helpers.reports import streaming

KEY = UUID("00000000-0000-4000-8000-000000000033")
EXPIRES = "2054-10-06T14:00:00+00:00"
DIGEST = hashlib.sha256(b"date,scope\r\n").hexdigest()


PUBLICATION = SimpleNamespace(size=12, sha256=DIGEST, row_count=3)


def ready():
    """A published export: its file's name, type, size, digest and rows."""
    return admin_exports.export_model(
        status("ready", EXPIRES), PUBLICATION, mutable=True
    )


def change():
    """A created export, as ``export create`` reports it."""
    return admin_exports.ExportChange(
        created=True, request_key=KEY, export=queued().to_document()
    )


QUEUED = {
    "id": str(EXPORT),
    "campaign_id": str(CAMPAIGN),
    "report": "participation",
    "format": "csv",
    "state": "queued",
    "created_at": CREATED,
    "expires_at": None,
    "changes_available": True,
    "can_cancel": True,
    "file_name": None,
    "content_type": None,
    "size": None,
    "sha256": None,
    "count": None,
}
GOLDEN = {
    "export status": (queued, QUEUED),
    "export status (ready)": (
        ready,
        QUEUED
        | {
            "state": "ready",
            "expires_at": EXPIRES,
            "can_cancel": False,
            "file_name": "participation.csv",
            "content_type": "text/csv",
            "size": 12,
            "sha256": DIGEST,
            "count": 3,
        },
    ),
    "export create": (
        change,
        {"created": True, "request_key": str(KEY), "export": QUEUED},
    ),
}
STATUS_MEMBERS = set(QUEUED)
ALLOWED = {
    "export status": STATUS_MEMBERS,
    "export status (ready)": STATUS_MEMBERS,
    "export create": {"created", "request_key", "export"} | STATUS_MEMBERS,
}


@pytest.mark.parametrize("command", sorted(GOLDEN))
def test_each_document_is_its_golden_projection(command):
    """The exact document, from the projection the command uses."""
    build, expected = GOLDEN[command]
    assert build().to_document() == expected


@pytest.mark.parametrize("command", sorted(GOLDEN))
def test_each_documents_members_are_exactly_its_allowlist(command):
    """Members at any depth equal the allowlist; none is personal data."""
    document = GOLDEN[command][0]().to_document()
    assert set(members(document)) == ALLOWED[command], command
    for name in ALLOWED[command]:
        assert FORBIDDEN.search(name) is None, (command, name)
    assert "@" not in json.dumps(document)


def test_every_export_command_has_a_golden_document():
    """Each remaining export command's catalog fields are its model's."""
    entries = {entry["name"]: entry for entry in admin_cli.catalog()}
    exports = {spec.name for spec in admin_cli.COMMANDS if spec.name[:7] == "export "}
    # The rest of PR 8's exports were retired by #2780, for their pages.
    assert exports == {
        "export create",
        # The Family-level exports (PR 8e) print the same change document.
        "export information",
        "export ministry",
        "export exact create",
        # The Census changes download (#463).
        "export census",
        # The Pledges download (#1733).
        "export pledges",
    }
    from parishkit.stewardship import (
        admin_census_export,
        admin_exact_exports,
        admin_pledges,
    )

    models = {
        "export exact create": admin_exact_exports.ExactChange,
        "export census": admin_census_export.CensusExport,
        "export pledges": admin_pledges.PledgeExport,
    }
    for name in exports:
        model = models.get(name, admin_exports.ExportChange)
        assert entries[name]["result_fields"] == list(model.field_names()), name
        assert entries[name]["pr"] == 8


@pytest.mark.parametrize(
    "state,terminal",
    [
        ("queued", False),
        ("running", False),
        ("retry_wait", False),
        ("abandoned", False),
        ("failed", True),
        ("succeeded", True),
        ("ready", True),
        ("expired", True),
        ("cancelled", True),
    ],
)
def test_a_watch_stops_once_the_worker_cannot_change_the_export(state, terminal):
    """Active task states keep a watch going; every other state ends it."""
    model = admin_exports.export_model(status(state), None, mutable=True)
    assert model.terminal is terminal


def test_a_busy_campaign_offers_no_cancel():
    """While other campaign work holds it, the page's buttons are off (temporary)."""
    model = admin_exports.export_model(status("queued"), None, mutable=False)
    document = model.to_document()
    assert not document["changes_available"] and not document["can_cancel"]


def test_the_vocabularies_are_the_services():
    """Spelled out before Django is set up; kept equal to the code they mirror."""
    from parishkit.stewardship.jobs.models import NONTERMINAL_STATES
    from parishkit.stewardship.reports.export_views import CONTENT_TYPES

    assert set(NONTERMINAL_STATES) == admin_exports.ACTIVE_STATES
    assert set(admin_cli.EXPORT_FORMATS) == set(CONTENT_TYPES)
    # The page offers Cancel while the export may still run.
    assert {"queued", "running", "retry_wait"} == admin_exports.CANCELLABLE_STATES


def test_the_download_lifetime_is_the_deployments():
    """The guard lives as long as a web download, within the guard's maximum."""
    from parishkit.stewardship.runtime_budget import RuntimeBudget

    limits = admin_cli.download_limits()
    assert limits.interactive_seconds == RuntimeBudget().download_seconds
    assert limits.drain_seconds == RuntimeBudget().drain_seconds


def test_a_downloads_chunks_reach_standard_output_as_they_are_written(monkeypatch):
    """Chunks written by the handler alone on standard output, in order.

    A streaming command may write inside its read guard, so the command
    line writes nothing more after it; the document goes to standard error.
    """

    def handler(args, preamble, runtime, context):
        """Two chunks of a binary file, then its description."""
        for chunk in (b"\x89PNG\r\n", b"\x00\xff"):
            write_stream(context["stdout"], chunk)
        return {"size": 8}

    code, out, err = streaming(monkeypatch, handler)
    assert code == 0 and out == b"\x89PNG\r\n\x00\xff"
    [document] = [json.loads(line) for line in err]
    assert document["ok"] and document["result"] == {"size": 8}
