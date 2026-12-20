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

They change no answer and no derived work, so they are kept apart from
``Submission.answers`` and everything that reads it.
"""

from parishkit.parishsoft import split_email_addresses
from parishkit.stewardship.campaigns.models import CampaignConfiguration
from parishkit.stewardship.source.models import SourceSnapshot

from .answers import InvalidAnswers
from .comparison import ComparisonValueError, ValueKind, canonical_value
from .home_address import address_key
from .inputs import FormInputsUnavailable
from .member_census import MEMBER_FIELDS, gender_word
from .source_inputs import load_ministry_inputs

GROUPS = ("members", "ministries")
HOUSEHOLD = "household"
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
    ZIP+4 ParishSoft adds to it asks nothing again. An opt-out nobody answered
    is not a No: the card words the two differently.
    """
    try:
        return submitted["email_opt_out"] == drawn["email_opt_out"] and address_key(
            submitted["home_address"]
        ) == address_key(drawn["home_address"])
    except ComparisonValueError:
        return False


def _detail(field, value):
    """One census value to compare: blank and unknown alike, email in any order."""
    if field.name == "gender":
        value = gender_word(value)
    if not value:
        return None
    if field.kind is ValueKind.EMAIL:
        return frozenset(split_email_addresses(value.replace(",", ";"))) or None
    return canonical_value(field.kind, value) or None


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
