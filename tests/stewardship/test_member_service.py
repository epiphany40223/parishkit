"""Member "cannot participate in any ministries" and retired talents (#247, #970)."""

from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns.configuration import campaign_values
from parishkit.stewardship.responses import inputs, ministry_requests
from parishkit.stewardship.responses.comparison import ValueKind
from parishkit.stewardship.responses.financial import ShareOption
from parishkit.stewardship.responses.inputs import definition_digest
from parishkit.stewardship.responses.ministry import MinistryInputs, MinistryOption
from parishkit.stewardship.responses.ministry_requests import repeated_choices
from parishkit.stewardship.responses.presentation import _service_presentation
from parishkit.stewardship.responses.service import (
    DEFAULT_TALENTS,
    InvalidServiceAnswers,
    configured_talent_options,
    validate_service_answers,
)

from .campaign_factory import campaign

PAINTER, OTHER = DEFAULT_TALENTS[0].id, DEFAULT_TALENTS[-1].id
INPUTS = MinistryInputs(
    (
        MinistryOption(7, "Choir"),
        MinistryOption(8, "Ushers"),
        MinistryOption(9, "Lectors"),
    ),
    ((1, (7, 8)), (2, ())),
)


def ministries(**entries):
    """A validated Ministry answer for Members 1 and 2 (no proposed Members)."""
    result = {
        "members": {"1": {"join": [], "leave": []}, "2": {"join": [], "leave": []}},
        "proposed_members": {},
    }
    result["members"].update(entries)
    return result


def service(**entries):
    """A complete service payload as the Family form sends it (no talents)."""
    result = {
        "members": {
            "1": {"cannot_serve": False},
            "2": {"cannot_serve": False},
        },
        "proposed_members": {},
    }
    result["members"].update(entries)
    return result


def test_campaign_without_a_list_hashes_fixed_default_talents():
    """The digest still resolves the defaults, so issued forms still verify."""
    configuration = {"modules": ["ministry"]}
    assert configured_talent_options(configuration) == DEFAULT_TALENTS
    assert [option.label for option in DEFAULT_TALENTS] == [
        "Painter",
        "Florist",
        "Seamstress",
        "Carpenter",
        "Attorney",
        "Gardener",
        "Other",
    ]
    assert [option.free_text for option in DEFAULT_TALENTS] == [False] * 6 + [True]
    assert configured_talent_options({"modules": ["census"]}) == ()


def test_edited_talent_list_replaces_the_defaults():
    """An Admin-edited list is the campaign's own, in its own order."""
    identifier = str(uuid4())
    configuration = {
        "modules": ["ministry"],
        "talent_options": [{"id": identifier, "label": "Musician", "free_text": False}],
    }
    assert configured_talent_options(configuration) == (
        ShareOption(identifier, "Musician", False),
    )


def test_talent_list_still_shapes_the_form_definition():
    """A stored talent list keeps its digest (#970), so issued forms verify."""
    base = campaign(modules=["ministry"], ministry_duids=[7])["values"]
    edited = base | {
        "talent_options": [
            {"id": str(uuid4()), "label": "Musician", "free_text": False}
        ]
    }
    assert definition_digest(base) != definition_digest(edited)
    assert definition_digest(base) != definition_digest(base | {"talent_options": []})


# A fixed configuration whose definition digest is pinned below.
PINNED = {
    "modules": ["ministry"],
    "ministry_duids": [7, 8],
    "content_versions": {"welcome": 1, "ministry": 2},
    "name": "Stewardship 2027",
    "start_date": "2026-10-03",
    "end_date": "2026-11-15",
    "timezone": "America/New_York",
    "additional_information": False,
}


def test_definition_digest_is_pinned_across_the_talent_retirement():
    """The digests of a fixed configuration, unchanged by #970.

    A Family's open form holds its definition digest; if a later change to
    configured_talent_options (or the digest) altered it for an unchanged
    configuration, that Family's form would reload for nothing. Change these
    values only with a deliberate form-definition change. #3265 was one: the
    comparison version joined the definition, so raising it changes them too.
    """
    assert definition_digest(PINNED) == (
        "a8f53ce86242eaf319a90d4130a0eeb6ff6065558bf0c4a1e5db67a5f177b2b2"
    )
    edited = PINNED | {
        "talent_options": [
            {
                "id": "7f000000-0000-4000-8000-000000000001",
                "label": "Musician",
                "free_text": False,
            }
        ]
    }
    assert definition_digest(edited) == (
        "05849f560da8be51dc9bae35fd2fd62bedbfecf90a2c7f8133965b8b60c3ca12"
    )


@pytest.mark.parametrize("modules", [["census"], ["census", "ministry"]])
def test_a_gender_of_its_own_kind_keeps_the_form_definition(monkeypatch, modules):
    """A form open during the upgrade to #3717 is accepted: its definition digest
    is the one of the releases before, where a gender was an ENUM."""
    configuration = PINNED | {"modules": modules}
    now = definition_digest(configuration)
    earlier = tuple(
        replace(field, kind=ValueKind.ENUM) if field.name == "gender" else field
        for field in inputs.MEMBER_FIELDS
    )
    assert earlier != tuple(inputs.MEMBER_FIELDS)
    monkeypatch.setattr(inputs, "MEMBER_FIELDS", earlier)
    assert definition_digest(configuration) == now


def test_campaign_configuration_accepts_an_optional_talent_list():
    """Older configurations hold one (#970); a stored list still validates."""
    values = campaign(modules=["ministry"], ministry_duids=[7])["values"]
    campaign_values(values)
    stored = [
        {"id": option.id, "label": option.label, "free_text": option.free_text}
        for option in DEFAULT_TALENTS
    ]
    campaign_values(values | {"talent_options": stored})
    for bad in (
        [{"id": "not-a-uuid", "label": "Painter", "free_text": False}],
        [{"id": str(uuid4()), "label": "Painter"}],
        [{"id": PAINTER, "label": "A", "free_text": False}] * 2,
        "Painter",
    ):
        with pytest.raises(ConfigError):
            campaign_values(values | {"talent_options": bad})


def test_cannot_serve_requires_stopping_every_current_ministry():
    """The lock leaves every current Ministry and joins none."""
    locked = {"1": {"cannot_serve": True}}
    result = validate_service_answers(
        service(**locked),
        ministries(**{"1": {"join": [], "leave": [7, 8]}}),
        INPUTS,
    )
    assert result["members"]["1"]["cannot_serve"] is True
    for choices in ({"join": [], "leave": [7]}, {"join": [9], "leave": [7, 8]}):
        with pytest.raises(InvalidServiceAnswers) as caught:
            validate_service_answers(
                service(**locked), ministries(**{"1": choices}), INPUTS
            )
        assert set(caught.value.fields) == {"service.members.1"}


def test_cannot_serve_with_no_current_ministries_only_forbids_joining():
    """A Member with no roster simply joins nothing."""
    locked = {"2": {"cannot_serve": True}}
    validate_service_answers(service(**locked), ministries(), INPUTS)
    with pytest.raises(InvalidServiceAnswers):
        validate_service_answers(
            service(**locked),
            ministries(**{"2": {"join": [7], "leave": []}}),
            INPUTS,
        )


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {"members": {}},
        {
            "members": {"99": {"cannot_serve": False, "talents": {}}},
            "proposed_members": {},
        },
        {
            "members": {"1": {"cannot_serve": "no", "talents": {}}},
            "proposed_members": {},
        },
        {"members": {"1": {"talents": {}}}, "proposed_members": {}},
        {
            "members": {"1": {"cannot_serve": False, "talents": [PAINTER]}},
            "proposed_members": {},
        },
        {"members": {"1": {}}, "proposed_members": {}},
        {
            "members": {"1": {"cannot_serve": False, "other": 1}},
            "proposed_members": {},
        },
    ],
)
def test_service_names_only_known_members_with_exact_fields(payload):
    """No Member may be invented, and each entry holds ``cannot_serve`` and,
    from a form opened before #970, a ``talents`` map; nothing else."""
    with pytest.raises(InvalidServiceAnswers):
        validate_service_answers(payload, ministries(), INPUTS)


def test_omitted_members_default_to_participating():
    """The stored answer always lists every Ministry identity explicitly."""
    expected = {
        "members": {
            "1": {"cannot_serve": False, "talents": {}},
            "2": {"cannot_serve": False, "talents": {}},
        },
        "proposed_members": {},
    }
    for payload in ({}, {"members": {}, "proposed_members": {}}):
        assert validate_service_answers(payload, ministries(), INPUTS) == expected


def test_disabled_ministry_module_accepts_only_an_empty_section():
    """Without the Ministry page there is no "cannot participate" to record."""
    assert validate_service_answers({}, {}, None) == {}
    with pytest.raises(InvalidServiceAnswers):
        validate_service_answers(service(), {}, None)


def test_entries_without_talents_are_stored_with_an_empty_map():
    """The form sends only ``cannot_serve`` (#970); the stored entry keeps the
    empty ``talents`` map the database guard requires."""
    locked = {"1": {"cannot_serve": True}}
    result = validate_service_answers(
        service(**locked),
        ministries(**{"1": {"join": [], "leave": [7, 8]}}),
        INPUTS,
    )
    assert result["members"] == {
        "1": {"cannot_serve": True, "talents": {}},
        "2": {"cannot_serve": False, "talents": {}},
    }


def test_stale_talents_from_an_older_form_are_dropped():
    """A form opened before #970 may still send talents; they are not stored.

    Refusing them would lose that Family's whole response mid-campaign, and
    the database guard accepts only an empty map since migration 0056, so
    any talents map is accepted and stored empty. A value that is not a map
    is refused like any other malformed entry, with only the trusted path.
    """
    for talents in ({PAINTER: ""}, {OTHER: " Organ "}, {"foreign-private-id": "x"}):
        result = validate_service_answers(
            service(**{"1": {"cannot_serve": False, "talents": talents}}),
            ministries(),
            INPUTS,
        )
        assert result["members"]["1"] == {"cannot_serve": False, "talents": {}}
    with pytest.raises(InvalidServiceAnswers) as caught:
        validate_service_answers(
            service(**{"1": {"cannot_serve": False, "talents": "private"}}),
            ministries(),
            INPUTS,
        )
    assert set(caught.value.fields) == {"service.members.1"}
    assert "private" not in str(caught.value.fields)


def test_prior_talents_are_never_prefilled():
    """A saved answer's talents are never shown (#970); the stored row keeps them."""
    prior = SimpleNamespace(
        answers={
            "service": {
                "members": {
                    "1": {"cannot_serve": False, "talents": {PAINTER: "", OTHER: "x"}},
                    "2": {"cannot_serve": True, "talents": {}},
                },
                "proposed_members": {},
            },
            "ministries": ministries(),
        },
        card_answers=None,
    )
    shown = _service_presentation(ministries(), prior)
    # Kept empty for a tab loaded before #970, whose script reads it.
    assert shown["talent_options"] == []
    assert shown["members"] == {
        "1": {"cannot_serve": False},
        "2": {"cannot_serve": True},
    }


LOCAL = "00000000-0000-4000-8000-00000000abcd"


def response(not_asked=(), *, new=None, leave=(), **answers):
    """A response with "Cannot participate" answers, Member 2's as ``m2``, who leaves
    the Ministries in ``leave``; ``new`` is the New Member's."""
    people = {key.strip("m"): value for key, value in answers.items()}
    added = {} if new is None else {LOCAL: new}
    groups = (("members", people), ("proposed_members", added))
    return SimpleNamespace(
        family_id="family",
        mode="live",
        rehearsal_epoch_id=None,
        family_version=9,
        answers={
            "service": {
                group: {
                    key: {"cannot_serve": value, "talents": {}}
                    for key, value in boxes.items()
                }
                for group, boxes in groups
            },
            "ministries": {
                "members": {
                    key: {"join": [], "leave": list(leave) if key == "2" else []}
                    for key in people
                },
                "proposed_members": {key: {"join": []} for key in added},
            },
        },
        card_answers={"not_asked": list(not_asked)} if not_asked else None,
    )


class Rows:
    """A model whose queries give ``rows``. Each read's scope is noted in ``reads``."""

    def __init__(self, rows, reads):
        self.objects, self.rows, self.reads = self, rows, reads

    def filter(self, **scope):
        """Note the scope."""
        self.reads.append(scope)
        return self

    def order_by(self, name):
        """Newest first, as the rows are."""
        assert name == "-family_version"
        return self

    def values_list(self, *_names):
        """The rows."""
        return self.rows


@pytest.fixture
def stored(monkeypatch):
    """Store a Family's ``responses``, newest first, and the ``links`` of its Members;
    the list that notes each read."""

    def store(*responses, links=()):
        """In place of the database."""
        reads = []
        rows = [
            (
                row.answers["service"],
                row.answers["ministries"],
                (row.card_answers or {}).get("not_asked"),
            )
            for row in responses
        ]
        monkeypatch.setattr(ministry_requests, "Submission", Rows(rows, reads))
        monkeypatch.setattr(ministry_requests, "AddedMemberLink", Rows(links, reads))
        return reads

    return store


def drawn(prior, *added, **options):
    """The boxes of Members 1 and 2, and of New Members, on the form after ``prior``."""
    page = ministries()
    page["proposed_members"] = {key: {"join": []} for key in added}
    shown = _service_presentation(page, prior, **options)
    return [
        entry["cannot_serve"]
        for group in ("members", "proposed_members")
        for entry in shown[group].values()
    ]


LEFT_OUT, YES = response(m1=False), response(m1=False, m2=True)
NOT_ASKED = response(["2"], m1=False, m2=False)
NO_MINISTRIES = SimpleNamespace(
    answers={"service": {}, "ministries": {}}, card_answers=None
)


@pytest.mark.parametrize(
    "responses,expected",
    [
        # Member 2 was left out, or reported as moved, once or more.
        ([LEFT_OUT, YES], True),
        ([LEFT_OUT, NO_MINISTRIES, LEFT_OUT, YES], True),
        # A No that nobody gave is passed over, in the latest response and before.
        ([NOT_ASKED, YES], True),
        ([LEFT_OUT, NOT_ASKED, YES], True),
        # A No that the Family gave, before the gap or in the latest response.
        ([LEFT_OUT, response(m2=False), YES], False),
        ([response(m1=False, m2=False), YES], False),
        # Never answered.
        ([LEFT_OUT, NOT_ASKED, LEFT_OUT], False),
    ],
)
def test_the_box_shows_the_familys_last_answer(stored, responses, expected):
    """#3491: the last answer for the person, not only the latest response's."""
    stored(*responses)
    assert drawn(responses[0]) == [False, expected]


def test_the_box_of_a_member_the_family_added(stored):
    """#3491: once a refresh links the two, the newer of the answers for the New
    Member and for the ParishSoft Member; in one response, the latter's own."""
    links, added = [(LOCAL, "2")], response(m1=False, new=True)
    for responses, expected in (
        ([added], True),
        ([LEFT_OUT, added], True),
        ([NOT_ASKED, added], True),
        ([LEFT_OUT, response(m2=False), added], False),
        ([LEFT_OUT, response(m2=False, new=True)], False),
    ):
        stored(*responses, links=links)
        assert drawn(responses[0]) == [False, expected]
    stored(added)
    assert drawn(added) == [False, False]


def test_the_box_of_a_new_member_left_out_for_a_while(stored):
    """#3491: Staff ignored the New Member, and undid that after another response."""
    stored(LEFT_OUT, response(m1=False, new=True))
    assert drawn(LEFT_OUT, LOCAL) == [False, False, True]


def test_the_earlier_responses_read(stored):
    """#3491: the Family's own, of the same mode and rehearsal, up to the one the form
    was drawn after; once, with one read of the links, however many are missing, and
    only if somebody is."""
    both, nobody = response(m1=True, m2=True), response()
    reads = stored(both, nobody)
    assert drawn(both) == [True, True] and reads == []
    reads = stored(nobody, both)
    assert drawn(nobody) == [True, True]
    assert reads == [
        {"family_id": "family", "member_key__in": {"1", "2"}},
        {
            "family_id": "family",
            "mode": "live",
            "rehearsal_epoch_id": None,
            "family_version__lte": 9,
        },
    ]


def test_the_form_a_submit_is_put_onto_has_no_older_yes(stored):
    """#3490, #3491: what is stored for a person the page did not ask about. A Yes
    needs its leaves, which nobody asked for, unless the latest response gave it."""
    assert stored(LEFT_OUT, YES) == []
    assert drawn(LEFT_OUT, earlier=False) == [False, False]
    assert drawn(YES, earlier=False) == [False, True]


@pytest.mark.parametrize(
    "responses,repeated",
    [
        # The same leaves as the last answer gave, whatever lies between.
        ([response(m2=True, leave=[7])], {("leave", 7)}),
        ([LEFT_OUT, response(m2=True, leave=[7])], {("leave", 7)}),
        ([NOT_ASKED, response(m2=True, leave=[7])], {("leave", 7)}),
        # A No since, and nobody who answered: the Family checked the box now.
        ([LEFT_OUT, response(m2=False), response(m2=True, leave=[7])], None),
        ([LEFT_OUT], None),
    ],
)
def test_what_a_box_left_checked_repeats(stored, responses, repeated):
    """#3491: judged by the answer that the form drew, also from an older response. A
    Ministry ParishSoft lists since (8) is not repeated."""
    stored(*responses)
    now = response(m1=False, m2=True, leave=[7, 8])
    expected = {("member", "2"): repeated} if repeated else {}
    assert repeated_choices(now, responses[0]) == expected
    assert repeated_choices(response(m2=False, leave=[7]), responses[0]) == {}
    assert repeated_choices(now, None) == {}
