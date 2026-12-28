"""Changing the update settings on the Updates page (#3214) under the web login: who
may, that a review is saved as it was read, and the same through ``pk-admin``."""

import dataclasses
import re
from html import unescape

import pytest
from django.utils import timezone

from parishkit.stewardship import update_policy, update_status
from parishkit.stewardship.audit.models import AuditEvent

from .admin_cli_helpers.generic import form, generic
from .auth_builders import signed_in
from .automation_builders import paired
from .leader_builders import grant_role
from .user_builders import post, web

pytestmark = pytest.mark.django_db(transaction=True)
ROUTE = "/admin/system/updates/"
SETTINGS = update_policy.Settings(
    check=True,
    install=True,
    cadence="daily",
    start="02:00",
    end="05:00",
    time_zone="America/New_York",
    deferral_days=2,
    campaign_hold=False,
)


@pytest.fixture(autouse=True)
def place(tmp_path, monkeypatch):
    """A server with an updater that has reported, and saved settings."""
    path = tmp_path / "policy"
    path.mkdir(mode=0o755)
    monkeypatch.setattr(update_policy, "DIRECTORY", path)
    report = update_status.Updates("known", checked=timezone.now())
    monkeypatch.setattr(update_status, "read", lambda now=None: report)
    with update_policy.editing() as edit:
        edit.replace(SETTINGS)
    return path


def values(**changes):
    """What a browser in the saved zone posts for a review."""
    return {
        "action": "preview",
        "check": "on",
        "install": "on",
        "cadence": "daily",
        "start": "2:00 AM",
        "end": "5:00 AM",
        "deferral_days": "2",
        "zone": "America/New_York",
        "reviewed": update_policy.read().mark,
        **changes,
    }


def sent(browser, data):
    """One POST to the page under the real restricted web role."""
    with web():
        return post(browser, ROUTE, data)


def preview(response):
    """The signed preview of a review."""
    assert response.status_code == 200, response.content
    found = re.search(r'name="preview" value="([^"]+)"', response.content.decode())
    return unescape(found.group(1))


def saves():
    """How many saves were recorded."""
    return AuditEvent.objects.filter(event_type="update_settings_changed").count()


def test_a_review_is_saved_as_it_was_read_and_only_once(auth_service, google):
    browser, _ = signed_in()
    signed = preview(sent(browser, values(deferral_days="0")))
    assert update_policy.read().settings == SETTINGS and saves() == 0
    for _again in range(2):
        response = sent(browser, {"action": "confirm", "preview": signed})
        assert (response.status_code, response["Location"]) == (302, ROUTE)
        assert response["Cache-Control"] == "no-store"
        assert update_policy.read().settings == dataclasses.replace(
            SETTINGS, deferral_days=0
        )
        assert saves() == 1


def test_a_review_of_an_older_file_is_refused_and_a_wrong_value_marked(
    auth_service, google
):
    browser, _ = signed_in()
    refused = sent(browser, values(end="2:30 AM"))
    assert refused.status_code == 400 and b'id="id_end_error"' in refused.content
    first = preview(sent(browser, values(deferral_days="3")))
    second = preview(sent(browser, values(deferral_days="4")))
    assert sent(browser, {"action": "confirm", "preview": second}).status_code == 302
    stale = sent(browser, {"action": "confirm", "preview": first})
    assert stale.status_code == 409
    assert b"changed since you opened this page" in stale.content
    assert update_policy.read().settings.deferral_days == 4 and saves() == 1


def test_a_directory_that_can_not_be_written_has_no_form_and_no_save(
    auth_service, google, place
):
    browser, _ = signed_in()
    data = values(deferral_days="3")
    signed = preview(sent(browser, data))
    (place / "somewhere").mkdir()
    place.chmod(0o777)
    try:
        with web():
            page = browser.get(ROUTE)
        assert page.status_code == 200
        # The state line says why, once (#4058).
        assert "Follow “The update policy”" in page.content.decode()
        assert b"updates-no-form" not in page.content
        assert b'id="updates-in-logs"' in page.content
        assert b'id="updates-form"' not in page.content
        for body in (data, {"action": "confirm", "preview": signed}):
            assert sent(browser, body).status_code == 409
    finally:
        place.chmod(0o755)
    assert saves() == 0


def test_a_post_without_the_forms_token_or_with_other_fields_is_refused(
    auth_service, google
):
    browser, _ = signed_in()
    with web():
        assert browser.post(ROUTE, values(deferral_days="3")).status_code == 403
    assert sent(browser, values(other="1")).status_code == 400
    assert sent(browser, values(action="save")).status_code == 400
    assert sent(browser, {"action": "confirm"}).status_code == 400
    assert saves() == 0


@pytest.mark.parametrize("role", ["staff", "ministry_leader"])
def test_only_an_administrator_may_change_them(auth_service, google, role):
    grant_role(auth_service.store, "reader@example.org", role)
    google[0]["email"] = "reader@example.org"
    browser, _ = signed_in()
    assert sent(browser, values(deferral_days="3")).status_code == 403
    assert update_policy.read().settings == SETTINGS


def test_the_page_is_read_and_changed_through_pk_admin(
    auth_service, google, monkeypatch, tmp_path
):
    """The form as it is drawn holds the saved hours in their own zone, so a
    change of one setting leaves them as they are."""
    run = generic(auth_service, monkeypatch, tmp_path)
    _, secret, _ = paired(auth_service)
    code, page, _ = run("get", "updates", secret=secret)
    assert code == 0, page
    assert form(page, "updates-form")["available"]
    code, review, _ = run(
        "post",
        "updates",
        "--form",
        "updates-form",
        "deferral_days=5",
        secret=secret,
    )
    assert code == 0 and review["outcome"]["result"] == "none", review
    code, landed, _ = run(
        "post",
        "--from",
        run.save(review, "updates-review"),
        "--form",
        "updates-review-apply",
        secret=secret,
    )
    assert code == 0 and landed["outcome"]["result"] == "saved", landed
    assert update_policy.read().settings == dataclasses.replace(
        SETTINGS, deferral_days=5
    )
    assert saves() == 1


def test_the_status_lists_the_settings_only_for_a_page_without_the_form(
    auth_service, google
):
    """The page's poll says which it is; nothing else may be asked."""
    browser, _ = signed_in()
    listed = {}
    with web():
        assert b"status/?form=yes" in browser.get(ROUTE).content
        for query in ("", "?form=yes", "?other=1"):
            answer = browser.get(f"{ROUTE}status/{query}")
            listed[query] = answer.status_code, b"updates-settings" in answer.content
    assert listed == {
        "": (200, True),
        "?form=yes": (200, False),
        "?other=1": (400, False),
    }


def test_settings_of_a_newer_version_are_explained_once(auth_service, google, place):
    """The state line says why nothing can be changed; no notice repeats it."""
    browser, _ = signed_in()
    (place / update_policy.NAME).write_text('{"format": 2}')
    with web():
        page = browser.get(ROUTE).content.decode()
    assert "The update settings can’t be shown" in page
    assert 'id="updates-form"' not in page and "updates-no-form" not in page


def test_a_damaged_file_is_put_right_in_the_form_below(
    auth_service, google, place, monkeypatch
):
    """Page and poll say the same of it; and the save that they ask for ends it,
    before the updater has looked again (#4058)."""
    browser, _ = signed_in()
    used = update_status.InUse("default", SETTINGS, timezone.now(), barred=True)
    report = update_status.Updates("known", checked=timezone.now(), in_use=used)
    monkeypatch.setattr(update_status, "read", lambda now=None: report)
    (place / update_policy.NAME).write_text("{")
    with web():
        page = browser.get(ROUTE).content.decode()
        polled = browser.get(ROUTE + "status/?form=yes").content.decode()
    assert "saving replaces the saved ones" in page
    assert 'id="updates-in-logs"' in page
    for said in (page, polled):
        assert "The server can’t use the saved update settings" in said
        assert "Save good settings below." in said
    signed = preview(sent(browser, values()))
    assert sent(browser, {"action": "confirm", "preview": signed}).status_code == 302
    assert saves() == 1
    with web():
        polled = browser.get(ROUTE + "status/?form=yes").content.decode()
    assert "The server has not used the saved settings yet" in polled
    assert "installs nothing until then" in polled
