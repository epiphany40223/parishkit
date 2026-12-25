"""Send to the Testing recipient: real intake through the existing send (#3235).

The directory's and Timeline's action reviews and confirms one Family's
invitation. Every case runs on the restricted web login with real CSRF and
sessions; the worker and mail dispatch are the existing send's.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

import re
from html import unescape
from uuid import uuid4

import pytest
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from parishkit.stewardship.accounts import assisted_entry
from parishkit.stewardship.accounts import campaign_family_test as intake
from parishkit.stewardship.accounts import family_link_email_views as views
from parishkit.stewardship.accounts.campaign_family_test import GO_LIVE_RUNNING
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.rehearsals import invalidate_rehearsal
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.family_mail_models import FamilyMailTest
from parishkit.stewardship.jobs.family_mail_test_tasks import TASK_TYPE
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.reports import directory_views

from ..policy_factory import address
from .admin_cli_helpers.generic import out, runner, with_action
from .auth_builders import signed_in
from .automation_builders import paired
from .campaign_builders import change
from .credential_builders import family_link
from .response_builders import activate_response_service, response_source
from .role_grants import web_login
from .task_logins import task_login
from .test_family_mail_test_postgresql import (  # noqa: F401
    code_of,
    deliver,
    family_test,
    prepare_tests,
    replace_invitation,
    request_tickets,
)
from .test_recipient_suppressions_postgresql import refresh
from .test_report_workspace_postgresql import read
from .test_setup_views_postgresql import post

pytestmark = pytest.mark.django_db(transaction=True)
LABEL = "Send to the Testing recipient"


def action():
    """Where the control and the dialog's Send post."""
    return reverse("admin:family_link_email")


def family_of(harness, duid=1):
    """The campaign's record of one Family."""
    return FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=duid)


def ask(browser, family_id):
    """The dialog's review: (response, its words, its signed preview or None)."""
    with web_login():
        response = post(
            browser, action(), {"action": "preview", "family": str(family_id)}
        )
    text = unescape(response.content.decode())
    token = re.search(r'name="preview" value="([^"]+)"', text)
    return response, text, token and token[1]


def send(browser, token):
    """The dialog's Send."""
    with web_login():
        return post(browser, action(), {"action": "confirm", "preview": token})


def page(browser, path):
    """One Admin page's text, on the web's restricted login."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read(browser, path)
    assert response.status_code == 200, body
    return unescape(body.decode())


def pages(browser, family):
    """The directory's and the Family's Timeline's text."""
    return (
        page(browser, reverse("admin:family_directory")),
        page(browser, reverse("admin:timeline", args=[family.pk])),
    )


def nothing_requested():
    """No ticket and no worker task was made."""
    return not (
        FamilyMailTest.objects.exists()
        or TaskRun.objects.filter(task_type=TASK_TYPE).exists()
    )


def test_one_family_goes_only_to_the_testing_recipient(family_test):
    """Reviewed, sent once for two clicks, with its own lasting code and link."""
    harness, browser, _, _ = family_test
    family = family_of(harness)
    link = family_link(harness.rings, family)
    for text in pages(browser, family):
        assert LABEL in text and f'id="family-link-email-{family.pk}"' in text
        assert text.count('<dialog id="family-link-email-dialog"') == 1
    response, text, token = ask(browser, family.pk)
    assert response.status_code == 200 and token
    assert "test@example.org" in text and "Nothing goes to the Family." in text
    # A review sends nothing, and never shows the Family's own address.
    assert nothing_requested() and "valid@example.org" not in text
    for _ in range(2):
        answer = send(browser, token)
        assert answer.status_code == 200, answer.content
        assert b'data-pk-outcome="saved"' in answer.content
    ticket = FamilyMailTest.objects.get()
    assert ticket.family_id == family.pk
    assert TaskRun.objects.filter(task_type=TASK_TYPE).count() == 1
    (message,) = prepare_tests(harness)
    assert message.render.routed_recipients == ["test@example.org"]
    assert message.render.subject.startswith("[TEST] ")
    assert code_of(harness, message) == harness.code
    mail = deliver(harness, message)
    assert mail.recipients == ("test@example.org",)
    # The Family's code and link are the ones it had.
    assert harness.code in mail.text and "/access/" + link in mail.text
    family.refresh_from_db()
    assert family_link(harness.rings, family) == link


def test_each_page_reads_the_rehearsal_once(family_test, monkeypatch):
    """Open form's reason and this action's share one reading (#3170)."""
    harness, browser, _, _ = family_test
    reads = []
    real = assisted_entry.rehearsal_refusal
    monkeypatch.setattr(
        assisted_entry,
        "rehearsal_refusal",
        lambda campaign_id: reads.append(campaign_id) or real(campaign_id),
    )
    pages(browser, family_of(harness))
    assert reads == [harness.campaign.pk] * 2


def test_the_directory_asks_no_query_for_each_row(family_test, monkeypatch):
    """Twenty rows ask no more than one does."""
    _, browser, _, _ = family_test
    real, counts, shown = directory_views.directory_page, {}, 0

    def repeated(*args, **options):
        """The page's one Family, on ``shown`` rows."""
        report = real(*args, **options)
        [row] = report["rows"]
        return report | {"rows": [dict(row) for _ in range(shown)]}

    monkeypatch.setattr(directory_views, "directory_page", repeated)
    # The first view warms what a process reads once.
    for shown in (20, 1, 20):
        with CaptureQueriesContext(connection) as queries:
            text = page(browser, reverse("admin:family_directory"))
        counts[shown] = len(queries)
        assert text.count('data-review-open="family-link-email-dialog"') == shown
    # Not equal: a query that a page makes only now and then can fall into one
    # of them. One for each row would be nineteen more.
    assert counts[20] - counts[1] < 19, counts


def test_a_replaced_invitation_schedule_keeps_the_action(family_test):
    """Deleted and added again: the pages offer it and the review is ready."""
    harness, browser, _, _ = family_test
    family = family_of(harness)
    replace_invitation(harness)
    for text in pages(browser, family):
        assert f'id="family-link-email-{family.pk}"' in text
    assert ask(browser, family.pk)[2]


def stale(browser, token):
    """Send is refused as out of date, in the dialog's own words, for nothing."""
    refused = send(browser, token)
    assert refused.status_code == 409
    refusal = refused.json()["refusal"]
    assert refusal["message"] == "This review is out of date, so nothing was sent."
    assert "again" in refusal["fix"] and "Reload" not in refusal["fix"]
    assert nothing_requested()


def test_another_testing_recipient_after_the_review_refuses_it(
    family_test, monkeypatch
):
    """The email goes only to the address the dialog named."""
    harness, browser, _, _ = family_test
    _, _, token = ask(browser, family_of(harness).pk)
    original = intake.editable_configuration

    def changed(service):
        """The runtime configuration as if its Testing recipient had changed."""
        runtime = original(service)
        runtime.testing_recipient = "someone-else@example.org"
        return runtime

    monkeypatch.setattr(intake, "editable_configuration", changed)
    stale(browser, token)


def test_a_family_that_lost_its_email_after_the_review_is_refused(family_test):
    """A ParishSoft refresh between the review and Send is seen by Send."""
    harness, browser, _, _ = family_test
    _, _, token = ask(browser, family_of(harness).pk)
    data = response_source()
    data.members[3]["emailAddress"] = ""
    refresh(harness, data)
    stale(browser, token)


def test_go_live_between_the_review_and_send_refuses_it(family_test):
    """Start go-live after the review: Send is refused, and the pages grey it."""
    harness, browser, _, _ = family_test
    family = family_of(harness)
    _, _, token = ask(browser, family.pk)
    invalidate_rehearsal(campaign_id=harness.campaign.pk, admit=lambda _: True)
    stale(browser, token)
    response, text, token = ask(browser, family.pk)
    assert response.status_code == 200 and token is None
    assert str(GO_LIVE_RUNNING) in text and "data-review-unavailable" in text
    text = page(browser, reverse("admin:family_directory"))
    assert str(GO_LIVE_RUNNING) in text
    assert f'id="family-link-email-{family.pk}"' not in text


def test_production_refuses_the_review_and_an_older_send(family_test):
    """A page left open across go-live sends nothing; both pages drop it."""
    harness, browser, _, _ = family_test
    family = family_of(harness)
    _, _, token = ask(browser, family.pk)
    activate_response_service(harness)
    refused = send(browser, token)
    assert refused.status_code == 403
    assert "only while the campaign is a draft" in str(refused.json()["refusal"])
    assert ask(browser, family.pk)[0].status_code == 403
    assert nothing_requested()
    assert not OutboxMessage.objects.filter(purpose="family_test").exists()
    for text in pages(browser, family):
        assert LABEL not in text and "family-link-email" not in text


def test_a_family_that_cannot_be_tried_says_the_existing_reason(family_test):
    """An undeliverable Family's button is greyed; its review has no Send."""
    harness, browser, _, _ = family_test
    family = family_of(harness, 2)
    text = page(browser, reverse("admin:timeline", args=[family.pk]))
    assert "Can't be sent: " in text
    assert f'id="family-link-email-{family.pk}"' not in text
    response, text, token = ask(browser, family.pk)
    assert response.status_code == 200 and token is None
    assert "Can't be sent: " in text
    # An unknown Family is not found.
    assert ask(browser, uuid4())[0].status_code == 404
    assert nothing_requested()


def test_it_shares_the_sends_allowance(family_test):
    """Ten on their way from either page: an eleventh is refused."""
    harness, browser, path, _ = family_test
    family = family_of(harness)
    for _ in range(9):
        request_tickets(browser, path, [1])
    _, _, token = ask(browser, family.pk)
    _, _, late = ask(browser, family.pk)
    assert send(browser, token).status_code == 200
    assert send(browser, late).status_code == 409
    assert FamilyMailTest.objects.count() == 10
    _, text, token = ask(browser, family.pk)
    assert token is None and str(views.ALLOWANCE_USED) in text


def test_a_review_of_several_families_is_not_this_actions(family_test):
    """The chosen-Families page's signed review of two is refused here."""
    from django.core import signing

    from parishkit.stewardship.accounts.campaign_family_test import SALT

    harness, browser, _, _ = family_test
    _, _, token = ask(browser, family_of(harness).pk)
    binding = signing.loads(token, salt=SALT)
    two = signing.dumps(binding | {"families": ["1", "2"]}, salt=SALT)
    assert send(browser, two).status_code == 400
    assert send(browser, token[:-1] + "x").status_code == 400
    assert nothing_requested()


def test_only_the_existing_sends_role_has_it(family_test, google):
    """Staff see both pages without it, and their posts are refused."""
    harness, admin, _, _ = family_test
    family = family_of(harness)
    _, _, token = ask(admin, family.pk)
    store = harness.service.store
    staff = address("staff@example.org", roles=("staff",))
    row = {"operation": "add", "section": "login_rules", **staff}
    assert change(store, store.active(), uuid4(), [row]).state == "applied"
    google[0].update(email="staff@example.org", sub="synthetic-staff")
    browser, login = signed_in()
    assert login.status_code == 302
    for text in pages(browser, family):
        assert "family-link-email" not in text
    assert ask(browser, family.pk)[0].status_code == 403
    # Whether the Family exists is not told either.
    assert ask(browser, uuid4())[0].status_code == 403
    assert send(browser, token).status_code == 403
    assert nothing_requested()


def test_the_database_holds_a_testing_recipient(family_test):
    """There is no state without a Testing recipient to send to."""
    for value in ("", "nobody"):
        with (
            pytest.raises(IntegrityError, match="system_testing_recipient"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute("SET LOCAL session_replication_role = replica")
            cursor.execute(
                "UPDATE stewardship_system_configuration SET testing_recipient=%s",
                [value],
            )


def test_the_command_line_reviews_and_sends_it(
    family_test, auth_service, monkeypatch, tmp_path
):
    """``pk-admin post`` uses the Timeline's form; its Send needs --yes."""
    harness = family_test[0]
    family = family_of(harness)
    run = runner(auth_service, monkeypatch, tmp_path, harness.rings)
    _, secret, _ = paired(auth_service)
    code, shown, _ = out(
        run, "get", "timeline", f"family_id={family.pk}", secret=secret
    )
    assert code == 0
    form = f"family-link-email-{family.pk}"
    saved = run.save(shown, "timeline")
    code, review, _ = out(run, "post", "--from", saved, "--form", form, secret=secret)
    assert code == 0 and nothing_requested()
    argv = ("post", "--from", run.save(review, "review"))
    argv += ("--form", with_action(review, "confirm")["id"])
    assert out(run, *argv, secret=secret)[0] == 4
    assert nothing_requested()
    code, _, summary = out(run, *argv, "--yes", secret=secret)
    assert code == 0, summary
    assert FamilyMailTest.objects.count() == 1
