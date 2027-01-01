"""Change status says which emails hold a change, read by the web login (#4055).

The change is a corrected invitation text, as Pages and emails records one: a
new email that the invitation's schedule then sends. The installer refuses it
while an email of that schedule is in flight, and Change status gives that
reason only as long as the installer does.

A second change made meanwhile can't follow the first (#4103). Its review says
so before it is confirmed, its own page says it while it waits, and once the
first is applied the page names it.
"""

import logging
import re
from html import unescape
from uuid import uuid4

import pytest
from django.db import connection
from django.urls import reverse

from parishkit.stewardship.accounts import change_waits
from parishkit.stewardship.accounts.configuration_installation import install_request
from parishkit.stewardship.accounts.configuration_requests import record_request
from parishkit.stewardship.accounts.models import PortalUser
from parishkit.stewardship.campaigns.admission import CampaignAdmissionUnavailable
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs.family_mail_dispatch import (
    begin_submission,
    finish_submission,
)
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.storage import _status
from parishkit.stewardship.observability import SafeJsonFormatter

from ..content_factory import content
from ..test_content_forms import fields as text_fields
from .auth_builders import signed_in
from .campaign_builders import campaign_clock, complete_empty_catchup
from .family_mail_builders import claim
from .report_builders import (
    WEEKLY_INSTANT,
    begin,
    messages,
    set_user,
    users_form,
    weekly_allocated,
)
from .response_builders import activate_response_service
from .task_logins import task_login
from .taskrun_builders import act
from .test_campaign_views_postgresql import post, requested
from .test_delivery_resolution_postgresql import resolve
from .test_family_auth_postgresql import family_service  # noqa: F401
from .test_family_mail_dispatch_postgresql import prepare
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_ministry_reports_postgresql import setup
from .test_outbox_boundaries_postgresql import (
    control,
    sealed_inputs,  # noqa: F401
)
from .test_outbox_postgresql import submit
from .test_parish_views_postgresql import URL as PARISH
from .test_parish_views_postgresql import fields as parish_fields
from .test_parish_views_postgresql import token
from .test_policy_postgresql import user
from .test_schedule_reconciliation_postgresql import scheduled_delivery  # noqa: F401
from .test_user_views_postgresql import NEW as NEW_USER
from .test_user_views_postgresql import USERS

pytestmark = pytest.mark.django_db(transaction=True)

SENDING = "Emails this change affects are still being sent."
PAUSE = f'<a href="{reverse("admin:delivery_control")}">pause mail</a>'
EARLIER = "An earlier change, which "
UNSURE = "An email this change affects is marked Not sure it arrived."


def recorded(store, patch, *, actor_id=None):
    """The signed-in Administrator's change ``patch``; its request id."""
    return record_request(
        base_digest=store.active().digest,
        patch=patch,
        actor_id=actor_id or PortalUser.objects.get(email="admin@example.org").pk,
        request_key=uuid4(),
        correlation_id=uuid4(),
    ).request_id


def corrected_text(definition):
    """The patch of a new invitation text: the email, and its schedule's use."""
    values = definition.current_revision.values
    email = content(
        str(definition.campaign_id),
        kind="email",
        slot="initial",
        subject=values["subject"],
        html="<p>Corrected {{ family_name }}: {{ family_code }} {{ family_url }}</p>",
        text="Corrected {{ family_name }}: {{ family_code }} {{ family_url }}",
    )
    return [
        {"operation": "add", "section": "content", **email},
        {
            "operation": "update",
            "section": "schedules",
            "id": str(definition.pk),
            "values": {"template_version": email["id"]},
        },
    ]


def install(store, request_id):
    """One pass of the installer over the change."""
    return install_request(store, request_id=request_id, correlation_id=uuid4())


def status(browser, request_id):
    """Change status as the restricted web login draws it."""
    with task_login(ServiceRole.WEB, reconnect=True):
        response = browser.get(
            reverse("admin:configuration_request", args=[request_id])
        )
    assert response.status_code == 200, response.content
    return unescape(response.content.decode())


def test_a_corrected_text_waits_until_its_email_is_settled(family_mail, google):  # noqa: F811
    """A live invitation is paused while one email is being sent, and its text
    corrected. That email ends Not sure it arrived; a person settles it. The
    page follows what the installer refuses for, and the text is applied."""
    harness = activate_response_service(family_mail)
    store = harness.service.store
    complete_empty_catchup(harness.campaign, uuid4())
    definition = ScheduleDefinition.objects.get()
    with campaign_clock(definition.current_revision.due_at):
        message = prepare(harness)
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = claim(message)
            begin_submission(
                message.pk,
                execution.claim,
                private=harness.rings.private,
                public_origin="http://localhost:8000",
            )
        browser, _ = signed_in()
        request_id = recorded(store, corrected_text(definition))
        # Pausing would have the change applied before the rest go out.
        page = status(browser, request_id)
        assert SENDING in page and PAUSE in page
        control(harness.campaign, "pause")
        with pytest.raises(CampaignAdmissionUnavailable):
            install(store, request_id)
        page = status(browser, request_id)
        assert SENDING in page and "Waiting to apply…" in page
        assert UNSURE not in page and PAUSE not in page
        # Corrected again: the second can't follow the first, and says so.
        second = recorded(store, corrected_text(definition))
        page = status(browser, second)
        first = reverse("admin:configuration_request", args=[request_id])
        assert EARLIER in page and SENDING not in page
        assert f'<a href="{first}">An earlier change</a>, which you made at' in page
        assert "Emails it affects are still being sent." in page

        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            finish_submission(
                message.pk, execution.claim, FamilyDeliveryResult(Status.UNKNOWN, 1)
            )
        act(_status(TaskRun.objects.get(pk=message.task_id)), "permanent_failure")
        message.refresh_from_db()
        assert message.state == "delivery_unknown"
        with pytest.raises(CampaignAdmissionUnavailable):
            install(store, request_id)
        page = status(browser, request_id)
        assert UNSURE in page and SENDING not in page
        link = reverse("admin:delivery", args=[message.pk])
        assert f'<a href="{link}">Open the email</a>' in page

        resolve(harness, user("admin@example.org"), message, "confirm_unsent")
        page = status(browser, request_id)
        assert "data-change-wait" not in page and "Applying your change…" in page
        assert "data-change-wait" not in status(browser, second)
        assert install(store, request_id).state == "applied"
        page = status(browser, request_id)
        assert "Applied: your change is saved" in page
        assert "data-change-wait" not in page
        assert install(store, second).failure_code == "stale_base"


def words(html):
    """The words of ``html`` as a reader sees them, each time as TIME."""
    html = re.sub(r"<time .*?</time>", "TIME", html)
    return " ".join(unescape(re.sub(r"<[^>]+>", "", html)).split())


def reviewed(browser, path, values):
    """A review's answer under the web login, and its notice's words or None."""
    with task_login(ServiceRole.WEB, reconnect=True):
        answer = post(browser, path, values | {"action": "preview"})
    assert answer.status_code == 200, answer.content
    html = answer.content.decode()
    assert "data-review-answer" in html
    notice = re.search(r"<div [^>]*data-review-earlier>.*?</div></div>", html, re.S)
    return answer, notice and words(notice[0])


def confirmed(browser, path, answer):
    """Apply of the review ``answer``; the change's request id."""
    with task_login(ServiceRole.WEB, reconnect=True):
        return requested(
            post(browser, path, {"action": "confirm", "preview": token(answer)})
        )


INSTEAD = (
    "If you apply this one now, it fails once the earlier one is applied. Choose "
    "Cancel and copy what you entered. When the earlier change is finished, open "
    "the page again from the menu and make this change again."
)


def test_a_second_correction_is_told_before_it_is_confirmed(family_mail, google):  # noqa: F811
    """The invitation is corrected while one email is Not sure it arrived, and
    corrected again. Only the first can be applied, so the resumed mail has the
    first text: the second review says so, and so does the failed change (#4103)."""
    harness = activate_response_service(family_mail)
    store = harness.service.store
    complete_empty_catchup(harness.campaign, uuid4())
    definition = ScheduleDefinition.objects.get()
    email = definition.current_revision.values["template_version"]
    path = f"/admin/campaign/content/email/initial/{email}/"

    def correction(text):
        """The email editor's form with this text."""
        return text_fields(
            base_digest=store.active().digest,
            subject="Corrected",
            html=f"<p>{text} {{{{ family_code }}}} {{{{ family_url }}}}</p>",
        )

    with campaign_clock(definition.current_revision.due_at):
        message = prepare(harness)
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = claim(message)
            begin_submission(
                message.pk,
                execution.claim,
                private=harness.rings.private,
                public_origin="http://localhost:8000",
            )
            finish_submission(
                message.pk, execution.claim, FamilyDeliveryResult(Status.UNKNOWN, 1)
            )
        act(_status(TaskRun.objects.get(pk=message.task_id)), "permanent_failure")
        control(harness.campaign, "pause")
        browser, _ = signed_in()

        answer, notice = reviewed(browser, path, correction("First"))
        assert notice is None
        first = confirmed(browser, path, answer)
        answer, notice = reviewed(browser, path, correction("Second"))
        assert notice == (
            "An earlier change (new tab), which you made at TIME, is still waiting to "
            "be applied. An email it affects is marked Not sure it arrived. Open the "
            f"email (new tab) {INSTEAD}"
        )
        html = answer.content.decode()
        for link in (
            reverse("admin:configuration_request", args=[first]),
            reverse("admin:delivery", args=[message.pk]),
        ):
            assert f'<a href="{link}" target="_blank" rel="noopener">' in html
        # Confirmed all the same: it is recorded, and its page says it again.
        second = confirmed(browser, path, answer)
        page = words(status(browser, second))
        assert "Waiting to apply…" in page
        assert (
            "An earlier change, which you made at TIME, is waiting to be applied. An "
            "email it affects is marked Not sure it arrived. Once it is applied, this "
            "one can't be: make it again then. Open the email"
        ) in page

        message.refresh_from_db()
        resolve(harness, user("admin@example.org"), message, "confirm_unsent")
        assert install(store, first).state == "applied"
        assert install(store, second).failure_code == "stale_base"
        # The text that a resumed send uses is the first correction's.
        definition.refresh_from_db()
        used = definition.current_revision.values["template_version"]
        [text] = [
            row["values"]["html"]
            for row in store.active().document()["sections"]["content"]
            if row["id"] == used
        ]
        assert text.startswith("<p>First ")
        page = words(status(browser, second))
        assert (
            "Not applied An earlier change, which you made at TIME, was applied first, "
            "so this one was not applied and changed nothing. To make it again, open "
            "the page from the menu."
        ) in page
        # By the menu, not by a reload: a corrected email has a new address.
        assert browser.get(path).status_code == 409


def test_another_administrators_waiting_change_is_told_for_every_kind(
    scheduled_delivery,  # noqa: F811
    google,
):
    """Two Administrators: an email holds one's change, and the other reviews a
    change of a text, a user or the parish. They share the queue, so each review
    names who made the earlier change, without a link to what only its maker may
    see (#4103)."""
    store, definition, _, message, _ = scheduled_delivery
    users_form(store)
    set_user(store, "second@example.org", "administrator", name="Example, Pat")
    definition.refresh_from_db()
    browser, _ = signed_in()
    text = "/admin/campaign/content/page/welcome/"
    base = store.active().digest
    kinds = [
        (text, text_fields(base_digest=base)),
        (PARISH, parish_fields(store, phone="(212) 555-0199")),
        (
            NEW_USER,
            {
                "base_digest": base,
                "email": "third@example.org",
                "name": "Third, Person",
                "role": "staff",
            },
        ),
    ]
    for path, values in kinds:
        assert reviewed(browser, path, values)[1] is None
    submit(message)
    first = recorded(
        store,
        corrected_text(definition),
        actor_id=user("second@example.org").pk,
    )
    for path, values in kinds:
        answer, notice = reviewed(browser, path, values)
        assert notice.startswith(
            "An earlier change, which Example, Pat made at TIME, is still waiting to "
            "be applied. Emails it affects are still being sent."
        ), path
        assert notice.endswith(INSTEAD)
        assert str(first) not in answer.content.decode()
    # New user's review is applied at Users.
    page = status(browser, confirmed(browser, USERS, answer))
    assert "An earlier change, which Example, Pat made at TIME, is waiting" in words(
        page
    )
    assert str(first) not in page


def test_two_quick_changes_are_told_only_once_the_first_is_late(
    auth_service, google, monkeypatch
):
    """The installer applies a change within seconds, so a second one made at once
    is reviewed as ever. After half a minute the first waits, whatever for, and
    the review says so without naming a reason (#4103)."""
    store = auth_service.store
    browser, _ = signed_in()
    values = parish_fields(store, phone="(212) 555-0199")
    answer, notice = reviewed(browser, PARISH, values)
    assert notice is None
    first = confirmed(browser, PARISH, answer)
    values["phone"] = "(212) 555-0198"
    answer, notice = reviewed(browser, PARISH, values)
    assert notice is None
    second = confirmed(browser, PARISH, answer)
    assert "data-change-wait" not in status(browser, second)

    monkeypatch.setattr(change_waits, "WAITING_SECONDS", 0)
    late = (
        "An earlier change (new tab), which you made at TIME, is still waiting to be "
        "applied. "
    )
    assert reviewed(browser, PARISH, values)[1] == late + INSTEAD
    page = words(status(browser, second))
    assert (
        "An earlier change, which you made at TIME, is waiting to be applied. Once it "
        "is applied, this one can't be: make it again then."
    ) in page
    # The first is behind none, so its own page is as before.
    assert "data-change-wait" not in status(browser, first)

    # Applied, or to be refused as made from old settings: neither waits.
    assert install(store, first).state == "applied"
    values = parish_fields(store, phone="(212) 555-0196")
    answer, notice = reviewed(browser, PARISH, values)
    assert notice is None
    # The refused one is the oldest, and doesn't hide a third that waits.
    third = confirmed(browser, PARISH, answer)
    values["phone"] = "(212) 555-0197"
    answer, notice = reviewed(browser, PARISH, values)
    assert notice == late + INSTEAD
    third_page = reverse("admin:configuration_request", args=[third])
    assert third_page in answer.content.decode()
    assert install(store, second).failure_code == "stale_base"
    assert "which you made at TIME, was applied first" in words(status(browser, second))


def test_only_a_change_that_the_email_holds_gives_the_reason(
    scheduled_delivery,  # noqa: F811
    google,
):
    """A change of a page's text, a change behind an earlier one, and one made
    from settings that have changed since, are not held by the email."""
    store, definition, _, message, _ = scheduled_delivery
    browser, _ = signed_in()
    submit(message)
    page_text = content(str(definition.campaign_id))
    other = recorded(
        store,
        [
            {"operation": "add", "section": "content", **page_text},
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(definition.campaign_id),
                "values": {"content_versions": {"welcome": page_text["id"]}},
            },
        ],
    )
    behind = recorded(store, corrected_text(definition))
    for request_id in (other, behind):
        assert "data-change-wait" not in status(browser, request_id)
    # The page's text is applied; the second change, made from the settings
    # before it, would now be refused.
    assert install(store, other).state == "applied"
    assert "data-change-wait" not in status(browser, behind)
    assert install(store, behind).failure_code == "stale_base"


def test_another_administrators_held_change_is_named_without_a_link(
    scheduled_delivery,  # noqa: F811
    google,
):
    """Its status is its author's own, so the later change only names it."""
    store, definition, _, message, _ = scheduled_delivery
    browser, _ = signed_in()
    submit(message)
    first = recorded(store, corrected_text(definition), actor_id=uuid4())
    page = status(browser, recorded(store, corrected_text(definition)))
    assert "An earlier change, which a former user made at" in page
    assert str(first) not in page


def test_a_reason_that_cannot_be_read_is_left_out(
    scheduled_delivery,  # noqa: F811
    google,
    monkeypatch,
    caplog,
):
    """A failed read costs the reason alone: the page answers with its usual
    words, and the log names what failed."""
    from parishkit.config import ConfigError
    from parishkit.stewardship.accounts import (
        configuration_request_reads,
        schedule_preview,
    )

    store, definition, _, message, _ = scheduled_delivery
    browser, _ = signed_in()
    submit(message)
    request_id = recorded(store, corrected_text(definition))

    def refused(campaign_id):
        """A read the web login has no right to."""
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM stewardship_ministry_catalog_v1()")

    monkeypatch.setattr(schedule_preview, "work_summary", refused)
    with caplog.at_level(logging.WARNING, logger="parishkit.stewardship"):
        page = status(browser, request_id)
    assert "data-change-wait" not in page and "Applying your change…" in page
    [line] = [row for row in caplog.records if row.msg == "report_shaping_failed"]
    assert "change_wait" in SafeJsonFormatter().format(line)

    # A review reads it too, whatever the failure is.
    def unreadable(*_):
        """A request whose state can't be told."""
        raise ConfigError("No checkpoint.")

    monkeypatch.setattr(configuration_request_reads, "readable_status", unreadable)
    monkeypatch.setattr(schedule_preview, "work_summary", lambda campaign_id: {})
    monkeypatch.setattr(change_waits, "WAITING_SECONDS", 0)
    assert (
        reviewed(browser, PARISH, parish_fields(store, phone="(212) 555-0196"))[1]
        is None
    )


def test_a_ministry_added_during_a_send_is_not_held(response_service, google):
    """The change is no schedule's, so its page gives no reason; nor does it
    read ParishSoft's Ministries, which only the installer's login may."""
    harness = setup(response_service)
    store = harness.service.store

    def ministries(*duids):
        """The patch that selects these Ministries on the live campaign."""
        return [
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(harness.campaign.pk),
                "values": {"ministry_duids": list(duids)},
            }
        ]

    with campaign_clock(WEEKLY_INSTANT):
        browser, _ = signed_in()
        assert install(store, recorded(store, ministries(4))).state == "applied"
        weekly_allocated(harness)
        message = messages().first()
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            assert begin(message, claim(message)) is not None
        request_id = recorded(store, ministries(4, 9))
        page = status(browser, request_id)
        assert "data-change-wait" not in page and "Applying your change…" in page
        with task_login(ServiceRole.CONFIG_INSTALLER, exact=True):
            assert install(store, request_id).state == "applied"


def test_a_report_emails_recipients_hold_its_change(live_response_service, google):
    """A report's change waits for its own emails, one per recipient; several
    that nobody is sure of are linked together, on Sent mail in their mode."""
    harness = live_response_service
    store = harness.service.store
    with campaign_clock(WEEKLY_INSTANT):
        users_form(store)
        set_user(store, "second@example.org", "administrator")
        report = weekly_allocated(harness).definition_id
        browser, _ = signed_in()
        claims = []
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            for message in messages():
                execution = claim(message)
                assert begin(message, execution) is not None
                claims.append((message.pk, execution.claim))
        assert len(claims) == 2
        request_id = recorded(
            store,
            [
                {
                    "operation": "update",
                    "section": "schedules",
                    "id": str(report),
                    "values": {"name": "Another name"},
                }
            ],
        )
        assert SENDING in status(browser, request_id)
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            for identifier, claimed in claims:
                finish_submission(
                    identifier, claimed, FamilyDeliveryResult(Status.UNKNOWN, 1)
                )
        page = status(browser, request_id)
        assert "Some emails this change affects are marked Not sure it arrived." in page
        address = f"{reverse('admin:deliveries')}?state=needs_review&mode=production"
        assert f'<a href="{address}">Open these emails</a>' in page
