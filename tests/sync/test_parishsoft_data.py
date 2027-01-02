"""The ParishSoft data as other modules read it (#2219): what is kept, rosters
by ID, and what raises so that nothing that is missing reads as empty."""

import copy
import dataclasses
import datetime as dt
import logging
from types import SimpleNamespace

import pytest

from parishkit import parishsoft
from parishkit.parishsoft import RosterChoice
from parishkit.sync import worker
from parishkit.sync.jobs import datasets, missing, protocol, queue
from parishkit.sync.jobs.context import MissingReference, StepFailed
from parishkit.sync.jobs.graph import JobKey
from parishkit.sync.jobs.models import State
from parishkit.sync.jobs.wanted import Wanted
from parishkit.sync.modules.models import ModuleState
from parishkit.sync.modules.references import Use
from parishkit.sync.parishsoft import data

from .fake_module import parish
from .planned_jobs import NOW
from .revisions import plant_revision

ALL = RosterChoice(
    family_workgroups={100}, member_workgroups={200, 201}, ministries={300, 301, 302}
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def made_up(settings, monkeypatch, tmp_path):
    """Both modules, on, and a ParishSoft of our own."""
    settings.SYNC_MODULES = parish.PATHS
    for name in ("made-up-parishsoft", "choirs"):
        ModuleState.objects.create(module=name, enabled=True)
    parish.confirm()
    monkeypatch.setattr(datasets, "ROOT", tmp_path / "parishkit-sync")
    monkeypatch.setattr(parish, "ANSWERS", parish.answers())
    monkeypatch.setattr(parish, "CHOICE", ALL)
    monkeypatch.setattr(parish, "TODAY", dt.date(2031, 5, 4))
    monkeypatch.setattr(parish, "FILLED", {})
    monkeypatch.setattr(parish, "WRITTEN", set())
    monkeypatch.setattr(missing, "_noted", {})


def run_next():
    """Start the next step, run it here and finish it: its result."""
    step = queue.start_next(NOW, 1)
    sent = []
    pipe = SimpleNamespace(write=lambda line: sent.append(protocol.decode(line)))
    worker.run(step.pk, pipe, worker.Term())
    result = sent[-1]
    queue.finish(step, State(result.status), NOW, reason=result.reason)
    return step, result


def save(*rules, number=1):
    """Save the reader's rules, each a choir and a ministry."""
    plant_revision(
        module="choirs",
        number=number,
        actor="pat@example.org",
        config_version=1,
        document={
            "rules": [
                {"id": f"r{n}", "choir": choir, "ministries": [each], "workgroups": []}
                for n, (choir, each) in enumerate(rules)
            ]
        },
        kind="save",
        collections=[],
    )


def begin(*rules):
    """Save these rules, ask for the reader and run the download: its step and
    result."""
    save(*rules)
    queue.run_now(JobKey("choirs", "sync"), "pat@example.org", NOW)
    return run_next()


def read():
    """What a module gets."""
    step, result = begin()
    assert result.status == "succeeded", result.reason
    return given_to(step)


def given_to(step, number=1, module="choirs"):
    """What a module gets in the run of this step, with its settings of this
    number. The download went by those before, if it left out a roster that they
    name (``parish.chosen``)."""
    given = datasets.Datasets(parish.CHOIRS, step.run_id, lambda: None)
    ctx = SimpleNamespace(datasets=given, module=module, config_revision=number)
    return data.load(ctx)


def saved_meanwhile():
    """What a module gets whose settings were saved while the download ran."""
    step, _ = begin()
    return given_to(step, number=2)


def people(roster):
    """Who is in a roster, by ID, with the role."""
    return [(row.person.get("memberDUID"), row.role) for row in roster.rows]


# ---- People ------------------------------------------------------------------


def test_the_shared_helpers_say_the_same_of_people_before_and_after():
    """Addresses, phones, names, the postal address and the birthday."""
    before, after = parish.loaded(), read()
    assert list(after.members) == list(before.members) == [11, 12, 14]
    assert list(after.families) == list(before.families) == [1, 2]
    for number, member in before.members.items():
        again = after.members[number]
        for ask in (
            parishsoft.member_email_addresses,
            parishsoft.member_sync_email_addresses,
            parishsoft.get_member_public_email,
            parishsoft.get_member_public_emails,
            parishsoft.get_member_public_phones,
            parishsoft.get_member_preferred_first,
            parishsoft.member_is_active,
            lambda each: each["py friendly name FL"],
            lambda each: each["py friendly name LF"],
            lambda each: parishsoft.salutation_for_members([each]),
        ):
            assert ask(again) == ask(member)
        for name in data.Member.KEPT:
            assert again[name] == member[name]
        for name in data.Family.KEPT:  # the postal address
            assert again["py family"][name] == member["py family"][name]
    assert after.members[11]["py friendly name FL"] == "Annie Example"
    assert after.members[11]["birthdate"] == dt.date(1980, 2, 29)
    assert after.families[1]["primaryAddress1"] == "1 Example St"
    assert parishsoft.member_email_addresses(after.members[11]) == [
        "ann@example.org",
        "a2@example.org",
    ]
    assert after.members[12]["py emailAddresses"] == []  # Bob has none


def test_people_are_linked_both_ways():
    """A member has the family, and the family its active members."""
    given = read()
    ann, bob = given.members[11], given.members[12]
    assert ann["py family"] is given.families[1]
    assert given.families[1]["py members"] == [ann, bob]


@pytest.mark.parametrize(
    "name", ["allergies", "memberType", "py ministries", "py workgroups", "emailAdress"]
)
def test_what_is_not_kept_raises_and_never_reads_as_empty(name):
    """However it is asked for."""
    ann = read().members[11]
    for ask in (
        lambda: ann[name],
        lambda: ann.get(name),
        lambda: ann.get(name, {}),
        lambda: name in ann,
    ):
        with pytest.raises(KeyError, match="doesn't keep"):
            ask()


def test_a_copy_keeps_the_protection():
    """Whatever makes one, and what takes out or puts in a value too."""
    ann = read().members[11]
    for again in (ann.copy(), copy.copy(ann), ann | {"firstName": "X"}, {} | ann):
        assert type(again) is data.Member and again["lastName"] == "Example"
        with pytest.raises(KeyError, match="doesn't keep"):
            again.get("py ministries")
    assert (ann | {"firstName": "X"})["firstName"] == "X"
    assert ({"firstName": "X"} | ann)["firstName"] == "Ann"
    for ask in (ann.pop, ann.setdefault):
        with pytest.raises(KeyError, match="doesn't keep"):
            ask("py ministries", {})
    assert ann.pop("firstName") == "Ann" and "firstName" not in ann
    assert ann.pop("firstName", None) is None
    assert ann.setdefault("firstName", "Y") == ann["firstName"] == "Y"


def test_ids_that_come_as_text_are_still_found():
    """Families, members and rows go by the loader's own numbers."""
    for endpoint, name in (
        ("families/search", "familyDUID"),
        ("members/search", "familyDUID"),
        ("members/search", "memberDUID"),
        ("ministry/300/minister/list", "memberId"),
        ("ministry/300/minister/list", "familyId"),
    ):
        for row in parish.ANSWERS[endpoint]:
            row[name] = str(row[name])
    given = read()
    assert list(given.families) == [1, 2] and list(given.members) == [11, 12, 14]
    assert given.members[11]["py family"] is given.families[1]
    assert given.ministries[300].rows[0].person is given.members[11]


def test_the_same_holds_for_a_family_and_a_contact_record():
    """Both have their own list."""
    given = read()
    with pytest.raises(KeyError, match="doesn't keep"):
        given.families[1].get("py workgroups")
    with pytest.raises(KeyError, match="doesn't keep"):
        given.members[11]["py contactInfo"].get("maidenName")


def test_what_parishsoft_left_out_of_one_record_is_as_of_any_dict():
    """It is no mistake of the module."""
    del parish.ANSWERS["members/search"][0]["homePhone"]
    ann = read().members[11]
    assert ann.get("homePhone") is None and "homePhone" not in ann
    with pytest.raises(KeyError):
        ann["homePhone"]


def test_nothing_else_of_a_person_reaches_the_file():
    """Nor an inactive person at all, and a record's own text says nothing."""
    given = read()
    written = next(datasets.ROOT.rglob("*.jsonl")).read_text()
    assert "Ann" in written
    for gone in ("Peanuts", "Sample", "Cleo", "home@example.org", "77", "Head"):
        assert gone not in written
    row = given.ministries[300].rows[0]
    assert "Example" not in f"{given} {row} {row.person!r}"


# ---- Rosters -----------------------------------------------------------------


def test_rosters_go_by_id_with_every_row():
    """Two ministries have one name, and Ann has two roles in one of them."""
    given = read()
    readers = given.ministries[300]
    assert (readers.id, readers.name) == (300, "Readers")
    assert people(readers) == [(11, "Chairperson"), (11, "Minister"), (12, "")]
    assert readers.rows[0].person is given.members[11]
    assert people(given.ministries[301]) == [(14, "Minister")]
    assert people(given.member_workgroups[200]) == [(11, "")]
    assert people(given.member_workgroups[201]) == [(14, "")]
    ushers = given.family_workgroups.get(100)
    assert [row.person for row in ushers.rows] == [given.families[2]]


def test_a_roster_without_anybody_is_empty_and_not_missing():
    """It exists, so a module may empty a group for it."""
    given = read()
    assert given.ministries[302].rows == ()
    assert 302 in given.ministries


@pytest.mark.parametrize(
    ("start", "end", "counts"),
    [
        ("2031-05-04", None, True),
        ("2031-05-05", None, False),
        ("2000-01-01", "2031-05-05", True),
        ("2000-01-01", "2031-05-04", False),
        (None, None, False),
    ],
)
def test_only_terms_that_count_on_the_parishs_day_are_there(start, end, counts):
    """The day is given, as the container's clock may be a day ahead."""
    parish.ANSWERS["ministry/301/minister/list"] = [parish.term(14, "x", start, end)]
    assert people(read().ministries[301]) == ([(14, "x")] if counts else [])


def test_a_roster_that_is_gone_raises_and_fails_the_step():
    """Also with ``.get()`` and a default. ``in`` tells, and fails nothing."""
    parish.CHOICE = RosterChoice(ministries={300, 999})
    given = read()
    assert 999 not in given.ministries
    assert not missing._noted
    for ask in (given.ministries.__getitem__, lambda x: given.ministries.get(x, [])):
        missing._noted.clear()
        with pytest.raises(MissingReference, match="Ministry 999"):
            ask(999)
        assert missing._noted


@pytest.mark.parametrize("number", [301, 999])
def test_a_roster_that_was_not_asked_for_raises_whether_it_exists_or_not(number):
    """The download can't know, so it isn't called missing either."""
    parish.CHOICE = RosterChoice(ministries={300})
    given = saved_meanwhile()
    for ask in (
        given.ministries.__getitem__,
        lambda x: given.ministries.get(x, []),
        given.ministries.__contains__,
    ):
        with pytest.raises(data.NotLoaded) as raised:
            ask(number)
        assert raised.value.reason == (
            f"Ministry {number} wasn't part of this run's ParishSoft download. It was "
            "chosen while the data was loaded. The next run has it."
        )
    assert not missing._noted


def test_each_kind_has_its_own_ids():
    """A workgroup's ID says nothing about a ministry with the same one."""
    parish.CHOICE = RosterChoice(member_workgroups={200})
    given = saved_meanwhile()
    assert people(given.member_workgroups[200]) == [(11, "")]
    with pytest.raises(data.NotLoaded, match="Family workgroup 200"):
        given.family_workgroups[200]
    with pytest.raises(data.NotLoaded, match="Ministry 200"):
        given.ministries[200]


def test_rosters_cannot_be_listed_and_take_no_other_kind_of_id():
    """A list would leave out those that weren't loaded without a word."""
    given = read()
    for ask in (iter, list, len):
        with pytest.raises(TypeError):
            ask(given.ministries)
    for wrong in ("300", 300.0, True, None):
        with pytest.raises(TypeError, match="whole number"):
            given.ministries[wrong]


# ---- What ParishSoft may get wrong -------------------------------------------


def failure():
    """Why the download fails. Nothing is published, and the reader never
    starts."""
    step, result = begin(("morning", 300))
    assert result.status == "failed" and not result.crashed
    assert queue.start_next(NOW, 1) is None
    assert not list(datasets.ROOT.rglob("*.jsonl*"))
    return result.reason


def counted(endpoint, *rows):
    """What the download counts with these rows more in a list."""
    parish.ANSWERS[endpoint] += rows
    counts = data.store(ctx_of(), parish.loaded(), today=parish.TODAY)
    return dataclasses.replace(counts, families=0, members=0, rosters=0)


def ctx_of():
    """A ``ctx`` that can store the dataset and no more."""
    queue.run_now(JobKey("choirs", "sync"), "pat@example.org", NOW)
    step = queue.start_next(NOW, 1)
    given = datasets.Datasets(parish.DOWNLOAD, step.run_id, lambda: None)
    return SimpleNamespace(datasets=given, wanted=Wanted(frozenset(), {"choirs": 1}))


def test_rows_of_somebody_unknown_are_left_out_and_counted():
    """As today's tools do. An inactive person's are gone already."""
    usual = data.Counts(rows=7)
    assert counted("members/workgroup/200/list", {"memberId": 99}) == data.Counts(
        rows=usual.rows + 1, unknown=1
    )


def test_a_ministrys_ended_terms_count_among_the_rows_too():
    """ParishSoft's lists are judged by all that it says."""
    ended = parish.term(99, "x", "2000-01-01", "2001-01-01")
    assert counted("ministry/301/minister/list", ended) == data.Counts(8, 1)


def test_an_inactive_or_deceased_person_on_a_roster_stops_nothing():
    """Every old roster has some. Nor does a roster with nobody else."""
    for number, status in ((15, "Inactive"), (16, "Deceased")):
        person = parish.member(number, 1, "Old", memberStatus=status)
        parish.ANSWERS["members/search"].append(person)
    parish.ANSWERS["members/workgroup/200/list"] = [
        {"memberId": 15, "familyId": 1},
        {"memberId": 16, "familyId": 1},
    ]
    assert read().member_workgroups[200].rows == ()


def test_a_member_whose_row_names_a_former_family_stays_and_is_counted():
    """Also when that family is gone: the member alone decides."""
    parish.ANSWERS["families/search"].append(parish.family(3, famGroupID=11))
    parish.ANSWERS["families/group/lookup/list"].append(
        {"famGroupID": 11, "famGroup": "Inactive"}
    )
    parish.ANSWERS["members/search"].append(parish.member(15, 3, "Gone"))
    rows = [{"memberId": 14, "familyId": 3}, {"memberId": 15, "familyId": 3}]
    parish.ANSWERS["members/workgroup/201/list"] = rows
    step, result = begin()
    assert "unknown=0, former=1" in result.summary
    assert people(given_to(step).member_workgroups[201]) == [(14, "")]


def test_a_member_in_rosters_of_two_kinds_is_one():
    """Two people, whom four rows name."""
    only("ministries", 98, 99)
    only("member workgroups", 98, 99)
    only("family workgroups")
    step, result = begin()
    assert "rows=4, unknown=4," in result.summary


def test_a_family_number_that_comes_as_text_is_no_former_family():
    """On either side."""
    parish.ANSWERS["members/search"][3]["familyDUID"] = "2"
    row = {"memberId": 14, "familyId": "2"}
    assert counted("members/workgroup/201/list", row).former == 0


def test_a_ministrys_rows_without_any_date_are_counted():
    """They count on no day, as in today's tools."""
    rows = parish.term(14, "x", None), parish.term(14, "x", None, "2020-01-01")
    assert counted("ministry/302/minister/list", *rows).undated == 1


@pytest.mark.parametrize("name", ["startDate", "endDate", "ministryRoleName"])
def test_a_field_that_no_ministrys_row_has_fails_the_download(name):
    """Without the dates every ministry would be empty, and without the roles
    nobody would lead one."""
    rows = [
        row
        for number in (300, 301)
        for row in parish.ANSWERS[f"ministry/{number}/minister/list"]
    ]
    for row in rows:
        del row[name]
    assert failure() == (
        f"ParishSoft's ministry rosters came without {name}, which Sync needs."
    )


def test_one_row_without_a_date_or_a_role_is_no_fault():
    """ParishSoft allows both."""
    for name in ("endDate", "ministryRoleName"):
        del parish.ANSWERS["ministry/300/minister/list"][0][name]
    assert people(read().ministries[300])[0] == (11, "")


def test_rosters_without_any_row_are_no_fault():
    """Small parishes have some."""
    for number in (300, 301):
        parish.ANSWERS[f"ministry/{number}/minister/list"] = []
    assert read().ministries[300].rows == ()


KINDS = {
    "ministries": ("ministry/{}/minister/list", "memberId", (300, 301)),
    "member workgroups": ("members/workgroup/{}/list", "memberId", (200, 201)),
    "family workgroups": ("families/workgroup/{}/list", "familyId", (100,)),
}


def only(kind, *numbers):
    """Have the rosters of one kind name these and nobody else."""
    endpoint, name, ids = KINDS[kind]
    for each in ids:
        parish.ANSWERS[endpoint.format(each)] = []
    rows = parish.ANSWERS[endpoint.format(ids[0])]
    for number in numbers:
        rows.append(parish.term(number, "x", "2000-01-01") | {name: number})


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("numbers", "fails"),
    [
        ([97, 98, 99], True),
        ([98, 99], False),
        ([98, 99, 99, 98], False),  # four rows of two
        ([97, 98, 99, None], False),  # and somebody known
    ],
)
def test_a_kind_of_roster_that_names_three_unknown_and_nobody_known_fails(
    kind, numbers, fails
):
    """However well the other kinds look: each of its rosters would be empty.
    Fewer are left out and counted, as a parish may have one old roster."""
    known = 2 if kind == "family workgroups" else 11
    only(kind, *(known if each is None else each for each in numbers))
    step, result = begin()
    assert result.status == ("failed" if fails else "succeeded"), result.reason
    if fails:
        assert result.reason == (
            f"ParishSoft's {kind} name people or families whom its own lists of "
            "active ones don't have: 3 of 3 entries."
        )
    else:
        unknown = sum(each is not None for each in numbers)
        assert f"unknown={unknown}," in result.summary


def strangers(kind, number, *who, start="2000-01-01", end=None):
    """Have one roster name these."""
    endpoint, name, _ = KINDS[kind]
    parish.ANSWERS[endpoint.format(number)] = [
        parish.term(each, "x", start, end) | {name: each} for each in who
    ]


NONE = "can't be used: none of the people on it are among ParishSoft's active people"
MOST = "can't be used: most of the people on it aren't among ParishSoft's active people"


@pytest.mark.parametrize(
    ("kind", "number", "held", "title"),
    [
        ("ministries", 300, "ministries", "Ministry"),
        ("member workgroups", 200, "member_workgroups", "Member workgroup"),
        ("family workgroups", 100, "family_workgroups", "Family workgroup"),
    ],
)
def test_one_roster_of_nobody_but_strangers_can_not_be_used(kind, number, held, title):
    """The download succeeds and counts it. Whoever asks for the roster gets an
    error, and never one without rows. The others are as usual."""
    parish.ANSWERS["families/workgroup/list"].append(
        {"workgroupDUID": 101, "workgroupID": 101, "workgroupName": "More"}
    )
    parish.ANSWERS["families/workgroup/101/list"] = [{"familyId": 1}]
    both = dataclasses.replace(ALL, family_workgroups={100, 101})
    parish.CHOICE = both
    strangers(kind, number, 97, 98, 99, 97)
    step, result = begin()
    assert result.status == "succeeded", result.reason
    assert "unknown=4," in result.summary and "unusable=1," in result.summary
    rosters = getattr(given_to(step), held)
    assert number in rosters and not missing._noted
    for ask in (rosters.__getitem__, lambda each: rosters.get(each, [])):
        missing._noted.clear()
        with pytest.raises(data.Unusable, match=f"{title} {number}"):
            ask(number)
        assert missing._noted
    other = {300: 301, 200: 201, 100: 101}[number]
    assert len(rosters[other].rows) == 1


def test_the_log_names_a_roster_that_can_not_be_used(caplog):
    """With its name, and nobody who is on it."""
    strangers("ministries", 300, 97, 98, 99, 97)
    parish.ANSWERS["ministry/300/minister/list"].append(
        parish.term(96, "x", "2000-01-01", "2001-01-01")
    )
    data.store(ctx_of(), parish.loaded(), today=parish.TODAY)
    (said,) = [line for line in caplog.messages if "can't be used" in line]
    assert said == (
        f"Ministry 300 ('Readers') {NONE} (4 of 4 rows). What it fills is left alone."
    )


@pytest.mark.parametrize(
    ("who", "usable"),
    [([98, 99, 98, 99], True), ([97, 98, 99, 14], True), ([97, 98, 99], False)],
)
def test_two_strangers_or_somebody_known_leave_a_roster_usable(who, usable):
    """As a parish may have one old roster."""
    strangers("ministries", 300, *who)
    given, known = read(), [14] if 14 in who else []
    if usable:
        assert [number for number, _ in people(given.ministries[300])] == known
    else:
        with pytest.raises(data.Unusable):
            given.ministries[300]


@pytest.mark.parametrize(
    ("unknown", "known", "usable"),
    [
        (79, 1, False),
        (9, 3, True),  # too few to say
        (9, 1, True),
        (10, 1, False),
        (10, 9, False),
        (10, 10, True),  # half
        (11, 10, False),
        (11, 11, True),
    ],
)
def test_a_roster_of_mostly_strangers_can_not_be_used(caplog, unknown, known, usable):
    """Those who are left would be all that stays of a group. Rows count here, as
    somebody may have two."""
    parish.ANSWERS["ministry/301/minister/list"] = [
        parish.term(14, "x", "2000-01-01") for _ in range(900)
    ]
    strangers("ministries", 300, *range(1000, 1000 + unknown), *[11] * known)
    parish.ANSWERS["ministry/300/minister/list"] += [
        parish.term(12, "x", "2000-01-01", "2001-01-01") for _ in range(200)
    ]
    data.store(ctx_of(), parish.loaded(), today=parish.TODAY)
    said = [line for line in caplog.messages if "can't be used" in line]
    assert (
        said == []
        if usable
        else said
        == [
            f"Ministry 300 ('Readers') {MOST} ({unknown} of {unknown + known} rows). "
            "What it fills is left alone."
        ]
    )


def test_the_reason_is_true_where_somebody_is_known():
    """It never says that nobody is."""
    parish.ANSWERS["ministry/301/minister/list"] = [
        parish.term(14, "x", "2000-01-01") for _ in range(900)
    ]
    strangers("ministries", 300, *range(1000, 1079), 11)
    _, made = begin(("morning", 300), ("noon", 302))
    assert made.status == "succeeded" and "unusable=1," in made.summary
    step, result = run_next()
    assert result.status == "failed" and not result.crashed
    assert result.reason == (
        f"Ministry 300 {MOST}. What it fills was left alone. It is used by a choir "
        "rule with no name."
    )
    assert parish.FILLED == {"noon": []}


def test_a_ministry_is_judged_by_the_terms_that_count_today():
    """Somebody known whose term has ended doesn't make it usable, as everyone
    who is in it now would be removed. Nor do ended terms spoil one: nobody is in
    it now."""
    strangers("ministries", 300, 97, 98, 99)
    parish.ANSWERS["ministry/300/minister/list"].append(
        parish.term(11, "x", "2000-01-01", "2001-01-01")
    )
    strangers("ministries", 302, 97, 98, 99, end="2001-01-01")
    given = read()
    with pytest.raises(data.Unusable):
        given.ministries[300]
    assert given.ministries[302].rows == ()


def test_a_ministry_whose_terms_have_all_ended_is_an_ordinary_empty_one():
    """Everybody on it is known, and nobody is in it now. What it fills is
    emptied, as it should be."""
    strangers("ministries", 300, 11, 12, 14, end="2001-01-01")
    _, made = begin(("morning", 300))
    assert "unknown=0," in made.summary and "unusable=0," in made.summary
    step, result = run_next()
    assert result.status == "succeeded", result.reason
    assert parish.FILLED == {"morning": []}


def test_eighty_people_of_one_ministry_do_not_vanish():
    """They are few among the rows of all. What the ministry fills stays as it
    is, with the rest of its choir, and the run says why."""
    parish.ANSWERS["ministry/301/minister/list"] = [
        parish.term(14, "x", "2000-01-01") for _ in range(900)
    ]
    strangers("ministries", 300, *range(1000, 1080))
    _, made = begin(("morning", 300), ("morning", 302), ("noon", 302))
    assert made.status == "succeeded" and "unknown=80," in made.summary
    step, result = run_next()
    assert result.status == "failed" and not result.crashed
    assert result.reason == (
        f"Ministry 300 {NONE}. What it fills was left alone. It is used by a choir "
        "rule with no name."
    )
    # It is there, so nobody is told to look for it.
    for gone in ("missing", "no longer found", "can't be found"):
        assert gone not in result.reason
    assert parish.FILLED == {"noon": []}


def test_a_small_kind_does_not_hide_behind_a_large_one():
    """80 rows of workgroups beside 900 of ministries are only 8%."""
    only("ministries", *[11] * 900)
    only("member workgroups", *range(1000, 1080))
    assert "member workgroups name" in failure()


def test_the_share_counts_for_a_kind_that_names_somebody_known_too():
    """12 of 20, which are few among all."""
    only("ministries", *[11] * 900)
    only("member workgroups", *[99] * 12, *[11] * 8)
    assert "don't have: 12 of 20 entries" in failure()


def test_a_few_unknown_in_each_kind_are_judged_together_as_well():
    """None of them has ten, and together they have too many."""
    only("ministries", *[99] * 7, *[11] * 30)
    only("member workgroups", *[99] * 7, *[11] * 30)
    assert failure() == (
        "ParishSoft's ministries and workgroups name people or families whom its "
        "own lists of active ones don't have: 14 of 75 entries."
    )


def test_a_member_and_a_family_of_one_number_are_two():
    """Also where nobody at all is known."""
    only("ministries")
    only("member workgroups", 98, 99)
    only("family workgroups", 99)
    assert "ministries and workgroups name" in failure()


@pytest.mark.parametrize(
    ("unknown", "known", "fails"),
    [(9, 1, False), (10, 90, False), (10, 89, True), (11, 99, False), (99, 1, True)],
)
def test_too_many_rows_of_unknown_people_fail_the_download(unknown, known, fails):
    """Ten or more, and more than a tenth, of the whole download. So a small
    roster of people who have gone stops nothing."""
    parish.CHOICE = RosterChoice(member_workgroups={200, 201})
    parish.ANSWERS["members/workgroup/200/list"] = [{"memberId": 99}] * unknown
    parish.ANSWERS["members/workgroup/201/list"] = [{"memberId": 11}] * known
    step, result = begin()
    assert result.status == ("failed" if fails else "succeeded")
    assert not fails or f"{unknown} of {unknown + known} entries" in result.reason


@pytest.mark.parametrize(
    ("endpoint", "named"),
    [
        ("ministry/300/minister/list", "Ministry 300 has a row that names no member"),
        ("members/workgroup/200/list", "Member workgroup 200 has a row that names no"),
        ("families/workgroup/100/list", "workgroup 100 has a row that names no family"),
    ],
)
def test_a_row_that_names_nobody_at_all_fails_the_download(endpoint, named):
    """One is enough, until a real answer has shown what is usual."""
    parish.ANSWERS[endpoint].append({"startDate": "2000-01-01"})
    assert named in failure()


@pytest.mark.parametrize(
    ("name", "what"),
    [
        *((name, "members") for name in sorted(data.Member.KEPT)),
        *((name, "families") for name in sorted(data.Family.KEPT)),
    ],
)
def test_a_field_that_no_record_has_fails_the_download(name, what):
    """Without it everyone would seem to have, say, no address."""
    full = parish.loaded()
    table = full.members if what == "members" else full.families
    for record in table.values():
        del record[name]
    with pytest.raises(StepFailed) as raised:
        data.store(SimpleNamespace(), full, today=parish.TODAY)
    assert raised.value.reason == (
        f"ParishSoft's {what} came without {name}, which Sync needs."
    )


@pytest.mark.parametrize("endpoint", ["families/search", "members/search"])
def test_no_families_or_members_fail_the_download(endpoint):
    """Nobody would be left anywhere."""
    parish.ANSWERS[endpoint] = []
    assert failure().startswith("ParishSoft lists no active ")


def test_no_address_for_anybody_fails_the_download():
    """The field is there, and empty. One address is enough."""
    for row in parish.ANSWERS["members/search"]:
        row["emailAddress"] = "" if row["memberStatus"] == "Active" else "x@example.org"
    assert failure() == "ParishSoft has no email address for any active member."


# ---- What the download may get wrong -----------------------------------------


def test_data_without_a_choice_is_refused():
    """Else every roster would be reported as one that wasn't asked for."""
    parish.CHOICE = None
    with pytest.raises(ValueError, match="without a choice"):
        data.store(SimpleNamespace(), parish.loaded(), today=parish.TODAY)


def test_what_is_loaded_is_fixed(monkeypatch):
    """Only the day is the caller's, and it is the same for both halves. The
    rosters are those that the readers want, each among its own kind."""
    asked, day = [], dt.date(2031, 5, 4)
    monkeypatch.setattr(
        data,
        "load_families_and_members",
        lambda client, **options: asked.append((client, options)) or "loaded",
    )
    monkeypatch.setattr(data, "store", lambda ctx, loaded, today: (ctx, loaded, today))
    monkeypatch.setattr(data, "store_names", lambda *given: None)
    uses = {Use("ps_ministry", 300), Use("ps_member_workgroup", 200)}
    uses |= {Use("ps_family_workgroup", 100), Use("google_group", "a@example.org")}
    ctx = SimpleNamespace(wanted=Wanted(frozenset(uses), {}))
    given = data.make(
        ctx, parish.Client, source=data.source(), today=day, progress=print
    )
    assert given == (ctx, "loaded", day)
    assert asked == [
        (
            parish.Client,
            {
                "active_only": True,
                "parishioners_only": False,
                "rosters": RosterChoice(
                    ministries={300}, member_workgroups={200}, family_workgroups={100}
                ),
                "today": day,
                "rows_follow_member": True,
                "progress": print,
            },
        )
    ]


@pytest.mark.parametrize(
    "term", [("2000-01-01", "2031-05-05"), ("2031-05-05", None)], ids=["ends", "begins"]
)
@pytest.mark.parametrize(
    ("day", "right"),
    [(dt.date(2031, 5, 4), True), (dt.date(2031, 5, 5), False)],
)
def test_another_day_than_the_loaders_is_refused(day, right, term):
    """Where it makes a difference: Dan's term ends or begins on May 5."""
    parish.ANSWERS["ministry/301/minister/list"] = [parish.term(14, "x", *term)]
    ctx = ctx_of()
    if right:
        data.store(ctx, parish.loaded(), today=day)
        return
    with pytest.raises(ValueError, match="another day"):
        data.store(ctx, parish.loaded(), today=day)


def test_data_that_lost_rows_with_a_family_is_refused():
    """As it was loaded without ``rows_follow_member``."""
    parish.ANSWERS["families/search"].append(parish.family(3, famGroupID=11))
    parish.ANSWERS["families/group/lookup/list"].append(
        {"famGroupID": 11, "famGroup": "Inactive"}
    )
    parish.ANSWERS["ministry/301/minister/list"][0]["familyId"] = 3
    with pytest.raises(ValueError, match="rows_follow_member"):
        data.store(
            SimpleNamespace(),
            parish.loaded(rows_follow_member=False),
            today=parish.TODAY,
        )


def test_a_member_without_a_status_counts_as_active():
    """As in the old tools, which leave out the inactive and the deceased alone. A
    few of a real parish's members have none."""
    for number, status in ((11, None), (12, "")):
        found = parish.ANSWERS["members/search"][number - 11]
        assert found["memberDUID"] == number
        found["memberStatus"] = status
    given = read()
    assert list(given.members) == [11, 12, 14]
    assert given.members[11]["memberStatus"] is None
    assert [who for who, _ in people(given.ministries[300])] == [11, 11, 12]


@pytest.mark.parametrize("who", ["members", "families"])
def test_data_with_somebody_inactive_is_refused(who):
    """They would be added to groups again."""
    full = parish.loaded()
    if who == "members":
        full.members[11]["memberStatus"] = "Inactive"
    else:
        full.families[2]["py family group"] = "Inactive"
    with pytest.raises(ValueError, match="inactive"):
        data.store(SimpleNamespace(), full, today=parish.TODAY)


# ---- A job that reads it -----------------------------------------------------


def test_a_rule_that_was_changed_meanwhile_is_left_alone_without_a_failure():
    """With the rest of what fills the same choir. The others go on, and the
    summary says so."""
    parish.CHOICE = None  # what the settings name as the download starts
    begin(("morning", 300), ("noon", 300), ("evening", 302))
    save(("morning", 300), ("morning", 301), ("noon", 300), ("evening", 302), number=2)
    step, result = run_next()
    assert result.status == "succeeded"
    assert result.summary == (
        "Done. 1 rule was changed while the ParishSoft data was loaded. It is used "
        "from the next run on, and until then what it fills stays as it is."
    )
    names = ["Annie Example", "Annie Example", "Bob Example"]
    assert {"noon": names, "evening": []} == parish.FILLED


def test_only_what_the_settings_name_is_asked_for(monkeypatch):
    """The whole way, without a choice of the test's own."""
    parish.CHOICE, asked = None, []
    get = parish.Client.get
    monkeypatch.setattr(
        parish.Client, "get", lambda *args, **more: asked.append(args[1]) or get(*args)
    )
    monkeypatch.setattr(parish.Client, "get_paginated", parish.Client.get)
    _, result = begin(("morning", 300), ("noon", 999))
    assert result.status == "succeeded", result.reason
    assert "ministry/300/minister/list" in asked
    assert not [each for each in asked if "30" in each and "300" not in each]
    assert not [each for each in asked if "workgroup" in each]


@pytest.mark.parametrize(
    ("number", "module"), [(1, "choirs"), (None, "choirs"), (5, "somebody")]
)
def test_a_roster_that_was_overlooked_fails_the_step(number, module):
    """The download went by these same settings, or didn't know of the module.
    Left alone, the rule would be so in every run."""
    parish.CHOICE = None
    step, _ = begin(("morning", 300))
    given = given_to(step, number, module)
    assert people(given.ministries[300])
    with pytest.raises(data.Overlooked) as raised:
        given.ministries[301]
    assert not isinstance(raised.value, data.NotLoaded)
    assert raised.value.reason == (
        "Ministry 301 wasn't part of this run's ParishSoft download, although this "
        "job needs it. This is a mistake in Sync."
    )


def test_an_overlooked_roster_ends_the_readers_step(monkeypatch):
    """Although it catches ``NotLoaded``."""
    parish.CHOICE = None
    monkeypatch.setattr(data, "choice", lambda wanted: RosterChoice())
    begin(("morning", 300))
    _, result = run_next()
    assert result.status == "failed" and not result.crashed
    assert "This is a mistake in Sync." in result.reason and parish.FILLED == {}


def test_a_rule_whose_ministry_is_gone_fails_the_step_after_the_others():
    """The job caught it, and the step fails all the same. What a healthy rule
    adds to the same choir waits too."""
    parish.CHOICE = RosterChoice(ministries={300, 999})
    begin(("morning", 300), ("morning", 999), ("noon", 300))
    step, result = run_next()
    assert result.status == "failed" and "Ministry 999" in result.reason
    assert list(parish.FILLED) == ["noon"]


def test_what_a_summary_says_of_rules_left_alone():
    """Nothing without any, and several in the plural."""
    assert data.left_alone(0) == []
    assert data.left_alone(2) == [
        "2 rules were changed while the ParishSoft data was loaded. They are used "
        "from the next run on, and until then what they fill stays as it is."
    ]


def test_an_address_that_is_none_is_dropped_as_in_the_tools():
    """The shared helper's own warning names the member by ID."""
    parish.ANSWERS["members/search"][0]["emailAddress"] = "a@example.org; b,c"
    ann = read().members[11]
    log = logging.getLogger("test")
    assert parishsoft.member_sync_email_addresses(ann, log) == ["a@example.org"]
