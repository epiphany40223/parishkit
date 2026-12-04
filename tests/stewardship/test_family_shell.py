"""The Family base and its sheet (#2633, F1 of #2582; stewardship/ui spec).

``family-base.html`` frames the Family and public pages that work without
JavaScript on the ParishKit family layer at its comfortable size (UI-V-004),
with Stewardship's accent and ``stewardship-family.css``. It loads no Admin
code and no script of its own (the Stewardship UI spec's exception to
UI-R-001), and it stays light until the Family dark scheme ships (its
exception to UI-V-001 to UI-V-003). The Family form (``family.html``,
#2648) is on the same base with scripts and a sheet of its own
(``stewardship-family-form.css``). The browser checks are in
``browser/test_family_shell.py`` and the Family form's browser tests.
"""

import inspect
import re

import pytest
from django.template import engines
from django.template.loader import render_to_string

from parishkit.stewardship.web.security import login_denial

from .test_converted_pages import CONVERTED, TEMPLATES
from .test_stewardship_accent import DECLARED, FAMILY, NAMES, STATIC, read

SHEET = read(STATIC / "stewardship-family.css")
FORM_SHEET = read(STATIC / "stewardship-family-form.css")
SHEETS = {"stewardship-family.css": SHEET, "stewardship-family-form.css": FORM_SHEET}
# What the Family form loads (#2648): the old-browser check first, then the
# helpers family-v1.js calls, the shared toggletip and the session timers.
FORM_SCRIPTS = [
    "stewardship/family-support-v1.js",
    "stewardship/date-format-v1.js",
    "stewardship/phone-v1.js",
    "parishkit/toggletip.js",
    "stewardship/family-session-v1.js",
    "stewardship/family-v1.js",
]
PAGE = (
    "{% extends 'stewardship/family-base.html' %}"
    "{% block content %}<h1>Test page</h1>{% endblock %}"
)
BRANDING = {
    "parish_branding": {
        "name": "Saint Example Parish",
        "menu": "/branding/menu.png",
        "menu_width": 64,
        "menu_height": 64,
    }
}
HEADER = re.compile(r'<header class="site-header fam-header">.*?</header>', re.S)


def render(text, context=None):
    """A template string rendered as the portal renders a page."""
    return engines["django"].from_string(text).render(context or {})


def test_the_base_links_the_family_layer_then_the_products():
    """UI-S-001: links in cascade order, no inline code; no Admin sheet or
    script; the comfortable size on and the light scheme pinned."""
    html = render(PAGE)
    assert re.findall(r'<link rel="stylesheet" href="([^"]+)">', html) == [
        "/static/parishkit/parishkit.css",
        "/static/parishkit/fallback-light.css",
        "/static/parishkit/comfortable.css",
        "/static/stewardship/stewardship-accent.css",
        "/static/stewardship/stewardship-family.css",
    ]
    assert "<script" not in html and "<style" not in html
    assert not re.search(r"\s(style|on\w+)=", html)
    assert '<html lang="en" data-density="comfortable" data-theme="light">' in html
    for admin in ("ui-v1", "date-format", "admin-gate", "theme.js", "js-required"):
        assert admin not in html, admin
    assert '<body class="fam fam-card">' in html
    assert "Parish campaign" in HEADER.search(html)[0]


def test_the_long_pages_use_the_page_look():
    """About, Privacy policy and Terms of use; every other page is a card."""
    pages = {name for name in CONVERTED if "{% block layout %}page" in source(name)}
    assert pages == {
        "public-about.html",
        "public-privacy.html",
        "public-terms.html",
        "family.html",
    }


def source(name):
    """A template's text."""
    return (TEMPLATES / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", CONVERTED)
def test_a_converted_page_needs_no_script(name):
    """UI-R-001's Family exception: only the sign-in page loads a script, for
    a prefill it can do without, and the Family form its own (which says,
    without script, that it needs it); no page loads Admin code."""
    text = source(name)
    scripts = re.findall(r"<script src=\"{% static '([^']+)' %}\" defer>", text)
    assert len(scripts) == text.count("<script")
    expected = {"family-login.html": ["stewardship/family-login-v1.js"]}
    assert scripts == expected.get(name, FORM_SCRIPTS if name == "family.html" else [])
    assert "ui-v1" not in text
    assert ("date-format" in text) == (name == "family.html")


def test_the_parish_header_is_the_same_on_sign_in_and_a_refusal():
    """#2597: a refused code keeps the sign-in page's parish name and logo."""
    sign_in = render_to_string("stewardship/family-login.html", BRANDING)
    refused = login_denial(kind="code", status=403).content.decode()
    # TODO(retarget onto main, which has #2603): login_denial then takes
    # ``branding`` and this is the real path; until then the page is rendered
    # with the context that parameter produces. Delete the branch below then.
    if "branding" in inspect.signature(login_denial).parameters:
        branded = login_denial(
            kind="code", branding=BRANDING["parish_branding"]
        ).content.decode()
    else:
        branded = render_to_string(
            "stewardship/family-denied.html",
            BRANDING | {"kind": "code", "retry_path": "/"},
        )
    header = HEADER.search(sign_in)[0]
    assert header == HEADER.search(branded)[0]
    assert '<img src="/branding/menu.png" alt="" width="64" height="64">' in header
    assert "Parish campaign" in HEADER.search(refused)[0]


def test_family_and_admin_refusals_take_their_own_base():
    """A Family refusal needs no script; an Admin one keeps the gate."""
    family = login_denial(kind="code").content.decode()
    assert 'data-density="comfortable"' in family and "admin-gate" not in family
    assert 'href="/"' in family and "notice notice-danger" in family
    admin = login_denial(admin=True).content.decode()
    assert "admin-gate-v1.js" in admin and "comfortable.css" not in admin
    assert 'href="/admin/login"' in admin


@pytest.mark.parametrize("name", SHEETS)
def test_the_sheet_reads_only_tokens_that_exist(name):
    """No custom property of its own (so no size of its own either: UI-V-004
    keeps those in comfortable.css), no fallback, no literal colour (see
    test_literal_colours.py): family and accent tokens only."""
    sheet = SHEETS[name]
    assert DECLARED.findall(sheet) == []
    known = {name for name, _ in DECLARED.findall(FAMILY)} | set(NAMES)
    assert not re.findall(r"var\(--[\w-]+\s*,", sheet)
    assert set(re.findall(r"var\(--([\w-]+)\)", sheet)) <= known


@pytest.mark.parametrize("name", SHEETS)
def test_the_sheet_works_on_old_phones(name):
    """Phones without light-dark() (iOS before 17.5) still get every colour
    through fallback-light.css, so the sheet uses nothing newer of its own:
    no light-dark(), no color-mix() (Safari 16.2), no range media query
    (Safari 16.4)."""
    sheet = SHEETS[name]
    assert "light-dark(" not in sheet and "color-mix(" not in sheet
    for query in re.findall(r"@media([^{]+){", sheet):
        assert not re.search(r"[<>]", query), query
