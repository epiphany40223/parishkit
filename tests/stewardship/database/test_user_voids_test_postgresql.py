"""The Users dialogs say that a change voids the test email, only while true (#4500)."""

# ruff: noqa: F811 -- imported fixtures are injected by pytest name.

import logging

import pytest
from django.db import connection

from parishkit.stewardship.accounts import user_views
from parishkit.stewardship.accounts.campaign_mail import mail_test_standing
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration

from .auth_builders import signed_in
from .test_family_mail_test_postgresql import (  # noqa: F401
    deliver,
    family_test,
    prepare_tests,
    request_tickets,
)
from .user_builders import (
    USERS,
    convert,
    installed,
    post,
    review,
    token,
    user_id,
    web,
)

pytestmark = pytest.mark.django_db(transaction=True)

NEW = USERS + "new/"
ANN = "ann@example.org"
SAID = str(user_views.TEST_VOIDED)
DESCRIBED = " user-review-test"
# Each kind of change, in an order in which each can follow the one before.
CHANGES = {
    "add": {"email": ANN, "name": "Smith, Ann", "role": "ministry_leader"},
    "name": {"name": "Jones, Ann", "role": "ministry_leader"},
    "role": {"name": "Jones, Ann", "role": "staff"},
    "pledges": {"name": "Jones, Ann", "role": "staff", "pledges": "on"},
    "delete": None,
}


@pytest.fixture
def portal(family_test):
    """Users in place of sign-in rules, and the Administrator signed in again."""
    harness, _, families, _ = family_test
    store = harness.service.store
    convert(store)
    browser, login = signed_in()
    assert login.status_code == 302
    return harness, store, browser, families


def send_test(portal):
    """Send the invitation to one real Family and deliver it: a test that counts."""
    harness, _, browser, families = portal
    request_tickets(browser, families, [1])
    deliver(harness, prepare_tests(harness)[-1])
    assert standing() == "counts"


def standing():
    """Check's own answer about the test, under the configuration in use now."""
    runtime = SystemConfiguration.objects.get()
    return mail_test_standing(runtime.active_configuration, runtime.current_campaign_id)


def dialog(portal, kind):
    """What the dialog of ``kind`` says before Apply, and how to apply it."""
    _, store, browser, _ = portal
    if kind == "delete":
        with web():
            page = browser.get(USERS)
        assert page.status_code == 200, page.content
        text = page.content.decode()
        values = {
            "base_digest": store.active().digest,
            "user_id": user_id(store, ANN),
        }
        return text, (USERS + "deletion/", values)
    path = NEW if kind == "add" else f"{USERS}{user_id(store, ANN)}/edit/"
    answer = review(store, browser, path, CHANGES[kind])
    text = answer.content.decode()
    # Shown and part of the dialog's description, or neither.
    assert (SAID in text) is (DESCRIBED in text)
    return text, (USERS, {"action": "confirm", "preview": token(answer)})


def test_every_kind_of_change_says_so_and_does_it(portal):
    """Before a test counts nothing is said; while one does, each dialog says it once,
    and applying that change is what ends it."""
    _, store, browser, _ = portal
    for kind in CHANGES:
        assert standing() != "counts"
        assert SAID not in dialog(portal, kind)[0], kind
        send_test(portal)
        text, (path, values) = dialog(portal, kind)
        assert text.count(SAID) == 1, kind
        with web():
            answer = post(browser, path, values)
        installed(store, answer)
        assert standing() == "changed", kind


def test_an_unreadable_answer_leaves_the_sentence_out(portal, monkeypatch):
    """The read fails in the database: the review and the page go on without it, in
    the same transaction, and one WARNING names the failure."""
    send_test(portal)
    logged = []

    def broken(*_):
        """A read that the database refuses."""
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1/0")

    monkeypatch.setattr(user_views, "counting_email", broken)
    monkeypatch.setattr(
        user_views, "emit_failure", lambda error, **values: logged.append(values)
    )
    assert SAID not in dialog(portal, "add")[0]
    with web():
        page = portal[2].get(USERS)
    assert page.status_code == 200 and SAID not in page.content.decode()
    assert [values["level"] for values in logged] == [logging.WARNING] * 2
