"""Content history's earlier versions, from what the configurations keep (#4402).

Every page is read as the exact web login, so these also show that the history
needs no new grant.
"""

import re
from uuid import UUID, uuid4

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from parishkit.stewardship.accounts.configuration_models import (
    AppliedConfigurationVersion,
)
from parishkit.stewardship.accounts.content_history import retained_content
from parishkit.stewardship.accounts.content_models import ContentVersion
from parishkit.stewardship.accounts.policy_models import PortalUser
from parishkit.stewardship.campaigns.models import Campaign

from ..campaign_factory import campaign as campaign_record
from ..content_factory import content
from .archive_builders import archived_campaign
from .auth_builders import signed_in, unguarded
from .campaign_builders import add_draft, change
from .task_logins import web_login
from .test_schedule_entry_postgresql import correct, definition
from .test_schedule_entry_postgresql import setup as scheduled

pytestmark = pytest.mark.django_db(transaction=True)

HISTORY = "/admin/campaign/content/history/"
CODE = " {{ family_code }} {{ family_url }}"


def draft(store):
    """The current draft campaign, which has no text yet."""
    result, _row, _mail = add_draft(store, store.active(), uuid4())
    assert result.state == "applied"
    return Campaign.objects.get()


def apply(store, *, gone=(), new=(), actor=None):
    """One applied change that removes and adds these text records."""
    patch = [
        {"operation": "remove", "section": "content", "id": row["id"]} for row in gone
    ] + [{"operation": "add", "section": "content", **row} for row in new]
    assert change(store, store.active(), actor or uuid4(), patch).state == "applied"


def reminder(campaign, words, subject="Same"):
    """A reminder that no schedule sends."""
    return content(
        str(campaign.pk),
        kind="email",
        slot="reminder",
        subject=subject,
        html=f"<p>{words}{CODE}</p>",
        text=words + CODE,
    )


def page_text(campaign, words, slot="login_help"):
    """A page that no reference in the campaign names."""
    return content(str(campaign.pk), slot=slot, html=f"<p>{words}</p>", text=words)


def read(browser, path=""):
    """One page of the history under the web login."""
    with web_login():
        response = browser.get(HISTORY + path)
    assert response.status_code == 200, response.content
    return response.content.decode()


def listed(html):
    """The version IDs a text's page lists, in its order."""
    versions = html.split("content-version-list")[1].split("</ol>")[0]
    return re.findall(r"/content/history/([0-9a-f-]{36})/", versions)


def test_a_texts_versions_newest_first_with_who_applied_each(auth_service, google):
    """Each version names its person, links its page, and shows its own words,
    as a sample and as saved. Another change in between makes no version."""
    store = auth_service.store
    campaign = draft(store)
    browser, _ = signed_in()
    person = PortalUser.objects.get()
    first, second, third = (page_text(campaign, w) for w in ("One", "Two", "Three"))
    apply(store, new=[first], actor=person.pk)
    apply(store, gone=[first], new=[second])
    apply(store, new=[page_text(campaign, "Aside", slot="access_denied")])
    apply(store, gone=[second], new=[third])

    page = read(browser)
    assert page.count("2 earlier versions") == 1
    assert first["id"] not in page and third["id"] in page

    html = read(browser, first["id"] + "/")
    assert listed(html) == [third["id"], second["id"], first["id"]]
    assert person.email in html and "Former portal user" in html
    assert "Earlier version." in html and "Saved text, to copy" in html
    assert "&lt;p&gt;One&lt;/p&gt;" in html and "<p>One</p>" in html
    assert "<p>Three</p>" not in html
    assert '/admin/campaign/content/?tab=outside"' in html
    # The newest has its saved text too (#4409).
    html = read(browser, third["id"] + "/")
    assert "Newest version." in html and "Saved text, to copy" in html
    assert "&lt;p&gt;Three&lt;/p&gt;" in html


def test_an_edited_reminder_is_followed_and_a_removed_one_is_kept(auth_service, google):
    """Two reminders share a subject. One is edited, its subject too; the other
    is removed, and its words can still be read. Neither takes the other's."""
    store = auth_service.store
    campaign = draft(store)
    browser, _ = signed_in()
    kept, removed = reminder(campaign, "Kept"), reminder(campaign, "Removed")
    apply(store, new=[kept])
    apply(store, new=[removed])
    edited = reminder(campaign, "Edited", subject="Renamed")
    apply(store, gone=[kept], new=[edited])
    apply(store, gone=[removed])

    page = read(browser)
    above, below = page.split("Removed pages and emails</h2>")
    assert edited["id"] in above and "1 earlier version<" in above
    assert removed["id"] in below and edited["id"] not in below
    assert listed(read(browser, kept["id"] + "/")) == [edited["id"], kept["id"]]
    html = read(browser, removed["id"] + "/")
    assert listed(html) == [removed["id"]]
    assert "Removed from the campaign." in html and "Removed {{ family_code }}" in html
    assert "Newest version" not in html


def test_an_email_corrected_on_its_schedule_keeps_the_old_words(
    auth_service, google, monkeypatch
):
    """Edit this schedule's email saves a new email beside the old one, so the
    old words are under the other email, and neither is said to be in use. They
    can be copied there with their placeholders (#4409)."""
    store = auth_service.store
    _campaign, emails = scheduled(store)
    browser, _ = signed_in()
    correct(store, browser, monkeypatch, "initial", str(uuid4()))
    new = definition("initial").current_revision.values["template_version"]
    old = emails["initial"]["id"]
    page = read(browser)
    assert new in page and old in page and "Removed pages and emails" not in page
    for email, subject in ((new, "Corrected initial"), (old, "initial mail")):
        html = read(browser, email + "/")
        assert listed(html) == [email] and subject in html
        assert "No earlier version." in html and "Newest version." in html
        assert "In use" not in html and "hasn't changed" not in html
        saved = html.split("Saved text, to copy")[1]
        assert "{{ family_code }}" in saved and "{{ family_url }}" in saved


def test_a_change_that_leaves_the_link_open_guesses_nothing(auth_service, google):
    """Two reminders replaced by two in one change: nothing says which is whose."""
    store = auth_service.store
    campaign = draft(store)
    old = [reminder(campaign, "A"), reminder(campaign, "B")]
    new = [reminder(campaign, "C"), reminder(campaign, "D")]
    apply(store, new=old)
    apply(store, gone=old, new=new)
    history = retained_content(auth_service, campaign.pk)
    assert {row["id"] for row in history["entries"]} == {row["id"] for row in new}
    assert {row["id"] for row in history["removed"]} == {row["id"] for row in old}
    assert {row["earlier"] for row in history["entries"]} == {0}


def test_the_same_words_again_are_no_version(auth_service, google):
    """A page removed and then saved again with its old words has no history."""
    store = auth_service.store
    campaign = draft(store)
    browser, _ = signed_in()
    before, after = page_text(campaign, "Same"), page_text(campaign, "Same")
    apply(store, new=[before])
    apply(store, gone=[before])
    apply(store, new=[after])
    html = read(browser, after["id"] + "/")
    assert listed(html) == [after["id"]]
    assert "No earlier version" in html


def test_only_what_was_applied_for_this_campaign_is_shown(auth_service, google):
    """Neither an earlier campaign's text nor one of a version that was prepared
    and never applied can be listed or opened."""
    store = auth_service.store
    earlier = archived_campaign(store)
    foreign = ContentVersion.objects.filter(campaign_id=earlier.pk).first()
    row = campaign_record(name="Second campaign")
    result, _row, _mail = add_draft(store, store.active(), uuid4(), row)
    assert result.state == "applied"
    campaign = Campaign.objects.get(pk=UUID(row["id"]))
    text = page_text(campaign, "Mine")
    apply(store, new=[text])
    active = AppliedConfigurationVersion.objects.get(digest=store.active().digest)
    applied = active.pk
    prepared = ContentVersion.objects.get(record_id=text["id"], configuration=applied)
    with unguarded():
        # As a failed activation leaves them: a version with no activation.
        active.pk, active.digest, active._state.adding = uuid4(), "f" * 64, True
        active.predecessor_id = applied
        active.save()
        prepared.pk, prepared.record_id = uuid4(), uuid4()
        prepared.configuration_id, prepared._state.adding = active.pk, True
        prepared.html = "<p>Never applied</p>"
        prepared.save()

    browser, _ = signed_in()
    page = read(browser)
    assert text["id"] in page and "Removed pages and emails" not in page
    assert str(foreign.record_id) not in page and str(prepared.record_id) not in page
    with web_login():
        for unknown in (foreign.record_id, prepared.record_id):
            assert browser.get(f"{HISTORY}{unknown}/").status_code == 404


def test_the_number_of_queries_does_not_grow_with_the_versions(auth_service, google):
    """The list and a text's page cost the same after many more changes, and the
    list reads no old text."""
    store = auth_service.store
    campaign = draft(store)
    texts = [page_text(campaign, "Words 0")]
    apply(store, new=texts)

    def more(count):
        """Apply ``count`` more versions of the text."""
        for _ in range(count):
            texts.append(page_text(campaign, f"Words {len(texts)}"))
            apply(store, gone=[texts[-2]], new=[texts[-1]])

    def queries(*revision):
        """The statements of one read, as the web login."""
        with web_login(), CaptureQueriesContext(connection) as seen:
            shown = retained_content(auth_service, campaign.pk, *revision)
        return shown, [query["sql"] for query in seen]

    more(2)
    _, few = queries()
    _, few_chosen = queries(texts[0]["id"])
    more(10)
    shown, many = queries()
    chosen, many_chosen = queries(texts[0]["id"])
    assert shown["entries"][0]["earlier"] == 12
    assert len(chosen["chosen"]["listed"]) == 13
    assert len(few) == len(many) and len(few_chosen) == len(many_chosen)
    # The chosen version's text and the people's names, no more.
    assert len(many_chosen) == len(many) + 2
    # Outside a digest, only the check of the configuration in force, which every
    # Admin page makes, reads texts: that one configuration's, so no old one.
    active = AppliedConfigurationVersion.objects.get(digest=store.active().digest)
    texts_read = [
        sql for sql in many if '"html"' in re.sub(r"convert_to\([^)]*\)", "", sql)
    ]
    assert len(texts_read) == 1
    assert texts_read[0].endswith(f"\"configuration_id\" = '{active.pk.hex}'::uuid")


def test_a_long_history_says_what_it_leaves_out(auth_service, google, monkeypatch):
    """The newest are listed, the rest counted, and an older one still opens."""
    from parishkit.stewardship.accounts import content_history

    monkeypatch.setattr(content_history, "LISTED", 2)
    store = auth_service.store
    campaign = draft(store)
    browser, _ = signed_in()
    texts = [page_text(campaign, f"Words {n}") for n in range(4)]
    apply(store, new=[texts[0]])
    for old, new in zip(texts, texts[1:], strict=False):
        apply(store, gone=[old], new=[new])
    html = read(browser, texts[0]["id"] + "/")
    assert listed(html) == [texts[3]["id"], texts[2]["id"]]
    assert "2 older versions are not listed." in html and "<p>Words 0</p>" in html
