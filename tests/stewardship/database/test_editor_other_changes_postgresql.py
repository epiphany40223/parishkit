"""A text editor goes on when only users changed meanwhile (#3998).

A Ministry leader is added on Users while a page's or an email's text is being
edited: before Preview changes, between it and Apply, or between Apply and the
installer. The text is applied and the leader stays. Any other change since the
form was opened is refused, with words that say to copy the text first. A
schedule's own email follows the same rule; a report email reads the users, so
there only the words are the same. Real
sessions, the restricted web role and the installer.
"""

from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from parishkit.stewardship.accounts import admin_editing
from parishkit.stewardship.accounts.configuration_installation import install_request
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.lifecycle import Action
from parishkit.stewardship.campaigns.models import Campaign

from ..content_factory import content
from ..policy_factory import address
from ..test_content_forms import fields
from .auth_builders import signed_in
from .campaign_builders import change, command
from .test_admin_generic_campaign_postgresql import (
    applied,
    generic,
    requests,
    saved_directly,
)
from .test_campaign_setup_review_postgresql import web
from .test_campaign_subpage_direct_save_postgresql import drawn_key
from .test_campaign_views_postgresql import apply, post, requested
from .test_content_views_postgresql import added, setup
from .test_page_order_postgresql import (
    ADD,
    BUILT_IN,
    OWN,
    PATH,
    every_page,
    listed,
)
from .test_parish_views_postgresql import token
from .test_schedule_entry_postgresql import (
    LIST,
    definition,
    email_fields,
    entry,
)
from .test_schedule_entry_postgresql import setup as schedule_setup

pytestmark = pytest.mark.django_db(transaction=True)

PAGE = "/admin/campaign/content/page/welcome/"
CHANGED = (
    "This text or other settings changed in another tab or session after you "
    "opened this page."
)
COPY = (
    "Nothing was saved. Copy your text first, because reloading the page "
    "discards it. Then reload the page and make your change again."
)


def add_leader(store, email):
    """Add a Ministry leader as Users does: one new record of the users alone."""
    record = address(email, ("staff",))
    patch = [{"operation": "add", "section": "login_rules", **record}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"


def update(store, section, identifier, values):
    """Somebody else's change of one saved record, applied."""
    record = {"section": section, "id": str(identifier), "values": values}
    patch = [{"operation": "update", **record}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"


def emails(store):
    """The addresses that the applied configuration lets sign in."""
    rows = store.active().document()["sections"]["login_rules"]
    return {row["values"].get("email") for row in rows}


def texts():
    """The applied texts' HTML."""
    active = SystemConfiguration.objects.get().active_configuration
    return set(active.content_versions.values_list("html", flat=True))


def typed(digest, html="<p>Typed</p>", **more):
    """The editor's Preview changes, from a form opened at ``digest``."""
    return fields(base_digest=digest, action="preview", html=html, **more)


def send(browser, path, data):
    """Post under the web service's own database role."""
    with web():
        return post(browser, path, data)


def confirm(browser, path, review):
    """The review dialog's Apply."""
    return send(browser, path, {"action": "confirm", "preview": token(review)})


def assert_refused(response):
    """Refused as out of date, saying to copy the text; nothing is recorded."""
    assert response.status_code == 409, response.content
    refusal = response.json()["refusal"]
    assert (refusal["message"], refusal["fix"]) == (CHANGED, COPY)
    assert refusal["link"] is None
    assert response.stewardship_reason == "stale_page"


@pytest.mark.parametrize("kind", ["page", "email"])
def test_leaders_added_during_an_edit_never_refuse_the_text(auth_service, google, kind):
    """One leader before Preview changes and one between it and Apply: the text
    is applied on the current configuration, so both leaders stay."""
    store = auth_service.store
    campaign, catalog, schedule = setup(store)
    path, more = PAGE, {}
    if kind == "email":
        row = content(str(campaign.pk), kind="email", slot="initial")
        added(store, campaign, row, schedule=schedule, sent=row)
        path = f"{catalog}email/initial/{row['id']}/"
        link = '<p>Typed <a href="{{ family_url }}">Open</a> {{ family_code }}</p>'
        more = {"subject": "Typed", "html": link, "show_banner": "on"}
    browser, _ = signed_in()
    opened = store.active().digest
    add_leader(store, "first@example.org")
    review = send(browser, path, typed(opened, **more))
    assert review.status_code == 200, review.content
    add_leader(store, "second@example.org")
    answer = confirm(browser, path, review)
    recorded = ConfigurationChangeRequest.objects.get(pk=requested(answer))
    # Built on the version with both leaders, and it holds the text alone.
    assert recorded.base.digest == store.active().digest != opened
    assert "login_rules" not in {row["section"] for row in recorded.patch}
    apply(store, answer)
    assert {"first@example.org", "second@example.org"} <= emails(store)
    assert any("Typed" in html for html in texts())


def test_a_repeated_apply_is_one_change_on_whatever_version_it_is_on(
    auth_service, google
):
    """A second Apply finds the recorded change, whose version is neither the
    preview's nor, once another leader is added, the current one."""
    store = auth_service.store
    setup(store)
    browser, _ = signed_in()
    review = send(browser, PAGE, typed(store.active().digest))
    add_leader(store, "first@example.org")
    answer = confirm(browser, PAGE, review)
    count = ConfigurationChangeRequest.objects.count()
    assert confirm(browser, PAGE, review)["Location"] == answer["Location"]
    assert ConfigurationChangeRequest.objects.count() == count
    add_leader(store, "second@example.org")
    assert confirm(browser, PAGE, review)["Location"] == answer["Location"]


def test_a_leader_installed_after_apply_fails_the_change_not_the_form(
    auth_service, google
):
    """The installer applies a change only over the version it is recorded on. The
    leader stays, and the form, still open at its first version, goes on."""
    store = auth_service.store
    setup(store)
    browser, _ = signed_in()
    opened = store.active().digest
    answer = confirm(browser, PAGE, send(browser, PAGE, typed(opened)))
    add_leader(store, "first@example.org")
    receipt = install_request(
        store, request_id=requested(answer), correlation_id=uuid4()
    )
    assert (receipt.state, receipt.failure_code) == ("failed", "stale_base")
    apply(store, confirm(browser, PAGE, send(browser, PAGE, typed(opened))))
    assert "first@example.org" in emails(store) and "<p>Typed</p>" in texts()


@pytest.mark.parametrize("what", ["text", "other_text", "schedule", "campaign"])
@pytest.mark.parametrize("when", ["before_preview", "before_apply"])
def test_any_other_change_is_refused_and_says_to_copy_the_text(
    auth_service, google, what, when
):
    """Somebody else's text, schedule or campaign change, also with a leader."""
    store = auth_service.store
    campaign, catalog, schedule = setup(store)
    browser, _ = signed_in()
    opened = store.active().digest
    if when == "before_apply":
        review = send(browser, PAGE, typed(opened))
        assert review.status_code == 200, review.content
    if what in {"text", "other_text"}:
        path = PAGE if what == "text" else f"{catalog}page/review/"
        theirs = send(browser, path, typed(opened, "<p>Theirs</p>"))
        apply(store, confirm(browser, path, theirs))
    elif what == "schedule":
        update(store, "schedules", schedule["id"], {"time": "11:45:00"})
    else:
        update(store, "campaigns", campaign.pk, {"name": "Another name"})
    add_leader(store, "first@example.org")
    count = ConfigurationChangeRequest.objects.count()
    if when == "before_apply":
        assert_refused(confirm(browser, PAGE, review))
    assert_refused(send(browser, PAGE, typed(opened)))
    assert ConfigurationChangeRequest.objects.count() == count
    assert "<p>Typed</p>" not in texts()


def test_two_editors_of_one_email_the_second_is_told_to_copy(auth_service, google):
    """A saved email is a new revision, so the second editor's is gone: refused
    in the same words, not as an unknown page."""
    store = auth_service.store
    campaign, catalog, _ = setup(store)
    row = content(str(campaign.pk), kind="email", slot="initial")
    added(store, campaign, row)
    path = f"{catalog}email/initial/{row['id']}/"
    browser, _ = signed_in()
    opened = store.active().digest
    html = '<p>Typed <a href="{{ family_url }}">Open</a> {{ family_code }}</p>'
    data = typed(opened, html, subject="Mine", show_banner="on")
    apply(store, confirm(browser, path, send(browser, path, data)))
    assert_refused(send(browser, path, data | {"subject": "Theirs"}))
    # An email that never was stays an unknown page.
    unknown = f"{catalog}email/initial/{uuid4()}/"
    now = data | {"base_digest": store.active().digest}
    assert send(browser, unknown, now).status_code == 404


def test_the_campaign_going_live_still_ends_a_preview(auth_service, google):
    """The snapshot leaves out installed configurations, and nothing else: a
    leader added with the campaign's activation does not hide it."""
    store = auth_service.store
    campaign, _, _ = setup(store)
    browser, _ = signed_in()
    review = send(browser, PAGE, typed(store.active().digest))
    add_leader(store, "first@example.org")
    command(Campaign.objects.get(pk=campaign.pk), uuid4(), Action.ACTIVATE)
    refused = confirm(browser, PAGE, review)
    assert refused.status_code == 409
    refusal = refused.json()["refusal"]
    assert refusal["message"] == "This preview is out of date."
    # The text is still on the page, so no link loads it again (#4002).
    assert refusal["link"] is None
    assert "the page still has anything you entered" in refusal["fix"]


def test_an_unknown_version_is_a_change_and_an_old_one_is_compared(
    auth_service, google
):
    """An old version counts by what it holds, however many came since."""
    store = auth_service.store
    setup(store)
    opened = store.active().digest
    for number in range(4):
        add_leader(store, f"leader{number}@example.org")
    runtime = SystemConfiguration.objects.select_related("active_configuration").get()
    assert admin_editing.same_but_users(opened, runtime)
    for unknown in ("0" * 64, "", None):
        assert not admin_editing.same_but_users(unknown, runtime)
    first = runtime.active_configuration
    while first.predecessor is not None:
        first = first.predecessor
    # The first version has no campaign, so it differs by more than users.
    assert not admin_editing.same_but_users(first.digest, runtime)
    # A section or a key that nobody thought of counts as a change.
    active = runtime.active_configuration
    document = active.canonical_document
    for later in (
        document | {"sections": document["sections"] | {"later": []}},
        document | {"later": 1},
    ):
        other = SimpleNamespace(digest="1" * 64, canonical_document=later)
        assert not admin_editing.same_but_users(
            active.digest, SimpleNamespace(active_configuration=other)
        )


def test_a_direct_save_in_campaign_setup_follows_the_same_rule(auth_service, google):
    """Save and go back is saved after a leader, and refused after a text."""
    store = auth_service.store
    _, catalog, _ = setup(store)
    browser, _ = signed_in()
    with web():
        body = browser.get(PAGE).content.decode()
    data = typed(store.active().digest) | {
        "action": "save",
        "request_key": str(drawn_key(body)),
    }
    add_leader(store, "first@example.org")
    apply(store, send(browser, PAGE, data))
    assert "first@example.org" in emails(store) and "<p>Typed</p>" in texts()
    assert_refused(send(browser, PAGE, data | {"html": "<p>Later</p>"}))


def test_a_new_page_is_added_after_a_leader(auth_service, google):
    """Add a page follows the same rule, before its review and before Apply."""
    store = auth_service.store
    setup(store)
    browser, _ = signed_in()
    data = {
        "action": "preview",
        "base_digest": store.active().digest,
        "title": "Our own",
        "html": "<p>New words</p>",
    }
    add_leader(store, "first@example.org")
    review = send(browser, ADD, data)
    assert review.status_code == 200, review.content
    add_leader(store, "second@example.org")
    apply(store, confirm(browser, ADD, review))
    assert {"first@example.org", "second@example.org"} <= emails(store)
    assert "<p>New words</p>" in texts()


@pytest.mark.parametrize("times", [1, 2])
def test_a_leader_installed_while_apply_waits_for_the_lock(
    auth_service, google, monkeypatch, times
):
    """The version moves after Apply read it: Apply reads it once more. When it
    moves again, Apply is refused, and records nothing."""
    store = auth_service.store
    setup(store)
    browser, _ = signed_in()
    review = send(browser, PAGE, typed(store.active().digest))
    read, reads = admin_editing._base_over_users, []

    def moving(*given):
        """The version as Apply reads it, and then a leader is installed."""
        base = read(*given)
        if len(reads) < times:
            add_leader(store, f"leader{len(reads)}@example.org")
        reads.append(base)
        return base

    monkeypatch.setattr(admin_editing, "_base_over_users", moving)
    # Not under the web role: the installer runs inside this request.
    answer = post(browser, PAGE, {"action": "confirm", "preview": token(review)})
    assert len(reads) == 2
    if times == 2:
        assert_refused(answer)
        return
    apply(store, answer)
    assert "leader0@example.org" in emails(store) and "<p>Typed</p>" in texts()


def test_the_pages_are_reordered_after_a_leader(auth_service, google):
    """The Family pages list's own changes follow the same rule: a leader before
    the review and one before Apply stay, and a text's change refuses."""
    store = auth_service.store
    _, browser = every_page(store)
    data = {"action": "preview", "base_digest": store.active().digest, "page": OWN}
    add_leader(store, "first@example.org")
    review = send(browser, PATH, data)
    assert review.status_code == 200, review.content
    add_leader(store, "second@example.org")
    apply(store, confirm(browser, PATH, review))
    assert listed(browser)[0] == ["welcome", *OWN, "review", "thank_you"]
    assert {"first@example.org", "second@example.org"} <= emails(store)
    # The order itself is another change, so the list as it was is refused.
    refused = send(browser, PATH, data | {"page": list(BUILT_IN)})
    assert refused.status_code == 409
    assert refused.stewardship_reason == "stale_page"


def own_email(store, emails_, html="<p>Typed {{ family_code }} {{ family_url }}</p>"):
    """Edit scheduled email's post with the schedule's own email typed."""
    return entry(
        store,
        date="2054-10-25",
        time="09:00",
        template_version=emails_["reminder"]["id"],
    ) | email_fields(subject="Typed", html=html)


def test_a_schedules_own_email_goes_on_after_leaders(auth_service, google):
    """Edit this schedule's email: a leader before Review changes and one before
    Apply stay, and the schedule sends the typed text."""
    store = auth_service.store
    _, saved = schedule_setup(store)
    browser, _ = signed_in()
    path = f"{LIST}{definition('reminder').pk}/"
    data = own_email(store, saved)
    add_leader(store, "first@example.org")
    review = send(browser, path, data)
    assert review.status_code == 200, review.content
    add_leader(store, "second@example.org")
    apply(store, confirm(browser, LIST, review))
    assert definition("reminder").current_revision.values["subject"] == "Typed"
    assert {"first@example.org", "second@example.org"} <= emails(store)


def test_a_schedules_own_email_is_saved_directly_after_a_leader(auth_service, google):
    """Campaign setup's Save and go back follows the same rule."""
    store = auth_service.store
    _, saved = schedule_setup(store)
    browser, _ = signed_in()
    path = f"{LIST}{definition('reminder').pk}/"
    with web():
        body = browser.get(path).content.decode()
    data = own_email(store, saved) | {
        "action": "save",
        "request_key": str(drawn_key(body)),
    }
    add_leader(store, "first@example.org")
    apply(store, send(browser, path, data))
    assert definition("reminder").current_revision.values["subject"] == "Typed"
    assert "first@example.org" in emails(store)
    assert_refused(send(browser, path, data | {"subject": "Later"}))


def test_a_schedules_own_email_refused_says_to_copy_it(auth_service, google):
    """Another change refuses Review changes and Apply in the text's words; a
    schedule without typed text keeps the ordinary ones."""
    store = auth_service.store
    campaign, saved = schedule_setup(store)
    browser, _ = signed_in()
    path = f"{LIST}{definition('reminder').pk}/"
    data = own_email(store, saved)
    chosen = saved["reminder"]["id"]
    plain = entry(store, date="2054-10-25", time="10:00", template_version=chosen)
    reviews = [send(browser, path, posted) for posted in (data, plain)]
    assert [review.status_code for review in reviews] == [200, 200]
    update(store, "campaigns", campaign.pk, {"name": "Another name"})
    assert_refused(confirm(browser, LIST, reviews[0]))
    refused = confirm(browser, LIST, reviews[1])
    assert refused.status_code == 409
    message = refused.json()["refusal"]["message"]
    assert message == "This page changed in another tab or session."
    assert_refused(send(browser, path, data))
    again = send(browser, path, plain)
    assert again.status_code == 409
    assert again.json()["refusal"] == refused.json()["refusal"]


def test_pk_admin_posts_a_page_read_before_a_leader_was_added(
    auth_service, google, monkeypatch, tmp_path
):
    """The generic post sends the version that the page was read at, to the same
    view, so it follows the same rule."""
    store = auth_service.store
    setup(store)
    run, secret, _ = generic(auth_service, monkeypatch, tmp_path)
    code, page, _ = run(
        "get", "content_edit", "kind=page", "slot=welcome", secret=secret
    )
    assert code == 0, page
    add_leader(store, "first@example.org")
    known = set(requests())
    saved_directly(run, secret, page, "content-form", "html=<p>Typed</p>")
    [request_id] = set(requests()) - known
    assert isinstance(request_id, UUID)
    applied(auth_service, request_id)
    assert "first@example.org" in emails(store) and "<p>Typed</p>" in texts()
