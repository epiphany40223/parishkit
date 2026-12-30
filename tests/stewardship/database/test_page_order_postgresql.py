"""The Family form's pages (#1063) from Pages and emails, through the real installer.

Their order, a page of the parish's own added, renamed and deleted, and Closing
deleted for good, on a draft and while the campaign is live. Once it has
ended the page refuses each.
"""

import re
from uuid import uuid4

import pytest
from django.urls import reverse

from parishkit.stewardship.accounts.content_forms import default_values
from parishkit.stewardship.accounts.content_tabs import catalog_url
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.accounts.share_forms import default_share_options
from parishkit.stewardship.campaigns.family_pages import (
    BUILT_IN,
    KEY,
    own_pages,
    page_order,
)
from parishkit.stewardship.campaigns.lifecycle import Action
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.responses.inputs import definition_digest

from ..campaign_factory import campaign, financial
from .auth_builders import signed_in
from .campaign_builders import (
    add_draft,
    campaign_clock,
    change,
    close_campaign,
    command,
)
from .test_campaign_views_postgresql import apply, post
from .test_parish_views_postgresql import token

pytestmark = pytest.mark.django_db(transaction=True)

OWN = ["closing", "people", "financial", "additional"]
PATH = "/admin/campaign/content/order/"
ADD = "/admin/campaign/content/addition/"


def with_closing(store, row):
    """Give the campaign the default Closing text, as Create the campaign does."""
    record = {
        "id": str(uuid4()),
        "values": default_values("page", "closing", campaign_id=row["id"]),
    }
    versions = row["values"]["content_versions"] | {"closing": record["id"]}
    patch = [
        {"operation": "add", "section": "content", **record},
        {
            "operation": "update",
            "section": "campaigns",
            "id": row["id"],
            "values": {"content_versions": versions},
        },
    ]
    assert change(store, store.active(), uuid4(), patch).state == "applied"


def every_page(store):
    """A draft whose form has every built-in page, and an Administrator."""
    whole = campaign(
        modules=["census", "financial"],
        financial=financial(),
        share_options=default_share_options(),
    )
    assert add_draft(store, store.active(), uuid4(), whole)[0].state == "applied"
    browser, _ = signed_in()
    with_closing(store, whole)
    browser.get(reverse("admin:content_catalog"))
    return Campaign.objects.get(), browser


def values_of(row):
    """The campaign's applied values, read again."""
    row.refresh_from_db()
    return row.active_configuration.values


def listed(browser):
    """The Family pages list: each row's page, and the whole page's text."""
    text = browser.get(reverse("admin:content_catalog")).content.decode()
    return re.findall(r'data-page="(\w+)"', text), text


def go_live(row):
    """The campaign becomes active, on its first day."""
    row.refresh_from_db()
    with campaign_clock(row.active_configuration.starts_at):
        command(row, uuid4(), Action.ACTIVATE)
    row.refresh_from_db()
    assert row.state == "active"


def confirm(browser, preview, path=PATH):
    """Apply a review's signed change."""
    return post(browser, path, {"action": "confirm", "preview": token(preview)})


def new_page(browser, store, title, html, **extra):
    """Post Add a page for its review."""
    data = {"action": "preview", "base_digest": store.active().digest}
    return post(browser, ADD, data | {"title": title, "html": html} | extra)


def review(browser, store, order, **extra):
    """Post the list's Save with the pages in ``order``."""
    data = {
        "action": "preview",
        "base_digest": store.active().digest,
        "page": list(order),
    }
    return post(browser, PATH, data | extra)


def test_an_order_is_saved_and_followed_until_the_campaign_ends(auth_service, google):
    """Save changes the form's order and digest, and the usual order brings both
    back with no value left. A live campaign's list still changes; an ended one's
    has no control and refuses."""
    store = auth_service.store
    row, browser = every_page(store)
    before = values_of(row)
    digest = definition_digest(before)
    assert KEY not in before
    assert listed(browser)[0] == ["welcome", *BUILT_IN, "review", "thank_you"]

    # What isn't the whole list, or changes nothing, is refused.
    requests = ConfigurationChangeRequest.objects.count()
    for order in (OWN[:3], [*OWN, "closing"], [*OWN[:3], "own-1"]):
        refused = review(browser, store, order)
        assert refused.status_code == 400
        assert "isn't complete" in refused.json()["refusal"]["message"]
    assert b"already in this order" in review(browser, store, BUILT_IN).content
    late = review(browser, store, OWN, base_digest="0" * 64)
    assert late.status_code == 409
    # A reload loses the new order, so copy it first; a Delete has nothing typed.
    assert "copy what you want to keep first" in late.json()["refusal"]["fix"]
    old = {"page": "own_1", "base_digest": "0" * 64}
    late = own_change(browser, store, "rename", title="Our hall", **old)
    assert "copy what you want to keep first" in late.json()["refusal"]["fix"]
    late = own_change(browser, store, "delete", **old)
    assert late.json()["refusal"]["fix"].startswith("Nothing was saved this time.")
    assert review(browser, store, OWN, titles="x").status_code == 400
    assert ConfigurationChangeRequest.objects.count() == requests

    preview = review(browser, store, OWN)
    names = re.findall(r"<li>([^<]+?) *<", preview.content.decode())
    assert [name.strip() for name in names[7:10]] == [
        "Welcome",
        "Closing page",
        "Family information and people",
    ]
    response = confirm(browser, preview)
    apply(store, response)
    status = browser.get(response["Location"]).content.decode()
    assert f'<a href="{catalog_url(tab="form")}">' in status
    assert values_of(row) == before | {KEY: {"order": OWN}}
    assert page_order(values_of(row)) == tuple(OWN)
    assert definition_digest(values_of(row)) != digest
    pages, text = listed(browser)
    assert pages == ["welcome", *OWN, "review", "thank_you"]
    assert "data-page-position" in text

    preview = review(browser, store, BUILT_IN)
    apply(store, confirm(browser, preview))
    assert values_of(row) == before
    assert definition_digest(before) == digest

    go_live(row)
    assert values_of(row) == before and row.structural_locked
    preview = review(browser, store, OWN)
    assert b"keeps the pages it has" in preview.content
    apply(store, confirm(browser, preview))
    assert page_order(values_of(row)) == tuple(OWN)

    # A review signed before the end is refused after it, as is a new one.
    signed = review(browser, store, BUILT_IN)
    close_campaign(row, uuid4())
    assert confirm(browser, signed).status_code == 409
    late = review(browser, store, BUILT_IN)
    assert late.status_code == 409 and b"can no longer change" in late.content
    late = browser.get(ADD)
    assert late.status_code == 409 and b"can no longer change" in late.content
    assert late.json()["refusal"]["link"]["label"] == "Pages and emails"
    assert "Reload" not in late.json()["refusal"]["fix"]
    late = new_page(browser, store, "A", "<p>Words.</p>")
    assert late.status_code == 409 and b"can no longer change" in late.content
    assert "Your title and text stay here" in late.json()["refusal"]["fix"]
    pages, text = listed(browser)
    assert pages == ["welcome", *OWN, "review", "thank_you"]
    assert "The campaign has ended" in text
    assert "data-page-position" not in text and "data-own-page" not in text


def test_a_new_page_written_against_an_old_version_keeps_its_text(auth_service, google):
    """No refusal of it asks for a reload, which would lose the text (#1063)."""
    store = auth_service.store
    _row, browser = every_page(store)
    old = store.active().digest
    signed = new_page(browser, store, "Our hall", "<p>It opens in spring.</p>")
    apply(store, confirm(browser, review(browser, store, OWN)))
    late = new_page(browser, store, "Our hall", "<p>Words.</p>", base_digest=old)
    applied = confirm(browser, signed, ADD)
    for answer, words in ((late, "title and text stay here"), (applied, "Review")):
        assert answer.status_code == 409
        refusal = answer.json()["refusal"]
        assert words in refusal["fix"] and "Reload" not in refusal["fix"]
        assert refusal["link"] is None


def own_change(browser, store, change, **fields):
    """Post one own page's Add, Rename or Delete for its review."""
    data = {
        "action": "preview",
        "change": change,
        "base_digest": store.active().digest,
    }
    return post(browser, PATH, data | fields)


def own_texts(store):
    """The own pages' texts in the configuration, by their slots."""
    rows = store.active().document()["sections"].get("content", [])
    found = {row["values"]["slot"]: row["values"]["html"] for row in rows}
    return {slot: html for slot, html in found.items() if slot.startswith("own_")}


def test_own_pages_from_the_list_while_the_campaign_is_live(auth_service, google):
    """Added with its text, renamed, edited and deleted, each through its review.
    The server gives the ID, and never one twice; a refusal saves nothing."""
    store = auth_service.store
    row, browser = every_page(store)
    go_live(row)
    requests = ConfigurationChangeRequest.objects.count()

    # Refused on the page itself, which keeps what was typed.
    page = browser.get(ADD)
    assert page.status_code == 200 and b"data-content-editor" in page.content
    assert b'data-editor-tool="part-' not in page.content
    for title, html, words in (
        ("", "<p>Come.</p>", "Type a title."),
        ("welcome", "<p>Come.</p>", "Another page has this title"),
        ("Our hall", " ", "Every Family has to open this page"),
        ("Our hall", "<p>{{ part.system }}</p>", "can&#x27;t be used in"),
    ):
        refused = new_page(browser, store, title, html)
        assert refused.status_code == 400
        text = refused.content.decode()
        assert 'id="own-page-add-form"' in text and "data-error-summary" in text
        assert words in text
    # No request names an ID, none goes without its fields or at an older version,
    # and the list's address adds nothing.
    text = "<h2>Come</h2><p>Now</p>"
    assert new_page(browser, store, "Our hall", text, page="own_7").status_code == 400
    bare = {"action": "preview", "base_digest": store.active().digest}
    assert post(browser, ADD, bare).status_code == 400
    late = new_page(browser, store, "Our hall", text, base_digest="0" * 64)
    assert late.status_code == 409
    for name in ("add", "clear"):
        assert own_change(browser, store, name).status_code == 400

    preview = new_page(browser, store, " Our hall ", text)
    assert b"one more press of Next" in preview.content and b"Now" in preview.content
    assert b'data-review-return-focus="content-page-own_1"' in preview.content
    assert ConfigurationChangeRequest.objects.count() == requests
    # A review of the page is no review of the list.
    assert confirm(browser, preview).status_code == 400
    apply(store, confirm(browser, preview, ADD))
    assert own_pages(values_of(row)) == {"own_1": "Our hall"}
    assert own_texts(store) == {"own_1": text}
    pages, text = listed(browser)
    assert pages == ["welcome", *BUILT_IN, "own_1", "review", "thank_you"]
    assert (
        "1 of 5 pages of your own." in text and 'aria-label="Rename Our hall"' in text
    )

    # Its text has the editor of the others, without a default to start from.
    editor = reverse("admin:content_edit", args=["page", "own_1"])
    text = browser.get(editor).content.decode()
    assert "Our hall" in text and "?start=default" not in text
    assert browser.get(f"{editor}?start=default").status_code == 404

    assert (
        own_change(browser, store, "rename", page="own_2", title="A").status_code == 400
    )
    same = own_change(browser, store, "rename", page="own_1", title="Our hall")
    assert b"already has this title" in same.content
    preview = own_change(browser, store, "rename", page="own_1", title="Our new hall")
    apply(store, confirm(browser, preview))
    assert own_pages(values_of(row)) == {"own_1": "Our new hall"}

    preview = own_change(browser, store, "delete", page="own_1")
    assert 'data-pk-confirm="destructive"' in preview.content.decode()
    apply(store, confirm(browser, preview))
    assert own_pages(values_of(row)) == {} and own_texts(store) == {}
    preview = new_page(browser, store, "Our hall", "<p>Again.</p>")
    apply(store, confirm(browser, preview, ADD))
    assert list(own_pages(values_of(row))) == ["own_2"]

    # Five is the most, also for a request that passes the button by.
    for title in ("A", "B", "C", "D"):
        last = new_page(browser, store, title, "<p>Words.</p>")
        apply(store, confirm(browser, last, ADD))
    assert "which is the most" in listed(browser)[1]
    for full in (new_page(browser, store, "E", "<p>Words.</p>"), browser.get(ADD)):
        assert full.status_code == 400 and b"5 is the most" in full.content


def test_a_deleted_closing_never_comes_back(auth_service, google):
    """Its text goes with it, and then nothing offers it: no row, no line, no editor
    and no default text, also after the others are moved to the usual order. Its
    name is free for an own page."""
    store = auth_service.store
    row, browser = every_page(store)
    apply(store, confirm(browser, review(browser, store, OWN)))
    go_live(row)
    assert "closing" in values_of(row)["content_versions"]
    editor = reverse("admin:content_edit", args=["page", "closing"])

    # Its editor doesn't empty it: a page is deleted in the list.
    base = {"action": "preview", "base_digest": store.active().digest}
    for fields in ({"html": "<p> </p>"}, {"clear": "on"}):
        assert post(browser, editor, base | fields).status_code == 400
    taken = new_page(browser, store, "Closing", "<p>Bye.</p>")
    assert b"Another page has this title" in taken.content

    preview = own_change(browser, store, "delete", page="closing")
    text = preview.content.decode()
    assert 'data-pk-confirm="destructive"' in text and "Protect the earth" in text
    assert "A deleted page cannot be restored." in text and "default text" not in text
    assert text.count("<li>Closing page</li>") == 1
    apply(store, confirm(browser, preview))
    assert "closing" not in values_of(row)["content_versions"]
    assert values_of(row)[KEY] == {"order": OWN}
    pages, text = listed(browser)
    assert pages == ["welcome", *OWN[1:], "review", "thank_you"]
    assert "Closing" not in text and "Switched off" not in text
    # The settings that ask for a page are locked, and its row says so.
    assert "which can&#x27;t change once the campaign" in text
    for address in (editor, f"{editor}?start=default"):
        assert browser.get(address).status_code == 404

    # It is no longer there to delete or to move; a required page never is.
    for page in ("closing", "people", "welcome"):
        gone = own_change(browser, store, "delete", page=page)
        assert gone.status_code == 400 and b"no longer there" in gone.content
    assert review(browser, store, OWN).status_code == 400
    moved = review(browser, store, ["financial", "people", "additional"])
    apply(store, confirm(browser, moved))
    assert values_of(row)[KEY]["order"] == [
        "closing",
        "financial",
        "people",
        "additional",
    ]
    usual = ["people", "financial", "additional"]
    moved = review(browser, store, usual)
    assert b"switched off now" not in moved.content
    apply(store, confirm(browser, moved))
    assert KEY not in values_of(row) and listed(browser)[0][1:4] == usual
    added = new_page(browser, store, "Closing", "<p>Bye.</p>")
    apply(store, confirm(browser, added, ADD))
    assert listed(browser)[0][1:5] == [*usual, "own_1"]


def test_the_usual_order_names_a_switched_off_page_that_it_moves(auth_service, google):
    """Additional information keeps its place until every page goes to its own."""
    store = auth_service.store
    row, browser = every_page(store)
    apply(store, confirm(browser, review(browser, store, OWN[::-1])))
    patch = {
        "operation": "update",
        "section": "campaigns",
        "id": str(row.pk),
        "values": {"additional_information": False},
    }
    assert change(store, store.active(), uuid4(), [patch]).state == "applied"
    assert "Switched off in Campaign settings" in listed(browser)[1]
    kept = review(browser, store, ["people", "closing", "financial"])
    assert b"switched off now" not in kept.content
    usual = review(browser, store, BUILT_IN[:3])
    assert b"Additional information is switched off now; it goes back" in usual.content
