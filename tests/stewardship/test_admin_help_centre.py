"""The help centre and its topic pages (#2614), without a database.

What each role's centre holds, the campaign's phase, the search's words, the
menu's foot and the two pages as drawn. ``database/test_admin_help_postgresql``
opens them through the portal.
"""

import re
from dataclasses import replace
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.template.loader import render_to_string
from django.urls import resolve, reverse

from parishkit.stewardship.accounts import admin_context, help_views
from parishkit.stewardship.accounts import admin_navigation as navigation
from parishkit.stewardship.accounts.policy import Principal, role_level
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
            [guide.title for guide in found.roles],
            [part.key for part in found.questions],
            [audience.key for audience in found.audiences],
        )
        for actor in EVERYONE
        for found in [centre.centre(actor)]
    }
    leaders = "For Ministry leaders"
    assert parts == {
        # Their own role's topic first, then the others' (#3196).
        ADMINISTRATOR: (
            ["before", "during", "after"],
            ["For Administrators", "For Staff", leaders],
            ["staff", "it"],
            ["staff", "it"],
        ),
        STAFF: (["during", "after"], ["For Staff", leaders], ["staff"], ["staff"]),
        LEADER: ([], [leaders], ["staff"], ["staff"]),
        # Their start page is the one page they open.
        LEADS_NOTHING: ([], [leaders], ["staff"], ["staff"]),
    }
    for actor in EVERYONE:
        found = centre.centre(actor)
        assert found.intro[0].title == "How Stewardship works"
        assert found.glossary.terms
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
        guides = {guide.phase: guide for guide in centre.centre(ADMINISTRATOR).guides}
        assert guides[phase].url in marked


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


PARTS = ("help-start", "help-roles", "help-questions", "help-pages", "help-glossary")


@pytest.mark.parametrize("actor", EVERYONE)
def test_the_parts_come_in_the_groups_order_with_a_link_to_each(actor):
    """Getting started, By role, Questions, Page help and the glossary, as
    Stewardship's UI spec, "The help centre", orders them; the line of links
    over the search jumps to each part the page has, in the same order."""
    html = page(actor)
    drawn = [part for part in PARTS if f'<h2 id="{part}"' in html]
    assert drawn == sorted(drawn, key=lambda part: html.index(f'<h2 id="{part}"'))
    line = html.partition('class="help-parts"')[2].partition("</nav>")[0]
    assert re.findall(r'href="#([^"]+)"', line) == drawn
    assert html.index("</nav>", html.index('class="help-parts"')) < html.index(
        'id="help-search"'
    )
    # Everyone reads a topic of each group.
    assert drawn == list(PARTS)
    assert "Topics</h2>" not in html


@pytest.mark.parametrize("actor", EVERYONE)
def test_the_steps_link_their_sections(actor):
    """Every guide's and role topic's step is a heading its topic's page draws."""
    found = centre.centre(actor)
    for guide in [*found.guides, *found.roles]:
        assert guide.steps
        for step in guide.steps:
            url, _hash, anchor = step.url.partition("#")
            assert url == guide.url
            slug = resolve(url).kwargs["topic"]
            assert f'id="{anchor}"' in rendering.topic_html(slug, actor)


@pytest.mark.parametrize("actor", EVERYONE)
def test_each_question_the_reader_sees_links_its_answer(actor):
    """Questions lists every ## heading of a question topic its reader sees,
    under its audience's label, and nothing else."""
    seen = access.visible(actor, topics.load_topics().values())
    expected = [
        rendering.topic_url(topic.slug, section.anchor)
        for audience in centre.AUDIENCES
        for topic in sorted(seen, key=lambda topic: topic.title)
        if topic.group == "faq" and topic.audience == audience
        for section in topic.sections
        if section.title and role_level(actor.roles) in section.roles
    ]
    found = centre.centre(actor).questions
    assert [item.url for part in found for item in part.items] == expected
    assert all(item.title.endswith("?") for part in found for item in part.items)
    html = page(actor)
    questions = html.partition('<h2 id="help-questions"')[2].partition(
        "</section>\n  </div>"
    )[0]
    assert ">For Staff and Ministry leaders</span>" in questions
    # Questions for IT staff is an Administrator's alone.
    assert (">For IT staff</span>" in questions) is (actor is ADMINISTRATOR)
    for url in expected:
        assert f'href="{url}"' in questions
    # A leader reads only the questions kept to no role.
    if actor is LEADER:
        assert [item.title for part in found for item in part.items] == [
            "What is a DUID, and what does New Member mean?"
        ]


def test_glossary_entries_are_drawn_without_their_headings():
    html = page(ADMINISTRATOR)
    entry = html.split('id="help-glossary-production"')[1].partition("</div>")[0]
    assert "<dt>Production</dt>" in entry and "<h2" not in entry
    assert "The campaign is real" in entry
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids))


def found_by(actor, *words):
    """The titles of the items whose words each of ``words`` starts one of,
    in the page's order."""
    shown = centre.centre(actor)
    guides = [
        item
        for guide in shown.guides
        for item in (*guide.steps, *guide.more, guide.problems)
        if item
    ]
    roles = [step for guide in shown.roles for step in guide.steps]
    questions = [item for part in shown.questions for item in part.items]
    groups = [group for audience in shown.audiences for group in audience.groups]
    listed = [item for group in groups for item in group.items]
    return [
        item.title
        for item in (
            *shown.intro,
            *guides,
            *roles,
            *questions,
            *listed,
            *shown.glossary.terms,
        )
        if all(f" {word}" in item.words for word in words)
    ]


@pytest.mark.parametrize("actor", [ADMINISTRATOR, STAFF])
@pytest.mark.parametrize(
    "typed",
    [
        "divorced",
        "separated",
        "husband died",
        "passed away",
        "our son moved out",
        "daughter",
        "forwarded",
        "unsubscribe",
        "take me off the list",
        "privacy",
        "Why do you have my data?",
        "somebody else filled in our form",
        "neighbor",
        "wrong address",
        "confirmation",
        "what did I answer",
        "delete what I wrote",
        "illness",
        "wrong Ministry",
        "take us out",
        "pledge by phone",
        "former husband",
        # What a Family writes in a reply to the invitation (#4389).
        "reply",
        "scam",
        "link doesn't work",
        "forwarded it to my wife",
        "moved away",
        "joined another parish",
        "not Catholic",
        "never registered",
        "already pledged",
        "bank transfer",
        "out of office",
        "no longer monitored",
    ],
)
def test_a_callers_own_words_find_the_phone_topic(actor, typed):
    """Whoever answers the phone types what the caller says (#4249). The search
    has no list of synonyms, so the topic must hold the words themselves."""
    words = centre.search_words(typed).split()
    assert "Phone calls and paper forms" in found_by(actor, *words)


@pytest.mark.parametrize("actor", [ADMINISTRATOR, replace(STAFF, pledges=True)])
@pytest.mark.parametrize(
    ("typed", "title"),
    [
        ("Jr.", "Census changes"),
        ("Apt", "Census changes"),
        ("moved out", "Census changes"),
        ("spelling", "Census changes"),
        ("capitals", "Census changes"),
        ("different amount", "Pledges"),
        ("second pledge", "Pledges"),
        ("not seen", "Pledges"),
    ],
)
def test_what_a_typist_looks_for_finds_the_lists_topic(actor, typed, title):
    """Whoever types into ParishSoft searches for the value in hand (#4360).
    Of Staff, only those who may work on pledges find their topic."""
    words = centre.search_words(typed).split()
    assert title in found_by(actor, *words)


def test_staff_read_the_day_before_a_reminder():
    """Staff do its first steps, and link no page only Administrators open."""
    title = "The day before a reminder"
    for actor in (ADMINISTRATOR, STAFF):
        during = next(g for g in centre.centre(actor).guides if g.phase == "during")
        assert title in [step.title for step in during.steps]
    html = rendering.topic_html("during-the-campaign", STAFF)
    section = html.partition(f">{title}</h2>")[2].partition("<h2")[0]
    assert "paper form" in section and "First an Administrator" in section
    assert reverse("admin:deliveries") not in section
    assert reverse("admin:deliveries") in rendering.topic_html(
        "during-the-campaign", ADMINISTRATOR
    )


@pytest.mark.parametrize("actor", EVERYONE)
def test_headings_summaries_and_introductions_are_found(actor):
    """Whatever the page says, of a card or over a list, finds its items."""
    shown = centre.centre(actor)
    terms = [term.title for term in shown.glossary.terms]
    assert found_by(actor, "glossary")[-len(terms) :] == terms
    assert found_by(actor, "words", "portal", "uses")[-len(terms) :] == terms
    started = found_by(actor, "getting", "started")
    assert started[: len(shown.intro)] == [item.title for item in shown.intro]
    # Every guide's step, under the heading; a topic that names Getting
    # started (Your start page, on Home's card) is found too.
    assert set(started) >= {
        step.title for guide in shown.guides for step in guide.steps
    }
    # Each role topic's introduction and summary, and By role over them.
    for guide in shown.roles:
        steps = [step.title for step in guide.steps]
        assert set(found_by(actor, "by", "role")) >= set(steps)
    leaders = next(
        guide for guide in shown.roles if guide.title == "For Ministry leaders"
    )
    steps = [step.title for step in leaders.steps]
    assert set(found_by(actor, "all", "you", "need")) >= set(steps)
    for guide in (*shown.guides, *shown.roles):
        words = centre.search_words(guide.summary).split()
        assert set(found_by(actor, *words)) >= {step.title for step in guide.steps}
    for part in shown.questions:
        over = centre.search_words("Questions", part.label).split()
        assert set(found_by(actor, *over)) >= {item.title for item in part.items}
    for audience in shown.audiences:
        for group in audience.groups:
            over = centre.search_words("Page help", audience.title, group.label)
            assert set(found_by(actor, *over.split())) >= {
                item.title for item in group.items
            }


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
        "After the campaign",
        "Campaign settings",
        "Memberships to renew",
        "Ministry requests",
        "Pledges",
    )
    assert everything["Stage"] == (
        "Additional information",
        "After the campaign",
        "Census changes",
        "During the campaign",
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
        "Campaign Family directory",
        "Dates and mail schedules",
        "Go live",
        "How Stewardship works",
        "How campaign mail works",
        "Pages and emails",
        "Parish settings",
        "Pause and resume mail",
        "Practising in Testing mode",
        "Production activation",
        "Report emails",
        "Sent mail",
        "Set up Stewardship",
        "Timeline",
        "Users",
        "When something goes wrong",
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
    assert used(STAFF)["WorkGroup"] == (
        "During the campaign",
        "How campaign mail works",
        "Phone calls and paper forms",
    )
    assert "Used in Before the campaign, Dates and mail schedules" in page(
        ADMINISTRATOR
    )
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
    """It sits beside the search and chooses among the Questions' and Page
    help's panels; a reader of one audience has no filter."""
    html = page(ADMINISTRATOR)
    values = re.findall(r'name="help-show" value="(\w*)"', html)
    panels = re.findall(r'data-help-audience="(\w+)"', html)
    assert values == ["", "staff", "it"]
    assert panels == ["staff", "it", "staff", "it"]
    beside = html.partition('class="help-find"')[2].partition('id="help-results"')[0]
    assert 'id="help-search"' in beside and 'name="help-show"' in beside
    # The guides and role topics are not filtered.
    for part in ("help-start", "help-roles", "help-glossary"):
        section = html.partition(f'<h2 id="{part}"')[2].partition("<h2 ")[0]
        assert "data-help-audience=" not in section, part
    # Each filtered part has its line for a choice that leaves it nothing,
    # hidden until the script shows it.
    for part in ("help-questions", "help-pages"):
        section = html.partition(f'<h2 id="{part}"')[2].partition("<h2 ")[0]
        assert section.count("data-help-none hidden>") == 1, part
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


def made_up(tmp_path, monkeypatch, **files):
    """The centre's parts for each role, from topics written here.

    ``files`` are ``{name: (group, phase, roles, steps, body)}``, with _ for
    a hyphen in a name.
    """
    for name, (group, phase, roles, steps, body) in files.items():
        slug = name.replace("_", "-")
        (tmp_path / f"{slug}.md").write_text(
            f"---\ntitle: {slug.title()}\naudience: staff\ngroup: {group}\n"
            f"summary: S.\npages: []\nroles: [{roles}]\nphase: {phase}\n"
            f"{steps}---\n{body}",
            encoding="utf-8",
        )
    found, problems = topics.read_topics(tmp_path)
    assert problems == []
    monkeypatch.setattr(centre, "load_topics", lambda: found)
    return {
        role: centre._centre.__wrapped__(access.reader(role))
        for role in ("administrator", "staff", "ministry_leader")
    }


def test_topics_are_placed_by_their_group_and_phase(tmp_path, monkeypatch):
    """No topic's name places it, but the glossary's and How Stewardship
    works' (Stewardship's UI spec, "Help topic groups")."""
    everyone = "administrator, staff, ministry_leader"
    words = "Words.\n\n## A {#a}\n\nText.\n"
    parts = made_up(
        tmp_path,
        monkeypatch,
        getting_started=("intro", "any", everyone, "", "Start.\n"),
        concept=("intro", "any", everyone, "", "Words.\n"),
        before_guide=(
            "phase",
            "before",
            "administrator",
            "steps:\n  a: Line.\n",
            words + "\n## Common problems {#problems}\n\nText.\n",
        ),
        during_guide=("phase", "during", "administrator", "steps: {a: L.}\n", words),
        lists=("phase", "during", "administrator, staff", "", "Words.\n"),
        for_leaders=("role", "any", everyone, "", words),
        for_staff=("role", "any", "administrator, staff", "", words),
        for_admins=("role", "any", "administrator", "", words),
        asked=(
            "faq",
            "any",
            everyone,
            "",
            "W.\n\n## Why? {#why}\n\nA.\n\n## How? {#how roles=administrator}\n\nA.\n",
        ),
    )
    admin, staff, leader = parts.values()
    # How Stewardship works leads the introduction, whatever its title.
    assert [item.title for item in admin.intro] == ["Getting-Started", "Concept"]
    # A phase's guide is its topic with steps; Common problems ends its card.
    before, during = admin.guides
    assert [step.title for step in before.steps] == ["A"]
    assert before.problems.title == "Common problems"
    assert before.problems.url.endswith("#help-before-guide-problems")
    assert during.problems is None
    assert [item.title for item in during.more] == ["Lists"]
    # A topic of a phase whose guide its reader doesn't see is with the
    # introduction's.
    assert staff.guides == ()
    assert [item.title for item in staff.intro] == [
        "Getting-Started",
        "Concept",
        "Lists",
    ]
    # The reader's own role first, then from the most rights to the fewest.
    assert [guide.title for guide in admin.roles] == [
        "For-Admins",
        "For-Staff",
        "For-Leaders",
    ]
    assert [guide.title for guide in staff.roles] == ["For-Staff", "For-Leaders"]
    assert [guide.title for guide in leader.roles] == ["For-Leaders"]
    # Each question the reader sees.
    assert [item.title for part in admin.questions for item in part.items] == [
        "Why?",
        "How?",
    ]
    assert [item.title for part in leader.questions for item in part.items] == ["Why?"]
    assert admin.audiences == () and admin.glossary is None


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


def address(page):
    """A page's address, or None for one that no plain link opens."""
    try:
        return page.url()
    except ValueError:
        return None


def linked(slug, actor):
    """``{part's name: [titles]}`` of the topics linking ``slug`` for ``actor``."""
    return {
        str(label): [item.title for item in items]
        for label, items in centre.linked_from(slug, actor)
    }


@pytest.mark.parametrize("actor", EVERYONE)
def test_linked_from_is_every_topic_its_reader_sees_that_links_here(actor):
    """Worked out from the links as the reader's page draws them, so no link
    is kept in both directions by hand (UI-R-009, "Linked from")."""
    every = topics.load_topics()
    for slug, topic in every.items():
        if not access.sees(actor, topic):
            continue
        listed = {
            item.url
            for _label, items in centre.linked_from(slug, actor)
            for item in items
        }
        # A link to the topic, or to one of its pages, that the reader's
        # copy of another topic draws; a page no link can open has no address.
        own = {rendering.topic_url(slug)} | {
            address(page) for page in topic.pages if access.may_open(actor, page.key)
        }
        drawing = {
            rendering.topic_url(other.slug)
            for other in access.visible(actor, every.values())
            if other.slug != slug
            and any(
                href.partition("#")[0] in own
                for href in re.findall(
                    r'href="([^"]*)"', rendering.topic_html(other.slug, actor)
                )
            )
        }
        assert listed == drawing, slug


def test_linked_from_is_by_the_centres_parts_and_for_the_reader():
    """Under the names and in the order of the help centre's parts; a section
    or link the reader may not follow does not count."""
    assert linked("for-ministry-leaders", ADMINISTRATOR) == {
        "Getting started": ["During the campaign", "How Stewardship works"],
        "By role": ["For Staff"],
        "Page help": ["Ministry requests", "Review one at a time", "Your start page"],
    }
    # A leader reads no campaign year guide.
    assert linked("for-ministry-leaders", LEADER)["Getting started"] == [
        "How Stewardship works"
    ]
    assert list(linked("ministry-requests", ADMINISTRATOR)) == [
        "Getting started",
        "By role",
        "Page help",
    ]
    # An IT topic is linked only from topics its readers read.
    assert linked("connect-parishsoft", STAFF) == {}
    # The glossary is a part of its own, last, as in the centre.
    assert list(linked("families-and-codes", ADMINISTRATOR))[-1] == "Glossary"


def test_linked_from_leaves_out_a_link_its_reader_may_not_follow(tmp_path, monkeypatch):
    """A topic both read links a section only Administrators read: it is
    Linked from for an Administrator, and not for Staff, who see the
    topic but may not follow the link (``rendering.link_target``)."""
    both = "administrator, staff"
    made_up(
        tmp_path,
        monkeypatch,
        target=(
            "intro",
            "any",
            both,
            "",
            "Words.\n\n## Settings {#admin roles=administrator}\n\nText.\n",
        ),
        to_section=("intro", "any", both, "", "See [it](help:target#admin).\n"),
        to_topic=("role", "any", both, "", "See [it](help:target).\n"),
    )

    def titles(role):
        """``{part's name: [titles]}`` linking the made-up target for ``role``."""
        found = centre._linked_from.__wrapped__("target", access.reader(role))
        return {str(label): [item.title for item in items] for label, items in found}

    assert titles("administrator") == {
        "Getting started": ["To-Section"],
        "By role": ["To-Topic"],
    }
    assert titles("staff") == {"By role": ["To-Topic"]}


def test_a_topics_page_ends_with_linked_from_and_its_panel_does_not(monkeypatch):
    topic = topics.load_topics()["for-ministry-leaders"]
    html = render_to_string(
        "stewardship/help-topic.html", help_views.topic_context(ADMINISTRATOR, topic)
    )
    section = html.partition('<h2 id="help-linked-from">Linked from</h2>')[2]
    assert html.index('class="panel help-body"') < html.index("help-linked-from")
    assert "<h3>Getting started</h3>" in section
    assert f'<a href="{rendering.topic_url("getting-started")}">' in section
    panel = render_to_string(
        "stewardship/help-panel-topic.html",
        help_views.panel_context(ADMINISTRATOR, topic),
    )
    assert "Linked from" not in panel
    # A topic no other topic links has no such part. The cross-links leave
    # no such topic (test_admin_help_topics.py), so none links this one here.
    monkeypatch.setattr(centre, "linked_from", lambda _slug, _actor: ())
    html = render_to_string(
        "stewardship/help-topic.html", help_views.topic_context(ADMINISTRATOR, topic)
    )
    assert "Linked from" not in html


@pytest.mark.parametrize("panel", [False, True])
def test_every_ask_it_callout_is_the_info_notice(panel):
    """Each is drawn as the family's notice, titled in a paragraph, so a
    topic's headings stay its own; the panel's has no icon, which help.js
    would take out (#3428)."""
    icon = '<svg class="icon" aria-hidden="true"><use href="/static/parishkit/'
    found = 0
    for slug, topic in topics.load_topics().items():
        quotes = sum(
            token.type == "blockquote_open"
            for section in topic.sections
            for token in section.tokens
        )
        html = rendering.topic_html(slug, ADMINISTRATOR, panel=panel)
        assert html.count('<div class="notice notice-info" role="note">') == quotes
        assert html.count('<p class="notice-title">Ask IT</p>\n<p>') == quotes
        assert html.count(icon) == (0 if panel else quotes)
        assert "blockquote" not in html and "Ask IT:" not in html, slug
        assert html.count("<div") == html.count("</div>"), slug
        found += quotes
    assert found


def test_only_an_ask_it_quote_becomes_a_callout():
    """Another quote keeps its tag and gets no title, beside a callout too."""
    other = "<blockquote>\n<p><strong>Note:</strong> a</p>\n</blockquote>\n"
    callout = "<blockquote>\n<p><strong>Ask IT:</strong> b</p>\n</blockquote>\n"
    html = rendering.callouts(other + callout + other, icon=False)
    assert html.startswith(other) and html.endswith(other)
    assert html.count("notice-title") == 1
    assert '<p class="notice-title">Ask IT</p>\n<p>b</p>\n</div></div>' in html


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
