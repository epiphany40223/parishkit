"""An Open form Family session ends when its opener loses Open form (#3036).

Each request of a Family session Open form started rechecks, with the
assisted sign-in's own SQL, that the user who opened it may still use Open
form (reports spec, "Open form"). A designated Staff user opens the corpus
Family's form; the fixture's own Family session (the Family's code) runs
beside it. Demoting the Staff user, taking the Family pledges designation
away, removing the user or disabling their identity, and demoting an
Administrator opener to undesignated Staff, each end the assisted session at
its next request with the ordinary session-ended answer, and leave the
Family's own session alone. A form loaded before the loss cannot be
submitted after it. Requests run as the restricted web login.
"""

import inspect
import re
from uuid import uuid4

import pytest
from django.db import connection
from django.db.models import F

from parishkit.stewardship.accounts import assisted_entry
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.policy_models import PortalUser
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.credential_models import (
    FamilyCampaign,
    FamilySession,
)
from parishkit.stewardship.responses.models import Submission

from ..policy_factory import address
from .auth_builders import signed_in, unguarded
from .campaign_builders import change
from .test_open_form_postgresql import as_web, open_form, redeem
from .test_response_http_postgresql import answers_for, post
from .user_builders import add_rules, convert, designate, user_id

pytestmark = pytest.mark.django_db(transaction=True)

STAFF = "staff@example.org"
# A second Administrator, so the users list may demote this one: the last
# Administrator cannot be demoted.
ADMIN = "second-admin@example.org"


def staff_opened(harness, google, email=STAFF):
    """A designated Staff user (or ``ADMIN``) opens the Family's form.

    Returns the users store, the opener's browser and the new Open form
    Family session, whose ``assisted_by_id`` is the opener.
    """
    store = harness.service.store
    if email == ADMIN:
        add_rules(store, address(ADMIN, ("administrator",)))
        convert(store)
    else:
        add_rules(store, address(STAFF, ("staff",)))
        convert(store)
        designate(store, STAFF, True)
    google[0].update(email=email, sub=f"{email}-subject")
    browser, login = signed_in()
    assert login.status_code == 302
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    before = set(FamilySession.objects.values_list("pk", flat=True))
    _, secret = open_form(browser, family.pk)
    assert secret
    assert redeem(browser, secret).status_code == 302
    session = FamilySession.objects.exclude(pk__in=before).get()
    assert session.assisted_by_id is not None
    return store, browser, session


def update_staff(store, values, email=STAFF):
    """Change the opener's record through the real configuration owner."""
    patch = [
        {
            "operation": "update",
            "section": "login_rules",
            "id": user_id(store, email),
            "values": values,
        }
    ]
    assert change(store, store.active(), uuid4(), patch).state == "applied"


def demote(store):
    """Demote the Staff user to Ministry leader; the designation goes with it."""
    update_staff(store, {"role": "ministry_leader", "pledges": None})


def undesignate(store):
    """Take the Family pledges designation away; the user stays Staff."""
    designate(store, STAFF, False)


def remove(store):
    """Remove the Staff user from the users list."""
    patch = [
        {"operation": "remove", "section": "login_rules", "id": user_id(store, STAFF)}
    ]
    assert change(store, store.active(), uuid4(), patch).state == "applied"


def disable(store):
    """Disable the Staff user's portal identity: no users-list change at all.

    This is the ``NOT u.disabled`` arm of ``stewardship_export_authorized_v1``.
    """
    with unguarded():
        updated = PortalUser.objects.filter(email=STAFF).update(
            disabled=True, version=F("version") + 1
        )
    assert updated == 1


def ended(session):
    """Whether ``session`` is revoked with its one ``family_session_ended``."""
    session.refresh_from_db()
    events = AuditEvent.objects.filter(
        event_type="family_session_ended", subject_id=session.pk
    )
    assert events.count() <= 1
    return session.revoked_at is not None and events.count() == 1


def admitted(client):
    """Whether ``client``'s Family session still loads the form, as web.

    The form request is what the open tab makes: a session refused there
    answers ``session_ended``, which the tab shows as the standard "Your
    session has ended" notice. The form page itself is then asked for, which
    ends a refused session for good (the form request's own transaction,
    being refused, keeps nothing).
    """
    form = as_web(post, client, "/family/form", {})
    page = as_web(client.get, "/family/")
    if form.status_code == 200:
        assert page.status_code == 200
        return True
    assert form.status_code == 403 and form.json() == {"error": "session_ended"}
    assert page.status_code == 302 and page["Location"] == "/"
    return False


def own_session():
    """The fixture's own live Family session: the Family's code, no opener."""
    return FamilySession.objects.get(
        assisted_by_id__isnull=True, revoked_at__isnull=True
    )


@pytest.mark.parametrize("lose", [demote, undesignate, remove, disable])
def test_losing_open_form_ends_the_assisted_session(
    live_response_service, google, lose
):
    """A demotion, a lost designation, a removal or a disabled identity ends
    the opener's assisted session at its next request, recorded as any ended
    session is; the Family's own session keeps working."""
    harness = live_response_service
    store, browser, session = staff_opened(harness, google)
    own = own_session()
    assert admitted(browser) and admitted(harness.client)
    lose(store)
    assert not admitted(browser)
    session.refresh_from_db()
    assert session.revoked_at is not None
    ended = AuditEvent.objects.get(
        event_type="family_session_ended", subject_id=session.pk
    )
    assert ended.actor_id == session.family_id
    # Ended for good: the next request is refused too.
    assert not admitted(browser)
    # The Family's own session, and its code, are untouched.
    assert admitted(harness.client)
    own.refresh_from_db()
    assert own.revoked_at is None
    assert not AuditEvent.objects.filter(
        event_type="family_session_ended", subject_id=own.pk
    )


def test_an_administrator_demoted_to_undesignated_staff_loses_the_session(
    live_response_service, google
):
    """An Administrator needs no designation; demoted to Staff without one,
    their Open form session ends (the Administrator arm of
    ``stewardship_pledges_authorized_v1``)."""
    harness = live_response_service
    store, browser, session = staff_opened(harness, google, ADMIN)
    assert admitted(browser)
    update_staff(store, {"role": "staff", "pledges": None}, ADMIN)
    assert not admitted(browser)
    assert ended(session)
    assert admitted(harness.client)


def presence(client):
    """One presence beat, as the open tab sends it every 30 seconds."""
    return client.post(
        "/family/presence",
        {"section": "welcome"},
        HTTP_X_CSRFTOKEN=client.cookies["pk_family_csrf"].value,
    )


def keepalive(client):
    """The tab's empty activity claim."""
    return client.post(
        "/family/keepalive",
        b"",
        content_type="application/json",
        HTTP_ACCEPT="application/json",
        HTTP_X_CSRFTOKEN=client.cookies["pk_family_csrf"].value,
    )


def page(client):
    """A load of the Family form page."""
    return client.get("/family/")


@pytest.mark.parametrize("recorder", [presence, keepalive, page])
def test_submit_after_the_loss_writes_nothing(live_response_service, google, recorder):
    """A form loaded before the loss cannot be submitted after it.

    Submit answers ``session_ended`` and writes no response, so nothing is
    entered with the opener as ``entered_by_id``. The refused Submit's
    transaction keeps nothing, so the end is recorded by the tab's next
    presence beat, keepalive or page load (reports spec, "Open form"),
    once.
    """
    harness = live_response_service
    store, browser, session = staff_opened(harness, google)
    loaded = as_web(post, browser, "/family/form", {})
    assert loaded.status_code == 200
    form = loaded.json()["form"]
    undesignate(store)
    before = Submission.objects.count()
    result = as_web(
        post,
        browser,
        "/family/submit",
        {"baseline": form["baseline"], "answers": answers_for(form)},
    )
    assert result.status_code == 403 and result.json() == {"error": "session_ended"}
    assert Submission.objects.count() == before
    assert not Submission.objects.filter(entered_by_id=session.assisted_by_id)
    assert not ended(session)
    answer = as_web(recorder, browser)
    assert answer.status_code == (302 if recorder is page else 403)
    assert ended(session)
    # Only the first refusal records it.
    as_web(recorder, browser)
    assert ended(session)


def test_the_check_is_the_assisted_sign_ins_own(live_response_service):
    """``opener_may_open`` calls the same SQL predicates the sign-in does.

    The two are copies, so this pins them together: a migration that changes
    who ``stewardship_family_assisted_login_v1`` admits (a new role, say)
    must change ``assisted_entry.opener_may_open`` to match, or an Open form
    session would end at once (stricter) or outlive its opener (looser).
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT prosrc FROM pg_proc WHERE proname = %s",
            ["stewardship_family_assisted_login_v1"],
        )
        (sign_in,) = [row[0] for row in cursor.fetchall()]
    called = set(
        re.findall(r"public\.(stewardship_\w+)\(admin_row\.principal_id\)", sign_in)
    )
    rechecked = set(
        re.findall(
            r"public\.(stewardship_\w+)\(%s\)",
            inspect.getsource(assisted_entry.opener_may_open),
        )
    )
    assert (
        called
        == rechecked
        == {
            "stewardship_export_authorized_v1",
            "stewardship_pledges_authorized_v1",
        }
    )


def test_an_opener_who_keeps_open_form_keeps_the_session(live_response_service, google):
    """A users change that keeps the opener's access (here their name), and
    the opener signing out of the Admin portal, leave the assisted session
    and the Family's own session live."""
    harness = live_response_service
    store, browser, session = staff_opened(harness, google)
    own = own_session()
    update_staff(store, {"name": "Staff, Renamed"})
    assert admitted(browser) and admitted(harness.client)
    # The Admin session's end is not a loss of access (reports spec, "Open
    # form"): only the opener's access is rechecked.
    with unguarded():
        for row in PortalSession.objects.filter(
            principal_id=session.assisted_by_id, revoked_at__isnull=True
        ):
            PortalSession.objects.filter(pk=row.pk).update(
                revoked_at=row.last_activity_at, version=row.version + 1
            )
    assert admitted(browser) and admitted(harness.client)
    session.refresh_from_db()
    own.refresh_from_db()
    assert session.revoked_at is None and own.revoked_at is None
    assert not AuditEvent.objects.filter(
        event_type="family_session_ended", subject_id__in=[session.pk, own.pk]
    )
