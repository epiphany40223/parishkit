"""Choosing a calendar by name, and a form that reads a reference (#2217;
modules spec, "Pickers"; Sync UI spec, "Entity picker").

No service is asked and no thread started: ``asked`` holds each lookup until
the test ends it (``answer``).
"""

import html as markup
import logging
import re
from datetime import UTC, datetime, timedelta

import pytest
from django.utils import timezone

from parishkit.sync.modules import (
    forms,
    lookups,
    names,
    pickers,
    references,
    registry,
    storage,
)
from parishkit.sync.modules.lookups import Answer
from parishkit.sync.modules.names import Found
from parishkit.sync.modules.references import Use
from parishkit.sync.secrets import slots

from .test_modules_hooks import add
from .test_modules_lookups import (  # noqa: F401
    HALL,
    PRIVATE,
    ROOM,
    asked,
    clock,
    connect,
)
from .test_modules_table import SCRIPT, body
from .test_modules_unions import post, sent

MODULE = "buildings"
ADMIN = "admin@example.org"
PAGE = f"/modules/{MODULE}/"
CHOICES = f"{PAGE}choices/"
LIST = {**SCRIPT, "X-ParishKit-Region": "f-main-list"}
ONE = {**SCRIPT, "X-ParishKit-Region": "f-main-one"}
CHAPEL = Use("calendar", "chapel@example.org")
LOADING = "Loading calendars from Google Calendar…"

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def buildings(settings):
    """Install the module, and two planned ones, with a credential each."""
    here = "sync.fake_module.planned"
    settings.SYNC_MODULES = [f"{here}.BUILDINGS", f"{here}.CALENDARS"]
    lookups.reset()
    name = connect()
    slots.bind(MODULE, "google", name, actor=ADMIN)
    yield name
    lookups.reset()


def answer(begun, found=None, words="", when=None, **more):
    """End a lookup with what the service found, or with why it failed."""
    lookup = begun[0]
    with lookups._lock:
        if found is None:
            lookups.settle(lookup, lookups.FAILED, words)
            return
        lookups.hold(lookup, Answer(found, **more), when or timezone.now())
        lookups.settle(lookup, lookups.DONE, "x")


def proof(use=CHAPEL, name="Chapel", module=MODULE, when=None):
    """A proof as the picker's list carries it."""
    return pickers.proof(module, pickers.Pick(use, Found(name), when or timezone.now()))


def building(**fields):
    """Add a building; return its id."""
    return add(MODULE, "buildings", **{"main": HALL.id, **fields})


def address(record_id):
    """A building's page."""
    return f"{PAGE}buildings/{record_id}/"


def stored(record_id):
    """A building as the newest revision stores it."""
    return storage.find(storage.newest(MODULE).document, "buildings", record_id)[1]


def choose(client, url, field="main", use=CHAPEL, with_=None, **changes):
    """Save a page's form with ``use`` chosen, and the proof ``with_``."""
    data = sent(body(client.get(url)), **{field: use.id if use else ""}, **changes)
    data[f"pick:{field.replace('__', '.')}"] = [with_ or ""]
    return post(client, url, data)


def state(response):
    """How a picker's lookup stands: its state and words."""
    found = re.search(
        r'data-picker-state="(\w+)" data-picker-words="([^"]*)"', body(response)
    )
    return found[1], markup.unescape(found[2])


def listed(response):
    """The entries an answer lists: ID, name and second line."""
    return [
        tuple(markup.unescape(part) for part in found)
        for found in re.findall(
            r'value="([^"]*)" data-picker-choice data-proof="[^"]+">.*?'
            r'picker-name">([^<]*)<.*?picker-sub">([^<]*)<',
            body(response),
        )
    ]


def poll(response):
    """Where an answer says to ask again."""
    found = re.search(r'data-poll="([^"]+)"', body(response))
    return markup.unescape(found[1]) if found else None


def ask(client, headers=LIST, **data):
    """Open a picker (or look an ID up)."""
    return client.post(CHOICES, {"kind": "calendar", **data}, headers=headers)


def reads(client, address, region="f-main-list-reads"):
    """One read of a region that reads itself."""
    return client.get(address, headers={**SCRIPT, "X-ParishKit-Region": region})


# ---- The list --------------------------------------------------------------


def test_the_list_comes_by_name_while_the_page_polls(signed_in, asked):  # noqa: F811
    """A POST asks and answers at once; a GET asks nothing. What can't be
    stored isn't offered, and one without a name goes by its ID."""
    first = ask(signed_in)
    assert state(first) == ("running", LOADING)
    ((lookup, ids, _),) = asked
    assert ids is None
    assert state(reads(signed_in, poll(first))) == ("running", LOADING)
    assert poll(reads(signed_in, poll(first))) is None  # no region in itself
    found = {
        HALL.id: Found("assembly Hall"),
        CHAPEL.id: Found("Chapel <b>"),
        "x y ": Found("Blank at its end"),
        ROOM.id: Found(""),
    }
    answer(asked[0], found)
    last = reads(signed_in, poll(first))
    assert state(last) == ("done", "")
    assert listed(last) == [
        (HALL.id, "assembly Hall", HALL.id),
        (ROOM.id, f"Calendar {ROOM.id}", ""),
        (CHAPEL.id, "Chapel <b>", CHAPEL.id),
    ]
    assert len(asked) == 1


def test_a_held_list_is_shown_at_once_until_the_credential_changes(
    signed_in,
    asked,  # noqa: F811
    buildings,
):
    """Opening a panel again asks nothing, nor does another person's; a new
    value of the credential does, and so does another credential."""
    ask(signed_in)
    answer(asked[0], {CHAPEL.id: Found("Chapel")})
    assert state(ask(signed_in)) == ("done", "")
    assert len(asked) == 1
    mark = slots.version(MODULE, "google")
    connect(MODULE, buildings)  # a new key for the same one
    assert slots.version(MODULE, "google") != mark
    assert state(ask(signed_in)) == ("running", LOADING)
    assert len(asked) == 2
    slots.unbind(MODULE, "google", actor=ADMIN)
    assert slots.version(MODULE, "google") == ""


def test_the_list_is_let_go_after_a_while(signed_in, asked, monkeypatch):  # noqa: F811
    """A timer drops it, as it may name people who are in no config."""
    timers = []

    class Timer:
        def __init__(self, *args):
            self.args = args

        def start(self):
            """Not really: the test calls the function."""
            timers.append(self.args)

    monkeypatch.setattr(lookups.threading, "Timer", Timer)
    first = ask(signed_in)
    answer(asked[0], {CHAPEL.id: Found(PRIVATE)})
    ((seconds, drop),) = timers
    assert seconds == lookups.HELD == 300
    drop()
    assert asked[0][0].answer is None
    assert state(reads(signed_in, poll(first))) == ("failed", lookups.INTERRUPTED)


def test_a_picker_and_check_now_dont_stand_in_each_others_way(asked):  # noqa: F811
    """Each has its own lookup of a kind, and its own wait."""
    check = lookups.start(MODULE, "calendar", [HALL.id], lambda: "x")
    opened = pickers.of_list(MODULE, "calendar", "1", lambda: "x")
    assert check is not opened
    assert lookups.out(MODULE, "calendar") is check
    one = pickers.of_one(MODULE, "calendar", "1", lambda: "x", "Hall@example.org")
    assert pickers.of_one(MODULE, "calendar", "1", lambda: "x", HALL.id) is one
    assert len(asked) == 3


def test_a_failed_list_says_why_and_can_soon_be_asked_for_again(
    signed_in,
    asked,  # noqa: F811
    clock,  # noqa: F811
):
    """After seconds, not half a minute: the person waits at the panel."""
    first = ask(signed_in)
    answer(asked[0], words="Google refused it.")
    assert state(reads(signed_in, poll(first))) == ("failed", "Google refused it.")
    again = ask(signed_in)
    assert again.status_code == 429
    assert "was asked a moment ago" in again.json()["message"]
    clock[0] += lookups.SOON
    assert state(ask(signed_in)) == ("running", LOADING)


def test_the_real_thread_holds_what_the_lister_read(monkeypatch):
    """``attempt`` calls a lister without IDs, and never says that what it
    answered is complete."""
    calls, saw = [], []

    def every(credential, ends):
        """Answer with one calendar."""
        calls.append((credential, ends))
        return Answer({CHAPEL.id: Found("Chapel")})

    monkeypatch.setattr(lookups, "import_string", lambda path: every)
    monkeypatch.setattr(names, "saw", lambda *args, **how: saw.append(how))
    lookup = lookups.Lookup(MODULE, "calendar", "list:1")
    lookups.attempt(lookup, None, "credential")
    assert calls == [("credential", lookup.ends)]
    assert lookup.answer.found == {CHAPEL.id: Found("Chapel")}
    assert lookup.asked == saw[0]["asked"]
    assert saw[0]["complete"] is False
    check = lookups.Lookup(MODULE, "calendar")
    monkeypatch.setattr(
        lookups, "import_string", lambda path: lambda c, ids, e: every(c, e)
    )
    lookups.attempt(check, frozenset([CHAPEL.id]), "credential")
    assert check.state == lookups.DONE
    assert check.answer is None  # Check now holds nothing


# ---- One by its ID ---------------------------------------------------------


def test_one_is_looked_up_by_its_id(signed_in, asked):  # noqa: F811
    """In its own region, with a proof as in the list."""
    first = ask(signed_in, ONE, id=f" {CHAPEL.id} ")
    assert state(first) == ("running", "Asking Google Calendar…")
    assert 'data-poll-status="f-main-one-status"' in body(first)
    assert asked[0][1] == {CHAPEL.id}
    answer(asked[0], {CHAPEL.id: Found("Chapel")})
    last = reads(signed_in, poll(first), "f-main-one-reads")
    assert listed(last) == [(CHAPEL.id, "Chapel", CHAPEL.id)]


@pytest.mark.parametrize(
    "more, words",
    [
        ({"gone": {CHAPEL.id}}, "Google Calendar shows no calendar with this ID"),
        ({"unsure": {CHAPEL.id}}, "Google Calendar gave no clear answer."),
    ],
)
def test_one_that_isnt_found_says_so(signed_in, asked, clock, more, words):  # noqa: F811
    """And offers nothing to choose. It may be shared a moment later: asked
    for again, the service is asked again, unlike for one that was found."""
    first = ask(signed_in, ONE, id=CHAPEL.id)
    answer(asked[0], {}, **more)
    how, said = state(reads(signed_in, poll(first), "f-main-one-reads"))
    assert how == "failed"
    assert said.startswith(words)
    clock[0] += lookups.SOON
    assert state(ask(signed_in, ONE, id=CHAPEL.id))[0] == "running"
    answer(asked[1], {CHAPEL.id: Found("Chapel")})
    clock[0] += lookups.SOON
    assert state(ask(signed_in, ONE, id=CHAPEL.id))[0] == "done"
    assert len(asked) == 2


@pytest.mark.parametrize("typed", ["", "  "])
def test_an_id_that_cant_be_one_is_refused(signed_in, asked, typed):  # noqa: F811
    """Before any service is asked."""
    refused = ask(signed_in, ONE, id=typed)
    assert refused.status_code == 400
    assert asked == []


def test_a_typed_id_is_read_in_its_kinds_own_type():
    """A number for ParishSoft's, text for the others."""
    assert pickers.typed("ps_ministry", " 4417 ") == 4417
    assert pickers.typed("ps_ministry", "44x") is None
    assert pickers.typed("calendar", "4417") == "4417"


# ---- Who may, and when it can't -------------------------------------------


def test_what_cant_be_asked_says_why(signed_in, client, asked, maintenance_flag):  # noqa: F811
    """No such kind, no credential, no sign-in, an update."""
    assert ask(signed_in, kind="ps_ministry").status_code == 404
    assert ask(signed_in, kind="nonsense").status_code == 404
    assert signed_in.post("/modules/nothing/choices/").status_code == 404
    assert ask(signed_in, {}).status_code == 303  # no script: to the page
    assert reads(signed_in, f"{CHOICES}?kind=calendar&lookup=x").status_code == 200
    slots.unbind(MODULE, "google", actor=ADMIN)
    refused = ask(signed_in)
    assert refused.status_code == 409
    assert "credential can't be used now" in refused.json()["message"]
    maintenance_flag.touch()
    assert ask(signed_in).status_code == 503
    maintenance_flag.unlink()
    client.logout()
    assert ask(client).status_code == 401
    assert asked == []


def test_change_is_unavailable_without_a_credential(signed_in):
    """With the reason on its line and a link to where one is chosen."""
    slots.unbind(MODULE, "google", actor=ADMIN)
    html = body(signed_in.get(address(building())))
    button = re.search(r'<button[^>]*id="f-main-change"[^>]*>', html)[0]
    assert 'aria-disabled="true"' in button
    assert 'data-unavailable="prerequisite"' in button
    assert "Choose the Google Workspace credential first." in html
    assert markup.escape(slots.binding_url(MODULE, "google")) in html


# ---- Saving what was chosen ------------------------------------------------


def test_a_chosen_calendar_is_saved_with_its_name(signed_in):
    """And with the time at which the service was asked, so that a name
    learned later stays."""
    record = building()
    when = timezone.now() - timedelta(minutes=7)
    assert choose(signed_in, address(record), with_=proof(when=when)).status_code == 200
    assert stored(record)["main"] == CHAPEL.id
    row = names.EntityName.objects.get(kind="calendar", key=CHAPEL.id)
    assert (row.name, row.answered_at) == ("Chapel", when)
    html = body(signed_in.get(address(record)))
    assert "data-picker-name>Chapel</span>" in html
    assert f"data-picker-detail>{CHAPEL.id}</span>" in html


def test_an_old_proof_still_saves_but_hides_no_newer_name(signed_in):
    """However long the person took; a restart between is no matter, as no
    list is asked for it."""
    record = building()
    add(MODULE, "buildings", main=CHAPEL.id)
    names.saw(
        "calendar", {CHAPEL.id: Found("New")}, asked=timezone.now(), complete=False
    )
    old = proof(name="Old", when=datetime(2026, 1, 1, tzinfo=UTC))
    assert choose(signed_in, address(record), with_=old).status_code == 200
    assert stored(record)["main"] == CHAPEL.id
    assert references.name(CHAPEL) == "New"


@pytest.mark.parametrize(
    "wrong",
    [
        lambda: "",
        lambda: "nonsense",
        lambda: proof(HALL),
        lambda: proof(Use("drive_file", CHAPEL.id)),
        lambda: proof(module="calendars"),
        lambda: f"{proof()}x",
    ],
    ids=["none", "nonsense", "calendar", "kind", "module", "changed"],
)
def test_an_id_without_its_own_proof_is_refused(signed_in, wrong):
    """With the field marked and linked to, and nothing saved."""
    record = building()
    refused = choose(signed_in, address(record), with_=wrong())
    assert refused.status_code == 400
    html = body(refused)
    assert 'data-error-for="f-main-change"' in html
    assert pickers.AGAIN in markup.unescape(html)
    assert stored(record)["main"] == HALL.id


def test_a_proof_from_before_the_secret_changed_is_refused(signed_in, settings):
    """In words, never as an error page."""
    before = proof()
    settings.SECRET_KEY = "another-made-up-secret"
    assert pickers.read_proof(MODULE, before) is None
    assert pickers.sent(MODULE, {"pick:main": before}) == {}


def test_a_proof_signed_for_something_else_is_none():
    """Another use of Sync's signing is no proof."""
    assert pickers.read_proof(MODULE, pickers.signing.dumps(["x"])) is None


def test_what_any_config_held_needs_no_proof(signed_in):
    """A calendar that an older revision held, and one left as it was."""
    record, other = building(), building(main=ROOM.id)
    data = sent(body(signed_in.get(address(record))), note="x")
    assert post(signed_in, address(record), data).status_code == 200
    assert choose(signed_in, address(record), use=ROOM).status_code == 200
    assert stored(record)["main"] == stored(other)["main"] == ROOM.id


def test_a_refused_form_keeps_what_was_chosen(signed_in):
    """Its name, and its proof, so saving again needs no new choice."""
    given = proof()
    refused = choose(signed_in, f"{PAGE}buildings/new/", with_=given, spare="nowhere")
    assert refused.status_code == 400
    html = body(refused)
    assert "data-picker-name>Chapel</span>" in html
    assert given in markup.unescape(html)
    data = sent(html, spare="")
    assert post(signed_in, f"{PAGE}buildings/new/", data).status_code == 200
    assert references.name(CHAPEL) == "Chapel"


def test_an_empty_one_is_none_or_refused(signed_in):
    """By what the field allows."""
    record = building(spare=ROOM.id)
    assert choose(signed_in, address(record), "spare", None).status_code == 200
    assert stored(record)["spare"] is None
    refused = choose(signed_in, address(record), "main", None)
    assert refused.status_code == 400
    assert 'data-error-for="f-main-change"' in body(refused)


def test_one_is_chosen_in_the_modules_settings(signed_in):
    """With its name, and only by its proof."""
    refused = choose(signed_in, PAGE, "home")
    assert refused.status_code == 400
    assert 'data-error-for="f-home-change"' in body(refused)
    assert choose(signed_in, PAGE, "home", with_=proof()).status_code == 200
    assert storage.newest(MODULE).document["home"] == CHAPEL.id
    assert references.name(CHAPEL) == "Chapel"


def test_an_id_of_another_type_is_left_alone():
    """As an older version may have stored one: no picker, and it is kept."""
    node = registry.tree(MODULE).child("home")
    assert forms.misfit(node, 7) and not forms.misfit(node, "7")


def test_one_is_chosen_in_a_union_and_a_list(signed_in):
    """Wherever a field can stand, its picker and its proof go with it."""
    record = building(places=[{"type": "room", "room": None}])
    url = address(record)
    assert choose(signed_in, url, "place__room__room", with_=proof()).status_code == 200
    assert (
        choose(
            signed_in,
            url,
            "places__0__room__room",
            use=ROOM,
            with_=proof(ROOM, "Room 1"),
        ).status_code
        == 200
    )
    saved = stored(record)
    assert saved["place"]["room"] == CHAPEL.id
    assert saved["places"][0]["room"] == ROOM.id
    refused = choose(signed_in, url, "places__0__room__room", use=Use("calendar", "no"))
    assert refused.status_code == 400
    assert 'data-error-for="f-places--0--room--room-change"' in body(refused)


def test_a_missing_one_is_marked_wherever_it_stands(signed_in):
    """On the record's own page, a union's fields included."""
    record = building(
        place={"type": "room", "room": ROOM.id},
        places=[{"type": "room", "room": CHAPEL.id}],
    )
    gone = [ROOM.id, CHAPEL.id]
    names.saw("calendar", {}, asked=timezone.now(), complete=False, gone=gone)
    html = body(signed_in.get(address(record)))
    words = (
        "No longer found in Google Calendar, or no longer shared with Sync's account."
    )
    marks = re.findall(r"data-picker-missing>.*?<span>([^<]*)</span>", html)
    assert [markup.unescape(each) for each in marks] == [words, words]
    # A save that leaves it alone keeps it.
    data = sent(html, note="x")
    assert post(signed_in, address(record), data).status_code == 200
    assert stored(record)["place"]["room"] == ROOM.id


def test_every_picker_on_the_page_has_its_own_ids(signed_in):
    """The blank item that Add copies holds one too, whose place is NEW."""
    html = body(signed_in.get(address(building(places=[{"type": "room"}]))))
    ids = re.findall(r'data-picker="([^"]+)"', html)
    assert len(ids) == len(set(ids))
    assert "f-places--NEW--room--room" in ids
    assert all(f'id="{each}-panel"' in html for each in ids)
    assert html.count(f'data-picker-action="{CHOICES}"') == len(ids)


def test_each_credential_is_opened_once_for_a_page(signed_in, monkeypatch):
    """However many pickers it has."""
    opened, status = [], slots.status
    monkeypatch.setattr(slots, "status", lambda *a: opened.append(a) or status(*a))
    signed_in.get(address(building()))
    assert opened == [(MODULE, "google")]


def test_only_kinds_with_a_lister_have_a_picker():
    """Lists of references wait for theirs, and so do the other kinds."""
    assert lookups.LISTERS.keys() == {"calendar"}
    tree = registry.tree(MODULE).child("buildings").item
    assert forms.has_picker(tree.child("main"))
    assert forms.editable(tree.child("spare"))


def test_no_list_reaches_a_log_or_the_disk(signed_in, asked, caplog):  # noqa: F811
    """What was listed and not chosen, nor the ID that was looked up."""
    caplog.set_level(logging.DEBUG)
    first = ask(signed_in)
    answer(asked[0], {"private@example.org": Found(PRIVATE)})
    assert listed(reads(signed_in, poll(first)))
    ask(signed_in, ONE, id="private@example.org")
    assert PRIVATE not in caplog.text
    assert "private@example.org" not in caplog.text
    assert not names.EntityName.objects.filter(key="private@example.org").exists()
