"""The Updates page under the web login (#3214): who may read it, and that its poll
is passive."""

import pytest
from django.db.models import F

from parishkit.stewardship import update_policy, update_status
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.sessions import database_now

from .auth_builders import signed_in
from .leader_builders import grant_role
from .user_builders import web

pytestmark = pytest.mark.django_db(transaction=True)
ROUTE = "/admin/system/updates/"
STATUS = ROUTE + "status/"


@pytest.fixture(autouse=True)
def place(tmp_path, monkeypatch):
    """A server with no update settings and no updater."""
    monkeypatch.setattr(update_policy, "DIRECTORY", tmp_path)
    monkeypatch.setattr(update_status, "FILE", tmp_path / "update-status.json")
    return tmp_path


def read(browser, path):
    """One request under the real restricted web role."""
    with web():
        return browser.get(path)


def test_an_administrator_reads_the_page_and_its_passive_status(auth_service, google):
    browser, _ = signed_in()
    page = read(browser, ROUTE)
    assert page.status_code == 200 and page["Cache-Control"] == "no-store"
    assert b"Automatic updates are not set up" in page.content
    assert b'id="updates-in-logs"' in page.content
    seen = PortalSession.objects.get().last_activity_at
    status = read(browser, STATUS)
    assert status.status_code == 200 and b"<html" not in status.content
    assert b"Automatic updates are not set up" in status.content
    assert PortalSession.objects.get().last_activity_at == seen


def test_files_that_cannot_be_used_are_said_and_never_an_error(
    auth_service, google, place
):
    """Both files broken, as the real readers find them."""
    (place / update_policy.NAME).write_text("{ not JSON")
    (place / "update-status.json").write_text("{ not JSON")
    browser, _ = signed_in()
    for path in (ROUTE, STATUS):
        answer = read(browser, path)
        assert answer.status_code == 200
        assert "The saved settings are damaged" in answer.content.decode()
        assert b"not JSON" not in answer.content
    # Now a directory that others may write, which the updater does not trust.
    place.chmod(0o777)
    assert b"need attention" in read(browser, STATUS).content


def test_a_poll_after_the_sign_in_ended_gets_nothing(auth_service, google):
    browser, _ = signed_in()
    PortalSession.objects.all().update(
        revoked_at=database_now(), version=F("version") + 1
    )
    answer = read(browser, STATUS)
    assert answer.status_code in {302, 403} and b"updates-status" not in answer.content


@pytest.mark.parametrize("role", ["staff", "ministry_leader"])
def test_only_an_administrator_may_read_it(auth_service, google, role):
    grant_role(auth_service.store, "reader@example.org", role)
    google[0]["email"] = "reader@example.org"
    browser, _ = signed_in()
    for path in (ROUTE, STATUS):
        assert read(browser, path).status_code == 403
