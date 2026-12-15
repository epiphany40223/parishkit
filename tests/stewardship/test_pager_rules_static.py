"""The navigator's larger-text rules exist in both sheets, equal (#3210).

stewardship-parts.css (converted pages) and ui-v1.css (the classic Hosted
files page, the only classic page with the shared navigator) each carry the
two declarations that keep the navigator in its panel at larger text. No
browser test draws the classic copy (the Hosted files fixture has one page
of rows), so this pins it: both sheets hold both declarations, and they are
equal. The ui-v1.css copy goes when #3072 converts Hosted files.
"""

import re
from pathlib import Path

import pytest

STATIC = (
    Path(__file__).parents[2] / "src/parishkit/stewardship/accounts/static/stewardship"
)
SHEETS = ["stewardship-parts.css", "ui-v1.css"]
# The selector of each rule and the declaration it must carry.
RULES = {
    ".table-count [data-page-position]": "display: inline-block",
    ".table-nav label": "flex-wrap: wrap",
}


def declarations(sheet, selector):
    """The declaration list of each top-level-looking rule in ``sheet``
    whose selector is exactly ``selector``."""
    text = (STATIC / sheet).read_text(encoding="utf-8")
    pattern = r"(?:^|})\s*" + re.escape(selector) + r"\s*\{([^}]*)\}"
    return re.findall(pattern, text, flags=re.MULTILINE)


@pytest.mark.parametrize("sheet", SHEETS)
@pytest.mark.parametrize("selector,declaration", RULES.items())
def test_each_sheet_carries_each_larger_text_declaration(sheet, selector, declaration):
    """Each sheet has the rule for ``selector`` and it holds
    ``declaration``."""
    found = declarations(sheet, selector)
    assert found, f"{sheet} lost the {selector} rule"
    assert any(declaration in body for body in found), (sheet, selector, found)


@pytest.mark.parametrize("selector,declaration", RULES.items())
def test_the_two_copies_are_equal(selector, declaration):
    """The declaration reads the same in both sheets, so the classic copy
    cannot drift from the converted one until #3072 removes it."""
    seen = []
    for sheet in SHEETS:
        for body in declarations(sheet, selector):
            seen += [d.strip() for d in body.split(";") if d.strip() == declaration]
    assert seen == [declaration, declaration]
