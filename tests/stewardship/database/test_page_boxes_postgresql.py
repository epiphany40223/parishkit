"""The Family form's "cannot" boxes (#1063) from Pages and emails, by the installer.

Their switches and the page of "cannot attend Mass" on a draft, what goes with a
deleted page, and the lock at go-live. ``test_family_design_postgresql.py`` has the
stored rule and the Submits.
"""

from uuid import uuid4

import pytest
from django.urls import reverse

from parishkit.stewardship.accounts import campaign_views
from parishkit.stewardship.accounts.campaign_forms import (
    FINANCIAL_REQUIRED,
    initial_fields,
)
from parishkit.stewardship.campaigns.family_pages import BOXES, BUILT_IN, KEY

from ..test_campaign_forms import form_for
from .campaign_builders import change
from .test_campaign_views_postgresql import apply, fields, post, url
from .test_page_order_postgresql import (
    ADD,
    OWN,
    confirm,
    every_page,
    go_live,
    listed,
    new_page,
    own_change,
    own_texts,
    review,
    values_of,
)
from .test_parish_views_postgresql import token

pytestmark = pytest.mark.django_db(transaction=True)

MASS = "<p>{{ part.mass }}</p>"
# The form has no Ministry pages here.
ASKED = ["cannot_attend", "cannot_give"]


def boxes(browser, store, *on, order=BUILT_IN, page="welcome"):
    """Post the tab's Save with these boxes ticked."""
    fields = {"box_offered": ASKED, "box": list(on)} | (
        {"attend_page": page} if "cannot_attend" in on else {}
    )
    return review(browser, store, order, **fields)


def saved(browser, store, preview):
    """Apply a review, through the installer."""
    assert preview.status_code == 200, preview.content
    apply(store, confirm(browser, preview))


def text_of(store, slot):
    """One page's stored text and its plain text."""
    rows = store.active().document()["sections"]["content"]
    [found] = [row["values"] for row in rows if row["values"]["slot"] == slot]
    return found["html"], found["text"]


def with_text(store, row, html, text, slot="welcome"):
    """Give a page its first text."""
    record = {
        "id": str(uuid4()),
        "values": {
            "campaign_id": str(row.pk),
            "kind": "page",
            "slot": slot,
            "subject": None,
            "html": html,
            "text": text,
        },
    }
    versions = values_of(row)["content_versions"] | {slot: record["id"]}
    patch = [
        {"operation": "add", "section": "content", **record},
        {
            "operation": "update",
            "section": "campaigns",
            "id": str(row.pk),
            "values": {"content_versions": versions},
        },
    ]
    assert change(store, store.active(), uuid4(), patch).state == "applied"


def test_the_boxes_and_the_order_are_one_change(auth_service, google):
    """A move takes the box's place out of the text it leaves, in the same save, and
    the usual state is stored as no value again."""
    store = auth_service.store
    row, browser = every_page(store)
    before = values_of(row)
    with_text(store, row, f"<p>Hello</p>{MASS}<p>there</p>", "Hello\n\nthere")
    text = listed(browser)[1]
    assert "Cannot contribute financially" in text
    assert "Cannot participate in Ministries" not in text

    same = boxes(browser, store, *ASKED)
    assert same.status_code == 400 and b"questions are as saved" in same.content
    preview = boxes(browser, store, "cannot_attend", order=OWN, page="census")
    answer = preview.content.decode()
    assert "Save the order and the boxes?" in answer
    assert "goes from “Welcome” to “Family information”" in answer
    assert "taken out of the text of “Welcome”" in answer
    saved(browser, store, preview)
    values = values_of(row)
    assert values[KEY] == {"order": OWN}
    assert values[BOXES] == {"off": ["cannot_give"], "attend_page": "census"}
    assert text_of(store, "welcome")[0] == "<p>Hello</p><p>there</p>"
    assert "part" not in text_of(store, "welcome")[1]
    assert values["content_versions"]["welcome"] in {
        each["id"] for each in store.active().document()["sections"]["content"]
    }

    # The boxes alone leave the order, and what the review compares, alone.
    preview = boxes(browser, store, *ASKED, order=OWN)
    assert "Save the boxes?" in preview.content.decode()
    assert b"page-order-compare" not in preview.content
    saved(browser, store, preview)
    assert BOXES not in values_of(row) and values_of(row)[KEY] == {"order": OWN}
    saved(browser, store, review(browser, store, BUILT_IN))
    assert KEY not in values_of(row)
    assert values_of(row).keys() == before.keys()


def test_switching_off_changes_no_text(auth_service, google):
    """The place stays in the text, whose editor still saves, and is there again."""
    store = auth_service.store
    row, browser = every_page(store)
    html = f"<p>Hello</p>{MASS}<p>there</p>"
    with_text(store, row, html, "Hello\n\nthere")
    saved(browser, store, boxes(browser, store, "cannot_give"))
    assert values_of(row)[BOXES] == {"off": ["cannot_attend"], "attend_page": "welcome"}
    assert text_of(store, "welcome")[0] == html
    editor = browser.get(reverse("admin:content_edit", args=["page", "welcome"]))
    assert b"which is switched off" in editor.content
    saved(browser, store, boxes(browser, store, *ASKED))
    assert BOXES not in values_of(row) and text_of(store, "welcome")[0] == html


def settings_with(store, row, **fields):
    """Save Campaign settings with these fields changed, by the page's own form, whose
    script empties the pledge's settings with their module."""
    before = values_of(row)
    if fields.get("financial_enabled") is False:
        fields |= dict.fromkeys(FINANCIAL_REQUIRED, "")
    form = form_for(initial_fields(before, digest="a" * 64) | fields, previous=before)
    assert form.is_valid(), form.errors
    patch = {
        "operation": "update",
        "section": "campaigns",
        "id": str(row.pk),
        "values": form.values(),
    }
    assert change(store, store.active(), uuid4(), [patch]).state == "applied"


@pytest.mark.parametrize("moved", [True, False])
@pytest.mark.parametrize(
    ("slot", "setting", "name"),
    [
        ("census", "census", "Family information"),
        ("financial", "financial_enabled", "Financial stewardship"),
        ("additional", "additional_information", "Additional information"),
    ],
)
def test_a_box_comes_back_after_its_page_was_switched_off(
    auth_service, google, monkeypatch, slot, setting, name, moved
):
    """Its text, with the place of the box, stays when Campaign settings takes the page
    out. The box can still be switched on, on another page (``moved``): the place then
    goes out of that text. When the page comes back, the campaign refers to its text
    again, as it is then, and the box stays as it was (#4191)."""
    store = auth_service.store
    row, browser = every_page(store)
    first, key = values_of(row), {"census": "people"}.get(slot, slot)
    html = f"<p>Hello</p>{MASS}<p>there</p>"
    with_text(store, row, "<p>Hello</p><p>there</p>", "Hello\n\nthere", slot)
    saved(browser, store, boxes(browser, store, *ASKED, page=slot))
    placed = store.active().document()["sections"]["content"]
    [text] = [each for each in placed if each["values"]["slot"] == slot]
    editor = {"html": html, "text": "Hello\n\n{{ part.mass }}\n\nthere"}
    fresh = {**text, "id": str(uuid4()), "values": text["values"] | editor}
    versions = values_of(row)["content_versions"] | {slot: fresh["id"]}
    patch = [
        {"operation": "remove", "section": "content", "id": text["id"]},
        {"operation": "add", "section": "content", **fresh},
        {
            "operation": "update",
            "section": "campaigns",
            "id": str(row.pk),
            "values": {"content_versions": versions},
        },
    ]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    saved(browser, store, boxes(browser, store, "cannot_give"))

    settings_with(store, row, **{setting: False})
    assert slot not in values_of(row)["content_versions"]
    assert text_of(store, slot)[0] == html
    if moved:
        asked = ["cannot_attend"] if slot == "financial" else ASKED
        left = [page for page in BUILT_IN if page != key]
        preview = review(
            browser, store, left, box_offered=asked, box=asked, attend_page="welcome"
        )
        answer = preview.content.decode()
        assert f"“{name}”, a page that is not in the form now" in answer
        saved(browser, store, preview)
        assert BOXES not in values_of(row)
        assert slot not in values_of(row)["content_versions"]
        html = "<p>Hello</p><p>there</p>"
    assert text_of(store, slot)[0] == html
    kept = values_of(row).get(BOXES)
    # The site has no ParishSoft data here, which would name the funds.
    monkeypatch.setattr(
        campaign_views, "_catalog", lambda *_: ([], [("1", "One"), ("2", "Two")])
    )
    data = fields(store, row) | fields(store, row, **initial_fields(first, digest=""))
    data["base_digest"] = store.active().digest
    back = post(browser, url(row), data)
    assert b"saved text again" in back.content, back.content
    apply(store, post(browser, url(row), {"action": "confirm", "preview": token(back)}))
    assert key in listed(browser)[0]
    assert values_of(row).get(BOXES) == kept and text_of(store, slot)[0] == html
    assert values_of(row)["content_versions"][slot] in {
        each["id"] for each in store.active().document()["sections"]["content"]
    }


def test_the_page_of_the_box_cannot_be_deleted(auth_service, google):
    """Refused with what to do. Once the box is off its page goes, and the box is back
    on Welcome; no page that isn't there, and no request without words, is taken."""
    store = auth_service.store
    row, browser = every_page(store)
    added = new_page(browser, store, "Our hall", "<p>Come.</p>")
    apply(store, confirm(browser, added, ADD))
    order = [*BUILT_IN, "own_1"]
    for wrong in ("own_2", "ministry", "review"):
        refused = boxes(browser, store, *ASKED, order=order, page=wrong)
        assert refused.status_code == 400
        assert "can't be on that page" in refused.json()["refusal"]["message"]
    for page in ("own_1", "closing"):
        saved(browser, store, boxes(browser, store, *ASKED, order=order, page=page))
        kept = own_change(browser, store, "delete", page=page)
        assert kept.status_code == 400
        assert "choose another page for that box" in kept.json()["refusal"]["fix"]
        text = listed(browser)[1]
        assert f'id="own-page-delete-{page}"' not in text
    # Off, on Closing: the page goes, and the box's place with it.
    saved(browser, store, boxes(browser, store, "cannot_give", order=order))
    assert values_of(row)[BOXES]["attend_page"] == "closing"
    saved(browser, store, own_change(browser, store, "delete", page="closing"))
    assert values_of(row)[BOXES] == {"off": ["cannot_attend"], "attend_page": "welcome"}
    assert "closing" not in values_of(row)["content_versions"]


def test_go_live_locks_the_boxes_and_not_the_pages(auth_service, google):
    """Greyed with the reason. A request for them is refused; the order still moves,
    and an own page goes while the box on it is off, whose value then stays."""
    store = auth_service.store
    row, browser = every_page(store)
    added = new_page(browser, store, "Our hall", "<p>Come.</p>")
    apply(store, confirm(browser, added, ADD))
    order = [*BUILT_IN, "own_1"]
    saved(browser, store, boxes(browser, store, *ASKED, order=order, page="own_1"))
    saved(browser, store, boxes(browser, store, "cannot_give", order=order))
    held = {"off": ["cannot_attend"], "attend_page": "own_1"}
    assert values_of(row)[BOXES] == held
    go_live(row)
    text = listed(browser)[1]
    assert "These boxes can&#x27;t change once" in text or (
        "These boxes can't change once" in text
    )
    assert 'name="box_offered"' not in text
    late = boxes(browser, store, *ASKED, order=order)
    assert late.status_code == 409
    assert "These boxes can't change" in late.json()["refusal"]["message"]
    moved = ["own_1", *BUILT_IN]
    saved(browser, store, review(browser, store, moved))
    assert values_of(row)[KEY]["order"] == moved
    saved(browser, store, own_change(browser, store, "delete", page="own_1"))
    assert own_texts(store) == {} and values_of(row)[BOXES] == held
    assert listed(browser)[0] == ["welcome", *BUILT_IN, "review", "thank_you"]
