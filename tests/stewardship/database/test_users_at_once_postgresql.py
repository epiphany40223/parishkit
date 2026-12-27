"""Two Administrators change users at the same time (#4002).

New user, Edit user and Delete go on when somebody else's change of the users
was applied after the page was opened or the review was signed, unless it
touched the same user or address. Then the older page is refused, in words that
say what happened, and nobody ends with more access than somebody decided on.
Real sessions of two Administrators, the restricted web role and the installer.
The leader import's cases are in test_leader_import_postgresql.py and the
command line's in test_admin_generic_users_postgresql.py.
"""

import re
from uuid import UUID, uuid4

import pytest

from parishkit.stewardship.accounts import admin_editing
from parishkit.stewardship.accounts.configuration_installation import install_request
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest

from ..policy_factory import address
from .auth_builders import signed_in
from .campaign_builders import change
from .preview_builders import previews_aged
from .user_builders import (
    USERS,
    add_rules,
    convert,
    installed,
    post,
    token,
    user_id,
    users,
    web,
)

pytestmark = pytest.mark.django_db(transaction=True)

NEW = "/admin/users/new/"
DELETE = "/admin/users/deletion/"
ADMIN, SECOND = "admin@example.org", "second@example.org"
STAFF = "staff@example.org"
CHANGED = "This user was changed in another tab or session after you opened this page."
TAKEN = "This address was added as a user after you opened this page."
DELETED = "This address was a user, and was deleted after you opened this page."
GONE = "That user no longer exists."


@pytest.fixture
def two(auth_service, google):
    """A users deployment with two Administrators, both signed in, and a Staff user."""
    store = auth_service.store
    add_rules(store, address(SECOND), address(STAFF, ("staff",)))
    convert(store)
    first, login = signed_in()
    assert login.status_code == 302
    google[0].update(email=SECOND, sub="second-subject")
    second, login = signed_in()
    assert login.status_code == 302
    return store, first, second


def patched(store, **operation):
    """Somebody else's change of one user, applied."""
    patch = [{"section": "login_rules", **operation}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"


def add(store, email, role="ministry_leader"):
    """Somebody else adds a user."""
    values = {"kind": "user", "email": email, "name": "Theirs", "role": role}
    patched(store, operation="add", id=str(uuid4()), values=values)


def update(store, email, **values):
    """Somebody else changes a user."""
    patched(store, operation="update", id=user_id(store, email), values=values)


def remove(store, email):
    """Somebody else deletes a user."""
    patched(store, operation="remove", id=user_id(store, email))


def reviewed(browser, path, opened, **values):
    """Review of New or Edit user, from a page opened at the version ``opened``."""
    data = {"action": "preview", "base_digest": opened, "name": "Mine"} | values
    with web():
        return post(browser, path, data)


def confirm(browser, review):
    """The review dialog's Apply."""
    with web():
        return post(browser, USERS, {"action": "confirm", "preview": token(review)})


def delete(browser, opened, identifier):
    """The table's Delete, from a page read at the version ``opened``."""
    with web():
        return post(browser, DELETE, {"base_digest": opened, "user_id": identifier})


def edit(store, email):
    """Edit user's address."""
    return f"{USERS}{user_id(store, email)}/edit/"


def recorded():
    """How many changes have been recorded."""
    return ConfigurationChangeRequest.objects.count()


def assert_refused(response, message, status=409):
    """Refused in these words."""
    assert response.status_code == status, response.content
    assert response.json()["refusal"]["message"] == message


@pytest.mark.parametrize("order", ["AaBb", "ABab", "ABba"])
def test_two_leaders_added_at_once_are_both_added(two, order):
    """Both pages are open before either change. A capital letter is a Review and
    a small one its Apply; each is recorded on the version current then."""
    store, first, second = two
    opened = store.active().digest
    people = {"A": (first, "ann@example.org"), "B": (second, "bob@example.org")}
    reviews = {}
    for step in order:
        browser, email = people[step.upper()]
        if step.isupper():
            reviews[step] = reviewed(
                browser, NEW, opened, email=email, role="ministry_leader"
            )
            continue
        current = store.active().digest
        request = installed(store, confirm(browser, reviews[step.upper()]))
        assert request.base.digest == current and len(request.patch) == 1
    now = users(store)
    for _, email in people.values():
        assert now[email] == ("Mine", "ministry_leader")
    assert now[STAFF] == ("staff", "staff") and len(now) == 5


def test_two_applies_before_the_installer_the_page_goes_on(two):
    """The installer applies a change only over the version it is recorded on, so
    the second one fails; the second person's page, still open, reviews again."""
    store, first, second = two
    opened = store.active().digest
    mine, theirs = (
        confirm(
            browser, reviewed(browser, NEW, opened, email=email, role="ministry_leader")
        )
        for browser, email in ((first, "ann@example.org"), (second, "bob@example.org"))
    )
    installed(store, mine)
    failed = theirs["Location"].rstrip("/").rsplit("/", 1)[-1]
    request = ConfigurationChangeRequest.objects.get(pk=failed)
    receipt = install_request(store, request_id=request.pk, correlation_id=uuid4())
    assert (receipt.state, receipt.failure_code) == ("failed", "stale_base")
    again = reviewed(
        second, NEW, opened, email="bob@example.org", role="ministry_leader"
    )
    installed(store, confirm(second, again))
    assert {"ann@example.org", "bob@example.org"} <= set(users(store))


def test_the_same_address_is_added_once(two):
    """The second person is told that the user is there, at the field before the
    review and in the dialog after it. The user keeps the role of the first."""
    store, first, second = two
    opened = store.active().digest
    asked = {"email": "ann@example.org", "role": "administrator"}
    early = reviewed(second, NEW, opened, **asked)
    leader = asked | {"role": "ministry_leader"}
    installed(store, confirm(first, reviewed(first, NEW, opened, **leader)))
    count = recorded()
    assert_refused(confirm(second, early), TAKEN)
    late = reviewed(second, NEW, opened, **asked)
    assert late.status_code == 400
    assert "This address is already a user." in late.content.decode()
    assert recorded() == count
    assert users(store)["ann@example.org"] == ("Mine", "ministry_leader")


@pytest.mark.parametrize("since", ["added_and_deleted", "deleted"])
def test_an_older_page_never_brings_a_deleted_user_back(two, since):
    """New user, opened before somebody deleted the address, or added and deleted
    it: refused before the review and at Apply, until the page is reloaded."""
    store, first, _ = two
    if since == "deleted":
        add(store, "ann@example.org", "administrator")
    opened = store.active().digest
    asked = {"email": "ann@example.org", "role": "administrator"}
    if since == "added_and_deleted":
        early = reviewed(first, NEW, opened, **asked)
        add(store, "ann@example.org")
    remove(store, "ann@example.org")
    count = recorded()
    if since == "added_and_deleted":
        assert_refused(confirm(first, early), DELETED)
    assert_refused(reviewed(first, NEW, opened, **asked), DELETED)
    assert recorded() == count and "ann@example.org" not in users(store)
    # A page opened now is a decision made knowing it.
    fresh = reviewed(first, NEW, store.active().digest, **asked)
    installed(store, confirm(first, fresh))
    assert users(store)["ann@example.org"][1] == "administrator"


def test_an_address_refused_at_a_field_keeps_the_pages_version(two):
    """The page drawn again for a refused value is still the older page, so what
    was typed in it never passes as a decision made at the current version."""
    store, first, _ = two
    opened = store.active().digest
    add(store, "ann@example.org")
    remove(store, "ann@example.org")
    asked = {"email": "ann@example.org", "role": "staff"}
    refused = reviewed(first, NEW, opened, **asked | {"name": " "})
    assert refused.status_code == 400
    kept = re.search(
        r'name="base_digest" value="([0-9a-f]+)"', refused.content.decode()
    )
    assert kept.group(1) == opened != store.active().digest
    assert_refused(reviewed(first, NEW, kept.group(1), **asked), DELETED)


def test_edit_goes_on_after_changes_of_other_users(two):
    """A leader before the review and another before Apply both stay, and so does
    another user's new role."""
    store, first, _ = two
    path, opened = edit(store, STAFF), store.active().digest
    add(store, "ann@example.org")
    review = reviewed(first, path, opened, role="administrator")
    assert review.status_code == 200, review.content
    add(store, "bob@example.org")
    update(store, "ann@example.org", role="staff")
    installed(store, confirm(first, review))
    now = users(store)
    assert now[STAFF] == ("Mine", "administrator")
    assert now["ann@example.org"][1] == "staff" and "bob@example.org" in now


@pytest.mark.parametrize("what", ["name", "role", "pledges", "there_and_back"])
@pytest.mark.parametrize("when", ["before_review", "before_apply"])
def test_two_edits_of_one_user_refuse_the_second(two, what, when):
    """Whatever the other person changed, even when it was changed back: the
    older page neither overwrites it nor raises the role again."""
    store, first, _ = two
    path, opened = edit(store, STAFF), store.active().digest
    if when == "before_apply":
        review = reviewed(first, path, opened, role="administrator")
    if what == "name":
        update(store, STAFF, name="Theirs")
    elif what == "pledges":
        update(store, STAFF, pledges=True)
    else:
        update(store, STAFF, role="ministry_leader")
    if what == "there_and_back":
        update(store, STAFF, role="staff")
    before, count = users(store), recorded()
    answer = (
        confirm(first, review)
        if when == "before_apply"
        else reviewed(first, path, opened, role="administrator")
    )
    assert_refused(answer, CHANGED)
    assert (
        "Reloading the page discards what you typed."
        in (answer.json()["refusal"]["fix"])
    )
    assert users(store) == before and recorded() == count


@pytest.mark.parametrize("again", [False, True])
def test_edit_never_brings_a_deleted_user_back(two, again):
    """Refused before the review and at Apply, also when the address was added
    again since, which is another user."""
    store, first, _ = two
    path, opened = edit(store, STAFF), store.active().digest
    review = reviewed(first, path, opened, role="administrator")
    remove(store, STAFF)
    if again:
        add(store, STAFF)
    before, count = users(store), recorded()
    assert_refused(confirm(first, review), GONE, 404)
    late = reviewed(first, path, opened, role="administrator")
    assert_refused(late, GONE, 404)
    assert users(store) == before and recorded() == count


def test_delete_goes_on_unless_the_user_itself_changed(two):
    """The dialog names the Name and role, so a change of them refuses. A user
    who is gone already is said to be."""
    store, first, second = two
    staff, opened = user_id(store, STAFF), store.active().digest
    update(store, STAFF, name="Theirs")
    count = recorded()
    refused = delete(first, opened, staff)
    assert_refused(refused, CHANGED)
    assert "Nothing was deleted." in refused.json()["refusal"]["fix"]
    assert recorded() == count and STAFF in users(store)
    opened = store.active().digest
    add(store, "ann@example.org")
    installed(store, delete(first, opened, staff))
    assert STAFF not in users(store) and "ann@example.org" in users(store)
    assert_refused(delete(second, opened, staff), GONE, 404)


@pytest.mark.parametrize("how", ["edit", "delete"])
def test_the_last_administrators_never_remove_each_other(two, how):
    """Each removes the other from a page opened when both were Administrators.
    The second one has lost the right by then, so one Administrator stays."""
    store, first, second = two
    opened = store.active().digest
    if how == "edit":
        mine = reviewed(first, edit(store, SECOND), opened, role="staff")
        theirs = reviewed(second, edit(store, ADMIN), opened, role="staff")
        installed(store, confirm(first, mine))
        count = recorded()
        refused = confirm(second, theirs)
    else:
        admin = user_id(store, ADMIN)
        installed(store, delete(first, opened, user_id(store, SECOND)))
        count = recorded()
        refused = delete(second, opened, admin)
    assert refused.status_code == 403, refused.content
    assert recorded() == count
    assert users(store)[ADMIN][1] == "administrator"


def test_both_removals_recorded_before_the_installer_leave_one(two):
    """The two changes are recorded on one version: the installer applies one."""
    store, first, second = two
    opened = store.active().digest
    mine = confirm(first, reviewed(first, edit(store, SECOND), opened, role="staff"))
    theirs = confirm(second, reviewed(second, edit(store, ADMIN), opened, role="staff"))
    assert theirs.status_code == 302
    installed(store, mine)
    receipt = install_request(
        store,
        request_id=UUID(theirs["Location"].rstrip("/").rsplit("/", 1)[-1]),
        correlation_id=uuid4(),
    )
    assert receipt.state == "failed"
    now = users(store)
    assert (now[ADMIN][1], now[SECOND][1]) == ("administrator", "staff")


@pytest.mark.parametrize("how", ["demoted", "deleted"])
def test_a_person_who_lost_the_right_changes_nothing(two, how):
    """An Administrator demoted or deleted after the review: Apply, a new Review
    and Delete are refused, though nothing they looked at changed."""
    store, _, second = two
    opened = store.active().digest
    asked = {"email": "ann@example.org", "role": "administrator"}
    review = reviewed(second, NEW, opened, **asked)
    assert review.status_code == 200, review.content
    if how == "demoted":
        update(store, SECOND, role="staff")
    else:
        remove(store, SECOND)
    count = recorded()
    for refused in (
        confirm(second, review),
        reviewed(second, NEW, opened, **asked),
        delete(second, opened, user_id(store, STAFF)),
    ):
        assert refused.status_code == 403, refused.content
    assert recorded() == count and "ann@example.org" not in users(store)


def test_a_version_that_was_never_applied_is_a_change(two):
    """An unknown version, none at all, and one only recorded: each page is
    refused as out of date, whatever it asks for."""
    store, first, _ = two
    opened = store.active().digest
    asked = {"email": "ann@example.org", "role": "staff"}
    waiting = confirm(first, reviewed(first, NEW, opened, **asked))
    request = ConfigurationChangeRequest.objects.get(
        pk=waiting["Location"].rstrip("/").rsplit("/", 1)[-1]
    )
    count = recorded()
    for unknown in ("0" * 64, "", request.candidate_digest):
        for refused in (
            reviewed(first, NEW, unknown, email="bob@example.org", role="staff"),
            reviewed(first, edit(store, STAFF), unknown, role="administrator"),
            delete(first, unknown, user_id(store, STAFF)),
        ):
            assert_refused(refused, "This page changed in another tab or session.")
            assert refused.stewardship_reason == "stale_page"
    assert recorded() == count


@pytest.mark.parametrize("what", ["other_user", "same_address", "right_removed"])
def test_a_change_installed_while_apply_waits_for_the_lock(two, monkeypatch, what):
    """Apply reads the version once more when it moved meanwhile, and checks the
    address and the acting person's right against that one too."""
    store, first, _ = two
    asked = {"email": "ann@example.org", "role": "staff"}
    review = reviewed(first, NEW, store.active().digest, **asked)
    email = "bob@example.org" if what == "other_user" else "ann@example.org"
    read, reads, counts = admin_editing._base_over_users, [], []

    def moving(*given):
        """The version as Apply reads it, and then somebody's change is installed."""
        base = read(*given)
        if not reads:
            if what == "right_removed":
                update(store, ADMIN, role="staff")
            else:
                add(store, email)
            counts.append(recorded())
        reads.append(base)
        return base

    monkeypatch.setattr(admin_editing, "_base_over_users", moving)
    # Not under the web role: the installer runs inside this request.
    answer = post(first, USERS, {"action": "confirm", "preview": token(review)})
    if what == "right_removed":
        assert answer.status_code == 403, answer.content
        assert [recorded()] == counts and email not in users(store)
        return
    if what == "same_address":
        assert_refused(answer, TAKEN)
        assert users(store)[email] == ("Theirs", "ministry_leader")
        return
    installed(store, answer)
    assert {"ann@example.org", email} <= set(users(store))


def test_an_expired_review_leads_back_to_the_form(two, monkeypatch):
    """New user's form is still open after 15 minutes: words, and no link to the
    list, which would discard it."""
    store, first, _ = two
    asked = {"email": "ann@example.org", "role": "staff"}
    opened = store.active().digest
    review = reviewed(first, NEW, opened, **asked)
    with previews_aged(monkeypatch, 901):
        refused = confirm(first, review)
    assert_refused(refused, "This preview is out of date.")
    refusal = refused.json()["refusal"]
    assert refusal["link"] is None
    assert "the page still has anything you entered" in refusal["fix"]
    installed(store, confirm(first, reviewed(first, NEW, opened, **asked)))
    assert "ann@example.org" in users(store)


def test_a_repeated_apply_never_adds_a_deleted_user_again(two):
    """The repeat finds the first Apply's change and records nothing."""
    store, first, _ = two
    asked = {"email": "ann@example.org", "role": "staff"}
    review = reviewed(first, NEW, store.active().digest, **asked)
    # So the change is recorded on another version than the review's.
    add(store, "bob@example.org")
    answer = confirm(first, review)
    installed(store, answer)
    remove(store, "ann@example.org")
    count = recorded()
    assert confirm(first, review)["Location"] == answer["Location"]
    assert recorded() == count and "ann@example.org" not in users(store)
