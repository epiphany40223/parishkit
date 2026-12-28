"""One local final-submit transaction, with no provider or queue I/O inside it."""

from dataclasses import dataclass
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.db.models import F, Max

from parishkit.stewardship.accounts.assisted_entry import entered_by
from parishkit.stewardship.accounts.sessions import database_now, revoke_family_sessions
from parishkit.stewardship.audit.models import AuditContext, AuditEvent
from parishkit.stewardship.audit.schemas import ContextKind, sanitize
from parishkit.stewardship.campaigns.active_roles import inactive_keys
from parishkit.stewardship.campaigns.configuration import MINISTRY_INACTIVE_ROLES
from parishkit.stewardship.campaigns.family_pages import boxes_off, questions
from parishkit.stewardship.campaigns.models import (
    CampaignConfiguration,
    CampaignControlChange,
)
from parishkit.stewardship.campaigns.runtime import _now
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.reports.demand import request_rebuild
from parishkit.stewardship.reports.inputs import FactInputs
from parishkit.stewardship.reports.pledge_refresh import answered_pledge
from parishkit.stewardship.source.pins import pin_snapshot

from .answers import InvalidAnswers, ticked_boxes, validate_answers
from .baselines import (
    FamilyAdmissionDenied,
    FormBaseline,
    _pin_admission,
    admitted_family,
    cancel_session_baselines,
    end_baseline,
    issue_baseline,
)
from .card_answers import ministry_people, validate_card_answers, with_unseen
from .effective import effective_household
from .followup import derive_additional_information
from .inputs import FORM_SCHEMA
from .ministry import other_household
from .ministry_requests import change_ministry_requests
from .models import Submission
from .presentation import form_presentation
from .proposals import derive_proposals
from .receipts import create_submission_receipt, receipt_sender
from .reviewed import carried_mailing, entered_members, typed_single_spaced
from .source_inputs import load_ministry_inputs
from .stale import as_sent, check_page, rebased, with_page_values
from .validation import validate_baseline


@dataclass(frozen=True)
class SubmissionResult:
    """Either an accepted immutable response or, refused, the current form.

    ``confirmation`` is the From of the confirmation email an accepted
    response queued (``receipt_sender``), or None when none is sent.
    ``ministry_refusal`` is the error that kept its Ministry changes out
    (``change_ministry_requests``), or None: the caller records it. ``notes``
    is what a Submit put onto a newer form could not keep
    (``stale.Rebased.notes``, #3371), one line each, for the Thank You page.
    """

    submission: Submission | None = None
    refreshed: FormBaseline | None = None
    confirmation: dict | None = None
    ministry_refusal: Exception | None = None
    notes: tuple[str, ...] = ()


def _live_effects(submission, *, campaign, configuration, family):
    """Advance live-only pointers and request derived facts in the same commit."""
    type(family).objects.filter(pk=family.pk).update(
        first_live_submission_id=family.first_live_submission_id or submission.pk,
        effective_submission_id=submission.pk,
        version=F("version") + 1,
    )
    if campaign.first_live_submission_at is None:
        # The existing control ledger owns this write-once campaign marker.
        # Its public wrapper owns a top-level transaction; this composing owner
        # has already taken its same admission locks and verified the evidence.
        CampaignControlChange.objects.create(
            campaign=campaign,
            request_id=uuid4(),
            action="first_submission",
            expected_version=campaign.version,
            expected_runtime_version=configuration.version,
            actor_id=family.pk,
            evidence_id=submission.pk,
            occurred_at=submission.submitted_at,
        )
    for population in ("historical", "current"):
        request_rebuild(
            FactInputs(
                campaign.pk,
                population,
                submission.validation_source_id,
                submission.campaign_sequence,
                campaign.active_configuration_id,
                submission.submitted_on,
                review_watermark=0,
            ),
            admit=lambda action, inputs: (
                action == "request" and inputs.campaign_id == campaign.pk
            ),
            # The Family portal reads no pledge review (#2202): the demand
            # keeps its watermark, which the scheduler advances.
            keep_review_watermark=True,
            through_today=True,
        )


def _asked_members(payload):
    """The Members whose Ministries a Submit answers for; malformed answers have
    none, and ``stale.rebased`` refuses them."""
    try:
        return frozenset(payload["ministries"]["members"])
    except (KeyError, TypeError):
        return frozenset()


def _page_rosters(opened, campaign):
    """Each Member's Ministries now, by the roles that counted on the open form.

    ``opened`` is that form's validation. Only the roles are the page's: the
    Ministries offered and the ParishSoft data are the current ones, so what
    differs from the current form is the setting's doing alone (#3771). None if
    the same roles count now, or if the form doesn't ask about Ministries.
    """
    if opened.current.ministries is None:
        return None
    now = campaign.active_configuration.values
    then = CampaignConfiguration.objects.get(
        configuration_id=opened.baseline.configuration_id, record_id=campaign.pk
    ).values
    if inactive_keys(then) == inactive_keys(now):
        return None
    inputs = load_ministry_inputs(
        opened.validation_snapshot_id,
        [str(member) for member in opened.current.member_duids],
        configuration=now
        | {MINISTRY_INACTIVE_ROLES: then.get(MINISTRY_INACTIVE_ROLES)},
    )
    return {str(member): duids for member, duids in inputs.memberships}


def _refused(request, service, unseen):
    """Nothing is saved: the current form for the page, in place of ``unseen``.

    ``unseen`` is the form a stale Submit was put onto, which nobody saw. It
    ends as replaced, as the page's own form already has; another tab's form
    in the session stays open (``issue_baseline``).
    """
    current = issue_baseline(request, service)
    end_baseline(unseen.baseline, state="replaced")
    return SubmissionResult(refreshed=current)


def submit_family(request, service, *, baseline_id, payload, card_answers=None):
    """Check current admission/relevant versions, then commit all final effects.

    A form that is out of date (``validation.BaselineValidation.stale``) is put
    onto the current form and accepted (``stale.rebased``, #3371): the last page
    submitted wins, and a parish record it left alone keeps the newer value.
    Only when that leaves something the page cannot answer (below) is
    nothing saved: the result then carries the current form, which the page
    shows instead. Exceptions roll back the response, pointers, proposals,
    follow-up, audit, pins, receipt intent and fact demand together. Replays
    cannot reuse a submitted baseline. One refusal does not: the Ministry
    request guard's, which leaves out the Ministry changes alone
    (``SubmissionResult.ministry_refusal``, #3307).
    ``card_answers`` is how the household's card (#3376) and each Member's
    (#3319) were answered, or None from a form opened before the browser sent them.
    """
    with work_transaction():
        configuration, campaign, family, session = admitted_family(request, service)

        def validate(identifier, sent):
            """The baseline's check, with whom a form without the census has now.

            ``sent`` is the Submit's answers. Returns the check, that household
            (None with the census) and whether the form is out of date.
            """
            checked = validate_baseline(
                identifier, family=family, session=session, campaign=campaign
            )
            # Without the census, whom the form has depends on Staff's marks,
            # which are not among the inputs the check compares (#3336).
            household = (
                None
                if "census" in checked.current.modules
                else effective_household(
                    checked.current.member_duids, checked.prior_submission
                )
            )
            stale = checked.stale or bool(
                household
                and other_household(sent, checked.current.ministries, household)
            )
            return checked, household, stale

        off = boxes_off(campaign.active_configuration.values)
        validated, household, stale = validate(baseline_id, payload)
        sent, refreshed, onto = payload, None, None
        if stale:
            # The form the Family would get now (it keeps the open one's
            # untouched items' shown values, #1705, "Reviewed form
            # concurrency"), and the answers put onto it.
            opened = validated
            shown = form_presentation(
                FormBaseline(opened.baseline, opened.reviewed),
                as_drawn=True,
                answered=_asked_members(payload),
            )
            check_page(payload, shown)
            refreshed = issue_baseline(request, service, replacing=opened, sent=payload)
            if off & ticked_boxes(payload):
                # Testing switched the box off meanwhile (#1063). What the Family
                # said with it, such as no pledge, is no answer to this form.
                return _refused(request, service, refreshed)
            current = form_presentation(refreshed, earlier_boxes=False)
            new_members = [person["id"] for person in shown["proposed_members"]]
            onto = rebased(
                payload,
                shown,
                current,
                card_answers=card_answers,
                entered=frozenset(entered_members(family, new_members)),
                rosters=_page_rosters(opened, campaign),
            )
            payload, card_answers = onto.answers, onto.card_answers
            validated, household, stale = validate(refreshed.baseline.pk, payload)
            if stale:
                # Not expected: the fresh form is current. Refuse, not loop.
                return _refused(request, service, refreshed)
        census = "census" in validated.current.modules
        # The Members that page did not have, and everybody whose Ministries it did
        # not ask about: also a Member it had as moved or deceased (#3490).
        unasked = not_asked = frozenset()
        if onto:
            unasked = frozenset(payload["members"]) - set(sent["members"])
            not_asked = ministry_people(payload) - ministry_people(sent)

        def complete(payload, held=frozenset()):
            """The whole answers, validated (``answers.validate_answers``)."""
            return validate_answers(
                payload,
                validated.current,
                additional_enabled=campaign.active_configuration.values[
                    "additional_information"
                ],
                today=_now()
                .astimezone(ZoneInfo(campaign.active_configuration.timezone))
                .date(),
                retained_terminal_members=household.terminal_members
                if household
                else frozenset(),
                held=held,
                unasked=frozenset(payload["members"]) - set(sent["members"])
                if onto
                else frozenset(),
                boxes_off=off,
                questions=questions(campaign.active_configuration.values),
            )

        try:
            try:
                answers = complete(payload)
            except InvalidAnswers as error:
                # A record the Family left alone, with a newer value that no page
                # would send (#3371): it never refuses the Submit, if the page
                # or ParishSoft has a value the response can hold.
                held = onto and {
                    path
                    for path in error.fields
                    if not as_sent(path, sent, payload, shown)
                }
                if not held:
                    raise
                payload = with_page_values(held, sent, payload)
                answers = complete(payload, held)
            if census:
                answers = typed_single_spaced(answers, validated)
                # The form does not ask for a mailing address, and the stored
                # response must have one (#3274).
                answers["family"] |= carried_mailing(
                    validated, answers["family"]["home_address"]
                )
            cards = validate_card_answers(card_answers, answers)
        except InvalidAnswers as error:
            if onto is None or all(
                as_sent(path, sent, payload, shown) for path in error.fields
            ):
                # The page's own answers: it shows the errors at their fields,
                # and its form stays open, as this rolls the fresh one back.
                raise
            # Something the page never had needs an answer (a question that
            # Testing turned on, or the first way to give, say): nothing is
            # saved, and the page shows the current form (#3371).
            return _refused(request, service, refreshed)
        mode = "test" if session.mode == "testing" else "live"
        sequence = (
            Submission.objects.filter(campaign=campaign, mode=mode).aggregate(
                last=Max("campaign_sequence")
            )["last"]
            or 0
        )
        prior = validated.prior_submission
        # Prior answers are epoch-scoped; uniqueness is Family/mode-scoped.
        # Invalidated rehearsal rows may still await bounded asynchronous cleanup.
        family_version = (
            Submission.objects.filter(family=family, mode=mode).aggregate(
                last=Max("family_version")
            )["last"]
            or 0
        )
        now = _now()
        # Admitted just before the campaign's end and stored just after it: the
        # insert guard would refuse it as an internal error, so say why (#3732).
        if request.family_ends_at is not None and now >= request.family_ends_at:
            raise FamilyAdmissionDenied("The campaign has closed.")
        financial = "financial" in answers
        submission = Submission.objects.create(
            family=family,
            campaign=campaign,
            campaign_sequence=sequence + 1,
            baseline=validated.baseline,
            reviewed_source_id=validated.baseline.source_id,
            validation_source_id=validated.validation_snapshot_id,
            configuration=configuration.active_configuration,
            prior_submission=prior,
            mode=mode,
            rehearsal_epoch_id=session.rehearsal_epoch_id,
            family_version=family_version + 1,
            submitted_at=now,
            submitted_on=now.astimezone(
                ZoneInfo(campaign.active_configuration.timezone)
            ).date(),
            form_schema=FORM_SCHEMA,
            answers=answers,
            annual_pledge=Decimal(answers["financial"]["annual_pledge"])
            if financial
            else None,
            # ParishSoft's upcoming-year pledge the Family answered against
            # (the financial stream's A, #1753), from the snapshot this
            # submit validates against, or None when its giving read is
            # unproven: never a reason to refuse the submit.
            upcoming_pledge=answered_pledge(
                validated.validation_snapshot_id, campaign.pk, family.family_duid
            )
            if financial
            else None,
            actor_id=family.pk,
            # Staff entered it for the Family through Open form (#529).
            entered_by_id=entered_by(request, session),
            # What the form showed (#1705), copied unchanged from the locked
            # baseline so the response keeps it after the baseline is gone.
            reviewed_view=validated.baseline.reviewed_view,
            shown_items=validated.baseline.shown_items,
            card_answers=with_unseen(cards, answers, unasked, not_asked, prior),
        )
        submission.refresh_from_db(fields=["submitted_at", "submitted_on"])
        for source_id in sorted(
            {submission.reviewed_source_id, submission.validation_source_id}
        ):
            pin_snapshot(
                source_id,
                parent_kind="submission",
                parent_id=submission.pk,
                admit=_pin_admission,
            )
        derive_proposals(submission, validated)
        unsaved = change_ministry_requests(submission, validated)
        derive_additional_information(submission, prior)
        receipt = create_submission_receipt(submission, family=family)
        AuditEvent.objects.create(
            event_type="family_submission"
            if mode == "live"
            else "family_test_submission",
            subject_id=submission.pk if mode == "live" else None,
            actor_id=family.pk if mode == "live" else None,
        )
        if receipt.disposition == "no_deliverable_recipient":
            event = AuditEvent.objects.create(
                event_type="submission_receipt_skipped",
                subject_id=receipt.pk if mode == "live" else None,
            )
            AuditContext.objects.create(
                event=event,
                actor_kind="system",
                schema=ContextKind.EMAIL.value,
                context=sanitize(
                    ContextKind.EMAIL,
                    {"reason": "no_deliverable_recipient", "recipient_count": 0},
                ),
            )
        if mode == "live":
            _live_effects(
                submission,
                campaign=campaign,
                configuration=configuration,
                family=family,
            )
        end_baseline(validated.baseline, state="submitted")
        cancel_session_baselines([session.pk])
        revoke_family_sessions([session], now=database_now())
        return SubmissionResult(
            submission=submission,
            confirmation=receipt_sender(
                receipt,
                configuration.active_configuration_id,
                held=campaign.delivery_paused,
            ),
            ministry_refusal=unsaved,
            notes=onto.notes if onto else (),
        )
