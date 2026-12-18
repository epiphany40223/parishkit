"""The help centre and its topic pages (#2614), without a database.

What each role's centre holds, the campaign's phase, the search's words, the
menu's foot and the two pages as drawn. ``database/test_admin_help_postgresql``
opens them through the portal.
"""

import re
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.template.loader import render_to_string
from django.urls import resolve, reverse

from parishkit.stewardship.accounts import admin_context, help_views
from parishkit.stewardship.accounts import admin_navigation as navigation
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.accounts.role_refusal import RoleDenied
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.help import access, centre, rendering, topics
from parishkit.stewardship.web.refusals import AccessDenied

ADMINISTRATOR = Principal(UUID(int=1), frozenset({"administrator"}))
STAFF = Principal(UUID(int=2), frozenset({"staff"}))
LEADER = Principal(UUID(int=3), frozenset({"ministry_leader"}), frozenset({7}))
# A Ministry leader who leads no Ministry now, so opens no page but Home.
LEADS_NOTHING = Principal(UUID(int=4), frozenset({"ministry_leader"}))
EVERYONE = [ADMINISTRATOR, STAFF, LEADER, LEADS_NOTHING]


def campaign(state):
    """The current campaign, by its state."""
    return SimpleNamespace(
        state=state, active_configuration=SimpleNamespace(name="Stewardship <2055>")
    )


def page(actor, state=None):
    """The help centre as ``actor`` sees it in a campaign's ``state``."""
    current = campaign(state) if state else None
    return render_to_string(
        "stewardship/help-centre.html", help_views.centre_context(actor, current)
    )


def addresses(html):
    """The addresses a page's body links, without their anchors."""
    body = re.split(r'<main\b[^>]*\bid="main"', html, maxsplit=1)[1]
    body = body.partition("</main>")[0]
    return {link.partition("#")[0] for link in re.findall(r'href="([^"]*)"', body)}


@pytest.mark.parametrize("actor", EVERYONE)
def test_the_centre_links_every_topic_its_reader_sees_and_no_other(actor):
    """Role-filtered by the one helper, and nothing a reader may read is missed."""
    seen = {
        rendering.topic_url(topic.slug)
        for topic in access.visible(actor, topics.load_topics().values())
    } - {rendering.topic_url(centre.GLOSSARY)}
    own = {link for link in addresses(page(actor)) if link.startswith("/admin/help/")}
    # The glossary's entries are on the page itself; its terms link each other.
    assert own - {rendering.topic_url(centre.GLOSSARY)} == seen


def test_each_role_has_its_parts():
    """A leader's centre holds no phase, no IT topic and no Administrator's step."""
    parts = {
        actor: (
            [guide.phase for guide in found.guides],
            [audience.key for audience in found.audiences],
        )
        for actor in EVERYONE
        for found in [centre.centre(actor)]
    }
    assert parts == {
        ADMINISTRATOR: (["before", "during", "after"], ["staff", "it"]),
        STAFF: (["during", "after"], ["staff"]),
        LEADER: ([], ["staff"]),
        # Their start page is the one page they open.
        LEADS_NOTHING: ([], ["staff"]),
    }
    for actor in EVERYONE:
        assert centre.centre(actor).start and centre.centre(actor).leaders
        assert centre.centre(actor).glossary.terms
    assert "Keep a copy" in page(ADMINISTRATOR)
    assert "Keep a copy" not in page(STAFF)
    assert "For IT staff" in page(ADMINISTRATOR)
    assert "For IT staff" not in page(STAFF)


def test_a_reader_searches_only_what_they_may_read():
    """Words of an Administrator's section, or topic, are not in Staff's page."""
    assert " archive" in page(ADMINISTRATOR) and " archive" not in page(STAFF)
    assert " oauth" not in page(LEADER) and " api" not in page(LEADER)


@pytest.mark.parametrize(
    "state,phase",
    [
        ("draft", "before"),
        ("scheduled", "before"),
        ("active", "during"),
        ("closed", "after"),
        ("archived", "after"),
        ("purging", None),
        ("purge_cleanup_failed", None),
        ("purged", None),
        (None, None),
    ],
)
def test_the_campaigns_phase_is_marked_from_its_state(state, phase):
    """One phase is marked when the state is certain; otherwise none is."""
    assert centre.phase_of(campaign(state) if state else None) == phase
    html = page(ADMINISTRATOR, state)
    assert (
        html.count("You are here") == html.count('aria-current="step"') == bool(phase)
    )
    assert ("Stewardship &lt;2055&gt;" in html) == bool(phase)
    if phase:
        marked = html.split('aria-current="step"')[1].partition("</h3>")[0]
        assert rendering.topic_url(centre.GUIDES[phase]) in marked


def test_every_campaign_state_is_known():
    """A new state is given a phase, or none, on purpose."""
    known = next(
        constraint.condition
        for constraint in Campaign._meta.constraints
        if constraint.name == "campaign_known_state"
    )
    states = set(dict(known.children)["state__in"])
    assert set(centre.PHASES) <= states
    assert states - set(centre.PHASES) == {"purging", "purge_cleanup_failed", "purged"}


def test_staff_before_the_campaign_are_told_so_and_no_card_is_marked():
    """The Before guide is the Administrators'; Staff still read where it is."""
    html = page(STAFF, "draft")
    assert "has not started." in html and "You are here" not in html
    assert "has not started." not in page(LEADER, "draft")


def test_a_leaders_guide_comes_before_the_topics():
    for actor, first in ((LEADER, True), (STAFF, False), (ADMINISTRATOR, False)):
        html = page(actor)
        assert (
            html.index('id="help-leaders"') < html.index('id="help-topics"')
        ) == first
        assert html.count('id="help-leaders"') == 1


def test_the_guide_is_placed_and_its_steps_link_their_sections():
    """Every step's anchor is a heading its own topic's page draws."""
    assert set(topics.load_topics()) >= centre.PLACED
    for actor in EVERYONE:
        found = centre.centre(actor)
        for guide in [*found.guides, found.leaders]:
            assert guide.steps
            for step in guide.steps:
                url, _hash, anchor = step.url.partition("#")
                assert url == guide.url
                slug = resolve(url).kwargs["topic"]
                assert f'id="{anchor}"' in rendering.topic_html(slug, actor)


def test_glossary_entries_are_drawn_without_their_headings():
    html = page(ADMINISTRATOR)
    entry = html.split('id="help-glossary-production"')[1].partition("</div>")[0]
    assert "<dt>Production</dt>" in entry and "<h2" not in entry
    assert "The campaign is real" in entry
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids))


def found_by(actor, *words):
    """The titles of the items whose words each of ``words`` starts one of."""
    shown = centre.centre(actor)
    steps = [step for guide in (*shown.guides, shown.leaders) for step in guide.steps]
    groups = [group for audience in shown.audiences for group in audience.groups]
    listed = [item for group in groups for item in group.items]
    return [
        item.title
        for item in (shown.start, *steps, *listed, *shown.glossary.terms)
        if all(f" {word}" in item.words for word in words)
    ]


@pytest.mark.parametrize("actor", EVERYONE)
def test_headings_summaries_and_introductions_are_found(actor):
    """Whatever the page says, of a card or over a list, finds its items."""
    shown = centre.centre(actor)
    terms = [term.title for term in shown.glossary.terms]
    assert found_by(actor, "glossary")[-len(terms) :] == terms
    assert found_by(actor, "words", "portal", "uses")[-len(terms) :] == terms
    started = found_by(actor, "getting", "started")
    assert started[0] == shown.start.title
    # Every guide's step, under the heading; a topic that names Getting
    # started (Your start page, on Home's card) is found too.
    assert set(started) >= {
        step.title for guide in shown.guides for step in guide.steps
    }
    # The leaders' introduction, and every guide's summary.
    steps = [step.title for step in shown.leaders.steps]
    assert found_by(actor, "all", "you", "need")[: len(steps)] == steps
    for guide in (*shown.guides, shown.leaders):
        words = centre.search_words(guide.summary).split()
        assert set(found_by(actor, *words)) >= {step.title for step in guide.steps}
    for audience in shown.audiences:
        for group in audience.groups:
            over = centre.search_words("Topics", audience.title, group.label).split()
            assert set(found_by(actor, *over)) >= {item.title for item in group.items}


def test_steps_have_their_summaries_and_badges():
    """From the guide's front matter and its Ask IT callouts."""
    steps = {
        step.url.partition("#help-")[2]: (step.summary, str(step.badge))
        for guide in centre.centre(ADMINISTRATOR).guides
        for step in guide.steps
    }
    assert steps["before-the-campaign-set-up"] == (
        "The setup wizard walks through each connection.",
        "IT staff",
    )
    assert steps["during-the-campaign-wrong"] == ("", "Ask IT")
    assert steps["before-the-campaign-go-live"] == ("", "")
    assert [badge for _summary, badge in steps.values() if badge] == [
        "IT staff",
        "Ask IT",
    ]
    assert "When something looks wrong" in found_by(ADMINISTRATOR, "ask", "it")
    html = page(ADMINISTRATOR)
    assert '<span class="badge badge-neutral">IT staff</span>' in html
    assert "The setup wizard walks through each connection.</span>" in html
    # The step is the Administrators', and so are its line and its badge.
    assert "The setup wizard" not in page(STAFF)
    assert "Queue, sent mail" in html and "Queue, sent mail" not in page(STAFF)


def test_the_guides_summaries_promise_only_what_their_readers_do():
    """Staff are not offered the Administrators' sections of a guide they read."""
    cards = {guide.phase: guide.summary for guide in centre.centre(STAFF).guides}
    assert "mail" not in cards["during"] and "copy" not in cards["after"]


def test_glossary_terms_say_which_topics_use_them():
    """Only the reader's topics, in the sections they see, and never itself."""

    def used(actor):
        """Each term's topics, for ``actor``."""
        return {t.title: t.used_in for t in centre.centre(actor).glossary.terms}

    everything = used(ADMINISTRATOR)
    assert everything["Commitment period"] == (
        "Campaign settings",
        "Ministry requests",
    )
    assert everything["Stage"] == (
        "Additional information",
        "Census changes",
        "Limitations",
        "Ministry requests",
        "Pledges",
        "Response dashboard",
        "Review one at a time",
        "Review work overview",
        "Timeline",
        "Using the review lists",
        "Your start page",
    )
    assert everything["Testing recipient"] == (
        "Before the campaign",
        "How Stewardship works",
        "How campaign mail works",
        "Pages and emails",
        "Parish settings",
        "Pause and resume mail",
        "Report emails",
        "Sent mail",
        "Users",
    )
    for actor in EVERYONE:
        titles = {
            topic.title
            for topic in access.visible(actor, topics.load_topics().values())
        }
        found = used(actor)
        assert set().union(*found.values()) <= titles - {"Glossary"}
    # A leader's Ministry requests does not mention the commitment period.
    assert used(LEADER)["Commitment period"] == ()
    # Staff read the concept topic, not the Administrators' WorkGroup page.
    assert used(STAFF)["WorkGroup"] == ("How campaign mail works",)
    assert "Used in Before the campaign, How Stewardship works" in page(ADMINISTRATOR)
    entry = page(LEADER).split('id="help-glossary-commitment-period"')[1]
    assert "Used in" not in entry.partition("</div>")[0]


def test_glossary_terms_link_each_other_on_the_page():
    for actor in EVERYONE:
        html = page(actor)
        assert 'href="/admin/help/glossary/#' not in html
        for anchor in re.findall(r'href="#([^"]*)"', html):
            assert f'id="{anchor}"' in html
        assert 'href="#help-glossary-testing-recipient"' in html


def test_the_audience_filter_is_drawn_for_two_audiences_only():
    """Its values are the panels' own; a reader of one audience has no filter."""
    html = page(ADMINISTRATOR)
    values = re.findall(r'name="help-show" value="(\w*)"', html)
    panels = re.findall(r'data-help-audience="(\w+)"', html)
    assert values == ["", "staff", "it"] and panels == ["staff", "it"]
    for actor in (STAFF, LEADER, LEADS_NOTHING):
        assert "help-show" not in page(actor)
        assert 'data-help-audience="it"' not in page(actor)


def test_a_staff_topic_only_administrators_read_says_so():
    """The label is of its readers; a topic others read has its audience's."""
    labels = {
        slug: str(centre.audience_label(topic))
        for slug, topic in topics.load_topics().items()
    }
    assert labels["before-the-campaign"] == "For Administrators"
    assert labels["during-the-campaign"] == "For Staff and Ministry leaders"
    assert labels["connect-parishsoft"] == "For IT staff"


def test_search_words_are_folded_and_split():
    assert centre.search_words("Don't élan", "ÉLAN 2 a_b") == " 2 a b don elan t"


def test_topics_are_grouped_by_menu_group_in_its_order(tmp_path):
    front = (
        "---\ntitle: {title}\naudience: staff\nsummary: S.\npages: [{page}]\n"
        "roles: [administrator]\nphase: any\ngroup: page\n---\nWords.\n"
    )
    for title, key in (
        ("Z logs", "logs"),
        ("B go", "go_live"),
        ("A go", "campaign_settings"),
        # Home is a page of no menu group.
        ("Plain", "index"),
    ):
        slug = title.lower().replace(" ", "-")
        (tmp_path / f"{slug}.md").write_text(front.format(title=title, page=key))
    found, problems = topics.read_topics(tmp_path)
    assert problems == []
    reader = access.reader("administrator")
    groups = centre._audience("staff", found.values(), reader).groups
    assert [(str(g.label), [item.title for item in g.items]) for g in groups] == [
        ("General", ["Plain"]),
        ("Campaign setup", ["A go", "B go"]),
        ("System", ["Z logs"]),
    ]
    assert centre._audience("it", found.values(), reader) is None


@pytest.mark.parametrize(
    "slug,actor,kind,words",
    [
        ("connect-parishsoft", STAFF, RoleDenied, "for Administrators."),
        ("during-the-campaign", LEADER, RoleDenied, "for Administrators and Staff."),
        ("ministry-requests", LEADS_NOTHING, AccessDenied, None),
        # A Staff member without the Family pledges designation (#3018) is
        # told the topic's page needs it, as the page itself says.
        ("pledges", STAFF, RoleDenied, "designated to see individual Family pledges"),
        ("pledges", LEADER, RoleDenied, "for Administrators and Staff."),
    ],
)
def test_a_topic_is_refused_for_the_role_its_readers_have(slug, actor, kind, words):
    """A leader's topic is refused only to a leader of nothing: scope, not role."""
    error = help_views._refusal(topics.load_topics()[slug], actor)
    assert type(error) is kind
    if words:
        assert words in str(error.refusal.message)


@pytest.mark.parametrize("actor", EVERYONE)
def test_a_topic_page_names_itself_and_its_audience(actor):
    for topic in access.visible(actor, topics.load_topics().values()):
        html = render_to_string(
            "stewardship/help-topic.html", help_views.topic_context(actor, topic)
        )
        assert f"<h1>{topic.title}</h1>" in html
        assert f"<title>{topic.title}</title>" in html
        assert f">{centre.audience_label(topic)}</span>" in html
        assert rendering.topic_html(topic.slug, actor) in html


def test_ask_it_callouts_are_drawn():
    topic = topics.load_topics()["before-the-campaign"]
    html = help_views.topic_context(ADMINISTRATOR, topic)["body"]
    assert "<blockquote>" in html and "<strong>Ask IT:</strong>" in html


@pytest.mark.parametrize("actor", EVERYONE)
def test_the_sidebars_foot_offers_help_to_every_role(actor):
    """Every role reads some topic, so every role's sidebar has Help in its foot."""
    for url_name, current in (("help", "page"), ("help_topic", "true"), ("logs", None)):
        match = SimpleNamespace(url_name=url_name, namespace="admin")
        entry = admin_context.help_entry(actor, match)
        assert entry["help_url"] == reverse("admin:help") == "/admin/help/"
        assert entry["help_current"] == current
    # A page of another namespace marks nothing.
    match = SimpleNamespace(url_name="help", namespace="family")
    assert admin_context.help_entry(actor, match)["help_current"] is None


def test_a_role_with_no_topic_is_offered_no_help(monkeypatch):
    """Help is offered to those who read some topic, and to nobody else."""
    monkeypatch.setattr(topics, "load_topics", dict)
    assert admin_context.help_entry(STAFF, None) == {
        "help_url": None,
        "help_current": None,
    }


def test_the_sidebars_foot_draws_help_after_the_menu_and_before_sign_out():
    """The shell draws Help below the groups, marked as the page places it."""
    match = SimpleNamespace(url_name="help_topic", namespace="admin")
    html = render_to_string(
        "stewardship/admin-shell.html",
        {
            "admin_chrome": {"home_url": "/admin/", "sections": []}
            | admin_context.help_entry(STAFF, match)
        },
    )
    help_link = '<a href="/admin/help/" aria-current="true">Help</a>'
    assert html.index('aria-label="Administration"') < html.index(help_link)
    assert html.index(help_link) < html.index("Sign out")
    # During initial setup the chrome has no Help.
    bare = render_to_string(
        "stewardship/admin-shell.html",
        {"admin_chrome": {"setup_pending": True, "setup_url": "/admin/setup"}},
    )
    assert "/admin/help/" not in bare and "nav-foot" not in bare


def test_the_help_pages_trail():
    """Home, Help, then the topic; Help is a page of no group, offered in the foot."""
    assert navigation.PAGES["help"].parent is None
    assert "help" not in navigation.MENU_NAMES
    assert set(navigation.PAGES) >= topics.HELP_PAGES
    match = resolve("/admin/help/glossary/")
    _sections, trail = navigation.build(match, [])
    assert [(str(crumb["label"]), crumb["url"]) for crumb in trail] == [
        ("Home", "/admin/"),
        ("Help", "/admin/help/"),
        ("Help topic", None),
    ]
