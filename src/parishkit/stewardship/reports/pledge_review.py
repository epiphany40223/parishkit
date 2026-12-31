"""The financial stream on the review pipeline: Pledges (#1686).

Each Family's current pledge answer is one item ([review pipeline spec,
"Financial stream"](docs/specs/stewardship/review-pipeline/spec.md)). Its
history is ``PledgeReview`` (one immutable row per decision), and its stage
is derived from its latest row and its latest refresh check by the SQL
selection ``stewardship_pledge_stages_v2`` (frozen migration 0238, over its
``stewardship_pledge_review_states_v2``, both as 0302 has them), of live pledges
or of one Testing
rehearsal's (#3151), which the page, the counts and the row guard all read,
so none of them can disagree about whether a Family's new answer reopened
its pledge or a refresh Confirmed it or found a Conflict.

- ``read_items`` reads that selection with each item's latest row;
  ``placement`` maps an item onto the pipeline (``financial_placement``),
  with its latest refresh check (``pledge_refresh``, #1704, #1747), which
  may make it Confirmed, a Conflict or Entered incorrectly.
- ``edited_value`` checks an Edit's annual pledge and frequency, and
  ``edited_shares`` its share methods (#2177), as the Family form checks
  them.
- ``PledgeDecisions`` is the stream's ``DecisionService``: Accept, Edit,
  Ignore, Back to review and Entered by hand, one item or in bulk (all or
  none), in the writers' order, each with its audit event.

What a reader is offered never decides what is allowed: the service checks
the role, the version and the stage again under the lock, and the guard
checks them once more in SQL.
"""

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID, uuid5

from django.db import IntegrityError, connection
from django.db.models import F, Func, JSONField

from parishkit.stewardship.accounts.policy import Capability, allows, current_principal
from parishkit.stewardship.audit.schemas import Action as AuditAction
from parishkit.stewardship.audit.schemas import ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.observability import bound_correlation, correlation
from parishkit.stewardship.pipeline import (
    ROLES,
    Action,
    NoteRequired,
    Stage,
    Stream,
    allowed_actions,
    financial_placement,
    undo_needs_note,
    undo_stage,
)
from parishkit.stewardship.responses.financial import (
    FREQUENCIES,
    InvalidFinancialAnswers,
    pledge_amount,
    pledge_error,
    validate_financial_answers,
)
from parishkit.stewardship.responses.financial_inputs import (
    InvalidFinancialSource,
    financial_definition,
)
from parishkit.stewardship.responses.models import Submission
from parishkit.stewardship.responses.open_answers import answers_open, same_answers
from parishkit.stewardship.web.review_worklist import (
    ANSWERED_AGAIN,
    TYPED_TWICE,
    WORDS,
    StaleDecision,
    accepted_words,
    back_words,
)

from .export_services import admit_campaign
from .pledge_models import PledgeReview
from .pledge_refresh import marked_pledge, pledges_now
from .response_metrics import ResponseScope

STATES = (
    "SELECT family_id, family_duid, submission_id, sequence, stage, base_stage, "
    "review_id, in_force, check_outcome, observed, checks "
    "FROM stewardship_pledge_stages_v2(%s, %s, %s, %s)"
)
# What each worklist action records: the stored action, and the decision
# the row leaves in force (Entered by hand keeps the one it marks, and so
# does Back to review when it undoes a terminal step, #1840).
RECORDED = {
    Action.ACCEPT: ("accept", "accepted"),
    Action.EDIT: ("edit", "accepted_edited"),
    Action.IGNORE: ("ignore", "ignored"),
    Action.BACK_TO_REVIEW: ("back_to_review", None),
    Action.ENTERED_BY_HAND: ("entered_by_hand", None),
}
ITEMS = "pledges"
# PostgreSQL's SQLSTATE for a unique violation: a racing decision.
UNIQUE_VIOLATION = "23505"
MAX_NOTE = 2000
# An Edit that carries forward exactly the Family's answer is recorded as
# what it is: an Accept.
EDIT_MATCHED = "accepted: the value matched the Family's answer."


@dataclass(frozen=True, slots=True)
class Item:
    """One Family's pledge item, as the shared selection reads it.

    ``submission_id`` (the Family's current live response, or its latest in
    the current Testing rehearsal) is the item's id
    on the page and ``sequence`` its latest row's (0 with none); its version
    on the page is ``version_of(item)``. ``review`` is that latest row,
    ``in_force`` whether the Family's pledge answer is unchanged since it,
    and ``stage`` the selection's own stage, which ``placement`` must agree
    with. ``base_stage`` is the stage its decision rows alone give (0127's),
    ``check`` the outcome of its latest refresh check that counts (None
    without one), ``observed`` ParishSoft's amount that check found, and
    ``checks`` how many checks the Family's pledge has (#1747).
    """

    family_id: UUID
    family_duid: int
    submission_id: UUID
    sequence: int
    stage: str
    review: PledgeReview | None
    in_force: bool
    base_stage: str = ""
    check: str | None = None
    observed: Decimal | None = None
    checks: int = 0


def version_of(item):
    """The item's version on the page: its sequence plus its checks.

    A decision is made against what the reader saw. Both parts only grow, so
    the sum changes with every decision and with every refresh check (a
    Conflict found, or ParishSoft's amount moving under one, #1747): a
    decision posted over a check the reader never saw is stale, never
    applied to a Conflict nobody looked at.
    """
    return item.sequence + item.checks


def moved(item, version, seen):
    """Whether ``item`` is no longer what the page showed.

    None is an item that is gone. Its version says so or, where that is the same,
    its stage: an update of the site can place a pledge anew without a decision or a
    check (#4406). ``seen`` is the stage the reader saw, None from a page or command
    that sent none, which is checked by its version alone.
    """
    return (
        item is None
        or version_of(item) != version
        or (seen is not None and seen != placement(item).stage.value)
    )


def read_items(campaign_id, family_id=None, *, scope=None):
    """Every pledge item of the campaign (or one Family's), by submission id.

    ``scope`` is the answers read: live ones when None, or a Testing
    rehearsal's (a ``ResponseScope``, #3151). One statement for the selection
    and one for the items' latest rows.
    """
    scope = scope or ResponseScope(campaign_id)
    with connection.cursor() as cursor:
        cursor.execute(
            STATES,
            [campaign_id, scope.response_mode, scope.rehearsal_epoch_id, family_id],
        )
        found = cursor.fetchall()
    reviews = PledgeReview.objects.in_bulk([row[6] for row in found if row[6]])
    return {
        row[2]: Item(
            family_id=row[0],
            family_duid=row[1],
            submission_id=row[2],
            sequence=row[3],
            stage=row[4],
            base_stage=row[5],
            review=reviews.get(row[6]),
            in_force=row[7],
            check=row[8],
            observed=row[9],
            checks=row[10],
        )
        for row in found
    }


def holds_mark(item):
    """Whether the pledge is marked Entered by hand, confirmed since or not."""
    return bool(item.in_force and item.review and item.review.entered)


# Where somebody may type the pledge next, or decides that it is typed.
BEFORE_MARK = frozenset(
    {Stage.TO_REVIEW.value, Stage.CONFLICT.value, Stage.TO_ENTER_BY_HAND.value}
)


def to_enter(review):
    """The pledge ``review`` leaves for ParishSoft, in its ``answer``'s own shape.

    The Family's answer or, once edited, the reviewer's values over it, as the
    selection compares a form that sent the edited pledge back (0238).
    """
    amount = review.reviewed_annual_pledge
    if amount is None:
        return review.answer
    if not amount:
        zero = {"annual_pledge": "0.00", "frequency": "", "shares": {}}
        return review.answer | zero
    shares = review.reviewed_shares
    return {
        "annual_pledge": f"{amount:.2f}",
        "frequency": review.reviewed_frequency or "",
        "cannot_give": False,
        "shares": review.answer["shares"] if shares is None else shares,
    }


def changed_after_mark(items):
    """The submission ids of the pledges changed after they were marked Entered.

    So an earlier amount may be in ParishSoft, and typing the pledge would add a
    second one (#4358). Any mark counts, one undone since or made on an older
    answer too, as long as the Family's answer changed after it (not when it sent
    back the edited pledge that was marked); and it counts until the pledge is
    marked again, so through its Accept. One read, none when no such pledge has a
    decision, and a second for one decided on the marked answer again (``_put_back``).
    """
    open_items = {
        item.family_id: item
        for item in items
        if item.review and item.stage in BEFORE_MARK
    }
    if not open_items:
        return frozenset()
    rows = list(
        PledgeReview.objects.filter(family_id__in=list(open_items))
        .annotate(
            epoch=F("submission__rehearsal_epoch_id"),
            answered=F("submission__campaign_sequence"),
        )
        .order_by("family_id", "sequence")
    )
    # Only decisions of the item's own answers: live, or its one rehearsal's.
    epochs = {row.pk: row.epoch for row in rows}
    marks, changed, same = {}, set(), []
    for row in rows:
        family = row.family_id
        if row.epoch != epochs.get(open_items[family].review.pk):
            continue
        for mark in marks.get(family, ()):
            if to_enter(row) == to_enter(mark):
                continue
            if row.answer != mark.answer:
                changed.add(family)
            elif row.answered > mark.answered:
                same.append((mark, row))
        if row.entered:
            marks.setdefault(family, []).append(row)
    changed |= _put_back(same)
    return frozenset(
        item.submission_id
        for family, item in open_items.items()
        if family in changed or (family in marks and not item.in_force)
    )


def _put_back(pairs):
    """The Families that changed the marked pledge and then sent its answer again.

    ``pairs`` are a mark and a later decision on the same answer that leaves another
    pledge to enter. The Family did it if, after the marked response and up to the
    decided one, it sent another pledge than both the one marked and its own, or its
    own over a reviewer's value its form showed (#4371), as the selection reads it
    (0302). Otherwise only Staff changed what to enter. One read, or none.
    """
    if not pairs:
        return set()
    responses = {}
    for response in (
        Submission.objects.filter(
            family_id__in={row.family_id for _, row in pairs},
            answers__has_key="financial",
        )
        .annotate(
            pledge=Func(
                "answers",
                "annual_pledge",
                function="stewardship_pledge_answer_v1",
                output_field=JSONField(),
            )
        )
        .only("family_id", "rehearsal_epoch_id", "campaign_sequence", "shown_items")
    ):
        key = response.family_id, response.rehearsal_epoch_id
        responses.setdefault(key, []).append(response)

    def saw_edit(response):
        """Whether the response's form showed a reviewer's pledge."""
        return any(
            (entry["stream"], entry["shown"]) == ("financial", "reviewer")
            for entry in response.shown_items or ()
        )

    return {
        row.family_id
        for mark, row in pairs
        for sent in responses.get((row.family_id, row.epoch), ())
        if mark.answered < sent.campaign_sequence <= row.answered
        and sent.pledge != to_enter(mark)
        and (sent.pledge != mark.answer or saw_edit(sent))
    }


def placement(item):
    """The item's stage and decision on the pipeline.

    The latest row's decision counts only while it is in force: a pledge
    the Family changed since is To review again. Its latest refresh check
    that counts may move it on (Confirmed, a Conflict, Entered
    incorrectly). The shared selection derives the same stage in SQL; a
    disagreement is a defect, raised as a ValueError rather than shown.
    """
    review = item.review if item.in_force else None
    found = financial_placement(
        decision=review.decision if review else None,
        entered=review.entered if review else False,
        check=item.check,
    )
    if found.stage.value != item.stage:
        raise ValueError("The pledge review stage disagrees with its selection.")
    return found


def confirmed_pledges(items):
    """The Confirmed ``items``, each with the amount it was Confirmed at."""
    return [
        item
        for item in items
        if placement(item).stage is Stage.CONFIRMED and item.observed is not None
    ]


def changed_since_confirmed(campaign, items):
    """The Confirmed ``items`` whose amount in ParishSoft is another one now (#4459).

    By submission id, with that amount. A Confirmed pledge is never checked again
    (review pipeline spec), so nothing else notices one that was typed twice,
    corrected or deleted afterwards. The stage stays: this is read for display, by
    Pledges and by Finish the campaign alike, so its number is that list's.
    Nothing is read without a Confirmed pledge.
    """
    confirmed = confirmed_pledges(items)
    now = pledges_now(campaign, {item.family_duid for item in confirmed})
    return {
        item.submission_id: now[item.family_duid]
        for item in confirmed
        if now.get(item.family_duid, item.observed) != item.observed
    }


def reader_roles(principal):
    """The pipeline roles a principal holds (an Administrator holds all three)."""
    return frozenset(principal.roles) & frozenset(ROLES)


# Actions a stage offers that the stream withholds. Unlike a census change, a
# pledge at Entered incorrectly offers no second Entered by hand: staff correct
# ParishSoft and the next refresh confirms the pledge (#3803). Its Back to
# review undoes the mark like any terminal step's (#1840).
WITHHELD = {Stage.ENTERED_INCORRECTLY: frozenset({Action.ENTERED_BY_HAND})}
# Why a Back to review needing a note (a terminal step's undo; reopening
# an Ignored pledge takes an optional one, #1889) was refused without one.
UNDO_NEEDS_NOTE = "Undoing a pledge's mark or confirmation needs a note."


def offered(stage, roles):
    """The actions a pledge at ``stage`` offers readers with ``roles``."""
    return allowed_actions(Stream.FINANCIAL, stage, roles) - WITHHELD.get(
        stage, frozenset()
    )


class EditRefusal(ValueError):
    """An Edit value the reader can correct, worded for its field.

    ``fields`` names the editor's fields it is shown at (``value_amount``,
    ``value_frequency``); the view answers 400 with the message there.
    """

    def __init__(self, fields, message):
        """Keep the fields to mark and the static message; never a value."""
        super().__init__(message)
        self.fields = tuple(fields)
        self.message = message


FREQUENCY_HINT = "Choose how often the Family gives: a pledge above zero needs one."
# The editor's share-method fields (#2177): its marker that the share
# methods are in the post (a page drawn before #2177 sends
# none, so their Edit leaves the share methods in force as they are,
# ``PledgeDecisions._shares``), one checkbox per
# method and a details box per method that takes text.
SHARES_SENT = "value_shares"
SHARE_FIELD = "value_share_"
SHARE_TEXT_FIELD = "value_share_text_"
VALUE_FIELDS = frozenset({"value_amount", "value_frequency"})


def edited_value(fields):
    """An Edit's annual pledge and frequency, checked as the Family form checks them.

    ``fields`` are the editor's posted fields (lists of values). Returns
    ``(Decimal amount, frequency or None)``; a pledge above zero needs a
    frequency, and a zero pledge may have none. Anything else raises
    ``EditRefusal`` at its field; a missing or repeated field is a plain
    ValueError (a malformed form).
    """
    # Any other field must be one of the share methods' (``edited_shares``).
    if (
        not set(fields) >= VALUE_FIELDS
        or any(len(values) != 1 for values in fields.values())
        or any(
            name not in VALUE_FIELDS and not name.startswith("value_share")
            for name in fields
        )
    ):
        raise ValueError("A pledge Edit needs its amount and frequency once.")
    try:
        amount = pledge_amount(fields["value_amount"][0])
    except ValueError:
        # The Family form's own words: a blank amount, the limit, or the
        # format (responses.financial.pledge_error).
        message = pledge_error(fields["value_amount"][0])
        raise EditRefusal(("value_amount",), message) from None
    frequency = fields["value_frequency"][0]
    if frequency not in ("", *FREQUENCIES):
        raise ValueError("Unknown pledge frequency.")
    if amount.cents > 0 and not frequency:
        raise EditRefusal(("value_frequency",), FREQUENCY_HINT)
    return amount.decimal, frequency or None


def share_options(configuration, campaign_id):
    """The share methods the campaign offers now (``ShareOption``s), or none.

    The Family form's own definition of ``configuration`` (the campaign's
    active values), so the editor offers and checks what the form does.
    """
    try:
        return financial_definition(configuration, campaign_id=campaign_id).options
    except InvalidFinancialSource:
        return ()


def family_shares(submission):
    """The Family's own share methods on ``submission``, as SQL reads them.

    ``stewardship_pledge_answer_v1``'s rule: the stored object, or none.
    """
    shares = (submission.answers.get("financial") or {}).get("shares")
    return dict(shares) if isinstance(shares, dict) else {}


def in_force_shares(item, family):
    """The share methods carried forward: an Edit's in force, else ``family``.

    An Edit's share methods count while it is in force, as its amount does
    (``reviewed_parts``); a row without them carries the Family's own.
    """
    review = item.review
    if (
        item.in_force
        and review
        and review.decision == "accepted_edited"
        and review.reviewed_shares is not None
    ):
        return dict(review.reviewed_shares)
    return dict(family)


# The Family form's share-method refusals (``validate_financial_answers``),
# worded for Staff: the form says "you" to the Family.
SHARES_HINT = "Choose at least one share method: a pledge above zero needs one."
DETAILS_HINT = (
    "Enter the details this share method asks for, in at most 2,000 characters."
)


def _share_refusal(error, options):
    """The Family form's refusal of share methods, at the editor's field.

    ``error`` is ``validate_financial_answers``'s: the group's error (none
    ticked) marks the first method's checkbox, a method's error (its
    details missing or too long) that method's details box.
    """
    if "financial.shares" in error.fields:
        return EditRefusal((SHARE_FIELD + options[0].id,), SHARES_HINT)
    key = min(error.fields).removeprefix("financial.shares.")
    return EditRefusal((SHARE_TEXT_FIELD + key,), DETAILS_HINT)


def edited_shares(fields, options, kept, amount, frequency):
    """An Edit's share methods, checked as the Family form checks them (#2177).

    ``fields`` are the editor's posted fields; without ``SHARES_SENT`` the
    Edit names no share methods (None; the service keeps those in force).
    ``options`` are the methods the campaign offers now and ``kept`` the
    share methods in force: one of those the campaign no longer offers may
    stay ticked, with its text (counting as the one chosen), but is never
    added. A zero pledge has none (None, as the Family form
    clears them). Otherwise the Family form's rules hold: offered methods
    only, a details text where the method takes one, and at least one for
    a pledge above zero when any is offered (``EditRefusal`` at its
    field). A field naming no such method is a ValueError (a malformed
    form).
    """
    if SHARES_SENT not in fields:
        if set(fields) - VALUE_FIELDS:
            raise ValueError("Pledge share methods without their marker.")
        return None
    if fields[SHARES_SENT] != ["1"]:
        raise ValueError("Unknown pledge share methods marker.")
    offered = {option.id: option for option in options}
    chosen, retired = {}, {}
    for name, values in fields.items():
        if name in VALUE_FIELDS or name == SHARES_SENT:
            continue
        if name.startswith(SHARE_TEXT_FIELD):
            # Read with its checkbox below; one for a method without
            # details, or not offered, is forged.
            option = offered.get(name.removeprefix(SHARE_TEXT_FIELD))
            if option is None or not option.free_text:
                raise ValueError("Unknown pledge share method details.")
            continue
        key = name.removeprefix(SHARE_FIELD)
        if not name.startswith(SHARE_FIELD) or values != ["on"]:
            raise ValueError("Unknown pledge share method field.")
        if key in offered:
            text = fields.get(SHARE_TEXT_FIELD + key, [""])[0]
            chosen[key] = text if offered[key].free_text else ""
        elif key in kept:
            retired[key] = kept[key]
        else:
            raise ValueError("Unknown pledge share method.")
    if amount == 0:
        return None
    try:
        answer = validate_financial_answers(
            {
                "annual_pledge": f"{amount:.2f}",
                "frequency": frequency or "",
                "shares": chosen,
                "cannot_give": False,
            },
            tuple(options),
        )
    except InvalidFinancialAnswers as error:
        # A method in force the campaign no longer offers, kept ticked, is
        # a share method chosen, as the dialog's check counts it.
        if not (retired and set(error.fields) == {"financial.shares"} and not chosen):
            raise _share_refusal(error, options) from None
        return retired
    return answer["shares"] | retired


def family_value(submission):
    """The Family's own annual pledge and frequency, as an Edit compares them."""
    financial = submission.answers.get("financial") or {}
    amount = submission.annual_pledge
    return (
        Decimal("0.00") if amount is None else Decimal(amount),
        financial.get("frequency") or None,
    )


def bulk_key_for(key, item_id):
    """One item's request key within a bulk decision: stable, so a replay is one."""
    return uuid5(key, str(item_id))


class PledgeDecisions:
    """The financial stream's ``DecisionService`` for one campaign's worklist.

    ``store`` is the policy store the actor is reloaded from; ``namer``
    names an item (a submission id) as its row does, or returns None.
    """

    def __init__(self, store, campaign_id, *, namer=None):
        """Bind the policy store, the campaign and the notice's namer."""
        self.store = store
        self.campaign_id = campaign_id
        self.namer = namer or (lambda item_id: None)

    def decide(self, principal, decision):
        """Record ``decision`` for ``principal``; the notice the page shows.

        All or none: an item someone else changed first (another decision,
        or the Family answering again), or at another stage than the page
        showed (``moved``), is a ``StaleDecision`` naming it, and nothing is
        recorded. A reader who may not see pledges, or an item of another
        campaign or whose answer may not be reviewed now
        (``open_answers``, #3151), is a PermissionError; an action the item's stage
        does not offer, or a malformed field, is a ValueError (an Edit's
        correctable value an ``EditRefusal``).
        """
        if decision.action not in RECORDED:
            raise ValueError("Pledges take no such decision.")
        if len(decision.note) > MAX_NOTE:
            raise ValueError("A decision note is too long.")
        value = (
            edited_value(decision.fields) if decision.action is Action.EDIT else None
        )
        ids = {UUID(item): version for item, version in decision.versions.items()}
        if not ids or (decision.action is Action.EDIT and len(ids) != 1):
            raise ValueError("A pledge decision names its items.")
        try:
            with correlation(bound_correlation()), work_transaction():
                return self._decide(principal.identity, decision, ids, value)
        except IntegrityError as error:
            # Only a unique violation is a race: a second decision of the
            # same version passed its checks and the unique sequence refused
            # it. Any other refusal (a guard, a check, the audit check) is a
            # defect, never dressed up as someone else's change.
            if getattr(error.__cause__, "sqlstate", None) != UNIQUE_VIOLATION:
                raise
            raise StaleDecision() from None

    def _decide(self, actor, decision, ids, value):
        """Record the decision on every chosen item under the writers' lock."""
        principal = current_principal(self.store, actor)
        if not allows(principal, Capability.FINANCIAL_DETAIL):
            raise PermissionError("Pledges are unavailable.")
        admit_campaign(self.campaign_id, mutating=True)
        responses = {
            row.pk: row
            for row in Submission.objects.filter(
                answers_open(), pk__in=ids, campaign_id=self.campaign_id
            )
        }
        # The chosen pledges are of one answers scope, as the page lists them:
        # live ones, or one Testing rehearsal's.
        epochs = {row.rehearsal_epoch_id for row in responses.values()}
        if len(responses) != len(ids) or len(epochs) != 1:
            raise PermissionError("A pledge is unavailable.")
        (epoch,) = epochs
        scope = ResponseScope(
            self.campaign_id, "testing" if epoch else "production", epoch
        )
        keys = {
            item: bulk_key_for(decision.key, item) if decision.bulk else decision.key
            for item in ids
        }
        if self._replayed(actor, keys):
            return self._notice(actor, decision, keys, matched=False)
        # A refresh may have Confirmed a pledge, found a Conflict or found
        # it Entered incorrectly (#1704, #1747); the selection places it as
        # the page and the guard do.
        items = read_items(self.campaign_id, scope=scope)
        roles = reader_roles(principal)
        seen = {UUID(item): stage for item, stage in decision.seen.items()}
        matched = False
        for item_id, version in ids.items():
            item = items.get(item_id)
            if moved(item, version, seen.get(item_id)):
                # The Family answered again (another response is current),
                # someone decided first, or its stage is another now.
                raise self._stale(decision.action, ids, responses, items, seen)
            stage = placement(item).stage
            if decision.action not in offered(stage, roles):
                raise ValueError("That decision is not offered for this pledge.")
            # Undoing a terminal step (#1840) needs a reason; the guard
            # requires it too.
            if (
                decision.action is Action.BACK_TO_REVIEW
                and undo_needs_note(stage)
                and not decision.note
            ):
                raise NoteRequired(UNDO_NEEDS_NOTE)
            action, edit = decision.action, None
            if action is Action.EDIT:
                edit = (*value, self._shares(decision, item, responses[item_id], value))
                if edit == (*family_value(responses[item_id]), None):
                    action, matched = Action.ACCEPT, True
            self._record(actor, item, action, edit, keys[item_id], decision.note)
        return self._notice(actor, decision, keys, matched=matched)

    def _stale(self, action, ids, responses, items, seen):
        """The ``StaleDecision`` of a decision of which a pledge changed.

        ``items`` are the pledges as they are now and ``seen`` the stages the page
        showed (``moved``). It tells of the pledges that
        may be entered twice, else of those that may hold a wrong amount, else
        of the first that changed.
        """
        why = {
            item: self._why(action, responses[item], version, items)
            for item, version in ids.items()
            if moved(items.get(item), version, seen.get(item))
        }
        for reason in (TYPED_TWICE, ANSWERED_AGAIN, next(iter(why.values()))):
            found = [item for item, because in why.items() if because == reason]
            if found:
                break
        return StaleDecision(
            self.namer(found[0]),
            because=reason,
            count=len(found),
            left=len(why) < len(ids),
        )

    @staticmethod
    def _why(action, response, version, items):
        """What the notice says of a stale pledge, or None when it only changed.

        ``items`` are the pledges as they are now. A mark on one that is marked
        already, by its same answer sent again too, may be a second entry; a
        mark on one where the pledge to enter is no longer what the page showed
        at ``version``, a wrong amount (#4358).
        """
        now = next(
            (i for i in items.values() if i.family_id == response.family_id), None
        )
        entering = action is Action.ENTERED_BY_HAND
        if entering and now and holds_mark(now):
            return TYPED_TWICE
        if (
            response.pk in items
            or not Submission.objects.filter(
                same_answers(response),
                family_id=response.family_id,
                campaign_id=response.campaign_id,
                family_version__gt=response.family_version,
            ).exists()
        ):
            return None
        if not entering:
            return ANSWERED_AGAIN.one
        # The decision that the page showed: the last on its answer or before.
        shown = (
            PledgeReview.objects.filter(
                same_answers(response, "submission__"),
                family_id=response.family_id,
                submission__family_version__lte=response.family_version,
                sequence__lte=version,
            )
            .order_by("-sequence")
            .first()
        )
        if now and now.in_force and shown and to_enter(shown) == to_enter(now.review):
            return ANSWERED_AGAIN.one
        return ANSWERED_AGAIN

    def _shares(self, decision, item, response, value):
        """An Edit's share methods to store: None for the Family's own.

        Checked against the campaign's current methods and the share
        methods in force (``edited_shares``); the Family's own share
        methods are recorded as none, so a row only ever holds a
        reviewer's change (the guard refuses the Family's own). An Edit
        with no share-method field at all (pk-admin, or a page drawn
        before #2177) leaves them as they are: an Edit still in force (a
        Conflict's) keeps its share methods for a pledge above zero.
        """
        if not set(decision.fields) - VALUE_FIELDS:
            review = item.review
            kept = (
                review.reviewed_shares
                if item.in_force and review and review.decision == "accepted_edited"
                else None
            )
            return kept if value[0] > 0 else None
        from parishkit.stewardship.campaigns.models import Campaign

        campaign = Campaign.objects.select_related("active_configuration").get(
            pk=self.campaign_id
        )
        family = family_shares(response)
        shares = edited_shares(
            decision.fields,
            share_options(campaign.active_configuration.values, self.campaign_id),
            in_force_shares(item, family),
            *value,
        )
        return None if shares == family else shares

    @staticmethod
    def _replayed(actor, keys):
        """Whether this exact post was recorded already (a resend of the form).

        A bulk decision is all or none, so finding any of its keys means the
        whole of it was recorded.
        """
        return PledgeReview.objects.filter(
            actor_id=actor, request_key__in=list(keys.values())
        ).exists()

    def _record(self, actor, item, action, value, key, note):
        """Insert one decision row and its audit event; the guard checks both.

        ``value`` is an Edit's (amount, frequency, share methods or None).
        Entered by hand, and Back to review of a terminal step (#1840),
        carry the decision in force forward with its values and share
        methods (#2177): the mark keeps
        it, and the undo removes only the step after it, so the pledge goes
        back to To enter by hand (``pipeline.undo_stage``; a Confirmed
        pledge no decision was behind goes back to To review with none).
        """
        stored, decision = RECORDED[action]
        reviewed = (None, None, None)
        entered = False
        marked = None
        keeps = action is Action.ENTERED_BY_HAND or (
            action is Action.BACK_TO_REVIEW
            and undo_stage(Stream.FINANCIAL, placement(item)) is not Stage.TO_REVIEW
        )
        if action is Action.EDIT:
            reviewed = value
        elif keeps:
            decision = item.review.decision
            reviewed = (
                item.review.reviewed_annual_pledge,
                item.review.reviewed_frequency,
                item.review.reviewed_shares,
            )
        if action is Action.ENTERED_BY_HAND:
            # The mark records ParishSoft's upcoming-year amount when the
            # current snapshot proves it (#1704), which the refresh then
            # compares with; the guard checks it against the same snapshot.
            entered = True
            marked = marked_pledge(self.campaign_id, item.family_duid)
        review = PledgeReview.objects.create(
            actor_id=actor,
            family_id=item.family_id,
            submission_id=item.submission_id,
            sequence=item.sequence + 1,
            request_key=key,
            action=stored,
            decision=decision,
            reviewed_annual_pledge=reviewed[0],
            reviewed_frequency=reviewed[1],
            reviewed_shares=reviewed[2],
            entered=entered,
            # The guard sets the answer from the response itself.
            answer={},
            marked_pledge=marked,
            marked_pledge_known=marked is not None,
            note=note,
        )
        # The audit names the row and the versions, never an amount or note.
        record_action(
            AuditAction.PLEDGE_REVIEW_UPDATED,
            actor_kind=ActorKind.PORTAL_USER,
            actor_id=actor,
            subject_id=review.pk,
            campaign_id=self.campaign_id,
            current_parish=True,
            context={
                "outcome": Outcome.CHANGED,
                "before_version": item.sequence,
                "after_version": item.sequence + 1,
            },
        )

    def _notice(self, actor, decision, keys, *, matched):
        """What the page says once the decision is recorded.

        ``keys`` are its request keys by pledge. An undone mark leaves the
        decision behind it, so the pledge is to be entered still (#4447).
        """
        done = EDIT_MATCHED if matched else WORDS[decision.action].done
        if decision.action in (Action.ACCEPT, Action.EDIT):
            done = accepted_words(done, {Stage.TO_ENTER_BY_HAND})
        elif decision.action is Action.BACK_TO_REVIEW:
            done = back_words(
                Stage.TO_ENTER_BY_HAND if kept else Stage.TO_REVIEW
                for kept in PledgeReview.objects.filter(
                    actor_id=actor, request_key__in=list(keys.values())
                ).values_list("decision", flat=True)
            ).done
        items = list(keys)
        if len(items) == 1:
            name = self.namer(items[0]) or "The pledge"
            return f"{name} {done}"
        return f"{len(items):,} {ITEMS} {done}"
