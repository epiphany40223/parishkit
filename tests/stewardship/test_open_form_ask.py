"""The question before Open form ends an unsent form (#4353), as drawn.

What the tabs say to each other, and when the question is asked, are in
``browser/test_open_form_ask.py``.
"""

import re

import pytest
from django.template.loader import render_to_string

from .test_family_shell import ASSISTED_SCRIPT
from .test_stewardship_accent import STATIC, read

TEMPLATES = STATIC.parents[1] / "templates/stewardship"
DIALOG = '{% include "stewardship/open-form-ask.html" %}'
SCRIPT = "{% static 'stewardship/open-form-ask-v1.js' %}"
FIELDS = "stewardship/timeline-family-fields.html"
# The pages that draw an Open form button, each with the template that has it.
PAGES = {
    "directory.html": "directory.html",
    "timeline.html": "timeline-panel.html",
    "user-timeline.html": "user-timeline.html",
}


def test_the_dialog_is_the_shared_one_with_the_agreed_words():
    """It says what is lost, posts nothing, and names no Family."""
    html = render_to_string("stewardship/open-form-ask.html")
    assert html.count("<dialog") == 1 and 'id="open-form-ask"' in html
    assert ">Open this form?</h2>" in html
    assert (
        "A form that isn't finished is open in another tab. Opening this one "
        "ends it, and answers not yet submitted there are lost.</p>"
    ) in html
    buttons = re.findall(r"<button[^>]*>([^<]*)</button>", html)
    assert buttons == ["Open this form", "Cancel"]
    assert "<form" not in html and "data-pk-confirm" not in html


@pytest.mark.parametrize("page", PAGES)
def test_each_page_that_offers_open_form_can_ask(page):
    """Its page has the dialog and the script, once each."""
    holder = read(TEMPLATES / PAGES[page])
    assert "data-open-form " in holder or FIELDS in holder
    text = read(TEMPLATES / page)
    assert text.count(DIALOG) == text.count(SCRIPT) == 1


def test_no_other_template_offers_open_form():
    """A new place for the button has to be able to ask too."""
    offering = {
        path.name
        for path in TEMPLATES.rglob("*.html")
        if "data-open-form " in (text := read(path)) or f'include "{FIELDS}"' in text
    }
    assert offering == {*PAGES.values(), "timeline-family-fields.html"}


def test_only_agreed_words_pass_between_the_tabs():
    """The two scripts send a fixed word each time, never a value."""
    said = {
        name: set(re.findall(r"postMessage\(([^)]*)\)", read(STATIC / name)))
        for name in (ASSISTED_SCRIPT.split("/")[-1], "open-form-ask-v1.js")
    }
    assert said == {
        "family-assisted-v1.js": {'"unsent"', '"opened"', '"sent"'},
        "open-form-ask-v1.js": {'"ask"'},
    }
