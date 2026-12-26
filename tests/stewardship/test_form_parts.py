"""Form parts in a Family page's text (#1063) on the Admin pages, without a database.

What the form makes of one is in ``test_own_pages.py``, and the editor's block in
``browser/test_editor_form_parts.py``.
"""

from uuid import uuid4

import pytest
from django.contrib.staticfiles import finders

from parishkit.stewardship.accounts.content_editor import editor_tools
from parishkit.stewardship.accounts.content_forms import (
    ContentForm,
    sample_render,
    stale_markup,
)
from parishkit.stewardship.accounts.form_parts import page_parts
from parishkit.stewardship.campaigns.family_pages import PARTS
from parishkit.stewardship.web.content import prepare_content

from . import campaign_factory
from .content_factory import content

PLEDGE = "<p>{{ part.system }}</p>"


def edited(html, kind="page", slot="financial", **more):
    """The content editor's form for one text."""
    data = {"base_digest": "0" * 64, "html": html, "subject": "Hi"} | more
    return ContentForm(data, kind=kind, slot=slot)


@pytest.mark.parametrize(
    ("html", "slot", "kind", "words"),
    [
        (PLEDGE * 2, "financial", "page", "more than once"),
        (f"<ul><li>{PLEDGE}</li></ul>", "financial", "page", "alone in a paragraph"),
        ("<p>Here: {{ part.system }}</p>", "census", "page", "alone in a paragraph"),
        ("<p>{{ part.mass }}</p>", "financial", "page", "can't be used in this text"),
        (PLEDGE, "own_1", "page", "can't be used in this text"),
        (PLEDGE, "closing", "page", "can't be used in this text"),
        (PLEDGE, "confirmation", "email", "can't be used in this text"),
        ("<p>{{ part.pledge }}</p>", "financial", "page", "isn't a form part"),
    ],
)
def test_a_form_part_out_of_place_is_refused_in_words(html, slot, kind, words):
    """Unknown, doubled, another page's, or beside something else."""
    form = edited(html, kind, slot)
    assert not form.is_valid()
    assert any(words in message for message in form.errors["html"])


def test_the_editor_saves_a_pages_own_part():
    """With words or alone, since the page has more than its text."""
    for slot, parts in PARTS.items():
        for part in parts:
            form = edited(f"<p>a</p><p>{{{{ part.{part} }}}}</p>", slot=slot)
            assert form.is_valid(), form.errors
    assert edited(PLEDGE).is_valid()


def test_each_part_has_a_picture_and_a_tool_on_its_page():
    """The same picture in the editor and in a sample."""
    for slot, parts in PARTS.items():
        assert {part.name for part in page_parts(slot)} == parts
        assert editor_tools("page", slot).parts == page_parts(slot)
        for part in page_parts(slot):
            assert finders.find(f"stewardship/form-parts/{part.file}.svg")
    assert editor_tools("page", "own_1").parts == ()
    assert editor_tools("email", "confirmation").parts == ()


def test_a_sample_draws_a_part_where_it_stands_or_after_the_text():
    """And no value can name one: the text is cut before it is filled in."""

    def html(text, slot="financial", parish="Sample Parish"):
        """One sample's HTML."""
        value = content(str(uuid4()), slot=slot, html=text)["values"]
        return sample_render(
            value | {"text": prepare_content(text).text},
            parish={"name": parish},
            campaign=campaign_factory.campaign()["values"],
            mark=True,
        )

    placed = html(f"<p>a</p>{PLEDGE}<p>b</p>")
    assert placed["html"].index("pledge.svg") < placed["html"].index("<p>b</p>")
    assert 'alt="Form part: your pledge"' in placed["html"]
    assert "a" in placed["text"] and "part" not in placed["text"]
    after = html("<p>a</p><p>b</p>")["html"]
    assert after.startswith("<p>a</p><p>b</p><p><img ")
    assert html("<p>a</p>", slot="closing")["html"] == "<p>a</p>"
    named = html("<p>{{ parish_name }}</p>", parish="{{ part.system }}")["html"]
    assert "{{ part.system }}" in named and named.count("<img ") == 1


def test_a_text_with_a_part_that_needs_cleaning_is_marked():
    """Markup that a release no longer allows, beside a part: the list of texts
    marks it to be saved again."""
    saved = content(str(uuid4()), slot="census", html="<p>a</p>")["values"]
    assert stale_markup(saved | {"html": f"<p style='x'>a</p>{PLEDGE}"}) is not None
