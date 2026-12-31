"""The notice that ParishSoft's new data is refused (#4463).

Pure tests of the shared notice, its passive status's admission and answers,
and the pages that draw it. When data counts as refused is in
database/test_refused_refresh_postgresql.py and
database/test_source_drop_acceptance_postgresql.py; how the notice goes in
place is in browser/test_memberships_to_renew.py.
"""

import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import DatabaseError
from django.template.loader import render_to_string
from django.test import RequestFactory

from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.reports import refused_refresh

READ = datetime(2054, 10, 20, 15, 30, tzinfo=UTC)
STAFF = Principal(uuid4(), frozenset({"staff"}))
LEADER = Principal(uuid4(), frozenset({"ministry_leader"}), frozenset({4}))
TEMPLATES = Path(refused_refresh.__file__).parents[1] / "accounts/templates/stewardship"


def drawn(monkeypatch, since, **options):
    """The notice as a page draws it while data read at ``since`` is in use."""
    monkeypatch.setattr(refused_refresh, "refused_data_time", lambda: since)
    context = refused_refresh.refused_refresh_context(**options)
    return render_to_string(refused_refresh.TEMPLATE, context)


def test_nothing_is_drawn_while_no_data_is_refused(monkeypatch):
    """No region either, so an ordinary page polls nothing."""
    assert drawn(monkeypatch, None).strip() == ""


def test_the_notice_says_what_happens_to_what_was_typed(monkeypatch):
    """Since when it wasn't read, that it will be, and not to type it again;
    with no link, since Staff can't open System health."""
    html = drawn(monkeypatch, READ)
    text = " ".join(re.sub(r"<[^>]+>", "", html).split())
    assert "isn't taking in ParishSoft's new data at the moment" in text
    assert f"typed into ParishSoft after {READ.isoformat()}, and reads it" in text
    assert "don't type it again" in text
    assert "<a " not in html
    assert 'data-live-pending data-live-announce="The site isn' in html
    assert 'data-live-interval="60000"' in html
    assert '<div id="refused-refresh" data-grow-only>' in html
    assert 'data-live-url="/admin/reports/refused-refresh/status/"' in html
    reread = drawn(monkeypatch, READ, reread=True)
    assert 'data-live-url="/admin/reports/refused-refresh/status/?reread=1"' in reread
    # The announcer is outside the region that the status replaces.
    assert html.rindex("data-live-announcer=") > html.rindex("</p></div></div></div>")


def answer(monkeypatch, *, actor=STAFF, since=READ, query="", admit=None):
    """The status as ``actor`` reads it, and how it admitted them."""
    seen = []

    def admitted(*args, **kwargs):
        """Record the admission's options; admit ``actor``."""
        seen.append(kwargs)
        return actor

    def refused():
        """The data's time, or the failure given in its place."""
        if isinstance(since, Exception):
            raise since
        return since

    monkeypatch.setattr(refused_refresh, "runtime", lambda: SimpleNamespace(store=None))
    monkeypatch.setattr(refused_refresh, "authenticated_admin", admitted)
    monkeypatch.setattr(
        refused_refresh, "admit_report_read", admit or (lambda campaign: None)
    )
    monkeypatch.setattr(refused_refresh, "refused_data_time", refused)
    request = RequestFactory().get("/admin/reports/refused-refresh/status/" + query)
    return refused_refresh.status(request, uuid4()), seen


def test_the_status_keeps_the_notice_then_settles_empty(monkeypatch):
    """Passive, and once data is in: no notice, nothing pending, an
    announcement, and a re-read only for the page that asks for one."""
    response, seen = answer(monkeypatch)
    assert response.status_code == 200 and response["Cache-Control"] == "no-store"
    assert seen == [{"store": None, "activity": False}]
    assert "data-live-pending" in response.content.decode()
    settled = answer(monkeypatch, since=None)[0].content.decode()
    assert "data-live-pending" not in settled and "notice-info" not in settled
    assert '<div id="refused-refresh" data-grow-only></div>' in settled
    assert "The site has taken in ParishSoft's new data." in settled
    assert "data-reread" not in settled
    settled = answer(monkeypatch, since=None, query="?reread=1")[0].content.decode()
    assert '<a hidden data-live-follow data-reread href="#table">' in settled


def test_the_status_refuses_as_the_reports_do(monkeypatch):
    """A Ministry leader and a site with no campaign: denied. A query of no
    page: 400. A database that doesn't answer: 503, tried again."""
    assert answer(monkeypatch, actor=LEADER)[0].status_code == 403

    def no_campaign(campaign):
        """No current campaign to read."""
        raise PermissionError("no campaign")

    assert answer(monkeypatch, admit=no_campaign)[0].status_code == 403
    for query in ("?reread=2", "?other=1"):
        assert answer(monkeypatch, query=query)[0].status_code == 400
    assert answer(monkeypatch, since=DatabaseError("down"))[0].status_code == 503


@pytest.mark.parametrize(
    "page",
    [
        "census-changes.html",
        "memberships-to-renew.html",
        "ministry-requests.html",
        "pledges-to-enter.html",
    ],
)
def test_each_list_that_waits_for_a_refresh_draws_and_watches_it(page):
    """Once, with the script that takes it away again."""
    text = (TEMPLATES / page).read_text()
    assert (
        text.count('{% include "stewardship/components/refused-refresh.html" %}') == 1
    )
    assert text.count("{% static 'stewardship/live-status-v1.js' %}") == 1
