"""Chosen-Family Testing sends: Admin intake of tickets, never rendering or keys.

An Administrator names up to ten real Families for one invitation or reminder
template. Each Family gets a ticket; the general worker later renders that
Family's real message with its own code and link, routed only to the
Testing recipient. Web reads eligibility and writes tickets; it never sees a
code, a link, rendered content or a recipient address.
"""

from dataclasses import dataclass, replace
from uuid import UUID, uuid4, uuid5

from django.db.models import Exists, F, OuterRef
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    FamilyCampaign,
    RehearsalEpoch,
)
from parishkit.stewardship.campaigns.link_tokens import links_current
from parishkit.stewardship.campaigns.models import (
    Campaign,
    CampaignWorkGate,
    ScheduleDefinition,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.delivery_metadata import (
    DUID_LONGEST,
    DUID_TEXT,
    family_duid,
)
from parishkit.stewardship.jobs.family_mail_models import (
    FAMILY_TEST_LIMIT,
    FamilyMailTest,
)
from parishkit.stewardship.jobs.family_mail_test_tasks import TASK_TYPE
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.storage import enqueue
from parishkit.stewardship.jobs.stuck_mail import shown_state
from parishkit.stewardship.observability import current_correlation
from parishkit.stewardship.source.snapshot_models import SourceCurrent
from parishkit.stewardship.source.snapshot_names import snapshot_family_names
from parishkit.stewardship.source.source_status import NAME_NOT_RECORDED
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.field_rules import SPACE
from parishkit.stewardship.web.refusals import UserFacingDenied, load_preview

from .admin_editing import editable_configuration, principal
from .campaign_mail import (
    counting_family_tests,
    email_label,
    email_labels,
    family_templates,
    recipient_digest,
    why_not,
)
from .content_models import ContentVersion
from .sessions import sign_in_instant

SALT = "stewardship-family-mail-test-v1"
BINDING_KEYS = frozenset(
    {"actor", "key", "campaign", "template", "digest", "epoch", "recipient", "families"}
)


@dataclass(frozen=True)
class FamilyChoice:
    """One requested DUID and whether it names a currently deliverable Family."""

    duid: int
    family_id: UUID | None
    reason: str
    # "Squyres, Tracy and Jeff", shown so the Admin recognizes each Family.
    # It is not part of the review binding: a renamed Family is the same one.
    name: str = ""

    @property
    def eligible(self):
        return self.reason == "eligible"


@dataclass(frozen=True)
class FamilyTestPreview:
    """The exact public inputs the Admin reviewed; confirmation must match them."""

    campaign: Campaign
    template: ContentVersion
    configuration: object
    request_key: UUID
    actor_id: UUID
    epoch_id: UUID | None
    families: tuple[FamilyChoice, ...]
    in_progress: int
    testing_recipient: str
    # A temporary gate (restore review, unreleased campaign work) refuses
    # confirmation for now without invalidating the review itself.
    held: bool = False
    # Whether the draft has its current Family links, which a test carries
    # (#205); its first ParishSoft refresh that promotes makes them.
    links_ready: bool = True

    @property
    def available(self):
        """How many more tests this campaign may have in progress right now."""
        return max(0, FAMILY_TEST_LIMIT - self.in_progress)

    def binding(self):
        """A changed configuration, epoch, recipient or Family list needs review.

        The token is signed, not encrypted, so it binds the Testing recipient
        by digest, never the address (as ``campaign_mail``'s sample does).
        """
        return {
            "actor": str(self.actor_id),
            "key": str(self.request_key),
            "campaign": str(self.campaign.pk),
            "template": str(self.template.record_id),
            "digest": f"{self.configuration.digest}:{self.campaign.readiness_revision}",
            "epoch": str(self.epoch_id) if self.epoch_id is not None else "",
            "recipient": recipient_digest(self.testing_recipient),
            "families": [str(choice.duid) for choice in self.families],
        }


# Why a list of DUIDs is refused when it has too many or one twice.
NOT_DISTINCT = "Enter up to ten distinct Family DUIDs."


def parse_family_duids(value):
    """Accept at most ten distinct exact DUIDs, whitespace-separated; never names.

    Try this email as real Families never shows the list: its page script
    (find-family-v1.js) keeps it as Families are added and removed, under
    the same rules (``duid_list_rules``: ``token``, ``space``, ``longest``,
    ``limit``). The shared case table (``family_test_duids``) runs through
    this parser only.
    """
    if type(value) is not str or len(value) > 400:
        raise ValueError("Enter up to ten Family DUIDs.")
    duids = [family_duid(token) for token in value.split()]
    if len(duids) > FAMILY_TEST_LIMIT or len(set(duids)) != len(duids):
        raise ValueError(NOT_DISTINCT)
    return tuple(duids)


def duid_list_rules():
    """The rules parse_family_duids applies, for the page script's own list.

    find-family-v1.js reads the list's DUIDs with them, to keep a Family off
    it twice or past the limit. ``space`` is what ``str.split`` splits at
    (Python's whitespace), as a class body both engines read.
    """
    return {
        "space": SPACE,
        "token": DUID_TEXT,
        "longest": DUID_LONGEST,
        "limit": FAMILY_TEST_LIMIT,
    }


def _choice(duid, row, population, current):
    """Explain why a DUID cannot be tested without exposing anything private."""
    if row is None:
        return FamilyChoice(duid, None, "unknown")
    if not row.active or not row.portal_eligible:
        return FamilyChoice(duid, row.pk, "ineligible")
    if not row.email_eligible or not row.email_deliverable:
        return FamilyChoice(duid, row.pk, "undeliverable")
    if (
        population is None
        or population.population_dirty
        or current is None
        or population.source_snapshot_id != current.snapshot_id
        or population.source_generation != current.generation
        or row.source_generation != current.generation
    ):
        return FamilyChoice(duid, row.pk, "stale_source")
    return FamilyChoice(duid, row.pk, "eligible")


# Each ``_choice`` reason in a campaign leader's words, never the system's
# (no "eligible", no "source reconciliation"): "Ready", else why a Family
# can't be tried, completing "Can't be tried: …" in the Add a Family results
# (#3227 D8) and drawn under a chosen row's "Can't be tried" badge. An
# undeliverable Family's reason says why it matters although the test goes
# to the Testing recipient: in the real campaign it gets no email.
REASON_LABELS = {
    "eligible": _("Ready"),
    "unknown": _("not part of this campaign"),
    "ineligible": _("left out of this campaign"),
    "undeliverable": _(
        "ParishSoft has no email address for this Family, so it gets no campaign email"
    ),
    "stale_source": _("waiting for the next ParishSoft update"),
}


def pick_reasons(campaign_id, duids):
    """Why each found Family can't be tried, or None if it can (#3227 D8).

    Try this email as real Families' Add a Family search (find_family with
    ``pick=1``) offers Add only to a Family that can be tried now, and says
    "Can't be tried: …" for the rest, so an ineligible Family is never
    chosen. It reads what ``prepare`` reads (the campaign's population, the
    current source and the Families' campaign records) in three queries,
    however many Families are asked for: the search's at most eight, or a
    page of the Campaign Family directory (``link_email_reasons``). Send
    rechecks all of it. Returns each DUID's ``REASON_LABELS`` words, None
    for a Family that is ready.
    """
    population = CampaignCredentialState.objects.filter(campaign_id=campaign_id).first()
    current = SourceCurrent.objects.filter(singleton=True).first()
    rows = {
        row.family_duid: row
        for row in FamilyCampaign.objects.filter(
            campaign_id=campaign_id, family_duid__in=duids
        )
    }
    reasons = {
        duid: _choice(duid, rows.get(duid), population, current).reason
        for duid in duids
    }
    return {
        duid: None if reason == "eligible" else REASON_LABELS[reason]
        for duid, reason in reasons.items()
    }


def _family_names(current, duids):
    """Name each requested Family from the current snapshot, in two queries.

    Uses the Family codes directory's rule (surname, then active heads). A
    DUID missing from the snapshot gets no name; a blank surname reads "Name
    not recorded in ParishSoft" (#1216).
    """
    if current is None:
        return {}
    return snapshot_family_names(current.snapshot_id, duids, NAME_NOT_RECORDED)


def _template_in_schedule(campaign_id, revision_id):
    """Only a template a current invitation/reminder schedule really uses."""
    return ScheduleDefinition.objects.filter(
        campaign_id=campaign_id,
        kind__in=("initial", "reminder"),
        current_revision__values__template_version=str(revision_id),
    ).exists()


def families_link(runtime, campaign, revision_id):
    """Where Preview and test email offers chosen-Family tests, if at all."""
    if (
        runtime.mode != "testing"
        or campaign.state != "draft"
        or runtime.current_campaign_id != campaign.pk
        or not _template_in_schedule(campaign.pk, revision_id)
    ):
        return None
    return reverse("admin:campaign_mail_families", args=[revision_id])


# Why no chosen-Family test can be sent for now: the page's Send reason
# (campaign_family_test_views._unavailable) and Preview and test email's
# reason beside Choose Families (#3227 D5) say the same.
NO_REHEARSAL = _(
    "The site is still getting this campaign ready for tests. That happens by "
    "itself, a few minutes after its ParishSoft data is loaded, unless the "
    "campaign's dates have passed."
)
NO_LINKS = _(
    "This campaign's Family links are not made yet, so no Family test "
    "can be sent. A full ParishSoft refresh makes them."
)
GO_LIVE_RUNNING = _(
    "Go-live is in progress, so no Family test can be sent. To send one, stop "
    "go-live on the Go live page first, and wait until it has stopped."
)
WORK_HELD = _("Campaign work is in progress, so no test can be sent until it finishes.")


def families_offer(runtime, campaign, revision_id, *, rehearsal=None):
    """``(url, reason)`` for Preview and test email's Send yourself a test.

    ``url`` is ``families_link``'s: None when this email can never be tried
    as real Families, and the page then says how to see it (#4168). ``reason``
    says why no Family test can be sent for now (no rehearsal yet, go-live
    running, Family links not made), so the panel shows Choose Families
    unavailable with it (UI-R-013); None when one can. The page that
    sends rechecks all of it. ``rehearsal`` is a page's shared reading of
    the rehearsal (``assisted_entry.one_rehearsal_reading``).
    """
    from . import assisted_entry

    url = families_link(runtime, campaign, revision_id)
    if url is None:
        return None, None
    # The rehearsal as the send reads it: active, with the go-live gate
    # open. While go-live runs the scheduler makes none (#3170).
    refusal = (rehearsal or assisted_entry.rehearsal_refusal)(campaign.pk)
    if refusal is not None:
        running = refusal == assisted_entry.Refusal(
            assisted_entry.StaffEntryRefusal.OTHER
        )
        return url, GO_LIVE_RUNNING if running else NO_REHEARSAL
    if not links_current(campaign):
        return url, NO_LINKS
    return url, None


def chosen_family_test_url(runtime, campaign):
    """The chosen-Family test send for the campaign's invitation, if offered.

    The Testing way to try the form is such a send to the Testing recipient,
    so the campaign page and the Family directory's Testing note link here.
    None outside Testing or before an invitation schedule names its email.
    """
    if runtime.mode != "testing" or campaign is None:
        return None
    revision = invitation_revision(campaign.pk)
    if revision is None:
        return None
    return families_link(runtime, campaign, revision)


def invitation_revision(campaign_id):
    """The email the campaign's invitation schedule sends, or None without one.

    A deleted schedule keeps its row, with no current revision, so only the
    one in use is read.
    """
    revision = (
        ScheduleDefinition.objects.filter(
            campaign_id=campaign_id, kind="initial", current_revision__isnull=False
        )
        .values_list("current_revision__values__template_version", flat=True)
        .first()
    )
    return UUID(revision) if revision else None


def link_email_reasons(system, campaign, duids, *, rehearsal=None):
    """Why Send to the Testing recipient can't be used, by Family DUID (#3235).

    None when the action is not offered at all: outside the current Testing
    draft, or while no schedule sends an invitation (UI-R-032). Otherwise
    each DUID's reason in words, or None for a Family whose invitation can
    be sent now (UI-R-013): the campaign's own reason (``families_offer``'s,
    or campaign work in progress) for every Family, else the Family's
    (``pick_reasons``). These are the reasons Try this email as real
    Families gives, and the send rechecks all of them. The allowance is left
    to the review dialog, since it passes within minutes and a page that
    does not update itself would keep saying it. ``rehearsal`` is
    ``families_offer``'s.
    """
    # The mode first, so a page in Production makes no query for this.
    if campaign is None or system.mode != "testing":
        return None
    revision = invitation_revision(campaign.pk)
    if revision is None:
        return None
    url, reason = families_offer(system, campaign, revision, rehearsal=rehearsal)
    if url is None:
        return None
    if reason is None and _work_held(system, campaign):
        reason = WORK_HELD
    if reason is not None:
        return dict.fromkeys(duids, reason)
    return {
        duid: None if why is None else _("Can't be sent: %(reason)s.") % {"reason": why}
        for duid, why in pick_reasons(campaign.pk, duids).items()
    }


def _work_held(runtime, campaign):
    """Whether a restore review or unreleased campaign work holds every test."""
    return (
        runtime.restore_review_required
        or CampaignWorkGate.objects.filter(campaign=campaign)
        .exclude(state="released")
        .exists()
    )


def in_progress_count(campaign_id):
    """Queued tickets plus prepared messages not yet settled by the provider."""
    return FamilyMailTest.objects.filter(
        campaign_id=campaign_id, state="queued"
    ).count() + (
        OutboxMessage.objects.filter(campaign_id=campaign_id, purpose="family_test")
        .exclude(state__in=("delivered", "permanent_failure", "cancelled"))
        .count()
    )


def _require_testing_draft(runtime, campaign):
    """Refuse (403) unless ``campaign`` is the current draft in Testing mode.

    Said in words: a page left open across go-live still offers the send
    (#3235), and its reader is refused for the campaign's state, not for a
    role they lack.
    """
    if (
        runtime.mode != "testing"
        or campaign.state != "draft"
        or runtime.current_campaign_id != campaign.pk
    ):
        raise UserFacingDenied(
            _(
                "Family tests can be sent only while the campaign is a "
                "draft in Testing mode."
            )
        )


def prepare(request, service, campaign_id, revision_id, duids=(), *, request_key=None):
    """Resolve the chosen DUIDs against current eligibility; no send, no content.

    The preview is only intent. Confirmation repeats every check here under the
    work lock, and the SQL ticket guard repeats them once more.
    """
    if any(not isinstance(value, UUID) for value in (campaign_id, revision_id)):
        raise ValueError("An exact campaign and email revision are required.")
    key = request_key if request_key is not None else uuid4()
    if not isinstance(key, UUID):
        raise ValueError("An exact request identity is required.")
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
        _require_testing_draft(runtime, campaign)
        if not _template_in_schedule(campaign_id, revision_id):
            raise LookupError("This email is not used by a current schedule.")
        population = CampaignCredentialState.objects.filter(campaign=campaign).first()
        epoch = None
        if population is not None and not population.go_live_gate:
            epoch = RehearsalEpoch.objects.filter(
                pk=population.rehearsal_epoch_id, campaign=campaign, state="active"
            ).first()
        current = SourceCurrent.objects.filter(singleton=True).first()
        rows = {
            row.family_duid: row
            for row in FamilyCampaign.objects.filter(
                campaign=campaign, family_duid__in=duids
            )
        }
        names = _family_names(current, duids)
        return FamilyTestPreview(
            campaign=campaign,
            template=template,
            configuration=version,
            request_key=key,
            actor_id=actor.identity,
            epoch_id=None if epoch is None else epoch.pk,
            families=tuple(
                replace(
                    _choice(duid, rows.get(duid), population, current),
                    name=names.get(duid, ""),
                )
                for duid in duids
            ),
            in_progress=in_progress_count(campaign_id),
            testing_recipient=runtime.testing_recipient,
            links_ready=links_current(campaign),
            held=_work_held(runtime, campaign),
        )


def _binding(preview_token):
    """Reject a malformed or expired signed preview before touching the database."""
    if type(preview_token) is not str or len(preview_token) > 4096:
        raise ValueError("Invalid Family test command.")
    binding = load_preview(preview_token, salt=SALT)
    if (
        type(binding) is not dict
        or set(binding) != BINDING_KEYS
        or any(type(binding[key]) is not str for key in BINDING_KEYS - {"families"})
        or type(binding["families"]) is not list
        or not binding["families"]
        or any(type(value) is not str for value in binding["families"])
    ):
        raise ValueError("Invalid Family test preview.")
    return binding


def _enqueue(actor_id, ticket_id):
    """Allocate the worker task whose exact identity the SQL ticket guard checks."""

    def admit(action, status):
        return (
            action == "enqueue"
            and status.task_type == TASK_TYPE
            and status.domain_request_id == ticket_id
        )

    return enqueue(
        task_type=TASK_TYPE,
        domain_request_id=ticket_id,
        actor_id=actor_id,
        correlation_id=current_correlation(),
        admit=admit,
        idempotency_key=ticket_id,
    )


def request_tests(request, service, campaign_id, revision_id, *, preview_token):
    """Persist one reviewed request as one ticket per Family, or replay it.

    Confirmation needs a live signed-in session and a signed review that binds
    the request to its Families, the Testing recipient and the email; no
    separate acknowledgement is asked for (#3227). Retries within the preview
    lifetime return the original tickets; nothing is sent twice.
    """
    binding = _binding(preview_token)
    with work_transaction():
        actor = principal(request, service)
        if binding["actor"] != str(actor.identity) or binding["campaign"] != str(
            campaign_id
        ):
            raise PermissionError("Family test preview belongs to another scope.")
        if binding["template"] != str(revision_id):
            raise PermissionError("Family test preview names another email.")
        key = UUID(binding["key"])
        previous = list(
            FamilyMailTest.objects.filter(
                requested_by_id=actor.identity, request_key=key
            ).order_by("sequence")
        )
        if previous:
            if any(
                row.campaign_id != campaign_id or row.template.record_id != revision_id
                for row in previous
            ):
                raise PermissionError("Family test replay scope differs.")
            return previous
        preview = prepare(
            request,
            service,
            campaign_id,
            revision_id,
            parse_family_duids(" ".join(binding["families"])),
            request_key=key,
        )
        if preview.binding() != binding:
            raise StaleRecordError("Review a fresh Family test preview.")
        if preview.epoch_id is None:
            raise StaleRecordError("The campaign's Testing rehearsal has not started.")
        if not preview.links_ready:
            raise StaleRecordError("The campaign's Family links are not made yet.")
        if preview.held:
            raise StaleRecordError("Campaign work is in progress; try again later.")
        if any(not choice.eligible for choice in preview.families):
            raise StaleRecordError("A chosen Family can no longer be tested.")
        if len(preview.families) > preview.available:
            raise StaleRecordError("Too many Family tests are in progress.")
        reauthenticated_at = sign_in_instant(request)
        rows = []
        for sequence, choice in enumerate(preview.families, start=1):
            ticket_id = uuid5(
                campaign_id,
                f"family-mail-test:{actor.identity}:{key}:{sequence}",
            )
            task = _enqueue(actor.identity, ticket_id)
            row = FamilyMailTest(
                id=ticket_id,
                campaign=preview.campaign,
                configuration=preview.configuration,
                template=preview.template,
                requested_by_id=actor.identity,
                request_key=key,
                sequence=sequence,
                reauthenticated_at=reauthenticated_at,
                rehearsal_epoch_id=preview.epoch_id,
                task_id=task.run_id,
                family_id=choice.family_id,
                actor_id=actor.identity,
            )
            row.save(force_insert=True)
            rows.append(row)
        return rows


def request_family_link(request, service, campaign_id, *, preview_token):
    """Send to the Testing recipient's confirmation: one Family's ticket (#3235).

    ``request_tests`` itself, for a signed review of exactly one Family,
    with the email the review names. Everything the send checks, and the
    replay of a review already confirmed, is ``request_tests``'s. Production
    is refused first, so a review already confirmed is refused there too,
    rather than answered as if a test were still on its way. A one-Family
    review made by Try this email as real Families is accepted as well: it
    is the same send, by the same Administrator, to the same address.
    """
    binding = _binding(preview_token)
    if len(binding["families"]) != 1:
        raise ValueError("This action sends one Family's email.")
    _require_testing_draft(
        editable_configuration(service), Campaign.objects.get(pk=campaign_id)
    )
    [ticket] = request_tests(
        request,
        service,
        campaign_id,
        UUID(binding["template"]),
        preview_token=preview_token,
    )
    return ticket


def _behind_unknown(campaign_id, messages):
    """Which waiting tests sit behind another Testing email marked not sure.

    Dispatch holds a test while any other Testing email to the same Family is
    ``delivery_unknown`` (``family_test_disposition``). Nothing settles that
    by itself, so the page says so instead of only "Still sending" (#382 L6).
    A ``submitting`` sibling is not named: it settles within minutes. A test
    that failed before it was sent (shown as ``stuck``) waits for nothing.
    """
    waiting = {
        message["family_id"]
        for message in messages.values()
        if message["shown"] in {"pending", "retry_wait"}
    }
    if not waiting:
        return set()
    return set(
        OutboxMessage.objects.filter(
            campaign_id=campaign_id,
            mode="testing",
            family_id__in=waiting,
            state="delivery_unknown",
        ).values_list("family_id", flat=True)
    )


def recent_tickets(campaign_id, version, *, limit=25):
    """Status rows for the page: sequence, states, and the Family's DUID and name.

    A queued ticket still names its Family; a prepared one is followed through
    its outbox message, which keeps the Family until Testing cleanup. A
    waiting message also says whether it is held behind an uncertain email.
    A test whose preparation or delivery failed for good reads as failed, not
    by its stored state (#3741): its message's shown state is ``stuck``
    (``jobs.stuck_mail``), or its queued ticket's task failed, which the
    scheduler's sweep (``recover_pending``) then records. Both are read in
    the queries the page already makes.
    Each row names its Family as the review does (``_family_names``), so the
    page lists Families by name rather than by DUID (#3227); a Family the
    current source no longer has gets no name (the page then says "Not in
    ParishSoft", as every Admin table does). A test that no longer keeps its Family
    (its email deleted by Testing cleanup, or settled before one was made) has no
    ``duid`` either, and the page says only "A Family's test" (#4186).
    Each also says whether it ``counts`` for Go live while ``version`` is
    applied, and, once delivered, ``why`` not (``campaign_mail.why_not``), as
    ``campaign_mail.recent_tests`` says of the sample tests (#4168). ``email`` is the
    email it tried (``campaign_mail.email_label``), and ``applied`` whether that was
    under ``version``.
    """
    labels = email_labels(version.canonical_document, campaign_id)
    templates = family_templates(version.canonical_document, campaign_id)
    rows = list(
        FamilyMailTest.objects.filter(campaign_id=campaign_id)
        .annotate(
            task_state=F("task__state"),
            record_id=F("template__record_id"),
            slot=F("template__slot"),
            counts=Exists(
                counting_family_tests(version, campaign_id).filter(pk=OuterRef("pk"))
            ),
        )
        .order_by("-created_at", "-sequence", "-id")
        .only(
            "id",
            "created_at",
            "sequence",
            "state",
            "family_id",
            "outbox_id",
            "request_key",
            "configuration_id",
        )[:limit]
    )
    messages = {
        message["id"]: message
        for message in OutboxMessage.objects.filter(
            pk__in=[row.outbox_id for row in rows if row.outbox_id is not None]
        )
        .annotate(shown=shown_state())
        .values("id", "shown", "family_id")
    }
    behind = _behind_unknown(campaign_id, messages)
    duids = dict(
        FamilyCampaign.objects.filter(
            pk__in={
                *(row.family_id for row in rows if row.family_id is not None),
                *(message["family_id"] for message in messages.values()),
            }
        ).values_list("id", "family_duid")
    )
    names = (
        _family_names(
            SourceCurrent.objects.filter(singleton=True).first(), set(duids.values())
        )
        if duids
        else {}
    )
    items = []
    for row in rows:
        message = messages.get(row.outbox_id)
        family_id = row.family_id if message is None else message["family_id"]
        failed = row.state == "queued" and row.task_state == "failed"
        items.append(
            {
                "id": row.pk,
                "created_at": row.created_at,
                "request_key": row.request_key,
                "sequence": row.sequence,
                "state": "failed" if failed else row.state,
                "message_state": None if message is None else message["shown"],
                "behind_unknown": message is not None
                and message["shown"] in {"pending", "retry_wait"}
                and family_id in behind,
                "duid": duids.get(family_id),
                "name": names.get(duids.get(family_id), ""),
                "email": email_label(labels, row.record_id, row.slot),
                "applied": row.configuration_id == version.pk,
                "counts": row.counts,
                "why": None
                if row.counts or message is None or message["shown"] != "delivered"
                else why_not(
                    {
                        "template__record_id": row.record_id,
                        "configuration_id": row.configuration_id,
                    },
                    templates,
                    version.pk,
                ),
            }
        )
    return items
