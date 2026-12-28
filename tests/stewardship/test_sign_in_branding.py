"""The parish's logo and name on the Admin sign-in card (#3153).

The Administration sign-in, its refusals, the local test sign-in and Open
form's two pages show the parish's public name and menu logo at the top of
their card while no one is signed in, as the Family sign-in card does: the
name alone without a saved logo, and the card as before when no parish is
known or the settings cannot be read. A refusal is drawn without the
request, so it takes the request's own branding lookup, which
``DateFormatMiddleware`` lends (``branding_context.request_branding``).
"""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from django.template import engines
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.utils.safestring import mark_safe

import parishkit
from parishkit.config import ConfigError
from parishkit.stewardship.accounts import branding_context
from parishkit.stewardship.accounts.branding_context import (
    DateFormatMiddleware,
    request_branding,
)
from parishkit.stewardship.web.security import login_denial

# The public values branding_for gives: a 1024 x 512 menu file is drawn
# 128 x 64 (header_logo_size).
LOGO = {
    "name": "Saint Example <Parish>",
    "menu": "/branding/menu.png",
    "menu_width": 128,
    "menu_height": 64,
    "favicon": "/branding/favicon.png",
}
NAME_ONLY = {"name": "Saint Example Parish", "menu": None, "favicon": None}
LOGO_BRAND = (
    '<p class="brand"><img src="/branding/menu.png" alt="" width="128" '
    'height="64"> Saint Example &lt;Parish&gt;</p>'
)
NAME_BRAND = '<p class="brand">Saint Example Parish</p>'
SHEET = 'href="/static/stewardship/stewardship-brand.css"'
# Each page that draws the card, and the context its view gives it.
PAGES = {
    "login": {},
    "local-sign-in": {"local_environment": True},
    "open-form-refused": {},
    "open-form-handoff": {"secret": "A" * 43, "action": "/family/assisted"},
}


def brands(html):
    """Every brand paragraph ``html`` draws."""
    return re.findall(r'<p class="brand">.*?</p>', html, re.DOTALL)


def page(template, branding=None, **values):
    """``template`` as its view draws it, with the context processor's
    ``parish_branding`` when given."""
    context = PAGES[template] | values
    if branding is not None:
        context["parish_branding"] = branding
    return render_to_string(f"stewardship/{template}.html", context)


@pytest.mark.parametrize("template", sorted(PAGES))
def test_the_card_shows_the_logo_and_name_above_its_heading(template):
    """With a saved logo, the card's top is the logo, at its drawn size so
    the browser reserves its box (UI-R-011), then the name, above the
    heading; the shared brand sheet draws it."""
    html = page(template, LOGO)
    assert brands(html) == [LOGO_BRAND]
    assert html.index(LOGO_BRAND) < html.index("<h1")
    assert html.count(SHEET) == 1


@pytest.mark.parametrize("template", sorted(PAGES))
def test_without_a_logo_the_name_stands_alone(template):
    """No saved logo: the name alone, with no empty image."""
    html = page(template, NAME_ONLY)
    assert brands(html) == [NAME_BRAND]
    assert "<img" not in html.split("<h1")[0].split("<main")[1]


@pytest.mark.parametrize("template", sorted(PAGES))
@pytest.mark.parametrize("branding", [None, {}], ids=["no-parish", "unread"])
def test_before_setup_the_card_is_as_before(template, branding):
    """Before setup has saved a parish, or when the settings cannot be read
    (``parish_branding`` gives nothing), there is no brand and no sheet."""
    html = page(template, branding)
    assert brands(html) == []
    assert SHEET not in html
    assert "Parish campaign" not in html


@pytest.mark.parametrize("template", ["open-form-refused", "open-form-handoff"])
def test_a_signed_in_person_has_the_menu_not_the_card_brand(template):
    """Open form's pages for a signed-in person keep the menu, which names
    the parish already: the card's brand is not drawn."""
    now = datetime(2027, 1, 5, tzinfo=UTC)
    chrome = {
        "home_url": "/admin/",
        "server_now": now,
        "idle_deadline": now + timedelta(hours=1),
        "absolute_deadline": now + timedelta(hours=4),
    }
    html = page(template, LOGO, admin_chrome=chrome)
    assert brands(html) == []
    assert SHEET not in html
    assert 'class="sidebar-brand"' in html


@pytest.fixture
def lent():
    """Lend ``request_branding`` a lookup, as the middleware does for one
    request, and count its calls."""
    calls = []
    tokens = []

    def lend(value):
        """Lend a lookup that returns ``value``; the calls it gets."""

        def lookup():
            calls.append(value)
            return value

        tokens.append(branding_context._request_branding.set(lookup))
        return calls

    yield lend
    for token in reversed(tokens):
        branding_context._request_branding.reset(token)


@pytest.mark.parametrize(
    "kind,extra",
    [
        ("", {}),
        ("unfinished", {}),
        ("clock", {}),
        ("busy", {}),
        ("rate_limited", {}),
        ("no_access", {"account": "a@example.org", "csrf_token": "x" * 64}),
    ],
)
def test_an_admin_refusal_names_the_parish_from_the_request(lent, kind, extra):
    """A refusal is drawn without the request, so it reads the request's own
    lookup once: logo and name above the heading, and the tab icon."""
    calls = lent(LOGO)
    html = login_denial(admin=True, kind=kind, **extra).content.decode()
    assert calls == [LOGO]
    assert brands(html) == [LOGO_BRAND]
    assert html.index(LOGO_BRAND) < html.index("<h1")
    assert '<link rel="icon" type="image/png" href="/branding/favicon.png">' in html


def test_an_admin_refusal_with_the_name_only(lent):
    """No saved logo: the refusal's card shows the name alone."""
    lent(NAME_ONLY)
    html = login_denial(admin=True, kind="unfinished").content.decode()
    assert brands(html) == [NAME_BRAND]


def test_an_admin_refusal_without_a_parish_is_as_before(lent):
    """Nothing saved, or settings that cannot be read: the card as before."""
    lent({})
    html = login_denial(admin=True, kind="unfinished").content.decode()
    assert brands(html) == [] and SHEET not in html


def test_an_outage_reads_nothing_more(lent):
    """A 503 refusal is drawn unbranded without calling the lookup."""
    calls = lent(LOGO)
    html = login_denial(admin=True, status=503, kind="unavailable").content.decode()
    assert calls == [] and brands(html) == []


def test_outside_a_request_nothing_is_read():
    """Without a lent lookup (a worker, a command, a test), no branding."""
    assert request_branding() == {}
    html = login_denial(admin=True, kind="unfinished").content.decode()
    assert brands(html) == []


def test_the_family_refusal_keeps_only_its_callers_branding(lent):
    """A Family refusal's header is unchanged: only what its caller passed
    (#2597); the request's lookup is not read for it."""
    calls = lent(LOGO)
    html = login_denial(kind="code").content.decode()
    assert calls == []
    assert '<p class="brand">Parish campaign</p>' in html


def test_a_callers_branding_wins(lent):
    """An Admin caller that looked the parish up itself is not read again."""
    calls = lent(LOGO)
    html = login_denial(admin=True, kind="", branding=NAME_ONLY).content.decode()
    assert calls == [] and brands(html) == [NAME_BRAND]


def test_the_middleware_lends_the_requests_lookup_only_for_that_request(
    monkeypatch,
):
    """``DateFormatMiddleware`` lends ``parish_branding``'s lookup for one
    request, lazily (nothing is read unless a page asks), and takes it back
    after; a lookup that cannot read the settings gives nothing."""
    looked = []

    def fake(request):
        looked.append(request)
        return {"parish_branding": NAME_ONLY}

    monkeypatch.setattr(branding_context, "parish_branding", fake)
    request = RequestFactory().get("/admin/login")
    seen = []
    middleware = DateFormatMiddleware(lambda r: seen.append(request_branding()))
    middleware(request)
    assert seen == [NAME_ONLY] and looked == [request]
    assert request_branding() == {}
    lazy = DateFormatMiddleware(lambda r: None)
    lazy(request)
    assert looked == [request]


def test_unreadable_settings_give_no_branding(monkeypatch):
    """When the configuration cannot be read the lookup gives nothing, so a
    refusal still opens, unbranded."""

    def broken():
        raise ConfigError("unreadable")

    monkeypatch.setattr(branding_context, "runtime", broken)
    request = RequestFactory().get("/admin/login")
    seen = []

    def view(r):
        seen.append(login_denial(admin=True, kind="unfinished").content.decode())

    DateFormatMiddleware(view)(request)
    assert brands(seen[0]) == []


# The brand markup each base drew inline before the shared include (#3153
# review): the Family header (family-base.html, with its brand_after), the
# Admin sign-in card (admin-page.html, drawn only with a name) and the
# ungated base (base.html). The include must draw the same bytes.
OLD_LOGO = (
    '{% if parish_branding.menu %}<img src="{{ parish_branding.menu }}" alt=""'
    "{% if parish_branding.menu_width %} "
    'width="{{ parish_branding.menu_width }}" '
    'height="{{ parish_branding.menu_height }}"{% endif %}> {% endif %}'
)
OLD_BRANDS = {
    "family": '<p class="brand">' + OLD_LOGO + "{% if parish_branding.name %}"
    "{{ parish_branding.name }}{% else %}"
    '{% firstof parish_name parish.name _("Parish campaign") %}{% endif %}'
    "{{ after }}</p>",
    "admin": '<p class="brand">' + OLD_LOGO + "{{ parish_branding.name }}</p>",
    "base": '<p class="brand">' + OLD_LOGO + "{% if parish_branding.name %}"
    "{{ parish_branding.name }}{% else %}"
    '{{ parish_name|default:_("Parish campaign") }}{% endif %}</p>',
}
# Each base, by a page that extends it, and that page's own context.
BASES = {
    "family": ("family-login", {}),
    "admin": ("login", {}),
    "base": ("error", {"admin": False, "title": "Oops"}),
}
# What a view can give the brand: a sized logo, an unsized one, the name
# alone, nothing, and (Family pages drawn without the request) the parish's
# name passed in. The Admin card draws only with a name.
INPUTS = {
    "logo": {"parish_branding": LOGO},
    "unsized": {"parish_branding": LOGO | {"menu_width": None}},
    "name": {"parish_branding": NAME_ONLY},
    "nothing": {},
    "unread": {"parish_branding": {}},
    "parish-name": {"parish_name": "A & <B>"},
    "parish": {"parish": {"name": "P & <Q>"}},
}
# family.html names the campaign inside the same paragraph (brand_after).
CAMPAIGN = '<span class="fam-campaign">Stewardship 2027</span>'
INCLUDE = "{% include 'stewardship/components/parish-brand.html' %}"


@pytest.mark.parametrize(
    "base,values",
    # base.html's views (error and availability pages) never pass
    # ``parish``: for them its fallback, parish_name, is the Family one.
    [
        (b, v)
        for b in sorted(BASES)
        for v in sorted(INPUTS)
        if (b, v) != ("base", "parish")
    ],
)
def test_each_base_draws_the_same_brand_as_before(base, values):
    """The shared include draws, byte for byte, what each base drew inline
    before it: the logo at its reserved size, the escaped name and each
    base's fallback; the Admin card only with a name."""
    template, context = BASES[base]
    context = context | INPUTS[values]
    html = render_to_string(f"stewardship/{template}.html", context)
    old = engines["django"].from_string(OLD_BRANDS[base]).render(context)
    named = (context.get("parish_branding") or {}).get("name")
    assert brands(html) == ([] if base == "admin" and not named else [old])


@pytest.mark.parametrize("values", sorted(INPUTS))
def test_the_family_forms_campaign_stays_inside_the_brand(values):
    """family.html's brand_after (the campaign beneath the parish) is still
    drawn inside the same paragraph, after the name."""
    child = engines["django"].from_string(
        "{% extends 'stewardship/family-base.html' %}"
        "{% block brand_after %}" + CAMPAIGN + "{% endblock %}"
    )
    context = INPUTS[values]
    old = engines["django"].from_string(OLD_BRANDS["family"])
    expected = old.render(context | {"after": mark_safe(CAMPAIGN)})
    assert brands(child.render(context)) == [expected]


def test_every_brand_paragraph_draws_the_shared_include():
    """One copy of the brand markup (the Administrator's shared-UI rule):
    every template's <p class="brand"> draws its logo and name with
    components/parish-brand.html, never markup of its own, and the three
    bases that draw it all do."""
    root = Path(parishkit.__file__).parent
    drawn = {}
    for path in sorted(root.rglob("templates/**/*.html")):
        for inside in re.findall(r'<p class="brand">(.*?)</p>', path.read_text()):
            drawn.setdefault(path.name, []).append(inside)
    assert sorted(drawn) == ["admin-page.html", "base.html", "family-base.html"]
    for name, insides in drawn.items():
        assert all(inside.startswith(INCLUDE) for inside in insides), name
    shared = root / "stewardship/accounts/templates/stewardship/components"
    assert "parish_branding.menu_width" in (shared / "parish-brand.html").read_text()


@pytest.mark.parametrize("values", ["logo", "unsized", "name"])
def test_the_family_and_admin_cards_draw_the_same_brand(lent, values):
    """The point of the shared include (#3153 review): for the same saved
    parish, every Admin card (the four pages and a refusal) draws the
    brand byte for byte as the Family sign-in card and a Family refusal
    do, so the two cards cannot drift apart."""
    branding = INPUTS[values]["parish_branding"]
    lent(branding)
    family = brands(render_to_string("stewardship/family-login.html", INPUTS[values]))
    assert len(family) == 1
    drawn = {name: brands(page(name, branding)) for name in sorted(PAGES)}
    drawn["admin-refusal"] = brands(
        login_denial(admin=True, kind="unfinished").content.decode()
    )
    drawn["family-refusal"] = brands(
        login_denial(kind="code", branding=branding).content.decode()
    )
    assert drawn == {name: family for name in drawn}
