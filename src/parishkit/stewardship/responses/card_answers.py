"""Each card's answer, kept with a response and shown on a later visit.

An existing Member's page asks "Are these details right?" and "Are these
ministries right?", each answered All correct (``ok``) or Change details
(``edit``) (#2998), and Family information asks the first of them about the
household (#3376). The browser asks for all of them (#3319); the submit stores
them beside the answers, in ``Submission.card_answers``, in this shape, the
Members' keyed by DUID::

    {"members": {"3": "ok"}, "ministries": {"3": "edit"}, "household": "ok"}

A response from a form without the household's card, or from before #3376, has
no ``household``.

The server adds two more keys, which no browser may send (``with_unseen``):
``"unseen": ["4"]``, the Members the response names whom the Family never saw
(#3483), and ``"not_asked": ["4"]``, everybody it has a Ministry answer for
whom the Family was never asked about (#3490).

The cards' answers change no answer and no derived work, so they are kept apart
from ``Submission.answers`` and everything that reads it. ``not_asked`` does more:
the next form's "cannot participate" box passes over a No it names (#3491).
"""

from parishkit.parishsoft import split_email_addresses
from parishkit.stewardship.campaigns.models import CampaignConfiguration
from parishkit.stewardship.source.models import SourceSnapshot

from .answers import InvalidAnswers
from .census import form_address
from .comparison import ComparisonValueError, ValueKind, value_key
from .home_address import address_key
from .inputs import FormInputsUnavailable
from .member_census import MEMBER_FIELDS
from .source_inputs import load_ministry_inputs
from .stale import _request

GROUPS = ("members", "ministries")
HOUSEHOLD = "household"
UNSEEN, NOT_ASKED = "unseen", "not_asked"
ALL_CORRECT, CHANGE_DETAILS = ANSWERS = "ok", "edit"


def validate_card_answers(payload, answers):
    """The card answers to store with the validated ``answers``.

    ``None`` (a form opened before the browser sent them) stays ``None``. A
    Member may have an entry only where their page has that card: not a Member
    who moved out or died, nor a proposed one; the household, only in answers
    with the census. A missing entry is accepted: the browser asks for every
    card, and refusing here would change nothing that is submitted. Anything
    else is a form this release did not draw.
    """
    if payload is None:
        return None
    cards = {
        "members": {
            key for key, values in answers["members"].items() if "first_name" in values
        },
        "ministries": set(answers["ministries"].get("members", {})),
    }
    if (
        type(payload) is not dict
        or set(payload) - {HOUSEHOLD} != set(GROUPS)
        or (
            HOUSEHOLD in payload
            and not (answers["family"] and payload[HOUSEHOLD] in ANSWERS)
        )
        or any(
            type(payload[group]) is not dict
            or not set(payload[group]) <= cards[group]
            or any(value not in ANSWERS for value in payload[group].values())
            for group in GROUPS
        )
    ):
        raise InvalidAnswers(
            {"form": "Reload the authorized form and review its fields."}
        )
    return payload


def ministry_people(answers):
    """The ids of everybody, New Members too, whose Ministries ``answers`` answer."""
    return {key for people in answers["ministries"].values() for key in people}


def _described(answers):
    """The Members whose details ``answers`` hold, not a report that they moved or
    died."""
    return {key for key, answer in answers["members"].items() if not _request(answer)}


def with_unseen(cards, answers, unasked, not_asked, prior):
    """The validated ``cards`` with whom the Family never saw or was not asked about.

    ``unasked`` are the Members that the submitted page did not have: a refresh
    listed them while it was open (#3371), so the response, ``answers``, has them as
    ParishSoft does, or holds the Family's standing report that they moved or died.
    ``not_asked`` are those whose Ministries the page did not ask about, also when it
    had them, as moved or deceased (#3490). One whom the Family's earlier response
    (``prior``) itself answers for, perhaps from another device, is left out: what is
    stored is that answer. A report there gives neither a Member's details nor their
    Ministries, so once it no longer stands (Staff ignored it) nobody gave them.

    Each key is left out when there is nobody, so a response without it, and every
    older one, marks nobody. ``None`` cards then get the keys alone; every reader
    takes the missing groups as no answers.
    """
    unasked = unasked & _described(answers)
    if prior:
        earlier = prior.card_answers or {}
        unasked -= _described(prior.answers) - set(earlier.get(UNSEEN, ()))
        not_asked = not_asked - (
            ministry_people(prior.answers) - set(earlier.get(NOT_ASKED, ()))
        )
    named = {
        key: sorted(people, key=lambda one: (len(one), one))
        for key, people in ((UNSEEN, unasked), (NOT_ASKED, not_asked))
        if people
    }
    return (cards or {}) | named if named else cards


def earlier_card_answers(census_prior, prior, *, members, drawn, household, ministries):
    """The card answers a form starts with, from the Family's earlier response.

    ``census_prior`` is the response the census values come from and ``prior``
    the latest one, both in this session's own mode and rehearsal. ``members``
    are the existing Members whose pages have cards, ``drawn`` each census
    value the form draws, by (DUID, field), ``household`` each household value
    it draws, by field, and ``ministries`` its Ministry section, or None.
    Change details always carries over. All correct carries over only while the
    card still says what the Family confirmed; when the earlier records cannot
    tell, the question is asked again.
    """
    result = {group: {} for group in GROUPS}
    stored = (census_prior.card_answers if census_prior else None) or {}
    for key, value in stored.get("members", {}).items():
        if key in members and (
            value == CHANGE_DETAILS
            or _same_details(census_prior.answers["members"].get(key), key, drawn)
        ):
            result["members"][key] = value
    value = stored.get(HOUSEHOLD)
    if value == CHANGE_DETAILS or (
        value and _same_household(census_prior.answers["family"], household)
    ):
        result[HOUSEHOLD] = value
    stored = (prior.card_answers if prior else None) or {}
    shown = {
        key: value
        for key, value in stored.get("ministries", {}).items()
        if ministries and key in members and key in ministries["members"]
    }
    if ALL_CORRECT not in shown.values():
        result["ministries"] = shown
        return result
    earlier = _earlier_ministries(prior, sorted(shown))
    for key, value in shown.items():
        if value == CHANGE_DETAILS or _same_ministries(
            prior.answers, key, earlier.get(key), ministries["members"][key]
        ):
            result["ministries"][key] = value
    return result


def _same_details(submitted, key, drawn):
    """Whether the form draws every value of a Member as the Family submitted it.

    A value the Family changed counts as the same once ParishSoft holds it,
    since the form then draws what the Family entered.
    """
    try:
        return submitted is not None and all(
            field.name in submitted
            and _detail(field, submitted[field.name])
            == _detail(field, drawn[int(key), field.name].value.value)
            for field in MEMBER_FIELDS
        )
    except ComparisonValueError:
        return False


def _same_household(submitted, drawn):
    """``_same_details`` for the household: its home address and email opt-out.

    The address is compared as the one that confirms an entered address, so the
    ZIP+4 ParishSoft adds to it asks nothing again, and by the country the form
    draws, which Staff may have changed (#3270). Another spelling of it does ask
    (never ``place_key``, #4361): the card no longer reads as what the Family
    confirmed. An opt-out nobody answered is not a No: the card words the two
    differently.
    """
    before, now = submitted["home_address"], drawn["home_address"]
    try:
        return (
            submitted["email_opt_out"] == drawn["email_opt_out"]
            and address_key(before) == address_key(now)
            and form_address(before)["country"] == form_address(now)["country"]
        )
    except ComparisonValueError:
        return False


def _detail(field, value):
    """One census value to compare: blank and unknown alike, email in any order."""
    if not value:
        return None
    if field.kind is ValueKind.EMAIL:
        return frozenset(split_email_addresses(value.replace(",", ";"))) or None
    return value_key(field.kind, value)


def _earlier_ministries(prior, keys):
    """The Ministries each Member's card listed when ``prior`` was submitted.

    Read from the snapshot and configuration that response was checked
    against, which its own pin retains. Empty when they cannot be read.
    """
    if not SourceSnapshot.objects.filter(
        pk=prior.validation_source_id, state="promoted", compacted_at__isnull=True
    ).exists():
        return {}
    configuration = CampaignConfiguration.objects.get(
        configuration_id=prior.configuration_id, record_id=prior.campaign_id
    ).values
    try:
        inputs = load_ministry_inputs(
            prior.validation_source_id, keys, configuration=configuration
        )
    except FormInputsUnavailable:
        return {}
    return {str(member): frozenset(values) for member, values in inputs.memberships}


def _same_ministries(answers, key, earlier, entry):
    """Whether a Member's Ministry card comes to what the Family confirmed.

    ``answers`` are the earlier response's, ``earlier`` the Ministries its
    card listed (None when unknown) and ``entry`` the new form's. What counts
    is where the Member ends up once the choices are carried out, so a join
    or stop the parish has since made in ParishSoft, as the Family asked, is
    no change. A Member who cannot participate has every current Ministry
    stopped by the form itself, whatever staff decided about the stops, so
    only a Ministry the earlier card did not list is a change.
    """
    choices = answers["ministries"]["members"].get(key)
    if earlier is None or choices is None:
        return False
    current = frozenset(entry["current"])
    service = (answers.get("service") or {}).get("members", {}).get(key) or {}
    if service.get("cannot_serve"):
        return current <= earlier
    return _outcome(earlier, choices) == _outcome(current, entry)


def _outcome(current, choices):
    """The Ministries a Member is in once ``choices`` are carried out."""
    return (current - set(choices["leave"])) | set(choices["join"])
