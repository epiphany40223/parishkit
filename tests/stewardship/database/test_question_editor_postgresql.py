"""The parish's own questions (#1063) from Pages and emails, by the installer.

An Administrator adds, changes, moves and deletes them, a Family answers, and go-live
locks them. ``test_family_questions_postgresql.py`` has the stored rule and the Submits,
and ``../test_question_screens.py`` what each posted field does.
"""

import re

import pytest
from django.urls import reverse

from parishkit.stewardship.campaigns.family_pages import KEY, QUESTIONS

from ..family_pages_cases import asked, choice, tick, written
from ..test_question_screens import draw
from .auth_builders import signed_in
from .test_campaign_views_postgresql import apply
from .test_family_questions_postgresql import answered
from .test_page_boxes_postgresql import saved, text_of, with_text
from .test_page_order_postgresql import (
    ADD,
    confirm,
    every_page,
    go_live,
    listed,
    new_page,
    own_change,
    review,
    values_of,
)
from .test_stale_submit_postgresql import Device

pytestmark = pytest.mark.django_db(transaction=True)

NEW = {"q1-words": "I want a visit", "q1-kind": "tick"}


def ask(browser, store, row, change=None, *, spare=(), order=None):
    """Post the tab's Save as the page draws it, with this ``change`` of the
    questions' fields, and the pages in ``order``."""
    text = listed(browser)[1]
    pages = re.findall(r'name="page" value="(\w+)" data-change-setting', text)
    boxes = re.findall(r'name="box_offered" value="(\w+)"', text)
    data = draw(values_of(row), spare)
    for name, value in (change or {}).items():
        data.setlist(name, value if isinstance(value, list) else [value])
    fields = dict(data.lists()) | {"box_offered": boxes, "box": boxes}
    fields["attend_page"] = "welcome"
    return review(browser, store, order or pages, **fields)


def test_an_administrator_asks_and_a_family_answers(response_service, google):
    """The whole way: a question of each kind in one save, the form that asks them, the
    answers stored, and the public Privacy policy, which says so."""
    harness = response_service
    store, row = harness.service.store, harness.campaign
    browser, _ = signed_in()
    privacy = reverse("public:privacy")
    own = b"questions of the parish"
    assert own not in browser.get(privacy).content
    preview = ask(
        browser,
        store,
        row,
        NEW
        | {"q2-kind": "choice", "q2-c1": "By car", "q2-c2": "On foot"}
        | {"q2-mandatory": "on", "q3-kind": "text"},
        spare=["", "How do you come?", "What should we ask?"],
    )
    answer = preview.content.decode()
    assert "Save the questions?" in answer and "By car" in answer
    assert "New on “Welcome”: “How do you come?”." in answer
    saved(browser, store, preview)
    ways = [{"id": 1, "words": "By car"}, {"id": 2, "words": "On foot"}]
    how = choice(2, words="How do you come?", choices=ways, mandatory=True)
    assert values_of(row)[QUESTIONS] == asked(tick(1), how, written(3))
    assert own in browser.get(privacy).content

    form = Device.open(harness).form
    assert [one["words"] for one in form["questions"]] == [
        *("I want a visit", "How do you come?", "What should we ask?")
    ]
    given = {"1": True, "2": 2, "3": "A ride"}
    response = answered(harness, given)
    response.refresh_from_db()
    assert response.answers["questions"] == given


def test_a_question_that_leaves_a_page_leaves_its_text(auth_service, google):
    """Two pages and "cannot attend Mass" in one save with a new order; each text loses
    only what left it, and the campaign refers to both new ones."""
    store = auth_service.store
    row, browser = every_page(store)
    saved(browser, store, ask(browser, store, row, NEW | {"q1-page": "census"}))
    move = {"q2-kind": "text", "q2-words": "What should we ask?"}
    saved(browser, store, ask(browser, store, row, move))
    placed = "<p>a</p><p>{{{{ part.question_{} }}}}</p><p>b</p>"
    with_text(store, row, placed.format(1), "a\n\nb", "census")
    with_text(store, row, placed.format(2), "a\n\nb")
    editor = browser.get(reverse("admin:content_edit", args=["page", "census"]))
    assert "Form part: “I want a visit”" in editor.content.decode()
    before = values_of(row)["content_versions"]

    order = ["people", "closing", "financial", "additional"]
    change = {"q1-page": "additional", "question_drop": ["2"]}
    preview = ask(browser, store, row, change, order=order)
    answer = preview.content.decode()
    assert "Save your changes?" in answer
    assert "taken out of the text of “Family information”" in answer
    assert "taken out of the text of “Welcome”" in answer
    saved(browser, store, preview)
    values = values_of(row)
    assert values[QUESTIONS] == asked(tick(1, "additional"), last=2)
    assert values[KEY] == {"order": order}
    rows = store.active().document()["sections"]["content"]
    for slot in ("census", "welcome"):
        assert text_of(store, slot)[0] == "<p>a</p><p>b</p>"
        version = values["content_versions"][slot]
        assert version != before[slot] and version in {one["id"] for one in rows}
    # The next question never takes the deleted one's ID.
    more = {"q3-kind": "tick", "q3-words": "Another"}
    saved(browser, store, ask(browser, store, row, more))
    assert [one["id"] for one in values_of(row)[QUESTIONS]["questions"]] == [1, 3]


def test_what_cannot_be_saved_is_said_and_nothing_changes(auth_service, google):
    """Words are refused at their fields, by the form's ids; the rest in a sentence."""
    store = auth_service.store
    row, browser = every_page(store)
    digest = store.active().digest
    refused = ask(browser, store, row, spare=["How?"], change={"q1-c1": ""})
    assert refused.status_code == 400
    text = refused.content.decode()
    assert 'id="page-order-form"' in text and 'href="#q1-c1"' in text
    assert re.search(r'id="q1-choices_error"[^>]*><li>Type at least two', text)
    same = ask(browser, store, row)
    assert same.status_code == 400
    assert b"boxes and questions are as saved" in same.content
    unknown = ask(browser, store, row, {"q7-words": "x"})
    assert unknown.status_code == 400
    assert store.active().digest == digest


def test_the_page_of_a_question_stays(auth_service, google):
    """Neither an own page nor Closing goes while it holds one."""
    store = auth_service.store
    row, browser = every_page(store)
    apply(store, confirm(browser, new_page(browser, store, "Hall", "<p>Hi</p>"), ADD))
    for page in ("own_1", "closing"):
        number = (values_of(row).get(QUESTIONS) or {"last_id": 0})["last_id"] + 1
        change = {f"q{number}-words": "Why?", f"q{number}-kind": "text"}
        change[f"q{number}-page"] = page
        saved(browser, store, ask(browser, store, row, change))
        kept = own_change(browser, store, "delete", page=page)
        assert kept.status_code == 400
        assert "“Why?” is on this page" in kept.json()["refusal"]["fix"]
        assert f'id="own-page-delete-{page}"' not in listed(browser)[1]
    # Moved away in one save, both pages can go.
    away = {"q1-page": "welcome", "q2-page": "welcome"}
    saved(browser, store, ask(browser, store, row, away))
    saved(browser, store, own_change(browser, store, "delete", page="own_1"))


def test_go_live_locks_the_questions_and_not_the_pages(auth_service, google):
    """They show with the reason; a request for them is refused; the order moves."""
    store = auth_service.store
    row, browser = every_page(store)
    saved(browser, store, ask(browser, store, row, NEW))
    late = ask(browser, store, row, {"q1-words": "Later"})
    go_live(row)
    text = listed(browser)[1]
    assert "These questions can't change once" in text
    assert "I want a visit" in text and 'name="question"' not in text
    pages = re.findall(r'name="page" value="(\w+)" data-change-setting', text)
    fields = dict(draw(values_of(row)).lists()) | {"q1-words": ["Later"]}
    refused = review(browser, store, pages, **fields)
    assert refused.status_code == 409
    assert "can't change once" in refused.json()["refusal"]["message"]
    assert confirm(browser, late).status_code in {400, 409}
    saved(browser, store, review(browser, store, pages[::-1]))
    assert values_of(row)[QUESTIONS] == asked(tick(1))


def test_the_tab_draws_the_fields_that_these_tests_post(auth_service, google):
    """``draw`` has the names of the spare row, and the empty list says what a
    question can be."""
    store = auth_service.store
    row, browser = every_page(store)
    text = listed(browser)[1]
    assert "You have no questions of your own yet." in text
    names = set(re.findall(r'name="(q1-[\w-]+)"', text))
    assert names == {name for name in draw(values_of(row)) if name[:2] == "q1"} | {
        "q1-mandatory"
    }
