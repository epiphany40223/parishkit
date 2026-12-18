"""An Admin page's Help control and the help panel (#3196), without a database.

The control's address comes from the page registry and the topics, by role
(``help.control``); the bases draw the control and the shared panel only on
a page whose template draws no "About this page" panel (the ``page_help``
tag), since no page has both forms; and a topic's address answers the
panel's read with the topic alone (``help_views.help_topic``). The markup
and the answer are held to the shared component's contracts
(``tests/shared_ui/help_panel.py``). ``database/test_admin_help_postgresql``
reads them through the portal.
"""

import json
import re
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.template import engines
from django.template.loader import get_template
from django.test import RequestFactory
from shared_ui import help_panel

from parishkit.stewardship.accounts import (
    access_gate,
    admin_context,
    help_views,
    setup_wizard,
)
from parishkit.stewardship.accounts import admin_navigation as navigation
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.accounts.role_refusal import signed_out
from parishkit.stewardship.accounts.templatetags.stewardship import draws_about_panel
from parishkit.stewardship.help import access, control, rendering, topics

from .test_admin_help_guards import ADMIN_TEMPLATES, ALL_ADMIN_TEMPLATES, TEMPLATES

ADMINISTRATOR = Principal(UUID(int=1), frozenset({"administrator"}))
STAFF = Principal(UUID(int=2), frozenset({"staff"}), pledges=True)
# Staff without the Family pledges designation (#3018).
UNDESIGNATED = Principal(UUID(int=5), frozenset({"staff"}))
LEADER = Principal(UUID(int=3), frozenset({"ministry_leader"}), frozenset({7}))
# A Ministry leader who leads no Ministry now, so opens no page but Home.
LEADS_NOTHING = Principal(UUID(int=4), frozenset({"ministry_leader"}))
EVERYONE = [ADMINISTRATOR, STAFF, UNDESIGNATED, LEADER, LEADS_NOTHING]
PANEL_READ = {"HTTP_X_PARISHKIT_READ": "passive", "HTTP_X_PARISHKIT_REGION": "help"}


def match(key, namespace="admin", **kwargs):
    """A resolved request for the page ``key``, as the chrome reads it."""
    return SimpleNamespace(url_name=key, namespace=namespace, kwargs=kwargs)


def match_of(page):
    """The resolved request for a topic's ``PageRef``."""
    return match(page.key, **({"target": page.argument} if page.argument else {}))


# --- The control's address -------------------------------------------------


@pytest.mark.parametrize("actor", EVERYONE, ids=lambda actor: str(actor.identity))
def test_each_page_opens_its_own_topic_for_those_who_read_it(actor):
    """From the registry and the topics: the topic that names the page, at
    the page's section when its entry names one, and only for a reader of
    that topic (help is role-filtered)."""
    every = topics.load_topics()
    for page, (slug, anchor) in topics.page_topics().items():
        address = control.page_help(actor, match_of(page))
        if not access.sees(actor, every[slug]):
            assert address is None, page
            continue
        role = next(iter(actor.roles))
        if anchor and role not in every[slug].anchors[anchor]:
            anchor = None
        assert address == rendering.topic_url(slug, anchor), page


def test_the_addresses_are_the_topics_own():
    """A few by hand, so the loop above is not merely its own mirror."""
    assert control.page_help(ADMINISTRATOR, match("index")) == "/admin/help/start-page/"
    assert control.page_help(ADMINISTRATOR, match("users")) == "/admin/help/users/"
    assert (
        control.page_help(STAFF, match("review_wizard_page"))
        == "/admin/help/review-one-at-a-time/#help-review-one-at-a-time-pages"
    )
    parishsoft = match("integration_settings", target="parishsoft")
    assert control.page_help(ADMINISTRATOR, parishsoft) == (
        "/admin/help/connect-parishsoft/"
    )
    # Role-filtered: Staff do not read Users, and Pledges needs the
    # designation; a leader of no Ministry reads no Ministry requests.
    assert control.page_help(STAFF, match("users")) is None
    assert control.page_help(STAFF, match("pledges_to_enter")) is not None
    assert control.page_help(UNDESIGNATED, match("pledges_to_enter")) is None
    assert control.page_help(LEADER, match("ministry_report")) is not None
    assert control.page_help(LEADS_NOTHING, match("ministry_report")) is None


@pytest.mark.parametrize(
    "resolved",
    [
        None,
        match("users", namespace="family"),
        match("no_such_page"),
        # The help's own pages are no topic's.
        match("help"),
        match("help_topic", topic="users"),
        # A page one pattern serves several of, with an argument it lacks.
        match("integration_settings", target="fax"),
        match("integration_settings"),
    ],
)
def test_a_request_that_is_no_topics_page_has_no_control(resolved):
    assert control.page_help(ADMINISTRATOR, resolved) is None


def test_a_section_the_reader_may_not_read_opens_the_topic_at_its_top(
    tmp_path, monkeypatch
):
    """A page's section kept to some roles: the others open the top."""
    (tmp_path / "users.md").write_text(
        "---\ntitle: Users\naudience: staff\nsummary: Who may sign in.\n"
        "pages: [users#add]\nroles: [administrator, staff]\nphase: any\n"
        "group: page\n---\n"
        "Start.\n\n## Add {#add roles=administrator}\n\nText.\n",
        encoding="utf-8",
    )
    found, problems = topics.read_topics(tmp_path)
    assert problems == []
    mapped = {page: ("users", "add") for page in found["users"].pages}
    monkeypatch.setattr(control, "load_topics", lambda: found)
    monkeypatch.setattr(control, "page_topics", lambda: mapped)
    # Users is an Administrator's page, so the stand-in Staff reader of this
    # made-up topic may open it only by the access rule's own say.
    monkeypatch.setattr(control, "sees", lambda principal, topic: True)
    assert control.page_help(ADMINISTRATOR, match("users")) == (
        "/admin/help/users/#help-users-add"
    )
    assert control.page_help(STAFF, match("users")) == "/admin/help/users/"


# --- The setup wizard and the Restore review (#3196) -----------------------


def match_of_step(page):
    """The resolved request for one of the setup wizard's ``Page`` entries."""
    route = page.route.removeprefix("admin:")
    return match(route, **({"step": page.args[0]} if page.args else {}))


@pytest.mark.parametrize("page", setup_wizard.PAGES, ids=lambda page: page.key)
def test_each_setup_step_opens_its_own_section_of_the_setup_topic(page):
    """Its section is named for the step's key and headed by its label, so
    a new step needs its section (Stewardship UI spec, "Retiring About this
    page"); during setup too, the one topic the access gate admits."""
    slug, anchor = control.SETUP, page.key.replace("_", "-")
    topic = topics.load_topics()[slug]
    heading = next(s.title for s in topic.sections if s.anchor == anchor)
    assert heading == str(page.label)
    for closed in (None, "setup"):
        address = control.page_help(ADMINISTRATOR, match_of_step(page), closed)
        assert address == rendering.topic_url(slug, anchor)


def test_the_outside_pages_open_their_topics_by_hand():
    """A few by hand, and only for an Administrator: these are hers alone."""
    setup = "/admin/help/set-up-stewardship/"
    assert control.page_help(ADMINISTRATOR, match("setup"), "setup") == setup
    assert control.page_help(ADMINISTRATOR, match("setup_finishing"), "setup") == (
        setup + "#help-set-up-stewardship-finishing"
    )
    google = match("setup_credential", target="google_workspace")
    assert control.page_help(ADMINISTRATOR, google, "setup") == (
        setup + "#help-set-up-stewardship-google-workspace"
    )
    review = match("maintenance")
    assert control.page_help(ADMINISTRATOR, review, "maintenance") == (
        "/admin/help/held-emails/#help-held-emails-restore-review"
    )
    for actor in (STAFF, LEADER):
        assert control.page_help(actor, match("setup"), "setup") is None
        assert control.page_help(actor, review, "maintenance") is None
    # An argument no step has is no page.
    assert control.page_help(ADMINISTRATOR, match("setup_step", step="fax")) is None


def test_while_the_portal_is_closed_only_its_one_topic_is_offered():
    """A refusal drawn for another page carries no Help the gate refuses."""
    assert control.DURING == {"setup": control.SETUP, "maintenance": "held-emails"}
    assert control.page_help(ADMINISTRATOR, match("users"), "setup") is None
    assert control.page_help(ADMINISTRATOR, match("users"), "maintenance") is None
    assert control.page_help(ADMINISTRATOR, match("maintenance"), "setup") is None
    assert control.page_help(ADMINISTRATOR, match("setup"), "maintenance") is None
    # Held emails' own page is that topic's, so it keeps its Help.
    assert control.page_help(ADMINISTRATOR, match("held_emails"), "maintenance")
    assert control.page_help(ADMINISTRATOR, match("users")) is not None


def gate_answer(path, kind, principal, method="get"):
    """The access gate's answer for an Admin request while ``kind`` closes
    the portal; None lets the request through to its view."""
    request = getattr(RequestFactory(), method)(path)
    gate = access_gate.AccessGateMiddleware(lambda _request: None)
    return gate._unavailable(request, kind, True, principal)


@pytest.mark.parametrize("kind", ["setup", "maintenance"])
def test_the_gate_admits_only_the_one_topic_and_only_an_administrators_read(kind):
    """Its page and the panel's read, one address with no anchor. Not the
    help centre, another topic, a POST, or anyone but an Administrator, who
    get the gate's usual answers (the admin-portal spec's setup and Restore
    review routing; no SEC-R rule covers reading help). The address is
    compared exactly, so a case variant, which the topic route's slug still
    resolves, is refused too; a looser comparison would fail here."""
    slug = control.DURING[kind]
    own = rendering.topic_url(slug)
    assert gate_answer(own, kind, ADMINISTRATOR) is None
    assert gate_answer(own, kind, ADMINISTRATOR, "head") is None
    for other in (
        "/admin/help/",
        "/admin/help/users/",
        own + "x/",
        own.rstrip("/"),
        own.replace(slug, slug.upper()),
        own.replace(slug, slug.title()),
    ):
        answer = gate_answer(other, kind, ADMINISTRATOR)
        assert answer.status_code == 302, other
        assert answer["Location"] == f"/admin/{kind}", other
    assert gate_answer(own, kind, ADMINISTRATOR, "post").status_code == 503
    for reader in (STAFF, LEADER):
        assert gate_answer(own, kind, reader).status_code == 503
        assert gate_answer(own, kind, reader, "head").status_code == 503
    # The other closed state's topic stays closed.
    other_kind = "maintenance" if kind == "setup" else "setup"
    elsewhere = rendering.topic_url(control.DURING[other_kind])
    assert gate_answer(elsewhere, kind, ADMINISTRATOR).status_code == 302


@pytest.mark.parametrize("restored", [False, True], ids=["setup", "restore"])
def test_the_panel_and_topic_leave_out_the_closed_help_centre(restored):
    """No All help topics or Linked from while setup or a review closes the
    help centre: they would lead only back to the one open page."""
    closed = chrome("/admin/help/set-up-stewardship/") | (
        {"restored": True} if restored else {"setup_pending": True}
    )
    html = drawn("admin-page.html", "<p>Data.</p>", closed)
    assert "All help topics" not in html and "Open in full page" in html
    assert "All help topics" in drawn("admin-page.html", "<p>Data.</p>", chrome())

    def topic(admin_chrome):
        """The topic's full page, linked from one other topic."""
        return get_template("stewardship/help-topic.html").render(
            {
                "admin_chrome": admin_chrome | {"page_help": None},
                "topic": SimpleNamespace(title="Set up Stewardship", summary="S."),
                "body": "<p>Text.</p>",
                "linked_from": [("Topics", [{"url": "/admin/help/x/", "title": "X"}])],
            }
        )

    assert "Linked from" not in topic(closed)
    assert "Linked from" in topic(chrome())


CLOSED_BODY = (
    '<p><a href="{own}#help-x-y">Here</a>, <a href="{own}">top</a>,'
    ' <a href="/admin/help/users/#help-users-add">Users help</a>,'
    ' <a href="/admin/help/">Help</a>, <a href="/admin/system/logs/">System'
    ' <em>logs</em></a>, <a href="/admin/">Home</a> and'
    ' <a href="https://github.com/epiphany40223/parishkit/">the guide</a>.</p>'
)


@pytest.mark.parametrize("kind", ["setup", "maintenance"])
def test_a_closed_portals_topic_draws_its_other_admin_links_as_words(kind):
    """While setup or a review closes the portal, the one open topic keeps
    its own address and outside links; every other Admin link is drawn as
    its words, since it would only lead back (#3196). Open, all stay."""
    own = rendering.topic_url(control.DURING[kind])
    body = CLOSED_BODY.format(own=own)
    flag = {"restored": True} if kind == "maintenance" else {"setup_pending": True}
    page = engines["django"].from_string(
        '{% load stewardship %}{% help_links body "help-body" %}'
    )
    html = page.render({"body": body, "admin_chrome": chrome() | flag})
    assert re.findall(r'href="([^"]*)"', html) == [
        f"{own}#help-x-y",
        own,
        "https://github.com/epiphany40223/parishkit/",
    ]
    assert ", Users help, Help, System <em>logs</em>, Home and" in html
    assert page.render({"body": body, "admin_chrome": chrome()}) == body
    # A review closes the portal before setup does, as the gate checks them.
    both = chrome() | {"restored": True, "setup_pending": True}
    review = rendering.topic_url(control.DURING["maintenance"])
    drawn_both = page.render(
        {"body": CLOSED_BODY.format(own=review), "admin_chrome": both}
    )
    assert f'href="{review}"' in drawn_both


def test_held_emails_links_only_itself_during_a_review():
    """The real topic, as its page and as the panel's read, during a review:
    its System logs and Related links are words, not links that lead back
    to the Restore review."""
    held = topics.load_topics()["held-emails"]
    menu = downloaded(False) | {"restored": True}
    page = engines["django"].from_string(
        '{% load stewardship %}{% help_links body "help-body" %}'
    )
    full = page.render(
        help_views.topic_context(ADMINISTRATOR, held) | {"admin_chrome": menu}
    )
    panel = panel_topic("held-emails", menu).content.decode()
    for html in (full, panel):
        links = re.findall(r'href="([^"]*)"', html)
        assert all(link.startswith("/admin/help/held-emails/") for link in links)
        assert "System logs" in html and "How campaign mail works" in html
    # Open, the same topic links them.
    open_html = page.render(
        help_views.topic_context(ADMINISTRATOR, held)
        | {"admin_chrome": downloaded(False)}
    )
    assert 'href="/admin/help/how-campaign-mail-works/' in open_html


# --- Which pages draw it ----------------------------------------------------


ABOUT_PANEL = re.compile(r"{%\s*aboutpage\b")


@pytest.mark.parametrize("name", ADMIN_TEMPLATES)
def test_the_about_panel_is_found_wherever_a_page_draws_it(name):
    """``draws_about_panel`` reads a page's compiled nodes, in every branch:
    it finds each panel the template's text holds, and no other."""
    page = get_template(f"stewardship/{name}").template
    text = (TEMPLATES / name).read_text(encoding="utf-8")
    assert draws_about_panel(page) == bool(ABOUT_PANEL.search(text)), name


def test_no_about_panel_is_drawn_from_a_nested_template():
    """``draws_about_panel`` reads only the page's own template, not what it
    includes, so a panel in a partial (components/, widgets/, or a top-level
    one a page includes) would give its page both forms unseen: every panel
    stays in a page's own template, one that extends an Admin base."""
    page = re.compile(r"\A{% extends [^%]*'stewardship/admin-page\.html")
    partial = [
        name
        for name in ALL_ADMIN_TEMPLATES
        if ABOUT_PANEL.search(text := (TEMPLATES / name).read_text(encoding="utf-8"))
        and ("/" in name or not page.match(text))
    ]
    assert any("/" in name for name in ALL_ADMIN_TEMPLATES)
    assert partial == []


def test_only_the_help_panel_carries_data_help_topic():
    """The shared panel's contract asks for one data-help-topic on a page,
    the panel's own (tests/shared_ui/help_panel.py): a page's section hook
    is data-help-section alone, so a page that gains its Help control
    keeps the contract (#3196)."""
    hooks = [
        name
        for name in ALL_ADMIN_TEMPLATES
        if "data-help-topic=" in (TEMPLATES / name).read_text(encoding="utf-8")
    ]
    assert hooks == []
    panel = (TEMPLATES / "help-panel.html").read_text(encoding="utf-8")
    assert panel.count("data-help-topic") == 1


def chrome(address="/admin/help/users/"):
    """The least of a signed-in chrome that draws the shell and the help."""
    now = datetime(2054, 10, 1, tzinfo=UTC)
    return dict.fromkeys(("server_now", "idle_deadline", "absolute_deadline"), now) | {
        "home_url": "/admin/",
        "sections": [],
        "help_url": "/admin/help/",
        "account": {"name": "Lee, Morgan", "role": "Administrator"},
        "page_help": address,
    }


def drawn(base, content, admin_chrome):
    """A page on ``base`` with ``content``, as the template engine draws it."""
    source = (
        f"{{% extends 'stewardship/{base}' %}}{{% load stewardship %}}"
        f"{{% block heading %}}Users{{% endblock %}}{{% block content %}}{content}"
        "{% endblock %}"
    )
    context = {"admin_chrome": admin_chrome} if admin_chrome else {}
    return engines["django"].from_string(source).render(context)


def test_a_page_with_a_topic_draws_the_control_and_the_shared_panel():
    """The family's markup (contract_problems) and its two shared files."""
    html = drawn("admin-page.html", "<p>Data.</p>", chrome())
    assert help_panel.contract_problems(html) == []
    assert html.count('data-help-toggle="/admin/help/users/"') == 1
    assert 'data-help-base="/admin/help/"' in html
    assert html.count('<a href="/admin/help/users/" data-help-full') == 2
    assert html.count("/static/parishkit/help.js") == 1
    assert html.count("/static/parishkit/help.css") == 1
    # On the heading's line, in the help slot.
    slot = html.split('<div class="help-slot">', 1)[1].split("</div>", 1)[0]
    assert "data-help-toggle" in slot
    # The panel stands outside the shell, after it.
    assert html.index('class="shell') < html.index("data-help-panel")


@pytest.mark.parametrize("why", ["about-panel", "no-topic", "signed-out"])
def test_a_page_with_an_about_panel_or_no_topic_draws_neither(why):
    """No page has both forms (Stewardship UI spec, "Help"): a page that
    still draws its About panel keeps it alone until its batch retires it.
    Nor is either drawn without a topic the reader reads, or signed out."""
    admin_chrome = chrome(None if why == "no-topic" else "/admin/help/users/")
    content = "<p>Data.</p>"
    if why == "about-panel":
        content += '{% aboutpage "users" %}<p>About.</p>{% endaboutpage %}'
    html = drawn(
        "admin-page.html", content, None if why == "signed-out" else admin_chrome
    )
    for marker in ("data-help-toggle", "data-help-panel", "parishkit/help."):
        assert marker not in html
    if why == "about-panel":
        assert "About this page" in html


def test_a_page_that_draws_no_control_gets_no_panel():
    """The panel is never drawn without a Help control to give focus back
    to (UI-R-006): the page_help tag names no topic for a page whose
    template draws none (here one that replaces its base's help slot), so
    its base draws neither the panel nor help.js."""
    content = "{% endblock %}{% block help_control %}"
    html = drawn("admin-page.html", content, chrome())
    for marker in ("data-help-toggle", "data-help-panel", "parishkit/help."):
        assert marker not in html


def drawn_error(name, admin_chrome, **context):
    """``name`` (error.html or availability.html) as an Admin's refusal draws
    it, on the converted base its dynamic extends picks (#3076)."""
    return get_template(f"stewardship/{name}").render(
        {"admin": True, "admin_chrome": admin_chrome} | context
    )


@pytest.mark.parametrize(
    "name,context",
    [
        ("error.html", {"title": "Not available", "error_messages": ["Gone."]}),
        ("availability.html", {"setup": True}),
        ("availability.html", {"setup": False}),
    ],
    ids=["error", "availability-setup", "availability-restore"],
)
def test_an_admin_error_page_draws_one_control_and_one_panel(name, context):
    """A refusal on an Admin page keeps the failed page's Help (#3196): the
    control in its heading's help slot and the panel, once each, to the
    shared contract; with no topic, neither."""
    html = drawn_error(name, chrome(), **context)
    assert help_panel.contract_problems(html) == []
    assert html.count("data-help-toggle") == 1
    assert html.count("data-help-panel") == 1
    assert html.count("/static/parishkit/help.js") == 1
    slot = html.split('<div class="help-slot">', 1)[1].split("</div>", 1)[0]
    assert "data-help-toggle" in slot
    html = drawn_error(name, chrome(None), **context)
    for marker in ("data-help-toggle", "data-help-panel", "parishkit/help."):
        assert marker not in html


# --- The panel's read of a topic -----------------------------------------------


def read_topic(monkeypatch, actor, slug, **headers):
    """``help_topic``'s answer to ``actor``'s read of ``slug``; ``_reader``
    stands in for the session (the database tests use a real one)."""
    seen = {}

    def reader(request):
        """The signed-in reader, or the refusal of an ended session."""
        seen["passive"] = request.headers.get("X-ParishKit-Read") == "passive"
        if actor is None:
            raise signed_out()
        return actor

    monkeypatch.setattr(help_views, "_reader", reader)
    request = RequestFactory().get(f"/admin/help/{slug}/", **headers)
    return help_views.help_topic(request, slug), seen


def answer_problems(response):
    """The shared contract's problems with a Django response."""
    return help_panel.answer_problems(
        response.status_code, dict(response.items()), response.content.decode()
    )


@pytest.mark.parametrize("actor", EVERYONE, ids=lambda actor: str(actor.identity))
def test_the_panel_reads_each_topic_its_reader_sees_alone(monkeypatch, actor):
    """The topic alone: its title as an h3, its sections a level lower, and
    nothing the panel may not hold; never stored."""
    for topic in access.visible(actor, topics.load_topics().values()):
        response, seen = read_topic(monkeypatch, actor, topic.slug, **PANEL_READ)
        assert seen == {"passive": True}
        assert response.status_code == 200, topic.slug
        assert answer_problems(response) == [], topic.slug
        text = response.content.decode()
        assert text.lstrip().startswith(f"<h3>{topic.title}</h3>")
        assert "<h2" not in text and "<h3" not in text.lstrip()[4:], topic.slug
        assert response["Vary"] == "X-ParishKit-Region"
        body = rendering.topic_html(topic.slug, actor, panel=True)
        assert body in text


def test_the_panel_draws_a_topics_headings_a_level_lower():
    """## is an h4 and ### an h5 under the panel's h2 and the topic's h3;
    the ids are the full page's, so a Help control's anchor finds them."""
    page = rendering.topic_html("review-one-at-a-time", STAFF)
    panel = rendering.topic_html("review-one-at-a-time", STAFF, panel=True)
    assert '<h2 id="help-review-one-at-a-time-pages">' in page
    assert '<h4 id="help-review-one-at-a-time-pages">' in panel
    assert panel.replace("<h4", "<h2").replace("</h4>", "</h2>") == page
    found = topics.parse_topic(
        "users",
        "---\ntitle: U\naudience: it\nsummary: S.\npages: [users]\n"
        "roles: [administrator]\nphase: any\ngroup: page\n---\n"
        "## A {#a}\n\n### B {#b}\n",
    )[0]
    html = rendering.sanitize(
        rendering.draw(found, ADMINISTRATOR, {"users": found}, rendering.PANEL_LEVELS)
    )
    assert html == '<h4 id="help-users-a">A</h4>\n<h5 id="help-users-b">B</h5>\n'


def downloaded(value, actor=ADMINISTRATOR):
    """``actor``'s menu in a Testing draft, before (``value`` False) or after
    the first ParishSoft download: what ``menu_link`` reads of the chrome."""
    values = {"modules": ["financial", "ministry"]}
    campaign = SimpleNamespace(
        pk=UUID(int=3202),
        state="draft",
        ever_active=False,
        structural_locked=False,
        active_configuration=SimpleNamespace(values=values),
    )
    configuration = SimpleNamespace(mode="testing")
    state = admin_context.menu_state(campaign, configuration, value)
    admin = actor is ADMINISTRATOR
    items = admin_context._navigation_items(
        actor, admin, campaign, configuration, state.parishsoft_data
    )
    return {"entries": {item.name: item for item in items}, "menu_state": state}


def panel_topic(slug, menu, actor=ADMINISTRATOR):
    """The panel's answer for ``slug`` with ``menu`` in the request's chrome,
    given as the context, since a request without a session has none."""
    context = help_views.panel_context(actor, topics.load_topics()[slug])
    request = RequestFactory().get(f"/admin/help/{slug}/", **PANEL_READ)
    response = help_views._panel_answer(request, context | {"admin_chrome": menu})
    response["Cache-Control"] = "no-store"
    return response


GREYED = re.compile(
    r'<span class="disabled-control"><a class="disabled-control-link" role="link"'
    r' aria-disabled="true" tabindex="0" aria-describedby="([^"]+)" data-menu-tip>'
    r'(.*?)</a><span class="admin-tip" id="\1" role="tooltip">([^<]+)</span></span>'
)


def test_the_panel_greys_out_a_link_the_menu_greys_out():
    """Navigation rule 6 holds in the panel as on the topic's own page
    (#3202): the greyed control with the menu's reason, in place of the
    link; an ordinary link again once the menu offers the page."""
    link = '<a href="/admin/parish/ministries/">Ministries</a>'
    menu = downloaded(True)
    assert menu["entries"]["ministries"].url == "/admin/parish/ministries/"
    html = panel_topic("users", menu).content.decode()
    assert link in html and not GREYED.search(html)
    menu = downloaded(False)
    response = panel_topic("users", menu)
    html = response.content.decode()
    assert link not in html
    reason = str(menu["entries"]["ministries"].reason)
    assert reason
    assert GREYED.findall(html) == [
        ("help-users-link-ministries-1-tip", "Ministries", reason)
    ]
    assert answer_problems(response) == []


@pytest.mark.parametrize("actor", EVERYONE, ids=lambda actor: str(actor.identity))
def test_the_panels_links_are_the_full_pages_for_every_reader(actor):
    """Each topic a person reads has the same links in the panel as on its
    own page, greyed or not, with the same words and reasons; so a page the
    role never sees is drawn the same way in both."""
    menu = downloaded(False, actor)
    page = engines["django"].from_string(
        '{% load stewardship %}{% help_links body "help-body" %}'
    )
    greyed = 0
    for slug, topic in topics.load_topics().items():
        if not access.sees(actor, topic):
            continue
        context = help_views.topic_context(actor, topic) | {"admin_chrome": menu}
        full, panel = page.render(context), panel_topic(slug, menu, actor)
        drawn_links = [
            (
                re.findall(r'<a href="([^"]*)">(.*?)</a>', html, re.S),
                [(words, reason) for _tip, words, reason in GREYED.findall(html)],
            )
            for html in (full, panel.content.decode())
        ]
        assert drawn_links[0] == drawn_links[1], slug
        greyed += len(drawn_links[0][1])
    # A leader's menu greys nothing their topics link.
    assert bool(greyed) == (actor not in (LEADER, LEADS_NOTHING))


def test_the_panel_reads_the_menu_from_its_own_request(monkeypatch):
    """The fragment is rendered with the request, so the context processors
    give it the chrome of the person reading it."""
    seen = []

    def chrome(request):
        """The stand-in chrome of the request the view was given."""
        seen.append(request.path)
        return {"admin_chrome": downloaded(False)}

    engine = engines["django"].engine
    real = engine.template_context_processors
    swapped = tuple(
        chrome if each is admin_context.portal_chrome else each for each in real
    )
    assert chrome in swapped
    monkeypatch.setitem(engine.__dict__, "template_context_processors", swapped)
    response, _seen = read_topic(monkeypatch, ADMINISTRATOR, "users", **PANEL_READ)
    assert response.status_code == 200
    assert seen == ["/admin/help/users/"]
    assert len(GREYED.findall(response.content.decode())) == 1
    assert answer_problems(response) == []


@pytest.mark.parametrize("slug", sorted(topics.load_topics()))
def test_every_topics_greyed_links_keep_the_panels_contract(slug):
    """With every menu page greyed out, each topic's answer still keeps the
    shared contract: its ids are unique and its own (answer_problems). Nor
    does one meet an id a page gives its own greyed controls, which never
    begin as a topic's do."""
    entries = {
        name: SimpleNamespace(url=None, reason=navigation.ARCHIVED)
        for name in navigation.MENU_NAMES
    }
    menu = downloaded(False) | {"entries": entries}
    response = panel_topic(slug, menu)
    assert answer_problems(response) == [], slug
    html = response.content.decode()
    greyed = [tip for tip, _label, _reason in GREYED.findall(html)]
    own = {f"{name.replace('_', '-')}-link-tip" for name in navigation.MENU_NAMES}
    assert all(tip.startswith(f"help-{slug}-link-") for tip in greyed)
    assert not own & set(greyed)


def test_the_open_panels_ids_are_apart_from_the_pages_own():
    """A page with its own greyed link to the same page, and the topic moved
    into its panel: no id is doubled, so each control names its own tip."""
    menu = downloaded(False)
    content = '<p>{% menu_link "ministries" "Ministries" %}</p>'
    page = drawn("admin-page.html", content, chrome() | menu)
    topic = panel_topic("users", menu).content.decode()
    (own,), (inside,) = GREYED.findall(page), GREYED.findall(topic)
    assert own[0] == "ministries-link-tip" != inside[0]
    ids = re.findall(r'\bid="([^"]+)"', page + topic)
    assert len(ids) == len(set(ids))


def test_an_ended_session_is_a_401_the_panel_names(monkeypatch):
    """The panel says the session ended (UI-S-003), and is never redirected."""
    response, seen = read_topic(monkeypatch, None, "users", **PANEL_READ)
    assert seen == {"passive": True}
    assert response.status_code == 401
    assert json.loads(response.content) == {"error": "signed_out"}
    assert answer_problems(response) == []


@pytest.mark.parametrize(
    "actor,slug,status",
    [(STAFF, "users", 403), (LEADS_NOTHING, "ministry-requests", 403)]
    + [(ADMINISTRATOR, "no-such-topic", 404)],
)
def test_a_topic_the_reader_may_not_read_is_refused_not_shown(
    monkeypatch, actor, slug, status
):
    """A refusal is the page's own, never the panel's fragment, so the panel
    says the topic could not be loaded; no word of the topic is in it."""
    response, _seen = read_topic(monkeypatch, actor, slug, **PANEL_READ)
    assert response.status_code == status
    assert "X-ParishKit-Region" not in response
    assert answer_problems(response) == []
    if slug in topics.load_topics():
        assert topics.load_topics()[slug].summary not in response.content.decode()


def test_a_page_load_renews_the_sign_in_and_the_panels_read_does_not(monkeypatch):
    """Only the panel's automatic read is passive; the topic's own page is
    an ordinary page load."""
    calls = []
    monkeypatch.setattr(
        help_views,
        "authenticated_admin",
        lambda request, **kwargs: calls.append(kwargs["activity"]) or ADMINISTRATOR,
    )
    monkeypatch.setattr(help_views, "runtime", lambda: SimpleNamespace(store=None))
    for headers in (PANEL_READ, {}):
        help_views._reader(RequestFactory().get("/admin/help/users/", **headers))
    assert calls == [False, True]
