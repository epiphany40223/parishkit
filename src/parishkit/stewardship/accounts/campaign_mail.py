"""A campaign's test emails: which count for Go live, and the sample test.

Two kinds of test go to the Testing recipient. While the campaign is a Testing
draft, Preview and test email offers one of them (#4168): the email as chosen real
Families get it (``campaign_family_test``). The sample test of this module, filled in
for a made-up Family, stays for a live campaign whose mail is paused, and as "Send a
test of this text" on a scheduled email's page. Whether a test counts for Go live is
decided here for both (``counting_samples``, ``counting_family_tests``,
``mail_test_standing``), and once more by the SQL guard of Start go-live
(``stewardship_go_live_admin_v1``), by the same rule. Sample tests are journalled
apart from the live schedules.
"""

import hashlib
from dataclasses import dataclass
from datetime import date
from uuid import UUID, uuid4, uuid5

from django.db import connection
from django.db.models import Exists, OuterRef
from django.urls import reverse
from django.utils.text import get_text_list
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.credential_models import CampaignCredentialState
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.work_locks import (
    require_work_order,
    work_transaction,
)
from parishkit.stewardship.jobs.campaign_mail_values import document_parish
from parishkit.stewardship.jobs.receipt_preview import confirmation_block
from parishkit.stewardship.jobs.storage import enqueue
from parishkit.stewardship.observability import current_correlation
from parishkit.stewardship.readiness_mail import ReadinessMail, counted_text
from parishkit.stewardship.sender_name import resolved_sender_name
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.dates import format_date
from parishkit.stewardship.web.refusals import (
    UserFacingMissing,
    UserFacingUnavailable,
    load_preview,
)

from .admin_editing import editable_configuration, principal
from .campaign_mail_models import CampaignMailTest
from .configuration_models import AppliedIntegration
from .content_forms import counts_now, sample_banner, sample_render
from .content_models import ContentVersion
from .go_live_configuration import scheduled_family_emails
from .integration_selection import integration_records

TASK_TYPE = "campaign_mail_test"
SALT = "stewardship-campaign-mail-test-v1"
# The Production campaign states whose test mail is admitted while live
# delivery is paused, as in stewardship_campaign_mail_live_v1.
PAUSED_STATES = frozenset({"scheduled", "active", "closed"})


@dataclass(frozen=True)
class MailPreview:
    """Server-built fictional message and the exact public inputs the Admin reviewed."""

    row: CampaignMailTest
    sample: ReadinessMail
    digest: str
    # Where chosen-Family tests of this template are offered, if anywhere,
    # and why they cannot be sent for now, if they cannot (#3227 D5).
    families_url: str | None = None
    families_reason: str | None = None
    # The sample as the page draws it, its Family values marked (#3227 D19).
    shown: dict | None = None
    # Whether the sample shows the count of Families responded now (#3261),
    # which the page says. The test's own plain text then starts with that
    # note; the page's (``shown``) does not.
    counts_now: bool = False
    # The invitations and reminders whose test counts for Go live, or None
    # when the campaign is not a Testing draft (#3227 D4), where the page
    # offers the sample test itself (#4168).
    go_live_templates: frozenset | None = None

    def binding(self):
        """A changed configuration, recipient or key invalidates an unsent preview.

        The token is signed, not encrypted: anyone holding it can read it. So
        it binds the Testing recipient by ``recipient_digest``, never the
        address itself (ADM-11 PR 6b prints the token on the command line).
        """
        row = self.row
        return {
            "actor": str(row.requested_by_id),
            "key": str(row.request_key),
            "configuration": str(row.configuration_id),
            "digest": self.digest,
            "campaign": str(row.campaign_id),
            "template": str(row.template_id),
            "fingerprint": row.fingerprint,
            "recipient": recipient_digest(self.sample.recipient),
        }


def recipient_digest(address):
    """The SHA-256 of a normalized address, so a token never carries it.

    Normalized as the address is compared elsewhere: surrounding spaces
    removed and lower case, so the same configured recipient always binds
    the same digest.
    """
    return hashlib.sha256((address or "").strip().lower().encode()).hexdigest()


def admits_test_mail(mode, campaign):
    """Whether the campaign's mode and state admit test mail at all (#923).

    This is the lifecycle part of the SQL admission
    (``stewardship_campaign_mail_live_v1``): a Testing draft, or a scheduled,
    active or closed Production campaign whose live delivery is paused. The
    SQL stays the authority and also checks the work gates, the installed
    credential and the requesting Administrator; this only lets pages offer a
    test when one can work, and say why when it cannot, instead of the
    generic "This information changed".
    """
    if mode == "testing":
        return campaign.state == "draft"
    return (
        mode == "production"
        and campaign.delivery_paused
        and campaign.state in PAUSED_STATES
    )


# Shown on Dates and mail schedules in place of the test link, and as the
# test page's refusal, while admits_test_mail is false.
NOT_OPEN = _(
    "Test emails can be sent only while the campaign is being tested, or while "
    "live email delivery is paused."
)


def not_open_refusal():
    """The test page's refusal while the campaign admits no test mail (#923)."""
    return UserFacingMissing(
        NOT_OPEN,
        fix=_(
            "While a live campaign's email delivery runs, its emails go out only "
            "as scheduled. To send a test now, pause live email delivery first, "
            "and resume it afterwards."
        ),
        link=reverse("admin:delivery_control"),
        link_label=_("Pause and resume mail"),
    )


def go_live_refusal():
    """A test's refusal while go-live runs, opening its page included (#4186).

    From Start go-live until Confirm Production or Stop, the campaign's gate admits
    no test. The page isn't out of date, so opening it again would not help. The
    words suit both kinds of test, since ``prepare`` serves both;
    ``campaign_family_test.GO_LIVE_RUNNING`` says the same of the Families' tests.
    """
    return UserFacingUnavailable(
        _("Go-live is in progress, so no test email can be sent."),
        # The gate opens only when the deletion has stopped, a while after Stop.
        fix=_(
            "To send one, stop go-live on the Go live page first, and wait until it "
            "has stopped."
        ),
        link=reverse("admin:go_live"),
        link_label=_("Go live"),
        reason="go_live_running",
    )


def _going_live(campaign_id):
    """Whether the campaign's go-live gate is closed, as the SQL admission reads it."""
    return CampaignCredentialState.objects.filter(
        campaign_id=campaign_id, go_live_gate=True
    ).exists()


def sample_refusal(revision_id):
    """The sample test's refusal while the campaign is a Testing draft (#4168).

    The page offers no sample there, so this answers a page drawn earlier and the
    command line's post, naming the test that is offered instead. The command line
    says only ``not_available``, which it reads from the reason.
    """
    return UserFacingUnavailable(
        _(
            "While the campaign is in Testing, this email is tried with real "
            "Families, not a made-up one."
        ),
        fix=_(
            "On Preview and test email, choose Families to try. Each one's own "
            "email goes to the Testing recipient, never to the Family."
        ),
        link=reverse("admin:campaign_mail", args=[revision_id]),
        link_label=_("Preview and test email"),
        reason="sample_in_testing",
    )


def live(row):
    """Repeat current configuration, Admin, draft, credential and work-gate checks."""
    require_work_order()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.stewardship_campaign_mail_live_v1(%s,%s,%s,%s,%s)",
            [
                row.configuration_id,
                row.campaign_id,
                row.template_id,
                row.fingerprint,
                row.requested_by_id,
            ],
        )
        return cursor.fetchone() == (True,)


def prepare(request, service, campaign_id, revision_id, *, request_key=None, text=None):
    """Preview explicit fictional mail for Testing or paused-delivery recovery.

    The shared SQL admission owner also permits the current paused Production
    campaign. Routing remains the configured test recipient, never a Family;
    this does not release schedules, restore holds or the live delivery pause.
    ``text`` (``subject``, ``html``, ``text``) replaces the saved email's text
    for a test of an unsaved edit (``request_edited``, #446); it is rendered
    exactly as the saved text would be, and the row still names the saved
    email the edit started from.
    """
    if any(not isinstance(value, UUID) for value in (campaign_id, revision_id)):
        raise ValueError("An exact campaign and email revision are required.")
    with work_transaction():
        actor = principal(request, service, passive=True)
        runtime = editable_configuration(service)
        campaign = Campaign.objects.select_related("active_configuration").get(
            pk=campaign_id
        )
        version = runtime.active_configuration
        template = ContentVersion.objects.get(
            configuration=version,
            campaign_id=campaign_id,
            record_id=revision_id,
            kind="email",
        )
        workspace = AppliedIntegration.objects.get(
            configuration=version, kind="google_workspace"
        )
        email = AppliedIntegration.objects.get(configuration=version, kind="email")
        key = request_key if request_key is not None else uuid4()
        if not isinstance(key, UUID):
            raise ValueError("An exact request identity is required.")
        row = CampaignMailTest(
            id=uuid5(
                campaign_id,
                "campaign-mail-test:" + str(actor.identity) + ":" + str(key),
            ),
            configuration=version,
            campaign=campaign,
            template=template,
            request_key=key,
            requested_by_id=actor.identity,
            actor_id=actor.identity,
            fingerprint=workspace.credential_fingerprint,
        )
        if not live(row):
            # A campaign whose mode and state admit no test mail at all gets a
            # refusal that says so; reloading would never help (#923).
            if not admits_test_mail(runtime.mode, campaign):
                raise not_open_refusal()
            # Nor does it while go-live runs (#4186).
            if _going_live(campaign_id):
                raise go_live_refusal()
            raise StaleRecordError("Campaign test preview is not currently available.")
        options = {
            "parish": document_parish(version.canonical_document),
            "campaign": campaign.active_configuration.values,
            "confirmation": template.slot == "confirmation",
            "receipt_block": confirmation_block(
                version.canonical_document, campaign_id
            ),
            "banner": sample_banner(
                campaign.active_configuration.values, template.slot
            ),
        }
        content = text or {
            key: getattr(template, key) for key in ("subject", "html", "text")
        }
        rendered = sample_render(content, **options)
        counted = counts_now(content)
        sample = ReadinessMail(
            delivery_id=row.pk,
            sender=email.settings["sender"],
            reply_to=email.settings["reply_to"],
            recipient=runtime.testing_recipient,
            sender_name=resolved_sender_name(
                email.settings.get("sender_name"),
                document_parish(version.canonical_document)["name"],
            ),
            subject=rendered["subject"],
            html=rendered["html"],
            text=counted_text(rendered["text"]) if counted else rendered["text"],
            banner_origin=_public_origin(),
        )
        row.mail = sample.payload()
        families_url, families_reason = _families_link(runtime, campaign, revision_id)
        # Structural configuration may be unchanged after withdrawal, but that
        # must not revive an earlier signed test preview for a new go-live cycle.
        return MailPreview(
            row,
            sample,
            f"{version.digest}:{campaign.readiness_revision}",
            families_url,
            families_reason=families_reason,
            # The page's copy of the sample, its Family values marked (#3227
            # D19); the test that is sent (``sample``) stays unmarked.
            shown=sample_render(content, **options, mark=True),
            counts_now=counted,
            # Go live's test applies only to a Testing draft (#3227 D4); a
            # paused Production campaign's test is for its delivery.
            go_live_templates=family_templates(version.canonical_document, campaign_id)
            if runtime.mode == "testing" and campaign.state == "draft"
            else None,
        )


# What the test pages call the email in its sentences ("Sends this invitation
# to …", #3227), by its slot; None is any other email.
NOUNS = {
    "initial": _("invitation"),
    "reminder": _("reminder"),
    "confirmation": _("confirmation email"),
    None: _("email"),
}


def email_labels(document, campaign_id):
    """What to call the email of a test, by its revision: for ``email_label``.

    Only the emails the campaign's schedules send are here, and only when several of
    one type are sent do they need more than their type: their schedules' dates
    ("reminder of November 3, 2026").
    """
    owner, dates = str(campaign_id), {}
    for row in document["sections"].get("schedules", []):
        values = row["values"]
        if values["campaign_id"] == owner and values["kind"] in {"initial", "reminder"}:
            emails = dates.setdefault(values["kind"], {})
            emails.setdefault(values["template_version"], set()).add(values["date"])
    return {
        revision: _("%(email)s of %(dates)s")
        % {
            "email": NOUNS[kind],
            "dates": get_text_list(
                [format_date(date.fromisoformat(day)) for day in sorted(days)],
                _("and"),
            ),
        }
        for kind, emails in dates.items()
        if len(emails) > 1
        for revision, days in emails.items()
    }


def email_label(labels, record_id, slot):
    """One test's email in words: its type, and its dates where ``labels`` has them.

    An email changed since the test has a new revision, so it reads as its type alone.
    """
    return labels.get(str(record_id)) or NOUNS.get(slot, NOUNS[None])


def family_templates(document, campaign_id):
    """The invitations and reminders the campaign's schedules send, by revision.

    A test of one of these, after the last change, is the test Go live
    needs. Which emails are scheduled is Go live's own rule
    (``go_live_configuration.scheduled_family_emails``).
    """
    owner = str(campaign_id)
    own = {
        name: [
            row
            for row in document["sections"].get(name, [])
            if row["values"]["campaign_id"] == owner
        ]
        for name in ("schedules", "content")
    }
    return frozenset(
        scheduled_family_emails(
            [row["values"] for row in own["schedules"]],
            {row["id"]: row["values"] for row in own["content"]},
        )
    )


def _since_cancel(campaign_id):
    """The condition that a test was sent since the last Cancel go-live."""
    from parishkit.stewardship.campaigns.withdrawal_models import (
        ProductionWithdrawal,
    )

    return ~Exists(
        ProductionWithdrawal.objects.filter(
            confirmation__request__campaign_id=campaign_id,
            created_at__gte=OuterRef("created_at"),
        )
    )


def _accepted_samples(campaign_id):
    """The sample tests the mail service accepted since the last Cancel go-live."""
    return CampaignMailTest.objects.filter(
        _since_cancel(campaign_id), campaign_id=campaign_id, state="accepted"
    )


def _accepted_family_tests(campaign_id):
    """The same, of the tests made for real Families (#4168).

    Such a test is accepted when its own email was delivered to the Testing
    recipient. Testing cleanup deletes that email, so once a go-live's cleanup ran,
    no test sent before it is among them. "Not sure it arrived" is not accepted until
    an Administrator records on Sent mail that the email was sent, which makes it
    delivered.
    """
    from parishkit.stewardship.jobs.family_mail_models import FamilyMailTest
    from parishkit.stewardship.jobs.outbox_models import OutboxMessage

    return FamilyMailTest.objects.filter(
        _since_cancel(campaign_id),
        Exists(
            OutboxMessage.objects.filter(
                pk=OuterRef("outbox_id"),
                campaign_id=campaign_id,
                purpose="family_test",
                mode="testing",
                state="delivered",
            )
        ),
        campaign_id=campaign_id,
        state="prepared",
    )


def counting_samples(version, campaign_id):
    """The sample tests that count for Go live while ``version`` is applied.

    Half of the one rule for "the test is done" (#4020, #4168), of which
    ``counting_family_tests`` is the other: Go live's Check, the Campaign setup
    step, Home and the two test pages all ask here, so none says done while the
    Check would refuse. A test counts that the mail service accepted, of an
    invitation or reminder that a schedule sends, made with the applied
    configuration and its Google Workspace key, since the last Cancel go-live.
    People on Users are part of the version, so adding a leader makes an earlier
    test count no more, as any other change does. A query set; nothing is read here.
    """
    document = version.canonical_document
    google = integration_records(document).get("google_workspace", {})
    return _accepted_samples(campaign_id).filter(
        configuration_id=version.pk,
        template__record_id__in=family_templates(document, campaign_id),
        fingerprint=google.get("values", {}).get("credential_fingerprint"),
    )


def counting_family_tests(version, campaign_id):
    """The tests made for real Families that count, by ``counting_samples``' rule.

    Their tickets keep no key of their own: the key is part of the configuration,
    so one made under this version was sent with this version's key.
    """
    return _accepted_family_tests(campaign_id).filter(
        configuration_id=version.pk,
        template__record_id__in=family_templates(
            version.canonical_document, campaign_id
        ),
    )


def counting_test_id(version, campaign_id):
    """The newest test that counts for Go live, or None: Start's evidence.

    It is part of what the preview of Start go-live binds. A sample is named
    before a Family's test.
    """
    for tests in (
        counting_samples(version, campaign_id),
        counting_family_tests(version, campaign_id),
    ):
        found = tests.order_by("-created_at", "-id").values_list("id", flat=True)
        if (newest := found.first()) is not None:
            return newest
    return None


def counting_email(version, campaign_id):
    """The email of the newest test that counts, in words, or None while none does.

    The two test pages ask this, so that their badge says which email was tested: one
    test of any invitation or reminder is enough for the campaign.
    """
    found = [
        test
        for tests in (
            counting_samples(version, campaign_id),
            counting_family_tests(version, campaign_id),
        )
        for test in tests.order_by("-created_at", "-id").values_list(
            "created_at", "template__record_id", "template__slot"
        )[:1]
    ]
    if not found:
        return None
    _created, record_id, slot = max(found, key=lambda test: test[0])
    labels = email_labels(version.canonical_document, campaign_id)
    return email_label(labels, record_id, slot)


def mail_test_standing(version, campaign_id):
    """How the campaign's test stands for Go live: "counts", "changed" or "never".

    "changed" means that the mail service accepted a test of an invitation or
    reminder under an earlier configuration, and none counts now. A later one may
    have counted until a Stop go-live, whose cleanup deleted it, so the words for
    "changed" name both (``campaign_wizard.TEST_CHANGED``, #4186). One sent under
    this very configuration for an email no schedule sends leaves it at "never":
    nothing changed. So does one sent before the last Cancel go-live, whatever its
    configuration: the cancellation is why it counts no more. While no schedule sends
    an invitation or reminder it is "never" too: no page may ask for a test that
    can't be sent. At most one query, since Home's query budget is fixed.
    """
    if not family_templates(version.canonical_document, campaign_id):
        return "never"
    earlier = [
        tests.filter(template__slot__in=("initial", "reminder")).exclude(
            configuration_id=version.pk
        )
        for tests in (
            _accepted_samples(campaign_id),
            _accepted_family_tests(campaign_id),
        )
    ]
    found = (
        Campaign.objects.filter(pk=campaign_id)
        .values_list(
            Exists(counting_samples(version, campaign_id)),
            Exists(counting_family_tests(version, campaign_id)),
            *(Exists(tests) for tests in earlier),
        )
        .first()
    )
    if found is None:
        return "never"
    return "counts" if any(found[:2]) else "changed" if any(found[2:]) else "never"


def why_not(test, templates, configuration_id):
    """Why a test that was accepted does not count: "changed", "other" or "cancelled".

    ``changed`` when it was sent before the last change. When nothing changed since:
    ``other`` when no invitation or reminder schedule sends its email, else
    ``cancelled``, since only a Cancel go-live is left (``_since_cancel``, #4186; the
    Google Workspace key is part of the configuration).
    ``test`` has its ``configuration_id`` and ``template__record_id``.
    """
    if test["configuration_id"] != configuration_id:
        return "changed"
    if str(test["template__record_id"]) not in templates:
        return "other"
    return "cancelled"


def recent_tests(campaign_id, row, templates=None):
    """The sample tests the page lists: pending, unknown and the 25 newest.

    ``row`` is the preview's ``CampaignMailTest``; a test is ``current`` when
    it used the same configuration and template. With ``templates`` (the
    preview's ``go_live_templates``, a Testing draft's), each test also says
    whether it ``counts`` for Go live and why not (``why``, ``why_not``), as
    ``campaign_family_test.recent_tickets`` says of the Families' tests. ``email`` is
    the email it tried (``email_label``).
    """
    labels = email_labels(row.configuration.canonical_document, campaign_id)
    rows = CampaignMailTest.objects.filter(campaign_id=campaign_id)
    newest = rows.order_by("-created_at", "-id").values(
        "id",
        "state",
        "created_at",
        "configuration_id",
        "template_id",
        "template__record_id",
        "template__slot",
    )[:25]
    counting = set()
    if templates is not None:
        counting = set(
            counting_samples(row.configuration, campaign_id).values_list(
                "id", flat=True
            )
        )
    items = []
    for test in newest:
        counts = test["id"] in counting
        accepted = templates is not None and test["state"] == "accepted"
        items.append(
            {
                "id": test["id"],
                "state": test["state"],
                "created_at": test["created_at"],
                "email": email_label(
                    labels, test["template__record_id"], test["template__slot"]
                ),
                "current": test["configuration_id"] == row.configuration_id
                and test["template_id"] == row.template_id,
                "counts": counts,
                "why": why_not(test, templates, row.configuration_id)
                if accepted and not counts
                else None,
            }
        )
    return {
        "pending": rows.filter(state__in=["queued", "submitting"]).exists(),
        "unknown": rows.filter(state="delivery_unknown").exists(),
        "items": items,
    }


def _public_origin():
    """This deployment's public origin, the only host a sample banner may use."""
    from django.conf import settings

    return getattr(settings, "STEWARDSHIP_PUBLIC_ORIGIN", "") or ""


def _families_link(runtime, campaign, revision_id):
    """Offer chosen-Family tests within the same snapshot; never fail the sample.

    ``(url, reason)``: where Choose Families to try leads, or None when this
    email can never be tried that way, and why it cannot be for now, or None
    (``campaign_family_test.families_offer``, #3227 D5). The offer is a
    convenience read inside the sample's work transaction. Its own savepoint
    keeps a failed query from aborting the caller's transaction, and only
    database/configuration failures are absorbed.
    """
    from django.db import DatabaseError, transaction

    from parishkit.config import ConfigError

    from .campaign_family_test import families_offer

    try:
        with transaction.atomic():
            return families_offer(runtime, campaign, revision_id)
    except (DatabaseError, ConfigError):
        return None, None


def request_sample(
    request,
    service,
    campaign_id,
    revision_id,
    *,
    preview_token,
    acknowledge_unknown=False,
):
    """Persist one reviewed send; retries within the preview lifetime reuse its row.

    The page posts here only for a live campaign whose mail is paused: in a Testing
    draft its view refuses first (``sample_refusal``, #4168). Local seeding still
    sends its draft's test this way.

    Expired commands require a fresh preview. They never resend the retained
    journal, whose passive status remains available independently of the token.
    """
    if (
        type(preview_token) is not str
        or len(preview_token) > 4096
        or type(acknowledge_unknown) is not bool
    ):
        raise ValueError("Invalid campaign test command.")
    binding = load_preview(preview_token, salt=SALT)
    if (
        type(binding) is not dict
        or set(binding)
        != {
            "actor",
            "key",
            "configuration",
            "digest",
            "campaign",
            "template",
            "fingerprint",
            "recipient",
        }
        or any(type(value) is not str for value in binding.values())
    ):
        raise ValueError("Invalid campaign test preview.")
    with work_transaction():
        actor = principal(request, service)
        if binding["actor"] != str(actor.identity) or binding["campaign"] != str(
            campaign_id
        ):
            raise PermissionError("Campaign test preview belongs to another scope.")
        previous = CampaignMailTest.objects.filter(
            requested_by_id=actor.identity, request_key=UUID(binding["key"])
        ).first()
        if previous is not None:
            if (
                previous.campaign_id != campaign_id
                or previous.template.record_id != revision_id
            ):
                raise PermissionError("Campaign test replay scope differs.")
            return previous
        preview = prepare(
            request, service, campaign_id, revision_id, request_key=UUID(binding["key"])
        )
        if preview.binding() != binding:
            raise StaleRecordError("Review a fresh campaign test preview.")
        return _queue(actor, preview, acknowledge_unknown)


class TestPending(StaleRecordError):
    """A send refused while another campaign test is on its way.

    A ``StaleRecordError``, as before, so every caller answers it as it did;
    the scheduled email pages' test of an unsaved edit (#446) explains it in
    its own words.
    """

    __test__ = False  # Not a pytest test class, despite its name.


class TestUncertain(ValueError):
    """A send refused while an earlier test may have arrived, unacknowledged.

    A ``ValueError``, as before; the scheduled email pages' test of an
    unsaved edit (#446) asks for the acknowledgment.
    """

    __test__ = False  # Not a pytest test class, despite its name.


def _queue(actor, preview, acknowledge_unknown):
    """Record one previewed test and its task, under the caller's work lock.

    The limits every test send shares: one pending test per campaign, and an
    explicit acknowledgment while an earlier test may have arrived. The row's
    insert is admitted by the same SQL guard and audited by its trigger.
    """
    row = preview.row
    rows = CampaignMailTest.objects.filter(campaign_id=row.campaign_id)
    if rows.filter(state__in=["queued", "submitting"]).exists():
        raise TestPending("A campaign test is already pending.")
    if not acknowledge_unknown and rows.filter(state="delivery_unknown").exists():
        raise TestUncertain("A prior test may have arrived; acknowledge another send.")

    def admit(action, status):
        """Intake owns the same configuration/work lock through Task and journal."""
        return (
            action == "enqueue"
            and status.task_type == TASK_TYPE
            and status.domain_request_id == row.pk
            and live(row)
        )

    task = enqueue(
        task_type=TASK_TYPE,
        domain_request_id=row.pk,
        actor_id=actor.identity,
        correlation_id=current_correlation(),
        admit=admit,
        idempotency_key=row.pk,
    )
    row.task_id = task.run_id
    row.save(force_insert=True)
    return row


def request_edited(
    request, service, campaign_id, revision_id, text, *, acknowledge_unknown=False
):
    """Queue one test of unsaved email text, without saving it (#446).

    New and Edit scheduled email send the text of "Edit this schedule's
    email" as it is now. ``text`` is the cleaned ``subject``, ``html`` and
    ``text`` (``schedule_email``'s form, checked against the mail type of
    ``revision_id``, the saved email the edit started from). The test is the
    one Preview and test email sends (``prepare``: fictional sample, Testing
    recipient, SQL admission) with that text in place of the saved text, and
    takes the same limits and audit (``_queue``). There is no reviewed
    preview: the text is on the page, and each request is a new test, so a
    repeat is refused while the first is pending. Nothing is saved, and no
    Family code, link or credential is read or made.
    """
    if type(acknowledge_unknown) is not bool:
        raise ValueError("Invalid campaign test command.")
    with work_transaction():
        actor = principal(request, service)
        preview = prepare(request, service, campaign_id, revision_id, text=text)
        return _queue(actor, preview, acknowledge_unknown)
