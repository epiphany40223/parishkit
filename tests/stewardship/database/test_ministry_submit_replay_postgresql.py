"""The product does to Ministry requests what the model of the rule says (#3307).

``ministry_submit_model`` proves the rule over every state a person's requests can
reach. Here the real form, Staff's services, refreshes and the campaign take the
same steps in PostgreSQL, and after each one the stored rows, what the form shows
and what Ministry requests lists are the model's. So the rule, the readers and the
database's guards agree, and no submit is refused. A submit of a form that is out of
date is put onto a new one (#3371): the model takes the same step from that form with
the answer stored, and ``check_stale`` judges that answer by what the page sent.

First come the cases of the issues and their reviews, then random sequences over a
household: each person is a sequence of its own, as the rule reads one at a time.
A seed gives the same sequence in every run, so a failed one can be run again, and
CI always runs the same three. ``PARISHKIT_MINISTRY_WALKS`` runs so many others, from
``PARISHKIT_MINISTRY_FIRST``: do that by hand after a change to the rule or the form.
"""

import json
import os
import random
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from django.db import connection, transaction

from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.reports.ministries import MinistryQuery
from parishkit.stewardship.reports.ministry_followup import (
    FollowupQuery,
    selection_filters,
)
from parishkit.stewardship.responses import ministry_requests
from parishkit.stewardship.responses.models import (
    FamilyFormBaseline,
    ProposedChange,
    Submission,
)
from parishkit.stewardship.responses.reviewed import (
    CENSUS,
    MINISTRY,
    entries_of,
    shown_choices,
    standing,
    standing_requests,
)
from parishkit.stewardship.workflows.models import MinistryRequest

from .. import ministry_submit_model as model
from .census_decisions import decide as decide_change
from .census_decisions import mark
from .earlier_guards import REPLACED_BY_0250, definition_before
from .response_builders import configure
from .test_ministry_submit_postgresql import Home, Tab, member

pytestmark = pytest.mark.django_db(transaction=True)

# Chosen for the rare cases they reach, which each prints at its end (``reached``);
# after a change to ``Walk`` or the model's steps, look whether they still do. In all
# three an older tab submits after another. 1373: a New Member ignored or removed
# since is left out or proposed again, an entered one is taken back, a Confirmed mark
# is undone. 2271 (Testing): a dropped Ministry leaves with its last request, and the
# Ministry part is refused. 4112: a New Member the page changed was entered before.
SEEDS = (1373, 2271, 4112)
if {"PARISHKIT_MINISTRY_FIRST", "PARISHKIT_MINISTRY_WALKS"} & os.environ.keys():
    FIRST = int(os.environ.get("PARISHKIT_MINISTRY_FIRST", "0"))
    SEEDS = range(FIRST, FIRST + int(os.environ.get("PARISHKIT_MINISTRY_WALKS", "3")))
ROUNDS = 40
STAGES = {"open": "to_review", "accepted": "to_enter_by_hand"} | {
    "entered": "entered_by_hand",
    "ignored": "ignored",
    "confirmed": "confirmed",
}
ACTIONS = {
    "accept": "accept",
    "ignore": "ignore",
    "undo": "back_to_review",
    "enter": "entered_by_hand",
    "undo enter": "back_to_review",
    "undo confirmed": "back_to_review",
}


def entity(key):
    """How a person is stored: a Member has a DUID, a New Member a local id."""
    return ("member" if key.isdecimal() else "proposed_member", key)


@contextmanager
def ministry_part_refused():
    """The rule also asks for a request nobody's answer has, so the request guard
    refuses the Ministry part of a submit after some of it is done."""
    judge = ministry_requests.judge

    def wrong(*args, **options):
        """The product's rule, and one Ministry too many."""
        withdraw, make = judge(*args, **options)
        return withdraw, make | {("join", 999)}

    ministry_requests.judge = wrong
    try:
        yield
    finally:
        ministry_requests.judge = judge


class Replay:
    """A household in the product, and each person's world in the model."""

    def __init__(self, home, members):
        self.home = home
        self.worlds = {key: model.start(False, tabs=2) for key in members}
        self.rows = {key: [] for key in members}  # each world's requests, by id
        self.tabs = [None, None]
        self.old = [None, None]  # a tab that another one's submit left behind
        # How many of each New Member's changes Staff marked Entered and have not
        # undone. An undo reverts only the newest entry; one made before the Family
        # took the person off and added them again still stands. While any stands
        # they are never proposed again (``reviewed.entered_members``).
        self.entered = Counter()
        self.steps, self.reached = [], Counter()

    def new_id(self):
        """The local id a page gives a New Member."""
        return uuid4()

    def join(self):
        """Somebody the Family could add; their key."""
        key = str(self.new_id())
        offered = next(iter(self.worlds.values())).offered
        new = model.start(True, tabs=2)._replace(offered=offered)
        # The open forms lack them, as they lack anybody not added yet.
        self.worlds[key] = new._replace(
            forms=tuple(tab and (None, offered, ()) for tab in self.forms())
        )
        self.rows[key] = []
        return key

    def forms(self):
        """Whether each tab has a form."""
        return [tab is not None for tab in self.tabs]

    # --- The Family ---

    def open(self, number):
        """Open a tab, in place of one left behind by another's submit."""
        self.old[number] = None
        self.tabs[number] = Tab(self.home)
        for key, world in self.worlds.items():
            self.worlds[key] = model.open_form(world, number)
        self.check_form(number)

    def drawn(self, key, number):
        """The choices a tab's form drew for a person, or None without them."""
        world = self.worlds[key]
        if not (world.forms[number] and world.forms[number][0]):
            return None
        return frozenset(r.shown[number] for r in world.requests) - {None}

    def untouched(self, key, number):
        """What the page sends for a person the Family leaves alone."""
        drawn, world = self.drawn(key, number), self.worlds[key]
        if drawn is None or world.limited is None:
            return drawn
        return model.limit(world)

    def submit(self, number, answers, *, refused=False):
        """Send each person's answer in ``answers``, everybody else as drawn.
        ``refused`` has the database refuse the Ministry part, which changes no
        request; not on a form that is out of date."""
        tab = self.tabs[number] or self.old[number]
        stale = any(
            world.forms[number] is None or not model.fresh(world, number)
            for world in self.worlds.values()
        )
        not_asked = ()
        if stale:
            answers, not_asked = self.submit_stale(tab, number, answers)
        else:
            answers = {k: self.untouched(k, number) for k in self.worlds} | answers
            for key, answer in answers.items():
                self.give(tab, key, answer)
        if refused and not stale:
            with ministry_part_refused():
                assert tab.submit()
            for key, answer in answers.items():
                self.worlds[key] = model.refuse(self.worlds[key], number, answer)
            self.reached["refused"] += 1
            self.settle(number)
            return True
        if not stale:
            assert tab.submit()
        response = Submission.objects.order_by("-family_version").first()
        self.reached["submits"] += 1
        for key, answer in answers.items():
            world = self.worlds[key]
            after, withdrawn, made = model.submit(world, number, answer)
            if key in not_asked and not isinstance(answer, model.Limited):
                # Nobody gave that No (#3490): the last answer stays (#3491).
                after = after._replace(limited=world.limited)
            broken = model.check(world, number, answer, after, withdrawn, made)
            assert not broken, (key, broken)
            self.reached["withdrawn"] += len(withdrawn)
            self.reached["made"] += len(made)
            # Staff ignored or edited what the checkbox alone says again.
            self.reached["kept from the checkbox"] += len(
                model.repeats(world, answer)
                - {model.stands_for(request) for request in after.requests}
            )
            new = {
                (row.action, row.ministry_duid): row.pk
                for row in MinistryRequest.objects.filter(
                    submission=response, entity_key=key, parish_added=False
                )
            }
            assert new.keys() == made, (key, new, made)
            kept = []
            for position, pk in enumerate(self.rows[key]):
                if position not in withdrawn:
                    kept.append(pk)
                    continue
                row = MinistryRequest.objects.get(pk=pk)
                successor = {choice[1]: pk for choice, pk in new.items()}.get(
                    row.ministry_duid
                )
                assert (row.state, row.superseded_by_id) == (
                    "superseded" if successor else "cancelled",
                    successor,
                )
            self.rows[key] = kept + [new[choice] for choice in sorted(made)]
            self.worlds[key] = after
        self.settle(number)
        return True

    def submit_stale(self, tab, number, answers):
        """Submit a form that is out of date, with the ``answers`` its page could
        give and the rest as drawn. Brings each world to the new form the server
        put the submit onto, and returns the answers it stored, and for whom the
        page gave none."""
        options = {row["id"] for row in tab.form["ministries"]["options"]}
        for key in self.worlds:
            drawn = self.on_page(tab, key)
            if drawn is None and not (
                self.worlds[key].person == "none" and answers.get(key)
            ):
                continue  # not on the page, or reported moved there: as drawn
            group = "members" if key.isdecimal() else "proposed_members"
            entry = tab.form["ministries"][group].get(key, {})
            current = set(entry.get("current", ())) & options
            possible = {("leave", m) for m in current} | {
                ("join", m) for m in options - current
            }
            answer = answers.get(key, drawn)
            if isinstance(answer, model.Limited):
                answer = model.Limited(c for c in possible if c[0] == "leave")
            elif answer is not None:
                answer = answer & possible
            self.give(tab, key, answer)
        baseline = FamilyFormBaseline.objects.get(pk=tab.form["baseline"])
        drawn_after = baseline.prior_submission
        since = drawn_after.family_version if drawn_after else 0
        page = shown_choices(entries_of(baseline.shown_items, MINISTRY))
        sent = {key: self.said(tab.now, key) for key in self.worlds}
        assert tab.submit()
        response = Submission.objects.order_by("-family_version").first()
        self.reached["stale submits"] += 1
        self.reached["after another submit"] += since + 1 < response.family_version
        stored = {}
        for key, world in self.worlds.items():
            stored[key] = self.said(response.answers, key)
            later = MinistryRequest.objects.filter(
                pk__in=self.rows[key],
                parish_added=False,
                submission__family_version__gt=since,
            ).values_list("pk", flat=True)
            onto = model.refetch(
                world,
                number,
                [page.get(str(pk)) for pk in self.rows[key]],
                {i for i, pk in enumerate(self.rows[key]) if pk in later},
                sent[key],
                stored[key],
            )
            took_off = sent[key] is None and self.on_page(tab, key) is not None
            if took_off and world.person == "entered":
                # Taking back a New Member Staff entered since reaches Staff.
                onto = onto._replace(
                    forms=model.put(
                        onto.forms, number, (True, world.offered, world.listed)
                    )
                )
                self.reached["entered, taken back"] += 1
            # Whom the data spec leaves out whatever the page says: a Member gone
            # from the household or reported moved on another tab, and a New Member
            # Staff entered.
            left_out = world.person in ("unlisted", "gone", "entered")
            if (
                world.person in ("ignored", "removed")
                and world.forms[number] is None
                and sent[key] is not None
            ):
                # Another response came after the page was drawn, so the form the
                # Submit is put onto is drawn afresh, and it leaves out a New Member
                # Staff ignored or another response removed. The page sends only
                # the New Members it drew, so it had this one, and it decides: one
                # it changed (a Ministry is enough; the replay never edits a New
                # Member's details) is proposed again, To review, unless any entry
                # of Staff's for them still stands
                # (test_an_ignored_new_members_unticked_ministry); one it left as
                # drawn stays as Staff or that response left them (the data spec's
                # "unless this page changed that person", in the spirit of #3371's
                # 2026-12-19 decision; test_an_ignored_new_member_left_alone).
                # Decided here from the page alone, then the product must agree
                # (#3529).
                changed = sent[key] != self.on_page(tab, key)
                again = changed and self.entered[key] == 0
                left_out = not again
                if again:
                    # The refetch's ``showed`` only says the page had their requests.
                    onto = onto._replace(person="open")
                    self.reached["proposed again"] += 1
                elif changed:
                    self.reached["changed but entered, left out"] += 1
                else:
                    self.reached["left out again"] += 1
            self.worlds[key] = onto
            self.check_stale(key, sent[key], stored[key], left_out)
        return stored, {key for key in sent if sent[key] is None}

    def check_stale(self, key, sent, kept, left_out):
        """The stored answer ``kept`` is what the page ``sent``, whole, less what
        can't be asked any more; whatever Staff or another tab did since. There is
        none only for a person ``left_out``: the model would take a lost answer for
        the Family's own removal (#3855)."""
        if sent is None:
            return  # moved, taken off or not asked about: the model judges that
        world = self.worlds[key]
        assert (kept is None) == left_out, (key, world, sent, kept)
        if left_out:
            self.reached["sent but left out"] += 1
            return
        if isinstance(sent, model.Limited):
            assert kept == model.limit(world), (key, sent, kept)
            return
        assert kept == {c for c in sent if model.can_show(world, c)}, (key, sent, kept)
        self.reached["decided meanwhile"] += sum(
            r.own in sent and model.stands_for(r) != r.own for r in world.requests
        )

    def said(self, answers, key):
        """A person's choices in some answers, sent or stored; None without any."""
        group = "members" if key.isdecimal() else "proposed_members"
        entry = answers["ministries"][group].get(key)
        if entry is None:
            return None
        service = (answers.get("service") or {}).get(group, {}).get(key, {})
        limited = group == "members" and service.get("cannot_serve")
        return (model.Limited if limited else frozenset)(
            (action, ministry)
            for action in ("join", "leave")
            for ministry in entry.get(action, ())
            if ministry in model.MINISTRIES
        )

    def on_page(self, tab, key):
        """The choices a tab's own form drew for a person, whatever came since; None
        for one it did not ask about."""
        if any(row["id"] == key and row["request"] for row in tab.form["members"]):
            return None
        return self.said(tab.form, key)

    def settle(self, number):
        """A response is stored: no tab has a form that counts, and all is checked."""
        self.old = [tab if at != number else None for at, tab in enumerate(self.tabs)]
        self.tabs = [None, None]
        self.check()

    def give(self, tab, key, answer):
        """Put one person's answer in a tab's answers."""
        answers, (kind, _) = tab.now, entity(key)
        if kind == "member":
            service = answers.setdefault(
                "service", {"members": {}, "proposed_members": {}}
            )
            service["members"].pop(key, None)
            if isinstance(answer, model.Limited):
                service["members"][key] = {"cannot_serve": True}
            people, group = answers["members"], answers["ministries"]["members"]
            if key not in people:
                return  # ParishSoft does not list them
            if answer is None:
                if "moved_household" not in people[key]:
                    people[key] = {"moved_household": True, "confirmed": True}
                group.pop(key, None)
                return
            if "moved_household" in people[key]:
                row = next(row for row in tab.form["members"] if row["id"] == key)
                people[key] = {item["name"]: item["value"] for item in row["fields"]}
            group[key] = {"join": [], "leave": []}
        else:
            people = answers["proposed_members"]
            group = answers["ministries"]["proposed_members"]
            if answer is None:
                people.pop(key, None)
                group.pop(key, None)
                return
            people.setdefault(key, member(first_name="New", last_name="Person"))
            group[key] = {"join": []}
        for action, ministry in sorted(answer):
            group[key][action].append(ministry)

    # --- Staff, ParishSoft and the campaign ---

    def staff(self, key, what, *, newest=False):
        """Take one of Staff's steps about a person."""
        world = self.worlds[key]
        taken = [after for step, after in model.staff(world) if step == what]
        after = taken[-1 if newest else 0]
        self.reached["Confirmed undone"] += what[0] == "undo confirmed"
        if what[0] == "person":
            self.decide_person(key, world.person, what[1])
            # Entered is reached only from open or accepted, and left only for
            # accepted, Staff's undo of the newest change's entry.
            if what[1] == "entered":
                self.entered[key] += 1
            elif world.person == "entered":
                self.entered[key] -= 1
        elif what[0] == "add":
            action, ministry = what[1]
            request = self.home.add_request(ministry, action, member=key)
            self.rows[key].append(request.pk)
        else:
            (position,) = (
                i
                for i, request in enumerate(world.requests)
                if request != after.requests[i]
            )
            request = MinistryRequest.objects.get(pk=self.rows[key][position])
            if what[0].startswith("edit"):
                value = what[0].split()[-1]
                self.home.decide_request(request, "edit", value=value)
            else:
                note = "Again" if what[0].startswith("undo") else ""
                self.home.decide_request(request, ACTIONS[what[0]], note=note)
        self.worlds[key] = after
        self.check([key])

    def decide_person(self, key, before, state):
        """Bring a New Member, or a Member's reported move, to a decision."""
        home, name = self.home, "new_member" if state != "ignore the move" else None
        change = (
            ProposedChange.objects.filter(
                entity_key=key, field=name or "moved_household"
            )
            .order_by("-submission__family_version")
            .first()
        )
        if state == "entered":
            mark(home.harness, home.admin, [change])
            return
        action = {"ignored": "ignore", "ignore the move": "ignore"}.get(state)
        if action is None:
            action = "accept" if before == "open" else "back_to_review"
        note = "Not typed yet" if before == "entered" else ""
        decide_change(home.harness, home.admin, [change], action, note=note)

    def campaign(self, ministry):
        """The campaign offers or drops a Ministry."""
        offered = model.toggle(next(iter(self.worlds.values())).offered, ministry)
        configure(self.home.harness, selected=(4, *offered))
        for key, world in self.worlds.items():
            self.worlds[key] = world._replace(offered=offered)

    def refresh(self, listed=(), moved=()):
        """A refresh: ``listed`` are (Member, Ministry) pairs ParishSoft begins or
        stops to list, and ``moved`` the Members it stops or begins to list."""
        for key in moved:
            world = self.worlds[key]
            self.worlds[key] = world._replace(
                person="unlisted" if world.person == "here" else "here",
                forms=(None, None),
                requests=tuple(r._replace(shown=(None, None)) for r in world.requests),
            )
        for key, world in self.worlds.items():
            if world.new_member:
                continue
            now = world.listed
            for who, ministry in listed:
                if who == key:
                    now = model.toggle(now, ministry)
            if world.person == "unlisted":
                # ParishSoft's data gives no evidence about them.
                self.worlds[key] = world._replace(listed=now)
            else:
                self.worlds[key] = model.refresh(world, now)
        self.home.refresh(
            rosters={
                key: world.listed
                for key, world in self.worlds.items()
                if not world.new_member
            },
            missing={
                key for key, world in self.worlds.items() if world.person == "unlisted"
            },
        )
        self.check()

    # --- The product beside the model ---

    def check(self, people=None):
        """The stored requests, and each New Member, are the model's."""
        with work_transaction():
            found = standing_requests(
                Submission.objects.order_by("-family_version").first()
            )
        for key in people or self.worlds:
            world = self.worlds[key]
            stored = {
                row.pk: standing(row, stage)
                for row, stage in found.get(entity(key), [])
            }
            assert list(map(stored.get, self.rows[key])) == [
                request[:4] for request in world.requests
            ], (key, world)
            assert len(stored) == len(self.rows[key]), (key, world, stored)
            if world.new_member:
                assert self.person(key) == world.person, key

    def person(self, key):
        """A New Member's state, as the model names it. Never two open changes."""
        changes = list(
            ProposedChange.objects.filter(entity_key=key).order_by(
                "submission__family_version"
            )
        )
        if not changes:
            return "none"
        closed = ("cancelled", "superseded")
        in_force = [row for row in changes if row.execution not in closed]
        assert len([row for row in in_force if row.execution == "pending"]) <= 1
        last = changes[-1]
        if last not in in_force or last.submitted_value is None:
            return "removed"
        if last.execution == "resolved_external":
            return "entered"
        return {"ignored": "ignored", "approved": "accepted"}.get(last.decision, "open")

    def check_form(self, number):
        """A tab's form shows each person, and each request, as the model does."""
        form = self.tabs[number].form
        items = FamilyFormBaseline.objects.get(pk=form["baseline"]).shown_items
        recorded = shown_choices(entries_of(items, MINISTRY))
        latest = Submission.objects.order_by("-family_version").first()
        for key, world in self.worlds.items():
            kind, _ = entity(key)
            group = "members" if kind == "member" else "proposed_members"
            drawn = form["ministries"][group].get(key)
            gone = any(row["id"] == key and row["request"] for row in form["members"])
            showed = world.forms[number][0]
            assert (drawn is not None and not gone) == bool(showed), (key, world)
            assert [recorded.get(str(pk)) for pk in self.rows[key]] == [
                request.shown[number] for request in world.requests
            ], (key, world)
            if kind == "proposed_member":
                entries = [
                    entry["shown"] != "baseline"
                    for entry in entries_of(items, CENSUS)
                    if entry["key"] == key
                ]
                # One removed after Staff entered them leaves a change that says so
                # (#3292), recorded as not shown: they are not on the form either way.
                if world.person != "removed" or entries != [False]:
                    assert entries == ([] if showed is None else [showed]), (key, world)
            if showed:
                choices = [
                    (action, ministry)
                    for action in ("join", "leave")
                    for ministry in drawn.get(action, [])
                    if ministry in model.MINISTRIES
                ]
                # Each choice is drawn once, however many requests it is for.
                assert len(choices) == len(set(choices))
                assert set(choices) == self.drawn(key, number), (key, world)
                limited = form["service"][group][key]["cannot_serve"]
                assert limited == (world.limited is not None), (key, world)
                if limited and not latest.answers["service"][group].get(key, {}).get(
                    "cannot_serve"
                ):
                    self.reached["box from an older response"] += 1

    def check_list(self):
        """Ministry requests lists every request, at its own stage, until the Family
        withdraws or replaces it. An Ignored one the parish added can be History's,
        and one set aside with its ignored New Member is."""
        listed = self.home.stages()
        for key, world in self.worlds.items():
            if world.person == "unlisted":
                continue
            for pk, request in zip(self.rows[key], world.requests, strict=True):
                if gives_way(request):
                    continue
                aside = model.set_aside(world, request)
                stage = "history" if aside else STAGES[request.state]
                assert listed.get(str(pk)) == stage, (key, request)


# --- The lists -----------------------------------------------------------------


def gives_way(request):
    """Whether a newer request can take this one's place in the lists: only an
    Ignored one the parish added (#2173)."""
    return request.parish and request.state == "ignored"


LISTS = [name for name in REPLACED_BY_0250 if "guard" not in name and "eff" not in name]
NOBODY = "'{}'::bigint[]"


def read_lists(cursor, campaign, scope):
    """What every Ministry list gives now: ``{list: {request id: row}}``, and By
    Ministry's counts. Staff's and a leader's, for the answers that count."""
    live = scope[0] == "live"
    ids = {"c": campaign, "mode": scope[0], "epoch": scope[1]}
    answers = "" if live else ",%(mode)s,%(epoch)s::uuid"
    current = FollowupQuery(state="any")
    found, counts = {}, {}

    def read(name, call, **values):
        """One call's document."""
        cursor.execute(f"SELECT public.{call}::text", ids | values)
        return found.setdefault(name, {}), json.loads(cursor.fetchone()[0])

    for history in ("current", "all"):
        chosen = selection_filters(replace(current, history=history), every_member=True)
        function = f"stewardship_ministry_followup_v{1 if live else 3}"
        for who, reader in (("staff", f"true,{NOBODY}"), ("leader", "false,ARRAY[11]")):
            rows, document = read(
                f"worklist, {history}, {who}",
                f"{function}(%(c)s,%(f)s::jsonb,{reader},NULL{answers})",
                f=chosen,
            )
            rows |= {row["id"]: row for row in document["rows"]}
        query = MinistryQuery(state="any", history=history)
        chosen = json.dumps(query.selection_filters())
        function = f"stewardship_ministry_report_v{3 if live else 5}"
        for ministry in (4, *model.MINISTRIES):
            for action in ("join", "leave"):
                rows, document = read(
                    f"By Ministry, {history}",
                    f"{function}(%(c)s,%(f)s::jsonb,true,{NOBODY}{answers},"
                    f"{ministry},'{action}')",
                    f=chosen,
                )
                rows |= {row["id"]: row for row in document["rows"]}
            # None for a Ministry not offered any more that has no request.
            for row in document["summaries"]:
                counts[history, row["duid"]] = row
    function = f"stewardship_ministry_packet_v{1 if live else 2}"
    rows, document = read(
        "packet", f"{function}(%(c)s,NULL,true,true,{NOBODY}{answers})"
    )
    for section in document["sections"]:
        rows |= {row["id"]: row for row in section["rows"]}
    return found, counts


def compare_set_aside(replay, now, now_counts, before, before_counts):
    """Frozen file 0251 takes the requests set aside, and nothing else, out of every
    list of current ones; the worklist's every-revision reading marks them.

    By Ministry and the packet list a Ministry the campaign dropped only while a
    current request holds it there, and one set aside does not. So with the last of
    them the whole Ministry goes, the requests withdrawn from it included (#3557)."""
    aside = {
        str(pk)
        for key, world in replay.worlds.items()
        for pk, request in zip(replay.rows[key], world.requests, strict=True)
        if model.set_aside(world, request)
    }
    replay.reached["set aside"] += len(aside)
    # From the earlier lists and the model, not from today's, which must agree.
    every_row = before["By Ministry, all"]
    held = {
        row["ministry_duid"]
        for key, row in every_row.items()
        if key not in aside and row["state"] not in ("cancelled", "superseded")
    }
    left_out = {
        duid for (_, duid), was in before_counts.items() if was["in_campaign"] is False
    } - held
    with_ministry = {
        key for key, row in every_row.items() if row["ministry_duid"] in left_out
    }
    replay.reached["left with their Ministry"] += len(with_ministry - aside)
    for name, rows in now.items():
        gone_rows = aside
        if name.startswith("worklist, all"):
            gone_rows = set()
        elif name == "By Ministry, all":
            gone_rows = with_ministry
        elif name == "packet":  # current requests, and the latest withdrawn ones
            gone_rows = aside | with_ministry
        assert rows.keys() == before[name].keys() - gone_rows, name
        for key, row in rows.items():
            assert row.get("set_aside", False) == (
                key in aside and name.startswith("worklist")
            )
            was = before[name][key]
            if key in aside:
                assert row["latest"] is False
                continue
            mine = {field: row[field] for field in row if field != "set_aside"}
            assert mine == was, (name, key)
    rows = before["By Ministry, current"]
    gone = Counter(
        (rows[key]["ministry_duid"], rows[key]["action"]) for key in aside & rows.keys()
    )
    assert sum(gone.values()) == len(aside)
    for place, was in before_counts.items():
        left = now_counts.get(place, {"joining": 0, "leaving": 0, "requests": 0})
        taken = gone[place[1], "join"]
        assert was["joining"] - left["joining"] == taken, place
        assert was["requests"] - left["requests"] == taken, place
        # Only a Ministry the campaign dropped goes with its last request.
        assert (place not in now_counts) == (place[1] in left_out), place


def compare_lists(replay):
    """Read every list with the functions before frozen file 0250 and with its own,
    on the same rows. Returns the requests that only the new ones list.

    No list loses a row or changes one, but for "latest"; and each added row is one
    that nobody withdrew or replaced, which a newer one for its Ministry used to hide.
    """
    campaign = replay.home.harness.campaign.pk
    response = Submission.objects.order_by("-family_version").first()
    scope = (response.mode, response.rehearsal_epoch_id)
    with transaction.atomic(), connection.cursor() as cursor:
        now, now_counts = read_lists(cursor, campaign, scope)
        for name in LISTS:
            cursor.execute(definition_before("0251", name))
        new, new_counts = read_lists(cursor, campaign, scope)
        for name in LISTS:
            cursor.execute(definition_before("0250", name))
        old, old_counts = read_lists(cursor, campaign, scope)
        transaction.set_rollback(True)
    compare_set_aside(replay, now, now_counts, new, new_counts)
    standing_ids, leaders = set(), {}
    for key, world in replay.worlds.items():
        for pk, request in zip(replay.rows[key], world.requests, strict=True):
            if not gives_way(request):
                standing_ids.add(str(pk))
                if world.person != "unlisted":
                    leaders[str(pk)] = request.now[1]
    hidden = set()
    for name in new:
        before, after = old[name], new[name]
        assert before.keys() <= after.keys(), name
        added = after.keys() - before.keys()
        assert added <= standing_ids, name
        hidden |= added
        for key in before:
            assert (before[key] | {"latest": 0}) == (after[key] | {"latest": 0}), name
            if before[key].get("latest") is False and after[key]["latest"]:
                assert key in standing_ids
                hidden.add(key)
    assert new_counts.keys() == old_counts.keys()
    for key, count in new_counts.items():
        was = old_counts[key]
        more = {
            name: count[name] - was[name]
            for name in count
            if name != "name" and type(count[name]) is int and name != "duid"
        }
        assert all(value >= 0 for value in more.values()), (key, more)
        assert more["requests"] == more["joining"] + more["leaving"]
        assert more["requests"] == more["unresolved"] + more["completed"]
    # Each list of current requests has every request that stands: Staff's, a
    # leader's (of their Ministry) and By Ministry's.
    assert standing_ids <= new["worklist, current, staff"].keys()
    ushers = {pk for pk, ministry in leaders.items() if ministry == 11}
    assert ushers <= new["worklist, current, leader"].keys()
    assert leaders.keys() <= new["By Ministry, current"].keys()
    return hidden


# --- The cases -----------------------------------------------------------------


def take(replay, key, step):
    """Take one of the model's named steps for the person ``key``."""
    replay.steps.append(step)
    kind, *rest = step
    if kind == "open":
        replay.open(rest[0])
    elif kind in ("submit", "refused"):
        sent = None if rest[1] is None else frozenset(rest[1])
        if rest[1] == model.LIMITED:
            sent = model.limit(replay.worlds[key])
        assert replay.submit(rest[0], {key: sent}, refused=kind == "refused")
    elif kind == "staff":
        replay.staff(key, tuple(rest), newest=True)
    elif kind == "campaign":
        replay.campaign(rest[0])
    else:
        replay.refresh(listed=[(key, rest[0][1])])


@pytest.mark.parametrize("new_member", [False, True], ids=["member", "new member"])
def test_the_cases_of_the_issues(response_service, new_member):
    """Each case ends as the model says it must, one person after the other."""
    cases = [case for case in model.CASES if case[1] == new_member]
    members = [str(100 + number) for number in range(len(cases))]
    home = Home(response_service, members=members)
    replay = Replay(home, members)
    replay.open(0)
    replay.submit(0, {})
    for (name, _, steps, left, shows), who in zip(cases, members, strict=True):
        key = replay.join() if new_member else who
        offered = replay.worlds[key].offered
        try:
            for step in steps:
                take(replay, key, step)
            world = replay.worlds[key]
            got = {(r.own[1], r.now[1], r.state) for r in world.requests}
            assert got == left
            replay.open(0)
            assert {c[1] for c in replay.drawn(key, 0) or ()} == (shows or set())
        except BaseException as error:
            error.add_note(f"{name}: {replay.steps}")
            raise
        replay.steps.clear()
        for ministry in {*offered} ^ {*replay.worlds[key].offered}:
            replay.campaign(ministry)
    replay.check_list()


def test_an_older_tab_proposes_an_ignored_new_member_again(response_service):
    """Another tab submits, then Staff ignore a New Member; the older tab unticks
    their Ministry. They are proposed again, To review, and the request goes: the
    path of a random sequence that once failed (#3371)."""
    members = ["100"]
    replay = Replay(Home(response_service, members=members), members)
    replay.open(0)
    replay.submit(0, {})
    key = replay.join()
    replay.open(0)
    replay.submit(0, {key: frozenset({("join", 11)})})
    replay.open(0)
    replay.open(1)
    replay.submit(0, {})
    replay.staff(key, ("person", "ignored"))
    replay.submit(1, {key: frozenset()})
    assert replay.worlds[key].person == "open"
    assert replay.reached["proposed again"] == 1
    assert MinistryRequest.objects.get(entity_key=key).state == "cancelled"


def test_an_older_tab_leaves_an_ignored_new_member_ignored(response_service):
    """The same, but the older tab leaves the New Member as drawn: Staff's Ignore
    stands, and so does their request, set aside with them (#3529)."""
    members = ["100"]
    replay = Replay(Home(response_service, members=members), members)
    replay.open(0)
    replay.submit(0, {})
    key = replay.join()
    replay.open(0)
    replay.submit(0, {key: frozenset({("join", 11)})})
    replay.open(0)
    replay.open(1)
    replay.submit(0, {})
    replay.staff(key, ("person", "ignored"))
    replay.submit(1, {})
    assert replay.worlds[key].person == "ignored"
    assert replay.reached["left out again"] == 1
    assert MinistryRequest.objects.get(entity_key=key).state == "new"


def test_a_dropped_ministry_leaves_with_its_last_request_set_aside(response_service):
    """The campaign drops a Ministry that one Member withdrew from, and Staff ignore
    the New Member who still asks for it: By Ministry and the packet list neither
    request any more, a case that a random sequence met only by chance (#3557)."""
    members = ["100"]
    replay = Replay(Home(response_service, members=members), members)
    replay.open(0)
    replay.submit(0, {})
    key = replay.join()
    asks = frozenset({("join", 11)})
    replay.open(0)
    replay.submit(0, {"100": asks, key: asks})
    replay.open(0)
    replay.submit(0, {"100": frozenset()})
    replay.campaign(11)
    compare_lists(replay)
    assert replay.reached["left with their Ministry"] == 0
    replay.staff(key, ("person", "ignored"))
    compare_lists(replay)
    assert replay.reached["left with their Ministry"] == 1


# --- Random sequences ----------------------------------------------------------


class Walk(Replay):
    """Random steps, by the model's own list of what can happen next."""

    def __init__(self, home, members, chance):
        super().__init__(home, members)
        self.chance = chance

    def new_id(self):
        """An id from the seed too: ``round`` draws people in the order of their
        keys, so ids of their own chance made each run of a seed another walk, and
        a failed one could not be run again (#3855)."""
        return UUID(int=self.chance.getrandbits(128), version=4)

    def note(self, *step):
        """Record a step, for a failure's report."""
        self.steps.append(step)

    def decide(self, key):
        """One decision about a person, if Staff can take any."""
        world = self.worlds[key]
        if world.person in ("unlisted", "none") and not world.requests:
            return
        last = Submission.objects.order_by("-family_version").first()
        moves = [
            (what, after)
            for what, after in model.staff(world)
            # A decision needs a Member ParishSoft lists, an Add one whom the
            # Family's last response has, and an Edit a Ministry still offered.
            if world.person != "unlisted"
            and (what[0] != "add" or key in last.answers["members"])
            and not (
                what[0].startswith("edit")
                and int(what[0].split()[-1]) not in world.offered
            )
        ]
        # A request's Edit, undone or not, is what used to go wrong.
        edits = [move for move in moves if "edit" in move[0][0] or "undo" in move[0][0]]
        if edits and self.chance.random() < 0.4:
            moves = edits
        if moves:
            what, _ = self.chance.choice(moves)
            self.note("staff", key, what)
            self.reached["staff"] += 1
            self.staff(key, what)

    def answer(self, number):
        """Each person's answer: mostly as drawn, or with one or any choices changed."""
        answers = {}
        for key, world in self.worlds.items():
            if world.forms[number] is None:
                continue
            possible = model.answers(world, number)
            drawn, move = self.drawn(key, number), self.chance.random()
            leaves = drawn is None or world.limited is not None
            if move < 0.35 or (leaves and move < 0.6):
                continue
            if move > 0.9 and any(isinstance(each, model.Limited) for each in possible):
                answers[key] = model.limit(world)
                continue
            near = [
                answer
                for answer in possible
                if answer is not None and len(answer ^ (drawn or frozenset())) == 1
            ]
            answers[key] = self.chance.choice(near if near and move < 0.8 else possible)
        self.note("submit", number, answers)
        return answers

    def answer_late(self, tab):
        """Answers of a tab that another one's submit left behind: for some people
        one choice changed, "Cannot participate", or taken off the page."""
        answers = {}
        for key in self.worlds:
            drawn, move = self.on_page(tab, key), self.chance.random()
            if drawn is None or move < 0.5:
                continue
            if move > 0.93:
                answers[key] = None
            elif move > 0.88 and key.isdecimal():
                answers[key] = model.Limited()
            else:
                ministry = self.chance.choice(model.MINISTRIES)
                action = self.chance.choice(("join", "leave"))
                answers[key] = frozenset(drawn) ^ {(action, ministry)}
        self.note("late submit", answers)
        return answers

    def round(self):
        """One thing happens to the household."""
        move = self.chance.random()
        members = [key for key in self.worlds if key.isdecimal()]
        number = self.chance.randrange(2) if self.chance.random() < 0.4 else 0
        if move < 0.3:
            for key in self.chance.sample(sorted(self.worlds), k=len(self.worlds) // 3):
                self.decide(key)
        elif move < 0.37:
            ministry = self.chance.choice(model.MINISTRIES)
            self.note("campaign", ministry)
            self.campaign(ministry)
        elif move < 0.47:
            listed = [
                (key, self.chance.choice(model.MINISTRIES))
                for key in members
                if self.chance.random() < 0.4
            ] or [(members[0], 9)]  # none would leave the model's forms fresh
            here = [k for k in members if self.worlds[k].person in ("here", "unlisted")]
            moved = [key for key in here if self.chance.random() < 0.08]
            self.note("refresh", listed, moved)
            self.refresh(listed, moved)
        elif self.tabs[number] is None and self.old[number] and move < 0.75:
            self.submit(number, self.answer_late(self.old[number]))
        elif self.tabs[number] is None or move < 0.5:
            self.note("open", number)
            self.open(number)
        else:
            refused = self.chance.random() < 0.08
            if refused:
                self.note("the next submit's Ministry part is refused")
            self.submit(number, self.answer(number), refused=refused)
            # Somebody taken off for good makes room for another.
            for key in [k for k, w in self.worlds.items() if w.person == "removed"]:
                if self.chance.random() < 0.5 and not self.worlds[key].requests:
                    del self.worlds[key], self.rows[key]
                    self.join()


@pytest.mark.parametrize("seed", SEEDS)
def test_random_sequences_follow_the_model(response_service, seed):
    """Submits, decisions, refreshes and campaign changes in any order, live and in
    Testing, with two tabs."""
    members = [str(100 + number) for number in range(8)]
    home = Home(response_service, live=bool(seed % 3), members=members)
    walk = Walk(home, members, random.Random(seed))
    for _ in range(12):
        walk.join()
    try:
        walk.open(0)
        walk.submit(0, {})
        for _ in range(ROUNDS):
            walk.round()
        walk.check_list()
        walk.reached["hidden before"] += len(compare_lists(walk))
    except BaseException:
        print(*walk.steps, sep="\n")
        raise
    print("reached", dict(walk.reached))
