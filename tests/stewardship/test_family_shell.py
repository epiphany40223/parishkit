"""The Family base and its sheet (#2633, F1 of #2582; stewardship/ui spec).

``family-base.html`` frames the Family and public pages that work without
JavaScript on the ParishKit family layer at its comfortable size (UI-V-004),
with Stewardship's accent and ``stewardship-family.css``. It loads no Admin
code and no script of its own (the Stewardship UI spec's exception to
UI-R-001), and it follows the device's light or dark scheme with no switch
(#2754; its exception to UI-V-001 to UI-V-003). The Family form
(``family.html``, #2648) is on the same base with scripts and a sheet of its own
(``stewardship-family-form.css``). The browser checks are in
``browser/test_family_shell.py`` and the Family form's browser tests.
"""

import inspect
import re

import pytest
from django.template import engines
from django.template.loader import render_to_string

from parishkit.stewardship.web.security import login_denial

from .test_converted_pages import CONVERTED_GROUPS, TEMPLATES
from .test_design_tokens import contrast
from .test_stewardship_accent import (
    COLORS,
    DECLARED,
    FAMILY,
    NAMES,
    STATIC,
    SURFACES,
    read,
)

# The converted Family and public pages (#2633); the converted Admin pages
# stand on admin-page.html instead.
CONVERTED = CONVERTED_GROUPS["family"]

SHEET = read(STATIC / "stewardship-family.css")
FORM_SHEET = read(STATIC / "stewardship-family-form.css")
# The parish's name and logo, which the Admin sign-in card shares (#3153).
BRAND_SHEET = read(STATIC / "stewardship-brand.css")
SHEETS = {
    "stewardship-brand.css": BRAND_SHEET,
    "stewardship-family.css": SHEET,
    "stewardship-family-form.css": FORM_SHEET,
}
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
# What a session Open form started loads besides (#4352).
ASSISTED_SCRIPT = "stewardship/family-assisted-v1.js"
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
# light-dark() whose light half is transparent and dark half a token.
TRANSPARENT_LIGHT = re.compile(r"light-dark\(transparent, var\(--[\w-]+\)\)")
# The @supports test whose block gives those light values again (UI-B-001).
LIGHT_VALUES_TEST = "@supports not (color: light-dark(#000, #fff))"
# A text colour, and a background, a rule draws in a family token.
TEXT = re.compile(r"(?<![\w-])color:\s*var\(--([\w-]+)\)")
BACKGROUND = re.compile(r"(?<![\w-])background:\s*var\(--([\w-]+)\)")
HEADER = re.compile(r'<header class="site-header fam-header">.*?</header>', re.S)


def render(text, context=None):
    """A template string rendered as the portal renders a page."""
    return engines["django"].from_string(text).render(context or {})


def test_the_base_links_the_family_layer_then_the_products():
    """UI-S-001: links in cascade order, no inline code; no Admin sheet or
    script; the comfortable size on and no scheme pinned, so the page
    follows the device (#2754)."""
    html = render(PAGE)
    assert re.findall(r'<link rel="stylesheet" href="([^"]+)">', html) == [
        "/static/parishkit/parishkit.css",
        "/static/parishkit/fallback-light.css",
        "/static/parishkit/comfortable.css",
        "/static/stewardship/stewardship-accent.css",
        "/static/stewardship/stewardship-brand.css",
        "/static/stewardship/stewardship-family.css",
    ]
    assert "<script" not in html and "<style" not in html
    assert not re.search(r"\s(style|on\w+)=", html)
    assert '<html lang="en" data-density="comfortable">' in html
    assert "data-theme" not in html
    for admin in ("ui-v1", "date-format", "admin-gate", "theme.js", "js-required"):
        assert admin not in html, admin
    assert '<body class="fam fam-card">' in html
    assert "Parish campaign" in HEADER.search(html)[0]


def test_the_skip_link_is_the_familys():
    """#2643: the page's first link is the family's .pk-skip-link (drawn by
    parishkit.css, UI-A-005), leading to main; the Family sheets keep no
    skip link of their own and only hide the shared one in print."""
    html = render(PAGE)
    body = html.split("<body", 1)[1]
    first = re.search(r"<a\s[^>]*>", body)[0]
    assert first == '<a class="pk-skip-link" href="#main">', first
    assert '<main class="fam-main" id="main" tabindex="-1">' in html
    for name, sheet in SHEETS.items():
        assert not re.search(r"\.skip\b", sheet), name
    printed = re.search(r"@media print\s*{(?:[^{}]*{[^{}]*})*[^{}]*}", SHEET)[0]
    assert SHEET.count(".pk-skip-link") == printed.count(".pk-skip-link") == 1
    assert "display: none" in printed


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
    expected = {
        "family-login.html": ["stewardship/family-login-v1.js"],
        "family.html": [*FORM_SCRIPTS[:-1], ASSISTED_SCRIPT, FORM_SCRIPTS[-1]],
    }
    assert scripts == expected.get(name, [])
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


@pytest.mark.parametrize(
    "kind,role",
    [
        ("code", 'class="notice notice-danger" role="alert"'),
        ("link", 'class="notice notice-danger" role="alert"'),
        ("busy_link", 'class="notice notice-warning" role="status"'),
        ("wrong_codes", 'class="notice notice-warning" role="status"'),
        ("unavailable", 'class="notice notice-warning" role="status"'),
        ("unfinished", 'class="notice notice-warning" role="status"'),
        ("clock", 'class="notice notice-warning" role="status"'),
        ("busy", 'class="notice notice-warning" role="status"'),
        ("rate_limited", 'class="notice notice-warning" role="status"'),
        ("", 'class="notice notice-warning" role="status"'),
    ],
)
def test_a_family_refusal_notice_has_its_levels_role(kind, role):
    """The Family refusal page's one notice carries the role of its level,
    as the Family error pages do (#3083; #3100's mapping): a refused code
    or link is an alert, anything else a status."""
    link = {"link_address": "/access/x"} if kind == "busy_link" else {}
    page = login_denial(kind=kind, **link).content.decode()
    assert page.count('class="notice ') == 1 and role in page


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
    no color-mix() (Safari 16.2), no range media query (Safari 16.4), and
    light-dark() only with a transparent light half: such a browser cannot
    use it, so the background stays transparent, as on the light page it
    then shows (the dark scheme's image plate, #2754); the @supports test
    that sets that light value again for the browser floor is allowed too."""
    sheet = SHEETS[name]
    assert "color-mix(" not in sheet
    rest = TRANSPARENT_LIGHT.sub("", sheet.replace(LIGHT_VALUES_TEST, ""))
    assert "light-dark(" not in rest
    for query in re.findall(r"@media([^{]+){", sheet):
        assert not re.search(r"[<>]", query), query


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_sheets_text_meets_aa_in_both_schemes(scheme):
    """UI-A-001 in both schemes (#2754): each text colour the Family sheets
    set is 4.5:1 on the background its rule sets, or, where it sets none, on
    every surface a Family page draws (the page, the card and a sunken box).
    test_stewardship_accent.py checks the accent; axe checks the drawn pages
    (browser/test_family_dark.py)."""
    colors = COLORS[scheme]
    low = []
    for body in re.findall(r"{([^{}]*)}", "".join(SHEETS.values())):
        for text in TEXT.findall(body):
            for ground in BACKGROUND.findall(body) or SURFACES:
                if contrast(text, ground, colors) < 4.5:
                    low.append((text, ground))
    assert low == []
