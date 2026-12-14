"""The help panel's read of a topic (#3196), without a database.

A topic's address answers the shared panel's read with the topic alone
(``help_views.help_topic``), held to the shared component's contract
(``tests/shared_ui/help_panel.py``). ``database/test_admin_help_postgresql``
reads it through the portal.
"""

import json
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.test import RequestFactory
from shared_ui import help_panel

from parishkit.stewardship.accounts import help_views
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.accounts.role_refusal import signed_out
from parishkit.stewardship.help import access, rendering, topics

ADMINISTRATOR = Principal(UUID(int=1), frozenset({"administrator"}))
STAFF = Principal(UUID(int=2), frozenset({"staff"}), pledges=True)
# Staff without the Family pledges designation (#3018).
UNDESIGNATED = Principal(UUID(int=5), frozenset({"staff"}))
LEADER = Principal(UUID(int=3), frozenset({"ministry_leader"}), frozenset({7}))
# A Ministry leader who leads no Ministry now, so opens no page but Home.
LEADS_NOTHING = Principal(UUID(int=4), frozenset({"ministry_leader"}))
EVERYONE = [ADMINISTRATOR, STAFF, UNDESIGNATED, LEADER, LEADS_NOTHING]
PANEL_READ = {"HTTP_X_PARISHKIT_READ": "passive", "HTTP_X_PARISHKIT_REGION": "help"}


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
        "roles: [administrator]\nphase: any\n---\n## A {#a}\n\n### B {#b}\n",
    )[0]
    html = rendering.sanitize(
        rendering.draw(found, ADMINISTRATOR, {"users": found}, rendering.PANEL_LEVELS)
    )
    assert html == '<h4 id="help-users-a">A</h4>\n<h5 id="help-users-b">B</h5>\n'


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
