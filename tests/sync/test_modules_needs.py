"""Turning on or off a module that needs another, or that others need (modules
spec, "Modules that need one another"), against the planned modules: Google
Groups, Ministry rosters and Constant Contact all need the ParishSoft download.
"""

import dataclasses
import html as markup
import re

import pytest

from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.modules import needs, registry, runs, storage, upgrades, views
from parishkit.sync.modules.models import ModuleState
from parishkit.sync.secrets import credentials, slots

from .fake_module import planned
from .revisions import rewrite_revision
from .test_modules_pages import region, status_words

ME = "admin@example.org"
DOWNLOAD, GROUPS, ROSTERS = "parishsoft", "google-groups", "rosters"
CONTACTS, CALENDARS = "constant-contact", "calendars"
# Makes a dataset of what it reads itself, so a module can need two.
SHARED = dataclasses.replace(
    planned.GROUPS, produces=("groups.members",), jobs=planned.DOWNLOAD.jobs
)
NEEDS_TWO = dataclasses.replace(planned.ROSTERS, consumes=("groups.members",))

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def installed(settings):
    """Install the planned modules."""
    settings.SYNC_MODULES = planned.PATHS


@pytest.fixture
def chain(settings):
    """Ministry rosters needs Google Groups, which needs the download."""
    settings.SYNC_MODULES = [
        f"{__name__}.{name}" for name in ("NEEDS_TWO", "SHARED")
    ] + ["sync.fake_module.planned.DOWNLOAD"]


def turn(name, on, *told):
    """Turn a module on or off, having told of these."""
    return storage.set_module_enabled(name, on, actor=ME, told=told)


def on():
    """The modules that are on."""
    return needs.enabled()


def events():
    """What was audited of modules, in order."""
    found = AuditRecord.objects.filter(action__startswith="module.").order_by("pk")
    return [(each.action, each.target, each.actor) for each in found]


def choose(client, name, choice, *told):
    """Choose On or Off at a module's switch, as its page does."""
    return client.post(
        f"/modules/{name}/enabled/",
        {"on": choice, "told": list(told)},
        headers=region(f"switch-{name}"),
    )


def words(html):
    """The text of an answer's dialog, without its tags."""
    (dialog,) = re.findall(r"<dialog.*?</dialog>", html, re.S)
    return " ".join(markup.unescape(re.sub(r"<[^>]+>", " ", dialog)).split())


# ---- What needs what ---------------------------------------------------------


def test_the_manifests_say_what_is_needed(chain):
    """Also what a needed one needs itself, which comes first."""
    assert [each.name for each in needs.needed(ROSTERS)] == [DOWNLOAD, GROUPS]
    assert [each.name for each in needs.needed(GROUPS)] == [DOWNLOAD]
    assert needs.needed(DOWNLOAD) == []


def test_one_that_needs_nothing_is_turned_on_at_once():
    turn(CALENDARS, True)
    turn(DOWNLOAD, True)
    assert on() == {CALENDARS, DOWNLOAD}


def test_nothing_is_turned_on_before_the_person_was_told():
    with pytest.raises(storage.Ask) as asked:
        turn(GROUPS, True)
    assert [each.name for each in asked.value.others] == [DOWNLOAD]
    assert on() == set() and events() == []


def test_both_are_turned_on_and_both_are_audited():
    turn(GROUPS, True, DOWNLOAD)
    assert on() == {DOWNLOAD, GROUPS}
    assert events() == [
        ("module.enable", DOWNLOAD, ME),
        ("module.enable", GROUPS, ME),
    ]
    turn(ROSTERS, True)  # what it needs is on, so nobody is asked
    assert ROSTERS in on()


def test_only_what_is_needed_goes_on_with_it():
    """Whatever the page sends."""
    turn(GROUPS, True, DOWNLOAD, CALENDARS, "nope")
    assert on() == {DOWNLOAD, GROUPS}


def test_all_three_are_turned_on(chain):
    with pytest.raises(storage.Ask) as asked:
        turn(ROSTERS, True, GROUPS)
    assert [each.name for each in asked.value.others] == [DOWNLOAD, GROUPS]
    turn(ROSTERS, True, GROUPS, DOWNLOAD)
    assert on() == {DOWNLOAD, GROUPS, ROSTERS}


def test_one_that_others_need_is_turned_off_alone():
    turn(GROUPS, True, DOWNLOAD)
    with pytest.raises(storage.Ask) as asked:
        turn(DOWNLOAD, False)
    assert [each.name for each in asked.value.others] == [GROUPS]
    assert on() == {DOWNLOAD, GROUPS}
    turn(DOWNLOAD, False, GROUPS)
    assert on() == {GROUPS}
    turn(DOWNLOAD, False)  # already off, so nobody is asked
    turn(DOWNLOAD, True)
    turn(GROUPS, True)  # already on, and so is what it needs
    assert on() == {DOWNLOAD, GROUPS}


def test_one_that_is_on_may_still_need_another():
    """Somebody turned that one off since. Only that is turned on and audited, and
    only if the question named it."""
    turn(GROUPS, True, DOWNLOAD)
    turn(DOWNLOAD, False, GROUPS)
    before = events()
    with pytest.raises(storage.Ask) as asked:
        turn(GROUPS, True)
    assert [each.name for each in asked.value.others] == [DOWNLOAD]
    done = turn(GROUPS, True, DOWNLOAD)
    assert [each.name for each in done.changed] == [DOWNLOAD]
    assert events() == [*before, ("module.enable", DOWNLOAD, ME)]
    assert turn(GROUPS, True, DOWNLOAD).changed == ()
    assert events() == [*before, ("module.enable", DOWNLOAD, ME)]


def test_it_looks_again_once_nothing_else_writes(monkeypatch):
    """What is needed may go off while an upgrade is tried again."""
    turn(DOWNLOAD, True)
    ModuleState.objects.create(module=GROUPS, upgrade_error="step 2 failed")

    def attempt(manifest):
        """Work, while somebody turns the download off."""
        ModuleState.objects.filter(module=DOWNLOAD).update(enabled=False)

    monkeypatch.setattr(upgrades, "attempt", attempt)
    with pytest.raises(storage.Ask) as asked:
        turn(GROUPS, True)
    assert [each.name for each in asked.value.others] == [DOWNLOAD]
    assert on() == set()


def test_nothing_is_upgraded_before_the_person_was_told(monkeypatch):
    """To ask changes nothing at all."""
    for name in (DOWNLOAD, GROUPS):
        ModuleState.objects.create(module=name, upgrade_error="step 2 failed")
    tried = []
    monkeypatch.setattr(upgrades, "attempt", lambda manifest: tried.append(manifest))
    with pytest.raises(storage.Ask):
        turn(GROUPS, True)
    assert tried == [] and events() == []
    turn(GROUPS, True, DOWNLOAD)
    assert [each.name for each in tried] == [DOWNLOAD, GROUPS]


# ---- One that can't be turned on ---------------------------------------------


@pytest.mark.parametrize(
    "field, value, why",
    [
        ("config_version", 0, "its settings haven't been upgraded to this version"),
        ("document", [], "its stored settings are damaged"),
    ],
)
def test_neither_is_turned_on_if_the_needed_one_cant_be(signed_in, field, value, why):
    """The switch says so beforehand, in the words of the refusal."""
    storage.current(DOWNLOAD)
    revision = storage.newest(DOWNLOAD)
    setattr(revision, field, value)
    rewrite_revision(revision)
    with pytest.raises(storage.Refused, match=why) as refused:
        turn(GROUPS, True, DOWNLOAD)
    assert refused.value.message.startswith(
        "Google Groups needs ParishSoft download, which can't be turned on: "
    )
    assert on() == set()
    page = markup.unescape(signed_in.get(f"/modules/{GROUPS}/").content.decode())
    assert 'id="switch-on-reason-google-groups"' in page and why in page


def test_an_upgrade_that_still_fails_turns_on_neither(monkeypatch):
    ModuleState.objects.create(module=DOWNLOAD, upgrade_error="step 2 failed")
    monkeypatch.setattr(upgrades, "attempt", lambda manifest: "step 2 still fails")
    with pytest.raises(storage.Refused) as refused:
        turn(GROUPS, True, DOWNLOAD)
    assert refused.value.message == (
        "ParishSoft download can't be turned on: its configuration upgrade still "
        "fails (step 2 still fails)."
    )
    assert on() == set()


def test_both_or_neither(monkeypatch):
    """A failure at the second leaves the first off."""
    real = storage.audit.record

    def record(action, *, target, **details):
        """Fail at the module that was asked for."""
        if target == GROUPS:
            raise RuntimeError("no")
        return real(action, target=target, **details)

    monkeypatch.setattr(storage.audit, "record", record)
    with pytest.raises(RuntimeError):
        turn(GROUPS, True, DOWNLOAD)
    assert on() == set() and events() == []


# ---- The words ---------------------------------------------------------------


def test_the_question_for_one(signed_in):
    response = choose(signed_in, GROUPS, "on")
    assert response.status_code == 200 and status_words(response) == ""
    html = response.content.decode()
    assert words(html) == (
        "Turn both on? Google Groups needs ParishSoft download, which is off. It "
        "can't run without it. ParishSoft download has no ParishSoft key that it can "
        "use. Choose one on the Credentials page. Until then its runs fail. Cancel "
        "Turn both on"
    )
    assert 'name="told" value="parishsoft"' in html
    assert 'id="switch-google-groups-off" name="on" value="off" checked' in html
    assert on() == set()


def test_a_credential_that_is_chosen_isnt_spoken_of(signed_in):
    name, errors = credentials.save("api_key", {"key": "made-up"}, label="P", actor=ME)
    assert errors == {}
    slots.bind("core", "parishsoft", name, actor=ME)
    html = choose(signed_in, GROUPS, "on").content.decode()
    assert "Credentials page" not in words(html)


def test_no_credential_is_opened_for_the_question(monkeypatch):
    """Each opening counts as a use. Only whether one is chosen is looked at."""
    assert "no ParishSoft key" in runs.credential_lacking(DOWNLOAD)
    name, _ = credentials.save("api_key", {"key": "made-up"}, label="P", actor=ME)
    slots.bind("core", "parishsoft", name, actor=ME)
    opened, unreadable = [], slots.SlotStatus(slots.UNREADABLE)
    monkeypatch.setattr(slots, "status", lambda *of: opened.append(of) or unreadable)
    assert runs.credential_lacking(DOWNLOAD) == "" and opened == []


def test_the_question_for_several(signed_in, chain):
    html = choose(signed_in, ROSTERS, "on").content.decode()
    assert words(html).startswith(
        "Turn all three on? Ministry rosters needs ParishSoft download and Google "
        "Groups, which are off. It can't run without them."
    )
    assert words(html).endswith("Cancel Turn all three on")


def test_a_long_list_is_counted_in_digits():
    others = [registry.get(CALENDARS)] * 9
    assert needs.question(GROUPS, True, others)["go"] == "Turn all 10 on"


@pytest.mark.parametrize(
    "using, said",
    [
        ([GROUPS], "Google Groups needs it. It stays on, but it can't run"),
        (
            [GROUPS, ROSTERS, CONTACTS],
            "Google Groups, Ministry rosters and Constant Contact need it. They "
            "stay on, but they can't run",
        ),
    ],
)
def test_the_question_for_turning_one_off(signed_in, using, said):
    turn(DOWNLOAD, True)
    for name in using:
        turn(name, True)
    html = choose(signed_in, DOWNLOAD, "off").content.decode()
    assert words(html) == (
        f"Turn ParishSoft download off? {said} until ParishSoft download is on "
        "again. Cancel Turn off"
    )
    assert DOWNLOAD in on()
    response = choose(signed_in, DOWNLOAD, "off", *using)
    assert status_words(response) == "Saved: ParishSoft download is off."
    assert on() == set(using)


def test_the_answer_draws_both_switches(signed_in):
    response = choose(signed_in, GROUPS, "on", DOWNLOAD)
    assert status_words(response) == "Turned on, and ParishSoft download too."
    html = response.content.decode()
    assert "<dialog" not in html
    assert '<template data-inplace-also="switch-parishsoft">' in html
    assert 'id="switch-parishsoft-on" name="on" value="on" checked' in html
    assert html.count("data-inplace-focus") == 1
    assert html.count('name="csrfmiddlewaretoken"') == 2  # each works again


def test_the_answer_says_only_what_it_did(signed_in):
    """Somebody else answered meanwhile, and then turned the download off."""
    choose(signed_in, GROUPS, "on")
    turn(GROUPS, True, DOWNLOAD)
    response = choose(signed_in, GROUPS, "on", DOWNLOAD)
    assert status_words(response) == "Saved: Google Groups is on."
    assert 'id="switch-parishsoft-on" name="on" value="on" checked' in (
        response.content.decode()
    )
    turn(DOWNLOAD, False, GROUPS)
    response = choose(signed_in, GROUPS, "on", DOWNLOAD)
    assert status_words(response) == (
        "Turned ParishSoft download on. Google Groups was on already."
    )
    assert 'id="switch-parishsoft-on" name="on" value="on" checked' in (
        response.content.decode()
    )
    assert on() == {DOWNLOAD, GROUPS}


@pytest.mark.parametrize(
    "choice, name, other", [("on", GROUPS, DOWNLOAD), ("off", DOWNLOAD, GROUPS)]
)
def test_each_that_was_named_is_drawn_as_it_is_now(signed_in, choice, name, other):
    """Somebody else turned the download on, or Google Groups off, since the
    question came."""
    turn(DOWNLOAD, True)
    html = choose(signed_in, name, choice, other, "nope").content.decode()
    assert f'id="switch-{other}-{choice}" name="on" value="{choice}" checked' in html
    assert html.count("data-inplace-also") == 1


def test_a_saved_upgrade_is_said_besides(signed_in, monkeypatch):
    """The page's settings are out of date then, and both are on."""
    ModuleState.objects.create(module=GROUPS, upgrade_error="step 2 failed")

    def attempt(manifest):
        """Save a revision, as an upgrade does."""
        storage.current(manifest.name)

    monkeypatch.setattr(upgrades, "attempt", attempt)
    response = choose(signed_in, GROUPS, "on", DOWNLOAD)
    assert status_words(response) == (
        f"Turned on, and ParishSoft download too. {views.UPGRADED_RELOAD}"
    )
    assert on() == {DOWNLOAD, GROUPS}


def test_one_that_the_question_didnt_name_is_asked_about(signed_in, chain):
    """Though the module is on by now."""
    turn(ROSTERS, True, GROUPS, DOWNLOAD)
    turn(DOWNLOAD, False, GROUPS, ROSTERS)
    response = choose(signed_in, ROSTERS, "on", GROUPS)
    assert response.status_code == 409 and status_words(response) == needs.CHANGED
    assert "needs ParishSoft download, which is off" in words(response.content.decode())
    assert DOWNLOAD not in on()


def test_it_is_asked_again_if_another_is_concerned_by_then(signed_in):
    """Somebody turned on a second module while the question was open."""
    turn(DOWNLOAD, True)
    turn(GROUPS, True)
    choose(signed_in, DOWNLOAD, "off")
    turn(ROSTERS, True)
    response = choose(signed_in, DOWNLOAD, "off", GROUPS)
    assert response.status_code == 409 and status_words(response) == needs.CHANGED
    assert "Google Groups and Ministry rosters need it." in words(
        response.content.decode()
    )
    assert DOWNLOAD in on()


def test_without_script_the_reason_is_a_page(signed_in):
    response = signed_in.post(f"/modules/{GROUPS}/enabled/", {"on": "on"})
    assert response.status_code == 409
    assert "Google Groups needs ParishSoft download" in response.content.decode()
    assert on() == set()
