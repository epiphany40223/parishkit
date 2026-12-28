"""Current-preview test-mail intake, independently journalled from live schedules."""

import hashlib
from dataclasses import dataclass
from uuid import UUID, uuid4, uuid5

from django.db import connection
from django.db.models import Exists, OuterRef, Q
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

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
from parishkit.stewardship.web.refusals import UserFacingMissing, load_preview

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
    # The invitations and reminders whose sample test counts for Go live,
    # or None when the campaign is not a Testing draft (#3227 D4).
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
            # Go live's sample test applies only to a Testing draft (#3227
            # D4); a paused Production campaign's test is for its delivery.
            go_live_templates=family_templates(version.canonical_document, campaign_id)
            if runtime.mode == "testing" and campaign.state == "draft"
            else None,
        )


def family_templates(document, campaign_id):
    """The invitations and reminders the campaign's schedules send, by revision.

    A sample test of one of these, after the last change, is the test Go live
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
    """The condition that a sample test was sent since the last Cancel go-live."""
    from parishkit.stewardship.campaigns.withdrawal_models import (
        ProductionWithdrawal,
    )

    return ~Exists(
        ProductionWithdrawal.objects.filter(
            confirmation__request__campaign_id=campaign_id,
            created_at__gte=OuterRef("created_at"),
        )
    )


def counting_tests(campaign_id, configuration_id, templates, fingerprint):
    """The sample tests that count for Go live (its readiness check, #3227).

    Only a test the mail service accepted counts: of an invitation or
    reminder in ``templates``, made with the current configuration and
    Google Workspace key, and sent since the last Cancel go-live. Preview and
    test email marks each test by it; every other reader asks
    ``counting_samples``. A query set; nothing is read here.
    """
    return CampaignMailTest.objects.filter(
        _since_cancel(campaign_id),
        campaign_id=campaign_id,
        configuration_id=configuration_id,
        template__record_id__in=templates,
        fingerprint=fingerprint,
        state="accepted",
    )


def counting_samples(version, campaign_id):
    """The sample tests that count while configuration ``version`` is applied.

    The one rule for "the sample test is done" (#4020): Go live's Check, the
    Campaign setup step and Home all ask here, so none says done while the
    Check would refuse. People on Users are part of the version, so adding a
    leader makes an earlier sample count no more, as any other change does.
    """
    document = version.canonical_document
    google = integration_records(document).get("google_workspace", {})
    return counting_tests(
        campaign_id,
        version.pk,
        family_templates(document, campaign_id),
        google.get("values", {}).get("credential_fingerprint"),
    )


def sample_standing(version, campaign_id):
    """How the campaign's sample test stands: "counts", "changed" or "never".

    "changed" means that the mail service accepted a sample of an invitation
    or reminder under an earlier configuration, and none counts now
    (``counting_samples``). One sent under this very configuration for an
    email no schedule sends leaves it at "never": nothing changed. So does
    one sent before the last Cancel go-live, whatever its configuration: the
    cancellation is why it counts no more. One query, since Home's query
    budget is fixed.
    """
    counts = (
        CampaignMailTest.objects.filter(
            _since_cancel(campaign_id),
            campaign_id=campaign_id,
            state="accepted",
            template__slot__in=("initial", "reminder"),
        )
        .annotate(
            counts=Exists(
                counting_samples(version, campaign_id).filter(pk=OuterRef("pk"))
            )
        )
        .filter(Q(counts=True) | ~Q(configuration_id=version.pk))
        .order_by("-counts")
        .values_list("counts", flat=True)
        .first()
    )
    return {True: "counts", False: "changed"}.get(counts, "never")


def recent_tests(campaign_id, row, templates=None):
    """The page's test list: pending and unknown flags and the 25 newest tests.

    ``row`` is the preview's ``CampaignMailTest``; a test is ``current`` when
    it used the same configuration and template. With ``templates`` (the
    preview's ``go_live_templates``, a Testing draft's), each test also says
    whether it ``counts`` for Go live and why not (``why``: ``changed`` when
    it was sent before the last change, ``other`` when no invitation or
    reminder sends its email), and ``done`` whether any test counts (#3227
    D4); otherwise ``done`` is None. The Preview and test email page reads
    this.
    """
    rows = CampaignMailTest.objects.filter(campaign_id=campaign_id)
    newest = rows.order_by("-created_at", "-id").values(
        "id",
        "state",
        "created_at",
        "configuration_id",
        "template_id",
        "template__record_id",
    )[:25]
    counting = set()
    if templates is not None:
        counting = set(
            counting_tests(
                campaign_id, row.configuration_id, templates, row.fingerprint
            ).values_list("id", flat=True)
        )
    items = []
    for test in newest:
        item = {
            "id": test["id"],
            "state": test["state"],
            "created_at": test["created_at"],
            "current": test["configuration_id"] == row.configuration_id
            and test["template_id"] == row.template_id,
            "counts": test["id"] in counting,
            "why": None,
        }
        if templates is not None and test["state"] == "accepted" and not item["counts"]:
            item["why"] = (
                "other"
                if str(test["template__record_id"]) not in templates
                and test["configuration_id"] == row.configuration_id
                else "changed"
            )
        items.append(item)
    return {
        "pending": rows.filter(state__in=["queued", "submitting"]).exists(),
        "unknown": rows.filter(state="delivery_unknown").exists(),
        "items": items,
        "done": bool(counting) if templates is not None else None,
    }


def _public_origin():
    """This deployment's public origin, the only host a sample banner may use."""
    from django.conf import settings

    return getattr(settings, "STEWARDSHIP_PUBLIC_ORIGIN", "") or ""


def _families_link(runtime, campaign, revision_id):
    """Offer chosen-Family tests within the same snapshot; never fail the sample.

    ``(url, reason)``: where Try it as real Families leads, or None when this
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
