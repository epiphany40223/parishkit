"""Help topics (#2606): how they are read and drawn, and that they stay true.

The first part checks the reader, the role filter and the drawing with small
topics written here. The second part checks the topics themselves (UI-R-006 of
the ParishKit UI conventions and Stewardship's UI spec, "Help"): every page has
a topic or is listed, everything a topic names exists, its readers can open
what it describes, and its words suit its audience. A failure names the
topic's file and line.
"""

import hashlib
import re
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import pytest
from django.template.loader import render_to_string

from parishkit.parishsoft import (
    DEFAULT_API_BASE_URL,
    ministry_membership_is_current,
)
from parishkit.stewardship.accounts import admin_navigation as navigation
from parishkit.stewardship.accounts import (
    confirmation_views,
    finish_campaign,
    go_live_prepare,
)
from parishkit.stewardship.accounts.campaign_forms import CampaignSettingsForm
from parishkit.stewardship.accounts.integration_forms import (
    KEY_FIELDS,
    IntegrationForm,
)
from parishkit.stewardship.accounts.page_questions import KINDS
from parishkit.stewardship.accounts.parish_views import ParishForm
from parishkit.stewardship.accounts.policy import Capability, Principal, role_level
from parishkit.stewardship.accounts.setup_forms import STEP_FORMS
from parishkit.stewardship.accounts.setup_slack_step import SetupSlackStepForm
from parishkit.stewardship.accounts.templatetags.stewardship import TYPING_LABEL
from parishkit.stewardship.accounts.update_settings_form import UpdateSettingsForm
from parishkit.stewardship.accounts.user_views import UserForm
from parishkit.stewardship.accounts.users_schema import ROLE_LEVELS
from parishkit.stewardship.campaigns.active_roles import NO_ROLE
from parishkit.stewardship.help import access, centre, control, rendering, topics
from parishkit.stewardship.jobs.operational_policy import IncidentPolicy
from parishkit.stewardship.pipeline import (
    TERMS,
    Decision,
    Placement,
    Stage,
    Stream,
    role_actions,
    undo_needs_note,
    undo_stage,
)
from parishkit.stewardship.reports import (
    census_changes,
    census_publication,
    information_worklist,
    limitations,
    participation,
    pledge_review_views,
    questions,
    renewals,
    timelines,
)
from parishkit.stewardship.reports.limitation_worklist import OPEN_IN_PLEDGES
from parishkit.stewardship.reports.ministry_worklist import stage_choices
from parishkit.stewardship.web.review_worklist import FLAGS, WORDS, row_icons
from parishkit.stewardship.web.review_worklist import (
    stage_choices as review_stage_choices,
)

from . import family_pages_cases as cases
from .test_admin_page_names import COMMENT, TEMPLATE_DIR, TEMPLATES
from .test_admin_wording import KEPT, RETIRED

PACKAGE = Path(topics.__file__).parents[1]
ADMINISTRATOR = Principal(UUID(int=1), frozenset({"administrator"}))
STAFF = Principal(UUID(int=2), frozenset({"staff"}))
LEADER = Principal(UUID(int=3), frozenset({"ministry_leader"}), frozenset({7}))
# A Ministry leader who leads no Ministry now, so opens no page but Home.
LEADS_NOTHING = Principal(UUID(int=4), frozenset({"ministry_leader"}))
EVERYONE = [ADMINISTRATOR, STAFF, LEADER, LEADS_NOTHING]

FRONT = """---
title: Users
audience: it
summary: Who may sign in.
pages: [users]
roles: [administrator]
phase: any
group: page
---
"""


def problems_of(body="Words.\n", front=FRONT):
    """Every problem the topic ``users`` has, as the loader says it."""
    _topic, problems = topics.parse_topic("users", front + body)
    return list(problems)


def read(tmp_path, **files):
    """``read_topics`` of files written from ``{name: text}`` (_ for a hyphen)."""
    for name, text in files.items():
        (tmp_path / f"{name.replace('_', '-')}.md").write_text(text, encoding="utf-8")
    return topics.read_topics(tmp_path)


def drawn(tmp_path, body, role="administrator", **files):
    """The sanitized HTML of one topic, ``users``, for ``role``."""
    found, problems = read(tmp_path, users=FRONT + body, **files)
    assert problems == []
    reader = access.reader(role)
    return rendering.sanitize(rendering.draw(found["users"], reader, found))


# --- Reading -----------------------------------------------------------------


def test_a_topic_is_read_with_its_fields_and_sections():
    topic, problems = topics.parse_topic(
        "users",
        FRONT.replace("[administrator]", "[administrator, staff]")
        + "Start.\n\n## Add {#add roles=administrator}\n\nText.\n\n### More {#more}\n",
    )
    assert problems == []
    assert (topic.title, topic.audience, topic.phase) == ("Users", "it", "any")
    assert topic.pages == (topics.PageRef("users"),)
    assert [section.title for section in topic.sections] == ["", "Add"]
    assert topic.sections[1].roles == {"administrator"}
    assert dict(topic.anchors) == {
        "add": {"administrator"},
        "more": {"administrator"},
    }
    assert [section.anchor for section in topic.sections] == [None, "add"]
    assert topic.steps == {}
    assert (topic.covers, topic.specs) == ((), ())


def test_what_a_topic_covers_is_read_as_lists_of_text():
    """The help check's ``covers`` and ``specs`` (#3017); their paths are
    checked in test_admin_help_coverage.py, beside the repository."""
    front = FRONT.replace(
        "phase: any", "phase: any\ncovers: [jobs/, a.py]\nspecs: [d/spec.md#x]"
    )
    topic, problems = topics.parse_topic("users", front + "W.\n")
    assert problems == []
    assert (topic.covers, topic.specs) == (("jobs/", "a.py"), ("d/spec.md#x",))


def test_a_page_may_open_its_topic_at_a_heading():
    """A ``pages`` entry may end in a ## heading's anchor (UI-R-009, "Page
    help links"): that page's Help opens the topic there."""
    body = "Start.\n\n## Add {#add}\n\nText.\n\n### More {#more}\n\nText.\n"

    def read_pages(written):
        """The topic with ``written`` as its pages, and its problems."""
        return topics.parse_topic("users", FRONT.replace("[users]", written) + body)

    topic, problems = read_pages("[users#add, user_new]")
    assert problems == []
    assert topic.pages == (topics.PageRef("users"), topics.PageRef("user_new"))
    assert dict(topic.page_anchors) == {topics.PageRef("users"): "add"}
    for anchor in ("more", "gone"):
        _topic, problems = read_pages(f"[users#{anchor}]")
        assert list(problems) == [
            f"users.md:5: users: no ## heading has the anchor {anchor!r}"
        ]
    _topic, problems = read_pages("[users, users#add]")
    assert list(problems) == ["users.md:5: 'pages' names users twice"]
    _topic, problems = read_pages("[nowhere#add]")
    assert list(problems) == [
        "users.md:5: 'nowhere' isn't a page in the navigation registry"
    ]


def test_each_page_is_mapped_to_its_topic_and_heading(every):
    """``page_topics`` is every topic's pages, with the heading Help opens at."""
    mapped = topics.page_topics()
    assert set(mapped) == {page for topic in every.values() for page in topic.pages}
    for page, (slug, anchor) in mapped.items():
        assert page in every[slug].pages
        assert anchor == every[slug].page_anchors.get(page)
    # The review wizard's pages open the topic at "Go through the pages".
    review = topics.PageRef("review_wizard_page")
    assert mapped[review] == ("review-one-at-a-time", "pages")


def test_a_guides_steps_are_read_by_their_anchors():
    """A step's line names a ## heading, and is text as every field is."""
    body = "Start.\n\n## Add {#add}\n\nText.\n\n### More {#more}\n\nText.\n"

    def read_steps(written):
        """The topic with ``written`` as its steps, and its problems."""
        front = FRONT.replace("phase: any", f"phase: any\nsteps:{written}")
        return topics.parse_topic("users", front + body)

    topic, problems = read_steps("\n  add: Who may sign in.")
    assert problems == [] and dict(topic.steps) == {"add": "Who may sign in."}
    for anchor in ("more", "gone"):
        _topic, problems = read_steps(f"\n  {anchor}: Words.")
        assert list(problems) == [
            f"users.md:8: no ## heading has the anchor {anchor!r}"
        ]
    for written in (
        " add",
        " [add]",
        "\n  add: 3",
        "\n  add:",
        "\n  add: [a]",
        "\n  add: A.\n  add: B.",
        "\n  3: Words.",
    ):
        topic, (problem,) = read_steps(written)
        assert problem.startswith("users.md:8: 'steps' must give anchors"), written
        assert topic.steps == {}


@pytest.mark.parametrize(
    "front,expected",
    [
        ("Words.\n", "users.md:1: the file must start with front matter"),
        ("---\ntitle: Users\n", "users.md:1: the file must start with front matter"),
        ("---\ntitle: [\n---\n", "users.md:2: front matter isn't valid YAML"),
        ("---\n- title\n---\n", "users.md:1: front matter must be fields"),
        (FRONT.replace("phase: any\n", ""), "users.md:1: 'phase' is missing"),
        (FRONT.replace("phase", "when"), "users.md:7: 'when' isn't a field"),
        (
            FRONT.replace("phase: any", "phase: any\ntitle: Two"),
            "users.md:8: 'title' is given twice",
        ),
        *(
            (FRONT.replace("title: Users", f"title: {value}"), message)
            for value, message in (
                ("3", "users.md:2: 'title' must be text"),
                ("yes", "users.md:2: 'title' must be text"),
                ("", "users.md:2: 'title' must be text"),
                ("[Users]", "users.md:2: 'title' must be text"),
                # YAML that PyYAML fails to make an object of (a date, a tag).
                ("2026-13-45", "users.md:2: 'title' must be text"),
                ("!!int x", "users.md:2: 'title' must be text"),
                ("!!timestamp x", "users.md:2: 'title' must be text"),
                ("!!python/object:os.system x", "users.md:2: 'title' must be text"),
                ("&a [*a]", "users.md:2: 'title' must be text"),
                ("*a", "users.md:2: front matter isn't valid YAML"),
                ('"\\UFFFFFFFF"', "users.md:1: front matter isn't valid YAML"),
                ("[" * 4000, "users.md:1: front matter isn't valid YAML"),
                ("\x07", "users.md:1: front matter isn't valid YAML"),
            )
        ),
        (
            FRONT.replace("title: Users", "[title]: Users"),
            "users.md:2: a field's name must be text",
        ),
        (
            FRONT.replace("[administrator]", "[administrator, 3]"),
            "users.md:6: 'roles' must be a list",
        ),
        (
            FRONT.replace("[users]", "[[users]]"),
            "users.md:5: 'pages' must be a list",
        ),
        (FRONT.replace(": it", ": [it]"), "users.md:3: 'audience' must be one of"),
        (FRONT.replace(": it", ": geek"), "users.md:3: 'audience' must be one of"),
        (FRONT.replace("any", "now"), "users.md:7: 'phase' must be one of before"),
        (FRONT.replace("[users]", "users"), "users.md:5: 'pages' must be a list"),
        (
            FRONT.replace("phase: any", "phase: any\ncovers: jobs/"),
            "users.md:8: 'covers' must be a list",
        ),
        (
            FRONT.replace("phase: any", "phase: any\nspecs: [[a]]"),
            "users.md:8: 'specs' must be a list",
        ),
        (
            FRONT.replace("[users]", "[users, users]"),
            "users.md:5: 'pages' names something twice",
        ),
        (
            FRONT.replace("[users]", "[accounts]"),
            "users.md:5: 'accounts' isn't a page in the navigation registry",
        ),
        (
            FRONT.replace("[users]", "[users/7]"),
            "users.md:5: page 'users' takes no argument",
        ),
        (
            FRONT.replace("[users]", "[integration_settings]"),
            "users.md:5: page 'integration_settings' is named with one of",
        ),
        (
            FRONT.replace("[users]", "[integration_settings/fax]"),
            "users.md:5: page 'integration_settings' is named with one of",
        ),
        (
            FRONT.replace("[administrator]", "[admin]"),
            "users.md:6: 'admin' isn't a role",
        ),
        (
            FRONT.replace("[administrator]", "[]"),
            "users.md:6: 'roles' must name at least one role",
        ),
    ],
)
def test_bad_front_matter_is_named_with_its_line(front, expected):
    assert any(problem.startswith(expected) for problem in problems_of("W.\n", front))


def grouped(group, phase="any", pages="[]"):
    """FRONT as a topic of ``group``, with ``phase`` and ``pages``."""
    return (
        FRONT.replace("group: page", f"group: {group}")
        .replace("phase: any", f"phase: {phase}")
        .replace("[users]", pages)
    )


@pytest.mark.parametrize(
    "front,body,expected",
    [
        (
            FRONT.replace("group: page\n", ""),
            "W.\n",
            ["users.md:1: 'group' is missing"],
        ),
        (
            grouped("topics"),
            "W.\n",
            ["users.md:8: 'group' must be one of intro, phase, role, faq, page"],
        ),
        # Only a page topic names pages (UI-R-009), and it names one at least.
        (grouped("page"), "W.\n", ["users.md:5: a page topic (group: page) names"]),
        (
            grouped("intro", pages="[users]"),
            "W.\n",
            ["users.md:5: a page topic (group: page) names"],
        ),
        # A page that isn't in the registry is named once, as itself.
        (
            grouped("page", pages="[nowhere]"),
            "W.\n",
            ["users.md:5: 'nowhere' isn't a page"],
        ),
        (
            grouped("phase"),
            "W.\n",
            ["users.md:7: a topic of the campaign year (group: phase) has its"],
        ),
        *(
            (
                grouped(group, phase="during"),
                "W.\n",
                [f"users.md:7: a topic of group {group!r} has phase: any"],
            )
            for group in ("intro", "role", "faq")
        ),
        # A question topic's ## headings are questions; ### ones need not be.
        (
            grouped("faq"),
            "W.\n\n## Why? {#why}\n\n### Note {#note}\n\n## Words {#words}\n\nA.\n",
            ["users.md:16: a question topic's ## heading is a question"],
        ),
    ],
)
def test_a_topics_group_is_checked(front, body, expected):
    """Stewardship's UI spec, "Help topic groups": every problem is named,
    with its line, and nothing else is."""
    found = problems_of(body, front)
    assert len(found) == len(expected), found
    for problem, start in zip(found, expected, strict=True):
        assert problem.startswith(start), found


@pytest.mark.parametrize(
    "group,phase,pages",
    [
        ("intro", "any", "[]"),
        ("role", "any", "[]"),
        ("faq", "any", "[]"),
        *(("phase", phase, "[]") for phase in ("before", "during", "after")),
        *(("page", phase, "[users]") for phase in topics.PHASES),
    ],
)
def test_each_group_reads_with_its_phase_and_pages(group, phase, pages):
    topic, problems = topics.parse_topic("users", grouped(group, phase, pages) + "W.\n")
    assert list(problems) == [] and topic.group == group


# The body starts on line 10 of the file, after FRONT.
@pytest.mark.parametrize(
    "body,expected",
    [
        ("", "users.md:10: the topic has no text"),
        ("# Users {#users}\n", "users.md:10: a heading must be ## or ###"),
        ("W.\n\n## Add\n", "users.md:12: a heading must end in its anchor"),
        ("## Add {#Add}\n", "users.md:10: a heading must end in its anchor"),
        (
            "## A {#a}\n\n## B {#a}\n",
            "users.md:12: the anchor 'a' is used twice",
        ),
        (
            "## A {#a roles=staff}\n",
            "users.md:10: a section's roles must be some of the topic's",
        ),
        ("## A {#a roles=boss}\n", "users.md:10: 'boss' isn't a role"),
        (
            "## A {#a}\n\n### B {#b roles=staff}\n",
            "users.md:12: only a ## heading keeps its section",
        ),
        ("W.\n\n---\n", "users.md:12: a help topic can't hold a hr"),
        ("W.\nthen ![x](a.png)\n", "users.md:11: a help topic can't hold a image"),
        ("> Ask someone.\n", "users.md:10: a quote must start with **Ask IT:**"),
        (">\n", "users.md:10: a quote must start with **Ask IT:**"),
        ("W.\n\n```sh\nls\n```\n", "users.md:12: a help topic can't hold a fence"),
        ("W.\n\n    ls\n", "users.md:12: a help topic can't hold a code_block"),
        # Bold inside bold, which Markdown allows in three ways.
        ("> **Ask **x** IT:** y\n", "users.md:10: bold can't be inside bold"),
        ("> **Ask IT:** ****x****\n", "users.md:10: bold can't be inside bold"),
        ("W.\nand __a **b** c__\n", "users.md:11: bold can't be inside bold"),
        ("**a [**b**](page:users)**\n", "users.md:10: bold can't be inside bold"),
        # A heading or a quote inside another block would cut it in two.
        (
            "> **Ask IT:** a\n>\n> ## B {#b}\n",
            "users.md:12: a heading can't be in a quote or a list",
        ),
        ("- ## B {#b}\n", "users.md:10: a heading can't be in a quote or a list"),
        (
            "> **Ask IT:** a\n> > **Ask IT:** b\n",
            "users.md:11: a quote can't be in a quote or a list",
        ),
        ("- a\n\n  > **Ask IT:** b\n", "users.md:12: a quote can't be in a quote"),
        ("- a\n  - b\n    - c\n", "users.md:12: a list can be in a list, but no"),
        (">" * 60 + " a\n", "users.md:10: a quote can't be in a quote or a list"),
        ("- " * 60 + "a\n", "users.md:10: a list can be in a list, but no deeper"),
        ("## {#a}\n", "users.md:10: a heading must have words"),
        ("W.\n\n## **** {#a}\n", "users.md:12: ** here isn't bold"),
        ("W.\n**Save.\n", "users.md:11: ** here isn't bold"),
        ("W.\n[](page:users)\n", "users.md:11: a link must have words"),
        ("[ ](page:users)\n", "users.md:10: a link must have words"),
    ],
)
def test_a_bad_body_is_named_with_its_line(body, expected):
    found = problems_of(body)
    assert any(problem.startswith(expected) for problem in found), found


@pytest.mark.parametrize(
    "address,expected",
    [
        ("page:accounts", "'accounts' isn't a page in the navigation registry"),
        ("page:user_edit", "page 'user_edit' can't be opened by a link"),
        ("page:user_delete", "page 'user_delete' can't be opened by a link"),
        ("help:nowhere", "there is no help topic 'nowhere'"),
        ("help:users#gone", "help topic 'users' has no anchor 'gone'"),
        ("/admin/users/", "a link must be page:, help: or https:"),
        ("http://example.org/", "a link must be page:, help: or https:"),
    ],
)
def test_a_link_to_nowhere_is_named_with_its_line(tmp_path, address, expected):
    _topics, problems = read(tmp_path, users=f"{FRONT}One\n[two]({address}).\n")
    assert problems == [problem for problem in problems if expected in problem] != []
    assert problems[0].startswith("users.md:11: ")


def test_a_list_in_a_list_and_bold_in_a_link_are_read():
    body = "- a\n  1. [**b**](page:users)\n\n> **Ask IT:** c, *d* and `e`.\n"
    assert problems_of(body) == []


STEPS = "One: a.\nTwo\nThree\n"


def flow(rows=STEPS, name=" How it goes"):
    """A diagram's block, whose first step is on line 11 of the file."""
    return f"```flow{name}\n{rows}```\n"


@pytest.mark.parametrize(
    "body,expected",
    [
        (flow(name=""), "10: a diagram needs its name after the word flow"),
        (flow().removesuffix("```\n"), "10: a diagram must end with its own ```"),
        ("- a\n\n  ```flow N\n  A\n  B\n  C\n  ```\n", "12: a diagram can't be in"),
        (flow() + "\n" + flow(), "16: a topic has at most one diagram"),
        (flow("One\nTwo\n"), "10: a diagram has 3 to 7 steps"),
        (flow("Step\n" * 8), "10: a diagram has 3 to 7 steps"),
        (flow(""), "10: a diagram has 3 to 7 steps"),
        (flow("One\n\nTwo\nThree\n"), "12: a diagram has one step on each line"),
        (flow("One\n  Two\nThree\n"), "12: a diagram has one step on each line"),
        (flow("- A: a\n" + STEPS), "11: a diagram's branch must follow a step"),
        (flow(STEPS + "- A: a\n- b\n"), "15: a branch must be named"),
        (flow(STEPS + "- A: a\n"), "10: a choice has 2 branches"),
        (flow(STEPS + "- A: a\n- B: b\n- C: c\n"), "10: a choice has 2 branches"),
        (flow("One\n- A: a\n- B: b\n" * 2), "10: a diagram has at most one choice"),
        (flow(STEPS + "word " * 26 + "\n"), "14: a diagram's line has at most 25"),
        (flow(STEPS + "![x](a.png)\n"), "14: a help topic can't hold a image"),
        (flow(STEPS + "**Save\n"), "14: ** here isn't bold"),
    ],
)
def test_a_bad_diagram_is_named_with_its_line(body, expected):
    found = problems_of(body)
    assert any(line.startswith(f"users.md:{expected}") for line in found), found


def test_a_diagrams_links_are_checked(tmp_path):
    _topics, problems = read(
        tmp_path, users=FRONT + flow(STEPS + "[x](help:nowhere)\n")
    )
    assert problems == ["users.md:14: there is no help topic 'nowhere'"]


def test_a_file_that_is_not_utf_8_is_named_with_its_line(tmp_path):
    (tmp_path / "users.md").write_bytes(FRONT.encode() + b"One\ntwo \xe9.\n")
    (tmp_path / "other.md").write_bytes(b"\xff\xfe")
    assert topics.read_topics(tmp_path) == (
        {},
        [
            "other.md:1: the file must be UTF-8 text",
            "users.md:11: the file must be UTF-8 text",
        ],
    )


def test_line_ends_of_any_system_are_read_alike(tmp_path):
    """A Unicode line separator is a character of its line, as Markdown has it."""
    text = f"{FRONT}One\u2028\x0cone\n\n# Two {{#two}}\n"
    expected = "users.md:12: a heading must be ## or ###; the title is the page's"
    for end in ("\n", "\r\n", "\r"):
        (tmp_path / "users.md").write_bytes(text.replace("\n", end).encode())
        assert topics.read_topics(tmp_path)[1] == [expected]


def test_a_topic_file_name_is_a_slug():
    _topic, problems = topics.parse_topic("My_Topic", FRONT + "Words.\n")
    assert problems == [
        "My_Topic.md:1: a topic's file name is lower-case words joined by hyphens"
    ]


# --- Drawing -----------------------------------------------------------------


def test_links_and_anchors_are_drawn(tmp_path):
    html = drawn(
        tmp_path,
        "See [Users](page:users), [ParishSoft](page:integration_settings/parishsoft),"
        " [adding](help:users#add) and [docs](https://example.org/).\n\n"
        "## Add {#add}\n\nText.\n",
    )
    assert '<a href="/admin/users/">Users</a>' in html
    assert 'href="/admin/system/integrations/parishsoft/"' in html
    assert 'href="/admin/help/users/#help-users-add"' in html
    assert '<a href="https://example.org/">docs</a>' in html
    assert '<h2 id="help-users-add">Add</h2>' in html


@pytest.mark.parametrize(
    "body",
    [
        "<script>alert(1)</script>\n",
        'Text <img src=x onerror="alert(1)"> here.\n',
        '<p style="color:red" onclick="x()">Hi</p>\n',
    ],
)
def test_raw_html_is_drawn_as_its_own_text(tmp_path, body):
    html = drawn(tmp_path, body)
    assert "&lt;" in html
    assert not re.search(r"<(?!/?p>)", html), html


def test_a_script_address_is_never_a_link(tmp_path):
    assert "<a" not in drawn(tmp_path, "[x](javascript:alert(1))\n")


def test_the_sanitizer_drops_what_a_topic_never_uses():
    html = rendering.sanitize(
        '<h2 id="a" class="b" style="c" onclick="d">T</h2><iframe src="/x"></iframe>'
        '<a href="javascript:e" target="_blank">f</a><script>g</script>'
    )
    assert html == '<h2 id="a">T</h2><a>f</a>'


def test_a_diagram_is_drawn_as_a_named_list(tmp_path):
    rows = "One: see [Users](page:users).\nTwo <b>\n- Yes: a\n- No: b\n"
    html = drawn(tmp_path, flow(rows))
    assert re.sub(r">\s+<", "><", html).strip() == (
        '<p class="flow-name" id="help-flow">How it goes</p>'
        '<ol class="flow" role="list" aria-labelledby="help-flow">'
        '<li><strong>One:</strong> see <a href="/admin/users/">Users</a>.</li>'
        '<li>Two &lt;b&gt;<ul class="flow-choice" role="list">'
        "<li><strong>Yes:</strong> a</li><li><strong>No:</strong> b</li>"
        "</ul></li></ol>"
    )


def test_only_a_diagrams_own_values_pass_the_sanitizer():
    html = rendering.sanitize(
        '<ol class="btn" role="alert" aria-labelledby="x"><li class="flow">a</li></ol>'
        '<p class="notice" id="x">b</p><ul class="flow">c</ul>'
    )
    assert html == "<ol><li>a</li></ol><p>b</p><ul>c</ul>"


def test_a_section_kept_to_a_role_is_left_out_for_others(tmp_path):
    front = FRONT.replace("[administrator]", "[administrator, staff]")
    found, problems = read(
        tmp_path, users=front + "All.\n\n## Mine {#mine roles=administrator}\n\nSome.\n"
    )
    assert problems == []
    assert "Some." in rendering.draw(found["users"], ADMINISTRATOR, found)
    assert "Some." not in rendering.draw(found["users"], STAFF, found)


def test_a_link_its_reader_may_not_follow_keeps_only_its_words(tmp_path):
    body = (
        "[Users](page:users), [Census](page:census_changes), [mine](help:mine), "
        "[part](help:users#part).\n\n## Part {#part roles=administrator}\n\nText.\n"
    )
    found, problems = read(
        tmp_path,
        users=FRONT.replace("[administrator]", "[administrator, staff]") + body,
        mine=FRONT + "Words.\n",
    )
    assert problems == []
    html = rendering.draw(found["users"], STAFF, found)
    assert "<p>Users, <a href=" in html and ">Census</a>, mine, part.</p>" in html
    assert rendering.draw(found["users"], ADMINISTRATOR, found).count("<a ") == 4


def test_a_leader_of_no_ministry_is_drawn_no_link_they_may_not_open(every):
    """They read the same words, without links to the pages and topics of requests."""
    leads = rendering.topic_html("for-ministry-leaders", LEADER)
    none = rendering.topic_html("for-ministry-leaders", LEADS_NOTHING)
    assert 'href="/admin/help/ministry-requests/#' in leads
    assert "Review in bulk</a>" in leads and "Review one at a time</a>" in leads
    # Their start page, a glossary term and Questions, which everyone may
    # open.
    assert re.findall(r'href="([^"]*)"', none) == [
        "/admin/",
        "/admin/help/glossary/#help-glossary-testing-mode",
        "/admin/help/questions/",
    ]
    assert re.sub(r"<[^>]*>", "", none) == re.sub(r"<[^>]*>", "", leads)


@pytest.mark.parametrize("principal", EVERYONE)
def test_every_drawn_link_is_one_its_reader_may_open(every, principal):
    """Each link drawn leads to a page or a topic this very reader opens."""
    pages = {
        page.url()
        for page in topics.PAGE_REFS
        if navigation.PAGES[page.key].linkable
        and not _needs_arguments(page)
        and access.may_open(principal, page.key)
    }
    seen = {
        rendering.topic_url(topic.slug)
        for topic in access.visible(principal, every.values())
    }
    for slug in every:
        for address in re.findall(
            r'<a href="([^"]*)"', rendering.topic_html(slug, principal)
        ):
            page = address.partition("#")[0]
            assert page.startswith("https://") or page in pages | seen, (slug, page)


def _needs_arguments(page):
    """Whether no plain link opens ``page``: its address names a record."""
    try:
        page.url()
    except ValueError:
        return True
    return False


def test_a_topic_its_reader_does_not_see_is_drawn_empty(every):
    """``topic_html`` checks who sees a topic itself, whoever calls it."""
    assert rendering.topic_html("ministry-requests", LEADER)
    for slug, principal in (
        ("ministry-requests", LEADS_NOTHING),
        ("connect-parishsoft", STAFF),
        ("connect-parishsoft", LEADER),
        ("before-the-campaign", STAFF),
        ("glossary", Principal(UUID(int=5))),
    ):
        assert rendering.topic_html(slug, principal) == ""


# --- Roles -------------------------------------------------------------------


def test_only_listed_pages_outside_the_menu_are_for_more_than_administrators():
    """A page neither in the menu nor in CHECKS is an Administrator's.

    So a new page under a Staff entry is not offered to Staff by chance: its
    view's own check is read, and the page listed, first.
    """
    assert set(access.CHECKS) <= set(navigation.PAGES) - navigation.MENU_NAMES
    shared = {
        check
        for check in access.CHECKS.values()
        if check is not None and not isinstance(check, Capability)
    }
    assert shared <= navigation.MENU_NAMES
    assert {
        key
        for key in navigation.PAGES.keys() - navigation.MENU_NAMES
        if access.page_roles(key) != {"administrator"}
    } == set(access.CHECKS)


@pytest.mark.parametrize(
    "key,roles",
    [
        ("index", set(ROLE_LEVELS)),
        ("ministry_report", set(ROLE_LEVELS)),
        ("ministry_followup_item", set(ROLE_LEVELS)),
        ("review_wizard", set(ROLE_LEVELS)),
        ("report_export", set(ROLE_LEVELS)),
        ("census_changes", {"staff", "administrator"}),
        ("timeline", {"staff", "administrator"}),
        ("reports", {"staff", "administrator"}),
        ("report_emails", {"staff", "administrator"}),
        ("report_email_edit", {"administrator"}),
        ("timeline", {"staff", "administrator"}),
        ("information_item", {"staff", "administrator"}),
        ("daily_digest_snapshot", {"staff", "administrator"}),
        ("weekly_digest_snapshot", {"staff", "administrator"}),
        ("weekly_digest_item", {"staff", "administrator"}),
        ("report_email_send", {"staff", "administrator"}),
        ("review_wizard_page", set(ROLE_LEVELS)),
        ("held_emails", {"administrator"}),
        ("configuration_request", {"administrator"}),
        ("update_parishsoft", {"administrator"}),
        ("go_live_prepare", {"administrator"}),
        ("users", {"administrator"}),
        ("integration_settings", {"administrator"}),
    ],
)
def test_page_roles_follow_the_menu(key, roles):
    assert access.page_roles(key) == roles


def test_a_person_sees_only_topics_of_pages_they_may_open(tmp_path):
    everyone = FRONT.replace("[administrator]", f"[{', '.join(ROLE_LEVELS)}]")
    found, problems = read(
        tmp_path,
        users=FRONT + "W.\n",
        census=everyone.replace("[users]", "[census_changes]") + "W.\n",
        requests=everyone.replace("[users]", "[ministry_report]") + "W.\n",
        guide=everyone.replace("[users]", "[]").replace(": page", ": intro") + "W.\n",
    )
    assert problems == []

    def seen(principal):
        """The names of the topics ``principal`` sees."""
        return {topic.slug for topic in access.visible(principal, found.values())}

    assert seen(ADMINISTRATOR) == {"users", "census", "requests", "guide"}
    assert seen(STAFF) == {"census", "requests", "guide"}
    assert seen(LEADER) == {"requests", "guide"}
    # A leader who leads no Ministry opens no page, and no role sees nothing.
    assert seen(LEADS_NOTHING) == {"guide"}
    assert seen(Principal(UUID(int=5))) == set()


# --- The topics themselves ---------------------------------------------------


# The pages that had no topic when this list was reviewed (#2606). Never edit
# it: the digest below pins it.
REVIEWED = {
    "artwork_settings",
    "artwork_upload",
    "automation_access",
    "automation_approval",
    "background",
    "background_task_page",
    "branding_settings",
    "campaign_clone",
    "campaign_comparison",
    "campaign_create",
    "campaign_mail",
    "campaign_mail_families",
    "campaign_settings",
    "census_changes",
    "configuration_request",
    "content_catalog",
    "content_delete",
    "content_edit",
    "content_history",
    "content_history_revision",
    "content_revision",
    "daily_digest_snapshot",
    "deliveries",
    "delivery",
    "delivery_control",
    "delivery_refusal",
    "delivery_refusals",
    "family_directory",
    "family_email_sends",
    "family_portal",
    "financial_report",
    "go_live",
    "go_live_confirm",
    "go_live_families",
    "go_live_prepare",
    "held_emails",
    "hosted_file_delete",
    "hosted_file_rename",
    "hosted_files",
    "index",
    "information_item",
    "information_queue",
    "integration_settings/backup",
    "integration_settings/backup_key",
    "integration_settings/email",
    "integration_settings/google_workspace",
    "integration_settings/slack",
    "integrations",
    "limitations_report",
    "logs",
    "mail_queue",
    "ministries",
    "parish_settings",
    "parishsoft_fixes",
    "past_campaigns",
    "pledges_to_enter",
    "presence",
    "production_progress",
    "reminder_workgroup",
    "report_email_edit",
    "report_email_new",
    "report_email_send",
    "report_email_send_item",
    "report_emails",
    "report_export",
    "reports",
    "response_dashboard",
    "review_wizard",
    "review_wizard_page",
    "schedule_calendar",
    "schedule_delete",
    "schedule_edit",
    "schedule_new",
    "schedule_settings",
    "share_settings",
    "signed_in_sessions",
    "source_form",
    "source_refresh",
    "system_health",
    "timeline",
    "update_parishsoft",
    "user_delete",
    "user_edit",
    "user_leader_emails",
    "user_leader_import",
    "user_new",
    "user_timeline",
    "users",
    "weekly_digest_item",
    "weekly_digest_snapshot",
}
REVIEWED_SHA256 = "93894765ccfd064167d5dd5167fee83f46bcbee0fd4b84a1df29a2ab45c8c67a"
# The reviewed pages since given a topic, or taken out of the portal.
GIVEN_A_TOPIC = frozenset(
    {
        "campaign_clone",  # Copy campaign removed (#145)
        "campaign_comparison",
        "census_changes",
        "daily_digest_snapshot",
        "deliveries",
        "delivery",
        "delivery_control",
        "delivery_refusal",
        "delivery_refusals",
        "family_directory",
        "family_email_sends",
        "family_portal",
        "financial_report",
        "held_emails",
        "index",
        "information_item",
        "information_queue",
        "limitations_report",
        "mail_queue",
        "pledges_to_enter",
        "presence",
        "report_email_edit",
        "report_email_new",
        "report_email_send",
        "report_email_send_item",
        "report_emails",
        "report_export",
        "reports",
        "response_dashboard",
        "review_wizard",
        "review_wizard_page",
        "timeline",
        "weekly_digest_item",
        "weekly_digest_snapshot",
        # Campaign setup (#2741).
        "artwork_settings",
        "artwork_upload",
        "campaign_create",
        "campaign_mail",
        "campaign_mail_families",
        "campaign_settings",
        "content_catalog",
        "content_delete",
        "content_edit",
        "content_history",
        "content_history_revision",
        "content_revision",
        "go_live",
        "go_live_confirm",
        "go_live_families",
        "go_live_prepare",
        "production_progress",
        "reminder_workgroup",
        "schedule_calendar",
        "schedule_delete",
        "schedule_edit",
        "schedule_new",
        "schedule_settings",
        "share_settings",
    }
)
# The Parish data, Users and access, and System pages (#2744), and the Change
# status page their settings changes open.
GIVEN_A_TOPIC |= frozenset(
    {
        "automation_access",
        "automation_approval",
        "background",
        "background_task_page",
        "branding_settings",
        "configuration_request",
        "hosted_file_delete",
        "hosted_file_rename",
        "hosted_files",
        "integration_settings/backup",
        "integration_settings/backup_key",
        "integration_settings/email",
        "integration_settings/google_workspace",
        "integration_settings/slack",
        "integrations",
        "logs",
        "ministries",
        "parish_settings",
        "parishsoft_fixes",
        "past_campaigns",
        "signed_in_sessions",
        "source_form",
        "source_refresh",
        "system_health",
        "user_delete",
        "user_edit",
        "user_leader_emails",
        "user_leader_import",
        "user_new",
        "user_timeline",
        "users",
    }
)
# Update ParishSoft, the last Review work page (#2745), in a block of its own
# so the other menu groups' additions above do not touch it.
GIVEN_A_TOPIC |= {"update_parishsoft"}
# The pages added since with no topic, each with the reason it has none, which
# the pull request's reviewer accepts: {"page": "why no topic can cover it yet"}.
ADDED = {}
# What has no topic now. It may only shrink, but for what ADDED gives a reason.
NO_TOPIC_YET = (REVIEWED - GIVEN_A_TOPIC) | ADDED.keys()

# The getting-started guide, which must lead to every menu entry.
GUIDE = {
    "getting-started",
    "before-the-campaign",
    "during-the-campaign",
    "after-the-campaign",
    "for-ministry-leaders",
}

# The template of each page a topic names controls of, when the page-name
# tests leave it out.
PAGE_TEMPLATES = TEMPLATES | {
    "ministry_report": "ministry-requests.html",
    "integration_settings": "integration-settings.html",
    "review_wizard_page": "review-wizard-page.html",
    # The Reports root only opens the Response dashboard, and an export's
    # page is named after its report.
    "reports": "response-dashboard.html",
    "report_export": "report-export.html",
    # Pages named after their email or report, or by the view.
    "delivery": "delivery.html",
    "report_email_edit": "report-email-entry.html",
    "report_email_send": "report-email-copy.html",
    "daily_digest_snapshot": "daily-digest.html",
    # Campaign setup: both editors draw the content editor, and each
    # deletion answers its list's dialog, so its controls are the list's.
    "content_edit": "content-settings.html",
    "content_revision": "content-settings.html",
    "content_delete": "content-emails.html",
    "content_page_add": "own-page-add.html",
    "content_page_order": "page-order-list.html",
    "schedule_delete": "schedule-settings.html",
}
# The POST-only deletions, imports and email reviews of Hosted files and Users,
# whose controls are their lists' (#2744).
PAGE_TEMPLATES |= {
    "hosted_file_delete": "hosted-files.html",
    "user_delete": "users-users.html",
    "user_leader_import": "users-leaders.html",
    "user_leader_emails": "users-emails.html",
}
# The template of an integration page that is not integration-settings.html.
PAGE_REF_TEMPLATES = {"integration_settings/backup_key": "backup-key.html"}
# The templates a page's module names, which no include tag of its own does.
MODULE_TEMPLATES = {
    "census_changes": ("census-worklist-filters.html", "census-worklist-add.html"),
    "information_queue": ("information-worklist-export.html",),
    "limitations_report": ("limitations-worklist-filters.html",),
    "ministry_report": ("ministry-worklist-filters.html",),
    # Send to the Testing recipient's review (#3235).
    "family_directory": ("family-link-email-review.html",),
    # The Timeline tab, one of the tabs the view names.
    "timeline": ("timeline-panel.html",),
    # The campaign wizard's action row (base.html draws it), whose Save and
    # continue saves these pages inside the wizard.
    "campaign_settings": ("campaign-step-actions.html",),
    "artwork_settings": ("campaign-step-actions.html",),
    "schedule_settings": ("campaign-step-actions.html",),
}
MODULE_TEMPLATES |= {
    # Each System health tile's panel, which its tile includes by name (#2744).
    "system_health": tuple(
        sorted(path.name for path in TEMPLATE_DIR.glob("system-health-panel-*.html"))
    )
    # The notice of a new critical problem, which every page of an
    # Administrator draws and this topic explains (#3766).
    + ("critical-live.html",),
    # The import's review, whose second step offers the email (Not now, then
    # Email them now), and the email's review.
    "users": (
        # Its three tabs (#3146).
        "users-users.html",
        "users-leaders.html",
        "users-emails.html",
        "user-leader-step.html",
        "user-leader-emails.html",
    ),
    # Its three tabs (#1063).
    "content_catalog": (
        "page-order-list.html",
        "content-outside.html",
        "content-emails.html",
    ),
}
# What a page that shares its template with others is known to be, so that
# the branches drawn only for another are left out.
PAGE_FACTS = {
    "integration_settings/parishsoft": {"target": "parishsoft", "removable": None},
}
# The other integrations' pages; only Slack and off-site backups can be removed
# (#2744).
PAGE_FACTS |= {
    f"integration_settings/{target}": {"target": target, "schedule": None}
    | ({} if target in ("slack", "backup") else {"removable": None})
    for target in ("google_workspace", "email", "slack", "backup")
}


def worklist_labels(stream, stages, *others):
    """A review list's Stage choices and its decisions' buttons, as it words them."""
    return {
        *(str(stage.label) for stage in stages),
        # "Every stage (0)", which ends every list's choices, without its count.
        review_stage_choices({}, ())[-1][1].rpartition(" (")[0],
        *(
            WORDS[action].button
            for action in role_actions(stream, {"administrator"})
            if action in WORDS
        ),
        *row_words(stream),
        *others,
    }


def row_words(stream):
    """The shorter words a row's toggles show (``Words.word``, such as Entered)."""
    return {
        WORDS[action].word
        for action in role_actions(stream, {"administrator"})
        if action in WORDS and WORDS[action].word
    }


# The Families counted choice and its two populations, in their one place.
SCOPE_LABELS = {
    str(participation.SCOPE_CHOICE_LABEL),
    *(str(label) for label in participation.SCOPE_LABELS.values()),
}
# The controls a page's modules word, from the tables the page draws them from.
TABLE_LABELS = {
    "response_dashboard": SCOPE_LABELS,
    "financial_report": SCOPE_LABELS,
    "census_changes": worklist_labels(
        Stream.CENSUS,
        (*census_changes.STAGES, Stage.HISTORY),
        census_changes.OPEN_CHOICE_LABEL,
        TERMS["not_seen"],
    ),
    "information_queue": worklist_labels(
        Stream.ADDITIONAL_INFORMATION, (*information_worklist.STAGES, Stage.HISTORY)
    ),
    "limitations_report": worklist_labels(
        Stream.CANNOT_PARTICIPATE, limitations.STAGES, OPEN_IN_PLEDGES
    ),
    "pledges_to_enter": worklist_labels(
        Stream.FINANCIAL, pledge_review_views.STAGES, *FLAGS.values()
    ),
    "ministry_report": {
        *(
            # "To review (3)": the Stage filter's choices carry their counts.
            label.rpartition(" (")[0]
            for leader in (False, True)
            for _value, label in stage_choices({}, leader)
        ),
        *(
            WORDS[action].button
            for action in role_actions(Stream.MINISTRY, {"administrator"})
            if action in WORDS
        ),
        str(TYPING_LABEL),
        *row_words(Stream.MINISTRY),
    },
    "integration_settings/parishsoft": {str(KEY_FIELDS["parishsoft"][0])},
    # Campaign setup: the stage boxes of Go live's Prepare step and of
    # Production activation.
    "go_live_prepare": {str(label) for _key, label in go_live_prepare.STAGES},
    "production_progress": {str(label) for _key, label in confirmation_views.STAGES},
    # Memberships to renew's Status choices and its End date words (#3361).
    "memberships_to_renew": {
        *(str(label) for label in renewals.STATUSES.values()),
        str(renewals.GONE_WORDS),
    },
    # Answers to your questions' choices, and its words for no answer (#1063).
    "question_answers": {
        str(label)
        for question in (None, cases.tick(1), cases.choice(2), cases.written(3))
        for _value, label in questions.answer_menu(question)
    },
}
# The settings forms' fields, which form.as_div draws (#2744).
TABLE_LABELS |= {
    "parish_settings": {
        str(field.label) for field in ParishForm.base_fields.values() if field.label
    },
    **{
        f"integration_settings/{target}": {
            *(str(field.label) for field in IntegrationForm(target).fields.values()),
            *(str(field[0]) for field in [KEY_FIELDS.get(target)] if field),
        }
        for target in ("google_workspace", "email", "slack", "backup")
    },
}

# Finish the campaign's states and row titles (#527).
TABLE_LABELS["finish_campaign"] = {
    *(str(word) for word in finish_campaign.STATES.values()),
    *(
        row.title
        for group in finish_campaign.checklist(
            {}, {}, dict.fromkeys((*finish_campaign.READS, "renewals"))
        ).groups
        for row in group.rows
    ),
}

# Words a member of the church staff need not know (Stewardship's UI spec,
# "Help"): a staff topic uses them only in an Ask IT callout.
IT_TERMS = re.compile(
    r"\b(?:api|client secret|command line|containers?|cron|database|dkim|dmarc|"
    r"dns|docker|domain-wide|endpoints?|env(?:ironment)? variables?|firewalls?|"
    r"host ?names?|https?|imap|ip address(?:es)?|json|oauth|scopes?|servers?|"
    r"service accounts?|smtp|spf|ssh|ssl|tls|tokens?|urls?|webhooks?|yaml)\b",
    re.I,
)
SUMMARY_WORDS = 25
PARAGRAPH_WORDS = 60

# A claim that the system as a whole never changes ParishSoft (#3415). Update
# ParishSoft writes Member contact changes, so only one step or page may say
# it changes nothing there ("Refreshing changes nothing in ParishSoft"); the
# system, the site or the key may not. It reads one clause at a time (up to
# . ; : ! ? or a line end) that names ParishSoft anywhere, so "reads
# ParishSoft but never writes to it" is caught, and lets a clause scoped to
# Testing mode, this page or this step pass.
#
# A clause-initial "It" usually means the step just named ("It reads ... and
# changes nothing in ParishSoft"), so with "It" only the write-back verbs
# count ("It does not write back into ParishSoft"), not change or update.
# Likewise "Nothing is written to ParishSoft" follows a step; only "nothing
# is ever written" is a whole-system claim. It is a tripwire for the
# phrasings people write, not a parser: a true but narrow claim with a
# whole-system subject ("The system never updates a pledge in ParishSoft")
# still trips it, and should be reworded to name its step.
_CLAUSE = r"[^.;:!?\n]"
_NEGATED = r"(?:does not|doesn't|cannot|can't|will not|won't|never)"
_NEVER_WRITES = (
    rf"(?:only reads?|never (?:changes|writes|updates|modifies)"
    rf"|(?:changes|writes) nothing|{_NEGATED} (?:change|write|update|modify))\b"
)
_IT_NEVER_WRITES = (
    rf"(?:only reads?|never (?:writes|modifies)|{_NEGATED} (?:write|modify))\b"
)
NEVER_CHANGES_PARISHSOFT = re.compile(
    # The start of a clause that names ParishSoft and is not narrowed.
    rf"(?:^|(?<=[.;:!?]))\s*"
    rf"(?={_CLAUSE}*\bParishSoft\b)"
    rf"(?!{_CLAUSE}*\b(?:Testing mode|this page|this step)\b)"
    rf"(?:"
    # A whole-system subject that never writes, or "It" that never writes.
    rf"{_CLAUSE}*?\b(?:system|site|Stewardship|ParishKit|key)\b"
    rf"{_CLAUSE}*?\b{_NEVER_WRITES}"
    rf"|it\b{_CLAUSE}*?\b{_IT_NEVER_WRITES}"
    # Or a claim with no subject: read-only access, a read-only key, or
    # nothing ever being written.
    rf"|{_CLAUSE}*?\bread[- ]only access\b"
    rf"|{_CLAUSE}*?\bkey\b{_CLAUSE}*?\bread[- ]only\b"
    rf"|{_CLAUSE}*?\bnothing (?:is |gets )?ever (?:written|changed|updated|modified)\b"
    rf")",
    re.I | re.M,
)

# New and Edit user's fields, labelled by their form (the Family pledges
# box, #3018, is drawn from its field's label).
TABLE_LABELS |= {
    page: {str(field.label) for field in UserForm.base_fields.values()}
    for page in ("user_new", "user_edit")
}

# Update ParishSoft's Outcome column, worded where the page draws it from.
TABLE_LABELS["update_parishsoft"] = {
    str(label) for label in census_publication.OUTCOMES.values()
}

# Campaign settings' fields, and the box for memberships without a role (#3369).
TABLE_LABELS["campaign_settings"] = {
    str(NO_ROLE),
    *(str(field.label) for field in CampaignSettingsForm.base_fields.values()),
}

# Updates' settings (#3214).
TABLE_LABELS["updates"] = {
    str(field.label) for field in UpdateSettingsForm.base_fields.values() if field.label
}

# The kinds of the parish's own questions (#1063).
TABLE_LABELS["content_catalog"] = {str(name) for name in KINDS.values()}

# The template of each page outside the registry that has help (#3196,
# help.control.OUTSIDE): the setup wizard's and the Restore review's.
OUTSIDE_TEMPLATES = {
    "setup": "setup.html",
    "setup_finishing": "setup-cancel.html",
    "setup_step": "setup-step.html",
    "setup_credential": "setup-credential.html",
    "setup_mail": "setup-mail.html",
    "setup_notification": "setup-notification.html",
    "setup_branding": "setup-branding.html",
    "setup_source": "setup-source.html",
    "setup_confirmation": "setup-confirmation.html",
    "maintenance": "restore-review.html",
}
# The templates those pages draw by name in a variable: Finishing setup's
# status, its steps (in their stage boxes), a failure's panel and Cancel
# setup.
OUTSIDE_MODULE_TEMPLATES = {
    "setup_finishing": (
        "setup-finishing-status.html",
        "setup-finishing-step.html",
        "setup-finishing-failure.html",
        "setup-finishing-failure-step.html",
        "setup-cancel-form.html",
    )
}


def outside_labels(route, argument):
    """Every label a page outside the registry can draw.

    Its templates', read for its one argument (a setup step or a key's
    target), and for a setup step its form's fields, which form.as_div
    draws.
    """
    facts = {"step": argument} if route == "setup_step" else {"target": argument}
    seen, labels = set(), set()
    for name in (OUTSIDE_TEMPLATES[route], *OUTSIDE_MODULE_TEMPLATES.get(route, ())):
        labels |= template_labels(name, seen, facts if argument else {})
    if route == "setup_step":
        form = SetupSlackStepForm if argument == "slack" else STEP_FORMS[argument]
        labels |= {str(field.label) for field in form.base_fields.values()}
    return labels


@pytest.fixture(scope="module")
def every():
    """Every topic, by name."""
    return topics.load_topics()


def where(topic, place):
    """A failure's place: the topic's file and line (a field's, by its name)."""
    return f"{topic.slug}.md:{topic.places.get(place, place)}"


def texts(topic):
    """``(section, line, inline token, whether in an Ask IT callout)`` in order."""
    for section in topic.sections:
        for token, callout in topics.inlines(section.tokens):
            yield section, token.map[0], token, callout


def blocks(topic):
    """``(line, the topic with only that block)`` of each block, in order."""
    for section in topic.sections:
        block, depth = [], 0
        for token in section.tokens:
            block.append(token)
            depth += token.nesting
            if depth == 0:
                part = replace(section, tokens=tuple(block))
                yield block[0].map[0], replace(topic, sections=(part,))
                block = []
        assert block == [], topic.slug


def lines(topic):
    """``(front matter field, its text)`` of what the topic's lists show."""
    yield "title", topic.title
    yield "summary", topic.summary
    for text in topic.steps.values():
        yield "steps", text


def test_every_topic_is_read_without_a_problem():
    _topics, problems = topics.read_topics(topics.DIRECTORY)
    assert problems == []


def test_each_phase_has_one_guide_and_each_role_one_topic_at_most(every):
    """The help centre's cards and By role (Stewardship's UI spec, "Help
    topic groups"): a phase's guide is its one topic with ``steps``, and a
    role topic is for the one of its roles with the fewest rights."""
    guides = sorted(
        topic.phase
        for topic in every.values()
        if topic.group == "phase" and topic.steps
    )
    assert guides == ["after", "before", "during"]
    roles = [centre.role_of(topic) for topic in every.values() if topic.group == "role"]
    assert len(roles) == len(set(roles)), roles
    # The two the help centre places by name are introduction topics.
    assert every[centre.START].group == every[centre.GLOSSARY].group == "intro"


@pytest.mark.parametrize("principal", EVERYONE)
def test_every_topic_is_drawn_whole(every, principal):
    """The sanitizer drops nothing a topic uses, and nothing scripted is drawn."""

    def tags(html):
        """The tags of drawn HTML, a void one written without its slash."""
        return re.findall(r"<[^>]*>", re.sub(r"<(\w+) ?/>", r"<\1>", html))

    wrong = []
    for topic in access.visible(principal, every.values()):
        html = rendering.topic_html(topic.slug, principal)
        assert html and html == rendering.topic_html(topic.slug, principal)
        for line, block in blocks(topic):
            draft = rendering.draw(block, access.reader_of(principal), every)
            kept = rendering.sanitize(draft)
            if tags(kept) != tags(draft):
                wrong.append(f"{where(topic, line)}: the sanitizer drops some of it")
            if re.search(r"<(?:script|style)|\s(?:on\w+|style)=", kept):
                wrong.append(f"{where(topic, line)}: scripted")
    assert wrong == []


def test_every_page_has_one_topic_or_is_listed(every):
    """A page has exactly one topic, or is in the reviewed list, never both."""
    owners = {}
    for topic in every.values():
        for page in topic.pages:
            owners.setdefault(str(page), []).append(where(topic, "pages"))
    names = {str(page) for page in topics.PAGE_REFS}
    assert {page: files for page, files in owners.items() if len(files) > 1} == {}
    assert sorted(names - owners.keys() - NO_TOPIC_YET) == [], "pages with no topic"
    assert {page: owners[page] for page in owners.keys() & NO_TOPIC_YET} == {}, (
        "these have a topic: add them to GIVEN_A_TOPIC, or remove them from ADDED"
    )
    assert sorted(NO_TOPIC_YET - names) == [], (
        "no such page: add it to GIVEN_A_TOPIC, or remove it from ADDED"
    )


def test_the_list_of_pages_with_no_topic_only_shrinks(every):
    """A page leaves it for a topic, and joins it only with a stated reason."""
    digest = hashlib.sha256("\n".join(sorted(REVIEWED)).encode()).hexdigest()
    assert (len(REVIEWED), digest) == (90, REVIEWED_SHA256), (
        "REVIEWED is never edited: use GIVEN_A_TOPIC, or ADDED with a reason"
    )
    names = {str(page) for page in topics.PAGE_REFS}
    owned = {str(page) for topic in every.values() for page in topic.pages}
    assert REVIEWED >= GIVEN_A_TOPIC
    assert sorted((GIVEN_A_TOPIC & names) - owned) == [], "each needs its topic"
    assert sorted(ADDED.keys() & REVIEWED) == [], "a page never comes back"
    assert [page for page, why in ADDED.items() if len(why.split()) < 4] == [], (
        "say why the page can't have a topic yet"
    )


def test_a_topic_is_read_only_by_roles_that_may_open_its_pages(every):
    wrong = [
        f"{where(topic, 'roles')}: {role} may not open {page}"
        for topic in every.values()
        for page in topic.pages
        for role in sorted(topic.roles - access.page_roles(page.key))
    ]
    assert wrong == []


def test_every_link_leads_somewhere_for_one_of_its_readers(every):
    """A link nobody who reads its section may follow is a mistake."""
    wrong = []
    for topic in every.values():
        for section, _line, token, callout in texts(topic):
            for line, address in topics.links(token):
                if not any(
                    rendering.link_target(address, access.reader(role), every)
                    for role in section.roles
                ):
                    wrong.append(f"{where(topic, line)}: {address}")
                if topic.audience == "staff" and address.startswith("help:"):
                    target = every[topics.help_target(address)[0]]
                    if target.audience == "it" and not callout:
                        wrong.append(f"{where(topic, line)}: {address}, not in Ask IT")
    assert wrong == []


def test_the_guide_leads_to_every_menu_entry(every):
    """Each entry is linked by the guide, or by a topic the guide links."""
    assert set(every) >= GUIDE
    reached, read = set(GUIDE), set()
    for slug in GUIDE:
        for _section, _line, token, _callout in texts(every[slug]):
            for _at, address in topics.links(token):
                if address.startswith("help:"):
                    reached.add(topics.help_target(address)[0])
    for slug in reached:
        read |= {page.key for page in every[slug].pages}
        for _section, _line, token, _callout in texts(every[slug]):
            for _at, address in topics.links(token):
                if address.startswith("page:"):
                    read.add(topics.PageRef.parse(address[5:]).key)
    assert sorted(navigation.MENU_NAMES - read) == []


# The cross-links of Stewardship's UI spec ("Help topic groups"), checked
# below for every kind of reader: a link counts for a rule only for the
# readers who may follow it, so a Staff reader without the Family pledges
# designation and a leader of no Ministry are readers of their own.
CROSS_READERS = [
    *(access.reader(role) for role in ROLE_LEVELS),
    access.reader("staff", pledges=False),
    access.reader("ministry_leader", leads=False),
]
# The groups a page topic's Related links, and that together link every
# page topic: the introduction, the campaign year and By role.
FIRST_GROUPS = {"intro", "phase", "role"}
# The first IT topics For Administrators links, besides the guides.
ADMINISTRATORS_IT = {"system-health", "integrations", "users"}


def followed(topic, reader, every, anchor=None):
    """The addresses of ``topic``'s links that ``reader`` may follow, in the
    sections they read: all of them, or the one at ``anchor``."""
    return [
        address
        for section in topic.sections
        if role_level(reader.roles) in section.roles
        and anchor in {None, section.anchor}
        for token, _callout in topics.inlines(section.tokens)
        for _line, address in topics.links(token)
        if rendering.link_target(address, reader, every) is not None
    ]


def links_to(source, target, reader, every):
    """Whether ``source`` links ``target`` for ``reader``, as Linked from
    counts it: a ``help:`` link to it or a ``page:`` link to one of its pages."""
    return access.sees(reader, source) and any(
        centre._links_to(address, target) for address in followed(source, reader, every)
    )


def readers_of(topic):
    """The kinds of reader (``CROSS_READERS``) who see ``topic``."""
    return [reader for reader in CROSS_READERS if access.sees(reader, topic)]


def guides(every):
    """The campaign year's guides: each phase's topic with ``steps``."""
    return [t for t in every.values() if t.group == "phase" and t.steps]


def test_a_page_topic_ends_with_related(every):
    """Its last section is Related, which links a topic of the first three
    groups other than the glossary for each of its readers."""
    pages = {slug for slug, topic in every.items() if topic.group == "page"}
    wrong = []
    for slug in sorted(pages):
        topic = every[slug]
        if topic.sections[-1].anchor != "related":
            wrong.append(f"{slug}.md: doesn't end with ## Related {{#related}}")
            continue
        for reader in readers_of(topic):
            linked = {
                topics.help_target(address)[0]
                for address in followed(topic, reader, every, "related")
                if address.startswith("help:")
            }
            if not any(
                every[name].group in FIRST_GROUPS and name != centre.GLOSSARY
                for name in linked
            ):
                wrong.append(
                    f"{slug}.md: Related links none for {sorted(reader.roles)}"
                )
    assert wrong == []


def test_the_first_three_groups_link_every_page_topic(every):
    """So every page's help can be reached from the introduction, a guide or a
    role topic, by everyone who reads it."""
    first = [topic for topic in every.values() if topic.group in FIRST_GROUPS]
    wrong = [
        f"{topic.slug}.md, for {sorted(reader.roles)}"
        for topic in every.values()
        if topic.group == "page"
        for reader in readers_of(topic)
        if not any(links_to(source, topic, reader, every) for source in first)
    ]
    assert wrong == []


def test_how_stewardship_works_links_each_guide_and_role_topic(every):
    start = every[centre.START]
    wanted = guides(every) + [t for t in every.values() if t.group == "role"]
    wrong = [
        f"{topic.slug}, for {sorted(reader.roles)}"
        for topic in wanted
        for reader in readers_of(topic)
        if access.sees(reader, start) and not links_to(start, topic, reader, every)
    ]
    assert wrong == []


def test_each_role_topic_links_what_its_role_reads(every):
    """Each guide its role reads; For Staff and For Ministry leaders also
    every page topic their role reads, and For Administrators the first IT
    topics."""
    wrong = []
    for role_topic in (t for t in every.values() if t.group == "role"):
        role = centre.role_of(role_topic)
        wanted = guides(every)
        if role == "administrator":
            wanted += [every[slug] for slug in sorted(ADMINISTRATORS_IT)]
        else:
            wanted += [t for t in every.values() if t.group == "page"]
        for reader in CROSS_READERS:
            if role_level(reader.roles) != role:
                continue
            wrong += [
                f"{role_topic.slug}.md -> {topic.slug}, for {sorted(reader.roles)}"
                for topic in wanted
                if access.sees(reader, topic)
                and not links_to(role_topic, topic, reader, every)
            ]
    assert wrong == []


def test_each_guide_ends_with_common_problems(every):
    """Which links a question or a page topic's section for each reader."""
    wrong = []
    for guide in guides(every):
        if guide.sections[-1].anchor != centre.PROBLEMS:
            wrong.append(f"{guide.slug}.md: doesn't end with Common problems")
            continue
        for reader in readers_of(guide):
            sections = [
                topics.help_target(address)
                for address in followed(guide, reader, every, centre.PROBLEMS)
                if address.startswith("help:")
            ]
            if not any(
                anchor and every[name].group in {"faq", "page"}
                for name, anchor in sections
            ):
                wrong.append(f"{guide.slug}.md: none for {sorted(reader.roles)}")
    assert wrong == []


def known(condition, facts):
    """Whether an ``{% if %}`` condition is True or False; None if not known.

    ``facts`` are variables' values: text compared with ``==`` or ``!=``, or
    None for a variable that is false.
    """
    answers = set()
    for part in condition.split(" and "):
        found = re.fullmatch(r"(\w+)(?: (==|!=) ['\"](\w+)['\"])?", part.strip())
        if not found or found[1] not in facts or " or " in condition:
            answers.add(None)
        elif found[2]:
            answers.add((facts[found[1]] == found[3]) == (found[2] == "=="))
        else:
            answers.add(bool(facts[found[1]]))
    return False if False in answers else None if None in answers else True


def drawn_parts(text, facts):
    """A template's text, without the branches ``facts`` say aren't drawn."""
    kept, branches = [], []
    for part in re.split(r"({%.*?%})", text):
        tag = re.fullmatch(r"{%\s*(if|elif|else|endif)\b\s*(.*?)\s*%}", part)
        if not tag:
            if all(shown for shown, _taken in branches):
                kept.append(part)
        elif tag[1] == "endif":
            branches.pop()
        else:
            answer = True if tag[1] == "else" else known(tag[2], facts)
            taken = False if tag[1] == "if" else branches.pop()[1]
            shown = not taken and answer is not False
            branches.append((shown, taken or answer is True))
    return "".join(kept)


def template_labels(name, seen, facts):
    """Every translated string of a template and the templates it includes."""
    if name in seen:
        return set()
    seen.add(name)
    text = COMMENT.sub("", (TEMPLATE_DIR / name).read_text(encoding="utf-8"))
    text = drawn_parts(text, facts)
    labels = {
        " ".join((first or second or block).split())
        for first, second, block in re.findall(
            r"""{% translate (?:"([^"]*)"|'([^']*)')"""
            r"|{% blocktranslate[^%]*%}(.*?){% (?:plural|endblocktranslate)",
            text,
            re.S,
        )
    }
    # A translated argument of a tag: {% include … with legend=_("Filters") %}.
    # An export row's label names its group for screen readers only; its
    # buttons say "Export XLSX" and so on.
    for tag in re.findall(r"{%.*?%}", text, re.S):
        if not tag.startswith("{% export_actions"):
            labels |= set(re.findall(r"""\b_\("([^"]*)"\)""", tag))
    for included in re.findall(r"""{% include ["']stewardship/([^"']+)""", text):
        labels |= template_labels(included, seen, facts)
    return labels


def page_labels(page):
    """Every label ``page`` can draw, from its templates and its label tables."""
    assert page.key in PAGE_TEMPLATES, f"add {page}'s template to PAGE_TEMPLATES"
    facts = PAGE_FACTS.get(str(page), {})
    seen, labels = set(), set()
    template = PAGE_REF_TEMPLATES.get(str(page), PAGE_TEMPLATES[page.key])
    for name in (template, *MODULE_TEMPLATES.get(page.key, ())):
        labels |= template_labels(name, seen, facts)
    return labels | TABLE_LABELS.get(str(page), set())


def test_a_label_is_of_its_own_page():
    """Stored values, icon names and another page's controls are no labels."""
    requests = page_labels(topics.PageRef("ministry_report"))
    assert requests >= {"To review", "Confirmed", "Accepted", "Accept", "Every stage"}
    assert not requests & {"confirmed", "to_review", "entered_box"}
    assert not requests & {"Handled", "To handle"}
    census = page_labels(topics.PageRef("census_changes"))
    assert census >= {"To review and Conflict", "Withdraw", "How it reaches ParishSoft"}
    assert not census & {"Handled", "To handle", "Ministry"}
    information = page_labels(topics.PageRef("information_queue"))
    assert information >= {"Handled", "Include complete Staff workflow history"}
    assert not information & {"Edit", "Entered by hand", "Conflict"}
    # A row's toggle says Entered (#4335); no such action on Information or
    # Limitations.
    assert "Entered" in requests and "Entered" in census
    assert "Entered" not in information
    assert "Entered" not in page_labels(topics.PageRef("limitations_report"))
    wizard = page_labels(topics.PageRef("review_wizard"))
    assert wizard >= {"Stream", "Filters", "Basic", "Advanced", "Start"}
    # An export row's group name is not drawn, so it is no label.
    assert not page_labels(topics.PageRef("family_directory")) & {
        "Export complete results"
    }
    parishsoft = page_labels(topics.PageRef("integration_settings", "parishsoft"))
    assert parishsoft >= {"New ParishSoft API key", "Save", "Apply", "Basic schedule"}
    assert not parishsoft & {
        "New Slack bot token",
        "Remove Slack",
        "Slack channel ID",
        "Test access",
        "Turn off off-site copies",
    }
    # The other integrations' pages (#2744): each its own form and branches,
    # and the backup key its own template.
    email = page_labels(topics.PageRef("integration_settings", "email"))
    assert email >= {"From address", "Reply-to address", "Save", "Apply"}
    assert not email & {"Remove Slack", "Test access", "Slack channel ID"}
    key = page_labels(topics.PageRef("integration_settings", "backup_key"))
    assert key >= {"Key in use", "New public key"} and "Save" not in key


@pytest.mark.parametrize(
    "text,expected",
    [
        ("{% if target == 'a' %}1{% else %}2{% endif %}", "1"),
        ("{% if target != 'a' %}1{% elif x %}2{% else %}3{% endif %}", "23"),
        ("{% if x and target == 'b' %}1{% endif %}2", "2"),
        ("{% if x or target == 'b' %}1{% endif %}2", "12"),
        ("{% if no %}1{% if x %}2{% endif %}{% endif %}3", "3"),
        ("{% if x %}1{% elif target == 'a' %}2{% else %}3{% endif %}", "12"),
    ],
)
def test_branches_drawn_only_for_another_page_are_left_out(text, expected):
    assert drawn_parts(text, {"target": "a", "no": None}) == expected


def test_every_control_a_topic_names_is_on_its_page(every):
    """Bold is a control's label, word for word, or a lead-in that ends in a colon.

    The control is on one of the topic's pages or on a page linked in the same
    section. A lead-in starts its paragraph or list item, so a colon elsewhere
    can't hide a control from this check.
    """
    labels = {}
    wrong = []
    # A section that is the Help of a page outside the registry (#3196):
    # its controls are that page's.
    outside = {}
    for (route, argument), found in control.OUTSIDE.items():
        outside.setdefault(found, set()).update(outside_labels(route, argument))
    for topic in every.values():
        for section in topic.sections:
            pages = set(topic.pages)
            own = outside.get((topic.slug, section.anchor), set())
            for token, _callout in topics.inlines(section.tokens):
                pages |= {
                    topics.PageRef.parse(address[5:])
                    for _line, address in topics.links(token)
                    if address.startswith("page:")
                }
            for token, _callout in topics.inlines(section.tokens):
                for line, words in topics.bold_runs(token):
                    if words.endswith(":"):
                        if not token.content.startswith(f"**{words}**"):
                            wrong.append(f"{where(topic, line)}: {words!r} isn't first")
                        continue
                    for page in pages - labels.keys():
                        labels[page] = page_labels(page)
                    if words not in own and not any(
                        words in labels[page] for page in pages
                    ):
                        wrong.append(f"{where(topic, line)}: {words!r} is on no page")
    assert wrong == []


def test_help_prepares_a_parish_whose_memberships_end_on_one_day(every):
    """What a refused refresh, a second membership and a late answer do (#4239),
    and that a parish without leaders is told to skip what is about them."""
    refused = section_words(every["system-health"], "refresh")
    assert "Members, Ministry memberships or email addresses" in refused
    # The page's own name for the count, and the check before the button.
    assert "Ministry roster entries is the only one" in refused
    steps = ("look up some Members", "Compare the After count", "tick the box")
    assert [refused.index(step) for step in steps] == sorted(map(refused.index, steps))
    renew = section_words(every["memberships-to-renew"], "renew")
    assert "change the end date of the membership that is there" in renew
    assert "only if ParishSoft doesn't let you change the date" in renew
    # A late answer takes no earlier wish off the list (#4263).
    late = section_words(every["after-the-campaign"], "late")
    assert "until somebody renews it" in late and "first" not in late
    which = section_words(every["memberships-to-renew"], "which")
    assert "until somebody renews it or the Family says otherwise" in which
    # How to clear a membership ended on purpose, and what can't be cleared.
    gone = section_words(every["memberships-to-renew"], "gone")
    assert "If you ended it on purpose, choose Add on Ministry requests" in gone
    assert "choose Entered on its row. The membership's row here goes away" in gone
    rows = section_words(every["finish-the-campaign"], "rows")
    assert "ended one on purpose, add a leave for it" in rows
    leave = section_words(every["memberships-to-renew"], "leave")
    assert "can't add a leave for a Ministry that was removed" in leave
    enter = section_words(every["ministry-requests"], "enter")
    assert "give a join the new end date" in enter
    # Without Financial stewardship there is no period, nor its line (#4343).
    assert "A campaign that doesn't ask for pledges has no such period" in enter
    for slug in ("during-the-campaign", "for-staff"):
        words = section_words(every[slug], "leaders")
        assert "If your parish names no Ministry leaders" in words


def test_help_says_which_files_answer_a_later_question(every):
    """The lists to download before the site goes, each with the choices that
    make its file whole (#4244), and that being finished doesn't end the site."""
    topic = every["after-the-campaign"]
    for slug in ("after-the-campaign", "finish-the-campaign"):
        assert "no reason to take the site down" in section_words(every[slug], None)
    later = section_words(topic, "later")
    # Its own table's History file is the only one that holds every request.
    whole = information_worklist.EXPORT_FILTERS[Stage.HISTORY.value]
    assert whole == ("all", "any", "any")
    assert "This one file holds every request" in later
    assert "A census answer that a Family left as it was is in no file" in later
    assert "emails are only in the file that its Timeline gives" in later
    # The directory's own list leaves out who left; the Submitted one adds them.
    assert "Response at Submitted, which adds the Families that left" in later
    assert "Pledges and Limitations have no History" in later
    assert Stage.HISTORY not in {*pledge_review_views.STAGES, *limitations.STAGES}
    section = next(s for s in topic.sections if s.anchor == "later")
    linked = {
        address[5:]
        for token, _callout in topics.inlines(section.tokens)
        for _line, address in topics.links(token)
        if address.startswith("page:")
    }
    # The same lists as the row of Finish the campaign that links them.
    lists = {name for name, *_ in finish_campaign.LISTS}
    assert linked == {"finish_campaign", *lists}
    # Staff clean up too; only an Administrator takes the lists.
    assert section.roles == {"administrator"}
    delete = next(s for s in topic.sections if s.anchor == "delete")
    assert "staff" in (delete.roles or topic.roles)


def test_the_phone_help_says_what_cannot_be_undone(every):
    """A link in the wrong hands, a submitted form and a text once written
    (#4350): each with what to do, and what to tell the caller."""
    phone = every["phone-calls-and-paper-forms"]
    # A code, or a call back, never reaches a former spouse.
    caller = section_words(phone, "caller")
    assert "only to the caller's own email address or phone number" in caller
    assert "never to a shared one or another person's" in caller
    assert "Do the same after a separation" in caller
    getting_in = section_words(phone, "getting-in")
    assert "Don't type the pledge only into ParishSoft" in getting_in
    # The old link's holder reads what ParishSoft has: ask before correcting it.
    steps = (
        "first ask whether that person may see",
        "a code can't be changed",
        "correct the address in ParishSoft",
        "change nothing in ParishSoft or on the form yet",
    )
    start = getting_in.index("You wrote to a wrong address")
    places = [getting_in.index(step, start) for step in steps]
    assert places == sorted(places)
    record = section_words(phone, "new-record")
    assert "put nothing new on the old Family's records or form" in record
    assert "but keep a new address or phone number for step 2" in record
    assert "Only then put in a new address or phone number" in record
    # The Timeline's own words say that the old code has stopped.
    assert str(timelines.REACH["ineligible"]) in record
    assert "decide the Census changes and Ministry requests" in record
    assert "The whole earlier answer, the pledge too, stays" in record
    assert "A Ministry gets no such row" in section_words(phone, "change")
    wrong_form = section_words(phone, "wrong-form")
    assert "A submitted form can't be taken back" in wrong_form
    assert "It counts as having answered, so it gets no reminder" in wrong_form
    # Ignore keeps a pledge's money in the totals; an Edit to $0 doesn't.
    assert "Edit the wrong pledge to $0 and choose Entered" in wrong_form
    # Only before the refresh can a deceased Member's request be ignored.
    household = section_words(phone, "household")
    ignore = household.index("first undo that person's Ministry requests")
    assert ignore < household.index("Then mark the Member deceased")
    # What clearing a text leaves behind, which Limitations points to as well.
    remove = section_words(every["additional-information"], "remove")
    assert "Never say that it is deleted" in remove
    for left in ("at History", "saved copies of report emails", "backups"):
        assert left in remove
    assert Stage.HISTORY not in limitations.STAGES
    assert "A box has no History" in remove
    for topic in (phone, every["limitations"]):
        assert "help:additional-information#remove" in {
            address
            for section in topic.sections
            for token, _callout in topics.inlines(section.tokens)
            for _line, address in topics.links(token)
        }


def test_the_help_says_what_to_do_before_a_bounced_address_is_corrected(every):
    """A correction takes the Family off the only list (#4380), a stranger may
    have the email, and the messages come where nobody may look."""
    correct = section_words(every["refused-addresses"], "correct")
    # A refused invitation goes again by itself, so it comes before the steps.
    steps = (
        "shows Failed, because the mail service refused every address, correct the",
        "doesn't say to give the Family its code, only correct the address",
        "write the Family down: this email isn't sent again",
        "Give the Family its code, by phone",
        "Correct the address in ParishSoft. If you haven't reached the Family yet",
        "Don't let this wait past the next reminder",
    )
    places = [correct.index(step) for step in steps]
    assert places == sorted(places)
    # The page's own words, which the first step repeats.
    following = (TEMPLATE_DIR / "delivery-next.html").read_text(encoding="utf-8")
    assert "Give the Family its code now" in following
    come_back = section_words(every["when-something-goes-wrong"], "bounces")
    bounced = section_words(every["sent-mail"], "bounced")
    for words in (come_back, bounced):
        assert "From address set on Outgoing email addresses, not at the" in words
        assert "can hold the Family's code and link" in words
        assert "delayed" in words and "domain" in words
    assert "for each Family that has this address" in come_back
    assert "Report a bounce once for each Family" in bounced
    opening = section_words(every["during-the-campaign"], "opening-day")
    assert 'on the next three days, read the "delivery failed" messages' in opening
    # Staff can't see a bounce, so they ask an Administrator.
    phone = section_words(every["phone-calls-and-paper-forms"], "getting-in")
    call = phone[: phone.index("I want to pledge by phone")]
    checks = (
        "first check who is calling: an email address alone proves nothing",
        "give the code",
        "ask an Administrator whether the email came back from every one",
    )
    places = [call.index(check) for check in checks]
    assert places == sorted(places)
    assert "somebody else may have the email. Before you type anything" in call


def test_the_help_says_when_to_post_a_letter_and_what_it_must_say(every):
    """#4383: a letter posted while the site is in Testing costs a Family its
    answers, and nothing on the site knows who got one."""
    directory = every["family-directory"]
    postal = section_words(directory, "postal")
    # Before anything about the file: print at any time, post later.
    steps = (
        "Print the letters at any time, in Testing too",
        "post them only after an Administrator has confirmed Production",
        "is deleted",
        "Only while going live is under way are downloads locked",
        "Include mailing columns",
        "A surname alone as the Addressee",
        # An address counts as usable without a ZIP, and the Addressee has no
        # suffix (#4474).
        "An empty ZIP",
        "Two rows with the same Addressee and address",
        "An address abroad",
    )
    places = [postal.index(step) for step in steps]
    assert places == sorted(places)
    letters = section_words(directory, "letters")
    for words in (
        "word processor's own mail merge",
        "this portal's address without /admin/ and what follows it",
        "first and last day",
        "phone number",
        "a code has no numbers and never the letters I, L or O",
        "this site doesn't record who got a letter",
        # Printed early, the list can be old by the time they are posted.
        "take out the Families that are no longer in it",
        # The refused and the new alike; no filter finds just these.
        "Write to each Family that is only in the new file",
    ):
        assert words in letters, words
    before = section_words(every["before-the-campaign"], "dates")
    assert "post it once you have confirmed Production" in before
    live = section_words(every["before-the-campaign"], "go-live")
    assert live.index("confirm Production") < live.index("post the letters")
    phone = section_words(every["phone-calls-and-paper-forms"], "getting-in")
    assert "or opened the letter, can open the form" in phone
    assert phone.index("You wrote to a wrong address") < phone.index(
        "A letter came back unopened"
    )


def test_the_help_says_how_to_tell_people_the_address(every):
    """#4404: the address for a bulletin, a poster and Facebook, and the two
    traps: a site still in Testing, and a QR code of one Family's link. It
    quotes the page that a visitor sees before the opening day."""
    guide = every["before-the-campaign"]
    tell = section_words(guide, "tell-people")
    for words in (
        "this portal's address without /admin/ and what follows it",
        "still in Testing mode: don't announce the address yet",
        'without "www." in front and without a period after it',
        "Say whom to call without one",
        "never from a link in an email, which opens one Family's form",
        "from the opening day on",
        "never to post or forward their own link or code",
    ):
        assert words in tell, words
    page = render_to_string(
        "stewardship/family-unavailable.html", {"availability_opens": True}
    )
    assert "This campaign hasn't opened yet" in tell
    assert "<h1>This campaign hasn't opened yet</h1>" in page


def test_the_help_says_what_to_do_with_a_familys_reply(every):
    """#4389: a reply quotes the Family's code and link, can go to both
    spouses, and often lacks what the form needs."""
    phone = every["phone-calls-and-paper-forms"]
    email = section_words(phone, "email")
    for words in (
        "look for the sender's address under Contact details",
        # The number on record can be the former spouse's.
        "on a number there that is theirs alone",
        "choose Reply, not Reply all",
        "delete the quoted invitation",
        "Never forward it",
        "count once you type them with Open form",
        "no longer monitored",
    ):
        assert words in email, words
    getting_in = section_words(phone, "getting-in")
    assert "If not, the reminders go on: offer to fill in the form" in getting_in
    household = section_words(phone, "household")
    # One spouse's "I left" must not end the other's code and mail.
    left = household[household.index("We left the parish") :]
    asked = left.index("If one spouse stays, leave the Family as it is")
    assert asked < left.index("make the Family inactive")
    # A widow or widower is not asked again. A Family with no Member that counts
    # leaves the campaign by itself; one with no Head gets letters only.
    died = household[household.index("My husband died") :]
    assert "unless they want to take part, stop the reminders too" in died
    assert "nobody is left in the Family, its campaign mail stops, letters too" in died
    assert "until then the Family gets only letters" in died
    # Staff can't open the WorkGroup's topic, so theirs says it as well.
    later = section_words(every["no-reminders-workgroup"], "add")
    for words in (household, later):
        assert 'Timeline says "Reminders skipped"' in words
    addresses = section_words(every["integrations"], "addresses")
    assert "Let only people who may see Family codes read either mailbox" in addresses
    for anchor in ("opening-day", "day-before-reminder"):
        words = section_words(every["during-the-campaign"], anchor)
        assert "Families' own replies" in words


def test_the_help_says_how_to_type_what_a_refresh_recognises(every):
    """Somebody typing row after row learns there what a refresh compares (#4360)."""
    census = every["census-changes"]
    # Before the value is typed, where Edit is still offered.
    decide = section_words(census, "decide")
    assert "Mary for mary or Jr. for Jr, Edit it here first" in decide
    # A home address may be typed "St." for "Street" (see "enter"), so no Edit first.
    assert "St. for Street" not in decide
    enter = section_words(census, "enter")
    # The refresh compares the Reviewer's value where there is one.
    assert "Type the Reviewer's value into ParishSoft, or the Family's answer" in enter
    assert "exactly as the row shows it, capitals and periods too" in enter
    # Nobody is told to type the worse spelling: Edit comes first, after an undo.
    stop = (
        "such as Mary for mary, don't type it yet: choose the row's filled Accept, "
        "which sends it back to review, and Edit it there"
    )
    assert stop in enter
    assert "such as Apt 4, goes in the second address line" in enter
    # Any status but these leaves the Member in the Family (``census_source``).
    assert "make the Member inactive, or move them to their own Family" in enter
    assert "any other status, or with only a new address, ParishSoft still" in enter
    mismatch = section_words(census, "mismatch")
    assert "if ParishSoft is wrong, correct it" in mismatch
    assert "A Member who moved out must be inactive or in another Family" in mismatch
    # The change itself may hold what nobody sees (#4391). Saved as the Edit window
    # drew it, it would stay.
    assert "At both stages, two names or addresses can look the same" in mismatch
    cure = "Edit it in the same way, but clear the box and type the value again"
    assert cure in mismatch
    # Once for a name, once for a home address.
    assert mismatch.count("keep ParishSoft's spelling") == 2
    pledges = every["pledges"]
    typing = section_words(pledges, "enter")
    assert "the sum of all the Family's pledges that count" in typing
    # Only a pledge that counts is changed: last year's is a record of its own.
    assert "If one that counts is already there, change it" in typing
    assert "Leave pledges of other years as they are" in typing
    differs = section_words(pledges, "differs")
    assert "a different amount" in differs and "a second pledge" in differs
    assert "Not seen in ParishSoft means" in differs
    roster = every["ministry-requests"]
    for undated in ({}, {"startDate": None, "endDate": None}):
        assert not ministry_membership_is_current(undated)
    assert "neither date doesn't count: give a join its start date" in section_words(
        roster, "not-seen"
    )


def test_the_steps_to_keep_parishsofts_spelling_are_the_buttons_of_the_row(every):
    """Each step of "When only the spelling differs" names the button that the
    row offers at that Stage, whether the change was accepted or edited (#4360)."""
    words = section_words(every["census-changes"], "spelling")
    steps = (
        # The row shows ParishSoft now only until its mark is undone.
        "First write down the value exactly as ParishSoft has it",
        "set Stage to Every stage",
        "Entered by hand, Not seen in ParishSoft or Entered incorrectly: step 1",
        "To enter by hand or Ready to update: step 2",
        "To review or Conflict: step 3",
        "If the row moves to Conflict while you work, go on with step 3",
        "Undo the mark, and say why: choose the row's filled Entered, or its filled "
        "Accept at Entered incorrectly",
        "Undo the decision: choose the filled Accept",
        "back to To review or Conflict",
        "Choose Edit, and enter the value you wrote down",
        "Choose Entered.",
        "A row at Ready to update has nothing to mark",
    )
    places = [words.index(step) for step in steps]
    assert places == sorted(places)

    def offered(stage, decision, by_hand=True):
        """``(filled button that undoes, other buttons)`` of a row at ``stage``."""
        icons = row_icons(
            Stream.CENSUS,
            Placement(stage, decision),
            {"staff"},
            name="Pat",
            by_hand=by_hand,
        )
        active = [icon for icon in icons if icon["active"]]
        return (
            [icon["text"] for icon in active if icon["undo"]],
            [icon["text"] for icon in active if not icon["undo"]],
        )

    for decision in (Decision.ACCEPTED, Decision.ACCEPTED_EDITED):
        assert offered(Stage.ENTERED_BY_HAND, decision) == (["Entered"], [])
        assert offered(Stage.ENTERED_INCORRECTLY, decision) == (["Accept"], ["Entered"])
        assert offered(Stage.TO_ENTER_BY_HAND, decision) == (["Accept"], ["Entered"])
        # A change the update run carries waits there, with no mark to make.
        ready = offered(Stage.READY_TO_UPDATE, decision, by_hand=False)
        assert ready == (["Accept"], [])
        for stage in (Stage.ENTERED_BY_HAND, Stage.ENTERED_INCORRECTLY):
            assert undo_needs_note(stage)
            for by_hand, after in (
                (True, Stage.TO_ENTER_BY_HAND),
                (False, Stage.READY_TO_UPDATE),
            ):
                placed = Placement(stage, decision)
                assert undo_stage(Stream.CENSUS, placed, by_hand=by_hand) is after
    # Neither has a filled button, so both begin at Edit.
    for stage in (Stage.TO_REVIEW, Stage.CONFLICT):
        filled, others = offered(stage, None)
        assert filled == [] and "Edit" in others


def test_no_ministry_leader_is_sent_to_it(every):
    """A leader asks the parish office or a Staff person (an Administrator decision)."""
    wrong = []
    for topic in every.values():
        for section, line, token, callout in texts(topic):
            read = topic.audience == "staff" and "ministry_leader" in section.roles
            if read and (callout or re.search(r"\bIT\b", topics.plain(token))):
                wrong.append(f"{where(topic, line)}: a Ministry leader reads this")
    assert wrong == []


def section_words(topic, anchor):
    """The plain words of ``topic``'s section ``anchor``, its lines joined."""
    return " ".join(
        " ".join(topics.plain(token).split())
        for section, _line, token, _callout in texts(topic)
        if section.anchor == anchor
    )


# What the setup wizard's and the Restore review's retired About panels said
# that a reader must still find, by the section the page's Help opens (#3196).
RETIRED_PANEL_FACTS = {
    ("set-up-stewardship", "access"): (
        "highest role it is listed under",
        "never by a whole domain",
        "keeps its Administrator access",
        "the Users page",
    ),
    ("set-up-stewardship", "testing"): ("can't be changed after setup",),
    ("set-up-stewardship", "google-workspace"): (
        "https://mail.google.com/",
        "Outgoing email settings and the Testing recipient saved first",
    ),
    ("set-up-stewardship", "source"): (
        "usually takes a few seconds",
        "loaded when setup finishes",
        "changes nothing in ParishSoft",
    ),
    ("set-up-stewardship", "backup"): (
        "never holds the private key",
        "without it no backup can be restored",
    ),
    ("set-up-stewardship", "keys"): ("never shown again", "Integrations"),
    ("set-up-stewardship", "finish"): ("can't change the locked settings",),
    ("held-emails", "restore-review"): (
        "Families can't sign in",
        "no Family email is sent",
        "sent log",
        "Undecided emails stay held",
    ),
}


@pytest.mark.parametrize("where_", sorted(RETIRED_PANEL_FACTS), ids=str)
def test_the_retired_setup_and_restore_panels_facts_are_in_their_sections(
    every, where_
):
    """Each fact is in the section the page's Help opens, not just somewhere."""
    slug, anchor = where_
    words = section_words(every[slug], anchor)
    assert [f for f in RETIRED_PANEL_FACTS[where_] if f not in words] == []


def test_the_parishsoft_host_is_the_one_refreshes_use(every):
    """Connect ParishSoft names the host a server must reach."""
    topic = every["connect-parishsoft"]
    hosts = {
        where(topic, line): child.content
        for _section, _line, token, _callout in texts(topic)
        for line, child in topics.lines_of(token)
        if child.type == "code_inline" and "." in child.content
    }
    assert set(hosts.values()) == {urlsplit(DEFAULT_API_BASE_URL).hostname}, hosts


def test_no_topic_says_the_system_never_changes_parishsoft(every):
    """Update ParishSoft writes there, so no topic says nothing ever does (#3415)."""
    wrong = [
        f"{where(topic, place)}: {text}"
        for topic in every.values()
        for place, text in (
            *lines(topic),
            *((line, topics.plain(token)) for _s, line, token, _c in texts(topic)),
        )
        if NEVER_CHANGES_PARISHSOFT.search(text)
    ]
    assert wrong == []


@pytest.mark.parametrize(
    ("text", "claim"),
    [
        ("The system only reads from ParishSoft.", True),
        ("It only reads; the system never changes ParishSoft data.", True),
        ("The site reads it and never writes to ParishSoft.", True),
        ("The ParishSoft API key it uses is read-only.", True),
        ("It does not write back into ParishSoft.", True),
        ("The system does not modify ParishSoft.", True),
        ("The system won't change ParishSoft.", True),
        ("ParishKit will not update ParishSoft records.", True),
        ("The system has read-only access to ParishSoft.", True),
        ("Nothing is ever written to ParishSoft.", True),
        ("The system reads ParishSoft but never writes to it.", True),
        ("Families are read nightly. The site never writes to ParishSoft.", True),
        ("It never writes to ParishSoft.", True),
        ("Refreshing changes nothing in ParishSoft and sends no mail.", False),
        ("This page never changes ParishSoft.", False),
        ("Undoing never changes ParishSoft: correct it there yourself.", False),
        ("The system uses the key to read Families from ParishSoft.", False),
        ("In Testing mode, the system never changes ParishSoft.", False),
        ("On this page, the system never writes to ParishSoft.", False),
        ("This step does not change ParishSoft; it only reads.", False),
        ("The system never writes to Slack; ParishSoft is read nightly.", False),
        ("It reads Members from ParishSoft and changes nothing in ParishSoft.", False),
        ("Undoing changes only this record. Nothing is written to ParishSoft.", False),
        (
            "Writing is off unless the deployment's parishsoft_publication "
            "setting is turned on; then the system can also write the census "
            "changes an Administrator applies with Update ParishSoft.",
            False,
        ),
    ],
)
def test_the_never_changes_parishsoft_scan_finds_the_claim(text, claim):
    """The scan flags a whole-system claim, not one step's or page's."""
    assert bool(NEVER_CHANGES_PARISHSOFT.search(text)) is claim


def test_quoted_alert_defaults_are_the_configurations(every):
    """A topic that quotes an ``operational_alerts`` setting's default, as
    "`operational_alerts.source_stale_seconds` (30 minutes by default)",
    quotes ``IncidentPolicy``'s own (a guard the help audit asks for, #3196:
    the panel it replaced read the live value)."""
    quoted = re.compile(r"operational_alerts\.(\w+) \((\d+) minutes by default\)")
    default = IncidentPolicy()
    found, wrong = [], []
    for topic in every.values():
        for _section, line, token, _callout in texts(topic):
            for name, minutes in quoted.findall(topics.plain(token)):
                found.append(name)
                if int(minutes) != getattr(default, name) // 60:
                    wrong.append(f"{where(topic, line)}: {name} is {minutes}")
    assert "source_stale_seconds" in found and wrong == []


def test_a_topics_summary_is_one_short_sentence(every):
    """And so is each of its steps'."""
    wrong = [
        f"{where(topic, field)}: {text}"
        for topic in every.values()
        for field, text in lines(topic)
        if field != "title"
        and (len(text.split()) > SUMMARY_WORDS or not re.fullmatch(r"[^.?!]+\.", text))
    ]
    assert wrong == []


def test_paragraphs_are_short(every):
    wrong = [
        f"{where(topic, line)}: {len(topics.plain(token).split())} words"
        for topic in every.values()
        for _section, line, token, _callout in texts(topic)
        if len(topics.plain(token).split()) > PARAGRAPH_WORDS
    ]
    assert wrong == []


def test_a_staff_topic_uses_no_it_words_outside_ask_it(every):
    wrong = []
    for topic in every.values():
        if topic.audience != "staff":
            continue
        for field, text in lines(topic):
            for word in IT_TERMS.findall(text):
                wrong.append(f"{where(topic, field)}: {word!r}")
        for _section, line, token, callout in texts(topic):
            if not callout:
                for word in IT_TERMS.findall(topics.plain(token)):
                    wrong.append(f"{where(topic, line)}: {word!r}")
    assert wrong == []


def test_it_words_are_found():
    """The list is matched as whole words, in any case."""
    assert IT_TERMS.findall("The API key, an OAuth client and DNS.") == [
        "API",
        "OAuth",
        "DNS",
    ]
    assert not IT_TERMS.search("Scoped? No: the observers, capital and JSONs.")


def test_topics_use_no_retired_word(every):
    """The retired words of the UX conventions, with their replacements there.

    Wording kept on purpose is left out first, as on the pages: "IT staff",
    the audience of Questions for IT staff, is not the Staff role."""
    wrong = []
    for topic in every.values():
        found = [*lines(topic)] + [
            (line, topics.plain(token))
            for _section, line, token, _callout in texts(topic)
        ]
        for line, text in found:
            text = KEPT.sub("", text)
            for term, pattern in RETIRED.items():
                # A word retired in one area only is paired with its paths.
                if isinstance(pattern, tuple):
                    pattern, paths = pattern
                    if not paths.search(topic.slug):
                        continue
                if pattern.search(text):
                    wrong.append(f"{where(topic, line)}: {term!r}")
    assert wrong == []


@pytest.mark.parametrize(
    "ignore", [".dockerignore", "deploy/stewardship/Dockerfile.dockerignore"]
)
def test_the_image_gets_the_topics(ignore):
    """Both ignore files admit exactly the help folder's Markdown."""
    text = (PACKAGE.parents[2] / ignore).read_text(encoding="utf-8")
    assert "!src/parishkit/stewardship/help/**/*.md" in text.splitlines()
    assert "!src/**/*.md" not in text
