"""The Ministry choices a Family form draws, and the requests a submit changes."""

from django.db import IntegrityError, transaction
from django.db.models import F

from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.storage import StorageInvariantError
from parishkit.stewardship.workflows.models import MinistryRequest

from .card_answers import NOT_ASKED
from .ministry_rule import decided_away, judge, stands_for
from .models import AddedMemberLink, Submission
from .reviewed import (
    CENSUS,
    MINISTRY,
    entries_of,
    ministry_people,
    shown_choices,
    standing,
    standing_requests,
)

# Each group of people in the answers, and how a request names one of them.
PEOPLE = (("members", "member"), ("proposed_members", "proposed_member"))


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
        for group, entity in PEOPLE
        for key, choices in answers["ministries"][group].items()
    }


def _answered(service, ministries, not_asked):
    """``last_answers`` of one response, from these parts of it. An answer for a
    person the submitted page did not ask about is nobody's (#3490)."""
    if not service:
        return {}
    choices = sent_choices({"ministries": ministries})
    return {
        (entity, key): (entry["cannot_serve"], choices[entity, key])
        for group, entity in PEOPLE
        for key, entry in service[group].items()
        if key not in (not_asked or ())
    }


def last_answers(prior, people, *, earlier=True):
    """What the Family last answered for each of ``people`` (#3491), by (entity, key):
    "cannot participate", and the choices sent with it.

    It is the answer in their latest response, ``prior``, or else, with ``earlier``,
    in the newest one before it, of the same mode and rehearsal, that answers for the
    person. A Member the Family added and the ParishSoft Member a refresh linked them
    to are one person. The earlier responses are read once, and only if ``prior``
    lacks somebody.
    """
    if prior is None:
        return {}
    cards = prior.card_answers or {}
    found = _answered(
        prior.answers.get("service"),
        prior.answers.get("ministries"),
        cards.get(NOT_ASKED),
    )
    missing = people - found.keys()
    if not (earlier and missing):
        return found
    links = AddedMemberLink.objects.filter(
        family_id=prior.family_id, member_key__in={key for _, key in missing}
    ).values_list("proposed_key", "member_key")
    linked = {("proposed_member", added): ("member", key) for added, key in links}
    for parts in (
        Submission.objects.filter(
            family_id=prior.family_id,
            mode=prior.mode,
            rehearsal_epoch_id=prior.rehearsal_epoch_id,
            family_version__lte=prior.family_version,
        )
        .order_by("-family_version")
        .values_list(
            "answers__service", "answers__ministries", f"card_answers__{NOT_ASKED}"
        )
    ):
        # A Member's own answer comes before their New Member's in one response.
        for person, answer in _answered(*parts).items():
            found.setdefault(linked.get(person, person), answer)
    return found


def repeated_choices(submission, prior):
    """The choices that "Cannot participate" alone repeats, by (entity, key).

    While it is checked the page sends "leave" for each of the Member's current
    Ministries, whatever the form drew. Where the Family's last answer for them, up
    to ``prior``, was Yes too, what it also said is nothing the Family did now. A
    Ministry ParishSoft lists since is not among them: it needs its request.
    """
    members = (submission.answers.get("service") or {}).get("members") or {}
    people = {
        ("member", key) for key, entry in members.items() if entry["cannot_serve"]
    }
    if not people:
        return {}
    before, now = last_answers(prior, people), sent_choices(submission.answers)
    return {
        person: now[person] & before[person][1]
        for person in people
        if person in before and before[person][0]
    }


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
