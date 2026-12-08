"""Ministries and Parish logos through ``pk-admin get``/``post`` (#2780).

The retired ``ministries list``, ``ministries leaders``, ``branding show``,
``branding preview`` and ``branding confirm`` commands read and changed
these pages; ``pk-admin`` now does it through the pages themselves, on the
web's restricted login (``test_admin_generic_postgresql`` runs the
dispatcher). The Ministries page shows people, so it is read only to
``--out`` from a full-scope session; its Leaders and Leaders by Ministry
tabs are the page with ``tab=``. Parish logos' upload is the page's form
with the image sent as an upload frame (``logo=@-``); its review offers the
Apply, which records the page's configuration request. Parish settings'
Save and Apply are in test_admin_generic_reviews_postgresql.py.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import base64
import io
import json
from uuid import uuid4

import pytest
from PIL import Image

from parishkit.stewardship.accounts.branding_models import BrandingBundle
from parishkit.stewardship.accounts.configuration_installation import install_request
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.deployment import ServiceRole

from .admin_cli_helpers.generic import form, generic, out
from .automation_builders import paired
from .test_background_grants_postgresql import task_login
from .test_branding_views_postgresql import media  # noqa: F401
from .test_leader_import_postgresql import deployment  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def image(width=150, height=80, color="blue"):
    """A real PNG's bytes."""
    stream = io.BytesIO()
    Image.new("RGB", (width, height), color).save(stream, format="PNG")
    return stream.getvalue()


def upload(field, name, data):
    """One upload frame, as the host half sends a ``FIELD=@-`` file."""
    return f"pk-admin-file/1 {field} {name} ".encode() + base64.b64encode(data) + b"\n"


def test_the_ministries_page_and_its_leaders_tabs_are_read_through_get(
    deployment, auth_service, monkeypatch, tmp_path
):
    """``get ministries`` is the catalog; ``tab=leaders`` and
    ``tab=by-ministry`` the leaders tabs; each only to --out, never from a
    read-only session, and each leaders tab reads the definer once."""
    run = generic(auth_service, monkeypatch, tmp_path)
    _, secret, _ = paired(auth_service)
    _, reader, _ = paired(auth_service, scope="read-only")
    listed = AuditEvent.objects.filter(event_type="ministry_leaders_listed")
    code, catalog, summary = out(run, "get", "ministries", secret=secret)
    assert code == 0, summary
    assert catalog["page"]["name"] == "ministries"
    assert "Ushers" in json.dumps(catalog)
    assert not listed.exists()
    code, leaders, summary = out(run, "get", "ministries", "tab=leaders", secret=secret)
    assert code == 0, summary
    assert "Example 0, Leader" in json.dumps(leaders)
    assert listed.count() == 1
    code, by_ministry, summary = out(
        run, "get", "ministries", "tab=by-ministry", secret=secret
    )
    assert code == 0, summary
    assert "Choir" in json.dumps(by_ministry)
    assert listed.count() == 2
    code, document, summary = out(run, "get", "ministries", secret=reader)
    assert code == 1 and document is None
    assert summary["error"]["code"] == "denied"


def test_parish_logos_are_uploaded_reviewed_and_applied_through_post(
    auth_service, google, media, monkeypatch, tmp_path
):
    """``get branding_settings`` (and ``parish_settings``) read from any
    session scope; the upload form with the
    image as an upload frame draws the review, and its Apply records the
    page's request, which the installer applies."""
    run = generic(auth_service, monkeypatch, tmp_path)
    _, secret, _ = paired(auth_service)
    _, reader, _ = paired(auth_service, scope="read-only")
    store = auth_service.store
    # Neither page shows personal data: a read-only session reads both.
    for name in ("branding_settings", "parish_settings"):
        code, page, _ = run("get", name, secret=reader)
        assert code == 0 and page["page"]["name"] == name, page
    code, page, _ = run("get", "branding_settings", secret=secret)
    assert code == 0, page
    assert form(page, "branding-upload-form")["available"]
    code, payload, err = run.raw(
        "post",
        "--from",
        run.save(page, "branding"),
        "--form",
        "branding-upload-form",
        "logo=@-",
        secret=secret,
        extra=upload("logo", "logo.png", image()),
    )
    assert code == 0, err
    [review] = [json.loads(line) for line in payload.decode().splitlines()]
    assert review["outcome"]["result"] == "none"
    assert BrandingBundle.objects.count() == 1
    apply = form(review, "branding-review-apply")
    before = set(ConfigurationChangeRequest.objects.values_list("pk", flat=True))
    code, landed, _ = run(
        "post",
        "--from",
        run.save(review, "branding-review"),
        "--form",
        apply["id"],
        secret=secret,
    )
    assert code == 0 and landed["outcome"]["result"] == "saved", landed
    [request] = ConfigurationChangeRequest.objects.exclude(pk__in=before)
    with task_login(ServiceRole.CONFIG_INSTALLER):
        receipt = install_request(store, request_id=request.pk, correlation_id=uuid4())
    assert receipt.state == "applied"
    code, page, _ = run("get", "branding_settings", secret=secret)
    assert code == 0, page
