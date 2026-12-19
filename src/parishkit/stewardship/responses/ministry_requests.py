"""The Ministry choices a Family form draws, and the requests a submit changes."""

from django.db import IntegrityError, transaction
from django.db.models import F

from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.storage import StorageInvariantError
from parishkit.stewardship.workflows.models import MinistryRequest

from .ministry_rule import decided_away, judge, stands_for
from .reviewed import (
    CENSUS,
    MINISTRY,
    entries_of,
    ministry_people,
    shown_choices,
    standing,
    standing_requests,
)


def ministry_presentation(
    inputs,
    entries,
    *,
    terminal_members,
    proposed_members,
    unavailable_members=frozenset(),
):
    """The offered Ministries, and each person's roster and chosen ones.

    ``entries`` are the form's Ministry shown items. Each choice they name is
    drawn once, however many requests stand for it (#3312).
    """
    require_work_order()
    if inputs is None:
        return None
    drawn, shown = {}, shown_choices(entries)
    for entry in entries:
        if choice := shown[entry["item"]]:
            drawn.setdefault((entry["entity"], entry["key"]), set()).add(choice)

    def person(entity, key, current, *actions):
        """One person's roster, and the Ministries chosen for each action."""
        gone = entity == "member" and key in terminal_members
        chosen = set() if gone else drawn.get((entity, key), set())
        return {"current": sorted(current)} | {
            action: sorted(duid for kind, duid in chosen if kind == action)
            for action in actions
        }

    return {
        "options": [
            {"id": option.duid, "name": option.name} for option in inputs.options
        ],
        "members": {
            str(key): person("member", str(key), current, "join", "leave")
            for key, current in inputs.memberships
            if str(key) not in unavailable_members
        },
        "proposed_members": {
            key: person("proposed_member", key, (), "join")
            for key in sorted(proposed_members)
        },
    }


def sent_choices(answers):
    """Each person's choices in a response, by (entity, key)."""
    return {
        (entity, key): frozenset(
            (action, duid) for action, duids in choices.items() for duid in duids
        )
        for group, entity in (
            ("members", "member"),
            ("proposed_members", "proposed_member"),
        )
        for key, choices in answers["ministries"][group].items()
    }


def repeated_choices(submission, prior):
    """The choices that "Cannot participate" alone repeats, by (entity, key).

    While it is checked the page sends "leave" for each of the Member's current
    Ministries, whatever the form drew. For one it was checked for in ``prior``
    too, what ``prior`` also said is nothing the Family did now. A Ministry
    ParishSoft lists since is not among them: it needs its request.
    """

    def limited(response):
        """The Members that a response says cannot participate."""
        members = (response.answers.get("service") or {}).get("members") or {}
        return {
            ("member", key) for key, entry in members.items() if entry["cannot_serve"]
        }

    people = limited(submission) & limited(prior) if prior else ()
    if not people:
        return {}
    before, now = sent_choices(prior.answers), sent_choices(submission.answers)
    return {person: now[person] & before[person] for person in people}


def derive_ministry_requests(submission, validated):
    """Change the Family's requests as ``ministry_rule.judge`` says; the new ones."""
    require_work_order()
    current, prior = validated.current, validated.prior_submission
    if current.ministries is None:
        return []
    entries = entries_of(submission.shown_items, MINISTRY)
    shown = shown_choices(entries)
    on_form = ministry_people(
        current, prior, entries_of(submission.shown_items, CENSUS)
    )
    answers, requests = sent_choices(submission.answers), standing_requests(prior)
    repeated = repeated_choices(submission, prior)
    created = []
    for person in sorted({*answers, *requests}):
        answer = answers.get(person)
        if answer is None and "census" not in current.modules:
            continue  # the form could not take anybody off
        rows = requests.get(person, [])
        # A stale Submit's page can have shown somebody the fresh form leaves out:
        # a New Member Staff ignored meanwhile, whom it changed (#3371).
        showed = person in on_form or (
            answer is not None and any(str(row.pk) in shown for row, _ in rows)
        )
        withdraw, make = judge(
            showed,
            answer,
            [
                (shown.get(str(row.pk)) if showed else None, standing(row, placement))
                for row, placement in rows
            ],
            new_member=person[0] == "proposed_member",
            repeated=repeated.get(person, frozenset()),
        )
        new = {
            duid: MinistryRequest.objects.create(
                submission=submission,
                entity_kind=person[0],
                entity_key=person[1],
                ministry_duid=duid,
                action=action,
                state="new",
                actor_id=submission.family_id,
            )
            for action, duid in sorted(make)
        }
        created += new.values()
        for position in sorted(withdraw):
            row, _ = rows[position]
            # A closed request keeps no decision; its revisions are the history.
            successor = new.get(row.ministry_duid)
            MinistryRequest.objects.filter(pk=row.pk).update(
                state="superseded" if successor else "cancelled",
                superseded_by=successor,
                outcome=None,
                reviewed_ministry_duid=None,
                version=F("version") + 1,
            )
    _verify(submission, answers, shown, repeated)
    return created


# The database's guard of one request's row (schema/guards.sql).
GUARD = "stewardship_ministry_request_guard_v1()"


def refused_by_guard(error):
    """Whether the Ministry request guard itself raised ``error``.

    By the function PostgreSQL names first in the error's context, so no other
    check, constraint, deadlock, timeout or lost connection is taken for one.
    """
    cause = error.__cause__
    if getattr(cause, "sqlstate", None) != "23514":
        return False
    where = (getattr(cause.diag, "context", None) or "").partition("\n")[0]
    return where.startswith("PL/pgSQL function") and GUARD in where


def change_ministry_requests(submission, validated):
    """``derive_ministry_requests``, or the guard's refusal of it (#3307).

    The rule never asks for what the guard refuses, as far as anybody knows. If it
    does, the Family keeps the rest of its response: only the Ministry changes are
    undone, to a savepoint, and the refusal is returned for the caller to record
    once the response is committed. Any other error leaves as it is.
    """
    try:
        with transaction.atomic():
            derive_ministry_requests(submission, validated)
    except IntegrityError as error:
        if not refused_by_guard(error):
            raise
        return error
    return None


def _verify(submission, answers, shown, repeated):
    """Log a choice left with no request, which only a fault of ours can do: one
    stands for each choice, or the form showed one as it, or "Cannot participate"
    repeats it and Staff decided otherwise. The database checked this until frozen
    file 0250, and a Family lost its whole response."""
    requests = {
        person: [(shown.get(str(row.pk)), standing(row, stage)) for row, stage in rows]
        for person, rows in standing_requests(submission).items()
    }
    if any(
        not any(
            choice in (drawn, stands_for(request))
            or (choice in repeated.get(person, ()) and decided_away(request, choice))
            for drawn, request in requests.get(person, ())
        )
        for person, choices in answers.items()
        for choice in choices
    ):
        emit_failure(
            StorageInvariantError("A submitted Ministry choice has no request."),
            event=Event.REPORT_SHAPING_FAILED,
            shaping="ministry_submit",
        )
