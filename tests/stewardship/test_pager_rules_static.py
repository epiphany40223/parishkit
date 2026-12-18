"""The navigator's larger-text rules stay in the shared parts (#3210).

stewardship-parts.css carries the two declarations that keep the navigator
in its panel at larger text; the browser tests draw them. ui-v1.css carried
an equal copy for classic pages, which this test held equal until the
classic Admin base, and the copy, went (#3076): it now pins that the shared
parts keep both and that no classic copy comes back.
"""

import re
from pathlib import Path

import pytest

STATIC = (
    Path(__file__).parents[2] / "src/parishkit/stewardship/accounts/static/stewardship"
)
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


@pytest.mark.parametrize("selector,declaration", RULES.items())
def test_the_shared_parts_carry_each_larger_text_declaration(selector, declaration):
    """stewardship-parts.css has the rule for ``selector`` and it holds
    ``declaration``; the classic sheet has no copy."""
    found = declarations("stewardship-parts.css", selector)
    assert any(declaration in body for body in found), (selector, found)
    assert declarations("ui-v1.css", selector) == []
