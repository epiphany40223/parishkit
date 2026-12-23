"""The "work running" marker ``pk-admin get --watch`` follows (#2830).

A page document's ``live`` is Stewardship's ``data-live-running``, drawn
only while server-side work the page follows runs, never while a page waits
for the Administrator (the go-live steps' ``data-live-pending`` stays set
then, for another tab) or merely re-reads itself on a timer. The go-live
steps decide it from their state; the extractor reads nothing else.
"""

from types import SimpleNamespace

import pytest

from parishkit.automation.extract import extract
from parishkit.stewardship.accounts import confirmation_views, go_live_prepare_views
from parishkit.stewardship.admin_automation import MARKUP


def live(html):
    """The ``live`` member Stewardship's markup gives ``html``."""
    return extract(html, markup=MARKUP, resolve_link=lambda href: {"href": href})[
        "live"
    ]


def test_only_the_running_marker_makes_a_page_live():
    """A pending region, a timed re-read and an in-place region's address
    are not running work; the running marker is."""
    for html in (
        '<main><div data-live-status="x" data-live-pending '
        'data-live-url="/s/"></div></main>',
        '<main><a hidden data-reread-every="30000" href="/p/">x</a></main>',
        '<main><div data-table-region data-refresh-url="/p/"></div></main>',
    ):
        assert live(html) is False, html
    assert live("<main><div data-live-pending data-live-running></div></main>")


@pytest.mark.parametrize(
    ("state", "running"),
    [
        ("preparing", True),
        ("retrying", True),
        ("failed", False),
        ("scheduled", False),
        ("prepared", False),
        ("started", False),
        ("closed", False),
    ],
)
def test_production_activation_runs_only_while_it_prepares(monkeypatch, state, running):
    """A failure waits for the Administrator and a schedule for its time."""
    monkeypatch.setattr(confirmation_views, "_state", lambda shown: state)
    monkeypatch.setattr(confirmation_views.go_live_check, "bar", lambda *a, **k: None)
    monkeypatch.setattr(confirmation_views, "_boxes", lambda state: None)
    shown = {
        "campaign": SimpleNamespace(delivery_paused=False),
        "demand": None,
        "withdrawal_available": True,
    }
    assert confirmation_views._context(shown)["live_running"] is running


@pytest.mark.parametrize(
    ("state", "started", "running"),
    [
        ("running", True, True),
        ("failed", True, False),
        ("again", True, False),
        ("ready", True, False),
        ("closed", True, False),
        ("again", False, False),
    ],
)
def test_prepare_runs_only_while_its_work_moves(monkeypatch, state, started, running):
    """Prepare is pending once started, but runs only while not waiting."""
    monkeypatch.setattr(go_live_prepare_views.go_live_check, "bar", lambda *a, **k: 0)
    monkeypatch.setattr(
        go_live_prepare_views.go_live_check, "bar_state", lambda shown: None
    )
    shown = SimpleNamespace(state=state, started=started, request=None)
    context = go_live_prepare_views._context(shown)
    assert context["live_pending"] is started
    assert context["live_running"] is running


def queue(**columns):
    """A Mail queue whose headline columns are ``columns`` (others 0)."""
    names = ("queued", "sending", "retry_wait", "paused")
    return SimpleNamespace(
        column=lambda name: columns.get(name, 0) if name in names else 0
    )


@pytest.mark.parametrize(
    ("columns", "send", "upcoming", "running"),
    [
        ({}, None, False, False),
        ({"paused": 4}, None, False, False),
        ({"queued": 1}, None, False, True),
        ({"sending": 1}, None, False, True),
        ({"retry_wait": 2}, None, False, True),
        ({}, SimpleNamespace(active=True, paused=False), False, True),
        ({}, SimpleNamespace(active=True, paused=True), False, False),
        ({}, SimpleNamespace(active=False, paused=False), False, False),
        ({}, None, True, True),
    ],
)
def test_the_mail_queue_runs_only_while_sending_is_under_way(
    columns, send, upcoming, running
):
    """Paused email waits for the Administrator; queued, sending or retrying
    email, an unpaused send or one about to start is still running."""
    from parishkit.stewardship.jobs.mail_queue_views import _running

    assert _running(queue(**columns), send, upcoming) is running


@pytest.mark.parametrize(
    ("columns", "preparation", "running"),
    [
        ({}, "preparing", True),
        ({}, "failed", False),
        # Mail that waits for no preparation, such as a receipt, still goes.
        ({"queued": 1}, "failed", True),
    ],
)
def test_a_failed_mail_preparation_waits_for_the_administrator(
    columns, preparation, running
):
    """A send held by a failed go-live preparation isn't under way (#3724)."""
    from parishkit.stewardship.jobs.mail_queue_views import _running

    send = SimpleNamespace(active=True, paused=False)
    assert _running(queue(**columns), send, False, preparation) is running


@pytest.mark.parametrize(
    ("state", "running"),
    [
        ("queued", True),
        ("running", True),
        ("retry_wait", True),
        ("abandoned", False),
        ("succeeded", False),
        ("failed", False),
    ],
)
def test_a_background_task_page_runs_only_while_its_task_does(state, running):
    """The task's status region is still re-read for an abandoned task, but
    only a task queued, running or waiting to retry is running work."""
    from django.template.loader import render_to_string

    html = render_to_string(
        "stewardship/background-task-status.html",
        {"task": SimpleNamespace(state=state), "stages": None},
    )
    assert ("data-live-running" in html) is running
