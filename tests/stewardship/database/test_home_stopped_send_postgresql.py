"""Home says that a send was stopped with Families left (#4051).

Each test stops a real Family send as Stop this send does and reads Home and
Mail queue on the web login, at the same moment: Home's line in Needs
attention and Mail queue's offer line name the same send and the same number
of Families, or neither shows one to act on. The words of each state are in
``test_home_page``; the offer's own states are in
``test_family_send_rest_postgresql``. See the admin-portal spec, "Home page".
"""

import re
from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from parishkit.stewardship.campaigns.boundaries import apply_due_boundaries
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import (
    family_mail_delivery_tasks,
    send_reads,
    send_rest_offer,
)

from .auth_builders import auth_service, google, signed_in  # noqa: F401
from .campaign_builders import admit_test_work, campaign_clock, claimed_task
from .task_logins import task_login
from .test_family_mail_bulk_postgresql import (
    EXTRA,
    Provider,
    _one_batch,
    families,  # noqa: F401
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_prepare_ahead_postgresql import add_reminder
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_send_rest_postgresql import (
    PAGE,
    install,
    invitation,
    offer_state,
    post,
    requested,
    schedule,
    send_everything,
    stamp_deliveries,
    stopped_after_first,
    token_of,
)
from .test_family_send_stop_postgresql import production, stop_as_admin
from .test_ministry_exports_postgresql import leader
from .test_outbox_boundaries_postgresql import control
from .test_report_workspace_postgresql import read

pytestmark = pytest.mark.django_db(transaction=True)

LINK = f'<a href="{PAGE}#send-stop">See Mail queue</a>'
MAYBE = "Some Families may not have got it."


def line(page):
    """Home's line about a stopped send, as read, or None without one."""
    found = re.search(r"<li [^>]*data-home-stopped-send>(.*?)</li>", page, re.S)
    if found is None:
        return None
    assert LINK in found[1]
    return " ".join(re.sub(r"<[^>]+>", " ", found[1]).split())


def pages(admin):
    """Home and Mail queue, read by ``admin`` on the web's own login."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        home, body = read(admin, "/admin/")
        queue, offered = read(admin, PAGE)
    assert home.status_code == queue.status_code == 200
    return body.decode(), offered.decode()


def said(words):
    """The invitation's whole line: its state word before, its link after."""
    return f"Warning The invitation was stopped. {words} See Mail queue"


def test_in_testing_home_says_nothing(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """A rehearsal's stop keeps no email from a Family: Mail queue offers Send
    to the rest, and Home is silent."""
    harness, path = families
    admin, _ = signed_in()
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    with campaign_clock(later):
        home, queue = pages(admin)
    assert line(home) is None and offer_state(queue) == "ready"


def test_home_says_so_until_send_to_the_rest_is_chosen(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """No line before the stop; from the stop on, Mail queue's own number,
    also while mail is paused; none from the moment Send to the rest is
    chosen, nor once its new send stands."""
    harness, path = families
    harness = production(harness)
    admin, _ = signed_in()
    assert line(pages(admin)[0]) is None
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    expected = said(f"{EXTRA} Families have not got it.")
    with campaign_clock(later):
        home, queue = pages(admin)
        assert line(home) == expected
        assert offer_state(queue) == "ready"
        assert f"{EXTRA} Families not reached." in queue
        # The notice's reason: Mail queue's checks carry its other words.
        paused = "Reason: Synthetic control"
        assert paused not in home and paused not in queue
        # The lines at the top of every page say the pause and nothing of the
        # stop, so the two never contradict each other.
        control(harness.campaign, "pause")
        home, queue = pages(admin)
        assert paused in home and paused in queue
        assert line(home) == expected and "data-home-stopped-send" not in queue
        token = token_of(post(admin, action="rest_preview"))
        assert line(pages(admin)[0]) == expected
        done = post(admin, action="rest_confirm", token=token)
        assert done.status_code == 200
        home, queue = pages(admin)
        assert line(home) is None and offer_state(queue) == "pending"
        assert install(harness, requested().get().pk).state == "applied"
        home, queue = pages(admin)
        assert line(home) is None and offer_state(queue) is None


@pytest.mark.parametrize("left", [1, 0])
def test_one_family_and_nobody_left(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
    left,
):
    """The number is the offer's: one Family reads in the singular, and with
    nobody left Mail queue says so and Home has nothing to say."""
    harness, path = families
    harness = production(harness)
    admin, _ = signed_in()
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    monkeypatch.setattr(send_rest_offer, "owed_afresh", lambda *args: left)
    with campaign_clock(later):
        home, queue = pages(admin)
    if left:
        assert line(home) == said("1 Family has not got it.")
        assert "1 Family not reached." in queue
    else:
        assert line(home) is None and offer_state(queue) == "nobody"


def test_emails_still_going_out_give_no_number(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Right after the stop its held emails are not settled: Mail queue waits
    for them and gives no number of Families, so Home gives none either."""
    harness, path = families
    harness = production(harness)
    admin, _ = signed_in()
    _one_batch(monkeypatch)

    def stop_after_first(count):
        """Stop the send as soon as its first message is sent."""
        if count == 1:
            stop_as_admin(harness.campaign)

    provider = Provider(on_call=stop_after_first)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(invitation().current_revision.due_at):
        send_everything(harness, path)
        home, queue = pages(admin)
    assert offer_state(queue) == "sending"
    assert line(home) == said(MAYBE)


def test_an_email_not_sure_it_arrived_gives_no_number(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Its Family may have got it, so neither page counts who has not."""
    harness, path = families
    harness = production(harness)
    admin, _ = signed_in()
    _, _, later = stopped_after_first(
        harness, path, monkeypatch, provider=Provider(Status.UNKNOWN)
    )
    with campaign_clock(later):
        home, queue = pages(admin)
    assert offer_state(queue) == "unknown"
    assert line(home) == said(MAYBE)


def test_a_stopped_reminder_is_named_as_one(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Every Family has the invitation; the reminder was stopped after one."""
    harness, path = families
    add_reminder(harness)
    harness = production(harness)
    admin, _ = signed_in()
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    start = invitation().current_revision.due_at
    with campaign_clock(start):
        send_everything(harness, path)
    stamp_deliveries(start)
    _, _, later = stopped_after_first(
        harness, path, monkeypatch, provider=provider, definition=schedule("reminder")
    )
    with campaign_clock(later):
        home, queue = pages(admin)
    assert "Reminder email stopped" in queue
    assert f"{EXTRA} Families not reached." in queue
    # Information, so no state word leads it.
    assert line(home) == (
        f"A reminder was stopped. {EXTRA} Families have not got it. See Mail queue"
    )


def test_a_campaign_past_its_end_has_no_line(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Nobody is emailed after the end: from that moment there is no line,
    before the campaign is closed and after."""
    harness, path = families
    harness = production(harness)
    admin, _ = signed_in()
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    ends_at = harness.campaign.active_configuration.ends_at
    with campaign_clock(ends_at - timedelta(minutes=1)):
        assert line(pages(admin)[0]) is not None
    with campaign_clock(ends_at):
        home, queue = pages(admin)
        assert line(home) is None and offer_state(queue) == "nobody"
        close(harness.campaign)
        home, queue = pages(admin)
        assert harness.campaign.state == "closed"
        assert line(home) is None and offer_state(queue) is None


def close(campaign):
    """Close ``campaign`` at its end, as the boundary task does."""
    actor = uuid4()
    run = claimed_task("campaign_boundary", campaign.pk, actor)
    apply_due_boundaries(
        campaign_id=campaign.pk,
        task_id=run.run_id,
        fence=run.fence,
        actor_id=actor,
        correlation_id=uuid4(),
        admit=admit_test_work,
    )
    campaign.refresh_from_db()


@pytest.mark.parametrize("role", ["staff", "ministry_leader"])
def test_staff_and_ministry_leaders_are_told_nothing(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
    role,
):
    """They can neither open Mail queue nor send to the rest, and their start
    page is My review work: it says nothing of the stop, and reads nothing."""
    harness, path = families
    harness = production(harness)
    signed_in()
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    browser, *_ = leader(harness, google, roles=(role,))

    def refused(*args):
        """The reading nobody but an Administrator causes."""
        raise AssertionError("Read for someone who may not open Mail queue.")

    monkeypatch.setattr(send_reads, "read_stopped", refused)
    with (
        campaign_clock(later),
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
    ):
        response, body = read(browser, "/admin/")
        queue, _ = read(browser, PAGE)
    assert response.status_code == 200 and queue.status_code == 403
    assert b"<h1>My review work</h1>" in body
    assert b"was stopped" not in body and PAGE.encode() not in body


def test_only_a_campaign_with_a_stop_costs_home_a_query(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Whether a send was ever stopped rides on the statement that reads the
    campaign, so Home without a stop never asks Mail queue's rule. With a stop
    it runs that rule's own few statements; once sent to the rest, two: the
    campaign clock and the offer's one, which finds nothing."""
    from parishkit.stewardship.accounts import family_maintenance

    # Cached for seconds per process: its expiry would add an unrelated read.
    monkeypatch.setattr(family_maintenance, "CACHE_SECONDS", 3600)
    harness, path = families
    harness = production(harness)
    admin, _ = signed_in()
    real, asked = send_reads.read_stopped, []

    def costs():
        """Statements of Home and, among them, of the stopped send's reading."""

        def counted(configuration):
            """The real reading, noting how many statements it ran."""
            before = len(queries)
            found = real(configuration)
            asked.append(len(queries) - before)
            return found

        asked.clear()
        monkeypatch.setattr(send_reads, "read_stopped", counted)
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            CaptureQueriesContext(connection) as queries,
        ):
            assert read(admin, "/admin/")[0].status_code == 200
        named = [
            query["sql"]
            for query in queries
            if "stewardship_family_send_stop" in query["sql"]
        ]
        return list(asked), named

    costs()  # Fill per-process caches first.
    found, named = costs()
    assert found == []
    # The one statement that names the stops is the campaign's own.
    assert len(named) == 1 and 'FROM "stewardship_campaign"' in named[0]
    _, _, later = stopped_after_first(harness, path, monkeypatch)
    with campaign_clock(later):
        found, _ = costs()
        assert len(found) == 1 and 2 < found[0] <= 7, found
        token = token_of(post(admin, action="rest_preview"))
        assert post(admin, action="rest_confirm", token=token).status_code == 200
        assert install(harness, requested().get().pk).state == "applied"
        assert costs()[0] == [2]
