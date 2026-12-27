"""Editors of typed values go on when only users changed meanwhile (#4002).

Campaign settings, the dates' review on Dates and mail schedules, Share options,
Parish settings, the Reminder WorkGroup and Integrations read no user, neither
in the form nor in the review. A Ministry leader added on Users before the review
or before Apply refuses nothing and stays. Any other change since the form was
opened still refuses, and the words say to copy what was typed before a reload.
Real sessions, the restricted web role and the installer.
"""

from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid4

import pytest
from django.urls import reverse

from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.accounts.secret_models import (
    SealedCredentialStaging,
    SecretReplacementRequest,
)

from ..test_share_forms import data_for as share_data
from . import test_campaign_views_postgresql as campaigns
from . import test_integration_views_postgresql as integrations
from . import test_live_end_date_postgresql as live_dates
from . import test_parish_views_postgresql as parish
from . import test_reminder_workgroup_views_postgresql as workgroup
from . import test_schedule_views_postgresql as schedules
from . import test_share_views_postgresql as shares
from .auth_builders import signed_in
from .campaign_builders import add_draft
from .preview_builders import previews_aged
from .test_campaign_setup_review_postgresql import web
from .test_credential_isolation_postgresql import identity, isolated_roles  # noqa: F401
from .test_editor_other_changes_postgresql import (
    add_leader,
    confirm,
    emails,
    send,
    update,
)
from .test_integration_views_postgresql import handoff  # noqa: F401
from .test_parish_views_postgresql import digest, requested, token

pytestmark = pytest.mark.django_db(transaction=True)

CHANGED = "This page changed in another tab or session."
COPY = (
    "Nothing was saved. Reloading the page discards anything you typed, so copy "
    "what you want to keep first. Then reload the page and make your change "
    "again."
)
EDITORS = ["campaign", "dates", "shares", "parish", "workgroup", "integration"]


def section(store, name):
    """The applied records of one section."""
    return store.active().document()["sections"][name]


@dataclass(frozen=True)
class Editor:
    """One editor's address, its review of a typed change, and its saved value."""

    path: str
    data: dict
    saved: Callable
    value: str
    login: Callable = web

    def send(self, browser, data):
        """Post under the web service's own database role."""
        with self.login():
            return campaigns.post(browser, self.path, data)

    def confirm(self, browser, review):
        """The review dialog's Apply."""
        return self.send(browser, {"action": "confirm", "preview": token(review)})


def web_beside_installer():
    """The web role that ``handoff`` made; ``web`` would make it once more."""
    return identity("pk_stewardship_web")


def editor(request, store, name):
    """The editor called ``name``, opened at the current version."""
    if name == "parish":
        return Editor(
            path=parish.URL,
            data=parish.fields(store, name="Typed parish"),
            saved=lambda: section(store, "parish")[0]["values"]["name"],
            value="Typed parish",
        )
    if name == "integration":
        # Its page needs the key's installer, and so that installer's role.
        request.getfixturevalue("handoff")
        return Editor(
            path=integrations.URL,
            data=integrations.edit(store),
            saved=lambda: integrations.applied_settings(store).get("nightly_time"),
            value="04:15",
            login=web_beside_installer,
        )

    def saved(key):
        """A reader of one saved value of the campaign."""
        return lambda: section(store, "campaigns")[0]["values"].get(key)

    if name == "shares":
        _, previous, path = shares.setup(store)
        return Editor(
            path=path,
            data=share_data(previous)
            | {
                "base_digest": store.active().digest,
                "options-0-label": "Typed option",
            },
            saved=lambda: saved("share_options")()[0]["label"],
            value="Typed option",
        )
    if name == "workgroup":
        workgroup.setup(store)
        return Editor(
            path=workgroup.URL,
            data={
                "action": "preview",
                "name": workgroup.NAME,
                "base_digest": store.active().digest,
            },
            saved=saved("reminder_workgroup"),
            value=workgroup.NAME,
        )
    if name == "dates":
        row, path = schedules.setup(store)
        data, _ = schedules.fields(store, row)
        return Editor(
            path=path,
            data=data | {"window-end_date": "2054-11-15"},
            saved=saved("end_date"),
            value="2054-11-15",
        )
    add_draft(store, store.active(), uuid4())
    row = campaigns.Campaign.objects.get()
    return Editor(
        path=campaigns.url(row),
        data=campaigns.fields(store, row, name="Typed campaign"),
        saved=saved("name"),
        value="Typed campaign",
    )


def assert_expired(response):
    """Refused as an expired preview of a form that is still on the page."""
    assert response.status_code == 409, response.content
    refusal = response.json()["refusal"]
    assert refusal["message"] == "This preview is out of date."
    assert "the page still has anything you entered" in refusal["fix"]
    assert refusal["link"] is None


def assert_refused(response):
    """Refused as out of date, saying to copy what was typed first."""
    assert response.status_code == 409, response.content
    refusal = response.json()["refusal"]
    assert (refusal["message"], refusal["fix"]) == (CHANGED, COPY)
    assert refusal["link"] is None
    assert response.stewardship_reason == "stale_page"


@pytest.mark.parametrize("name", EDITORS)
def test_leaders_added_meanwhile_refuse_no_typed_value(
    auth_service, google, request, name
):
    """One leader before the review and one before Apply: the change is recorded
    on the version with both, and holds no user."""
    store = auth_service.store
    form = editor(request, store, name)
    browser, _ = signed_in()
    add_leader(store, "first@example.org")
    review = form.send(browser, form.data)
    assert review.status_code == 200, review.content
    add_leader(store, "second@example.org")
    answer = form.confirm(browser, review)
    recorded = ConfigurationChangeRequest.objects.get(pk=requested(answer))
    assert recorded.base.digest == store.active().digest
    assert "login_rules" not in {row["section"] for row in recorded.patch}
    campaigns.apply(store, answer)
    assert form.saved() == form.value
    assert {"first@example.org", "second@example.org"} <= emails(store)


@pytest.mark.parametrize("name", EDITORS)
def test_any_other_change_refuses_and_says_to_copy(auth_service, google, request, name):
    """Somebody else's change of another setting, with a leader: the review signed
    before it and the open form are both refused, and nothing is recorded."""
    store = auth_service.store
    form = editor(request, store, name)
    browser, _ = signed_in()
    review = form.send(browser, form.data)
    assert review.status_code == 200, review.content
    profile = section(store, "parish")[0]["id"]
    update(store, "parish", profile, {"phone": "+12025550199"})
    add_leader(store, "first@example.org")
    count = ConfigurationChangeRequest.objects.count()
    assert_refused(form.confirm(browser, review))
    assert_refused(form.send(browser, form.data))
    assert_refused(form.send(browser, form.data | {"base_digest": "a" * 64}))
    assert ConfigurationChangeRequest.objects.count() == count
    assert form.saved() != form.value


@pytest.mark.parametrize("name", EDITORS)
def test_an_expired_review_leads_back_to_the_form(
    auth_service, google, request, monkeypatch, name
):
    """After 15 minutes Apply sends the reader back to the form in words, with no
    link that would load the page again; its next review then goes on."""
    store = auth_service.store
    form = editor(request, store, name)
    browser, _ = signed_in()
    review = form.send(browser, form.data)
    with previews_aged(monkeypatch, 901):
        assert_expired(form.confirm(browser, review))
    answer = form.confirm(browser, form.send(browser, form.data))
    campaigns.apply(store, answer)
    assert form.saved() == form.value


@pytest.mark.parametrize("name", ["campaign", "shares"])
def test_a_direct_save_in_campaign_setup_goes_on_after_a_leader(
    auth_service, google, request, name
):
    """Save and continue follows the same rule, and refuses in the same words."""
    store = auth_service.store
    form = editor(request, store, name)
    browser, _ = signed_in()
    data = form.data | {"action": "save", "request_key": str(uuid4())}
    add_leader(store, "first@example.org")
    campaigns.apply(store, form.send(browser, data))
    assert form.saved() == form.value and "first@example.org" in emails(store)
    # That save is itself another change to a second form of the same version.
    assert_refused(form.send(browser, data | {"request_key": str(uuid4())}))


def test_a_live_end_date_goes_on_after_a_leader(auth_service, google):
    """A live campaign's end date is checked as it is typed, reviewed and applied
    from a form opened before a leader was added."""
    store = auth_service.store
    live_dates.live(store)
    browser, _ = signed_in()
    path = reverse("admin:campaign_settings")
    data = {
        "action": "preview",
        "end_date": "2054-11-15",
        "base_digest": digest(browser.get(path)),
    }
    add_leader(store, "first@example.org")
    check = send(browser, reverse("admin:campaign_end_date_check"), data)
    assert 'data-blocking="false"' in check.content.decode()
    review = send(browser, path, data)
    assert review.status_code == 200, review.content
    add_leader(store, "second@example.org")
    answer = confirm(browser, path, review)
    assert live_dates.installed(store, requested(answer)).state == "applied"
    saved = section(store, "campaigns")[0]["values"]
    assert saved["end_date"] == "2054-11-15"
    assert {"first@example.org", "second@example.org"} <= emails(store)


def test_a_new_key_is_refused_after_a_leader_and_says_what_to_do(
    auth_service,
    google,
    handoff,  # noqa: F811
):
    """A key is sealed and checked for one version, so any change refuses it, at
    its review and at its save, and nothing of it is staged."""
    browser, _ = signed_in()
    with web_beside_installer():
        page = browser.get(integrations.URL)
    add_leader(auth_service.store, "first@example.org")
    with web_beside_installer():
        assert_refused(integrations.key_review(browser, page))
        assert_refused(integrations.save_key(browser, integrations.SECRET, page))
    assert not SecretReplacementRequest.objects.exists()
    assert not SealedCredentialStaging.objects.exists()


def test_the_live_check_keeps_its_short_words(auth_service, google):
    """The line at the end date has room for the short words only."""
    store = auth_service.store
    live_dates.live(store)
    browser, _ = signed_in()
    data = {"action": "preview", "end_date": "2054-11-15", "base_digest": "f" * 64}
    check = send(browser, reverse("admin:campaign_end_date_check"), data)
    text = check.content.decode()
    assert f"{CHANGED} Copy what you typed, then reload the page." in text


def test_an_integration_is_removed_after_a_leader(
    auth_service,
    google,
    handoff,  # noqa: F811
):
    """Removing an integration shares the settings' Apply, and its rule."""
    store = auth_service.store
    folder = {
        "operation": "add",
        "section": "integrations",
        "id": str(uuid4()),
        "values": {
            "kind": "backup",
            "settings": {
                "target": "https://drive.google.com/drive/folders/" + "a" * 33
            },
            "credential_fingerprint": None,
        },
    }
    result = integrations.change(store, store.active(), uuid4(), [folder])
    assert result.state == "applied"
    browser, _ = signed_in()
    path = integrations.INDEX + "backup/"
    with web_beside_installer():
        review = campaigns.post(browser, path, {"action": "remove"})
        preview = token(review)
    add_leader(store, "first@example.org")
    with web_beside_installer():
        answer = campaigns.post(
            browser, path, {"action": "confirm", "preview": preview}
        )
    campaigns.apply(store, answer)
    kinds = {row["values"]["kind"] for row in section(store, "integrations")}
    assert "backup" not in kinds and "first@example.org" in emails(store)
