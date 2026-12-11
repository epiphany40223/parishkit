"""The weight of each Family page's own stylesheets and scripts (#2754, F5).

Families use whatever phone they have, often on a slow connection, and the
classic Family pages carried the whole Admin sheet and script (``ui-v1.*``,
about 776 KB of the form's 962 KB before the revamp, #2582). Each page on
``family-base.html`` is rendered as the server renders it, every stylesheet
and script it links is found through the static finders, and their raw
bytes are summed: no page may name a ``ui-v1.*`` asset, and none may pass
its budget (the Stewardship UI spec, "Weight of Family pages").

The Family form is one document whose steps, Review and thank-you page are
drawn by its script, so rendering ``family.html`` counts all of them; the
browser test ``browser/test_family_dark.py`` checks that walking every step
loads no further stylesheet or script.

The budgets are the measured weights (December 2026) with about 10 percent
headroom, below the revamp's target of 350 KB for the form. Raising one is a
reviewed decision, not a fix for a red test: say in the change what grew.

Caddy sends phones the gzip copies that collect-static writes (#3095), so
each page's compressed weight, counted with the same ``gzip_sidecar`` rule
(the raw file where it writes none), has a budget too, about 8 percent over
its weight when compression shipped. Ordinary growth reaches the raw budget
first, so the compressed one is a backstop against losing compression.
"""

import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from django.contrib.staticfiles import finders
from django.template.loader import render_to_string
from django.test import RequestFactory

from parishkit.stewardship.accounts import public_pages
from parishkit.stewardship.static_assets import gzip_sidecar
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
# Raw bytes (1 KB = 1,000 bytes). Measured when the dark scheme shipped
# (when the budgets were set): the form 293,221 bytes (961,716 on main
# before the revamp), of which family-v1.js is 201,499; a page without the
# form at most 36,225 (sign-in, with its prefill script). The compressed
# budgets' measurement below has the current raw weights.
FORM_BUDGET = 320_000
PAGE_BUDGET = 40_000
# Bytes as sent gzip-compressed (#3095). Measured 2026-12-11: the form
# 92,090 (309,553 raw), of which family-v1.js is 57,269 (207,902 raw); a
# page without the form at most 12,991 (sign-in; 39,305 raw).
FORM_GZIP_BUDGET = 100_000
PAGE_GZIP_BUDGET = 14_000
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
}


def assets(html):
    """The static paths of a page's stylesheets and scripts, in order."""
    return [sheet or script for sheet, script in ASSET.findall(html)]


def weight(paths, *, compressed=False):
    """The bytes of the named static files, found as collectstatic would.

    Raw by default; ``compressed`` counts each file as Caddy sends it to a
    browser that accepts gzip: its collected ``.gz`` copy, or the file itself
    when collect-static writes none.
    """
    total = 0
    for path in paths:
        found = finders.find(path)
        assert found, f"{path} is not a static file"
        with open(found, "rb") as handle:
            data = handle.read()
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
