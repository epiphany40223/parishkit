"""Random walks of reports about a Member against a small model (#3292).

The model is written from the review-pipeline spec ("Reports taken back after they
were entered" and "Family resubmission"), not from the code: what the form shows,
which change each submit makes or closes, and which change carries the note.
Every step is a real one (``household_reports``). A walk stops at the first
difference and prints its steps. ``PARISHKIT_REPORT_WALKS`` runs more of them.
"""

import os
import random
from dataclasses import dataclass
from datetime import date

import pytest

from .household_reports import (
    DATE,
    DAY,
    DECEASED,
    MOVED,
    OTHER_DAY,
    Household,
    died,
    here,
    moved,
)

pytestmark = pytest.mark.django_db(transaction=True)

SEEDS = range(int(os.environ.get("PARISHKIT_REPORT_WALKS", "3")))
STEPS = 30
FIELDS = (MOVED, DECEASED, DATE)
STORIES = {
    "here": here,
    "moved": moved,
    "died": died(),
    f"died {DAY}": died(DAY),
    f"died {OTHER_DAY}": died(OTHER_DAY),
}


@dataclass
class Row:
    """One change: a report's value, or None when it takes one back."""

    value: object
    edit: object = None  # the date a reviewer gave it
    typed: object = None  # what it said when it was marked
    # ParishSoft's date when it was made, and when last read while it was open.
    baseline: object = None
    current: object = None
    note: object = None
    state: str = "open"  # open, entered, confirmed, closed
    decision: str = "unreviewed"
    conflict: bool = False  # ParishSoft had a third date at the last refresh
    entered: bool = False  # ever marked, also if undone
    read: bool = False  # a refresh confirmed it since its latest mark

    @property
    def carried(self):
        """The reviewer's date, else the Family's report."""
        return self.edit or self.value

    @property
    def shown(self):
        """What the form shows of it: an Edit only while it is accepted."""
        accepted = self.decision == "approved" and not self.conflict
        return self.carried if accepted else self.value


class Model:
    """The Family's and Staff's view of one Member, as the spec says."""

    def __init__(self):
        """A Member as ParishSoft has them, with nothing reported."""
        self.rows = {field: [] for field in FIELDS}
        self.status, self.date, self.last = "Active", None, "here"

    def newest(self, field):
        """The field's newest change, or None."""
        return self.rows[field][-1] if self.rows[field] else None

    def shows(self, field):
        """Whether the form has the report: in force, and Staff did not ignore it."""
        row = self.newest(field)
        return bool(
            row
            and row.shown
            and row.state in ("open", "entered")
            and row.decision != "ignored"
        )

    def ignored(self, field):
        """Whether Staff ignored the newest change, which then stays."""
        row = self.newest(field)
        return bool(row and row.state == "open" and row.decision == "ignored")

    def date_shown(self):
        """The date the form has beside a death."""
        row = self.newest(DATE)
        in_force = row and row.state in ("open", "entered")
        return row.shown if in_force and row.decision != "ignored" else self.date

    def drawn(self):
        """What the form says of the Member; None when they are not on it."""
        if self.status != "Active":
            return None
        order = (DECEASED, MOVED) if self.last == "died" else (MOVED, DECEASED)
        for field in order:
            if self.shows(field):
                if field == MOVED:
                    return "moved"
                return f"died {self.date_shown() or ''}".strip()
        return "here"

    def unread(self, field):
        """The report Staff entered last that no refresh has read, or None."""
        rows = self.rows[field]
        for place in range(len(rows) - 1, -1, -1):
            row = rows[place]
            if row.entered:
                seen = row.read or any(
                    later.current == row.typed for later in rows[place + 1 :]
                )
                return row.typed if row.typed and not seen else None
        return None

    def entered_date(self):
        """The date Staff entered last, read or not."""
        return next(
            (row.typed for row in reversed(self.rows[DATE]) if row.entered), None
        )

    def add(self, field, value, note=None):
        """A new change To review, which replaces an open one."""
        row = self.newest(field)
        if row and row.state == "open":
            row.state = "closed"
        current = self.date if field == DATE else None
        self.rows[field].append(
            Row(value, baseline=current, current=current, note=note)
        )

    def drop(self, field, back=False):
        """The response does not give the report: an open one is withdrawn, and
        with ``back`` an open change that takes one back."""
        row = self.newest(field)
        withdrawn = row and row.state == "open" and (row.carried or back)
        if withdrawn and not self.ignored(field):
            row.state = "closed"

    def submit(self, story):
        """The Family's answer; nothing when the Member is not on the form."""
        if self.status != "Active":
            return
        kind, _, day = story.partition(" ")
        gone = self.shows(MOVED) or self.shows(DECEASED)
        dead, dated = self.shows(DECEASED), self.date_shown()
        settled = self.newest(DECEASED)
        settled = settled and settled.state in ("entered", "confirmed") and not dead
        if kind == "moved":
            if not self.shows(MOVED):
                self.add(MOVED, True)
        elif (
            kind == "here"
            and gone
            and not self.ignored(MOVED)
            and self.newest(MOVED)
            and (self.newest(MOVED).value or self.newest(MOVED).state == "closed")
            and self.unread(MOVED)
        ):
            self.add(MOVED, None, "Yes")
        else:
            # A Member who has died is not to be brought back.
            self.drop(MOVED, back=kind == "died")
        if kind == "died":
            if not dead:
                self.add(DECEASED, True)
        elif dead and self.unread(DECEASED):
            self.add(DECEASED, None, "Yes")
        else:
            self.drop(DECEASED)
        self.submit_date(kind, day, dead, dated, settled)
        self.last = kind

    def submit_date(self, kind, day, dead, dated, settled):
        """The death date of the answer: ``dead`` is whether the form had the
        death, ``dated`` the date beside it, ``settled`` an entered death the form
        did not show."""
        row = self.newest(DATE)
        if day:
            in_force = row and row.state in ("open", "entered")
            if in_force and day == dated:
                return
            if day == self.date:
                if row and row.state == "open":
                    row.state = "closed"
                return
            self.add(DATE, day)
            return
        # Staff gave a removed date another one. It stands, unless the form had
        # that date, beside the death.
        edited = row and row.state == "open" and not row.value and row.edit
        if edited and not (dead and self.shows(DATE)):
            return
        # With a date Staff ignored the form shows ParishSoft's, if it has one.
        ignored = self.ignored(DATE)
        entered = not ignored and self.unread(DATE)
        entered = entered or (self.date and self.entered_date())
        if dead and row and (row.carried or row.state == "closed") and entered:
            self.add(DATE, None, entered)
        elif dead and ignored and row.value and self.date and kind == "died":
            row.state = "closed"
        elif not settled:
            self.drop(DATE)

    def refresh(self, status, day):
        """A refresh that reads the Member's status and date of death."""
        self.status, self.date = status, day
        evidence = {
            MOVED: None if status == "Deceased" else status != "Active",
            DECEASED: status == "Deceased",
        }
        for field in (MOVED, DECEASED):
            row = self.newest(field)
            if row and row.state == "entered" and evidence[field] is bool(row.value):
                row.state, row.read = "confirmed", True
        row = self.newest(DATE)
        if row and row.state == "entered" and row.carried == day:
            row.state, row.read = "confirmed", True
        elif row and row.state == "open":
            known = {row.baseline, row.carried}
            if row.current != day:
                third = day not in known and (len(known) == 2 or bool(row.edit))
                row.conflict = third
            row.current = day


def staff_steps(model):
    """Each decision Staff can take now, as (field, action)."""
    for field in FIELDS:
        row = model.newest(field)
        if row is None or row.state == "closed" or row.conflict:
            continue
        if row.state in ("entered", "confirmed"):
            yield field, "undo"
        elif row.decision == "ignored":
            yield field, "back"
        else:
            yield field, "enter"
            yield field, "enter"
            yield field, "ignore" if row.decision == "unreviewed" else "back"
            if field == DATE and row.decision == "unreviewed":
                yield field, DAY
                yield field, OTHER_DAY


def take(home, model, field, action):
    """One decision, in both."""
    row = model.newest(field)
    if action == "enter":
        home.enter(field)
        row.state, row.decision = "entered", "approved"
        row.entered, row.read, row.typed = True, False, row.carried
    elif action == "undo":
        home.decide(field, "back_to_review", note="Not typed yet")
        row.state, row.decision = "open", "approved"
    elif action == "ignore":
        home.decide(field, "ignore")
        row.decision = "ignored"
    elif action in (DAY, OTHER_DAY):
        home.decide(field, "edit", value=action)
        row.decision = "approved"
        row.edit = action if action != row.value else None
    else:
        home.decide(field, "back_to_review")
        row.decision = "unreviewed"


STATES = {
    "pending": "open",
    "conflict": "open",
    "resolved_external": "entered",
    "cancelled": "closed",
    "superseded": "closed",
}


def compare(home, model):
    """Every change, its note and its place, and one open change for a field."""
    rows = home.rows()
    for field in FIELDS:
        stored = home.changes(field)
        expected = model.rows[field]
        assert len(stored) == len(expected), field
        for proposal, row in zip(stored, expected, strict=True):
            assert (proposal.submitted_value or None) == row.value
            stage = rows[str(proposal.pk)]["stage"]
            assert STATES[proposal.execution] == (
                "entered" if row.state == "confirmed" else row.state
            )
            # A later change of the field makes a confirmed one history.
            confirmed = row.state == "confirmed" and row is expected[-1]
            assert (stage == "confirmed") == confirmed, field
            note = rows[str(proposal.pk)]["entry_note"]
            if row.note and row.state == "open":
                assert note.startswith(
                    f"Withdrawn by the Family after it was entered: {row.note}."
                )
            elif not row.note:
                assert note in ("", "Withdrawn by the Family after it was entered.")
        assert sum(STATES[proposal.execution] == "open" for proposal in stored) <= 1


@pytest.mark.parametrize("seed", SEEDS)
def test_a_walk_matches_the_spec(response_service, seed):
    """Submits, decisions and refreshes in any order give what the spec says."""
    chance = random.Random(seed)
    home = Household(response_service).begin(live=bool(seed % 4))
    model, steps = Model(), []
    try:
        for _ in range(STEPS):
            move = chance.choices(("family", "staff", "refresh"), (5, 5, 2))[0]
            if move == "family":
                form = home.open()
                on_form = [row for row in form["members"] if row["id"] == "5"]
                shown = model.drawn()
                steps.append(("form", shown))
                assert bool(on_form) == (shown is not None)
                if on_form:
                    request = on_form[0]["request"] or {}
                    day = request.get("death_date") or ""
                    seen = (
                        "moved"
                        if request.get("moved_household")
                        else f"died {day}".strip()
                        if request
                        else "here"
                    )
                    assert seen == shown
                story = chance.choice(["left", "here", "here", *STORIES])
                steps.append(("family", story))
                if not on_form:
                    home.send(form)
                elif story == "left":
                    home.send(form)
                    model.submit(shown)
                else:
                    home.send(form, STORIES[story])
                    model.submit(story)
            elif move == "staff":
                choices = list(staff_steps(model))
                if not choices:
                    continue
                steps.append(("staff", *(chosen := chance.choice(choices))))
                take(home, model, *chosen)
            else:
                status = chance.choice(
                    ["Active", "Active", "Active", "Inactive", "Deceased"]
                )
                day = chance.choice([None, None, DAY, OTHER_DAY])
                steps.append(("refresh", status, day))
                home.refresh(status=status, died=day and date.fromisoformat(day))
                model.refresh(status, day)
            compare(home, model)
    except BaseException:
        print(*steps, sep="\n")
        raise
