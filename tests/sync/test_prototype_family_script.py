"""Trip-wire: family component behaviour lives only in the family script.

The UI conventions say a family component's behaviour ships in the family
script beside the family stylesheet, so every product gets it
(docs/specs/ui-conventions/spec.md, "Behaviour"). In the Sync prototypes
that script is static/parishkit.js. A product script (sync.js and
static/components/*.js) that wires one of these behaviours itself would
let the copies drift, so each marker below may appear only in the family
script, and every page that loads a product script loads the family
script first.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROTOTYPES = ROOT / "docs" / "specs" / "sync" / "ui" / "prototypes"
STATIC = PROTOTYPES / "static"
FAMILY = STATIC / "parishkit.js"

# Each marker is the tell-tale of one family behaviour wired by hand.
MARKERS = {
    "dialog opening": r"\.showModal\(",
    "dialog Escape hold": r'addEventListener\(\s*"cancel"',
    "error summary focus": r"summary\w*\.focus\(",
    "sortable headings": r'setAttribute\(\s*"aria-sort"',
    "ARIA tabs": r'\[role="tab"\]',
    "tab rows kept in view": r"scrollLeft",
    "Appearance switch": r"\[data-appearance\]",
}


def product_scripts():
    """Every product script in the Sync prototypes."""
    return [STATIC / "sync.js", *sorted((STATIC / "components").glob("*.js"))]


def offenders(text):
    """Names of the family behaviours a script's text wires by hand."""
    return [name for name, pattern in MARKERS.items() if re.search(pattern, text)]


def test_family_script_holds_each_behaviour():
    """The family script itself carries every marked behaviour."""
    family = FAMILY.read_text()
    for name in ("dialog", "showErrorSummary", "errorLink", "sortHeaders"):
        assert f"ParishKit.{name} = function" in family, name
    missing = [name for name in MARKERS if name not in offenders(family)]
    assert not missing, missing


@pytest.mark.parametrize("script", product_scripts(), ids=lambda path: path.name)
def test_product_scripts_do_not_reimplement_family_behaviour(script):
    """No product script wires a family behaviour itself."""
    assert offenders(script.read_text()) == []


def test_markers_catch_an_inline_copy():
    """Mutation check: re-adding an inline copy to a product script trips."""
    text = (STATIC / "components" / "runs.js").read_text()
    copy = '\n    dialog.showModal();\n    dialog.addEventListener("cancel", stop);\n'
    assert offenders(text) == []
    assert offenders(text + copy) == ["dialog opening", "dialog Escape hold"]


def test_pages_load_the_family_script_first():
    """A page that loads a product script loads parishkit.js before it."""
    for page in sorted(PROTOTYPES.glob("*.html")):
        html = page.read_text()
        product = html.find('src="static/sync.js"')
        if product < 0:
            continue
        family = html.find('src="static/parishkit.js"')
        assert 0 <= family < product, page.name


def test_shipped_family_layer_matches_the_prototype():
    """The shipped family files are byte-identical to the prototype's.

    The prototype is the family layer's reference (ui-conventions, "family
    layer"); a fix made to one copy alone would leave production with the
    bug. theme.js is compared too, and the family script once it ships; the
    sprite is not, because the shipped one has a symbol the prototype lacks.
    """
    shipped = ROOT / "src" / "parishkit" / "ui" / "static" / "parishkit"
    for name in ("parishkit.css", "theme.js"):
        assert (shipped / name).read_bytes() == (STATIC / name).read_bytes(), name
    if (shipped / "parishkit.js").exists():
        assert (shipped / "parishkit.js").read_bytes() == FAMILY.read_bytes()
