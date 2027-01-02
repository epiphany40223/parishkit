"""The generated module pages (#2216 tasks 2.1 to 2.3), against the fake
module: the Modules list and its switch, the configuration form for the
module and for a record (save, Add, Duplicate), and History (paging,
Compare, Revert). Every answer a page can get is pinned: 200 with the
region, 400 with marks, 409 out of date, 404, 503 during an update, and
the plain-browser forms of each (UI-R-003)."""

import re
from urllib.parse import unquote

import pytest

from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.modules import storage, upgrades, views
from parishkit.sync.modules.models import ModuleState

from .lines import parts
from .revisions import plant_revision, rewrite_revision
from .test_csp import inline_parts

NAME = "fake-module"
B = "b@example.org"
ADMIN = "admin@example.org"
MODULE = f"/modules/{NAME}/"
SCRIPT = {"X-ParishKit-Inplace": "1"}

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fake_module")]


def region(name):
    """The headers of an in-place request for region ``name``."""
    return {**SCRIPT, "X-ParishKit-Region": name}


def status_words(response):
    """The status line words the answer carries."""
    return unquote(response.headers.get("X-ParishKit-Status", ""))


# The form's own inputs; every field's input is named "cfg:" and its path.
OWN = ("base", "from", "from_base", "csrfmiddlewaretoken")


def cfg(data):
    """Form data as a page posts it: field paths under their cfg: names."""
    return {(key if key in OWN else f"cfg:{key}"): value for key, value in data.items()}


def settings_form(**changes):
    """The module form's fields as a page posts them, with ``changes``."""
    data = {
        "base": str(storage.module_base(NAME)),
        "display_name": "Example Parish",
        "retries": "3",
        "threshold": "0.5",
        "ratio": "0.25",
        "notify": "on",
        "digest": "",
        "report_to": "",
        "notes": "",
        "keywords": "",
        "options.when_leaving": "remove",
        "options.tone": "plain",
    }
    data.update(changes)
    return cfg(data)


def add_rule(group="lectors", actor=B, **fields):
    """Add a rule through storage; return its id."""
    _, record_id = storage.add_record(
        NAME, "rules", {"group": group, **fields}, actor=actor
    )
    return record_id


def rule_url(record_id, tail=""):
    """A rule's page."""
    return f"{MODULE}rules/{record_id}/{tail}"


def stored_rule(record_id):
    """A rule as the newest revision stores it."""
    return storage.find(storage.newest(NAME).document, "rules", record_id)[1]


def rule_form(record_id, **changes):
    """A rule's form as its page posts it, with ``changes``."""
    rule = stored_rule(record_id)
    data = {
        "base": str(storage.record_base(NAME, record_id)),
        "group": rule["group"],
        "enabled": "on" if rule["enabled"] else "off",
        "priority": str(rule["priority"]),
        "handling.when_leaving": rule["handling"]["when_leaving"],
        "handling.tone": rule["handling"]["tone"],
    }
    data.update(changes)
    return cfg(data)


# A rule's handling as its page posts it (its defaults).
HANDLING = {"handling.when_leaving": "keep", "handling.tone": "warm"}
LINK = {"address": "lectors-list@example.org"}

SOURCES = [
    {"type": "ministry", "ministries": ["Lectors"]},
    {"type": "workgroup", "workgroup": "Readers", "leaders_only": True},
]


# ---- The Modules list and the sidebar (2.1) ---------------------------------


def test_the_modules_page_lists_each_module_with_its_switch(signed_in):
    """Each module links to its page, with its description and an On/Off
    switch that saves in place into its own region."""
    body = signed_in.get("/modules/").content.decode()
    assert f'<a href="{MODULE}">Fake module</a>' in body
    assert "A made-up module for the framework" in body
    assert 'id="switch-fake-module"' in body
    assert f'action="{MODULE}enabled/"' in body
    assert 'data-inplace-region="switch-fake-module"' in body
    assert re.search(r'value="off" checked', body)
    assert inline_parts(body) == []


def test_without_modules_the_page_says_why(signed_in, settings):
    """UI-R-031: an empty list says why it is empty."""
    settings.SYNC_MODULES = []
    body = signed_in.get("/modules/").content.decode()
    assert "No modules are installed" in body
    assert "<table" not in body


def test_the_sidebar_lists_each_module_under_modules(signed_in):
    """The Modules group lists the Modules page, then each module; a record
    page is marked as its module's (UI-R-002)."""
    body = signed_in.get("/logs/").content.decode()
    assert f'<a href="{MODULE}">' in body
    record_id = add_rule()
    body = signed_in.get(rule_url(record_id)).content.decode()
    assert re.search(rf'<a href="{MODULE}" aria-current="page">', body)
    body = signed_in.get("/modules/").content.decode()
    assert re.search(r'<a href="/modules/" aria-current="page">', body)


def test_the_switch_turns_the_module_on_and_off_in_place(signed_in):
    """On saves at once (UI-R-016), answers with the switch's region and
    says so; Off likewise; both are audited."""
    response = signed_in.post(
        f"{MODULE}enabled/", {"on": "on"}, headers=region("switch-fake-module")
    )
    assert response.status_code == 200
    assert response["X-ParishKit-Region"] == "switch-fake-module"
    assert status_words(response) == "Saved: Fake module is on."
    assert 'value="on" checked' in response.content.decode()
    assert storage.is_enabled(NAME)
    response = signed_in.post(
        f"{MODULE}enabled/", {"on": "off"}, headers=region("switch-fake-module")
    )
    assert status_words(response) == "Saved: Fake module is off."
    assert not storage.is_enabled(NAME)
    actions = list(AuditRecord.objects.values_list("action", flat=True))
    assert "module.enable" in actions and "module.disable" in actions


def test_a_list_holding_another_kind_of_item_is_a_misfit():
    """One item per line gives back only text in a text list: an item of
    another kind (None, a number, an object) would come back changed, so
    the list is a misfit (KIND), shown read-only and kept."""
    from parishkit.sync.modules import forms, registry

    keywords = registry.tree(NAME).child("keywords")
    assert forms.misfit(keywords, ["a", "b"]) == ""
    for odd in (["a", None, 5], ["a", 5], ["a", {"b": 1}], [["a"]], [True]):
        assert forms.misfit(keywords, odd) == forms.KIND, odd
    assert forms.misfit(keywords, ["a ", "b"]) == forms.LINES


def test_a_save_keeps_a_list_holding_another_kind_of_item(signed_in):
    """Such a list is read-only on the page and a save leaves it exactly
    as stored: None and 5 never become the text "None" and "5"."""
    from parishkit.sync.modules import forms

    newest = storage.newest(NAME)
    plant_revision(
        module=NAME,
        number=newest.number + 1,
        actor=B,
        config_version=newest.config_version,
        document={**newest.document, "keywords": ["a", None, 5]},
        kind="save",
        touched={"module": True, "records": []},
        collections=["rules"],
    )
    body = signed_in.get(MODULE).content.decode().replace("&#x27;", "'")
    assert forms.KIND in body
    assert 'name="cfg:keywords"' not in body
    response = signed_in.post(
        MODULE,
        settings_form(retries="4", keywords="a\nNone\n5\nc"),
        headers=region("cf-region"),
    )
    assert response.status_code == 200, status_words(response)
    saved = storage.newest(NAME).document
    assert saved["retries"] == 4 and saved["keywords"] == ["a", None, 5]


def test_add_and_duplicate_wait_for_the_upgrade(signed_in):
    """Config one version behind: Add and Duplicate are unavailable where
    they are offered, with the reason storage refuses them with
    (storage.can_change, UI-R-013), not only on the page they lead to."""
    rule = add_rule()
    revision = storage.newest(NAME)
    revision.config_version = 2
    rewrite_revision(revision)
    assert storage.can_change(NAME, revision).message == storage.NOT_UPGRADED
    body = signed_in.get(MODULE).content.decode().replace("&#x27;", "'")
    assert re.search(r'<button[^>]*id="ct-add-rules"[^>]*aria-disabled="true"', body)
    assert (
        'id="ct-reason-rules" data-ct-reason data-reason-owner data-line-parts>'
        f"{parts('ct-reason-rules', reason=storage.NOT_UPGRADED)}</span>" in body
    )
    assert 'href="/modules/fake-module/rules/new/"' not in body
    page = signed_in.get(rule_url(rule)).content.decode().replace("&#x27;", "'")
    assert re.search(r'<button[^>]*id="cf-duplicate"[^>]*aria-disabled="true"', page)
    assert "rules/new/?from=" not in page
    # The reason is the line's reason part, not its live outcome part.
    assert (
        f'id="cf-status-reason" data-line-part="reason">{storage.NOT_UPGRADED}</span>'
        in page
    )
    with pytest.raises(storage.Refused) as refused:
        storage.add_record(NAME, "rules", {"group": "readers"}, actor=B)
    assert refused.value.code == "not_upgraded"


def test_the_switch_posted_without_the_helper_redirects_back(signed_in):
    """A browser posting the switch itself goes back where it was."""
    response = signed_in.post(
        f"{MODULE}enabled/", {"on": "on"}, HTTP_REFERER="http://testserver/modules/"
    )
    assert response.status_code == 303
    assert response["Location"] == "http://testserver/modules/"


def test_turning_on_with_a_failing_upgrade_is_refused_with_its_reason(
    signed_in, monkeypatch
):
    """A recorded upgrade failure is shown under the switch; turning on
    retries it and, while it still fails, is refused with the reason."""
    ModuleState.objects.create(module=NAME, upgrade_error="step 2 failed")
    body = signed_in.get("/modules/").content.decode()
    assert "Its configuration upgrade failed (step 2 failed)" in body
    monkeypatch.setattr(upgrades, "attempt", lambda manifest: "step 2 still fails")
    response = signed_in.post(
        f"{MODULE}enabled/", {"on": "on"}, headers=region("switch-fake-module")
    )
    assert response.status_code == 409
    assert response.json() == {
        "error": "upgrade_failed",
        "message": "This module can't be turned on: its configuration upgrade "
        "still fails (step 2 still fails).",
    }
    assert not storage.is_enabled(NAME)


def switch_region(body):
    """The region the module switch's form asks to have updated."""
    tag = re.search(r'<form[^>]*id="switch-form-fake-module"[^>]*>', body).group(0)
    return re.search(r'data-inplace-region="([^"]+)"', tag).group(1)


def test_a_switch_whose_retry_upgrades_asks_for_a_reload(signed_in):
    """The page loaded healthy; then the config is found not upgraded and
    the failure recorded (a restart, another session). Turning on retries
    and saves the upgrade, and the answer is still only the switch: it
    says the settings were upgraded and offers a Reload link to the page
    as it is (an empty href), with the same words its page shows on the
    actions it makes unavailable (config-form.js). A save from the page
    shown before, of a part the upgrade changed, is refused as out of
    date (the revision tokens, UI-R-004)."""
    old_base = storage.module_base(NAME)
    body = signed_in.get(MODULE).content.decode()
    assert switch_region(body) == "switch-fake-module"
    # Stored as version 1 (the display name was "name"), so the upgrade
    # changes the module-level settings.
    revision = storage.newest(NAME)
    revision.config_version = 1
    revision.document["name"] = revision.document.pop("display_name")
    rewrite_revision(revision)
    ModuleState.objects.create(module=NAME, upgrade_error="step 2 failed")
    response = signed_in.post(
        f"{MODULE}enabled/", {"on": "on"}, headers=region("switch-fake-module")
    )
    assert response.status_code == 200
    assert response["X-ParishKit-Region"] == "switch-fake-module"
    assert status_words(response) == (
        "Turned on. Its settings were upgraded to the new version; reload the "
        "page to see and edit them."
    )
    answer = response.content.decode()
    assert f'data-cf-reload="{views.UPGRADED_RELOAD}"' in answer
    assert '<a href="">Reload</a>' in answer
    assert storage.newest(NAME).number == 2 and storage.is_enabled(NAME)
    stale = signed_in.post(
        MODULE,
        settings_form(base=str(old_base), retries="4"),
        headers=region("cf-region"),
    )
    assert stale.status_code == 409
    assert status_words(stale) == "Not saved: this page is out of date."
    # Without a retry, the usual words and no Reload.
    for choice in ("off", "on"):
        again = signed_in.post(
            f"{MODULE}enabled/", {"on": choice}, headers=region("switch-fake-module")
        )
        assert status_words(again) == f"Saved: Fake module is {choice}."
        assert "data-cf-reload" not in again.content.decode()


def test_the_switch_is_refused_during_an_update(signed_in, maintenance_flag):
    """While an update installs, the switch's change is refused (503)."""
    maintenance_flag.write_text("Updating to 1.4.0\n")
    body = signed_in.get("/modules/").content.decode()
    assert "data-maintenance=" in body
    response = signed_in.post(
        f"{MODULE}enabled/", {"on": "on"}, headers=region("switch-fake-module")
    )
    assert response.status_code == 503
    assert response.json()["error"] == "maintenance"
    assert not storage.is_enabled(NAME)


def test_a_change_storage_refuses_for_maintenance_is_a_503(signed_in, monkeypatch):
    """The barrier rising between the middleware's check and the write is
    refused the same way."""

    def paused(*args, **kwargs):
        raise storage.Refused("maintenance", "Changes are paused.")

    monkeypatch.setattr(storage, "set_module_enabled", paused)
    response = signed_in.post(
        f"{MODULE}enabled/", {"on": "on"}, headers=region("switch-fake-module")
    )
    assert response.status_code == 503
    assert response.json()["error"] == "maintenance"


def test_unknown_modules_are_not_found(signed_in):
    """Every module address 404s for a module that isn't installed."""
    assert signed_in.get("/modules/nope/").status_code == 404
    assert signed_in.post("/modules/nope/enabled/", {"on": "on"}).status_code == 404
    assert signed_in.post("/modules/nope/revert/", {}).status_code == 404
    assert signed_in.get(f"{MODULE}nope/new/").status_code == 404
    assert signed_in.get(rule_url("missing")).status_code == 404
    assert signed_in.get("/modules/enabled/").status_code == 404


def test_the_pages_need_a_signed_in_administrator(client):
    """No module page is public."""
    for url in ("/modules/", MODULE, f"{MODULE}rules/new/"):
        response = client.get(url)
        assert response.status_code == 302
        assert response["Location"].startswith("/sign-in/")


# ---- The module's form (2.2) ------------------------------------------------


def test_the_module_page_renders_every_editable_kind(signed_in):
    """Text, numbers, On/Off, a choice, a list of scalars and a nested
    group, each with its title, help and error line; Save is unavailable
    until something changes; Preview sends the same form."""
    storage.save(
        NAME,
        {"keywords": ["alpha", "beta"], "report_to": "office@example.org"},
        actor=B,
        base=storage.module_base(NAME),
    )
    body = signed_in.get(MODULE).content.decode()
    assert (
        '<input class="input" id="f-display_name" name="cfg:display_name" '
        'type="text" value="Example Parish"' in body
    )
    assert 'id="f-display_name-help">Shown in reports.' in body
    assert 'name="cfg:retries" type="text" value="3" inputmode="numeric"' in body
    assert 'name="cfg:threshold" type="text" value="0.5" inputmode="decimal"' in body
    assert 'id="f-notify-on" name="cfg:notify" value="on" checked' in body
    assert 'Report address <span class="cf-optional">(optional)</span>' in body
    assert 'value="office@example.org"' in body
    assert ">alpha\nbeta</textarea>" in body
    assert '<fieldset class="cf-group" id="f-options"' in body
    assert '<option value="remove" selected>Remove</option>' in body
    assert '<option value="warm">Warm</option>' in body
    assert 'name="cfg:options.tone"' in body
    assert f'name="base" value="{storage.module_base(NAME)}"' in body
    assert 'data-reason-prerequisite="No changes to save."' in body
    assert 'name="preview" value="1" id="cf-preview"' in body
    assert 'name="cfg:rules' not in body  # records are edited on their own pages
    assert inline_parts(body) == []


def test_saving_the_module_settings_in_place(signed_in):
    """A save answers with cf-region and the new revision; lists and groups
    are read back; the revision token moves on."""
    response = signed_in.post(
        MODULE,
        settings_form(
            display_name="  New Name ",
            keywords="one\n\n two \n",
            report_to="office@example.org",
            **{"options.tone": "warm"},
        ),
        headers=region("cf-region"),
    )
    assert response.status_code == 200
    assert response["X-ParishKit-Region"] == "cf-region"
    assert status_words(response) == "Saved as revision 2; the next run uses it."
    document = storage.newest(NAME).document
    assert document["display_name"] == "New Name"
    assert document["keywords"] == ["one", "two"]
    assert document["report_to"] == "office@example.org"
    assert document["options"] == {"when_leaving": "remove", "tone": "warm"}
    body = response.content.decode()
    assert 'name="base" value="2"' in body
    assert storage.newest(NAME).actor == ADMIN


def test_a_save_that_changes_nothing_says_so(signed_in):
    """Nothing is saved, and the line says so."""
    response = signed_in.post(MODULE, settings_form(), headers=region("cf-region"))
    assert response.status_code == 200
    assert status_words(response).startswith("Nothing changed")
    assert storage.newest(NAME).number == 1


def test_a_refused_save_marks_each_field_and_keeps_what_was_typed(signed_in):
    """400: each field's message at the field (aria-invalid, its error
    line), a summary linking to each, the typed values kept, and the
    token it was checked against (UI-R-015, UI-R-004)."""
    base = storage.module_base(NAME)
    response = signed_in.post(
        MODULE,
        settings_form(retries="lots", threshold="11x", notify="maybe"),
        headers=region("cf-region"),
    )
    assert response.status_code == 400
    assert (
        status_words(response) == "Not saved: fix the problems shown, then save again."
    )
    body = response.content.decode()
    assert "Fix 3 problems to save" in body
    assert (
        'href="#f-retries" data-error-for="f-retries">Retries: Enter a whole number.'
        in body
    )
    assert 'href="#f-notify-on"' in body and "Send reports: Choose On or Off." in body
    assert 'value="lots"' in body and 'aria-invalid="true"' in body
    assert 'id="f-retries-error"><svg' in body
    assert f'name="base" value="{base}"' in body
    assert "data-refused" in body
    assert storage.newest(NAME).number == 1


@pytest.mark.parametrize("typed", ["inf", "-Infinity", "nan", "1e400"])
def test_a_number_that_is_not_finite_is_refused_at_its_field(signed_in, typed):
    """NaN, the infinities and a number too large for a float (which
    becomes one) have no JSON form: a 400 marks the field in Sync's words
    and nothing is saved (UI-R-015), never a failed write."""
    response = signed_in.post(
        MODULE, settings_form(ratio=typed), headers=region("cf-region")
    )
    assert response.status_code == 400
    body = response.content.decode()
    assert 'data-error-for="f-ratio">Match ratio: Enter a finite number.' in body
    assert storage.newest(NAME).number == 1


def test_a_list_items_problem_names_the_item(signed_in):
    """A message about one item of a list goes on the list's line."""
    from parishkit.sync.modules import forms, registry

    tree = registry.tree(NAME)
    found = forms.flat(forms.fields(tree, {}))
    marks = forms.place(
        {"keywords.1": "Enter a word.", "rules.0.group": "Bad.", "": "Whole."},
        found,
        "",
        tree,
    )
    assert marks.fields == {"keywords": "Item 2: Enter a word."}
    assert marks.general == [
        {"text": "Rules › Rule 1 › Group address: Bad."},
        {"text": "Whole."},
    ]


def test_a_save_after_someone_elses_is_out_of_date(signed_in):
    """409: nothing saved; who saved last and when; the edits kept; Save
    unavailable until the page is reloaded."""
    old = settings_form(display_name="Mine")
    storage.save(NAME, {"retries": 4}, actor=B, base=storage.module_base(NAME))
    response = signed_in.post(MODULE, old, headers=region("cf-region"))
    assert response.status_code == 409
    assert status_words(response) == "Not saved: this page is out of date."
    body = response.content.decode()
    assert "This page is out of date" in body
    assert f"{B} saved a change at <time datetime=" in body
    assert 'value="Mine"' in body
    assert 'data-reason-prerequisite="Reload the page to save again."' in body
    assert storage.newest(NAME).document["display_name"] == "Example Parish"


def test_a_save_during_an_update_is_refused(signed_in, maintenance_flag):
    """503 during an update, JSON for the helper (UI-R-013)."""
    maintenance_flag.write_text("")
    response = signed_in.post(MODULE, settings_form(), headers=region("cf-region"))
    assert response.status_code == 503
    assert response.json()["error"] == "maintenance"


def test_forms_posted_without_the_helper(signed_in):
    """A browser posting itself: a redirect when saved, the whole page with
    marks when refused (UI-R-003)."""
    response = signed_in.post(MODULE, settings_form(retries="5"))
    assert response.status_code == 303
    assert response["Location"] == MODULE
    response = signed_in.post(MODULE, settings_form(retries="x"))
    assert response.status_code == 400
    assert "<title>Fake module · ParishKit Sync</title>" in response.content.decode()


def test_a_storage_refusal_for_a_plain_browser_is_a_page(signed_in):
    """A refusal sent as JSON to the helper is a page for a browser."""
    response = signed_in.post(f"{MODULE}revert/", {"number": "9", "base": "1"})
    assert response.status_code == 404
    assert "Revision 9 doesn&#x27;t exist." in response.content.decode()


def test_config_that_fails_todays_checks_can_still_be_fixed(signed_in):
    """The stored config fails the current checks: the page says why, shows
    it as stored, and a save that fixes it is accepted."""
    revision = storage.newest(NAME)
    plant_revision(
        module=NAME,
        number=2,
        actor=B,
        config_version=revision.config_version,
        document={**revision.document, "retries": 99},
        kind="save",
        touched={"module": True, "records": []},
        collections=["rules"],
    )
    body = signed_in.get(MODULE).content.decode()
    assert "These settings need attention" in body
    assert "(Retries)" in body and 'value="99"' in body
    response = signed_in.post(
        MODULE, settings_form(retries="5", base="2"), headers=region("cf-region")
    )
    assert response.status_code == 200
    assert storage.newest(NAME).document["retries"] == 5


def test_config_not_upgraded_cannot_be_saved(signed_in):
    """Config in an older version: Save is unavailable, with the reason."""
    revision = storage.newest(NAME)
    revision.config_version = 2
    rewrite_revision(revision)
    body = signed_in.get(MODULE).content.decode()
    assert "data-locked" in body
    assert (
        f'data-reason-prerequisite="{storage.NOT_UPGRADED}"'.replace("'", "&#x27;")
        in body
    )


ODD_RULES = [True, {"lectors": {"group": "x"}}, [{"group": "no-id"}]]


@pytest.mark.parametrize("rules", ODD_RULES)
def test_records_of_config_not_upgraded_are_not_listed(signed_in, rules):
    """Config not upgraded is in its old shape, where today's collection
    may be a flag, a dict or records without ids: the page (where the
    switch retries the upgrade) says the records can't be listed yet,
    never fails, and a record's page is simply not found."""
    revision = storage.newest(NAME)
    revision.config_version = 2
    revision.document = {**revision.document, "rules": rules}
    rewrite_revision(revision)
    response = signed_in.get(MODULE)
    assert response.status_code == 200
    assert (
        "Rules can&#x27;t be listed until this module&#x27;s settings are upgraded."
        in response.content.decode()
    )
    assert signed_in.get(rule_url("lectors")).status_code == 404


def test_items_that_are_not_records_are_left_out_of_the_table(signed_in):
    """Config failing today's checks may hold items without a usable id:
    the records that have one are listed, the rest left out, and a
    listed record's page is found past them."""
    good = add_rule("lectors@example.org")
    kept = storage.newest(NAME).document["rules"]
    stored_as(rules=["odd", {"group": "no-id"}, {"id": "", "group": "e"}, *kept])
    response = signed_in.get(MODULE)
    assert response.status_code == 200
    links = re.findall(
        r'<th class="ct-name" scope="row"><a href="([^"]+)"[^>]*>',
        response.content.decode(),
    )
    assert [link for link in links if "/rules/" in link] == [rule_url(good)]
    assert signed_in.get(rule_url(good)).status_code == 200


# ---- A record's form, Add and Duplicate (2.2) -------------------------------


def test_a_record_page_shows_its_fields(signed_in):
    """A rule's fields, one the form can't edit yet as a summary saying
    so, and the record's own revision token."""
    record_id = add_rule("lectors@example.org", link=LINK)
    body = signed_in.get(rule_url(record_id)).content.decode()
    assert "<h1>lectors@example.org</h1>" in body
    assert 'value="lectors@example.org"' in body
    assert "List address: lectors-list@example.org" in body
    assert "Not editable here yet" in body
    assert 'name="cfg:link' not in body
    assert f'name="base" value="{storage.record_base(NAME, record_id)}"' in body
    assert f'href="{MODULE}rules/new/?from={record_id}"' in body
    assert inline_parts(body) == []


def test_saving_a_record_keeps_its_read_only_fields(signed_in):
    """The record is saved; a field the form can't edit keeps its value,
    and so do sources the form sent says nothing of (a page drawn by a Sync
    that showed them read-only, left open over its update)."""
    record_id = add_rule("lectors@example.org", sources=SOURCES, link=LINK)
    response = signed_in.post(
        rule_url(record_id),
        rule_form(record_id, priority="7", enabled="on"),
        headers=region("cf-region"),
    )
    assert response.status_code == 200
    assert status_words(response).startswith("Saved as revision 3")
    rule = stored_rule(record_id)
    assert (rule["priority"], rule["enabled"]) == (7, True)
    assert (rule["sources"], rule["link"]) == (SOURCES, LINK)


def test_a_records_errors_are_placed_on_its_fields(signed_in):
    """Storage's paths ("rules.0.group") land on the record's own fields,
    with the module's own wording."""
    record_id = add_rule()
    response = signed_in.post(
        rule_url(record_id),
        rule_form(record_id, group="two words", priority="0"),
        headers=region("cf-region"),
    )
    assert response.status_code == 400
    body = response.content.decode()
    assert "Group address: A group address has no spaces." in body
    assert "Priority: Enter 1 or more." in body
    assert 'value="two words"' in body


def test_a_record_saved_by_someone_else_is_out_of_date(signed_in):
    """Another administrator's save of this record makes the page stale."""
    record_id = add_rule()
    old = rule_form(record_id, priority="8")
    storage.save_record(
        NAME,
        "rules",
        record_id,
        {"group": "lectors", "priority": 6},
        actor="c@example.org",
        base=storage.record_base(NAME, record_id),
    )
    response = signed_in.post(rule_url(record_id), old, headers=region("cf-region"))
    assert response.status_code == 409
    assert "c@example.org saved a change at" in response.content.decode()


def save_after_loading(monkeypatch, change):
    """Make the next page read race another administrator: ``change`` is
    saved after the page has read the config, before it builds the form."""
    from parishkit.sync.modules import views

    real = views.load

    def racing(name):
        """Load, then let the other save land."""
        loaded = real(name)
        monkeypatch.setattr(views, "load", real)
        change()
        return loaded

    monkeypatch.setattr(views, "load", racing)


def base_of(body):
    """The revision token the page's form carries."""
    return int(re.search(r'name="base" value="(\d+)"', body).group(1))


def test_a_module_page_token_matches_the_values_it_shows(signed_in, monkeypatch):
    """UI-R-004: a save landing between the page's reads can't pair the
    old values with the new token, so saving them is refused as out of
    date, not an overwrite of that save."""
    shown = storage.module_base(NAME)
    save_after_loading(
        monkeypatch,
        lambda: storage.save(NAME, {"retries": 9}, actor=B, base=shown),
    )
    body = signed_in.get(MODULE).content.decode()
    assert 'name="cfg:retries" type="text" value="3"' in body
    assert base_of(body) == shown
    response = signed_in.post(
        MODULE,
        settings_form(display_name="Mine", base=str(base_of(body))),
        headers=region("cf-region"),
    )
    assert response.status_code == 409
    assert storage.newest(NAME).document["retries"] == 9


def test_a_record_page_token_matches_the_values_it_shows(signed_in, monkeypatch):
    """The same for a record's page."""
    record_id = add_rule(priority=4)
    shown = storage.record_base(NAME, record_id)
    save_after_loading(
        monkeypatch,
        lambda: storage.save_record(
            NAME,
            "rules",
            record_id,
            {"group": "lectors", "priority": 6},
            actor=B,
            base=shown,
        ),
    )
    body = signed_in.get(rule_url(record_id)).content.decode()
    assert 'name="cfg:priority" type="text" value="4"' in body
    assert base_of(body) == shown
    assert f'name="base" value="{shown}"' in body.split('id="revert-dialog"')[1]


def test_saving_a_deleted_record_says_it_is_gone(signed_in):
    """404 JSON for the helper; the page itself is not found."""
    record_id = add_rule()
    data = rule_form(record_id)
    storage.delete_records(
        NAME, "rules", {record_id: storage.record_base(NAME, record_id)}, actor=B
    )
    response = signed_in.post(rule_url(record_id), data, headers=region("cf-region"))
    assert response.status_code == 404
    assert response.json()["error"] == "not_found"
    assert signed_in.get(rule_url(record_id)).status_code == 404
    response = signed_in.post(rule_url(record_id), data)
    assert response.status_code == 404


def test_a_record_saved_without_the_helper_redirects_to_it(signed_in):
    """A browser posting itself is sent back to the record."""
    record_id = add_rule()
    response = signed_in.post(rule_url(record_id), rule_form(record_id, priority="2"))
    assert (response.status_code, response["Location"]) == (303, rule_url(record_id))


def test_add_shows_the_defaults_and_adds_under_a_new_id(signed_in):
    """Add: the defaults, no History yet; saving answers with the new
    record's page and its address (data-url) for the bar."""
    body = signed_in.get(f"{MODULE}rules/new/").content.decode()
    assert "<h1>New rule</h1>" in body
    assert 'name="cfg:priority" type="text" value="5"' in body
    # A factory's model and an Enum default, neither the first choice, are
    # shown (and so saved) as declared, not as the first option.
    assert '<option value="keep" selected>' in body
    assert '<option value="warm" selected>' in body
    assert 'role="tablist"' not in body
    assert "data-new" in body and ">Add rule</button>" in body
    response = signed_in.post(
        f"{MODULE}rules/new/",
        cfg(
            {"group": "new@example.org", "enabled": "off", "priority": "5", **HANDLING}
        ),
        headers=region("cf-region"),
    )
    assert response.status_code == 200
    assert status_words(response) == "Added as revision 2; the next run uses it."
    (rule,) = storage.newest(NAME).document["rules"]
    assert rule["group"] == "new@example.org" and rule["sources"] == []
    assert rule["handling"] == {"when_leaving": "keep", "tone": "warm"}
    assert f'data-url="{rule_url(rule["id"])}"' in response.content.decode()


def test_a_refused_add_marks_its_fields(signed_in):
    """400: the new record's errors are placed on its fields."""
    response = signed_in.post(
        f"{MODULE}rules/new/",
        cfg({"group": "", "enabled": "off", "priority": "5", **HANDLING}),
        headers=region("cf-region"),
    )
    assert response.status_code == 400
    assert "Group address: This field is required." in response.content.decode()
    assert (
        "rules" not in storage.newest(NAME).document
        or not storage.newest(NAME).document["rules"]
    )


def test_add_without_the_helper_redirects_to_the_new_record(signed_in):
    """A browser posting Add itself goes to the new record's page."""
    response = signed_in.post(
        f"{MODULE}rules/new/",
        cfg({"group": "x@example.org", "enabled": "on", "priority": "1", **HANDLING}),
    )
    assert response.status_code == 303
    (rule,) = storage.newest(NAME).document["rules"]
    assert response["Location"] == rule_url(rule["id"])


def test_duplicate_copies_all_but_the_unique_fields(signed_in):
    """Duplicate: the source's fields, with the group address and linked
    list (unique) left empty; sources the form sent says nothing of are
    copied on save, and nothing marked unique is, editable or not."""
    source = add_rule("lectors@example.org", priority=8, sources=SOURCES, link=LINK)
    body = signed_in.get(f"{MODULE}rules/new/?from={source}").content.decode()
    assert 'name="cfg:group" type="text" value=""' in body
    assert 'name="cfg:priority" type="text" value="8"' in body
    assert "Source 2</p>" in body and 'value="Readers"' in body
    assert "lectors-list@example.org" not in body
    assert f'name="from" value="{source}"' in body
    response = signed_in.post(
        f"{MODULE}rules/new/",
        cfg(
            {
                "from": source,
                "from_base": str(source_base_of(body)),
                "group": "copy@example.org",
                "enabled": "off",
                "priority": "8",
                **HANDLING,
            }
        ),
        headers=region("cf-region"),
    )
    assert response.status_code == 200
    original, copy = storage.newest(NAME).document["rules"]
    assert copy["id"] != source
    assert (copy["group"], copy["sources"]) == ("copy@example.org", SOURCES)
    assert (original["link"], copy["link"]) == (LINK, None)


def source_base_of(body):
    """The revision token of the copy a Duplicate page shows."""
    return int(re.search(r'name="from_base" value="(\d+)"', body).group(1))


def duplicate_form(source, body):
    """Duplicate's form as its page posts it, with a new group address."""
    return cfg(
        {
            "from": source,
            "from_base": str(source_base_of(body)),
            "group": "copy@example.org",
            "enabled": "on",
            "priority": "8",
            **HANDLING,
        }
    )


def test_duplicate_is_refused_when_its_source_changed_since(signed_in):
    """UI-R-004: another administrator changing the source (here the
    sources this form can't edit yet) after the Duplicate page opened
    refuses Add as out of date, rather than copying what the page never
    showed; nothing is added. Opened again, the page copies the source
    as it is then."""
    source = add_rule("lectors@example.org", priority=8, sources=SOURCES)
    body = signed_in.get(f"{MODULE}rules/new/?from={source}").content.decode()
    changed = {**storage.newest(NAME).document["rules"][0], "sources": SOURCES[:1]}
    storage.save_record(
        NAME,
        "rules",
        source,
        changed,
        actor=B,
        base=storage.record_base(NAME, source),
    )
    response = signed_in.post(
        f"{MODULE}rules/new/", duplicate_form(source, body), headers=region("cf-region")
    )
    assert response.status_code == 409
    assert response.json()["error"] == "out_of_date"
    assert len(storage.newest(NAME).document["rules"]) == 1
    # Opened again, it shows (and copies) the source as it is now.
    body = signed_in.get(f"{MODULE}rules/new/?from={source}").content.decode()
    response = signed_in.post(
        f"{MODULE}rules/new/", duplicate_form(source, body), headers=region("cf-region")
    )
    assert response.status_code == 200
    copy = storage.newest(NAME).document["rules"][1]
    assert (copy["sources"], copy["priority"]) == (SOURCES[:1], 8)


def test_duplicate_is_refused_when_its_source_was_deleted_since(signed_in):
    """A source deleted after the page opened is refused as gone."""
    source = add_rule("lectors@example.org", sources=SOURCES)
    body = signed_in.get(f"{MODULE}rules/new/?from={source}").content.decode()
    storage.delete_records(
        NAME, "rules", {source: storage.record_base(NAME, source)}, actor=B
    )
    response = signed_in.post(
        f"{MODULE}rules/new/", duplicate_form(source, body), headers=region("cf-region")
    )
    assert response.status_code == 404
    assert storage.newest(NAME).document["rules"] == []


def test_duplicating_a_record_that_is_gone(signed_in):
    """Its page is not found; a POST naming it is refused as gone."""
    assert signed_in.get(f"{MODULE}rules/new/?from=gone").status_code == 404
    response = signed_in.post(
        f"{MODULE}rules/new/",
        cfg({"from": "gone", "group": "x"}),
        headers=region("cf-region"),
    )
    assert response.status_code == 404


# ---- History (2.3) ------------------------------------------------------------


def make_revisions(count):
    """Save ``count`` more revisions of the module-level fields."""
    for index in range(count):
        storage.save(
            NAME, {"retries": index % 10}, actor=B, base=storage.module_base(NAME)
        )


def test_history_lists_revisions_newest_first_in_pages(signed_in):
    """25 rows by default; the newest is current and can't be restored;
    revision 1 has nothing to compare with; the pager says where it is."""
    make_revisions(29)
    body = signed_in.get(f"{MODULE}?tab=history").content.decode()
    assert 'id="tab-history" aria-selected="true"' in body
    assert re.search(r'id="panel-settings" aria-labelledby="tab-settings" hidden', body)
    numbers = re.findall(r'<td class="num">(\d+)</td>\s*<td class="nowrap">', body)
    assert numbers == [str(n) for n in range(30, 5, -1)]
    assert "Revision 30 is the current one, so it can't be restored." in body
    assert (
        'id="revert-30" aria-label="Revert to revision 30" '
        'title="Revert to revision 30" aria-disabled="true"' in body
    )
    assert 'data-revert="29"' in body
    assert "Showing 1–25 of 30." in body
    assert 'name="page" value="2" id="rev-next"' in body
    page_2 = signed_in.get(f"{MODULE}?tab=history&page=2").content.decode()
    assert re.findall(r'<td class="num">(\d+)</td>\s*<td class="nowrap">', page_2) == [
        "5",
        "4",
        "3",
        "2",
        "1",
    ]
    assert 'id="compare-1" aria-label="Compare revision 1"' in page_2
    assert 'id="rev-next" aria-disabled="true"' in page_2
    every = signed_in.get(f"{MODULE}?tab=history&rows=all").content.decode()
    assert "Showing 1–30 of 30: all revisions are on this page." in every
    assert '<option value="all" selected>All</option>' in every


def test_history_paging_answers_with_its_region(signed_in):
    """The helper's read gets the History region, its address and words."""
    make_revisions(3)
    response = signed_in.get(
        f"{MODULE}?tab=history&rows=50&page=1", headers=region("history-region")
    )
    assert response["X-ParishKit-Region"] == "history-region"
    assert status_words(response) == "Showing revisions 1–4 of 4."
    assert f'data-url="{MODULE}?tab=history&amp;rows=50"' in response.content.decode()


def test_compare_shows_only_the_changed_fields(signed_in):
    """Compare: the fields that changed in that revision, old and new."""
    storage.save(
        NAME, {"retries": 7, "notify": False}, actor=B, base=storage.module_base(NAME)
    )
    response = signed_in.get(
        f"{MODULE}?tab=history&compare=2", headers=region("history-region")
    )
    body = response.content.decode()
    assert status_words(response) == "Showing the changes in revision 2."
    assert "Changes from revision 1 to revision 2" in body
    assert re.findall(r"<h4>(.*?)</h4>", body) == ["Retries", "Send reports"]
    assert '<span class="cf-diff-value">3</span>' in body
    assert '<span class="cf-diff-value">7</span>' in body
    assert "2 fields changed. Fields that did not change are not shown." in body
    assert "Display name" not in re.sub(r"<h4>.*?</h4>", "", body)


def test_a_records_history_has_only_its_revisions(signed_in):
    """A rule's History lists the revisions that changed it, says the
    numbers are shared by the module, and compares only that rule."""
    first = add_rule("one")
    second = add_rule("two")
    storage.save_record(
        NAME,
        "rules",
        first,
        {"group": "one", "priority": 9},
        actor=B,
        base=storage.record_base(NAME, first),
    )
    body = signed_in.get(rule_url(first, "?tab=history")).content.decode()
    assert re.findall(r'<td class="num">(\d+)</td>\s*<td class="nowrap">', body) == [
        "4",
        "2",
    ]
    assert "Revision numbers are shared by the whole module" in body
    assert f'action="{rule_url(first)}revert/"' in body
    body = signed_in.get(rule_url(second, "?tab=history&compare=3")).content.decode()
    assert re.findall(r"<h4>(.*?)</h4>", body) == ["Rule"]
    assert '<span class="cf-diff-value">two</span>' in body


def test_a_revert_restores_the_module_as_a_new_revision(signed_in):
    """Revert answers with the page on History and says what it did."""
    storage.save(NAME, {"retries": 7}, actor=B, base=storage.module_base(NAME))
    response = signed_in.post(
        f"{MODULE}revert/", {"number": "1", "base": "2"}, headers=region("cf-region")
    )
    assert response.status_code == 200
    assert status_words(response) == (
        "Reverted to revision 1. Saved as revision 3; the next run uses it."
    )
    assert storage.newest(NAME).document["retries"] == 3
    assert 'id="tab-history" aria-selected="true"' in response.content.decode()
    assert storage.newest(NAME).kind == "revert"


def test_a_revert_to_matching_settings_changes_nothing(signed_in):
    """Restoring what is already there saves nothing and says so."""
    make_revisions(1)  # retries 0
    storage.save(NAME, {"retries": 3}, actor=B, base=storage.module_base(NAME))
    response = signed_in.post(
        f"{MODULE}revert/", {"number": "1", "base": "3"}, headers=region("cf-region")
    )
    assert (
        status_words(response)
        == "Nothing changed: revision 1 matches the current settings."
    )


def test_a_revert_from_an_older_page_is_out_of_date(signed_in):
    """409 JSON naming who saved and how long ago (time-zone free)."""
    storage.save(NAME, {"retries": 7}, actor=B, base=storage.module_base(NAME))
    response = signed_in.post(
        f"{MODULE}revert/", {"number": "1", "base": "1"}, headers=region("cf-region")
    )
    assert response.status_code == 409
    assert response.json() == {
        "error": "out_of_date",
        "message": f"Not saved: this page is out of date. {B} saved a change "
        "just now. Reload the page, then try again.",
    }


def test_revert_refusals(signed_in, maintenance_flag):
    """No revision chosen (400), one that doesn't exist (404), one that
    fails today's checks (409, with the reason), and during an update (503)."""
    response = signed_in.post(f"{MODULE}revert/", {"base": "1"}, headers=SCRIPT)
    assert (response.status_code, response.json()["error"]) == (400, "invalid")
    response = signed_in.post(
        f"{MODULE}revert/", {"number": "8", "base": "1"}, headers=SCRIPT
    )
    assert (response.status_code, response.json()["error"]) == (404, "not_found")
    revision = storage.newest(NAME)
    plant_revision(
        module=NAME,
        number=2,
        actor=B,
        config_version=revision.config_version,
        document={**revision.document, "retries": 99},
        kind="save",
        touched={"module": True, "records": []},
        collections=["rules"],
    )
    storage.save(NAME, {"retries": 4}, actor=B, base=2)
    response = signed_in.post(
        f"{MODULE}revert/", {"number": "2", "base": "3"}, headers=SCRIPT
    )
    assert response.status_code == 409
    assert response.json()["error"] == "unrevertable"
    assert "Retries: Enter 10 or less." in response.json()["message"]
    maintenance_flag.write_text("")
    response = signed_in.post(
        f"{MODULE}revert/", {"number": "1", "base": "3"}, headers=SCRIPT
    )
    assert response.status_code == 503


# Digits Python's isdigit() accepts but int() refuses, and a number longer
# than int() reads (and than SQLite stores).
NONSENSE = ("²", "9" * 5000, "1" * 20)


@pytest.mark.parametrize("text", NONSENSE)
def test_nonsense_numbers_are_ignored_not_a_500(signed_in, text):
    """A page, Compare or posted base or revision that is not a plain
    number is ignored (History's first page; a save or revert without a
    base is out of date, one without a revision is refused as invalid)."""
    record_id = add_rule()
    for url in (MODULE, rule_url(record_id)):
        for key in ("page", "compare"):
            response = signed_in.get(url, {"tab": "history", key: text})
            assert response.status_code == 200
    response = signed_in.post(
        MODULE, settings_form(base=text), headers=region("cf-region")
    )
    assert response.status_code == 409
    response = signed_in.post(
        f"{MODULE}revert/", {"number": text, "base": "1"}, headers=SCRIPT
    )
    assert (response.status_code, response.json()["error"]) == (400, "invalid")
    response = signed_in.post(
        f"{MODULE}revert/", {"number": "1", "base": text}, headers=SCRIPT
    )
    assert response.status_code == 400


def test_a_record_revert_restores_only_that_record(signed_in):
    """Reverting from a rule's page changes only that rule."""
    first = add_rule("one")
    other = add_rule("two")
    storage.save_record(
        NAME,
        "rules",
        first,
        {"group": "one", "priority": 9},
        actor=B,
        base=storage.record_base(NAME, first),
    )
    storage.save_record(
        NAME,
        "rules",
        other,
        {"group": "two", "priority": 2},
        actor=B,
        base=storage.record_base(NAME, other),
    )
    response = signed_in.post(
        rule_url(first, "revert/"),
        {"number": "2", "base": str(storage.record_base(NAME, first))},
        headers=region("cf-region"),
    )
    assert response.status_code == 200
    assert stored_rule(first)["priority"] == 5
    assert stored_rule(other)["priority"] == 2


def test_a_revert_without_the_helper_redirects_to_history(signed_in):
    """A browser posting Revert itself lands on the History tab."""
    storage.save(NAME, {"retries": 7}, actor=B, base=storage.module_base(NAME))
    response = signed_in.post(f"{MODULE}revert/", {"number": "1", "base": "2"})
    assert (response.status_code, response["Location"]) == (
        303,
        f"{MODULE}?tab=history",
    )


def test_get_is_not_allowed_on_actions(signed_in):
    """The switch and the reverts take POSTs only."""
    assert signed_in.get(f"{MODULE}enabled/").status_code == 405
    assert signed_in.get(f"{MODULE}revert/").status_code == 405


# ---- Reading a form back (modules/forms.py) -----------------------------------


def test_parse_reads_each_kind_and_keeps_what_it_cannot_edit():
    """Text is trimmed, an optional field left empty is None, On/Off and
    choices become their values, a list is its non-empty lines, groups
    nest; a read-only field keeps its stored value; collections are left
    out."""
    from parishkit.sync.modules import forms, registry, schema

    tree = registry.tree(NAME)
    part = forms.parse(
        tree,
        cfg(
            {
                "display_name": " Name ",
                "retries": "4",
                "report_to": "",
                "notify": "off",
                "keywords": "a\n\n b ",
                "options.when_leaving": "keep",
                "options.tone": "nonsense",
                "rules": "ignored",
            }
        ),
        {"rules": [{"id": "x"}]},
    )
    assert part["display_name"] == "Name" and part["retries"] == 4
    assert part["report_to"] is None and part["notify"] is False
    assert part["keywords"] == ["a", "b"]
    assert part["options"] == {"when_leaving": "keep", "tone": "nonsense"}
    assert "rules" not in part
    rule = schema.collections(tree)["rules"].item
    assert (
        forms.parse(rule, cfg({"group": "g"}), {"sources": SOURCES})["sources"]
        == SOURCES
    )
    assert "sources" not in forms.parse(rule, cfg({"group": "g"}), {})


def test_field_ids_never_collide():
    """UI-A-003: a name with an underscore and a nested name that read
    alike (smtp_host, smtp.host), and a nested name that reads like a
    suffix (smtp.host_error against smtp_host's error line), each get
    their own id."""
    from pydantic import Field

    from parishkit.sync.modules import forms, schema
    from parishkit.sync.modules.schema import ConfigModel

    class Smtp(ConfigModel):
        """A nested group whose names echo the outer ones."""

        host: str = ""
        host_error: str = ""
        on: bool = False

    class Config(ConfigModel):
        """Both forms side by side."""

        smtp_host: str = ""
        smtp_on: bool = False
        smtp: Smtp = Field(default_factory=Smtp)

    found = forms.flat(forms.fields(schema.read(Config), {}))
    ids = [field.id for field in found.values()]
    ids += [f"{field.id}-error" for field in found.values()]
    ids += [f"{field.id}-on" for field in found.values() if field.node.kind == "bool"]
    assert len(ids) == len(set(ids)), ids
    assert (found["smtp_host"].id, found["smtp.host"].id) == (
        "f-smtp_host",
        "f-smtp--host",
    )


def test_a_list_comes_back_from_its_lines_unchanged():
    """A list one item per line can show is edited as lines, and an
    unchanged form gives it back exactly."""
    from parishkit.sync.modules import forms, registry

    tree = registry.tree(NAME)
    stored = {"keywords": ["lectors", "two words", "7"]}
    (field,) = [f for f in forms.fields(tree, stored) if f.path == "keywords"]
    assert not field.note and field.value == "lectors\ntwo words\n7"
    assert (
        forms.parse(tree, cfg({"keywords": field.value}), stored)["keywords"]
        == (stored["keywords"])
    )


def test_a_list_lines_cannot_show_is_kept_read_only(signed_in):
    """Items that are blank, have spaces at either end or span lines can't
    be shown one per line: the list is read-only, saying why, and saving
    other settings keeps it exactly."""
    awkward = ["first\nsecond", "", " padded "]
    storage.save(NAME, {"keywords": awkward}, actor=B, base=storage.module_base(NAME))
    body = signed_in.get(MODULE).content.decode()
    assert 'name="cfg:keywords"' not in body
    assert "which one item per line can&#x27;t show" in body
    assert "first\nsecond; (blank); padded" in body
    response = signed_in.post(
        MODULE, settings_form(display_name="Kept"), headers=region("cf-region")
    )
    assert response.status_code == 200
    document = storage.newest(NAME).document
    assert (document["display_name"], document["keywords"]) == ("Kept", awkward)


def test_untouched_text_keeps_its_spaces_and_an_edit_is_trimmed(signed_in):
    """Typed text is trimmed, but a stored value with spaces at either end
    survives a save of other settings exactly; changing it trims it."""
    storage.save(
        NAME, {"display_name": " padded "}, actor=B, base=storage.module_base(NAME)
    )
    response = signed_in.post(
        MODULE,
        settings_form(display_name=" padded ", retries="4"),
        headers=region("cf-region"),
    )
    assert response.status_code == 200
    document = storage.newest(NAME).document
    assert (document["display_name"], document["retries"]) == (" padded ", 4)
    response = signed_in.post(
        MODULE,
        settings_form(display_name="  edited  "),
        headers=region("cf-region"),
    )
    assert response.status_code == 200
    assert storage.newest(NAME).document["display_name"] == "edited"


def module_parse(post, stored):
    """The module-level part a form ``post`` gives, against ``stored``."""
    from parishkit.sync.modules import forms, registry

    return forms.parse(registry.tree(NAME), cfg(post), stored)


def test_a_field_left_as_shown_keeps_its_stored_value_exactly():
    """Untouched means the submitted text is what the page showed: then
    the stored value is kept as it is, whatever its type ("" in a field
    that may be empty stays "", a number stays a number, multi-line text
    sent back with CRLF stays LF). Anything else is an edit, read as typed
    and trimmed: removing the spaces of " padded " saves "padded"."""
    stored = {
        "display_name": " padded ",
        "report_to": "",
        "retries": 3,
        "notes": "first\nsecond",
        "keywords": ["7", "x"],
    }
    shown = {
        "display_name": " padded ",
        "report_to": "",
        "retries": "3",
        "notes": "first\r\nsecond",
        "keywords": "7\r\nx",
    }
    part = module_parse(shown, stored)
    assert {key: part[key] for key in stored} == stored
    edited = module_parse({**shown, "display_name": "padded"}, stored)
    assert edited["display_name"] == "padded"
    edited = module_parse({**shown, "notes": " first\r\nthird "}, stored)
    assert edited["notes"] == "first\nthird"  # an edit's CRLF stored as LF


def test_a_textarea_keeps_a_leading_line_break():
    """The HTML parser drops a line break right after <textarea>, so the
    page writes one first: a value starting with a line break shows (and
    so comes back) whole."""
    from django.template.loader import render_to_string

    from parishkit.sync.modules import forms, registry

    found = forms.fields(registry.tree(NAME), {"notes": "\nlead"})
    (notes,) = [field for field in found if field.path == "notes"]
    html = render_to_string(notes.template, {"field": notes})
    assert 'aria-describedby="f-notes-error">\n\nlead</textarea>' in html


@pytest.mark.parametrize("value, rows", [([], 2), (["choir"], 4)])
def test_an_empty_list_takes_less_room(value, rows):
    """A form with several empty ones would be long with nothing in it."""
    from django.template.loader import render_to_string

    from parishkit.sync.modules import forms, registry

    found = forms.fields(registry.tree(NAME), {"keywords": value})
    (keywords,) = [field for field in found if field.path == "keywords"]
    html = render_to_string(keywords.template, {"field": keywords})
    assert f' rows="{rows}" ' in html


def test_an_edit_is_written_in_its_kind_of_value():
    """Each edited value in the document's JSON type (a save accepted
    while the config still fails other checks stores it as written): a
    whole number an int, a decimal its text, On/Off a bool, a choice its
    value; text that isn't a number stays as typed, for the check to mark."""
    stored = {"retries": 3, "threshold": "0.5", "notify": True, "keywords": []}
    part = module_parse(
        {
            "retries": "4",
            "threshold": "0.75",
            "notify": "off",
            "keywords": "",
            "options.tone": "warm",
        },
        stored,
    )
    assert (part["retries"], part["threshold"], part["notify"]) == (4, "0.75", False)
    assert part["options"]["tone"] == "warm"
    assert module_parse({"retries": "four"}, stored)["retries"] == "four"


def stored_as(**changes):
    """A newest revision holding ``changes`` to the module-level fields as
    written, not through storage (as config from an older release, an
    upgrade step or a hand edit could leave it): it fails today's checks."""
    revision = storage.newest(NAME)
    plant_revision(
        module=NAME,
        number=revision.number + 1,
        actor=B,
        config_version=revision.config_version,
        document={**revision.document, **changes},
        kind="save",
        touched={"module": True, "records": []},
        collections=["rules"],
    )


def test_a_stale_save_shows_what_was_submitted(signed_in):
    """UI-R-004: the form is read against the revision the page showed, so
    another administrator's change since (here one that the page could
    only show read-only) doesn't swallow what this one submitted: the 409
    shows it."""
    old = settings_form(display_name="Mine")
    storage.save(
        NAME,
        {"display_name": "first\nsecond"},
        actor="c@example.org",
        base=storage.module_base(NAME),
    )
    response = signed_in.post(MODULE, old, headers=region("cf-region"))
    assert response.status_code == 409
    assert 'name="cfg:display_name" type="text" value="Mine"' in (
        response.content.decode()
    )


def test_an_on_off_holding_another_value_shows_it_and_can_clear_it(signed_in):
    """An On/Off holding something else is shown as an extra choice,
    checked and said to be invalid (not as Not set); left alone a save
    keeps it, and choosing Not set clears it."""
    stored_as(digest="weekly")
    body = signed_in.get(MODULE).content.decode()
    assert re.search(
        r'id="f-digest-other" name="cfg:digest" value="weekly" checked>'
        r"Weekly \(not a valid choice\)",
        body,
    )
    assert 'id="f-digest-unset" name="cfg:digest" value="" checked' not in body
    response = signed_in.post(
        MODULE,
        settings_form(retries="4", digest="weekly"),
        headers=region("cf-region"),
    )
    assert response.status_code == 200
    assert storage.newest(NAME).document["digest"] == "weekly"
    response = signed_in.post(
        MODULE, settings_form(retries="4", digest=""), headers=region("cf-region")
    )
    assert response.status_code == 200
    assert storage.newest(NAME).document["digest"] is None


def test_a_float_is_stored_as_a_number_and_a_decimal_as_text():
    """A float field and a Decimal one are the same kind of input, stored
    apart: an edited float as a JSON number (a strict float refuses text),
    a Decimal as its text."""
    from decimal import Decimal

    from pydantic import Field

    from parishkit.sync.modules import forms, schema
    from parishkit.sync.modules.schema import ConfigModel

    class Config(ConfigModel):
        """One of each."""

        ratio: float = Field(0.5, strict=True)
        amount: Decimal = Field(Decimal("1.5"))

    tree = schema.read(Config)
    assert [(c.kind, c.number_type) for c in tree.children] == [
        ("decimal", "float"),
        ("decimal", "decimal"),
    ]
    part = forms.parse(tree, cfg({"ratio": "0.75", "amount": "2.25"}), {})
    assert part == {"ratio": 0.75, "amount": "2.25"}
    Config.model_validate(part)  # the strict float takes it


def test_a_float_field_reads_only_finite_numbers():
    """The form reads a float field as a number only when it is finite:
    "inf", "nan" and an overflowing "1e400" stay as typed, so even a
    model's own check sees text, never a float it can't store."""
    for typed in ("inf", "nan", "1e400"):
        assert module_parse({"ratio": typed}, {})["ratio"] == typed
    assert module_parse({"ratio": "1e3"}, {})["ratio"] == 1000.0


def test_a_required_group_or_list_starts_empty_and_editable():
    """A required group or list (no default) that a new record doesn't
    hold yet is filled in on Add, starting empty: only a value actually
    stored can be the wrong kind (kept read-only)."""
    from parishkit.sync.modules import forms, schema
    from parishkit.sync.modules.schema import ConfigModel, Record

    class Options(ConfigModel):
        """A required group."""

        tone: str

    class Item(Record):
        """A record with no defaults for its group and list."""

        options: Options
        words: list[str]

    class Config(ConfigModel):
        """A collection of them."""

        items: list[Item] = []

    item = schema.collections(schema.read(Config))["items"].item
    shown = {field.node.name: field for field in forms.fields(item, {})}
    assert not shown["words"].note
    assert [c.note for c in shown["options"].children] == [""]
    post = cfg({"options.tone": "warm", "words": "a\nb"})
    assert forms.parse(item, post, {}) == {
        "options": {"tone": "warm"},
        "words": ["a", "b"],
    }
    # Stored as the wrong kind, each is kept as it is, read-only.
    stored = {"options": "warm", "words": "a"}
    assert forms.parse(item, post, stored) == stored


def test_a_line_break_a_one_line_field_cant_show_is_kept(signed_in):
    """A one-line field holding a line break (a browser would drop it) is
    read-only, saying why, and a save of other settings keeps it."""
    storage.save(
        NAME,
        {"display_name": "first\nsecond"},
        actor=B,
        base=storage.module_base(NAME),
    )
    body = signed_in.get(MODULE).content.decode()
    assert 'name="cfg:display_name"' not in body
    assert "which this one-line field can&#x27;t show" in body
    response = signed_in.post(
        MODULE, settings_form(retries="4"), headers=region("cf-region")
    )
    assert response.status_code == 200
    assert storage.newest(NAME).document["display_name"] == "first\nsecond"


def test_a_stored_choice_that_is_no_option_is_shown_and_kept(signed_in):
    """A stored choice that is none of the options is listed, selected and
    said to be invalid; saving other settings keeps it (a save that adds
    no new problem to config that already fails is accepted,
    storage.toward_valid), so it is never silently replaced by the first
    option, and the page still says it needs attention."""
    revision = storage.newest(NAME)
    document = {**revision.document}
    document["options"] = {**document["options"], "tone": "loud"}
    plant_revision(
        module=NAME,
        number=2,
        actor=B,
        config_version=revision.config_version,
        document=document,
        kind="save",
        touched={"module": True, "records": []},
        collections=["rules"],
    )
    body = signed_in.get(MODULE).content.decode()
    assert '<option value="loud" selected>Loud (not a valid choice)</option>' in body
    response = signed_in.post(
        MODULE,
        settings_form(**{"options.tone": "loud", "retries": "4"}),
        headers=region("cf-region"),
    )
    assert response.status_code == 200
    page = response.content.decode()
    assert '<option value="loud" selected>Loud (not a valid choice)</option>' in page
    assert "These settings need attention" in page and "Tone" in page
    newest = storage.newest(NAME)
    # Stored as written (storage.toward_valid), so the form writes each
    # number in the document's type: never "4" for 4.
    assert (newest.number, newest.document["retries"]) == (3, 4)
    assert newest.document["options"]["tone"] == "loud"


def test_fields_named_like_the_forms_own_inputs_are_kept_apart():
    """Every field's input is named cfg: and its path, so fields called
    base or csrfmiddlewaretoken (the names of the form's own inputs) are
    read as themselves, never as the revision token, nor it as them."""
    from pydantic import Field

    from parishkit.sync.modules import forms, schema
    from parishkit.sync.modules.schema import ConfigModel

    class Config(ConfigModel):
        """Fields named like the form's own inputs."""

        base: int = Field(0, title="Base")
        csrfmiddlewaretoken: str = Field("", title="Token")

    tree = schema.read(Config)
    names = [field.name for field in forms.fields(tree, {})]
    assert names == ["cfg:base", "cfg:csrfmiddlewaretoken"]
    post = {
        "base": "7",
        "csrfmiddlewaretoken": "token",
        "cfg:base": "10",
        "cfg:csrfmiddlewaretoken": "mine",
    }
    assert forms.parse(tree, post, {}) == {
        "base": 10,
        "csrfmiddlewaretoken": "mine",
    }


def test_a_missing_group_is_parsed_from_its_default():
    """Add: a group the record doesn't have yet starts from its default
    on the page and in the save alike, so a factory's value for a field
    the form can't edit (a union list here) is kept, not replaced by the
    nested model's own default."""
    from pydantic import Field

    from parishkit.sync.modules import forms, schema
    from parishkit.sync.modules.schema import ConfigModel

    from .fake_module import MinistrySource, Source

    class Team(ConfigModel):
        """A group with a field the form can't edit."""

        lead: str = ""
        sources: list[Source] = Field(default_factory=list)

    def lectors() -> Team:
        """A factory that fills the read-only field."""
        return Team(sources=[MinistrySource(ministries=["Lectors"])])

    class Config(ConfigModel):
        """The group, defaulted by the factory."""

        team: Team = Field(default_factory=lectors)

    tree = schema.read(Config)
    part = forms.parse(tree, cfg({"team.lead": "Pat"}), {})
    assert part["team"] == {
        "lead": "Pat",
        "sources": [{"type": "ministry", "ministries": ["Lectors"]}],
    }


def test_read_only_summaries_and_duplicates_blanks():
    """A union list reads as its items' titles; Duplicate leaves out only
    the fields marked unique (so they take their defaults)."""
    from parishkit.sync.modules import forms, registry, schema

    rule = schema.collections(registry.tree(NAME))["rules"].item
    assert forms.summary(SOURCES, rule.child("sources")) == (
        "Source 1 (Ministry), Source 2 (Workgroup)"
    )
    assert forms.summary([], rule.child("sources")) == "None yet"
    values = {"group": "g", "priority": 3, "link": LINK, "sources": SOURCES}
    blanked = forms.blank_unique(rule, values)
    assert blanked == {"priority": 3, "sources": SOURCES}
    assert values["group"] == "g"
