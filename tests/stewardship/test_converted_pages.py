"""The pages on the revamp's new bases (#2615; stewardship/ui spec).

A template that extends ``admin-page.html`` or ``family-base.html``, directly
or through another template, is a converted page: the ParishKit UI
conventions govern it. ``CONVERTED`` lists them in the order they converted.
The list only grows: add a page in the change that converts it, raise
``COUNT`` with it, and never remove one. Both go when every page is listed.
No test sees an earlier version of the list, so "only grows" is a review
rule: a change that removes a page or lowers ``COUNT`` is refused in review.
The tests only hold the list to the pages that are on a new base.

Until a page is on a new base nothing it loads changes, so only the bases may
name the family layer and the new sheets, and nothing loads the bridge. The
Admin base stands in the family's shared shell (#2627) and keeps its markup
contract.
"""

import importlib.util
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from django.template import engines
from django.template.loader import render_to_string
from shared_ui.contract import Elements, contract_problems

import parishkit.ui
from parishkit.stewardship.settings import base as settings

from .test_button_guard import ALL_TEMPLATES, TEMPLATES

NEW_BASES = {"admin-page.html", "family-base.html"}
# The Family and public pages that work without JavaScript (#2633, F1).
CONVERTED = (
    "family-login.html",
    "family-denied.html",
    "family-unavailable.html",
    "family-maintenance.html",
    "family-assist-refused.html",
    "hosted-file-unavailable.html",
    "public-about.html",
    "public-privacy.html",
    "public-terms.html",
    # The Family form (#2648, F2).
    "family.html",
)
COUNT = 10

COMMENT = re.compile(r"{%\s*comment\s*%}.*?{%\s*endcomment\s*%}|{#.*?#}", re.S)
EXTENDS = re.compile(r"{%\s*extends\s+(.+?)\s*%}")


def source(name):
    """A portal template's text without its comments."""
    return COMMENT.sub("", (TEMPLATES / name).read_text(encoding="utf-8"))


def parents():
    """Each portal template's parents, named relative to the templates.

    A template may choose its parent as it renders ({% extends admin|yesno:
    "…" %}); every template its tag names is then a parent.
    """
    found = {}
    for name in ALL_TEMPLATES:
        match = EXTENDS.search(source(name))
        if match:
            found[name] = set(re.findall(r"stewardship/([\w./-]+\.html)", match[1]))
            assert found[name], f"{name}: name the base it extends, not {match[1]}"
    return found


def on_new_base(tree):
    """The templates whose chain of parents reaches a new base."""

    def reaches(name):
        """Whether any of ``name``'s parents is, or reaches, a new base."""
        return any(
            parent in NEW_BASES or reaches(parent) for parent in tree.get(name, ())
        )

    return {name for name in tree if reaches(name)}


def test_the_list_holds_exactly_the_pages_on_a_new_base():
    """A conversion must be listed, and a listed page can never go back."""
    assert len(CONVERTED) == len(set(CONVERTED)) == COUNT
    assert set(CONVERTED) == on_new_base(parents())
    assert set(CONVERTED) <= set(ALL_TEMPLATES)


def test_the_scan_follows_a_chain_of_bases():
    """A page is converted however many templates stand between."""
    tree = {
        "a.html": {"admin-page.html"},
        "b.html": {"base.html", "a.html"},
        "c.html": {"base.html"},
    }
    assert on_new_base(tree) == {"a.html", "b.html"}
    real = parents()
    assert real["admin-base.html"] == {"base.html"} and len(real) > 80


@pytest.mark.parametrize("name", ALL_TEMPLATES)
def test_only_a_new_base_loads_the_family_layer_and_its_sheets(name):
    """No classic page gains a stylesheet or the shell; no page the bridge.
    A converted page may name the family's icon sprite (#2633) and the
    shared toggletip (#2648)."""
    text = source(name)
    assert "classic-bridge" not in text
    if name in CONVERTED:
        for shared in ("icons.svg", "toggletip.css", "toggletip.js"):
            text = text.replace("{% static 'parishkit/" + shared + "' %}", "")
    # The shared shell (#2627) is loaded by the Admin base alone, and
    # Stewardship's own copy of its drawer is gone.
    assert "admin-shell.js" not in text
    if name != "admin-page.html":
        assert "parishkit/shell." not in text
    if name not in NEW_BASES:
        for asset in ("parishkit/", "stewardship-accent", "stewardship-admin"):
            if name != "admin-shell.html" or not asset.startswith("parishkit"):
                assert asset not in text, asset
        assert "admin-shell.html" not in text


def test_a_classic_page_loads_what_it_did():
    """base.html's stylesheets and the classic gate, in their order."""
    links = re.findall(r"{% static '([^']+)' %}", source("base.html"))
    assert links == [
        "stewardship/ui-v1.css",
        "stewardship/date-format-v1.js",
        "stewardship/ui-v1.js",
        "stewardship/stepper-v1.css",
    ]


def test_the_shared_app_is_installed_for_its_static_files_only():
    """No template, model or URL comes with it, and its static files are all
    under its own parishkit/ namespace."""
    assert settings.INSTALLED_APPS.count("parishkit.ui") == 1
    app = Path(parishkit.ui.__file__).parent
    assert not (app / "templates").exists()
    for module in ("models", "urls", "views"):
        assert importlib.util.find_spec(f"parishkit.ui.{module}") is None, module
    # collect-static ignores dot files (a stray .DS_Store), and so does this.
    found = [p.name for p in (app / "static").iterdir() if not p.name.startswith(".")]
    assert found == ["parishkit"]


PAGE = (
    "{% extends 'stewardship/admin-page.html' %}"
    "{% block heading %}Test page{% endblock %}{% block content %}Body{% endblock %}"
)


def test_the_base_links_the_family_layer_before_the_products():
    """Links, never imports or inline code, and no classic sheet; the shared
    shell's sheet after the family layer and before Stewardship's (the UI
    conventions' "The shell"); the two head scripts run before the first
    paint and the rest, the shell's drawer included, wait."""
    html = engines["django"].from_string(PAGE).render({})
    assert re.findall(r'<link rel="stylesheet" href="([^"]+)">', html) == [
        "/static/parishkit/parishkit.css",
        "/static/parishkit/fallback-light.css",
        "/static/parishkit/shell.css",
        "/static/stewardship/stewardship-accent.css",
        "/static/stewardship/stewardship-admin.css",
    ]
    scripts = re.findall(r'<script src="([^"]+)"( defer)?></script>', html)
    assert [src for src, defer in scripts if not defer] == [
        "/static/parishkit/theme.js",
        "/static/stewardship/admin-gate-v1.js",
    ]
    assert ("/static/parishkit/shell.js", " defer") in scripts
    assert html.index("admin-gate-v1.js") < html.index("parishkit.css")
    assert html.count("<script") == len(scripts)
    assert "<style" not in html and not re.search(r"\s(style|on\w+)=", html)
    # The gate script alone sets data-theme; the server never does.
    assert "data-theme" not in html and "ui-v1.css" not in html


def test_signed_out_the_base_draws_no_sidebar():
    """Without the Admin chrome there is one column and the JavaScript panel."""
    html = engines["django"].from_string(PAGE).render({})
    assert 'class="shell shell-bare"' in html and 'id="sidebar"' not in html
    assert "The Admin portal needs JavaScript." in html


def test_the_shell_draws_each_kind_of_entry():
    """Counts in words, the reason of an unavailable entry in view, and no
    Help or account until the chrome gives them."""
    items = [
        {"name": "a", "label": "Here", "url": "/a", "current": "page"},
        {
            "name": "b",
            "label": "Counted",
            "url": "/b",
            "count": 1200,
            "count_words": "To review",
        },
        {"name": "c", "label": "Not yet", "reason": "Load the data first."},
    ]
    chrome = {
        "home_url": "/admin/",
        "sections": [{"key": "one", "label": "One", "items": items}],
    }
    html = render_to_string("stewardship/admin-shell.html", {"admin_chrome": chrome})
    assert '<a href="/a" aria-current="page">Here</a>' in html
    assert '<span class="visually-hidden">(To review: 1,200)</span>' in html
    assert (
        '<a role="link" aria-disabled="true" tabindex="0" '
        'aria-describedby="nav-reason-c">' in html
    )
    assert 'id="nav-reason-c">Load the data first.</span>' in html
    assert "nav-foot" not in html and 'class="account-name"' not in html
    assert html.count('name="pk-appearance"') == 3 and "data-nav-toggle" in html
    more = chrome | {
        "help_url": "/admin/help/",
        "account": {"name": "morgan", "role": "Administrator"},
    }
    html = render_to_string("stewardship/admin-shell.html", {"admin_chrome": more})
    assert '<a href="/admin/help/">Help</a>' in html
    assert '<span class="account-name">morgan</span>' in html


def test_the_page_keeps_the_shared_shells_markup_contract():
    """The hooks the shared shell.js reads (UI conventions, "The shell";
    #2627): one data-shell; the skip link, .pk-skip-link, before it and
    leading to main; one menu button whose aria-controls names the sidebar.
    No element keeps Stewardship's old skip-link class."""
    now = datetime(2054, 10, 1, tzinfo=UTC)
    chrome = {"home_url": "/admin/", "sections": []} | dict.fromkeys(
        ("server_now", "idle_deadline", "absolute_deadline"), now
    )
    html = engines["django"].from_string(PAGE).render({"admin_chrome": chrome})
    # The shared checker (one copy for every product; tests/shared_ui).
    assert contract_problems(html) == []
    # Stewardship's own: one skip link, to main; the menu button names the
    # sidebar; no element keeps the old .skip class.
    elements = Elements(html).found
    skips = [attrs for _, attrs in elements if "data-skip-link" in attrs]
    assert [attrs["href"] for attrs in skips] == ["#main"]
    (toggle,) = [attrs for _, attrs in elements if "data-nav-toggle" in attrs]
    assert toggle["aria-controls"] == "sidebar"
    classes = {name for _, attrs in elements for name in attrs.get("class", "").split()}
    assert "skip" not in classes
