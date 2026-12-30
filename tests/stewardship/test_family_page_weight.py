"""The weight of each Family page's own stylesheets and scripts (#2754, F5).

Families use whatever phone they have, often on a slow connection, and the
classic Family pages carried the whole Admin sheet and script (``ui-v1.*``,
about 776 KB of the form's 962 KB before the revamp, #2582). Each page on
``family-base.html`` is rendered as the server renders it, every stylesheet
and script it links is found through the static finders, and their bytes as
collect-static ships them are summed: no page may name a ``ui-v1.*`` asset,
and none may pass its budget (the Stewardship UI spec, "Weight of Family
pages").

The Family form is one document whose steps, Review and thank-you page are
drawn by its script, so rendering ``family.html`` counts all of them; the
browser test ``browser/test_family_dark.py`` checks that walking every step
loads no further stylesheet or script.

Collect-static blanks whole-line comments in these files (#3109), so the
budgets count shipped bytes (``shipped_bytes``), what a phone downloads and
parses: comments are free, and a change need not shorten them to fit. Each
budget is about 10 percent over the shipped weight measured when that
began. Raising one is a reviewed decision, not a fix for a red test: say in
the change what grew. Every file a Family page links must strip, so a file
that the rule stops being sure of fails by name, not as a jump in weight.

Caddy sends phones the gzip copies that collect-static writes (#3095), so
each page's compressed weight, counted with the same ``gzip_sidecar`` rule
(the raw file where it writes none), has a budget too, a backstop
against losing compression. The Family form's is close to what it ships, so
ordinary growth can reach it before the raw one.
"""

import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from django.contrib.staticfiles import finders
from django.http import HttpResponseNotFound
from django.template.loader import render_to_string
from django.test import RequestFactory

from parishkit.stewardship.accounts import public_pages
from parishkit.stewardship.static_assets import (
    blank_comment_lines,
    gzip_sidecar,
    shipped_bytes,
    strips,
)
from parishkit.stewardship.web.error_pages import BrowserErrorMiddleware
from parishkit.stewardship.web.security import login_denial

from .test_converted_pages import parents

NOW = datetime(2026, 1, 1, tzinfo=UTC)
FORM = {
    "portal_title": "Stewardship 2027",
    "server_now": NOW,
    "deadline": NOW + timedelta(hours=1),
    "absolute_deadline": NOW + timedelta(hours=4),
    "date_format": "iso",
    "parish_branding": {"name": "Saint Example Parish"},
}
# Shipped bytes (1 KB = 1,000 bytes; #3109). Measured 2026-12-11 on main:
# the form 211,862 (310,235 in source), of which family-v1.js is 150,378
# (208,584); a page without the form at most 26,266 (sign-in; 39,305 in
# source). With the open Family PRs #3102 and #3108 the form ships about
# 217,918, so each budget is about 10 percent over that. The form's
# compressed budget was raised on 2026-12-17 (#3090), when it shipped 62,198,
# to about 3 percent over that, and lowered on 2026-12-18 (#3371), when
# removing the stale-form merge left it shipping 56,663 (209,215 raw;
# family-v1.js 34,978, 136,693 raw), to about 2 percent over that. Raised to
# 64,000 again on 2026-12-25 (#1063), when the form shipped 57,992: two changes
# that each fit could fail together, and the page designer adds to the form.
# Raised to 66,000 on 2026-12-29 (#4229), about 2.4 percent over the 64,440 then
# shipped: main shipped 63,648, and what a screen reader hears added 792.
# The raw budget was raised to 243,000 on 2026-12-29 (#4303): main had 39 bytes
# left, and saying whose answer the form asks for adds about 2,000.
FORM_BUDGET = 243_000
PAGE_BUDGET = 29_000
# Shipped bytes as sent gzip-compressed (#3095), measured with the above:
# the form 54,411 (about 56,085 with #3102 and #3108), of which
# family-v1.js is 35,658; a page without the form at most 8,765 (sign-in).
FORM_GZIP_BUDGET = 66_000
PAGE_GZIP_BUDGET = 9_700
# A stylesheet link or a script element, and the static path it names.
ASSET = re.compile(
    r'<link rel="stylesheet" href="/static/([^"]+)">|<script src="/static/([^"]+)"'
)


def public(view, path):
    """A public page as its view answers an anonymous GET."""
    return view(RequestFactory().get(path)).content.decode()


# Each page on family-base.html, rendered as the server renders it.
PAGES = {
    "family-login.html": lambda: render_to_string("stewardship/family-login.html"),
    "family-denied.html": lambda: login_denial(kind="code").content.decode(),
    "family-unavailable.html": lambda: render_to_string(
        "stewardship/family-unavailable.html",
        {"availability_message": "The campaign has ended.", "availability_ended": True},
    ),
    "family-maintenance.html": lambda: render_to_string(
        "stewardship/family-maintenance.html", {"message": "Back by 3 PM."}
    ),
    "family-assist-refused.html": lambda: render_to_string(
        "stewardship/family-assist-refused.html"
    ),
    "hosted-file-unavailable.html": lambda: render_to_string(
        "stewardship/hosted-file-unavailable.html",
        {"parish": SimpleNamespace(name="Sample Parish", website="")},
    ),
    "public-about.html": lambda: public(public_pages.about, "/about/"),
    "public-privacy.html": lambda: public(public_pages.privacy, "/privacy/"),
    "public-terms.html": lambda: public(public_pages.terms, "/terms/"),
    "family.html": lambda: render_to_string("stewardship/family.html", FORM),
    # A Family address that no page answers (#3083), through the middleware.
    "family-error.html": lambda: BrowserErrorMiddleware(
        lambda _: HttpResponseNotFound()
    )(
        RequestFactory().get("/family/missing", HTTP_SEC_FETCH_MODE="navigate")
    ).content.decode(),
}


def assets(html):
    """The static paths of a page's stylesheets and scripts, in order."""
    return [sheet or script for sheet, script in ASSET.findall(html)]


def weight(paths, *, compressed=False):
    """The bytes of the named static files as collect-static ships them.

    Each is found as collectstatic would and counted after
    ``shipped_bytes`` (whole-line comments blanked, #3109). Raw by default;
    ``compressed`` counts each file as Caddy sends it to a browser that
    accepts gzip: its collected ``.gz`` copy, or the file itself when
    collect-static writes none.
    """
    total = 0
    for path in paths:
        found = finders.find(path)
        assert found, f"{path} is not a static file"
        with open(found, "rb") as handle:
            data = shipped_bytes(path, handle.read())
        packed = gzip_sidecar(path, data) if compressed else None
        total += len(data if packed is None else packed)
    return total


def family_pages():
    """The templates whose chain of parents reaches family-base.html (an
    Admin page on admin-page.html has no Family budget)."""
    tree = parents()

    def reaches(name):
        """Whether ``name`` extends family-base.html, directly or not."""
        return any(
            parent == "family-base.html" or reaches(parent)
            for parent in tree.get(name, ())
        )

    return {name for name in tree if reaches(name)}


def test_every_family_page_is_weighed():
    """A page that moves onto family-base.html gets a budget with it."""
    assert set(PAGES) == family_pages()


@pytest.mark.parametrize("name", PAGES)
def test_the_page_keeps_its_compressed_budget(name):
    """What a phone downloads, gzip-compressed, stays within its budget.

    Each of the form's own large files must be sent compressed: one that
    lost its copy (renamed to a type collect-static skips, say) would cost
    the form its whole raw size again without failing the budget at once.
    """
    paths = assets(PAGES[name]())
    budget = FORM_GZIP_BUDGET if name == "family.html" else PAGE_GZIP_BUDGET
    assert weight(paths, compressed=True) <= budget
    for path in paths:
        if weight([path]) >= 10_000:
            assert weight([path], compressed=True) < weight([path]), path


@pytest.mark.parametrize("name", PAGES)
def test_the_page_names_no_admin_asset_and_keeps_its_budget(name):
    """No ui-v1.* asset; the page's own CSS and JS within its budget."""
    html = PAGES[name]()
    paths = assets(html)
    # Every stylesheet and script is linked in the form ASSET reads, so the
    # sum misses none (UI-S-001 leaves no inline style or script to add).
    assert len(paths) == html.count("<script") + html.count('rel="stylesheet"')
    assert paths, "a Family page links the family layer"
    assert "ui-v1" not in html
    budget = FORM_BUDGET if name == "family.html" else PAGE_BUDGET
    assert weight(paths) <= budget


@pytest.mark.parametrize("name", PAGES)
def test_the_page_ships_its_code_without_comment_lines(name):
    """Every script and sheet a Family page links has its comment lines
    blanked when collected (#3109).

    The rule ships a file whole when it is unsure (a template literal or
    string it cannot follow, say). For a Family file that would quietly
    ship every comment again, so it fails here by name: rewrite the line
    the rule cannot follow, rather than raise the budget.
    """
    for path in assets(PAGES[name]()):
        with open(finders.find(path), encoding="utf-8") as handle:
            text = handle.read()
        assert strips(path), path
        assert blank_comment_lines(text, script=path.endswith(".js")) is not None, path
