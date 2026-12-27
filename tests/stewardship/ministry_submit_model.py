"""A model of what a Family's submits do to its Ministry requests (#3307).

``ministry_rule.judge`` is the product's own rule. The rest of this file is a
small world around it (ParishSoft, the campaign, Staff, the Family's open forms)
and a search that visits EVERY state those can reach, and tries EVERY answer the
form could send in each. ``check`` judges each submit by the promises of the
review pipeline spec ("Ministry requests at a submit"), from what the Family saw
and sent, never from what ``judge`` decided.

CI runs the cases and the quick search (``test_ministry_submit_rule.py``, about 15
seconds) and replays the cases and sampled sequences over the real form
(``test_ministry_submit_replay_postgresql.py``). Run the full search, about 5
minutes, by hand after any change to the rule or to this world:

    PYTHONPATH=src:. python3 -m tests.stewardship.ministry_submit_model
    PYTHONPATH=src:. python3 -m tests.stewardship.ministry_submit_model cases
    PYTHONPATH=src:. python3 -m tests.stewardship.ministry_submit_model quick

Also searched: a submit whose Ministry part the database refused, which keeps the
response and changes no request.

Not modelled: several people at once (the rule reads one person at a time), and a
Family adding, as a New Member, somebody Staff already entered.
"""

import sys
import time
from collections import Counter, namedtuple
from itertools import combinations, combinations_with_replacement

from parishkit.stewardship.responses.ministry_rule import (
    Standing,
    fixed,
    judge,
    opposite,
    stands_for,
)

MINISTRIES = (9, 11, 12)

# A request as the rule reads it, and ``shown``: the choice each open form shows
# for it (one value for each tab), or None.
Request = namedtuple("Request", (*Standing._fields, "shown"))


# --- The world --------------------------------------------------------------

# ``forms``: for each tab None, or (how it showed the person, the offered and
# listed Ministries it was drawn with): True, False for one it left out but has an
# entry for (an ignored New Member, a Member who moved or died), or None for one it
# has nothing about. One world holds one person; two persons are
# two worlds side by side, as ``judge`` reads one person at a time.
# person: for a Member "here", "gone" (the Family said they moved or died) or
# "unlisted" (ParishSoft stopped listing them); for a New Member "none" (never
# added), "open", "accepted", "ignored", "entered" or "removed".
# limited: what the Family last answered under "Cannot participate", checked for the
# Member (a leave for each Ministry it could give), or None where it was not checked.
# A response without an answer for the Member changes nothing (#3491).
World = namedtuple("World", "new_member person offered listed requests forms limited")


def start(new_member, tabs=1, listed=()):
    """Nobody has answered yet."""
    return World(
        new_member,
        "none" if new_member else "here",
        MINISTRIES,
        tuple(listed),
        (),
        (None,) * tabs,
        None,
    )


def settled(world):
    """The same world, its requests in a fixed order (their order means nothing)."""
    return world._replace(requests=tuple(sorted(world.requests, key=repr)))


def presented(world):
    """How a form drawn now shows the person's Ministries (``forms``)."""
    if world.person in ("open", "accepted", "here"):
        return True
    return False if world.person in ("ignored", "gone") else None


def can_show(world, choice):
    """Whether a form can show a choice: offered, and the roster allows it."""
    action, ministry = choice
    return ministry in world.offered and (action == "join") != (
        ministry in world.listed
    )


def draw(world, request):
    """The choice a form drawn now shows for a request, or None."""
    choice = stands_for(request)
    return choice if choice and presented(world) and can_show(world, choice) else None


def put(values, index, value):
    """A tuple with one value replaced."""
    return values[:index] + (value,) + values[index + 1 :]


def open_form(world, tab):
    """A tab opens (or reloads) its form."""
    return world._replace(
        forms=put(world.forms, tab, (presented(world), world.offered, world.listed)),
        requests=tuple(
            r._replace(shown=put(r.shown, tab, draw(world, r))) for r in world.requests
        ),
    )


def fresh(world, tab):
    """Whether the tab's form still has ParishSoft's and the campaign's values."""
    return world.forms[tab][1:] == (world.offered, world.listed)


def refetch(world, tab, page=None, later=(), sent=frozenset(), stored=frozenset()):
    """The form a stale tab's submit is put onto (``reviewed.page_entry``, #3371).

    Each request keeps the choice the tab's own ``page`` showed for it (by default
    what the world has), while a form can still show it, whatever Staff decided
    since. One the Family made on another tab since the page was drawn (``later``,
    by position) counts as shown with its own choice, but for an Ignored one that
    ``sent`` doesn't have. Any other was not on the page: not one the parish added
    since. ``sent`` is None for somebody the page does not answer for, whom the
    fresh form shows as any form does; ``stored`` is the answer stored for them.
    """
    showed, now = (world.forms[tab] or (None,))[0], presented(world)
    if showed is None or now is None:
        showed = now
    requests = []
    for i, r in enumerate(world.requests):
        choice = r.shown[tab] if page is None else page[i]
        if sent is None:
            choice = draw(world, r)
        elif not choice and i in later and (r.state != "ignored" or r.own in sent):
            choice = r.own
        choice = choice if choice and can_show(world, choice) else None
        requests.append(r._replace(shown=put(r.shown, tab, choice)))
    if sent is not None and stored is not None:
        # A New Member Staff ignored since, whom the page changed, is on it.
        showed = showed or any(r.shown[tab] for r in requests)
    return world._replace(
        forms=put(world.forms, tab, (showed, world.offered, world.listed)),
        requests=tuple(requests),
    )


LIMITED = "cannot participate"  # an answer with that checkbox checked, in a step


class Limited(frozenset):
    """The choices of an answer with "Cannot participate" checked."""


def limit(world):
    """What the page sends for a Member who cannot participate, whatever its form
    drew: to leave every Ministry they are in, and to join none."""
    return Limited(c for m in MINISTRIES if can_show(world, c := ("leave", m)))


def repeats(world, answer):
    """The choices that the checkbox alone repeats, left checked by the Family."""
    if world.limited is None or not isinstance(answer, Limited):
        return frozenset()
    return answer & frozenset(world.limited)


def answers(world, tab):
    """Every answer the tab's form could send for the person: each set of choices it
    offers, "Cannot participate", and no answer. A New Member the form lacks can
    still be sent, by a stale tab that changed them."""
    showed = world.forms[tab][0]
    if world.person == "unlisted":
        return [None]  # a Member the form doesn't have can't be sent
    choices = [c for m in MINISTRIES for c in [("join", m), ("leave", m)]]
    choices = [c for c in choices if can_show(world, c)]
    if world.new_member:
        choices = [c for c in choices if c[0] == "join"]
    every = [
        frozenset(some)
        for size in range(len(choices) + 1)
        for some in combinations(choices, size)
    ]
    if not world.new_member:
        # It can give a New Member nothing that the empty answer does not.
        every.append(limit(world))
    # "Gone" Members: no answer again, or "still lives here" with any choices.
    return (
        [None, *every]
        if showed or world.new_member or world.person == "gone"
        else [None]
    )


def submit(world, tab, answer, rule=judge):
    """Apply one submit: (the next world, the positions withdrawn, the made)."""
    showed = world.forms[tab][0]
    withdraw, make = rule(
        showed,
        answer,
        [(r.shown[tab], r) for r in world.requests],
        new_member=world.new_member,
        repeated=repeats(world, answer),
    )
    return (*answered(world, tab, answer, withdraw, make), withdraw, make)


def refuse(world, tab, answer):
    """One submit whose Ministry part the database refused: the response is kept and
    no request changes (``ministry_requests.change_ministry_requests``)."""
    (after,) = answered(world, tab, answer, (), ())
    return after


def answered(world, tab, answer, withdraw, make):
    """The next world (alone, in a tuple) once a response is stored."""
    showed = world.forms[tab][0]
    none = (None,) * len(world.forms)
    kept = [r for i, r in enumerate(world.requests) if i not in withdraw]
    made = [Request(c, c, "open", False, none) for c in sorted(make)]
    person = world.person
    if world.new_member:
        if answer is None:
            person = "removed" if showed and person != "none" else person
        elif not showed:
            person = "open"  # added, or sent again: a change To review
    elif answer is not None:
        person = "here"
    elif showed:
        person = "gone"  # said just now; one left as shown keeps Staff's decision
    # Every other tab answers the response before this one, so its next submit is
    # put onto a new form: ``open_form``.
    after = world._replace(
        person=person,
        requests=tuple(r._replace(shown=none) for r in (*kept, *made)),
        forms=none,
        limited=world.limited
        if answer is None
        else tuple(sorted(answer))
        if isinstance(answer, Limited)
        else None,
    )
    return (after,)


def holds(request, ministry):
    """Staff's own rule against doubles: a request holds its Family's Ministry and
    its Edit's (``workflows.review._current_request``)."""
    return ministry in (request.own[1], request.now[1])


def set_aside(world, request):
    """Whether a request is set aside with its ignored New Member: nobody decides it
    and no list has it, until that Ignore is undone. An Entered one stays."""
    return world.person == "ignored" and request.state != "entered"


def staff(world):
    """Every decision Staff can take: (what, the next world)."""
    for i, r in enumerate(world.requests):
        if set_aside(world, r):
            continue
        back = r._replace(now=r.own, state="open")
        changes = {
            "open": [
                ("accept", r._replace(state="accepted")),
                ("ignore", r._replace(state="ignored")),
            ],
            "accepted": [("undo", back), ("enter", r._replace(state="entered"))],
            "ignored": [("undo", back)],
            "entered": [("undo enter", r._replace(state="accepted"))],
            "confirmed": [("undo confirmed", r._replace(state="accepted"))],
        }[r.state]
        if r.state == "open":
            others = put(world.requests, i, None)
            for m in MINISTRIES:
                if m != r.own[1] and not any(o and holds(o, m) for o in others):
                    edited = r._replace(now=(r.own[0], m), state="accepted")
                    changes.append((f"edit into {m}", edited))
        for what, changed in changes:
            yield (
                (what, r.own),
                world._replace(requests=put(world.requests, i, changed)),
            )
    if world.new_member:
        moves = {
            "open": ("accepted", "ignored", "entered"),
            "accepted": ("open", "entered"),
            "ignored": ("open",),
            "entered": ("accepted",),
        }
        for person in moves.get(world.person, ()):
            yield ("person", person), world._replace(person=person)
        return
    if world.person == "gone":
        yield ("person", "ignore the move"), world._replace(person="here")
    if world.person == "here":
        for m in world.offered:
            if not any(holds(r, m) for r in world.requests):
                action = "leave" if m in world.listed else "join"
                added = Request(
                    (action, m),
                    (action, m),
                    "accepted",
                    True,
                    (None,) * len(world.forms),
                )
                yield (
                    ("add", (action, m)),
                    world._replace(requests=(*world.requests, added)),
                )


def toggle(values, value):
    """A sorted tuple with one value put in or taken out."""
    return tuple(sorted(set(values) ^ {value}))


def refresh(world, listed):
    """A refresh that lists a Member in ``listed``: it confirms each entered request
    that ParishSoft now shows."""
    return world._replace(
        listed=listed,
        requests=tuple(
            r._replace(state="confirmed")
            if r.state == "entered" and (r.now[0] == "join") == (r.now[1] in listed)
            else r
            for r in world.requests
        ),
    )


def outside(world):
    """The campaign offers or drops a Ministry; a refresh changes ParishSoft's data,
    and confirms an entered request it now shows.

    Not a New Member's: a refresh confirms theirs too (#3714), but the form has no
    Ministries of theirs from ParishSoft, so ``reviewed.standing_requests`` gives
    the rule such a request as still entered, and nothing changes here.
    """
    for m in MINISTRIES:
        yield ("campaign", m), world._replace(offered=toggle(world.offered, m))
    if world.new_member:
        return
    for m in MINISTRIES:
        listed = toggle(world.listed, m)
        yield (
            ("refresh", ("join" if m in listed else "leave", m)),
            refresh(world, listed),
        )
    if world.person in ("here", "unlisted"):
        person = "unlisted" if world.person == "here" else "here"
        yield (
            ("refresh", person),
            world._replace(person=person, forms=(None,) * len(world.forms)),
        )


# --- What must hold ---------------------------------------------------------


def check(world, tab, answer, after, withdrawn, made):
    """Judge one submit, from what the form showed and the Family sent. Returns the
    broken promises, in words."""
    broken = []

    def must(truth, promise):
        if not truth:
            broken.append(promise)

    showed = world.forms[tab][0]
    shown = {r.shown[tab] for r in world.requests} - {None}
    sent = answer or frozenset()
    unticked = shown - sent
    # A checkbox left checked is no choice made now, whatever it sends: not for a
    # Ministry the Family's last answer left under it too.
    # Nor one that never got a request, as the database refused that response's.
    again = {
        c
        for c in repeats(world, answer)
        if any(c in (r.own, r.now) for r in world.requests)
    }
    ticked = sent - shown - again
    took_off = answer is None and showed
    kept = [r for i, r in enumerate(world.requests) if i not in withdrawn]
    withdrawn = [world.requests[i] for i in sorted(withdrawn)]
    untagged = [r._replace(shown=(None,) * len(world.forms)) for r in kept]

    # 1. Never refused: what the database still protects.
    for r in withdrawn:
        must(not r.parish and r.state != "entered", "1 ends parish or entered work")
        must(r.state != "confirmed", "1 ends a Confirmed request")
    must(made <= sent, "1 a request for what the answers don't say")
    must(len({m for _, m in made}) == len(made), "1 two new requests for one Ministry")
    # 2. Nothing lost: each choice sent has a request that stands for it, or stays
    # as Staff left it (the form showed it, the Family left it, Staff changed it),
    # unless that request now counts for another choice the Family just ticked.
    for c in sent:
        stands = any(stands_for(r) == c for r in after.requests)
        changed = any(
            r.shown[tab] == c and stands_for(r) != c and stands_for(r) not in ticked
            for r in kept
        )
        # Or the checkbox alone says it again, and Staff decided otherwise.
        settled = c in again and any(
            r.own == c and stands_for(r) != c and r.state != "confirmed" for r in kept
        )
        must(stands or changed or settled, "2 a choice sent has no request")
    # ... and nobody withdraws what the Family didn't take back.
    for r in withdrawn:
        own, now = r.own, stands_for(r)
        must(
            r.shown[tab] in unticked
            or took_off
            or (now and opposite(now) in ticked)
            or (r.state == "ignored" and own in made),
            "2 withdrawn, though the Family never took it back",
        )
    # 3. What the Family took back doesn't stay, but for parish and entered work.
    # A New Member's removal takes back all of theirs but Ignored ones; a Member's
    # move or death takes back what is still open, as before.
    for r in kept:
        back = r.shown[tab] in unticked
        if answer is None:
            ends = ("open", "accepted") if world.new_member else ("open",)
            back = took_off and r.state in ends
        must(not back or fixed(r), "3 taken back, still there")
        now = stands_for(r)
        must(
            fixed(r) or not now or opposite(now) not in ticked,
            "3 asks to join and to leave the same Ministry",
        )
    # 4. Nothing invented, nothing doubled.
    for c in made:
        must(all(stands_for(r) != c for r in kept), "4 a second request for a choice")
        ignored = [r for r in kept if r.state == "ignored" and r.own == c]
        must(
            not any(r.shown[tab] is None for r in ignored if not r.parish),
            "4 the Ignored request it asks again for was not replaced",
        )
    if sent == shown and answer is not None and showed:
        must(not withdrawn and not made, "4 an unchanged submit changed something")
    # A checkbox left checked asks again only where no request is left for it.
    about = {r.own for r in world.requests if r.state != "confirmed"}
    must(not made & again & about, "4 the checkbox asked again")
    if answer is None and not showed:
        must(not withdrawn and not made, "4 a form without the person changed theirs")
    # 5. Staff's work on every other request is untouched.
    must(
        Counter(untagged)
        == Counter(after.requests)
        - Counter(
            Request(c, c, "open", False, (None,) * len(world.forms)) for c in made
        ),
        "5 another request changed",
    )
    # 6. With nothing done meanwhile, the next form shows what the Family sent, and
    # what it can't take back.
    drawn = {draw(after, r) for r in after.requests} - {None}
    asis = (
        showed
        and presented(world)
        and all(r.shown[tab] == draw(world, r) for r in world.requests)
    )
    if asis and answer is not None:
        cannot = {r.shown[tab] for r in kept if r.shown[tab] in unticked}
        settled = {c for c in again if not any(stands_for(r) == c for r in kept)} - made
        must(drawn == sent - settled | cannot, "6 the next form shows something else")
    # 7. A New Member goes only if the form showed them and the Family removed them.
    if world.new_member and after.person == "removed" != world.person:
        must(took_off, "7 a New Member lost")
    return broken


# --- The search -------------------------------------------------------------


def said(answer):
    """An answer as a step names it."""
    if isinstance(answer, Limited):
        return LIMITED
    return None if answer is None else sorted(answer)


def steps(world, rule=judge):
    """Every next step: (what, the next world, what a submit broke)."""
    for tab, form in enumerate(world.forms):
        yield ("open", tab), open_form(world, tab), ()
        if form is None:
            continue
        if not fresh(world, tab):
            yield ("fresh form", tab), refetch(world, tab), ()
            continue
        for answer in answers(world, tab):
            after, withdrawn, made = submit(world, tab, answer, rule)
            broken = check(world, tab, answer, after, withdrawn, made)
            yield ("submit", tab, said(answer)), after, broken
            yield ("refused", tab, said(answer)), refuse(world, tab, answer), ()
    for what, after in staff(world):
        yield ("staff", *what), after, ()
    for what, after in outside(world):
        yield what, after, ()


def search(world, depth, *, most=None, rule=judge):
    """Visit every world within ``depth`` steps of ``world`` (None: until there is
    nothing new), each once. ``most`` leaves out worlds with more requests."""
    world = settled(world)
    came = {world: None}
    layer, level, submits = [world], 0, 0
    faults, first = Counter(), {}
    while layer and (depth is None or level < depth):
        level += 1
        following = []
        for here in layer:
            for what, after, broken in steps(here, rule):
                submits += what[0] == "submit"
                for promise in broken:
                    faults[promise] += 1
                    first.setdefault(promise, (here, what))
                after = settled(after)
                if after in came or (most and len(after.requests) > most):
                    continue
                came[after] = (here, what)
                following.append(after)
        layer = following
    return {
        "states": len(came),
        "submits": submits,
        "steps": level,
        "all": not layer,
        "faults": faults,
        "first": {p: path(came, *where) for p, where in first.items()},
        "came": came,
    }


def path(came, world, last):
    """The steps that led to a world, and one more."""
    found = [last]
    while came[world]:
        world, what = came[world]
        found.append(what)
    return found[::-1]


def every_combination(new_member, most):
    """One submit of every answer from EVERY combination of up to ``most`` requests,
    reachable or not: so what holds here holds after a sequence of any length that
    leaves the person no more requests than that.

    Left out, as the rule and ``check`` read neither: which Ministry a request that
    isn't Ignored was first for, and whether a fixed one is the parish's or entered.
    The three Ministries are alike, so each mix of listed and offered is tried once.
    """
    actions = ("join",) if new_member else ("join", "leave")
    places = [(True, False), (False, False)]  # (offered, listed)
    if not new_member:
        places += [(True, True), (False, True)]
    worlds, submits, faults = 0, 0, Counter()
    for mix in combinations_with_replacement(places, len(MINISTRIES)):
        base = start(new_member)._replace(
            person="open" if new_member else "here",
            offered=tuple(m for m, p in zip(MINISTRIES, mix, strict=True) if p[0]),
            listed=tuple(m for m, p in zip(MINISTRIES, mix, strict=True) if p[1]),
        )
        one = []
        for action in actions:
            views = [(action, m) for m in MINISTRIES if can_show(base, (action, m))]
            for view in (None, *views):
                for m in MINISTRIES:
                    for state in ("open", "accepted", "entered", "ignored"):
                        one.append(
                            Request((action, m), (action, m), state, False, (view,))
                        )
                one.append(
                    Request((action, 9), (action, 9), "confirmed", False, (view,))
                )
        unseen = [r for r in one if r.shown == (None,)]
        for showed, kinds in ((True, one), (False, unseen)):
            if not showed and not new_member:
                continue
            form = (showed, base.offered, base.listed)
            for size in range(most + 1):
                for requests in combinations_with_replacement(kinds, size):
                    world = base._replace(requests=requests, forms=(form,))
                    worlds += 1
                    for before, answer in every_answer(world):
                        submits += 1
                        result = submit(before, 0, answer)
                        for promise in check(before, 0, answer, *result):
                            faults[promise] += 1
                            if faults[promise] == 1:
                                print("  first:", promise, before, answer)
    return worlds, submits, faults


def every_answer(world):
    """Every answer, and for "Cannot participate" all that the last answer can have
    said under it (only that answer reads it): ``(world, answer)`` pairs."""
    for answer in answers(world, 0):
        yield world, answer
        if isinstance(answer, Limited):
            for size in range(len(answer) + 1):
                for some in combinations(sorted(answer), size):
                    yield world._replace(limited=some), answer


# --- The cases --------------------------------------------------------------

OPEN = ("open", 0)
NEW, MEMBER = True, False


UNABLE = ("submit", 0, LIMITED)  # the Family submits with "Cannot participate"


def send(*choices):
    """The Family submits: ministries to join, and ("leave", 9) for leaving."""
    return (
        "submit",
        0,
        sorted(("join", c) if isinstance(c, int) else c for c in choices),
    )


WITHOUT = ("submit", 0, None)  # the answers don't give the person


def did(what, ministry, action="join"):
    """Staff decide about the request first made for a Ministry."""
    return ("staff", what, (action, ministry))


def person(state):
    """Staff decide about the New Member."""
    return ("staff", "person", state)


ADDED = (OPEN, send(9))
# Listed in 9, the Member cannot participate: a request to leave it.
STOPPED = (("refresh", ("join", 9)), OPEN, UNABLE)
CASES = [
    # (what, new member?, steps, what is left: (first for, stands for, state),
    #  what the next form shows)
    (
        "#3307 unchanged, Staff ignore the New Member, unchanged",
        NEW,
        (*ADDED, OPEN, send(9), person("ignored"), OPEN, WITHOUT),
        {(9, 9, "open")},
        None,
    ),
    (
        "#3307 unchanged, then the Family unticks",
        NEW,
        (*ADDED, OPEN, send(9), OPEN, send()),
        set(),
        set(),
    ),
    (
        "#3307 an Edit undone while the form is open",
        MEMBER,
        (*ADDED, did("edit into 11", 9), OPEN, did("undo", 9), send(11)),
        {(9, 9, "open")},
        {9},
    ),
    (
        "#3307 an Ignore undone while the form is open",
        MEMBER,
        (*ADDED, did("ignore", 9), OPEN, did("undo", 9), send()),
        {(9, 9, "open")},
        {9},
    ),
    (
        "#3307 an ignored request asked for again",
        MEMBER,
        (*ADDED, did("ignore", 9), OPEN, send(9)),
        {(9, 9, "open")},
        {9},
    ),
    (
        "review A1: a parish request reopened, and ticked",
        MEMBER,
        (
            ("staff", "add", ("join", 9)),
            did("undo", 9),
            did("ignore", 9),
            OPEN,
            did("undo", 9),
            send(9),
        ),
        {(9, 9, "open")},
        {9},
    ),
    (
        "review A2: entered New Member kept by the tab, nothing ticked",
        NEW,
        (*ADDED, person("entered"), OPEN, send()),
        {(9, 9, "open")},
        {9},
    ),
    (
        "review A4: New Member ignored, a decision undone later",
        NEW,
        (
            *ADDED,
            did("accept", 9),
            person("ignored"),
            OPEN,
            WITHOUT,
            person("open"),
            did("undo", 9),
            person("ignored"),
            OPEN,
            WITHOUT,
        ),
        {(9, 9, "open")},
        None,
    ),
    (
        "review B F1: the New Member's Ignore undone while the form is open",
        NEW,
        (*ADDED, person("ignored"), OPEN, person("open"), WITHOUT),
        {(9, 9, "open")},
        {9},
    ),
    (
        "recheck R1: two Edits cross, one unticked",
        MEMBER,
        (
            *ADDED,
            OPEN,
            did("edit into 11", 9),
            send(9, 11),
            ("staff", "edit into 12", ("join", 9)),
            OPEN,
            send(11),
        ),
        {(9, 11, "accepted")},
        {11},
    ),
    (
        "second check P1a: the second Edit undone, 9 ticked too",
        MEMBER,
        (
            *ADDED,
            did("edit into 11", 9),
            OPEN,
            send(9, 11),
            did("edit into 12", 9),
            OPEN,
            did("undo", 9),
            send(9, 11, 12),
        ),
        {(9, 11, "accepted"), (9, 9, "open"), (12, 12, "open")},
        {9, 11, 12},
    ),
    (
        "second check P1b: an ignored New Member kept, an Edit made, 11 ticked",
        NEW,
        (
            *ADDED,
            person("ignored"),
            OPEN,
            person("open"),
            did("edit into 11", 9),
            send(11),
        ),
        {(9, 11, "accepted")},
        {11},
    ),
    (
        "#3312 Staff edit 9 into 11 while the Family also ticks 11",
        MEMBER,
        (*ADDED, OPEN, did("edit into 11", 9), send(9, 11)),
        {(9, 11, "accepted"), (9, 9, "open")},
        {9, 11},
    ),
    (
        "#3307 an ignored New Member's requests come back as they were",
        NEW,
        (
            OPEN,
            send(9, 11, 12),
            did("accept", 9),
            did("ignore", 11),
            person("ignored"),
            OPEN,
            WITHOUT,
            person("open"),
        ),
        {(9, 9, "accepted"), (11, 11, "ignored"), (12, 12, "open")},
        {9, 12},
    ),
    (
        "#3307 an ignored New Member, one request entered before",
        NEW,
        (
            OPEN,
            send(9, 11),
            did("accept", 9),
            did("enter", 9),
            person("ignored"),
            did("undo enter", 9),
        ),
        {(9, 9, "accepted"), (11, 11, "open")},
        None,
    ),
    (
        "#3307 an ignored New Member on an older form, removed there",
        NEW,
        (*ADDED, did("accept", 9), OPEN, person("ignored"), WITHOUT),
        set(),
        None,
    ),
    (
        "#3315 Entered by hand undone while the form is open",
        NEW,
        (*ADDED, person("entered"), OPEN, person("accepted"), WITHOUT),
        {(9, 9, "open")},
        {9},
    ),
    (
        "#3315 ... and undone after the next submit",
        NEW,
        (*ADDED, person("entered"), OPEN, WITHOUT, person("accepted")),
        {(9, 9, "open")},
        {9},
    ),
    (
        "#3316 the form didn't show the request",
        MEMBER,
        (
            *ADDED,
            did("edit into 11", 9),
            ("campaign", 11),
            OPEN,
            did("undo", 9),
            send(),
        ),
        {(9, 9, "open")},
        {9},
    ),
    (
        "#3325 edited to 11, now listed in 9: leaves 9, keeps 11",
        MEMBER,
        (
            *ADDED,
            did("edit into 11", 9),
            ("refresh", ("join", 9)),
            OPEN,
            send(("leave", 9), 11),
        ),
        {(9, 11, "accepted"), (9, 9, "open")},
        {9, 11},
    ),
    (
        "recheck R2: ... and unticks 11",
        MEMBER,
        (
            *ADDED,
            did("edit into 11", 9),
            ("refresh", ("join", 9)),
            OPEN,
            send(("leave", 9)),
        ),
        {(9, 9, "open")},
        {9},
    ),
    (
        "#3325 ParishSoft already lists the Member",
        MEMBER,
        (*ADDED, ("refresh", ("join", 9)), OPEN, send()),
        {(9, 9, "open")},
        set(),
    ),
    (
        "... and asks to leave it: one request, to leave",
        MEMBER,
        (*ADDED, ("refresh", ("join", 9)), OPEN, send(("leave", 9))),
        {(9, 9, "open")},
        {9},
    ),
    (
        "#3310 an entered New Member removed, one request accepted",
        NEW,
        (OPEN, send(9, 11), did("accept", 9), OPEN, person("entered"), WITHOUT),
        set(),
        None,
    ),
    (
        "#3307 cannot participate: Staff ignore the leave, unchanged twice",
        MEMBER,
        (*STOPPED, did("ignore", 9, "leave"), OPEN, UNABLE, OPEN, UNABLE),
        {(9, 9, "ignored")},
        set(),
    ),
    (
        "#3307 cannot participate: Staff edit the leave, unchanged twice",
        MEMBER,
        (*STOPPED, did("edit into 11", 9, "leave"), OPEN, UNABLE, OPEN, UNABLE),
        {(9, 11, "accepted")},
        set(),
    ),
    (
        "#3307 cannot participate: ParishSoft lists another Ministry since",
        MEMBER,
        (
            *STOPPED,
            did("ignore", 9, "leave"),
            ("refresh", ("join", 11)),
            OPEN,
            UNABLE,
        ),
        {(9, 9, "ignored"), (11, 11, "open")},
        {11},
    ),
    (
        "#3307 cannot participate: taken out of 9 and put back: asked again",
        MEMBER,
        (
            *STOPPED,
            did("ignore", 9, "leave"),
            ("refresh", ("leave", 9)),
            OPEN,
            UNABLE,
            ("refresh", ("join", 9)),
            OPEN,
            UNABLE,
        ),
        {(9, 9, "open")},
        {9},
    ),
    (
        "#3307 cannot participate, unchecked: the leave is withdrawn",
        MEMBER,
        (*STOPPED, OPEN, send()),
        set(),
        set(),
    ),
    (
        "#3307 cannot participate, unchecked and checked again: asked again",
        MEMBER,
        (*STOPPED, did("ignore", 9, "leave"), OPEN, send(), OPEN, UNABLE),
        {(9, 9, "open")},
        {9},
    ),
    (
        "#3307 cannot participate, unchecked, and only 9 left: asked again",
        MEMBER,
        (*STOPPED, did("ignore", 9, "leave"), OPEN, send(("leave", 9))),
        {(9, 9, "open")},
        {9},
    ),
    (
        "#3307 a refused Ministry part: asked again, and once only",
        MEMBER,
        (*ADDED, OPEN, ("refused", 0, [("join", 11)]), OPEN, send(11), OPEN, send(11)),
        {(11, 11, "open")},
        {11},
    ),
    (
        "#3307 a refused Ministry part: the next form shows what still stands",
        MEMBER,
        (*ADDED, OPEN, ("refused", 0, []), OPEN, send(9)),
        {(9, 9, "open")},
        {9},
    ),
    (
        "#3307 a refused Ministry part: cannot participate, still checked",
        MEMBER,
        (
            *ADDED,
            ("refresh", ("join", 9)),
            OPEN,
            ("refused", 0, LIMITED),
            OPEN,
            UNABLE,
        ),
        {(9, 9, "open")},
        {9},
    ),
    (
        "found by this model: 9 edited to 11, the campaign drops 9, 11 unticked",
        MEMBER,
        (*ADDED, did("edit into 11", 9), ("campaign", 9), OPEN, send()),
        set(),
        set(),
    ),
]


def run_case(new_member, sequence):
    """Take the named steps; the world they lead to, and what a submit broke."""
    world, broken = start(new_member), []
    for wanted in sequence:
        taken = [(a, b) for what, a, b in steps(world) if what == wanted]
        # Two requests can be first for one Ministry: take the newest.
        if not taken:
            return world, [f"no such step: {wanted}"]
        world, faults = taken[-1]
        broken += faults
    return world, broken


def cases():
    """Every case of the issues and the reviews, with what must come of it."""
    wrong = 0
    for name, new_member, sequence, left, shows in CASES:
        world, broken = run_case(new_member, sequence)
        got = sorted((r.own[1], r.now[1], r.state) for r in world.requests)
        form = {d[1] for r in world.requests if (d := draw(world, r))}
        right = not broken and got == sorted(left) and form == (shows or set())
        if shows is not None:
            right = right and presented(world)
        wrong += not right
        print("ok   " if right else "WRONG", name, "" if right else (got, form, broken))
    print(f"{len(CASES)} cases, {wrong} wrong")
    return wrong


def main(mode):
    """Run the cases and, unless only those are asked for, the searches."""
    failed = cases()
    if mode == "cases":
        return failed
    quick = mode == "quick"
    for name, new_member, tabs, depth in (
        ("Member", False, 1, 6 if quick else 8),
        ("New Member", True, 1, 8 if quick else 14),
        ("Member, two tabs", False, 2, 5 if quick else 6),
        ("New Member, two tabs", True, 2, 6 if quick else 8),
    ):
        began = time.time()
        found = search(start(new_member, tabs), depth)
        print(
            f"{name}, every sequence of up to {depth} steps:"
            f" {found['states']:,} states, {found['submits']:,} submits,"
            f" {sum(found['faults'].values())} faults"
            f" ({time.time() - began:.0f} s)",
            flush=True,
        )
        for promise, how in found["first"].items():
            failed += 1
            print("  ", promise, how)
    for name, new_member, most in (
        ("Member", False, 2 if quick else 3),
        ("New Member", True, 3 if quick else 4),
    ):
        began = time.time()
        worlds, submits, faults = every_combination(new_member, most)
        failed += len(faults)
        print(
            f"{name}: every combination of up to {most} requests: {worlds:,} states,"
            f" {submits:,} submits, {sum(faults.values())} faults"
            f" ({time.time() - began:.0f} s)",
            flush=True,
        )
    return failed


if __name__ == "__main__":
    sys.exit(bool(main(sys.argv[1] if len(sys.argv) > 1 else "all")))
