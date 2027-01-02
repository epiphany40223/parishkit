"""The Settings pages: administrators, sign-in, parish, logs, coming later.

Core spec "Settings"; Sync UI spec, "The in-place helper", "Configuration
form" and "Collection table". Rules cited: UI-R-002 (navigation), UI-R-004
(out-of-date forms), UI-R-010 (in place), UI-R-013 (unavailable with a
reason), UI-R-014/015/017 (fields, errors, secrets), UI-R-022 (status
notices) and UI-R-032 (row actions).
"""

import re
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
from django.test import Client
from django.utils import timezone

from parishkit.sync import runtime, secrets
from parishkit.sync.accounts.models import AllowlistEntry, IdentityProvider
from parishkit.sync.accounts.words import WORDS, address_words
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core import settings_page
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.core.settings_sections import (
    administrators,
    email,
    jobs,
    parish,
    sign_in,
)
from parishkit.sync.core.settings_sections import logs as log_limits
from parishkit.sync.jobs import limits
from parishkit.sync.jobs.models import Kind, Run, Step

from .lines import parts
from .oidc import CLIENT_ID, TENANT

pytestmark = pytest.mark.django_db

SECRET = "client-secret-value"
ME = "admin@example.org"
# What the in-place helper sends with a section's form (sync.js).
INPLACE = {"X-ParishKit-Inplace": "1"}
# Each section's page and its link's words, in order.
PAGES = [
    ("/settings/administrators/", "Administrators"),
    ("/settings/sign-in/", "Sign-in"),
    ("/settings/parish/", "Parish"),
    ("/settings/parishsoft/", "ParishSoft"),
    ("/settings/email/", "Email"),
    ("/settings/jobs/", "Jobs"),
    ("/settings/logs/", "Logs"),
    ("/settings/later/", "Coming later"),
]
VERSIONS = {
    "/settings/sign-in/": sign_in.version,
    "/settings/parish/": parish.version,
    "/settings/email/": email.version,
    "/settings/jobs/": jobs.version,
    "/settings/logs/": log_limits.version,
}


@pytest.fixture
def configured(signed_in):
    """A signed-in administrator on a finished setup with a Google client."""
    IdentityProvider.configure("google", CLIENT_ID)
    secrets.put(IdentityProvider.CLIENT_SECRET, SECRET)
    CoreSettings.load().finish_setup()
    return signed_in


def version_for(url: str) -> str:
    """The current version of the section ``url`` saves."""
    return VERSIONS.get(url, administrators.version)()


def post(client, url, data=None, *, region=None, version=None):
    """Post a section's form as the page would, with its current version.

    With ``region``, as the in-place helper does (the marker and the
    region); without, as a browser posting the form itself.
    """
    data = {"version": version_for(url) if version is None else version, **(data or {})}
    headers = {**INPLACE, "X-ParishKit-Region": region} if region else {}
    return client.post(url, data, headers=headers)


def status_words(response) -> str:
    """The words the helper puts on the control's status line."""
    return unquote(response["X-ParishKit-Status"])


def last(action):
    """The newest audit record for ``action``."""
    return AuditRecord.objects.filter(action=action).first()


# ---- The page --------------------------------------------------------------


def test_pages_show_settings_never_the_secret(configured):
    """Each page shows its settings; the secret only as saved (UI-R-017)."""
    page = configured.get("/settings/sign-in/").content.decode()
    assert CLIENT_ID in page and "A client secret is saved" in page
    assert SECRET not in page
    assert re.search(r'id="s-secret"[^>]*type="password"', page)
    assert 'data-1p-ignore data-lpignore="true" data-bwignore' in page
    page = configured.get("/settings/administrators/").content.decode()
    assert f"{ME}<span" in page and '<span class="cell-sub">You</span>' in page
    page = configured.get("/settings/parish/").content.decode()
    assert '<option value="UTC" selected>' in page


def test_settings_goes_to_the_first_section(configured):
    """There is no overview page: /settings/ opens Administrators."""
    response = configured.get("/settings/")
    assert (response.status_code, response["Location"]) == (
        302,
        "/settings/administrators/",
    )
    assert configured.post("/settings/").status_code == 405


@pytest.mark.parametrize("url, title", PAGES)
def test_every_page_has_the_section_links_with_its_own_current(configured, url, title):
    """Sync UI spec "Settings": one heading, the section links in order, the
    current one marked; UI-R-002: the sidebar's Settings entry opens the
    first section, and is the current page only there, so no page marks
    two addresses as the current page."""
    page = configured.get(url).content.decode()
    assert f"<title>{title} · Settings · ParishKit Sync</title>" in page
    assert "<h1>Settings</h1>" in page
    nav = page.split('aria-label="Settings sections">')[1].split("</nav>")[0]
    links = re.findall(r'<a href="([^"]*)"( aria-current="page")?>([^<]*)</a>', nav)
    assert [(href, text) for href, _, text in links] == PAGES
    assert [href for href, current, _ in links if current] == [url]
    group = page.split('<h2 class="nav-heading">Administration</h2>')[1]
    group = group.split("</ul>")[0]
    kind = "page" if url == PAGES[0][0] else "true"
    assert f'href="/settings/administrators/" aria-current="{kind}"' in group
    assert set(re.findall(r'href="([^"]*)" aria-current="page"', page)) == {url}


@pytest.mark.parametrize("url", ["/settings/", *(url for url, _ in PAGES)])
def test_pages_need_sign_in(client, url):
    """Signed out, each page and its Save send the browser to sign in,
    which returns to that page."""
    for response in (client.get(url), client.post(url, {"timezone": "UTC"})):
        assert response.status_code == 302
        assert response["Location"] == f"/sign-in/?next={url}"


def test_every_section_saves_in_place_with_its_version(configured):
    """UI-R-010, UI-R-004: each form is an in-place form naming its region,
    carrying the CSRF token and the section's version, and each page holds
    only its own section. A Save posts to its page's own address."""
    regions = {
        "/settings/administrators/": "admins-region",
        "/settings/sign-in/": "provider-region",
        "/settings/parish/": "timezone-region",
        "/settings/email/": "email-region",
        "/settings/jobs/": "jobs-region",
        "/settings/logs/": "logs-region",
    }
    for url, region in regions.items():
        page = configured.get(url).content.decode()
        action = f"{url}add/" if region == "admins-region" else url
        form = page.split(f'action="{action}"')[1].split("</form>")[0]
        assert f'data-inplace data-inplace-region="{region}"' in form
        assert 'name="csrfmiddlewaretoken"' in form
        assert f'name="version" value="{version_for(url)}"' in form
        assert re.findall(r'<div id="(\w+-region)">', page) == [region]


@pytest.mark.parametrize("url", ["/settings/administrators/", "/settings/later/"])
def test_a_page_without_a_save_takes_no_post(configured, url):
    """Administrators acts through its own addresses, and Coming later has
    nothing to save."""
    assert configured.post(url, {"address": "x@example.org"}).status_code == 405
    assert AllowlistEntry.objects.count() == 1


def test_save_is_unavailable_until_something_changes(configured):
    """Sync UI spec "Configuration form": Save is unavailable with "No
    changes to save" (UI-R-013), and Add until an address is typed."""
    for url, button in (
        ("/settings/sign-in/", "provider-save"),
        ("/settings/parish/", "timezone-save"),
        ("/settings/email/", "email-save"),
        ("/settings/jobs/", "jobs-save"),
        ("/settings/logs/", "logs-save"),
    ):
        page = configured.get(url).content.decode()
        tag = re.search(rf'<button[^>]*id="{button}"[^>]*>', page).group(0)
        assert 'aria-disabled="true"' in tag
        assert 'data-unavailable="prerequisite"' in tag
        assert 'data-reason-prerequisite="No changes to save."' in tag
    page = configured.get("/settings/administrators/").content.decode()
    add = re.search(r'<button[^>]*id="add-admin"[^>]*>', page).group(0)
    assert 'data-unavailable="prerequisite"' in add
    assert "Enter an email address to add." in page


# ---- Saving in place (UI-R-010) --------------------------------------------


def test_change_timezone_in_place(configured):
    """The helper gets only the section's HTML and the status words; the
    change is audited with the administrator as actor."""
    response = post(
        configured,
        "/settings/parish/",
        {"timezone": "America/Denver"},
        region="timezone-region",
    )
    body = response.content.decode()
    assert response.status_code == 200
    assert response["X-ParishKit-Region"] == "timezone-region"
    assert "<html" not in body and 'id="s-tz"' in body
    assert '<option value="America/Denver" selected>' in body
    assert status_words(response) == "Saved. Schedules run in Mountain (Denver) time."
    assert CoreSettings.load().timezone == "America/Denver"
    record = last("settings.set")
    assert (record.actor, record.details) == (ME, {"timezone": "America/Denver"})
    # The new region carries the new version, so the next save is current.
    assert parish.version() in body


def test_change_timezone_without_the_helper_returns_to_the_page(configured):
    """A browser posting the form itself is sent back to the page."""
    response = post(configured, "/settings/parish/", {"timezone": "America/Denver"})
    assert (response.status_code, response["Location"]) == (303, "/settings/parish/")
    assert CoreSettings.load().timezone == "America/Denver"


def test_invalid_timezone_is_refused_at_the_field(configured):
    """UI-R-015: the field is marked, the summary links to it, and nothing
    is saved."""
    response = post(
        configured,
        "/settings/parish/",
        {"timezone": "Nowhere"},
        region="timezone-region",
    )
    body = response.content.decode()
    assert response.status_code == 400
    assert response["X-ParishKit-Region"] == "timezone-region"
    assert status_words(response) == settings_page.REFUSED
    assert re.search(r'id="s-tz"[^>]*aria-invalid="true"', body)
    assert '<a href="#s-tz" data-error-for="s-tz">Choose the parish' in body
    assert 'id="s-tz-error"><svg' in body
    # A refused form shows what was submitted, so Save stays available.
    assert "data-refused" in body
    assert 'data-unavailable="prerequisite"' not in body
    assert CoreSettings.load().timezone == ""  # none saved


def test_an_unknown_saved_time_zone_is_asked_for(configured):
    """An update's zone data can drop the saved zone: the page shows none as
    if it were saved, and posting none is refused (#4512)."""
    choose = '<option value="" selected>Choose the time zone</option>'
    assert choose not in configured.get("/settings/parish/").content.decode()
    CoreSettings.objects.update(timezone="America/Nowhere")
    body = configured.get("/settings/parish/").content.decode()
    assert choose in body
    assert body.count(" selected>") == 1
    response = post(
        configured, "/settings/parish/", {"timezone": ""}, region="timezone-region"
    )
    assert response.status_code == 400
    assert choose in response.content.decode()
    assert CoreSettings.load().timezone == "America/Nowhere"
    response = post(configured, "/settings/parish/", {"timezone": "America/New_York"})
    assert response.status_code == 303
    assert choose not in configured.get("/settings/parish/").content.decode()


# ---- Out of date (UI-R-004) ------------------------------------------------


def test_a_stale_timezone_save_is_refused_and_keeps_the_edit(configured):
    """Someone else saved first: nothing is saved, the edit stays, and Save
    waits for a reload."""
    old = parish.version()
    other = Client()
    other.cookies = configured.cookies
    post(other, "/settings/parish/", {"timezone": "America/Chicago"})
    response = post(
        configured,
        "/settings/parish/",
        {"timezone": "America/Denver"},
        region="timezone-region",
        version=old,
    )
    body = response.content.decode()
    assert response.status_code == 409
    assert status_words(response) == settings_page.OUT_OF_DATE
    assert "This page is out of date" in body
    assert '<option value="America/Denver" selected>' in body
    link = '<a class="notice-action" href="/settings/parish/" target="_blank"'
    assert link in body and "See the current settings (opens a new tab)" in body
    assert 'data-reason-prerequisite="Reload the page to save again."' in body
    assert "data-stale" in body
    assert CoreSettings.load().timezone == "America/Chicago"


@pytest.mark.parametrize(
    "url, region, refused, corrected",
    [
        (
            "/settings/parish/",
            "timezone-region",
            {"timezone": "Nowhere"},
            {"timezone": "America/Denver"},
        ),
        (
            "/settings/sign-in/",
            "provider-region",
            {"kind": "google", "client_id": ""},
            {"kind": "google", "client_id": CLIENT_ID},
        ),
    ],
)
def test_a_refused_form_keeps_the_version_it_was_checked_against(
    configured, monkeypatch, url, region, refused, corrected
):
    """UI-R-004: a save lands between a refusal's check and its answer;
    the refused form still carries the checked version, so correcting the
    error is refused as out of date instead of overwriting that save."""
    checked = version_for(url)
    real = settings_page.answer

    def racing_answer(*args, **kwargs):
        """Another administrator saves just after the check."""
        settings = CoreSettings.load()
        settings.timezone = "America/Chicago"
        settings.save()
        IdentityProvider.configure("google", CLIENT_ID)
        return real(*args, **kwargs)

    monkeypatch.setattr(settings_page, "answer", racing_answer)
    response = post(configured, url, refused, region=region)
    monkeypatch.undo()
    assert response.status_code == 400
    shown = re.search(r'name="version" value="([^"]*)"', response.content.decode())
    assert shown.group(1) == checked != version_for(url)
    retry = post(configured, url, corrected, region=region, version=shown.group(1))
    assert retry.status_code == 409
    assert CoreSettings.load().timezone == "America/Chicago"


def test_a_save_without_a_version_is_out_of_date(configured):
    """The server always checks: a form without its version saves nothing."""
    response = configured.post("/settings/parish/", {"timezone": "America/Denver"})
    assert response.status_code == 409
    assert CoreSettings.load().timezone == ""  # none saved


def test_a_stale_provider_save_is_refused(configured):
    """A new secret saved meanwhile makes the provider section out of date,
    and the typed values (never the secret) stay."""
    old = sign_in.version()
    secrets.put(IdentityProvider.CLIENT_SECRET, "rotated-meanwhile")
    IdentityProvider.configure("google", CLIENT_ID)
    response = post(
        configured,
        "/settings/sign-in/",
        {"kind": "google", "client_id": "typed-client", "client_secret": "typed"},
        region="provider-region",
        version=old,
    )
    body = response.content.decode()
    assert response.status_code == 409
    assert 'value="typed-client"' in body and 'typed"' not in body
    assert IdentityProvider.current().client_id == CLIENT_ID
    assert secrets.get(IdentityProvider.CLIENT_SECRET) == "rotated-meanwhile"


def test_a_stale_administrator_action_shows_the_current_list(configured):
    """The list changed meanwhile: nothing is done, the current list is
    shown with its version, and the typed address stays to try again."""
    old = administrators.version()
    AllowlistEntry.objects.create(address="added@example.org")
    response = post(
        configured,
        "/settings/administrators/add/",
        {"address": "typed@example.org"},
        region="admins-region",
        version=old,
    )
    body = response.content.decode()
    assert response.status_code == 409
    assert "This page is out of date" in body
    assert "The list below is current now" in body
    assert "added@example.org" in body
    assert 'value="typed@example.org"' in body
    assert administrators.version() in body
    assert not AllowlistEntry.objects.filter(address="typed@example.org").exists()


def test_a_first_sign_in_does_not_make_the_list_stale(configured):
    """Binding an account is not a change to the list."""
    entry = AllowlistEntry.objects.create(address="other@example.org")
    before = administrators.version()
    entry.issuer, entry.subject = "issuer", "subject"
    entry.save()
    assert administrators.version() == before


def test_a_new_secret_alone_changes_the_provider_version(configured):
    """The provider's version follows every save, a new secret included."""
    before = sign_in.version()
    post(
        configured,
        "/settings/sign-in/",
        {"kind": "google", "client_id": CLIENT_ID, "client_secret": "rotated"},
    )
    assert sign_in.version() != before


# ---- Administrators (UI-R-030 to UI-R-032) ---------------------------------


def test_administrators_are_a_table_with_named_row_actions(configured):
    """A table in its scrolling region; each row's actions are icon buttons
    named for the row, each opening its own confirm dialog."""
    other = AllowlistEntry.objects.create(address="other@example.org")
    page = configured.get("/settings/administrators/").content.decode()
    me = AllowlistEntry.objects.get(address=ME)
    assert re.search(r'class="table-wrap"[^>]*role="region"[^>]*tabindex="0"', page)
    assert '<th scope="row" class="settings-address">other@example.org' in page
    for entry in (me, other):
        assert f'aria-label="Remove {entry.address}"' in page
        assert f'data-confirm="remove-dialog-{entry.pk}"' in page
        dialog = page.split(f'id="remove-dialog-{entry.pk}"')[1].split("</dialog>")[0]
        assert f"Remove {entry.address}?" in dialog
        assert 'data-inplace data-inplace-region="admins-region"' in dialog
        assert "data-dialog-close>Cancel</button>" in dialog
        assert 'class="btn btn-danger"' in dialog
    # Your own row says what removing it does to you.
    mine = page.split(f'id="remove-dialog-{me.pk}"')[1].split("</dialog>")[0]
    assert "you are signed out at once" in mine
    # Unlink account is offered on the linked address only.
    assert f'aria-label="Unlink account of {ME}"' in page
    assert "Unlink account of other@example.org" not in page
    unlink = page.split(f'id="unlink-dialog-{me.pk}"')[1].split("</dialog>")[0]
    assert "Unlink account</button>" in unlink
    assert "Links at next sign-in" in page and ">Linked</span>" in page


def test_remove_on_the_last_administrator_is_unavailable_with_its_reason(configured):
    """UI-R-013: the last Remove stays in place, unavailable, its reason on
    the line it names as its description."""
    entry = AllowlistEntry.objects.get()
    page = configured.get("/settings/administrators/").content.decode()
    button = re.search(rf'<button[^>]*id="remove-{entry.pk}"[^>]*>', page).group(0)
    assert 'aria-disabled="true"' in button
    assert 'data-unavailable="prerequisite"' in button
    assert 'aria-describedby="admins-line-reason"' in button
    reason = "The last administrator can't be removed: add another administrator first."
    assert (
        f'<p class="status-line" id="admins-line" data-line-parts>'
        f"{parts('admins-line', reason=reason)}</p>"
    ) in page


def test_add_and_remove_an_administrator_in_place(configured):
    """Addresses are added normalized and removed, each audited, each
    answered with the administrators' region."""
    response = post(
        configured,
        "/settings/administrators/add/",
        {"address": "New@Example.org"},
        region="admins-region",
    )
    assert response.status_code == 200
    assert response["X-ParishKit-Region"] == "admins-region"
    assert status_words(response) == "Added. They can sign in now."
    assert "new@example.org" in response.content.decode()
    entry = AllowlistEntry.objects.get(address="new@example.org")
    assert (last("allowlist.add").actor, last("allowlist.add").target) == (
        ME,
        "new@example.org",
    )
    response = post(
        configured,
        f"/settings/administrators/{entry.pk}/remove/",
        region="admins-region",
    )
    assert status_words(response) == "Removed. That address can no longer sign in."
    assert "new@example.org" not in response.content.decode()
    assert not AllowlistEntry.objects.filter(address="new@example.org").exists()
    assert last("allowlist.remove").target == "new@example.org"


@pytest.mark.parametrize(
    "address, message", [("nope", "full email address"), (ME, "already on the list")]
)
def test_add_is_refused_at_the_field(configured, address, message):
    """Bad and duplicate addresses are marked at the field and summarized."""
    response = post(
        configured,
        "/settings/administrators/add/",
        {"address": address},
        region="admins-region",
    )
    body = response.content.decode()
    assert response.status_code == 400
    assert message in body
    assert re.search(r'id="s-admin-address"[^>]*aria-invalid="true"', body)
    assert 'data-error-for="s-admin-address"' in body
    assert f'value="{address}"' in body
    assert AllowlistEntry.objects.count() == 1


def test_with_microsoft_the_section_asks_for_the_sign_in_name(configured):
    """Sync compares the user principal name, which often is no email address."""
    google = configured.get("/settings/administrators/").content.decode()
    assert ">Email address</th>" in google and "Microsoft 365" not in google
    intro = "Only these email addresses can sign in to Sync. Each address is linked to "
    assert f">{intro}the account that first signs in with it.</p>" in google
    add = "Their own parish staff email address, exactly as they sign in with it."
    assert f'<p class="help" id="s-admin-help">{add}</p>' in google
    # Not through configure(), which would sign everybody out.
    IdentityProvider.objects.update(kind="entra", tenant_id=TENANT)
    page = configured.get("/settings/administrators/").content.decode()
    assert ">Microsoft 365 sign-in name</th>" in page
    assert "Only these Microsoft 365 sign-in names can sign in to Sync." in page
    help_text = page.split('id="s-admin-help">')[1].split("</p>")[0]
    assert "Microsoft Entra admin center: it is the User principal name" in help_text
    assert 'aria-describedby="s-admin-help s-admin-error"' in page
    assert page.count("Enter a Microsoft 365 sign-in name to add.") == 2
    section = page[page.index('id="admins-h"') :]
    assert "email address" not in section.replace("differ from their email address", "")
    response = post(
        configured,
        "/settings/administrators/add/",
        {"address": "nope"},
        region="admins-region",
    )
    assert response.status_code == 400
    assert "Enter a full Microsoft 365 sign-in name" in response.content.decode()
    assert address_words() is WORDS["entra"]
    IdentityProvider.objects.all().delete()
    assert address_words() is WORDS["google"]  # With none saved.


@pytest.mark.parametrize(
    ("saved", "other", "wanted"),
    [
        ("google", "entra", "must be there with their Microsoft 365 sign-in name"),
        ("entra", "google", "must be there with their email address"),
    ],
)
def test_sign_in_says_what_to_check_before_another_provider(
    configured, saved, other, wanted
):
    """Else the change would lock everybody out. Shown only once the other is chosen."""
    tenant = TENANT if saved == "entra" else ""
    IdentityProvider.objects.update(kind=saved, tenant_id=tenant)
    page = configured.get("/settings/sign-in/").content.decode()
    (notice,) = re.findall(
        r'<div class="notice notice-warning settings-.*?</div>', page, re.S
    )
    assert "<code>sudo parishkit-sync recover add NAME</code>" in notice
    assert f'<p data-provider="{other}" hidden><strong>Before you save, check' in notice
    assert notice.count("data-provider") == 1 and wanted in notice
    shown = post(configured, "/settings/sign-in/", {"kind": other, "client_id": ""})
    assert f'<p data-provider="{other}"><strong>Before' in shown.content.decode()


def test_last_administrator_cannot_be_removed(configured):
    """Removing the only entry would lock everyone out: the server refuses
    it too, whatever the page showed."""
    entry = AllowlistEntry.objects.get()
    response = post(
        configured,
        f"/settings/administrators/{entry.pk}/remove/",
        region="admins-region",
    )
    assert response.status_code == 400
    assert status_words(response) == settings_page.NOTHING_DONE
    body = response.content.decode()
    assert "Nothing was changed" in body and "Add another administrator" in body
    assert AllowlistEntry.objects.exists()


def test_removing_yourself_signs_you_out(configured):
    """Your own entry can go while another remains; your session ends, and
    the answer says so."""
    AllowlistEntry.objects.create(address="other@example.org")
    me = AllowlistEntry.objects.get(address=ME)
    response = post(
        configured,
        f"/settings/administrators/{me.pk}/remove/",
        region="admins-region",
    )
    assert "You are signed out now" in status_words(response)
    assert "You are signed out" in response.content.decode()
    assert configured.get("/settings/")["Location"].startswith("/sign-in/")


def test_unlink_an_account(configured, django_user_model):
    """Unlinking a binding ends that administrator's sessions."""
    other_user = django_user_model.objects.create(username="sync-other")
    other = AllowlistEntry.objects.create(
        address="other@example.org", issuer="i", subject="s", user=other_user
    )
    response = post(
        configured,
        f"/settings/administrators/{other.pk}/reset/",
        region="admins-region",
    )
    assert status_words(response).startswith("Unlinked.")
    other.refresh_from_db()
    assert not other.bound
    assert not django_user_model.objects.filter(username="sync-other").exists()
    assert last("allowlist.reset_binding").target == "other@example.org"


@pytest.mark.parametrize("action", ["remove", "reset"])
def test_row_actions_keep_the_address_typed_in_add(configured, action):
    """Remove and Unlink account swap the whole section, Add's field too:
    the address typed there and sent along is shown again, saved or out of
    date, and is not added."""
    other = AllowlistEntry.objects.create(
        address="other@example.org", issuer="i", subject="s"
    )
    page = configured.get("/settings/administrators/").content.decode()
    dialog = page.split(f'id="{action.replace("reset", "unlink")}-dialog-{other.pk}"')
    form = dialog[1].split("</form>")[0]
    assert '<input type="hidden" name="address" value="" data-draft>' in form
    url = f"/settings/administrators/{other.pk}/{action}/"
    draft = {"address": "typed@example.org"}
    response = post(configured, url, draft, region="admins-region")
    assert response.status_code == 200
    assert 'id="s-admin-address"' in (body := response.content.decode())
    assert re.search(r'id="s-admin-address"[^>]*value="typed@example.org"', body)
    stale = post(configured, url, draft, region="admins-region", version="old")
    assert stale.status_code == 409
    assert re.search(
        r'id="s-admin-address"[^>]*value="typed@example.org"', stale.content.decode()
    )
    assert not AllowlistEntry.objects.filter(address="typed@example.org").exists()


def test_unknown_entry_is_explained(configured):
    """An entry removed meanwhile gets a message, not a 500."""
    response = post(configured, "/settings/administrators/999/reset/")
    assert response.status_code == 400
    assert "no longer on the list" in response.content.decode()


# ---- The sign-in provider --------------------------------------------------


def test_the_page_warns_before_a_provider_change(configured):
    """The warning is there before anyone saves."""
    page = configured.get("/settings/sign-in/").content.decode()
    assert "A new provider, client ID or tenant signs everyone out" in page
    assert "A new client secret alone keeps everyone signed in" in page
    assert f'data-saved-kind="google" data-saved-client="{CLIENT_ID}"' in page


def test_the_secrets_help_asks_for_the_new_apps(configured, monkeypatch):
    """Core spec "Settings": the saved secret belongs to the saved app, so
    its help asks for a new one once the form names another app. Which
    wording shows is a class; settings.js follows the edits."""

    def shown(body):
        """The wordings not hidden."""
        return re.findall(r'<span data-secret-help="(\w+)">', body)

    page = configured.get("/settings/sign-in/").content.decode()
    assert shown(page) == ["saved"] and 'placeholder="Saved"' in page
    for data, expected in (
        ({"kind": "google", "client_id": "another"}, ["new"]),
        ({"kind": "entra", "client_id": CLIENT_ID, "tenant_id": TENANT}, ["new"]),
        ({"kind": "nope", "client_id": CLIENT_ID}, ["saved"]),
    ):
        response = post(
            configured, "/settings/sign-in/", data, region="provider-region"
        )
        assert response.status_code == 400
        body = response.content.decode()
        assert shown(body) == expected
        assert ('placeholder="Saved"' in body) == (expected == ["saved"])
    monkeypatch.setattr(secrets, "readable", lambda name: False)
    page = configured.get("/settings/sign-in/").content.decode()
    assert "No client secret is saved." in page and shown(page) == []


def test_new_secret_keeps_everyone_signed_in(configured):
    """Rotating only the secret keeps bindings and sessions."""
    response = post(
        configured,
        "/settings/sign-in/",
        {"kind": "google", "client_id": CLIENT_ID, "client_secret": "rotated"},
        region="provider-region",
    )
    assert response.status_code == 200
    assert status_words(response) == "Saved. Everyone stays signed in."
    assert "rotated" not in response.content.decode()
    assert secrets.get(IdentityProvider.CLIENT_SECRET) == "rotated"
    assert configured.get("/settings/sign-in/").status_code == 200
    record = last("identity_provider.set")
    assert record.actor == ME
    assert record.details["client_secret_changed"] is True
    assert "rotated" not in repr(record.details)


def test_new_client_signs_everyone_out(configured):
    """Another provider or client resets bindings, including your own."""
    response = post(
        configured,
        "/settings/sign-in/",
        {
            "kind": "entra",
            "client_id": "entra-client",
            "tenant_id": TENANT,
            "client_secret": "entra-secret",
        },
        region="provider-region",
    )
    assert response.status_code == 200
    words = status_words(response)
    assert "signs in again with the new provider" in words
    assert "You are signed out now" in words
    assert "entra-secret" not in response.content.decode()
    assert IdentityProvider.current().tenant_id == TENANT
    assert not AllowlistEntry.objects.get().bound
    assert configured.get("/settings/")["Location"].startswith("/sign-in/")


def test_new_client_without_its_secret_is_refused(configured):
    """The old secret cannot be kept for a different client."""
    response = post(
        configured,
        "/settings/sign-in/",
        {"kind": "google", "client_id": "another"},
        region="provider-region",
    )
    body = response.content.decode()
    assert response.status_code == 400
    assert "client secret for this provider" in body
    assert re.search(r'id="s-secret"[^>]*aria-invalid="true"', body)
    assert IdentityProvider.current().client_id == CLIENT_ID


def test_refused_provider_keeps_what_was_typed(configured):
    """UI-R-015, UI-R-017: the refused section shows the typed values and
    marks each refused field; never the secret."""
    response = post(
        configured,
        "/settings/sign-in/",
        {
            "kind": "entra",
            "client_id": "entra-client",
            "tenant_id": "not-a-guid",
            "client_secret": "typed-secret",
        },
        region="provider-region",
    )
    body = response.content.decode()
    assert response.status_code == 400
    assert 'value="entra-client"' in body and 'value="not-a-guid"' in body
    assert re.search(r'id="s-kind-entra"[^>]*checked', body)
    assert re.search(r'id="s-tenant"[^>]*aria-invalid="true"', body)
    assert 'data-error-for="s-tenant"' in body
    assert "typed-secret" not in body


def test_the_tenant_shows_only_for_microsoft(configured):
    """UI-R-014: the tenant field is hidden and disabled (not sent) for
    Google."""
    page = configured.get("/settings/sign-in/").content.decode()
    assert re.search(r'id="s-tenant"[^>]*disabled', page)
    assert '<div class="field" data-provider="entra" hidden>' in page
    # Reveal needs no fresh sign-in (SEC-R-001), so no auth_time step.
    assert "auth_time" not in page and 'id="s-claim-help"' not in page


def test_provider_check_runs_in_the_save_transaction(configured, monkeypatch):
    """The saved-provider check runs inside the transaction that saves.

    Sync's SQLite transactions take the write lock when they begin, so no
    other change can land between the check and the save. The test client
    already wraps the test in a transaction, so the check must be nested
    one level deeper than the view itself.
    """
    from django.db import connection

    from parishkit.sync.accounts import changes

    depths = []
    real = IdentityProvider.current.__func__

    def recording(cls):
        depths.append(len(connection.savepoint_ids))
        return real(cls)

    monkeypatch.setattr(IdentityProvider, "current", classmethod(recording))
    changes.set_provider(
        {"kind": "google", "client_id": CLIENT_ID, "client_secret": ""}, actor=ME
    )
    assert depths and depths[0] >= 1


def test_the_wizard_and_settings_share_the_change_functions(monkeypatch):
    """One validation and audit rule for both pages."""
    from parishkit.sync.accounts import changes
    from parishkit.sync.core import changes as core_changes
    from parishkit.sync.setup import views as wizard

    assert wizard.changes is changes and wizard.core_changes is core_changes
    # UI-R-004: the wizard's step revisions and Settings' section versions
    # are built from the same saved values, by the same fingerprint.
    assert wizard.SAVED["provider"] is changes.saved_provider
    # The wizard's has the kind of provider too, for which it asks the address.
    AllowlistEntry.objects.create(address="admin@example.org")
    assert wizard.SAVED["administrator"]() == ["google", changes.saved_allowlist()]
    assert wizard.SAVED["timezone"] is core_changes.saved_timezone
    assert parish.version() == wizard.revision("timezone", wizard.STEPS["setup"])
    calls = []
    monkeypatch.setattr(
        changes, "set_provider", lambda data, actor: calls.append(actor) or {}
    )

    class Request:
        POST = {}

    assert wizard.save_provider(Request(), None) == {}
    assert calls == [wizard.ACTOR]


@pytest.mark.parametrize("ending", ["remove", "unlink"])
@pytest.mark.parametrize(
    "url, data",
    [
        ("/settings/parish/", {"timezone": "America/Denver"}),
        ("/settings/administrators/add/", {"address": "new@example.org"}),
    ],
)
def test_an_administrator_removed_while_waiting_changes_nothing(
    configured, monkeypatch, ending, url, data
):
    """The actor is re-checked under the write lock: removed or unlinked
    after being let in (which changes neither the provider's nor the time
    zone's version), the save is refused as signed out."""
    AllowlistEntry.objects.create(address="other@example.org")
    version = version_for(url)
    real = settings_page.transaction.atomic

    @contextmanager
    def racing():
        """Another administrator removes or unlinks this one first."""
        mine = AllowlistEntry.objects.get(address=ME)
        mine.reset_binding() if ending == "unlink" else mine.delete()
        with real():
            yield

    # Only the page's own transaction: Django's is used everywhere else.
    monkeypatch.setattr(settings_page, "transaction", SimpleNamespace(atomic=racing))
    response = post(configured, url, data, region="admins-region", version=version)
    assert response.status_code == 401
    assert response.json()["error"] == "signed_out"
    assert CoreSettings.load().timezone == ""
    assert not AllowlistEntry.objects.filter(address="new@example.org").exists()
    assert not AuditRecord.objects.filter(
        action__in=["settings.set", "allowlist.add"]
    ).exists()


def test_a_browser_post_from_a_removed_administrator_goes_to_sign_in(
    configured, monkeypatch
):
    """Without the helper, the refusal is the way to sign in."""
    AllowlistEntry.objects.create(address="other@example.org")
    real = settings_page.transaction.atomic

    @contextmanager
    def racing():
        """This administrator is unlinked first."""
        AllowlistEntry.objects.get(address=ME).reset_binding()
        with real():
            yield

    version = version_for("/settings/parish/")
    # Only the page's own transaction: Django's is used everywhere else.
    monkeypatch.setattr(settings_page, "transaction", SimpleNamespace(atomic=racing))
    response = post(
        configured, "/settings/parish/", {"timezone": "UTC"}, version=version
    )
    assert response.status_code == 302
    assert response["Location"].startswith("/sign-in/")
    assert CoreSettings.load().timezone == ""


# ---- Maintenance, CSRF and addresses --------------------------------------


@pytest.mark.parametrize(
    "url, data",
    [
        ("/settings/parish/", {"timezone": "America/Denver"}),
        (
            "/settings/sign-in/",
            {"kind": "google", "client_id": "x", "client_secret": "y"},
        ),
        ("/settings/administrators/add/", {"address": "new@example.org"}),
    ],
)
def test_changes_are_refused_during_maintenance(
    configured, settings, tmp_path, url, data
):
    """Settings saves are configuration: the barrier refuses them, with the
    page or, for the helper, JSON in the barrier's words."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    assert post(configured, url, data).status_code == 503
    response = post(configured, url, data, region="admins-region")
    assert response.status_code == 503
    assert response.json()["error"] == "maintenance"
    assert CoreSettings.load().timezone == ""  # none saved
    assert IdentityProvider.current().client_id == CLIENT_ID
    assert AllowlistEntry.objects.count() == 1


def test_the_page_during_maintenance_marks_every_change_unavailable(
    configured, settings, tmp_path
):
    """The page still opens, and carries the reason sync.js puts on every
    Settings control (UI-R-013)."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    response = configured.get("/settings/administrators/")
    assert response.status_code == 200
    assert (
        'data-maintenance="Changes are paused while Sync is being updated or repaired '
        '(Updating to 1.4.0)."' in response.content.decode()
    )


def test_changes_need_a_csrf_token(configured):
    """Every Settings form is CSRF-protected."""
    checked = Client(enforce_csrf_checks=True)
    checked.cookies = configured.cookies
    response = post(checked, "/settings/parish/", {"timezone": "America/Denver"})
    assert response.status_code == 403
    assert CoreSettings.load().timezone == ""  # none saved


def test_get_of_an_action_returns_to_the_page(configured):
    """A GET of an administrators' action changes nothing and shows their
    page."""
    entry = AllowlistEntry.objects.get()
    for action in ("add/", f"{entry.pk}/remove/", f"{entry.pk}/reset/"):
        response = configured.get(f"/settings/administrators/{action}")
        assert (response.status_code, response["Location"]) == (
            303,
            "/settings/administrators/",
        )
    assert AllowlistEntry.objects.get().bound


@pytest.mark.parametrize(
    "old, url, region, data",
    [
        (
            "/settings/timezone/",
            "/settings/parish/",
            "timezone-region",
            {"timezone": "America/Denver"},
        ),
        (
            "/settings/provider/",
            "/settings/sign-in/",
            "provider-region",
            {"kind": "google", "client_id": CLIENT_ID, "client_secret": "rotated"},
        ),
    ],
)
def test_the_addresses_before_the_pages_still_work(configured, old, url, region, data):
    """A GET goes to the section's page; a page left open across the update
    (its helper follows no redirect) still saves, with every rule kept."""
    response = configured.get(old)
    assert (response.status_code, response["Location"]) == (302, url)
    stale = post(configured, old, data, region=region, version="old")
    assert stale.status_code == 409
    version = version_for(url)
    saved = post(configured, old, data, region=region, version=version)
    assert saved.status_code == 200
    assert saved["X-ParishKit-Region"] == region
    assert f'action="{url}"' in saved.content.decode()
    assert version_for(url) != version


# ---- The Jobs section (jobs spec, Concurrency and During an update) ---------


@pytest.fixture(autouse=True)
def memory(monkeypatch, tmp_path):
    """Says how many MB the server has: 1 GB, until a test says otherwise."""
    monkeypatch.setattr(limits, "MEMINFO", tmp_path / "meminfo")

    def has(megabytes):
        """The server has so much."""
        words = f"MemTotal:       {megabytes * 1024} kB\nMemFree:  1 kB\n"
        limits.MEMINFO.write_text(words)

    has(961)
    return has


def drain(client, minutes, version=None, at_once="1"):
    """Save the limit of an update's wait, and how many jobs run at once."""
    given = {} if version is None else {"version": version}
    return post(
        client,
        "/settings/jobs/",
        {"drain_limit_minutes": minutes, "concurrent_runs": at_once},
        region="jobs-region",
        **given,
    )


def test_change_how_long_an_update_waits(configured):
    """1 hour by default. The bounds can be saved, and the audit record holds
    the change."""
    page = configured.get("/settings/jobs/").content.decode()
    assert re.search(r'id="s-drain"[^>]*value="60"', page)
    assert "A job that still runs then is stopped." in page
    assert "Save job settings</button>" in page
    for minutes in (10, 120):
        response = drain(configured, str(minutes))
        assert response.status_code == 200
        assert status_words(response) == "Saved. The next update uses this limit."
        assert CoreSettings.drain_limit() == 60 * minutes
        record = last("settings.set")
        assert (record.actor, record.details) == (ME, {"drain_limit_minutes": minutes})


@pytest.mark.parametrize("minutes", ["9", "121", "", "1.5", "an hour"])
def test_a_wait_out_of_bounds_is_refused_at_its_field(configured, minutes):
    """In words that say what is allowed; what was typed stays."""
    response = drain(configured, minutes)
    body = response.content.decode()
    assert response.status_code == 400
    error = body.split('id="s-drain-error">')[1].split("</p>")[0]
    assert error.endswith("Enter a whole number of minutes from 10 to 120.")
    assert f'value="{minutes}"' in body
    assert CoreSettings.drain_limit() == 3600 and last("settings.set") is None


def test_a_stale_save_of_the_wait_is_refused(configured):
    """Someone else changed it first."""
    old = jobs.version()
    drain(configured, "30")
    assert drain(configured, "90", old).status_code == 409
    assert CoreSettings.drain_limit() == 1800


def at_once(body):
    """The choices of how many jobs run at once: the one that is made, and
    those that are unavailable."""
    found = re.findall(r'<input[^>]*name="concurrent_runs" value="(\d)"([^>]*)>', body)
    assert [value for value, _ in found] == ["1", "2", "3"]
    (chosen,) = [value for value, rest in found if " checked" in rest]
    assert not any(" disabled" in rest for _, rest in found)
    for value, rest in found:
        described = 'aria-describedby="s-at-once-small"' in rest
        assert described == ('aria-disabled="true"' in rest), value
    return chosen, [value for value, rest in found if "aria-disabled" in rest]


def test_change_how_many_jobs_run_at_once(configured, monkeypatch):
    """One by default. It holds at once, so the scheduler looks."""
    woken = []
    monkeypatch.setattr(jobs.scheduler, "wake", lambda: woken.append(1))
    assert at_once(configured.get("/settings/jobs/").content.decode()) == ("1", [])
    for many in ("3", "2"):
        response = drain(configured, "60", at_once=many)
        assert status_words(response) == (
            "Saved. This counts at once. Jobs that are running go on."
        )
        assert at_once(response.content.decode()) == (many, [])
        assert limits.in_force() == int(many)
        assert last("settings.set").details == {"concurrent_runs": int(many)}
    assert len(woken) == 2


def test_why_one_at_a_time_when_sync_itself_went_back_to_it(configured):
    """With the time. It goes once a person chooses, not for another change."""
    from parishkit.sync.jobs import queue

    def told():
        """What the page says of it."""
        body = configured.get("/settings/jobs/").content.decode()
        found = re.search(r'id="s-at-once-lowered">(.*?)</p>', body)
        assert ("s-at-once-help s-at-once-lowered " in body) is bool(found)
        return found and re.sub(r"<[^>]+>", "", found[1])

    assert told() is None
    drain(configured, "60", at_once="2")
    for _ in range(queue.SHARED_CRASHES):
        assert told() is None
        queue.count_shared_crash(timezone.now(), sure=True)
    assert CoreSettings.run_limit() == 1
    assert re.fullmatch(
        r"Sync set this to one at a time on \w{3} \d+, \d{4}, \d+:\d\d [AP]M, as it "
        r"went down three times\.",
        told(),
    )
    drain(configured, "30")
    assert told()
    for many in ("2", "1"):
        drain(configured, "30", at_once=many)
        assert told() is None


@pytest.mark.parametrize("many", ["0", "4", "", "two"])
def test_no_other_number_of_jobs_at_once(configured, many):
    """A page sends none of these; nothing else of the form is saved."""
    response = drain(configured, "30", at_once=many)
    assert response.status_code == 400
    body = response.content.decode()
    assert "Choose how many, from 1 to 3." in body
    assert body.count('aria-invalid="true"') == 3
    assert limits.in_force() == 1 and CoreSettings.drain_limit() == 3600


def test_a_choice_stays_when_something_else_is_refused(configured):
    """Shown as submitted, and not marked; nothing is saved."""
    response = drain(configured, "5", at_once="3")
    assert response.status_code == 400
    body = response.content.decode()
    assert at_once(body) == ("3", [])
    assert body.count('aria-invalid="true"') == 1
    assert CoreSettings.run_limit() == 1


def test_a_stale_save_of_how_many_is_refused(configured):
    """Somebody else has chosen since: the version counts this setting too."""
    version = version_for("/settings/jobs/")
    drain(configured, "60", at_once="3")
    assert version_for("/settings/jobs/") != version
    response = drain(configured, "60", version, at_once="2")
    assert response.status_code == 409
    assert CoreSettings.run_limit() == 3


@pytest.mark.parametrize("stored, runs", [(0, 1), (4, 3), (70, 3)])
def test_a_stored_number_out_of_bounds(configured, memory, stored, runs):
    """It counts as the nearest that there is, which the page shows."""
    CoreSettings.load()
    CoreSettings.objects.update(concurrent_runs=stored)
    assert limits.in_force() == runs
    assert at_once(configured.get("/settings/jobs/").content.decode())[0] == str(runs)
    memory(458)
    assert limits.in_force() == 1


def test_a_small_server_runs_one_job_at_a_time(configured, memory):
    """More is unavailable with the reason, and refused to an older page. The
    rest can be saved."""
    memory(458)
    body = configured.get("/settings/jobs/").content.decode()
    assert at_once(body) == ("1", ["2", "3"])
    need = "More than one at a time needs a server sold with 1 GB or more."
    assert need in body and "This server has about 512 MB." in body
    for many in ("2", " 2", "02", "3,"):
        response = drain(configured, "30", at_once=many)
        assert response.status_code == 400, many
        body = response.content.decode()
        assert body.count(need) > 1 and at_once(body) == ("1", ["2", "3"])
        assert CoreSettings.run_limit() == 1 and CoreSettings.drain_limit() == 3600
    assert drain(configured, "30").status_code == 200
    assert CoreSettings.drain_limit() == 1800


def test_a_server_that_was_made_smaller(configured, memory):
    """One at a time at once, and the page says what was chosen. That stays,
    whatever else is saved, and counts again with its memory back. Another
    than that can't be chosen."""
    drain(configured, "60", at_once="3")
    memory(458)
    assert limits.in_force() == 1
    body = configured.get("/settings/jobs/").content.decode()
    assert at_once(body) == ("3", ["2", "3"])
    assert "Up to 3 was chosen before, but only one runs at a time now." in body
    assert drain(configured, "30", at_once="3").status_code == 200
    assert (limits.in_force(), CoreSettings.drain_limit()) == (1, 1800)
    assert drain(configured, "30", at_once="2").status_code == 400
    memory(961)
    assert limits.in_force() == 3
    memory(458)
    assert drain(configured, "30", at_once="1").status_code == 200
    memory(961)
    assert limits.in_force() == 1


@pytest.mark.parametrize(
    "megabytes, small, words",
    [
        (230, True, "about 256 MB"),
        (458, True, "about 512 MB"),
        (700, True, "about 768 MB"),
        (899, True, "about 850 MB"),
        (900, False, "about 1 GB"),
        (961, False, "about 1 GB"),
        (1967, False, "about 2 GB"),
        (7900, False, "about 8 GB"),
    ],
)
def test_memory_as_people_know_it(configured, memory, megabytes, small, words):
    """From exactly 900 MB it is enough, and never "1 GB" when it isn't."""
    memory(megabytes)
    assert (limits.too_small(), limits.server_memory_words()) == (small, words)
    page = configured.get("/settings/jobs/").content.decode()
    assert f"This server has {words}." in page


def test_memory_that_can_not_be_read(configured):
    """Nothing is claimed of the server, and the choice is the person's."""
    limits.MEMINFO.unlink()
    drain(configured, "60", at_once="2")
    assert limits.in_force() == 2
    body = configured.get("/settings/jobs/").content.decode()
    assert at_once(body) == ("2", []) and "This server has" not in body


def test_what_a_job_needs_in_memory(configured):
    """The measured figure, until a job has run here."""
    page = configured.get("/settings/jobs/").content.decode()
    assert "A job needs about 140 MB of memory. This server has about 1 GB." in page
    run = Run.objects.create(kind=Kind.MANUAL, queued_at=timezone.now())
    for position, peak in enumerate((None, 90, 137, 31), 1):
        Step.objects.create(
            run=run,
            position=position,
            asked=True,
            preview=False,
            module="gone",
            job=f"job{position}",
            state="succeeded",
            peak_memory=peak and peak * 1024 * 1024,
        )
    page = configured.get("/settings/jobs/").content.decode()
    assert "The most memory a job has used here is 137 MB (" in page


def test_the_installer_advises_the_same_memory():
    """A server that it finds large enough can run more than one."""
    # Read, never imported, as in test_cli_commands.py.
    source = (Path(runtime.__file__).parent / "host/preflight.py").read_text()
    found = re.search(r"ADVISED_MEMORY = .*, (\d+) \* 1024 \* 1024$", source, re.M)
    assert int(found[1]) * jobs.MIB == limits.ENOUGH


# ---- The Logs section (logging spec, Retention) -----------------------------

LOGS = {"log_max_age_days": "30", "log_size_cap_mb": "200", "audit_max_age_days": "365"}


def test_the_logs_section_shows_the_saved_limits_with_help(configured):
    """The three limits, the size cap in megabytes, each with plain help
    saying what happens when the limit is reached (UI-R-005)."""
    page = configured.get("/settings/logs/").content.decode()
    assert '<h2 id="logs-h">Log limits</h2>' in page
    for field, value in (
        ("s-log-age", "90"),
        ("s-log-cap", "1024"),
        ("s-audit-age", "730"),
    ):
        assert re.search(rf'id="{field}"[^>]*value="{value}"', page)
        assert f'id="{field}-help"' in page and f'id="{field}-error"' in page
    assert "Logs older than this are deleted." in page
    assert "its oldest logs are deleted to make room. At least 100 MB" in page
    assert "nothing else removes them" in page


def test_change_the_log_limits_in_place(configured):
    """UI-R-010, UI-R-016: an explicit save in place; the limits are saved
    and audited as settings.set with the changed values only."""
    response = post(
        configured,
        "/settings/logs/",
        {**LOGS, "log_max_age_days": "90", "log_size_cap_mb": "2,048"},
        region="logs-region",
    )
    body = response.content.decode()
    assert response.status_code == 200
    assert response["X-ParishKit-Region"] == "logs-region"
    assert "<html" not in body and 'value="2048"' in body
    assert status_words(response).startswith("Saved. Retention uses these limits")
    settings = CoreSettings.load()
    assert settings.log_size_cap_bytes == 2048 * 1024 * 1024
    assert settings.audit_max_age_days == 365 and settings.log_max_age_days == 90
    record = last("settings.set")
    assert (record.actor, record.details) == (
        ME,
        {"log_size_cap_bytes": 2048 * 1024 * 1024, "audit_max_age_days": 365},
    )
    assert log_limits.version() in body


@pytest.mark.parametrize(
    "field, value, element, message",
    [
        (
            "log_max_age_days",
            "0",
            "s-log-age",
            "Enter a whole number of days from 1 to 36,500.",
        ),
        ("log_max_age_days", "36501", "s-log-age", "from 1 to 36,500."),
        ("audit_max_age_days", "two", "s-audit-age", "from 1 to 36,500."),
        (
            "log_size_cap_mb",
            "99",
            "s-log-cap",
            "Enter a whole number of megabytes, at least 100.",
        ),
        ("log_size_cap_mb", "", "s-log-cap", "at least 100."),
    ],
)
def test_a_log_limit_out_of_bounds_is_refused_at_its_field(
    configured, field, value, element, message
):
    """UI-R-015: the model's validators (the 100 MB floor; ages from 1 to
    36,500 days) mark the field, with a summary entry; nothing is saved."""
    response = post(
        configured, "/settings/logs/", {**LOGS, field: value}, region="logs-region"
    )
    body = response.content.decode()
    assert response.status_code == 400
    assert status_words(response) == settings_page.REFUSED
    assert re.search(rf'id="{element}"[^>]*aria-invalid="true"', body)
    assert message in body.split(f'id="{element}-error">')[1].split("</p>")[0]
    assert f'<a href="#{element}" data-error-for="{element}">' in body
    assert f'value="{value}"' in body  # what was typed stays
    assert CoreSettings.load().log_max_age_days == 90
    assert last("settings.set") is None


def test_a_stale_log_limits_save_is_refused(configured):
    """UI-R-004: someone else changed the limits first: nothing is saved,
    the edits stay, and Save waits for a reload."""
    old = log_limits.version()
    other = Client()
    other.cookies = configured.cookies
    post(other, "/settings/logs/", {**LOGS, "log_max_age_days": "45"})
    response = post(
        configured, "/settings/logs/", LOGS, region="logs-region", version=old
    )
    body = response.content.decode()
    assert response.status_code == 409
    assert status_words(response) == settings_page.OUT_OF_DATE
    assert "This page is out of date" in body and 'value="30"' in body
    assert "data-stale" in body
    assert CoreSettings.load().log_max_age_days == 45
