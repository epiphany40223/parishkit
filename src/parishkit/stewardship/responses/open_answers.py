"""Which answers may be reviewed now: the one rule, in Python (#3151).

A review decision, a follow-up, an Update ParishSoft plan or a ParishSoft
refresh check is made from an answer that is live, or from one of the
campaign's current Testing rehearsal: the active rehearsal of a draft
campaign in Testing mode, with the go-live gate open (review pipeline spec,
"Testing answers on a worklist"). So an earlier rehearsal's answer, which
waits for cleanup only, is never reviewed, and no Testing answer is while
go-live deletes them: a record made then would be missing from the cleanup's
sealed inventory.

The rule itself is SQL's ``stewardship_answers_open_v1`` (frozen migration
0235), which every review guard asks too, so the services and the guards
cannot drift. The services ask it inside their work transaction, which Start
go-live waits for and is waited for by.
"""

from django.db.models import BooleanField, Func, Q, UUIDField


class AnswersOpen(Func):
    """SQL's rule for one answer: its rehearsal epoch and its campaign."""

    function = "public.stewardship_answers_open_v1"
    arity = 2
    output_field = BooleanField()


class AdditionRehearsal(Func):
    """The rehearsal a parish-added census change belongs to; NULL for a live one.

    Its arguments are the Family and the time it was added: an addition
    names no response, so SQL reads it from the rehearsal under way then.
    """

    function = "public.stewardship_addition_rehearsal_v1"
    arity = 2
    output_field = UUIDField()


def answers_open(prefix=""):
    """The filter of the submissions whose answers may be reviewed now.

    ``prefix`` is the lookup path to the submission (``"submission__"`` on a
    census change or a Ministry request; none on a submission itself). Live
    answers are named first, so reading them asks SQL nothing more.
    """
    return Q(**{f"{prefix}mode": "live"}) | Q(
        AnswersOpen(f"{prefix}rehearsal_epoch_id", f"{prefix}campaign_id")
    )


def additions_open():
    """The filter of the parish-added census changes that may be worked now."""
    return Q(
        AnswersOpen(AdditionRehearsal("family_id", "created_at"), "family__campaign_id")
    )


def same_answers(submission, prefix=""):
    """The filter of the submissions of ``submission``'s own answers scope.

    Live answers, or those of its one rehearsal: what a decision compares an
    answer with (a later response, another request of the same Member) is
    never of the other mode, nor of another rehearsal.
    """
    return Q(
        **{
            f"{prefix}mode": submission.mode,
            f"{prefix}rehearsal_epoch_id": submission.rehearsal_epoch_id,
        }
    )
