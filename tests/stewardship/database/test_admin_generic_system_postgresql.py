"""Home, its security events and Hosted files through ``pk-admin`` (#2780).

The retired ``status``, ``events list``, ``events acknowledge``, ``files
list``, ``files delete`` and ``files rename`` commands read and changed
these pages; ``pk-admin get``/``post`` now do it through the pages
themselves, on the web's restricted login (``test_admin_generic_postgresql``
runs the dispatcher): ``get index`` reads Home's summary, its security
events and its critical-problem banner, and their Acknowledge forms post
as the page's do; ``get hosted_files`` reads the library, its selection
form deletes unused files, and a file's Change placeholder name page
renames one. Every change is the page's own, with the page's audit events.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import pytest

from parishkit.stewardship.accounts.hosted_file_models import HostedFile
from parishkit.stewardship.accounts.policy_models import (
    PolicySecurityAcknowledgement,
)
from parishkit.stewardship.audit.models import (
    AuditEvent,
    CriticalEventAcknowledgement,
)
from parishkit.stewardship.observability import Event

from .. import hosted_file_samples as samples
from .admin_cli_helpers.generic import generic
from .automation_builders import paired
from .test_critical_events_postgresql import critical
from .test_hosted_files_postgresql import media, uploaded  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def events(kind):
    """How many audit events of ``kind`` are recorded."""
    return AuditEvent.objects.filter(event_type=kind).count()


def targeting(document, page):
    """The document's available forms that post to ``page``."""
    return [
        item
        for item in document["forms"]
        if item["available"] and (item["target"] or {}).get("page") == page
    ]


def test_home_reads_and_its_acknowledgements_post(
    auth_service, google, monkeypatch, tmp_path
):
    """``get index`` is Home from any session scope; a security event's
    Acknowledge and the critical-problem banner's post as Home's forms do,
    and the same post again records nothing more."""
    run = generic(auth_service, monkeypatch, tmp_path)
    _, secret, row = paired(auth_service)
    _, reader, _ = paired(auth_service, scope="read-only")
    critical(Event.SOURCE_INVALID)
    critical(Event.MAIL_PROVIDER_FAILED)

    code, home, _ = run("get", "index", secret=reader)
    assert code == 0, home
    assert home["page"]["name"] == "index" and home["menu"]
    code, home, _ = run("get", "index", secret=secret)
    assert code == 0, home
    saved = run.save(home, "home")

    # A security event (the fixture's own rule installations recorded some).
    [security, *_] = targeting(home, "security_event_acknowledge")
    code, landed, _ = run(
        "post", "--from", saved, "--form", security["id"], secret=secret
    )
    assert code == 0, landed
    [acknowledgement] = PolicySecurityAcknowledgement.objects.all()
    assert acknowledgement.actor_id == row.principal_id
    assert events("security_event_acknowledged") == 1
    code, again, _ = run(
        "post", "--from", saved, "--form", security["id"], secret=secret
    )
    assert code == 0, again
    assert PolicySecurityAcknowledgement.objects.count() == 1
    assert events("security_event_acknowledged") == 1

    # The banner's Acknowledge settles exactly the rows it showed.
    [banner] = targeting(home, "critical_events_acknowledge")
    assert banner["hidden"]["shown"]
    critical(Event.TASK_FAILED)
    code, landed, _ = run(
        "post", "--from", saved, "--form", banner["id"], secret=secret
    )
    assert code == 0, landed
    assert CriticalEventAcknowledgement.objects.count() == 2
    code, again, _ = run("post", "--from", saved, "--form", banner["id"], secret=secret)
    assert code == 0, again
    assert CriticalEventAcknowledgement.objects.count() == 2
    # A read-only session may read Home but not acknowledge.
    code, refused, _ = run(
        "post", "--from", saved, "--form", banner["id"], secret=reader
    )
    assert code == 1 and refused["error"]["code"] == "denied"


def test_hosted_files_are_listed_deleted_and_renamed(
    auth_service, google, media, monkeypatch, tmp_path
):
    """``get hosted_files`` lists the library, from a read-only session too;
    its selection form deletes
    unused files (with --yes, as its confirmation dialog asks), and a
    file's Change placeholder name page renames it."""
    run = generic(auth_service, monkeypatch, tmp_path)
    browser, secret, _ = paired(auth_service)
    guide = uploaded(browser, "guide.pdf", samples.pdf(), slug="guide")
    picnic = uploaded(browser, "picnic.png", samples.image("PNG"), slug="picnic")
    kept = uploaded(browser, "kept.pdf", samples.pdf(), slug="kept")

    # Not personal data: a read-only session reads it too.
    _, reader, _ = paired(auth_service, scope="read-only")
    code, library, _ = run("get", "hosted_files", secret=reader)
    assert code == 0, library
    code, library, _ = run("get", "hosted_files", secret=secret)
    assert code == 0, library
    [delete] = targeting(library, "hosted_file_delete")
    [choice] = [field for field in delete["fields"] if field["name"] == "file_id"]
    assert {str(item.pk) for item in (guide, picnic, kept)} <= {
        option["value"] for option in choice["choices"]
    }
    saved = run.save(library, "library")
    argv = (
        "post",
        "--from",
        saved,
        "--form",
        delete["id"],
        f"file_id={guide.pk}",
        f"file_id={picnic.pk}",
    )
    # Destructive: without --yes nothing is sent (exit 4).
    assert delete["confirm"] == "destructive"
    code, refused, _ = run(*argv, secret=secret)
    assert code == 4 and refused["error"]["code"] == "confirmation_required"
    assert HostedFile.objects.count() == 3
    code, landed, _ = run(*argv, "--yes", secret=secret)
    assert code == 0, landed
    assert set(HostedFile.objects.values_list("pk", flat=True)) == {kept.pk}
    assert events("hosted_file_deleted") == 2

    code, rename, _ = run(
        "get", "hosted_file_rename", f"file_id={kept.pk}", secret=secret
    )
    assert code == 0, rename
    [change] = [
        item
        for item in rename["forms"]
        if "slug" in [field["name"] for field in item["fields"]]
    ]
    code, landed, _ = run(
        "post",
        "--from",
        run.save(rename, "rename"),
        "--form",
        change["id"],
        "slug=kept-guide",
        secret=secret,
    )
    assert code == 0 and landed["outcome"]["result"] == "saved", landed
    kept.refresh_from_db()
    assert kept.slug == "kept-guide"
