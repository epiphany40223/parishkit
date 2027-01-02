"""Settings' ParishSoft section (#2219; core spec, "Settings").

Nothing here reaches ParishSoft: ``answer`` says what it would. What matters
most is that no other organization is ever taken without an administrator
having seen its name.
"""

import html
import logging
import re
from urllib.parse import unquote

import pytest
from django.core import signing
from django.utils import timezone

from parishkit.sync import maintenance
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core import changes
from parishkit.sync.core.settings_sections import parishsoft
from parishkit.sync.modules import lookups, missing
from parishkit.sync.modules.references import Use
from parishkit.sync.secrets import credentials, slots

pytestmark = pytest.mark.django_db

PAGE, CHECK = "/settings/parishsoft/", "/settings/parishsoft/check/"
REGION = "parishsoft-region"
ME = "admin@example.org"
KEY = "made-up-key"
OURS, OTHER = (7, "St. Example Parish"), (8, "Another Parish")


@pytest.fixture
def answer(monkeypatch):
    """What ParishSoft says of a key: its organizations, or an exception."""

    class Said:
        organizations = dict([OURS])
        asked = []

        def __call__(self, key, ends):
            self.asked.append(key)
            if isinstance(self.organizations, Exception):
                raise self.organizations
            return self.organizations

    said = Said()
    said.asked = []
    monkeypatch.setattr(parishsoft, "import_string", lambda path: said)
    return said


@pytest.fixture
def admin(signed_in):
    """A signed-in administrator, with a key chosen."""
    choose_key()
    return signed_in


def choose_key(value=KEY):
    """Store a key and choose it for ParishSoft."""
    name, errors = credentials.save(
        "api_key", {"key": value}, label=f"Key {value}", actor=ME
    )
    assert not errors
    slots.bind("core", "parishsoft", name, actor=ME)


def post(admin, url, data=None, *, script=True):
    """Send a form as the in-place helper does, or as the browser."""
    headers = {"X-ParishKit-Inplace": "1", "X-ParishKit-Region": REGION}
    return admin.post(
        url,
        {"version": parishsoft.version(), **(data or {})},
        headers=headers if script else {},
    )


def found_in(response) -> str:
    """The sealed answer that the confirmation sends back."""
    match = re.search(r'name="found" value="([^"]+)"', response.text)
    return html.unescape(match[1]) if match else ""


def words(response) -> str:
    """The status line's words."""
    return unquote(response["X-ParishKit-Status"])


def confirm(admin, checked, number):
    """Confirm an organization that a check found."""
    return post(admin, PAGE, {"found": found_in(checked), "organization": str(number)})


def test_without_a_key_the_check_waits(signed_in, answer):
    """The button says why, and a request made anyway asks nobody."""
    page = signed_in.get(PAGE).text
    assert "No key chosen" in page and "Choose a key first." in page
    assert "/credentials/?module=core&amp;slot=parishsoft" in page
    assert "None yet." in page
    response = post(signed_in, CHECK)
    assert response.status_code == 409
    assert response.json()["message"] == parishsoft.NO_KEY
    assert not answer.asked


def test_the_name_is_shown_and_saved_only_once_confirmed(admin, answer):
    """The usual case: one organization, which is the parish's."""
    checked = post(admin, CHECK)
    assert checked.status_code == 200 and answer.asked == [KEY]
    assert "This key opens St. Example Parish" in checked.text
    assert "Confirm organization" in checked.text
    assert words(checked) == "ParishSoft answered. Nothing is saved yet."
    assert parishsoft.saved() == (None, "")
    saved = confirm(admin, checked, 7)
    assert saved.status_code == 200 and not found_in(saved)
    assert words(saved) == "Saved. Sync reads the records of St. Example Parish."
    assert parishsoft.saved() == OURS
    record = AuditRecord.objects.filter(action="settings.set").first()
    assert record.actor == ME and record.details == {
        "parishsoft_organization_id": 7,
        "parishsoft_organization": "St. Example Parish",
    }
    # Checked again, it is only said that all is well.
    again = post(admin, CHECK)
    assert words(again) == "Connected. The key opens St. Example Parish."
    assert not found_in(again)


def test_of_several_none_is_chosen_beforehand(admin, answer):
    """Nor is one saved without a choice."""
    answer.organizations = dict([OURS, OTHER])
    checked = post(admin, CHECK)
    assert "This key opens 2 organizations" in checked.text
    assert 'autocomplete="off" checked' not in checked.text
    assert 'aria-disabled="true"' in checked.text.split('id="parishsoft-save"')[1]
    refused = post(admin, PAGE, {"found": found_in(checked)})
    assert refused.status_code == 400 and "Choose your parish." in refused.text
    assert found_in(refused)  # the choice is still there
    assert parishsoft.saved() == (None, "")
    assert confirm(admin, refused, 8).status_code == 200
    assert parishsoft.saved() == OTHER
    # The wrong one was confirmed: the other can still be chosen.
    checked = post(admin, CHECK)
    assert words(checked) == "Connected. The key opens Another Parish."
    chosen = re.findall(r'value="(\d+)" autocomplete="off" checked', checked.text)
    assert chosen == ["8"]
    confirm(admin, checked, 7)
    assert parishsoft.saved() == OURS


@pytest.mark.parametrize("used", [0, 1, 3])
def test_another_organization_is_never_taken_silently(admin, answer, monkeypatch, used):
    """A new key opens another parish: the page says so, with what would be
    missing, before it can be changed."""
    monkeypatch.setattr(
        missing,
        "in_use",
        lambda kinds: {Use("ps_ministry", number) for number in range(1, used + 1)},
    )
    changes.set_organization(*OURS, actor=ME)
    answer.organizations = dict([OTHER])
    checked = post(admin, CHECK)
    assert parishsoft.saved() == OURS
    assert "It doesn&#x27;t open" in checked.text or "It doesn't open" in checked.text
    assert "Change organization" in checked.text
    belongs = {
        0: None,
        1: "1 ministry or workgroup that Sync's rules use belongs to St. Example",
        3: "3 ministries and workgroups that Sync's rules use belong to St. Example",
    }[used]
    assert ("would show" in checked.text) == bool(used)
    assert belongs is None or belongs in checked.text
    confirm(admin, checked, 8)
    assert parishsoft.saved() == OTHER


@pytest.mark.parametrize(
    "error, said",
    [
        (lookups.Failed("ParishSoft refused the key."), "ParishSoft refused the key."),
        (lookups.TimedOut(), "ParishSoft didn't answer within 30 seconds."),
    ],
)
def test_no_answer_changes_nothing(admin, answer, caplog, error, said):
    """The key and the organization stay, and the next check can be made."""
    caplog.set_level(logging.INFO)
    changes.set_organization(*OURS, actor=ME)
    answer.organizations = error
    response = post(admin, CHECK)
    assert response.status_code == 409
    assert response.json()["message"].startswith(said)
    assert parishsoft.saved() == OURS and slots.filled("core", "parishsoft")
    assert said in post(admin, CHECK, script=False).text.replace("&#x27;", "'")
    answer.organizations = dict([OURS])
    assert post(admin, CHECK).status_code == 200


def test_the_log_names_no_organization_and_no_key(admin, answer, caplog):
    """A key may open parishes that aren't ours."""
    caplog.set_level(logging.DEBUG)
    answer.organizations = dict([OURS, OTHER])
    post(admin, CHECK)
    assert "the key opens 2 organization(s)" in caplog.text
    assert "Parish" not in caplog.text.replace("ParishSoft", "")
    assert KEY not in caplog.text


def test_the_libraries_are_quiet_while_it_asks(admin, answer, monkeypatch):
    """Theirs would name the address and the organization."""
    seen = []
    monkeypatch.setattr(
        parishsoft,
        "import_string",
        lambda path: (
            lambda *args: (
                seen.append(getattr(lookups._quiet, "on", False)) or dict([OURS])
            )
        ),
    )
    post(admin, CHECK)
    assert seen == [True]


def test_one_check_at_a_time(admin, answer):
    """Each holds one of the portal's few threads."""
    with parishsoft._asking:
        response = post(admin, CHECK)
    assert response.status_code == 409 and not answer.asked
    assert response.json()["message"] == parishsoft.ASKED
    assert post(admin, CHECK).status_code == 200


def test_only_what_was_shown_can_be_confirmed(admin, answer):
    """Not a number of one's own, nor an answer that Sync didn't sign."""
    checked = post(admin, CHECK)
    assert confirm(admin, checked, 8).status_code == 400
    forged = signing.dumps(["", [[8, "Another Parish"]]], salt="another")
    for found in ("", "nonsense", forged):
        response = post(admin, PAGE, {"found": found, "organization": "8"})
        assert response.status_code == 400 and parishsoft.TOO_OLD in response.text
    assert parishsoft.saved() == (None, "")


def test_an_old_check_doesnt_count(admin, answer, monkeypatch):
    """After ten minutes it is asked again."""
    checked = post(admin, CHECK)
    monkeypatch.setattr(parishsoft, "GOOD_FOR", -1)
    response = confirm(admin, checked, 7)
    assert response.status_code == 400 and parishsoft.TOO_OLD in response.text
    assert parishsoft.saved() == (None, "")


def test_a_key_changed_after_the_check(admin, answer, monkeypatch):
    """What another key opens says nothing of this one."""
    checked = post(admin, CHECK)
    choose_key("another-key")
    response = confirm(admin, checked, 7)
    assert response.status_code == 400 and parishsoft.OTHER_KEY in response.text
    assert parishsoft.saved() == (None, "")

    def changed_meanwhile(key, ends):
        choose_key("a-third-key")
        return dict([OURS])

    monkeypatch.setattr(parishsoft, "import_string", lambda path: changed_meanwhile)
    response = post(admin, CHECK)
    assert response.json()["message"] == parishsoft.OTHER_KEY


def test_a_stale_confirmation_is_refused(admin, answer):
    """Somebody else confirmed one meanwhile."""
    checked = post(admin, CHECK)
    version = parishsoft.version()
    changes.set_organization(*OTHER, actor="other@example.org")
    response = post(
        admin,
        PAGE,
        {"found": found_in(checked), "organization": "7", "version": version},
    )
    assert response.status_code == 409 and "out of date" in response.text
    assert parishsoft.saved() == OTHER


def test_nobody_else_can_ask(admin, answer, django_user_model):
    """Signed out, removed from the list, or opening the address."""
    assert admin.get(CHECK).headers["Location"] == PAGE
    from parishkit.sync.accounts.models import AllowlistEntry

    AllowlistEntry.objects.all().delete()
    assert post(admin, CHECK).status_code == 401
    admin.logout()
    assert post(admin, CHECK).status_code == 401
    assert not answer.asked


def test_not_during_an_update(admin, answer, monkeypatch):
    """As every change."""
    monkeypatch.setattr(maintenance, "active", lambda: True)
    monkeypatch.setattr(maintenance, "state", lambda: {"since": timezone.now()}, False)
    assert post(admin, CHECK).status_code == 503
    assert not answer.asked


def test_names_from_parishsoft_are_escaped(admin, answer):
    """They are text from outside."""
    answer.organizations = {7: "<b>St. Example</b>"}
    checked = post(admin, CHECK)
    assert "&lt;b&gt;St. Example&lt;/b&gt;" in checked.text
    saved = confirm(admin, checked, 7)
    assert "<b>St. Example" not in saved.text
