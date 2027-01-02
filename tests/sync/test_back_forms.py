"""After the browser's Back, a form starts from what is saved (UI-R-027, #4510).

A browser may put typed, chosen and ticked values back into a page that it
loads anew, by a field's place: a tick then lands on another row, and an older
choice stands ready to replace a newer one. Every form of Sync's that posts
therefore says ``autocomplete="off"`` on its tag, outside any condition. There
are no exceptions. These tests read every template;
``browser/test_back_forms_browser.py`` presses Back.
"""

import re
from pathlib import Path

import pytest

SOURCE = Path(__file__).parents[2] / "src/parishkit/sync"
MARK = 'autocomplete="off"'
COMMENT = re.compile(r"\{% comment\b.*?\{% endcomment %\}|\{#.*?#\}", re.S)
# A tag up to its own ">": one inside a template tag or a value isn't it.
CODE = r"\{%.*?%\}|\{\{.*?\}\}"
TAG = re.compile(
    rf'<(form|input|select|textarea)\b((?:{CODE}|"(?:{CODE}|[^"])*"|[^>"])*)>',
    re.S | re.I,
)
# What isn't always drawn, or not once: a block with no other inside it.
CONDITION = re.compile(
    r"\{% (if|for|ifchanged)\b(?:(?!\{% (?:if|for|ifchanged)\b).)*?\{% end\1 %\}", re.S
)
GET = re.compile(r'\smethod="get"')
OWN = re.compile(r'\sautocomplete="([^"]*)"')
# The form that a picker's fields belong to. It stands after them, and Firefox
# reads a form's mark only for the fields that follow it.
AFTER = re.compile(r'\sform="cf-pick"')
# The GET forms that a list outside them may belong to: a table's pages, History's.
PAGES = re.compile(r'\sform="(ct-nav-|history-nav")')
DRAWN = re.compile(r"<form\b|createElement\(\s*['\"`](?:form|textarea|select)\b", re.I)


def tags(text):
    """Each form and field: its name, and what it always says."""
    for name, said in TAG.findall(COMMENT.sub("", text)):
        count = 1
        while count:
            said, count = CONDITION.subn("", said)
        yield name.lower(), said


def unmarked(text):
    """The forms that neither have the mark nor send their fields by GET, and
    the fields that their form's mark doesn't reach.

    A tab that Firefox restores looks at a text of several lines or a
    drop-down list alone, and at a tickbox's form alone: the first two need the
    mark themselves, and the last a form, even if it has no name and is never
    sent. A list in a template without a form of its own is taken for one in a
    form that posts."""
    found = []
    filters = False  # whether the last form above is one that sends by GET
    for name, said in tags(text):
        marked = f" {MARK}" in said
        if name == "form":
            filters = GET.search(said)
            fine = marked or filters
        elif name == "textarea":
            fine = marked
        elif name == "select":
            fine = marked or PAGES.search(said) or filters
        elif 'type="checkbox"' in said and " name=" not in said:
            fine = ' form="' in said
        else:
            fine = marked or not AFTER.search(said)
        if not fine:
            found.append(said)
    return found


def test_every_form_that_posts_has_the_mark():
    """And so has a field that the form's mark doesn't reach."""
    posting = 0
    for path in sorted(SOURCE.rglob("*.html")):
        text = path.read_text(encoding="utf-8")
        assert unmarked(text) == [], path.name
        posting += sum(n == "form" and not GET.search(said) for n, said in tags(text))
    # 34 when this was written: the pattern still finds them.
    assert posting > 30


def test_no_field_has_an_autocomplete_that_wins_over_its_forms():
    """Chromium puts a field with a value of its own back even in a form that
    says off."""
    for path in sorted(SOURCE.rglob("*.html")):
        assert set(OWN.findall(path.read_text(encoding="utf-8"))) <= {"off"}, path.name


@pytest.mark.parametrize("where", ["*.py", "*.js"])
def test_no_form_is_drawn_outside_the_templates(where):
    """These tests read the templates alone."""
    for path in sorted(SOURCE.rglob(where)):
        if "node_modules" not in path.parts:
            assert not DRAWN.search(path.read_text(encoding="utf-8")), path.name


@pytest.mark.parametrize("quote", ["'", '"', "`"])
@pytest.mark.parametrize("name", ["form", "textarea", "select"])
def test_the_guard_sees_what_a_script_draws(name, quote):
    """However it is written; a hidden input is no field that a person fills."""
    assert DRAWN.search(f"document.createElement({quote}{name}{quote})")
    assert not DRAWN.search(f"document.createElement({quote}input{quote})")


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ('<form method="post">', 1),
        (f'<form {MARK} method="post">', 0),
        (f'<form method="post" action="{{% url "a" %}}" id="x>y" {MARK}>', 0),
        # A mark that only some pages get is not always there.
        (f'<form method="post"{{% if a %}} {MARK}{{% endif %}}>', 1),
        (f'<form method="post"{{% if a %}} id="x"{{% endif %}} {MARK}>', 0),
        (f'<form method="post"{{% for a in b %}} {MARK}{{% endfor %}}>', 1),
        (f'<form method="post"{{% ifchanged %}} {MARK}{{% endifchanged %}}>', 1),
        (
            f'<form method="post"{{% for a in b %}}{{% if a %}} {MARK}{{% endif %}}'
            f"{{% endfor %}}>",
            1,
        ),
        ('<select name="a">', 1),
        (f'<select name="a" {MARK}>', 0),
        ('<form method="get"><select name="a"></select></form>', 0),
        (f'<form method="post" {MARK}><select name="a"></select></form>', 1),
        ('<select name="a" form="history-nav">', 0),
        ('<select name="a" form="cf-form">', 1),
        # A field's mark is not its form's, and a comment draws nothing.
        (f'<form method="post"><input {MARK}>', 1),
        ('{% comment %}<form method="post">{% endcomment %}', 0),
        ('<form method="get">', 0),
        ("<form>", 1),
        (f'<form method="post" data-{MARK}>', 1),
        ('<input type="radio" form="cf-pick">', 1),
        (f'<input type="radio" form="cf-pick" {MARK}>', 0),
        ('<textarea name="a">', 1),
        (f'<textarea name="a" {MARK}>', 0),
        (f'<input type="checkbox" id="all" {MARK}>', 1),
        ('<input type="checkbox" id="all" form="before">', 0),
        ('<input type="checkbox" name="ids" form="before">', 0),
    ],
)
def test_the_guard_reads_a_tag_whole(text, count):
    """Whatever the order of its attributes and what its values hold."""
    assert len(unmarked(text)) == count
