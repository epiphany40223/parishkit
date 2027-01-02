"""Choosing several references in one field (#2217; modules spec, "Pickers";
Sync UI spec, "Entity picker"), against a made-up module whose records hold
lists of ministries and calendars (``fake_module.planned.TEAMS``).

No service is asked: each test says what one answered (``names.saw``).
"""

import html as markup
import re
from datetime import timedelta

import pytest
from django.conf import settings as configured
from django.utils import timezone

from parishkit.sync.core.models import CoreSettings
from parishkit.sync.modules import (
    lookups,
    names,
    pickers,
    references,
    registry,
    schema,
    storage,
)
from parishkit.sync.modules.names import Found
from parishkit.sync.modules.references import Use
from parishkit.sync.secrets import credentials, slots

from .test_modules_hooks import add
from .test_modules_lookups import asked, connect  # noqa: F401
from .test_modules_pickers import answer, poll, reads, state
from .test_modules_table import SCRIPT, body
from .test_modules_unions import post, sent

MODULE = "teams"
ADMIN = "admin@example.org"
PAGE = f"/modules/{MODULE}/"
READS = "f-ministries-list-reads"
GONE = "No longer found in ParishSoft, or no longer shared with Sync's account"

pytestmark = pytest.mark.django_db


ELSEWHERE = "came from another organization's list."


def install(settings):
    """Install the module, with both its credentials and the organization."""
    settings.SYNC_MODULES = ["sync.fake_module.planned.TEAMS"]
    lookups.reset()
    connect(MODULE)
    name, errors = credentials.save(
        "api_key", {"key": "made-up"}, label="ParishSoft", actor=ADMIN
    )
    assert errors == {}
    slots.bind("core", "parishsoft", name, actor=ADMIN)
    CoreSettings.objects.update_or_create(
        pk=1, defaults={"parishsoft_organization_id": 7}
    )


@pytest.fixture(autouse=True)
def teams(settings):
    """The module, with no lookup remembered."""
    install(settings)
    yield
    lookups.reset()


@pytest.fixture
def ministries(monkeypatch):
    """Ministries that ParishSoft never is asked for. They can be looked up by
    their ID here, as calendars can, so that the tests of a field for several
    have both."""
    monkeypatch.setitem(lookups.LISTERS, "ps_ministry", "nowhere.every")
    monkeypatch.setitem(lookups.READERS, "ps_ministry", "nowhere.read")
    monkeypatch.setitem(pickers.WHERE_IDS, "ps_ministry", "")


def saw(found, gone=(), ago=0, kind="ps_ministry"):
    """Store what the service called some entities, so many days ago."""
    named = {each: Found(name) for each, name in found.items()}
    when = timezone.now() - timedelta(days=ago)
    names.saw(kind, named, asked=when, complete=False, gone=gone)


def team(*ministries, **fields):
    """Add a team; return its page."""
    record = add(MODULE, "teams", name="Hosts", ministries=list(ministries), **fields)
    return f"{PAGE}teams/{record}/"


def stored(address, field="ministries"):
    """A team's list as the newest revision stores it."""
    record = address.split("/")[-2]
    return storage.find(storage.newest(MODULE).document, "teams", record)[1][field]


def proof(number, name, when=None, organization=7):
    """A ministry's proof as the picker's list carries it."""
    use = Use("ps_ministry", number)
    pick = pickers.Pick(use, Found(name), when or timezone.now(), organization)
    return pickers.proof(MODULE, pick)


def move(organization):
    """Confirm another organization, as Settings does."""
    CoreSettings.objects.update(parishsoft_organization_id=organization)


def choose(client, address, *ids, proofs=(), **changes):
    """Save a team with these ministries chosen."""
    data = sent(body(client.get(address)), ministries="\r\n".join(map(str, ids)))
    data["pick:ministries"] = ["\r\n".join(proofs)]
    return post(client, address, data | {f"cfg:{k}": v for k, v in changes.items()})


def chips(html, field="ministries", missing=False):
    """The chips of a field, by ID: what each says."""
    start = html.index(f'id="f-{field}"')
    part = html[start : html.index("data-picker-every", start)]
    kind = "picker-chip picker-chip-missing" if missing else "picker-chip"
    found = re.findall(
        rf'<li class="{kind}" data-picker-chip="([^"]+)"[^>]*>(.*?)</li>', part
    )
    return {each: text_of(inside) for each, inside in found}


def text_of(html):
    """What is read of some HTML: without what is hidden."""
    html = re.sub(r"<span[^>]* hidden>[^<]*</span>", "", html)
    return " ".join(markup.unescape(re.sub("<[^>]+>", "", html)).split())


# ---- What the field shows ------------------------------------------------------


def test_each_has_a_chip_by_name(signed_in, ministries):
    """Two of a name show their IDs, and one without a name goes by its own.
    How many there are is said as it changes."""
    address = team(30, 10, 20, 40)
    saw({10: "ushers", 20: "Lectors", 30: "Lectors"})
    html = body(signed_in.get(address))
    assert list(chips(html).items()) == [
        ("20", "Lectors 20"),
        ("30", "Lectors 30"),
        ("40", "Ministry 40"),
        ("10", "ushers"),
    ]
    assert '<span data-line-part="outcome" role="status">4 chosen</span>' in html
    assert 'aria-label="Remove ushers"' in html
    assert 'name="cfg:ministries" value="30\n10\n20\n40"' in html
    assert ">None chosen</span>" in html  # the calendars
    # No words for missing ones, as none is; and what the filter works on.
    assert html.count("data-picker-gone hidden>") == html.count("data-picker-gone")
    assert 'aria-controls="f-ministries-before f-ministries-list"' in html


def test_every_missing_one_is_marked(signed_in, ministries):
    """The table names five; the page each one, first and under the words, in
    a union and a list of unions too."""
    lost = range(1, 9)
    source = {"type": "ministries", "ministries": [1, 9]}
    address = team(9, *lost, source=source, sources=[source])
    saw({each: f"Choir {each}" for each in range(1, 10)})
    saw({}, gone=lost)
    html = body(signed_in.get(address))
    assert chips(html, missing=True) == {str(each): f"Choir {each}" for each in lost}
    assert chips(html) == {"9": "Choir 9"}
    for field in (
        "source--ministries--ministries",
        "sources--0--ministries--ministries",
    ):
        assert chips(html, field, missing=True) == {"1": "Choir 1"}
        assert chips(html, field) == {"9": "Choir 9"}
    assert html.count(f"{GONE}:</span>") == 3
    assert html.count("data-picker-gone>") == 3
    assert "and 3 more" in body(signed_in.get(PAGE))


def ask(client, **data):
    """Open the ministries' picker."""
    headers = {**SCRIPT, "X-ParishKit-Region": "f-ministries-list"}
    given = {"kind": "ps_ministry", **data}
    return client.post(f"{PAGE}choices/", given, headers=headers)


def test_ministries_have_no_search_by_id(signed_in, asked):  # noqa: F811
    """ParishSoft's pages don't show the number, and its list is whole."""
    html = body(signed_in.get(team(1)))
    part = html[html.index('id="f-ministries-panel"') :]
    assert '<div class="picker-by-id" hidden>' in part[: part.index("</fieldset>")]
    assert part[: part.index("</fieldset>")].count('"Filter by name"') == 1
    assert "ParishSoft has no ministries for your parish." in html
    rooms = html[html.index('id="f-rooms-panel"') :]  # calendars have one
    assert '<div class="picker-by-id">' in rooms[: rooms.index("</fieldset>")]
    assert ask(signed_in, id="4417").status_code == 404 and asked == []


def test_a_list_is_the_organizations(signed_in, asked):  # noqa: F811
    """What was listed for another one isn't offered again, nor shown by a
    read; once the first one is back, its list is right again."""
    first = ask(signed_in)
    ask(signed_in)
    assert len(asked) == 1  # the same one
    answer(asked[0], {10: Found("Ushers")})
    move(8)
    words = lookups.CHANGED.format(where="ParishSoft")
    assert state(reads(signed_in, poll(first), READS)) == ("failed", words)
    assert state(ask(signed_in))[0] == "running"
    assert len(asked) == 2
    move(7)
    again = ask(signed_in)
    assert state(again)[0] == "done" and len(asked) == 2
    shown = re.search(r'data-proof="([^"]+)"', body(again))[1]
    assert pickers.read_proof(MODULE, shown).organization == 7


def test_what_another_organization_showed_isnt_saved(signed_in):
    """The organization was changed between the list and the save. A second
    Save is refused too, until it is chosen again."""
    address = team(10)
    saw({10: "Ushers"})
    move(8)
    chosen = proof(20, "Lectors")
    for _ in range(2):
        refused = choose(signed_in, address, 10, 20, proofs=[chosen])
        assert refused.status_code == 400
        html = markup.unescape(body(refused))
        assert f"Choose Lectors again, or remove it: it {ELSEWHERE}" in html
        assert f'data-proof="{chosen}"' in html
        assert chips(html) == {"10": "Ushers", "20": "Lectors"}
    assert stored(address) == [10]
    move(7)  # back again: it is this one's after all
    assert choose(signed_in, address, 10, 20, proofs=[chosen]).status_code == 200
    assert stored(address) == [10, 20]


def test_those_of_another_organization_are_named_as_they_were_chosen(signed_in):
    """Apart from those that nobody looked up, five at most."""
    address = team(10)
    move(8)
    people = ["Lectors", "Ushers", "Cantors", "Sacristans", "Greeters", "Ringers"]
    proofs = [proof(number, name) for number, name in enumerate(people, 20)]

    def words(*ids):
        """What the field says to these."""
        refused = choose(signed_in, address, *ids, proofs=proofs)
        assert refused.status_code == 400
        return markup.unescape(body(refused))

    two = f"Choose Lectors and Ushers again, or remove them: they {ELSEWHERE}"
    assert two in words(20, 21)
    assert f"Choose Ministry 90 again: Sync can't tell that it exists. {two}" in words(
        20, 90, 21
    )
    every = "Lectors, Ushers, Cantors, Sacristans, Greeters and 1 more"
    assert f"Choose {every} again, or remove them" in words(*range(20, 26))


@pytest.mark.parametrize("now", [7, 8])
def test_a_field_for_one_says_where_its_choice_came_from(settings, now):
    """Its name stands in the field, above the words."""
    here = "sync.fake_module.planned"
    settings.SYNC_MODULES = [f"{here}.DOWNLOAD", f"{here}.ROSTERS"]
    move(now)
    node = schema.collections(registry.tree("rosters"))["rosters"].item
    use = Use("ps_member_workgroup", 200)
    pick = pickers.Pick(use, Found("Readers"), timezone.now(), 7)
    picks = pickers.sent("rosters", {"pick:x": pickers.proof("rosters", pick)})
    part = {"target": {"type": "workgroup", "base": 200, "leader": None}}
    wrong = pickers.unknown(node, part, {}, picks)
    assert list(wrong.values()) == ([] if now == 7 else [pickers.ELSEWHERE])


def test_an_older_configs_number_is_no_excuse(signed_in):
    """Ministry 20 was in the config once. Chosen from another organization's
    list it may be any other here. What is as it was stays. The chip has the
    name by which the person chose it, not the other one's."""
    address = team(10)
    team(20)
    saw({20: "Bell Choir"})
    move(8)
    refused = choose(signed_in, address, 10, 20, proofs=[proof(20, "Lectors")])
    assert refused.status_code == 400 and stored(address) == [10]
    assert chips(body(refused))["20"] == "Lectors"
    ours = proof(20, "Bell Choir", organization=8)
    both = [ours, proof(20, "Lectors")]
    assert choose(signed_in, address, 10, 20, proofs=both).status_code == 200
    assert references.name(Use("ps_ministry", 20)) == "Bell Choir"


def check(*numbers):
    """Start a check of these ministries."""
    return lookups.start(MODULE, "ps_ministry", numbers, lambda: "x")


@pytest.mark.parametrize("back", [False, True])
def test_a_check_of_another_organization_makes_nothing_missing(
    asked,  # noqa: F811
    monkeypatch,
    back,
):
    """The organization was changed between the question and the answer. It is
    asked about the one it began with, so if that is back, it counts."""
    team(10)
    saw({10: "Lectors"})
    numbers = []

    def read(kind, credential, organization, ids, ends):
        """A whole list without that ministry; changed while it came."""
        numbers.append(organization)
        move(7 if back else 8)
        return lookups.Answer({11: Found("Ushers")}, whole=True)

    monkeypatch.setattr(lookups, "import_string", lambda path: read)
    former = check(10)
    move(8)
    assert check(10) is not former  # nobody joins it
    lookups.attempt(former, frozenset([10]), "x")
    assert numbers == [7]
    missing = references.broken({Use("ps_ministry", 10)}).missing
    if back:
        assert former.state == lookups.DONE and missing
    else:
        assert former.words == lookups.CHANGED.format(where="ParishSoft")
        assert former.state == lookups.FAILED and not missing


def test_ministries_wait_for_the_organization(signed_in):
    """Change and Check now say so, with a link to where it is confirmed."""
    CoreSettings.objects.update(parishsoft_organization_id=None)
    link = 'href="/settings/parishsoft/">ParishSoft in Settings</a>'
    for address in (team(1), PAGE):
        html = markup.unescape(body(signed_in.get(address)))
        assert lookups.NO_ORGANIZATION in html and link in html
    slots.unbind("core", "parishsoft", actor=ADMIN)  # the key comes first
    html = body(signed_in.get(PAGE))
    assert "Choose the ParishSoft key first." in html and link not in html


def test_a_list_that_has_no_picker_is_marked_too(signed_in, monkeypatch):
    """Each kind comes with its module: until then nothing can be removed,
    nor is anything sent."""
    monkeypatch.delitem(lookups.LISTERS, "ps_ministry")
    address = team(1, 2)
    saw({1: "Choir", 2: "Ushers"})
    saw({}, gone=[2])
    html = body(signed_in.get(address))
    assert chips(html, missing=True) == {"2": "Ushers"}
    assert chips(html) == {"1": "Choir"}
    assert "cfg:ministries" not in html and 'id="f-ministries-panel"' not in html
    assert references.PICKERS in html
    assert choose(signed_in, address, 5, name=["Others"]).status_code == 200
    assert stored(address) == [1, 2]


@pytest.mark.parametrize("ago, note", [(0, " was Choir"), (29, " was Choir"), (31, "")])
def test_a_rename_is_told_for_30_days(signed_in, ministries, ago, note):
    """Beside the new name, whatever it holds."""
    address = team(1, 2)
    row = names.EntityName.objects
    row.update(registered_at=timezone.now() - timedelta(days=90))
    saw({1: "Choir", 2: "Ushers"}, ago=60)
    saw({1: "<Singers>", 2: "Ushers"}, ago=ago)
    html = body(signed_in.get(address))
    assert chips(html) == {"1": f"<Singers>{note}", "2": "Ushers"}


def test_a_single_one_tells_its_rename_too(signed_in, settings):
    """One and several behave alike."""
    settings.SYNC_MODULES = ["sync.fake_module.planned.BUILDINGS"]
    record = add("buildings", "buildings", main="hall@example.org")
    saw({"hall@example.org": "Hall"}, kind="calendar")
    saw({"hall@example.org": "Assembly Hall"}, kind="calendar")
    html = body(signed_in.get(f"/modules/buildings/buildings/{record}/"))
    assert "data-picker-was>was Hall</span>" in html


def test_the_first_twelve_are_shown_until_all_are_asked_for(signed_in, ministries):
    """Each is on the page; the style sheet hides those after the twelfth."""
    for number, hidden in ((12, True), (13, False)):
        html = body(signed_in.get(team(*range(1, number + 1))))
        button = re.search(r"<button[^>]*data-picker-every( hidden)?>([^<]*)<", html)
        assert bool(button[1]) is hidden
        assert button[2] == f"Show all {number}"


def test_the_plural_of_each_kind():
    """Y becomes ies: no panel lists "ministrys"."""
    assert {kind.several for kind in references.KINDS.values()} == {
        "ministries",
        "member workgroups",
        "family workgroups",
        "lists",
        "Google Groups",
        "calendars",
        "files",
    }


# ---- Saving ----------------------------------------------------------------------


def test_several_are_chosen_in_one_save(signed_in, ministries):
    """In the order sent, as numbers, with their names."""
    address = team(3)
    saw({3: "Choir"})
    proofs = [proof(1, "Lectors"), proof(2, "Ushers")]
    assert choose(signed_in, address, 3, 1, 2, proofs=proofs).status_code == 200
    assert stored(address) == [3, 1, 2]
    assert chips(body(signed_in.get(address))) == {
        "3": "Choir",
        "1": "Lectors",
        "2": "Ushers",
    }


def test_all_can_be_removed_and_none_has_to_change(signed_in, ministries):
    """An untouched list stays as it is stored."""
    address = team(3, 1)
    assert choose(signed_in, address, 3, 1, name=["Others"]).status_code == 200
    assert stored(address) == [3, 1] and stored(address, "name") == "Others"
    assert choose(signed_in, address).status_code == 200
    assert stored(address) == []


def test_one_that_is_stored_twice_is_one(signed_in, ministries):
    """Its one chip removes it. A save that leaves the list alone keeps it as
    it is stored; one that changes it drops what repeats, whoever sent it."""
    address = team(3, 1, 3, rooms=["Hall@example.org", "hall@example.org"])
    html = body(signed_in.get(address))
    assert list(chips(html)) == ["1", "3"] and ">2 chosen</span>" in html
    assert 'name="cfg:ministries" value="3\n1"' in html
    assert list(chips(html, "rooms")) == ["Hall@example.org"]
    assert post(signed_in, address, sent(html, name="Others")).status_code == 200
    assert stored(address) == [3, 1, 3] and stored(address, "name") == "Others"
    proofs = [proof(2, "Ushers")]
    again = choose(signed_in, address, 3, 1, 2, 3, 2, proofs=proofs)
    assert again.status_code == 200 and stored(address) == [3, 1, 2]


def test_two_ids_that_differ_only_by_case_are_one(signed_in):
    """The first of them is kept: on the page, and by a save that changes the
    list. A ministry's ID is a number, which has no case."""
    upper, lower, attic = "Hall@example.org", "hall@example.org", "attic@example.org"
    address = team(rooms=[lower, upper, attic])
    html = body(signed_in.get(address))
    assert f'name="cfg:rooms" value="{lower}\n{attic}"' in html
    assert list(chips(html, "rooms")) == [attic, lower] and ">2 chosen</span>" in html
    changed = sent(html, rooms=f"{attic}\r\n{upper}\r\n{lower}")
    assert post(signed_in, address, changed).status_code == 200
    assert stored(address, "rooms") == [attic, upper]


def test_a_refused_form_can_be_saved_once_it_is_put_right(signed_in, ministries):
    """With the proofs that it brought back: nothing is chosen again."""
    address = team(3)
    saw({3: "Choir"})
    proofs = [proof(1, "Lectors"), proof(2, "Ushers")]
    refused = choose(signed_in, address, 3, 1, 2, 8, proofs=proofs)
    assert refused.status_code == 400 and stored(address) == [3]
    data = sent(body(refused), ministries="3\r\n1\r\n2")
    assert data["pick:ministries"] == ["\n".join(proofs)]
    assert post(signed_in, address, data).status_code == 200
    assert stored(address) == [3, 1, 2]
    assert chips(body(signed_in.get(address)))["2"] == "Ushers"


def test_those_that_nobody_looked_up_are_named(signed_in, ministries):
    """Of the others the refused form keeps the names and the proofs."""
    address = team(3)
    saw({3: "Choir"})
    known = proof(1, "Lectors")
    refused = choose(signed_in, address, 3, 1, 8, 7, proofs=[known])
    assert refused.status_code == 400 and stored(address) == [3]
    html = body(refused)
    words = "Choose Ministry 8; Ministry 7 again: Sync can't tell that they exist."
    assert words in markup.unescape(html)
    assert chips(html)["1"] == "Lectors"
    assert f'data-proof="{known}"' in html
    assert f'name="pick:ministries" value="{known}"' in html
    html = markup.unescape(body(choose(signed_in, address, 3, 8)))
    assert "Choose Ministry 8 again: Sync can't tell that it exists." in html
    html = markup.unescape(body(choose(signed_in, address, *range(10, 17))))
    assert "; Ministry 14 and 2 more again: " in html and "Ministry 15 " not in words


def test_what_is_no_id_is_refused(signed_in, ministries):
    """Sent by something else than the page."""
    address = team(3)
    assert choose(signed_in, address, 3, "choir").status_code == 400
    assert stored(address) == [3]


def test_one_just_chosen_isnt_marked_missing(signed_in, ministries):
    """The service showed it just now, whatever an older answer said."""
    address = team(1)
    saw({1: "Lectors"})
    saw({}, gone=[1])
    refused = choose(signed_in, address, 1, 8, proofs=[proof(1, "Lectors")])
    assert refused.status_code == 400
    html = body(refused)
    assert chips(html, missing=True) == {}
    assert chips(html) == {"1": "Lectors", "8": "Ministry 8"}


def test_they_are_chosen_in_a_union_and_a_list_of_unions(signed_in, ministries):
    """Each field with its own proofs."""
    source = {"type": "ministries", "ministries": []}
    address = team(source=source, sources=[source])
    data = sent(
        body(signed_in.get(address)),
        source__ministries__ministries="1",
        sources__0__ministries__ministries="1\r\n2",
    )
    data["pick:source.ministries.ministries"] = [proof(1, "Lectors")]
    both = [proof(1, "Lectors"), proof(2, "Ushers")]
    data["pick:sources.0.ministries.ministries"] = ["\r\n".join(both)]
    assert post(signed_in, address, data).status_code == 200
    assert stored(address, "source")["ministries"] == [1]
    assert stored(address, "sources")[0]["ministries"] == [1, 2]


def test_two_thousand_are_saved_at_once(signed_in, ministries, monkeypatch):
    """Well within what one request may hold, and with one answer stored."""
    address = team()
    number, when = 2000, timezone.now()
    ids = range(10_000, 10_000 + number)
    proofs = [proof(each, f"A ministry with a long name {each}", when) for each in ids]
    assert len("\r\n".join(proofs)) < configured.DATA_UPLOAD_MAX_MEMORY_SIZE / 2
    kept, calls = names.saw, []
    monkeypatch.setattr(
        names, "saw", lambda *args, **how: (calls.append(args), kept(*args, **how))
    )
    assert choose(signed_in, address, *ids, proofs=proofs).status_code == 200
    assert stored(address) == list(ids)
    assert len(calls) == 1 and len(calls[0][1]) == number
    html = body(signed_in.get(address))
    assert len(chips(html)) == number and ">Show all 2000</button>" in html
