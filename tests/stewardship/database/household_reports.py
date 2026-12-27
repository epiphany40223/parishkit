"""A Family and the steps taken on its reports about a Member (#3292).

A report is a Member moved out, a Member deceased, a death date or a New
Member. Every step is a real one: forms and submits on the restricted web
login, decisions through the review service and refreshes on the worker login.
"""

from dataclasses import dataclass, field
from uuid import uuid4

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.census_changes import census_rows
from parishkit.stewardship.reports.census_worklist import worklist_rows
from parishkit.stewardship.reports.response_dashboard import counted_now
from parishkit.stewardship.responses.census_review import decide_census_changes
from parishkit.stewardship.responses.models import ProposedChange

from ..policy_factory import address as rule
from .campaign_builders import change
from .census_decisions import decide, fresh, mark
from .response_builders import (
    activate_response_service,
    answers_for,
    ministry_source,
    respond,
    revisit,
    start,
)
from .role_grants import seed_user, web_login
from .source_builders import prepare, promote
from .task_logins import task_login

# The Member the reports are about. Member 3 stays, so the Family keeps its
# place in the campaign when this one is gone.
MEMBER = "5"
MOVED, DECEASED, DATE, NEW = (
    "moved_household",
    "deceased_status",
    "death_date",
    "new_member",
)
DAY, OTHER_DAY = "2026-08-01", "2026-08-03"
ADDED = 77  # The ParishSoft Member DUID Staff give a New Member.


@dataclass
class Household:
    """Family 1, its Member 5 and what ParishSoft holds for them."""

    harness: object
    staff: object = None
    # ParishSoft as Staff have it now; a refresh reads it (``refresh``).
    status: str = "Active"
    died: object = None
    listed: bool = False
    # Whether ParishSoft's records carry a date of death at all.
    dated: bool = True
    # Other values ParishSoft has for the Member, by its own field names.
    values: dict = field(default_factory=dict)
    # The same for the Family.
    family: dict = field(default_factory=dict)
    # The end date of the Member's Choir membership; None has them in none.
    choir: str | None = None

    def begin(self, *, live=True):
        """Read ParishSoft, open the campaign (or keep its Testing rehearsal)
        and make a Staff member."""
        start(self.harness)
        self.refresh()
        if live:
            self.harness = activate_response_service(self.harness)
        admin = seed_user(google_subject=str(uuid4()), email="admin@example.org")
        store = self.harness.service.store
        item = {"operation": "add", "section": "login_rules"}
        change(
            store,
            store.active(),
            admin.pk,
            [item | rule("staff@example.org", ("staff",))],
        )
        staff = seed_user(google_subject=str(uuid4()), email="staff@example.org")
        self.staff = staff.pk
        return self

    # --- ParishSoft ---

    def read(self):
        """Start a full refresh that has read ParishSoft; give it to ``finish``."""
        data = ministry_source()
        data.families[1].update(self.family)
        person = data.members[3]
        data.members[5] = person | {
            "memberDUID": 5,
            "firstName": "Second",
            "memberType": "Spouse",
            "memberStatus": self.status,
            **self.values,
        }
        if self.choir:
            [role] = data.ministry_type_memberships[4]["membership"]
            data.ministry_type_memberships[4]["membership"] = [
                role | {"memberId": 5, "endDate": self.choir}
            ]
        if self.dated:
            data.members[5]["dateOfDeath"] = self.died
        if self.listed:
            data.members[ADDED] = person | {
                "memberDUID": ADDED,
                "firstName": "Added",
                "memberType": "Child",
            }
        return prepare(data)

    def finish(self, started):
        """Promote what ``read`` started."""
        with task_login(ServiceRole.WORKER, exact=True):
            promote(*started, self.harness.campaign, self.harness.rings)

    def refresh(self, **now):
        """A full refresh, after ParishSoft changed to ``now``."""
        for name, value in now.items():
            setattr(self, name, value)
        self.finish(self.read())

    # --- The Family ---

    def open(self):
        """The Family signs in; its form, for ``send``."""
        with web_login():
            return revisit(self.harness)

    def send(self, form, change=None):
        """Submit ``form`` as drawn, then ``change``d; the new response."""
        with web_login():
            answers = answers_for(form)
            if change is not None:
                change(form, answers)
            return respond(self.harness, form, answers)

    def answer(self, change=None):
        """Sign in and submit in one step."""
        return self.send(self.open(), change)

    def drawn(self, form=None):
        """The Member's request the form shows, or None."""
        form = form or self.open()
        return next(row["request"] for row in form["members"] if row["id"] == MEMBER)

    # --- Staff ---

    def changes(self, name):
        """The field's changes, oldest first."""
        return list(
            ProposedChange.objects.filter(field=name).order_by(
                "submission__family_version"
            )
        )

    def last(self, name):
        """The field's newest change."""
        return self.changes(name)[-1]

    def enter(self, *names, member=None):
        """Staff accept each field's newest change and mark it Entered by hand."""
        for name in names:
            if member is None:
                mark(self.harness, self.staff, [self.last(name)])
                continue
            if self.last(name).decision == "unreviewed":
                self.decide(name, "accept")
            row = self.last(name)
            with task_login(ServiceRole.WEB, exact=True, reconnect=True):
                decide_census_changes(
                    self.harness.service.store,
                    self.staff,
                    "entered_by_hand",
                    {row.pk: row.version},
                    note="",
                    request_key=uuid4(),
                    member=str(member),
                )

    def decide(self, name, action, **options):
        """One decision of Staff's on the field's newest change."""
        decide(self.harness, self.staff, [fresh(self.last(name))], action, **options)

    def notes(self):
        """Each change's line under its stage, by field, oldest change first."""
        rows = self.rows()
        found = {}
        for proposal in ProposedChange.objects.order_by("submission__family_version"):
            note = rows[str(proposal.pk)]["entry_note"]
            found.setdefault(proposal.field, []).append(note)
        return found

    def rows(self):
        """Census changes' rows by change id, as the web login reads them."""
        campaign = self.harness.campaign.pk
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            found = census_rows(campaign, scope=counted_now(campaign))
        return {row["id"]: row for row in worklist_rows(found)}

    def row(self, proposal):
        """One change's row."""
        return self.rows()[str(proposal.pk)]


def request(**values):
    """The Member's answer is a request alone, or with no values the fields the
    form has for the Member ("still lives here")."""

    def give(form, answers):
        """Set the Member's answer, and its Ministry choices to match."""
        drawn = next(row for row in form["members"] if row["id"] == MEMBER)
        ministries = answers["ministries"]["members"]
        if values:
            answers["members"][MEMBER] = values | {"confirmed": True}
            ministries.pop(MEMBER, None)
        else:
            answers["members"][MEMBER] = {
                item["name"]: item["value"] for item in drawn["fields"]
            }
            ministries.setdefault(MEMBER, {"join": [], "leave": []})

    return give


moved = request(moved_household=True)
here = request()


def died(day=""):
    """The Member has passed away, on ``day`` when the Family gave one."""
    return request(deceased_status=True, death_date=day)


def add_person(form, answers):
    """The Family adds a New Member."""
    values = {item["name"]: item["value"] for item in form["new_member_fields"]}
    key = str(uuid4())
    answers["proposed_members"][key] = values | {
        "first_name": "Added",
        "last_name": "Example",
        "birth_date": "2015-02-03",
        "gender": "Unspecified",
    }
    answers["ministries"]["proposed_members"][key] = {"join": []}


def remove_person(form, answers):
    """The Family removes every New Member its form shows."""
    answers["proposed_members"].clear()
    answers["ministries"]["proposed_members"].clear()
