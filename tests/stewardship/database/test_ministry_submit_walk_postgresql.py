"""Random walks of submits and Staff decisions about Ministry requests (#3307).

Member 3 and up to two New Members ask to join Ministries, to leave one, take that
back and ask again, in up to two browser tabs. Meanwhile Staff accept, edit,
ignore, enter, undo, assign and add, and refreshes change a Member's name, which
answers an open form with a fresh one. What a tab then sends is what the page
would send (``Tab``). Each submit is judged by the review pipeline spec ("Which
requests a submit may withdraw"), from what the Family saw and did, never from
what the code decided:

- no submit is refused by the database;
- nothing the Family still wants is withdrawn;
- nothing it took back stays open, but for the limits the spec lists;
- nobody has two open requests for one Ministry;
- when Staff did nothing to a person while the form was open, the next form shows
  what the Family sent.

A walk stops at the first difference and prints its steps.
``PARISHKIT_MINISTRY_WALKS`` runs more of them, from ``PARISHKIT_MINISTRY_FIRST``.
"""

import os
import random
from collections import Counter
from uuid import uuid4

import pytest

from parishkit.stewardship.responses.models import FamilyFormBaseline, ProposedChange
from parishkit.stewardship.web.review_worklist import StaleDecision
from parishkit.stewardship.workflows.models import (
    MinistryRequest,
    MinistryRosterEntry,
    MinistryWorkflowRevision,
)
from parishkit.stewardship.workflows.review import DecisionRefusal

from .test_ministry_submit_refusals_postgresql import (
    MEMBER,
    OPEN,
    Home,
    Tab,
    added,
    group,
    removed,
    renamed,
)

pytestmark = pytest.mark.django_db(transaction=True)

FIRST = int(os.environ.get("PARISHKIT_MINISTRY_FIRST", "0"))
SEEDS = range(FIRST, FIRST + int(os.environ.get("PARISHKIT_MINISTRY_WALKS", "3")))
STEPS = 80
JOINS = (9, 11)
LEAVE = 4
CLOSED = ("cancelled", "superseded")


def choices(answers):
    """Every choice in the answers, as {(person, action, Ministry)}. A set: the
    form can list a Ministry twice (#3312)."""
    return {
        (who, action, ministry)
        for members in answers["ministries"].values()
        for who, entry in members.items()
        for action, ministries in entry.items()
        for ministry in ministries
    }


def entered(request):
    """Whether Staff have ticked the request Entered in ParishSoft."""
    last = MinistryRosterEntry.objects.filter(request=request).order_by("sequence")
    return bool(last and last.last().entered)


class Walk:
    """One walk: the Family's tabs, and what Staff did since each was opened."""

    def __init__(self, home, chance):
        self.home, self.chance = home, chance
        self.tabs = []
        self.sent = None  # what the last accepted submit sent, and its tab
        self.clock = 0
        self.lost = set()  # New Members no later form shows (``submit``)
        self.touched = {}  # when Staff last did something to a person
        self.steps, self.reached = [], Counter()

    def note(self, *step):
        """Record a step, for a failure's report."""
        self.steps.append(step)

    def people(self):
        """The newest change of every New Member the Family ever added, by key."""
        rows = ProposedChange.objects.filter(field="new_member")
        return {
            row.entity_key: row for row in rows.order_by("submission__family_version")
        }

    # --- The Family ---

    def open(self):
        """Open a tab, and compare its form with what the Family sent last."""
        tab = Tab(self.home)
        tab.opened = self.clock
        self.drawn(tab)
        self.tabs.append(tab)
        shown = choices(tab.base)
        self.note("open", shown)
        if self.sent is None:
            return
        sent, last = self.sent
        # What the Family cannot take back is drawn again: a request the parish
        # added, and one entered in ParishSoft.
        kept = {
            (request.entity_key, ministry)
            for request in MinistryRequest.objects.exclude(state__in=CLOSED)
            if request.parish_added or entered(request)
            for ministry in (request.ministry_duid, request.reviewed_ministry_duid)
        }
        for who in (MEMBER, *last.now["proposed_members"]):
            if self.touched.get(who, 0) < last.opened:
                assert {c for c in shown if c[0] == who and c[::2] not in kept} == {
                    c for c in sent if c[0] == who and c[::2] not in kept
                }, who

    def drawn(self, tab):
        """Note which New Members ``tab``'s form lacks, and why."""
        missing = {
            key: change
            for key, change in self.people().items()
            if key not in tab.base["proposed_members"]
            and change.submitted_value is not None
            and change.execution not in CLOSED
        }
        tab.entered = {
            key for key, row in missing.items() if row.execution == "resolved_external"
        }
        # The form leaves out nobody else but those ignored when it was drawn.
        tab.ignored = missing.keys() - tab.entered - self.lost

    def edit(self, tab):
        """The Family changes some answers."""
        answers = tab.now
        for who in [MEMBER, *answers["proposed_members"]]:
            entry = answers["ministries"][group(who)][who]
            move = self.chance.random()
            if move < 0.4:
                entry["join"] = [m for m in JOINS if self.chance.random() < 0.5]
                if who == MEMBER:
                    entry["leave"] = [LEAVE] * (self.chance.random() < 0.5)
            elif who != MEMBER and move < 0.7:
                tab.change(renamed(who))
            elif who != MEMBER and move < 0.77:
                tab.change(removed(who))
        if len(answers["proposed_members"]) < 2 and self.chance.random() < 0.5:
            chosen = [m for m in JOINS if self.chance.random() < 0.7]
            tab.change(added(str(uuid4()), *chosen))
        self.note("edit", choices(answers), list(answers["proposed_members"]))

    def submit(self, tab):
        """Send the tab's answers, and judge what became of each request."""
        for members in tab.now["ministries"].values():
            for entry in members.values():
                entry.update({name: sorted(set(ids)) for name, ids in entry.items()})
        before = self.requests(tab)
        people = self.people()
        self.note("submit", choices(tab.now), list(tab.now["proposed_members"]))
        if not tab.submit(keep=self.chance.random() < 0.7):
            self.drawn(tab)
            self.reached["fresh form"] += 1
            self.note("fresh form", choices(tab.now), list(tab.now["proposed_members"]))
            return
        self.tabs.remove(tab)
        self.sent = choices(tab.now), tab
        self.reached["submits"] += 1
        for request, shown in before:
            self.judge(tab, people, request, shown)
        # A listed limit: a submit of a form drawn while a New Member was entered
        # withdraws one whose entry was undone since, and later forms lack them.
        self.lost |= tab.entered
        self.lost -= tab.now["proposed_members"].keys()
        now = self.people()
        for key, change in people.items():
            if change.execution not in CLOSED and now[key].execution == "cancelled":
                assert tab.took_out(key) or key in tab.entered, key
        self.one_for_each(tab, before)

    def requests(self, tab):
        """Every request in force, with the Ministry the tab's form showed for it:
        None when it showed none."""
        items = {
            entry["item"]: entry
            for entry in FamilyFormBaseline.objects.get(
                pk=tab.form["baseline"]
            ).shown_items
        }
        result = []
        for request in MinistryRequest.objects.exclude(state__in=CLOSED):
            entry, shown = items.get(str(request.pk)), None
            if entry and entry["shown"] != "baseline":
                shown = request.ministry_duid
                if entry["decision"]:
                    edit = MinistryWorkflowRevision.objects.get(pk=entry["decision"])
                    shown = edit.reviewed_ministry_duid
            result.append((request, shown))
        return result

    def judge(self, tab, people, request, shown):
        """Judge one request of the time before the submit."""
        who, action = request.entity_key, request.action
        now = MinistryRequest.objects.get(pk=request.pk)
        person = people.get(who)
        fixed = request.parish_added or entered(request)
        wanted = (who, action, request.ministry_duid) in choices(tab.now)
        showed = who == MEMBER or who in tab.base["proposed_members"]
        # Why the Family's answer may close the request.
        untick = showed and (who, action, shown) in choices(tab.base) - choices(tab.now)
        out = tab.took_out(who)
        ignored = (
            who in tab.ignored
            and person.decision == "ignored"
            and who not in tab.now["proposed_members"]
        )
        facts = (who, request.ministry_duid, request.state, now.state, shown)
        if now.state == "superseded":
            new = now.superseded_by
            assert wanted and (showed or ignored), facts
            assert (new.ministry_duid, new.action) == (request.ministry_duid, action)
            open_ = request.state in OPEN
            assert new.state == (request.state if open_ else "new"), facts
            assert new.assignee_id == (request.assignee_id if open_ else None), facts
            assert open_ or not fixed, facts
            # A decided one only when the Family newly chose its Ministry.
            newly = choices(tab.now) - choices(tab.base)
            assert open_ or (who, action, request.ministry_duid) in newly, facts
            self.reached["parish replaced"] += int(request.parish_added)
            return
        if now.state == "cancelled":
            assert not wanted and not fixed, facts
            assert untick or out or ignored, ("withdrawn, though wanted", facts)
            self.reached["over an Ignore"] += int(ignored)
            return
        assert (now.state, now.version) == (request.state, request.version), facts
        if who in tab.ignored and not ignored:
            self.reached["Ignore undone"] += 1
        if not showed and who in tab.now["proposed_members"]:
            self.reached["kept"] += 1
        if fixed:
            return
        if untick and not out:
            raise AssertionError(("taken back, and still there", facts))
        if request.state in OPEN and (out or ignored):
            # Nor does removing somebody Staff have entered (#3310).
            assert out and person.execution == "resolved_external", facts
            self.reached["removed, entered"] += 1

    def one_for_each(self, tab, before):
        """Every choice has a request, and no Ministry two open ones."""
        rows = list(MinistryRequest.objects.exclude(state__in=CLOSED))
        found = [(r.entity_key, r.ministry_duid) for r in rows if r.state in OPEN]
        assert len(found) == len(set(found)), found
        held = {
            (r.entity_key, r.action, ministry)
            for r in rows
            for ministry in (r.ministry_duid, r.reviewed_ministry_duid)
        }
        # An Edit undone while the form was open left its Ministry as shown.
        held |= {(r.entity_key, r.action, shown) for r, shown in before}
        assert choices(tab.now) <= held

    # --- Staff ---

    def moves(self):
        """Each decision Staff can take now: (person, what, action, options)."""
        for key, change in self.people().items():
            if change.submitted_value is None or change.execution in CLOSED:
                continue
            if change.execution == "resolved_external":
                yield key, change, "back_to_review", {"note": "Not typed yet"}
            elif change.decision == "unreviewed":
                yield key, change, "accept", {}
                yield key, change, "ignore", {}
                yield key, change, "enter", {}
            else:
                yield key, change, "back_to_review", {}
                yield key, change, "back_to_review", {}
                if change.decision == "approved":
                    yield key, change, "enter", {}
        for request in MinistryRequest.objects.exclude(state__in=CLOSED):
            who = request.entity_key
            if request.state in OPEN:
                yield who, request, "accept", {}
                yield who, request, "ignore", {}
                yield who, request, "ignore", {}
                if request.action == "join":
                    other = sum(JOINS) - request.ministry_duid
                    yield who, request, "edit", {"value": str(other)}
                if self.chance.random() < 0.3:
                    yield who, request, "assign", {}
            else:
                yield who, request, "back_to_review", {"note": "Again"}
                yield who, request, "back_to_review", {"note": "Again"}
                if request.outcome in ("joined", "leave_confirmed"):
                    yield who, request, "entered_by_hand", {}
        yield MEMBER, None, self.chance.choice((*JOINS, LEAVE)), {}

    def staff(self):
        """Take one of them."""
        moves = list(self.moves())
        # New Members themselves, then everything else, get an equal share.
        people = [move for move in moves if isinstance(move[1], ProposedChange)]
        if people and self.chance.random() < 0.5:
            moves = people
        who, item, action, options = self.chance.choice(moves)
        self.note(
            "staff", who, getattr(item, "ministry_duid", "person"), action, options
        )
        self.touched[who] = self.clock
        try:
            if item is None:
                self.home.add_request(action, "leave" if action == LEAVE else "join")
            elif isinstance(item, ProposedChange):
                self.home.decide_person(who, action, **options)
            elif action == "assign":
                self.home.assign(item)
            else:
                self.home.decide_request(item, action, **options)
        except (DecisionRefusal, StaleDecision) as refusal:
            # Such as an Edit into a Ministry the person has a request for.
            self.note("refused", str(refusal) or type(refusal).__name__)
        if action == "enter" and self.chance.random() < 0.5:
            self.refresh()

    # --- Any of it ---

    def refresh(self):
        """A refresh changes Member 3's name, so an open form must be reviewed."""
        self.note("refresh")
        self.home.refresh(f"Name{self.clock}")

    def step(self):
        """Do one thing."""
        self.clock += 1
        move = self.chance.random()
        if move < 0.42:
            self.staff()
        elif move < 0.48:
            self.refresh()
        elif not self.tabs or (len(self.tabs) < 2 and move < 0.58):
            self.open()
        else:
            # The older of two tabs mostly waits.
            newest = self.chance.random() < 0.8
            tab = self.tabs[-1 if newest else 0]
            if self.chance.random() < 0.4:
                self.edit(tab)
            else:
                self.submit(tab)


@pytest.mark.parametrize("seed", SEEDS)
def test_no_walk_is_ever_refused(response_service, seed):
    """Submits and decisions in any order, live and in Testing."""
    walk = Walk(Home(response_service, live=bool(seed % 3)), random.Random(seed))
    try:
        for _ in range(STEPS):
            walk.step()
    except BaseException:
        print(*walk.steps, sep="\n")
        raise
    print("reached", dict(walk.reached))
