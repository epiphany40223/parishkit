"""Every toned notice in a Stewardship template has its icon (#3780).

UI-R-022: a state is a word, a shape and a colour, never a colour alone. The
templates are read as text: an error, warning or information notice must hold
an icon, its shared part, or the spinner. A neutral plain notice needs none.
"""

import re

import pytest

from .test_refusal_levels import TEMPLATES

TONED = re.compile(
    r"<(?P<tag>\w+)[^>]*?class=\"[^\"]*\bnotice-(?:error|danger|warning|info)\b"
)
# What counts as the notice's shape: a sprite icon or a part that draws one,
# or the spinner of something still running (UI-R-023). The class is matched
# whole, so an icon-button inside the notice does not count.
SHAPE = re.compile(
    r"class=\"(?:[^\"]* )?(?:icon|spinner)[ \"]"
    r"|components/(?:level-icon|spinner|status-lead|irreversible-caution)\.html"
)
# How many toned notices each template draws without one, with the reason: a
# further bare notice in one of these files fails too.
EXCEPTIONS = {
    # base.html's classic pages load no sprite; their look is pinned by
    # test_refusal_levels.py.
    "error.html": 1,
    "availability.html": 1,
    # The two empty refusal lines, whose icon ui-v1.js draws with its words
    # (drawRefusal).
    "components/confirm-dialog.html": 2,
    # Home's three count lines, plain by their spec.
    "home.html": 3,
}


def shapeless(text):
    """The opening of each toned notice in ``text`` that holds no shape."""
    found = []
    for match in TONED.finditer(text):
        tag = match["tag"]
        depth, end = 0, len(text)
        for part in re.finditer(rf"<(/?){tag}\b", text[match.start() :]):
            depth += -1 if part[1] else 1
            if not depth:
                end = match.start() + part.start()
                break
        if not SHAPE.search(text[match.end() : end]):
            found.append(match[0])
    return found


def test_every_toned_notice_has_its_icon():
    """A new notice without an icon fails here, by its template's name."""
    bare = {
        str(path.relative_to(TEMPLATES)): found
        for path in sorted(TEMPLATES.rglob("*.html"))
        if (found := shapeless(path.read_text(encoding="utf-8")))
    }
    assert {
        name: found
        for name, found in bare.items()
        if len(found) != EXCEPTIONS.get(name, 0)
    } == {}
    assert bare.keys() == EXCEPTIONS.keys()


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ('<p class="notice notice-error">No</p>', 1),
        ('<p class="notice notice-error"><svg class="icon"></svg>No</p>', 0),
        ('<div class="notice notice-info"><div>a</div></div><i class="icon">', 1),
        ('<p class="notice notice-info"><a class="icon-button">x</a></p>', 1),
        ('<p class="notice">Neutral</p>', 0),
    ],
)
def test_the_scan_reads_one_notice_at_a_time(text, count):
    """An icon after the notice does not count as its own."""
    assert len(shapeless(text)) == count


def test_the_family_page_without_javascript_names_no_browser_versions():
    """Its advice is to turn JavaScript on and reload (#3780)."""
    text = (TEMPLATES / "family.html").read_text(encoding="utf-8")
    said = text[text.index("<noscript>") : text.index("</noscript>")]
    assert (
        "This form needs JavaScript. Turn it on in your browser’s settings, then "
        "reload this page."
    ) in said
    assert "version" not in said
