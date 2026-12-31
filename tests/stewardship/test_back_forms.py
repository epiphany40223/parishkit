"""After the browser's Back, an Admin form starts from what is saved (UI-R-027).

Chromium and WebKit put typed values back into a page, Chromium after its
scripts have run, so a page showed one thing and held another (#4447, #4468).
Every Admin form that posts therefore says ``autocomplete="off"`` on its tag,
outside any condition; a form counts as posting unless it literally says
``method="get"``. These tests read every template, dialogs and the parts an
in-place answer redraws among them, and the forms Python draws;
``browser/test_back_forms.py`` presses Back.
"""

import ast
import re
from pathlib import Path

import pytest

SOURCE = Path(__file__).parents[2] / "src/parishkit/stewardship"
TEMPLATES = SOURCE / "accounts/templates/stewardship"
MARK = 'autocomplete="off"'
# The attribute itself: ``data-autocomplete`` is another one.
MARKED = re.compile(rf"\s{MARK}")
# The forms without the mark that don't say GET: how many the template has, and why.
EXCEPTIONS = {
    "campaign-create.html": (
        1,
        "by far the longest form, filled in once with nothing saved yet, so a fresh"
        " one keeps its typing; filled in from last year's starting file, it has the"
        " mark, or Back would put the fresh form's fields over the file's (#4465)",
    ),
    "family-login.html": (
        2,
        "a Family's page: Sign out, and the code, whose own field has the mark",
    ),
    "family.html": (1, "a Family's page: Sign out alone, with nothing to type"),
    "page-questions-refused.html": (
        1,
        "no page: an answer whose fields the script reads, never sent or shown",
    ),
}
COMMENT = re.compile(r"\{% comment\b.*?\{% endcomment %\}|\{#.*?#\}", re.S)
# A tag up to its own ">": one inside a template tag or a value isn't it.
CODE = r"\{%.*?%\}|\{\{.*?\}\}"
FORM = re.compile(rf'<form\b(?:{CODE}|"(?:{CODE}|[^"])*"|[^>"])*>', re.S | re.I)
# An {% if %} with no other inside it.
CONDITION = re.compile(r"\{% if\b(?:(?!\{% if\b).)*?\{% endif %\}", re.S)
GETS = re.compile(r'\smethod="get"', re.I)
# A field's own autocomplete, in a template or a Python widget.
OWN = re.compile(r'\bautocomplete(?:=|": )"([^"]*)"')


def unmarked(text):
    """The form tags of ``text`` that don't, in every case, say the mark or GET."""
    found = []
    for tag in FORM.findall(COMMENT.sub("", text)):
        always, count = tag, 1
        while count:
            always, count = CONDITION.subn("", always)
        if not GETS.search(always) and not MARKED.search(always):
            found.append(tag)
    return found


def test_every_posting_form_has_the_mark_or_a_reason():
    """The exceptions are exact, so one that got the mark must leave the list."""
    found, posting = {}, 0
    for path in sorted(TEMPLATES.rglob("*.html")):
        text = path.read_text(encoding="utf-8")
        posting += sum(1 for tag in FORM.findall(text) if not GETS.search(tag))
        if tags := unmarked(text):
            found[path.relative_to(TEMPLATES).as_posix()] = len(tags)
    assert found == {name: count for name, (count, _) in EXCEPTIONS.items()}
    # Some 220 when this was written: the pattern still finds them.
    assert posting > 200


def test_a_form_that_python_draws_has_the_mark():
    """The Apply form of the review dialogs is a template tag's."""
    drawn = 0
    for path in sorted(SOURCE.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "<form" not in text:
            continue
        nodes = list(ast.walk(ast.parse(text)))
        # A docstring may quote a tag; it draws nothing.
        said = {id(node.value) for node in nodes if isinstance(node, ast.Expr)}
        for node in nodes:
            if id(node) in said or not isinstance(node, ast.Constant):
                continue
            if isinstance(node.value, str):
                drawn += len(FORM.findall(node.value))
                assert unmarked(node.value) == [], path.name
    assert drawn == 1


def test_no_field_has_an_autocomplete_that_wins_over_its_forms():
    """Chromium puts a field with ``autocomplete="tel"`` back even in a form
    that says off."""
    files = [*TEMPLATES.rglob("*.html"), *SOURCE.rglob("*.py")]
    found = {
        (path.name, value)
        for path in files
        for value in OWN.findall(path.read_text(encoding="utf-8"))
        if value != "off"
    }
    assert found == set()


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ('<form method="post">', 1),
        ('<form method="{{ post }}" action="{% if a > b %}x{% endif %}">', 1),
        (f'<form {MARK} method="post">', 0),
        (f'<form method="post" action="{{% url "a" %}}" id="x>y" {MARK}>', 0),
        # A mark that only some pages get is not always there.
        (f'<form method="post"{{% if a %}} {MARK}{{% endif %}}>', 1),
        (f'<form method="post"{{% if a %}} id="x"{{% endif %}} {MARK}>', 0),
        # A field's mark is not its form's, a comment draws nothing, and a
        # filter form sends its choices in the address.
        (f'<form method="post"><input {MARK}>', 1),
        ('{# <form method="post"> #}', 0),
        ('{% comment %}<form method="post">{% endcomment %}', 0),
        ('<form method="get">', 0),
        # Whatever isn't plainly GET needs the mark, however it is spelled.
        ("<form method='post'>", 1),
        ("<form method=post>", 1),
        ("<FORM method=post>", 1),
        ("<form>", 1),
        ('<form {% if a %}method="post"{% endif %}>', 1),
        ('<form method="{% if a %}post{% else %}get{% endif %}">', 1),
        ('<form {% if a %}method="get"{% endif %}>', 1),
        (f'<form method="post" data-{MARK}>', 1),
    ],
)
def test_the_guard_reads_a_tag_whole(text, count):
    """Whatever the order of its attributes and what its values hold."""
    assert len(unmarked(text)) == count
