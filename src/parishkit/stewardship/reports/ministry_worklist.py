"""Ministry requests as the Ministry stream's review worklist (#1684).

The page's table is the shared review worklist
(``components/review-worklist.html``, ``web/review_worklist.build``); this
module gives it the Ministry stream's own parts:

- ``WorklistQuery``: the page's view (Stage, search, Ministry, Request, the
  Staff-only Members choice, sort, page and size), private POST state as the
  follow-up queue's always was, read from the follow-up selection as a
  ``FollowupQuery`` (``selection``).
- ``read_rows``: every request the view's filters select, read whole through
  the follow-up selection (its scope and cross-check), each with its stage
  (``workflows.review.placement``) and the reader's word for it. A Ministry
  leader never sees the update phase (#1160), so for a leader an accepted
  request is at the stage Accepted whether or not Staff entered it. For
  Staff and Administrators the To enter by hand and Entered by hand Stages
  also hold the roster rows the review stages leave out (``roster_only``):
  Roster changes to enter was folded into this page (R39 finding 2).
- ``worklist_context``: one page of those rows decorated for the component,
  with the Stage choices' counts, the identity cells, the decision line
  ("Ignored: Stayed in the Ministry", "Family asked again", "Added in its
  place: …") and the Last decision column.

What a reader may do is decided by ``pipeline`` and enforced by
``workflows.review`` and the SQL guards; this module only draws it.
"""

from collections import Counter
from dataclasses import dataclass, replace
from urllib.parse import urlencode

from django.db import connection
from django.urls import reverse
from django.utils.datastructures import MultiValueDict
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe

from parishkit.stewardship.accounts.actor_names import actor_html, actor_names, actor_of
from parishkit.stewardship.accounts.policy import Capability, allows
from parishkit.stewardship.accounts.templatetags.stewardship import applied_filters
from parishkit.stewardship.pipeline import (
    TERMS,
    Action,
    Decision,
    Placement,
    Stage,
    Stream,
)
from parishkit.stewardship.responses.refresh_checks import check_states
from parishkit.stewardship.source.source_status import source_status_label
from parishkit.stewardship.web import dates, review_live
from parishkit.stewardship.web.content import bounded_text
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.review_worklist import (
    ALREADY_HELD,
    KEPT_REASON,
    NOT_SEEN,
    NOW_MATCHES,
    WORDS,
    Column,
    build,
    clamp_name,
)
from parishkit.stewardship.web.tables import (
    PAGE_SIZES,
    Sorting,
    fold,
    name_order,
    report_table,
)
from parishkit.stewardship.workflows.models import MinistryRequest
from parishkit.stewardship.workflows.review import (
    ACCEPTED,
    SILENT,
    leads,
    ministry_placement_of,
    reader_roles,
    reader_stage,
)
from parishkit.stewardship.workflows.roster import eligible, mark, roster_marks

from .information import parse_page
from .ministries import NOT_IN_CAMPAIGN, outcome_label
from .ministry_contacts import current_ministry, row_contacts, scoped
from .ministry_followup import (
    EXPORT_PDF_LIMIT,
    KEPT_UNDO,
    NOT_IN_SOURCE,
    PAGE_SIZE,
    SORTING,
    FollowupQuery,
    followup_page,
    valid_ministry,
)

# The Stage filter's choices, in order, for Staff and Administrators and for
# a Ministry leader, whose Accepted joins To enter by hand and Entered by
# hand (the update phase is Staff's). Every stage ends with Every stage.
STAFF_STAGES = (
    Stage.TO_REVIEW,
    Stage.TO_ENTER_BY_HAND,
    Stage.ENTERED_BY_HAND,
    Stage.IGNORED,
    Stage.CONFIRMED,
)
LEADER_STAGES = (Stage.TO_REVIEW.value, ACCEPTED, Stage.IGNORED.value, "confirmed")
EVERY = "all"
# History (#2180): the superseded and cancelled requests, read-only, for
# every reader in their own scope, after the stages and before Every stage,
# which leaves it out, as on the other review tables.
HISTORY = Stage.HISTORY.value
# Not seen in ParishSoft (#1689) is a flag on Entered by hand, chosen like a
# stage; only Staff and Administrators see it, as they alone see the update.
STAGE_VALUES = frozenset(
    {*(stage.value for stage in STAFF_STAGES), ACCEPTED, NOT_SEEN, HISTORY, EVERY}
)
# The Members filter (Staff only, #1217): the requests for Members ParishSoft
# still lists in their Family (the default), or only those it no longer does.
MEMBERS = {"current": "In ParishSoft", "gone": "No longer in ParishSoft"}
PREFIX = "requests"
# The Member's name opens the Family hub for the viewers who may open it
# (plain for a Ministry leader), and the Ministry opens the request's own
# page for every viewer (an Administrator decision, R38 finding 13). The
# Member's email and phones follow the DUID in the same cell, for every
# role, so the table gets no wider (Administrator decision, #2398).
COLUMNS = (
    Column(
        "member_cell",
        "Member",
        sort="member",
        family=True,
        detail="duid_cell",
        detail_heading="Member DUID",
        contact=True,
    ),
    Column("ministry_cell", "Ministry", sort="ministry", link="item_url"),
    Column("contact_cell", "Last contact", dated=True),
)
FORMER = "Former portal user"
REPLACED = "Replaced by a later response"
# A request in History only while Staff's Ignore of its New Member stands (#3307).
SET_ASIDE = "Set aside: this New Member is Ignored"
# Under an ignored request: the one the parish added in its place.
IN_ITS_PLACE = "Added in its place: {}"
# When a Confirmed join ends in ParishSoft, and that it is too early (#4459).
ENDS = "Ends on {} in ParishSoft."
ENDS_EARLY = (
    "Ends on {} in ParishSoft, before the commitment period does. Enter a later end "
    "date there."
)
# A decided request a Family undid on a reviewed form, kept in force (#1705).
UNTICKED = "Family unticked"
CONTINUED = "Family chose to continue"
# ... and one of a New Member the Family took off the form altogether (#3310).
TAKEN_OFF = "Family removed this New Member"
# Add's dialog: what a Family's reviewed form (#1705) shows of an added
# request, which the Family cannot withdraw.
ADD_BODY = (
    "Add a request the Family did not ask for. It starts Accepted, shown as "
    "Added by the parish. The Family will see it chosen the next time it "
    "signs in: a join as selected, a leave as Stop. If the Family undoes "
    "it, this row will say so."
)
# A current request: the newest revision, neither withdrawn nor replaced
# (the follow-up selection's own "current" history, schema 0131).
NOT_CURRENT = frozenset({"cancelled", "superseded"})


def _text(value):
    """Case-insensitive text sort key; a missing value sorts as empty."""
    return (value or "").casefold()


# The worklist reads every row whole and orders it here, with the follow-up
# selection's sort tokens, so its headings and its download keep their
# vocabulary. Rows equal in the chosen column keep the default order (UX
# conventions, "Default row order", #2124): the Member's name, the Member
# DUID (so a Member's rows stay together), the Ministry's name and the
# request's own id. The Member column
# heading's token is ``name``, the default.
WORKLIST_SORTING = Sorting(
    SORTING.tokens,
    "name",
    {
        "submitted": lambda row: row["submitted_at"],
        "member": lambda row: fold(row["member_label"]) or None,
        "ministry": lambda row: _text(row["ministry_name"]),
    },
    then=lambda row: name_order(
        row["member_label"],
        row["member_duid"],
        _text(row["ministry_name"]),
        str(row["id"]),
    ),
)


@dataclass(frozen=True, repr=False)
class WorklistQuery:
    """The worklist's view: private POST state, never a URL or audit value.

    ``stage`` is a Stage choice's value; ``members`` the Staff-only Members
    choice. The search, Ministry, Request and sort are the follow-up
    selection's own filters (``selection``).
    """

    stage: str = Stage.TO_REVIEW.value
    search: str = ""
    ministry: str = ""
    # The Request filter (join, leave or any). Not named "action": a form
    # field of that name hides the form's own action in the browser.
    kind: str = "any"
    members: str = "current"
    sort: str = WORKLIST_SORTING.default
    page: int = 1
    size: str = str(PAGE_SIZE)

    @classmethod
    def parse(cls, parameters):
        """Accept only single bounded values from closed vocabularies."""
        if not hasattr(parameters, "getlist"):
            parameters = MultiValueDict(
                {key: [value] for key, value in dict(parameters).items()}
            )
        values = filters(parameters, allowed=set(cls.__dataclass_fields__))
        query = cls(**(values | {"page": parse_page(values.get("page", "1"))}))
        if (
            query.stage not in STAGE_VALUES
            or query.kind not in {"any", "join", "leave"}
            or query.members not in MEMBERS
            or query.sort not in WORKLIST_SORTING.tokens
            or query.size not in {str(size) for size in PAGE_SIZES}
            or (query.ministry and not valid_ministry(query.ministry))
        ):
            raise ValueError("Invalid Ministry request filters.")
        bounded_text(query.search)
        return query

    def form_values(self):
        """The view's filters and sort; page and size only window it."""
        return {
            key: getattr(self, key)
            for key in self.__dataclass_fields__
            if key not in {"page", "size"}
        }

    def view_values(self):
        """Everything a remembered view keeps: the filters, sort, page and size."""
        return self.form_values() | {"page": str(self.page), "size": self.size}

    @property
    def page_size(self):
        """The validated rows-per-page choice as an integer."""
        return int(self.size)

    def selection(self):
        """The follow-up selection's query for every stage of this view.

        The stage is chosen afterwards, from each row's roster tick; the
        Members choice is the selection's own Status choice for Members no
        longer in ParishSoft (#1217).
        """
        return FollowupQuery(
            search=self.search,
            ministry=self.ministry,
            action=self.kind,
            state=NOT_IN_SOURCE if self.members == "gone" else "any",
            sort=self.sort,
            size=self.size,
        )

    def open_query(self):
        """The same view's open requests (To review), for Save and next."""
        return replace(self.selection(), state="unresolved")


# Who reads a request's notes, said under each (#4060). Its Ministry's leaders
# read all but one kind: Staff's undo of an entry or a confirmation that keeps
# the decision (``KEPT_UNDO``). A leader is never offered that undo, nor told of
# the mark (#1160).
NOTE_READERS = "The Ministry's leaders can read this note."
UNDO_NOTE_READERS = (
    "The Ministry's leaders can read this note, unless it only undoes Entered by "
    "hand or Confirmed."
)
LEADER_NOTE_READERS = (
    "Staff, Administrators and the Ministry's other leaders can read this note."
)


def is_leader(principal):
    """Whether the reader is a Ministry leader only (not Staff)."""
    return not allows(principal, Capability.MINISTRY_FOLLOWUP)


def for_reader(query, principal):
    """The view as the reader's Stage filter offers it.

    A Ministry leader has no update phase: their Accepted holds To enter by
    hand and Entered by hand, so a link to either (Home's card is Staff's,
    but a link can be passed on) opens their Accepted rather than an empty
    list under a Stage their filter does not have.
    """
    update_phase = {Stage.TO_ENTER_BY_HAND.value, Stage.ENTERED_BY_HAND.value}
    if query.stage in update_phase and is_leader(principal):
        return replace(query, stage=ACCEPTED)
    return query


def read_rows(campaign_id, query, principal, *, empty=False, scope=None):
    """Every request the view's filters select, each with its stage.

    One whole read of the follow-up selection (its scope and cross-check)
    and one of the shown requests' roster ticks; a Ministry leader's Members
    choice is always current (the selection refuses the other). Returns the
    selection's result, whose ``rows`` each carry ``placement`` and ``stage``,
    in the view's sort (``WORKLIST_SORTING``), so the table, its pages and its
    download list them alike. The rows include History's, the superseded
    and cancelled requests (#2180), in the reader's own scope, which the
    selection derives in SQL for every reader. ``scope`` is the answers
    read: live ones when None, else the answers that count now (#3151).
    """
    # Only Staff and Administrators may list the requests for Members no
    # longer in ParishSoft (#1217); a leader asking is a malformed form.
    leader = is_leader(principal)
    if leader and query.members != "current":
        raise ValueError("Invalid Ministry request filters.")
    if leader:
        # Every revision, so History's rows come too; a leader has no roster
        # rows (``roster_only``).
        result = followup_page(
            campaign_id,
            replace(query.selection(), history="all"),
            principal,
            whole=True,
            empty=empty,
            **scoped(scope),
        )
        return _ordered(place(result, principal), query.sort)
    # Staff and Administrators read every revision of every Member's
    # requests, as Roster changes to enter did, and keep the view's own
    # rows plus the roster rows it would otherwise leave out (``listed``),
    # in the selection's order.
    result = followup_page(
        campaign_id,
        replace(query.selection(), state="any", history="all"),
        principal,
        whole=True,
        empty=empty,
        every_member=True,
        **scoped(scope),
    )
    result["rows"] = [
        row
        for row in result["rows"]
        if listed(row, query.members) or past(row, query.members)
    ]
    return _ordered(place(result, principal), query.sort)


def _ordered(result, sort):
    """Put a read's rows in the view's sort, in place; returns ``result``."""
    result["rows"] = WORKLIST_SORTING.sort_rows(result["rows"], sort)
    return result


def roster_only(row):
    """Whether a row is listed only for its roster work: an accepted join or
    leave for a Member no longer in ParishSoft. It offers only Entered by hand
    (admin-portal spec, "Roster entry on Ministry requests")."""
    return eligible(row) and bool(row["source_mark"])


def roster_counts(rows):
    """Staff's roster-only rows of ``rows``, counted by Ministry and request.

    Returns ``{(Ministry DUID, "join" or "leave"): count}``, each row under
    its Ministry in force. By Ministry's summary counts only current
    requests of Members ParishSoft still lists, but the Every stage list a
    Join or Leave count opens for Staff also holds these roster rows
    (``listed``), so the count adds them and equals what it opens (#2331).
    """
    return Counter(
        (int(current_ministry(row)), row["action"]) for row in rows if roster_only(row)
    )


def plain_view(query):
    """Whether ``query`` filters nothing By Ministry's counts would see:
    no search, Ministry or Request, and the default Members choice."""
    return (
        not query.search
        and not query.ministry
        and query.kind == "any"
        and query.members == "current"
    )


def listed(row, members):
    """Whether a row of the every-revision read belongs in a Staff view.

    ``members`` is the Members choice. The view's own rows are the current
    requests (each one that stands, #3325) for Members
    ParishSoft still lists ("current") or no longer lists ("gone"); the
    roster rows, accepted joins and leaves with no resolution source, are
    listed under the default choice whatever their Member's standing,
    since the roster work may still be real, and under "gone"
    for such a Member.
    """
    gone = bool(row["source_mark"])
    current = row.get("latest") is not False and row["state"] not in NOT_CURRENT
    if members == "gone":
        return gone and (current or eligible(row))
    return (current and not gone) or eligible(row)


def outranked(row):
    """Whether a row is History's (#2180): superseded or cancelled, set aside
    with its ignored New Member (#3307), or an Ignored request the parish added
    that the Family then chose itself (#2173), the only one a later request
    outranks."""
    return row["state"] in NOT_CURRENT or row.get("latest") is False


def past(row, members):
    """Whether a row of the every-revision read is History's in a Staff view.

    An ``outranked`` request, for a Member ParishSoft still lists
    ("current") or no longer lists ("gone"), as the Members choice keeps
    the view's own rows.
    """
    return outranked(row) and bool(row["source_mark"]) == (members == "gone")


# Whether the current ParishSoft data lists each request's Member in the
# Ministry carried forward (the Edit's, else the Family's), by the same SQL
# roster read the refresh check guard uses (NULL when the Member or Ministry
# gives no evidence), for the rows ParishSoft may already hold (#1890): as
# of the Ministry roster date, the later of the refresh date and the
# campaign's commitment period start (#2293, frozen migration 0189). Members
# only: a New Member's row does not say it (#3714).
HELD = """
SELECT r.id, stewardship_response_ministry_held_v1(sc.snapshot_id, s.family_id,
    r.entity_key, coalesce(r.reviewed_ministry_duid, r.ministry_duid),
    stewardship_ministry_roster_date_v1(s.campaign_id, sc.snapshot_id))
FROM stewardship_ministry_request r
JOIN stewardship_submission s ON s.id=r.submission_id
JOIN stewardship_source_current sc ON sc.singleton AND sc.snapshot_id IS NOT NULL
WHERE r.id = ANY(%s::uuid[]) AND r.entity_kind='member'
"""
# The stages before a request's step: a roster that already shows it leaves
# the request there (strict phase order, #1890), and its row says so.
BEFORE_STEP = frozenset({Stage.TO_REVIEW, Stage.TO_ENTER_BY_HAND})


def held(rows):
    """The ids of ``rows`` (placed) whose roster already shows their request.

    Refresh rule 1 (#1890): a refresh no longer resolves a request before
    its decision and tick, so a To review or To enter by hand request whose
    Member the current roster already lists (a join) or no longer lists (a
    leave), as of the Ministry roster date (#2293), keeps its
    stage and says ParishSoft already holds it. One query,
    none when no row is at such a stage.
    """
    wanted = {
        str(row["id"]): row["action"] == "join"
        for row in rows
        if row["placement"].stage in BEFORE_STEP
    }
    if not wanted:
        return set()
    with connection.cursor() as cursor:
        cursor.execute(HELD, [list(wanted)])
        return {
            str(key)
            for key, current in cursor.fetchall()
            if current is not None and current == wanted[str(key)]
        }


def place(result, principal, *, marks=None, checks=None):
    """Give each row of a follow-up selection result its stage, in place.

    One read of the rows' roster ticks and one of their refresh checks
    (#1689), unless ``marks`` gives the ticks (a detached page, which then
    gives its ``checks`` too, or has none). Each row gains
    ``placement`` (the pipeline's), ``stage`` (the reader's Stage choice),
    the Not seen in ParishSoft flag (Staff only), whether ParishSoft now
    matches an ignored request and whether it already holds a request
    before its step (``not_seen``, ``now_matches``, ``already_held``; the
    last only when this reads the ticks, with one more query, ``held``),
    and the words a file shows for them (``stage_label``,
    ``decision_label``). Returns ``result``.
    """
    reading = marks is None
    if reading:
        marks = roster_marks(row["id"] for row in result["rows"])
        checks = check_states(
            requests=[row["id"] for row in result["rows"]],
            marks=marks,
            versions={str(row["id"]): row["version"] for row in result["rows"]},
        )
    checks = checks or {}
    leader = is_leader(principal)
    for row in result["rows"]:
        # The tick's who and when, for the decision line and the file.
        mark(row, marks)
        placement = ministry_placement_of(row, marks, checks)
        if outranked(row):
            # A later request outranks it, whatever its own state (#2180).
            placement = Placement(Stage.HISTORY)
        check = checks.get(str(row["id"]))
        row["placement"] = placement
        # The Stage choice it is counted and filtered under, for its reader.
        row["stage"] = reader_stage(placement, leader)
        row["not_seen"] = bool(
            not leader
            and check
            and check.not_seen(placement.stage is Stage.ENTERED_BY_HAND)
        )
        row["now_matches"] = bool(
            placement.stage is Stage.IGNORED
            and check
            and check.outcome == "ignored_now_matches"
        )
        row["stage_label"] = (
            placement.decision.label
            if row["stage"] == ACCEPTED
            else placement.stage.label
        )
        if placement.stage is Stage.IGNORED:
            outcome = outcome_label(row["outcome"], row["action"], "")
            row["decision_label"] = f"Ignored: {outcome}" if outcome else "Ignored"
        elif row.get("set_aside"):
            row["decision_label"] = SET_ASIDE
        else:
            row["decision_label"] = (
                placement.decision.label if placement.decision else ""
            )
    found = held(result["rows"]) if reading else set()
    for row in result["rows"]:
        # A leader sees To enter by hand as Accepted, with no update phase.
        row["already_held"] = str(row["id"]) in found and not (
            leader and row["placement"].stage is Stage.TO_ENTER_BY_HAND
        )
    return result


def not_seen_count(entered):
    """How many Entered by hand requests carry Not seen in ParishSoft (#2101).

    ``entered`` are ``[id, version]`` lists of the roster requests whose
    current tick is Entered (a person resolved them as a roster change,
    ``eligible``). Each request's tick and refresh checks at its version
    place it as ``place`` does for Staff, so the count is the Stage
    choice's. Four queries (the ticks, their markers, the Not seen start and
    the checks), none without a request.
    """
    versions = {key: version for key, version in entered}
    if not versions:
        return 0
    marks = roster_marks(versions)
    states = check_states(requests=list(versions), marks=marks, versions=versions)
    return sum(state.not_seen(True) for state in states.values())


def stage_counts(rows):
    """How many of ``rows`` are at each Stage choice's value.

    Not seen in ParishSoft is counted beside the stage its rows are at.
    """
    counts = {}
    for row in rows:
        counts[row["stage"]] = counts.get(row["stage"], 0) + 1
        if row.get("not_seen"):
            counts[NOT_SEEN] = counts.get(NOT_SEEN, 0) + 1
    return counts


def stage_choices(counts, leader):
    """The Stage filter's (value, label) choices with their counts."""
    labels = (
        [(stage, Stage(stage).label) for stage in (Stage.TO_REVIEW.value,)]
        + [(ACCEPTED, Decision.ACCEPTED.label)]
        + [(stage.value, stage.label) for stage in (Stage.IGNORED, Stage.CONFIRMED)]
        if leader
        else [(stage.value, stage.label) for stage in STAFF_STAGES]
    )
    if NOT_SEEN in counts and not leader:
        labels.append((NOT_SEEN, TERMS["not_seen"]))
    labels.append((HISTORY, Stage.HISTORY.label))
    choices = [
        (value, f"{label} ({counts.get(value, 0):,})") for value, label in labels
    ]
    every = sum(
        count for value, count in counts.items() if value not in (NOT_SEEN, HISTORY)
    )
    choices.append((EVERY, f"Every stage ({every:,})"))
    return choices


def _keeps(row, stage):
    """Whether a row is at the chosen Stage (Every stage keeps every row but
    History's, #2180)."""
    if stage == EVERY:
        return row["stage"] != HISTORY
    if stage == NOT_SEEN:
        return bool(row.get("not_seen"))
    if stage == ACCEPTED:
        return row["stage"] in (
            ACCEPTED,
            Stage.TO_ENTER_BY_HAND.value,
            Stage.ENTERED_BY_HAND.value,
        )
    return row["stage"] == stage


def chosen(rows, stage):
    """The rows at the chosen Stage, in the selection's order."""
    return [row for row in rows if _keeps(row, stage)]


def _labels(identities):
    """Map retained actor UUIDs (as text) to their ``Actor``, named (#2259).

    One read for them all (``actor_names``); a removed user is absent, so
    the caller words it ``FORMER``.
    """
    return actor_names(identities)


def last_decisions(rows, leader):
    """Each row's latest revision (who, when, its note), across its chain.

    One statement for the rows shown, through the same same-intent chain the
    request page's history reads, so a Family's resubmission keeps the
    reviewer's last word. A Ministry ``leader``'s leaves out Staff's undo of
    an entry, as that history does (``KEPT_UNDO``): it is the decision that
    the undo kept.
    """
    ids = [row["id"] for row in rows]
    if not ids:
        return {}
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT DISTINCT ON (t.id) t.id::text,v.actor_id,v.created_at,"
            "v.decision_note FROM unnest(%s::uuid[]) t(id) "
            "CROSS JOIN LATERAL stewardship_ministry_workflow_chain_v1(t.id) c "
            "JOIN stewardship_ministry_revision v ON v.request_id=c.request_id "
            f"WHERE NOT (%s AND {KEPT_UNDO}) "
            "ORDER BY t.id,c.depth,v.expected_version DESC",
            [ids, leader],
        )
        found = cursor.fetchall()
    labels = _labels(identity for _key, identity, _at, _note in found)
    return {
        key: (actor_of(labels, identity, FORMER), at, note)
        for key, identity, at, note in found
    }


# Whether a later response undid the request its reviewed form showed chosen:
# for a New Member, only if that form showed the person too.
UNDONE = (
    "later.reviewed_view AND EXISTS ("
    "SELECT 1 FROM jsonb_array_elements(later.shown_items) e "
    "WHERE e->>'stream'='ministry' AND e->>'item'=r.id::text "
    "AND e->>'shown' IN ('family','reviewer') "
    "AND NOT coalesce(later.answers#>ARRAY['ministries',g.name,r.entity_key,"
    "r.action] @> to_jsonb(CASE WHEN e->>'decision' IS NOT NULL THEN "
    "(SELECT v.reviewed_ministry_duid FROM stewardship_ministry_revision v "
    "WHERE v.id::text=e->>'decision' AND v.request_id=r.id) "
    "ELSE r.ministry_duid END),false)) AND (r.entity_kind='member' OR EXISTS ("
    "SELECT 1 FROM jsonb_array_elements(later.shown_items) p "
    "WHERE p->>'stream'='census' AND p->>'entity'='proposed_member' "
    "AND p->>'key'=r.entity_key AND p->>'shown'<>'baseline'))"
)


def asked_again(rows):
    """When the Family last asked again for, or undid, each decided request shown.

    Returns ``{request id: (asked, undone, taken off)}``: the first two each the
    time of the latest such response after the decision in force, or None, and
    whether the one that undid it took a New Member off altogether (#3310).
    Before the reviewed Family form, a response that repeats a decided request's
    action for the same Member and Ministry creates no request (#1684): it
    "asked again". A reviewed form (#1705) shows a decided request chosen
    instead, so a response drawn as one never asks again; one whose form
    showed the request chosen (on the Ministry it carries forward) and that
    no longer chooses it "undid" it, which keeps the request in force only
    when the parish added it or Staff entered it in ParishSoft (Family
    unticked, Family chose to continue). A request the parish added that
    Staff sent back to review (#2173) is read too, since an untick keeps it
    as well: after its latest revision, as it has no decision in force.
    A form that did not show a New Member (Staff ignored or entered them) undid
    nothing of theirs (#3307).
    A later response counts in the request's own answers scope (live, or
    its Testing rehearsal's, #3151). One statement, for the rows shown.
    """
    ids = [
        row["id"]
        for row in rows
        if row["state"] in ("resolved", "closed_no_response")
        or (
            row.get("parish_added")
            and row["state"] in ("new", "assigned", "in_progress")
        )
    ]
    if not ids:
        return {}
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT r.id::text,"
            "max(later.submitted_at) FILTER (WHERE NOT later.reviewed_view "
            "AND later.answers#>ARRAY['ministries',g.name,r.entity_key,r.action] "
            "@> to_jsonb(r.ministry_duid)),"
            f"max(later.submitted_at) FILTER (WHERE {UNDONE}),"
            "coalesce((array_agg(r.entity_kind='proposed_member' AND NOT coalesce("
            "jsonb_exists(later.answers->'proposed_members',r.entity_key),false) "
            f"ORDER BY later.family_version DESC) FILTER (WHERE {UNDONE}))[1],false) "
            "FROM stewardship_ministry_request r "
            "CROSS JOIN LATERAL (SELECT CASE WHEN r.entity_kind='member' "
            "THEN 'members' ELSE 'proposed_members' END AS name) g "
            "JOIN stewardship_submission s ON s.id=r.submission_id "
            "JOIN stewardship_submission later ON later.family_id=s.family_id "
            "AND later.campaign_id=s.campaign_id AND later.mode=s.mode "
            "AND later.rehearsal_epoch_id IS NOT DISTINCT FROM s.rehearsal_epoch_id "
            "AND later.family_version>s.family_version "
            "WHERE r.id=ANY(%s::uuid[]) AND later.submitted_at>CASE WHEN "
            "r.state IN ('resolved','closed_no_response') THEN r.resolved_at "
            "ELSE (SELECT max(v.created_at) FROM stewardship_ministry_revision v "
            "WHERE v.request_id=r.id) END "
            "GROUP BY r.id",
            [ids],
        )
        return {
            key: (asked, undone, taken_off)
            for key, asked, undone, taken_off in cursor.fetchall()
            if asked or undone
        }


def _time(value):
    """A browser-local compact time element for an instant, on one line."""
    return format_html(
        '<time class="nowrap" datetime="{}" data-local-instant data-compact>{}</time>',
        value.isoformat(),
        value.isoformat(),
    )


def _request_words(row):
    """A request's kind as the Family's answer column says it."""
    if row["action"] == "join":
        return "Join"
    if row.get("cannot_serve"):
        return format_html(
            'Leave <span title="{}">({})</span>',
            "Cannot participate in any Ministries (physical limitations)",
            "cannot participate",
        )
    return "Leave"


def reviewer_value(row):
    """The Ministry a request carries forward in place of the Family's
    answer: an Edit's, or one the parish added (#1684); else blank. The
    page and Export these requests share it."""
    kind = "Join" if row["action"] == "join" else "Leave"
    if row.get("reviewed_ministry_name"):
        return f"{kind} {row['reviewed_ministry_name']}"
    return f"{kind} {row['ministry_name']}" if row.get("parish_added") else ""


def ministry_to_enter(row):
    """The Ministry to type into ParishSoft: an Edit's, else the Family's.

    Blank, and so no line on a card, where nothing is to be typed: a name here reads
    as an order. The Stage cell says why, such as that ParishSoft already holds the
    request. One entered that a refresh didn't find there is to be typed again.
    """
    waiting = row["placement"].stage is Stage.TO_ENTER_BY_HAND
    if not (waiting or row.get("not_seen")) or row.get("already_held"):
        return ""
    return row.get("reviewed_ministry_name") or row["ministry_name"]


def typing_unavailable(shown):
    """The id of the line that says why the List for typing can't be made of the
    view's rows ``shown`` (#4306), or "" where it can (ministry-worklist-export.html).

    An empty view has the export row's own reason, for every button.
    """
    count = sum(1 for row in shown if ministry_to_enter(row))
    if count > EXPORT_PDF_LIMIT:
        return "followup-export-pdf-limit"
    return "followup-export-typing-none" if shown and not count else ""


def _item_url(row, token):
    """The request's own page, keeping the view's queue token, if any."""
    url = reverse("admin:ministry_followup_item", args=[row["id"]])
    return f"{url}?queue={token}" if token else url


def _family_ids(rows):
    """Each shown request's Family record id, by request id: one read.

    The selection gives no Family, and the Member's name opens the Family
    hub (R38 finding 13), so the shown rows' Families are read here.
    """
    return {
        str(key): family
        for key, family in MinistryRequest.objects.filter(
            pk__in=[row["id"] for row in rows]
        ).values_list("pk", "submission__family_id")
    }


def _member_cell(row):
    """The Member cell: the name with the ParishSoft badge, the name
    wrapping to two lines and then clamped, whole in its tip (#2124).

    A Member the data no longer has in this Family has no name, so the badge
    stands alone (#1216). The worklist links it to the Family hub for the
    viewers who may open it; the request's page is the Ministry cell's link.
    """
    badge = (
        format_html(
            '<span class="status-badge" data-source-status="{}">{}</span>',
            row["member_status"],
            source_status_label(row["member_status"]),
        )
        if row["source_mark"]
        else ""
    )
    link = clamp_name(row["member_name"] or badge)
    if not row["source_mark"]:
        return link
    return format_html(
        '<span class="cell-with-badge">{}{}</span>',
        link,
        format_html(" {}", badge) if row["member_name"] else "",
    )


def row_name(row):
    """How a page about one request names it: "Member — Ministry"."""
    return f"{row['member_label']} — {row['ministry_name']}"


def row_names(rows):
    """How the worklist names each of ``rows``, by request id: ``row_name``'s.

    Two requests can have one name (#3325), and each control, dialog and notice
    must name its own row. Those add what they ask: "Pat — Food pantry (join)"
    beside "Pat — Food pantry (edited into Ushers)". Ones still alike add their
    place by date: "(join, 1 of 2 by date)". Two Members of one name are told
    apart first, by their DUIDs (#4347): a leader isn't given the Family's. A
    notice, whose ``rows`` are one person's, has none.
    History's rows, never listed beside the others, are told apart among
    themselves.
    """
    names = {str(row["id"]): row_name(row) for row in rows}
    notes = {key: [] for key in names}
    by_date = sorted(rows, key=lambda row: (row["submitted_at"], str(row["id"])))

    def alike():
        """The groups of rows that share a name and notes, each oldest first."""
        groups = {}
        for row in by_date:
            key = str(row["id"])
            groups.setdefault((outranked(row), names[key], *notes[key]), []).append(row)
        return [group for group in groups.values() if len(group) > 1]

    for group in alike():
        if len({(row.get("member_duid"), row.get("proposed_id")) for row in group}) > 1:
            for row in group:
                notes[str(row["id"])].append(
                    f"Member DUID {row['member_duid']}"
                    if row.get("member_duid") is not None
                    else "New Member"
                )
    for group in alike():
        for row in group:
            into = row.get("reviewed_ministry_name")
            notes[str(row["id"])].append(
                f"edited into {into}" if into else row["action"]
            )
    for group in alike():
        for place, row in enumerate(group, 1):
            notes[str(row["id"])].append(f"{place} of {len(group)} by date")
    return {
        key: f"{name} ({', '.join(notes[key])})" if notes[key] else name
        for key, name in names.items()
    }


def _ministry_cell(row):
    """The Ministry cell, with the Removed badge for one no longer asked about."""
    removed = (
        format_html(
            ' <span class="status-badge"><span aria-hidden="true" title="{}">{}'
            '</span><span class="visually-hidden">{}</span></span>',
            NOT_IN_CAMPAIGN,
            "Removed",
            NOT_IN_CAMPAIGN,
        )
        if row["in_campaign"] is False
        else ""
    )
    return format_html(
        '<span class="cell-with-badge"><span class="cell-clamp" data-clip-tip>'
        "{}</span>{}</span>",
        row["ministry_name"],
        removed,
    )


def _undid(row, taken_off):
    """What a Family's reviewed form did to a decided request it no longer chose."""
    if taken_off:
        return TAKEN_OFF
    return UNTICKED if row["action"] == "join" else CONTINUED


def undone_line(row, asked, day):
    """For a file: that the Family undid a decided request, and when, or ""."""
    _again, undone, taken_off = asked or (None, None, False)
    return f"{_undid(row, taken_off)} {day(undone)}." if undone else ""


def mark_ends(campaign_id, rows):
    """Give each Confirmed join of ``rows`` when it ends in ParishSoft, as ``ends``.

    For Staff's page and file (#4459): one typed with last year's end date is
    Confirmed too, then ends early with nothing to see. ``renewals.end_dates``
    reads it as Memberships to renew does, a New Member's by the DUID that a
    refresh goes by. A Member that is gone from the Family has none.
    """
    # Both import this module.
    from .ministry_typing_list import new_people
    from .renewals import end_dates

    joins = [
        row
        for row in rows
        if row["action"] == "join"
        and row["placement"].stage is Stage.CONFIRMED
        and not row.get("source_mark")
    ]
    people = new_people(joins)
    pairs = {}
    for row in joins:
        person = people.get(str(row["id"]))
        member = row["member_duid"] or (person and person.duid)
        if member:
            pairs[str(row["id"])] = (str(member), str(current_ministry(row)))
    found = end_dates(campaign_id, set(pairs.values()))
    for row in joins:
        row["ends"] = found.get(pairs.get(str(row["id"])))


def end_words(row):
    """A Confirmed join's end date in ParishSoft (``mark_ends``) in words, or ""."""
    if not row.get("ends"):
        return ""
    end, too_early = row["ends"]
    day = dates.format_date(end, compact=True)
    return ENDS_EARLY.format(day) if too_early else ENDS.format(day)


def state_lines(row, asked, day):
    """What the page says of ``row``'s state beside its stage, for a file (#4277).

    Someone who types from the file would else enter what ParishSoft has already, or
    what the Family no longer wants. ``asked`` is the row's ``asked_again`` and
    ``day`` words its times. The Removed badge names its Ministry, which is the
    Family's and so not the one to enter after an Edit.
    """
    lines = []
    if row.get("in_campaign") is False:
        lines.append(f"{NOT_IN_CAMPAIGN}: {row['ministry_name']}.")
    if outranked(row):
        # The page tells of nothing else once a request is History's.
        return lines
    if row.get("now_matches"):
        lines.append(NOW_MATCHES)
    if row.get("replaced_by"):
        # Only in Staff's file (``ministry_followup_exports.export_body``).
        lines.append(f"{IN_ITS_PLACE.format(row['replaced_by'])}.")
    if row.get("already_held"):
        lines.append(ALREADY_HELD)
    if ends := end_words(row):
        # Only in Staff's file, as above.
        lines.append(ends)
    if asked and asked[0]:
        lines.append(f"Family asked again {day(asked[0])}.")
    if undone := undone_line(row, asked, day):
        lines.append(undone)
    return lines


def _decision_line(row, leader, asked, replaced_by, principal=None):
    """The line under a row's stage, as safe HTML (or "").

    An ignored request names its stored outcome ("Stayed in the
    Ministry"); one the Family asked for again, or undid on a reviewed form
    ("Family unticked", "Family chose to continue"), says when; an ignored one the
    parish added a request in place of names it; an edited request says
    where it went. Accepted stays under To enter by hand and Entered by
    hand, as the component words it. A request whose roster already shows
    it before its step says ParishSoft already holds it (#1890). For Staff,
    a Confirmed join says when it ends there (``end_words``), and
    an entered one says who marked it and when, once Confirmed too (#4358).
    """
    placement = row["placement"]
    parts = []
    if placement.stage is Stage.HISTORY:
        # What ended it: the Family withdrew or replaced it, or (before
        # #2173) the parish withdrew a request it added, or Staff ignored its New
        # Member, or a later request outranks it (``outranked``).
        if row["state"] in NOT_CURRENT:
            return format_html("{}", row["state_label"])
        if row.get("set_aside"):
            return format_html("{}", SET_ASIDE)
        return format_html("{}", REPLACED)
    if placement.stage is Stage.IGNORED:
        parts.append(
            format_html("{}", outcome_label(row["outcome"], row["action"], "Ignored"))
        )
    elif row["stage"] == ACCEPTED and row.get("reviewed_ministry_name"):
        parts.append(format_html("into {}", row["reviewed_ministry_name"]))
    elif (
        placement.decision
        and placement.decision.label != placement.stage.label
        and not (leader and row["stage"] == ACCEPTED)
    ):
        parts.append(format_html("{}", placement.decision.label))
    # No "read only" note for an edited request: a leader is given one only
    # when they lead its Ministry in force (#2331).
    if row.get("now_matches"):
        parts.append(format_html("{}", NOW_MATCHES))
    if row.get("already_held"):
        parts.append(format_html("{}", ALREADY_HELD))
    if ends := end_words(row):
        parts.append(format_html("{}", ends))
    if replaced_by:
        parts.append(format_html(IN_ITS_PLACE, replaced_by))
    again, undone, taken_off = asked or (None, None, False)
    if again:
        parts.append(format_html("Family asked again {}", _time(again)))
    if undone:
        # A request the parish added, or Staff entered in ParishSoft, that a
        # Family's reviewed form showed chosen and the Family undid (#1705):
        # it keeps its decision (or, sent back to review, its stage, #2173)
        # for Staff to decide.
        parts.append(format_html("{} {}", _undid(row, taken_off), _time(undone)))
    if not leader and (
        placement.stage is Stage.ENTERED_BY_HAND
        or (placement.stage is Stage.CONFIRMED and row.get("roster_entered"))
    ):
        # The marker by name, linked for a reader who may open users'
        # Timelines (#2259).
        by = format_html(
            "Entered by {}", actor_html(row["roster_by"] or FORMER, principal)
        )
        parts.append(
            format_html("{}, {}", by, _time(row["roster_at"]))
            if row["roster_at"]
            else by
        )
    return format_html_join(mark_safe("<br>"), "{}", ((part,) for part in parts))


def _ministry_choices(result, row=None):
    """The campaign Ministries in the reader's scope, but the row's own.

    The follow-up selection lists exactly the reader's Ministries, so a
    leader's Edit offers only the Ministries they lead (spec, "Role-specific
    actions") and Staff's every Ministry of the campaign.
    """
    own = row["ministry_duid"] if row else None
    return [
        (str(ministry["duid"]), ministry["name"])
        for ministry in result["ministries"]
        if ministry["in_campaign"] and ministry["duid"] != own
    ]


def replacements(rows):
    """The request that the parish added in each ignored one's place, in words by the
    ignored one's id (as text), from ``rows``: every one of the view, at any stage."""
    return {
        str(row["added_in_place_of_id"]): (
            f"{'Join' if row['action'] == 'join' else 'Leave'} {row['ministry_name']}"
        )
        for row in rows
        # A request in History is no longer in an ignored one's place.
        if row.get("added_in_place_of_id") and row["stage"] != HISTORY
    }


def decorate(
    rows,
    result,
    principal,
    *,
    token,
    every,
    names,
    decisions=None,
    asked=None,
    families=None,
    contacts=None,
):
    """Give each shown row what the worklist component reads.

    ``every`` is all the view's rows (any page), so a request added in place
    of an ignored one is named without another read. ``names`` are the view's
    rows' names (``row_names``). ``decisions`` and
    ``asked`` are the rows' last decisions and Family asked again times,
    read here unless given (a detached page), as are ``families``, the
    shown requests' Family record ids (read only for a viewer who may open
    the Family hub). ``contacts`` are the shown rows' Member email and
    phones by request id (``row_contacts``, #2398), or None where the page
    shows none.
    """
    leader = is_leader(principal)
    # Only a viewer who may open the Family hub needs the Families.
    if families is None:
        hub = allows(principal, Capability.CAMPAIGN_REPORT)
        families = _family_ids(rows) if hub else {}
    decisions = last_decisions(rows, leader) if decisions is None else decisions
    asked = asked_again(rows) if asked is None else asked
    contacts = contacts or {}
    added = replacements(every)
    decorated = []
    for row in rows:
        key = str(row["id"])
        current = row.get("reviewed_ministry_duid") or row["ministry_duid"]
        reader_leads = leads(principal, current)
        entry = not leader and roster_only(row)
        decided_by, decided_at, note = decisions.get(key, ("", None, ""))
        decorated.append(
            {
                "id": key,
                "version": row["version"],
                # Staff's mark leaves the version alone, so each decision says
                # which stage its reader saw (``workflows.review``, #3752). A
                # leader's is their Accepted: no form names the update phase.
                "seen_stage": row["stage"],
                "name": names[key],
                # Nothing is recorded for a Member no longer in ParishSoft
                # (#1217), so such a row is drawn with no actions at all.
                "placement": row["placement"],
                # A roster row keeps its Entered by hand (``_withhold``).
                "leads": reader_leads and (entry or not row["source_mark"]),
                "member_cell": _member_cell(row),
                # The Member's email and phones, under the name (#2398),
                # and the Ministry they were read under, for the page's
                # audit (``contact_ministries``).
                "contact": contacts.get(key),
                "contact_ministry": int(current) if key in contacts else None,
                "family_id": families.get(key),
                "item_url": _item_url(row, token),
                "duid_cell": str(row["member_duid"])
                if row["member_duid"]
                else "New Member",
                "ministry_cell": _ministry_cell(row),
                "contact_cell": _time(row["last_contact_at"])
                if row["last_contact_at"]
                else "None recorded",
                "baseline": "",
                "family_answer": "" if row.get("parish_added") else _request_words(row),
                # A Family's reviewed form (#1705) shows an Ignored request
                # as the roster has it, which its Ignore dialog says.
                "shown_baseline": True,
                "reviewer_value": reviewer_value(row),
                # Shown only beside Not seen in ParishSoft: the roster still
                # shows the Member as before the entry.
                "not_seen": row.get("not_seen", False),
                "parishsoft_now": (
                    (
                        "Not active in the roster"
                        if row["action"] == "join"
                        else "Active in the roster"
                    )
                    if row.get("not_seen")
                    else ""
                ),
                # Its part of the decision line, for the Family's page and Review
                # one at a time, which draw the outcome themselves (#4459).
                "entry_note": end_words(row),
                # A leader is told nothing of the update phase.
                "marked": not leader and bool(row.get("roster_entered")),
                "submitted_at": row["submitted_at"],
                "decided_by": decided_by,
                "decided_at": decided_at,
                "note": note,
                "edit_choices": _ministry_choices(result, row),
                "_decision_line": _decision_line(
                    row,
                    leader,
                    asked.get(key),
                    added.get(key),
                    principal,
                ),
                "_leader_stage": row["stage"] == ACCEPTED,
                "_entry_only": entry,
            }
        )
    return decorated


def contact_ministries(rows):
    """The sorted Ministry DUIDs whose Members' contacts ``rows`` show.

    ``rows`` are the decorated rows a page draws. Ministry requests' view
    audit records them, as a request page records its Ministry and Export
    these requests its file's (#2398), so the Admin log's Ministry filter
    finds who saw a Ministry's Members' email and phones; never the values.
    """
    return sorted(
        {row["contact_ministry"] for row in rows if row.get("contact_ministry")}
    )


def _withhold(row, actionable):
    """Redraw a decorated row's stage words for its reader after ``build``.

    The component words a row by its pipeline stage; a leader's accepted
    request reads by its decision instead, since leaders never see the
    update phase (#1160). And a Staff reader's rows for Members no longer in
    ParishSoft offer nothing (#1217), but for a roster row's Entered by
    hand, which is all such a row offers
    (``roster_only``): never its undo, so a pressed Entered by hand there is
    unavailable (#2131).
    """
    if row.pop("_leader_stage"):
        row["stage_label"] = row["placement"].decision.label
    row["decision_label"] = row.pop("_decision_line")
    if row.pop("_entry_only"):
        entered = Action.ENTERED_BY_HAND.value
        row["icons"] = [icon for icon in row["icons"] if icon["action"] == entered]
        for icon in row["icons"]:
            if icon["undo"]:
                icon.update(active=False, undo=False, decide=None)
                # A greyed icon says why (UX conventions, "Decision
                # toggles"): the Member left ParishSoft.
                icon["label"] = icon["title"] = (
                    f"{WORDS[Action.ENTERED_BY_HAND].selected}; {KEPT_REASON}"
                )
        offered = any(icon["active"] for icon in row["icons"])
        row["kinds"] = entered if offered else ""
        row["offers_edit"] = False
    elif actionable and not row["leads"]:
        row["icons"] = []
        row["kinds"] = ""
        row["offers_edit"] = False
    return row


def worklist_context(
    campaign_id,
    query,
    principal,
    result,
    *,
    token,
    mutable,
    action,
    decisions=None,
    asked=None,
    families=None,
    contacts=None,
    prefix=PREFIX,
    live=None,
    scope=None,
):
    """The worklist and its table for one page of the view.

    ``result`` is ``read_rows``' answer. While other campaign work holds the
    page (not ``mutable``), every row is drawn with no actions and the
    selection bar and Add are gone; the page's notice says why.
    ``decisions`` and ``asked`` are given only to a detached page
    (``decorate``). ``contacts`` is True on a page that shows the Members'
    email and phones (Ministry requests, Review one at a time), which reads
    them for the shown rows (``row_contacts``, one read, #2398); a detached
    page gives them by request id; None (the Family hub's Member tabs,
    which draw no Member cell) reads none. ``prefix`` keeps the element ids
    apart where another page draws these rows (the Family hub's Member
    tabs, #2064). ``live`` is a review region's drawn items (#2174): only
    those are shown, still decorated against every row, as the page drew
    them. ``scope`` is the answers ``result`` read (live ones when None):
    the current Testing rehearsal's requests (#3151) are reviewed as live
    ones are, under the shared Testing answers notice.
    """
    leader = is_leader(principal)
    rows = result["rows"]
    counts = stage_counts(rows)
    shown = review_live.pick(chosen(rows, query.stage), live)
    last = max(1, -(-len(shown) // query.page_size))
    number = min(query.page, last)
    start = (number - 1) * query.page_size
    page_rows = shown[start : start + query.page_size]
    testing = scope is not None and scope.mode == "testing"
    roles = reader_roles(principal) if mutable else frozenset()
    if contacts is True:
        contacts = row_contacts(campaign_id, principal, page_rows, **scoped(scope))
    names = row_names(rows)
    # Staff's alone, and not on a detached page, which gives its decisions.
    if not leader and decisions is None:
        mark_ends(campaign_id, page_rows)
    decorated = decorate(
        page_rows,
        result,
        principal,
        names=names,
        token=token,
        every=rows,
        decisions=decisions,
        asked=asked,
        families=families,
        contacts=contacts,
    )
    table = report_table(
        decorated,
        number=number,
        size=query.page_size,
        total=len(shown),
        carry=[
            (key, value) for key, value in query.form_values().items() if key != "sort"
        ],
        sorting=WORKLIST_SORTING,
        sort=query.sort,
        action=action,
    )
    fields = {
        key: value
        for key, value in query.form_values().items()
        if key not in {"stage", "sort"}
    } | {"page": str(number)}
    worklist = build(
        Stream.MINISTRY,
        table.rows,
        roles,
        prefix=prefix,
        action=action,
        columns=COLUMNS,
        stage=query.stage,
        counts={},
        stages=(),
        items="requests",
        caption="Ministry requests to review",
        baseline=False,
        fields=fields,
        filtered=bool(applied_filters(query, "stage,size")),
        filters_template="stewardship/ministry-worklist-filters.html",
        editor_template="stewardship/ministry-worklist-edit.html",
        add_template="stewardship/ministry-worklist-add.html",
        export_template="stewardship/ministry-worklist-export.html",
        # A roster tick records no note, so its dialog shows none.
        silent=SILENT,
        add_body=ADD_BODY,
        note_readers=LEADER_NOTE_READERS if leader else NOTE_READERS,
        undo_note_readers=LEADER_NOTE_READERS if leader else UNDO_NOTE_READERS,
        testing=testing,
        # A leader sees only published contact details in Testing.
        testing_template="stewardship/components/testing-contacts.html"
        if leader
        else None,
    )
    worklist.stage_choices = stage_choices(counts, leader)
    # The export holds the view's whole selection (``total``), so it has
    # nothing to give while that is empty (#3427).
    worklist.export_empty = not shown
    # The update in ParishSoft is Staff's (#1160), and so is its list (#4306).
    worklist.typing = not leader
    worklist.typing_off = "" if leader else typing_unavailable(shown)
    # Its review region reads the remembered view, so a redrawn row's links
    # keep the way back to it (#2174).
    if token:
        worklist.live_address = f"{action}?{urlencode({'queue': token})}"
    for row in worklist.rows:
        _withhold(row, bool(roles))
    return {
        "worklist": worklist,
        "table": table,
        "total": len(shown),
        "add_ministries": _ministry_choices(result),
        # Every ignored request of the view, whatever its stage or page,
        # since Add is used from any of them (#1684).
        "add_replaceable": [
            (str(row["id"]), names[str(row["id"])])
            for row in rows
            if row["placement"].stage is Stage.IGNORED
        ],
        "members_choices": MEMBERS if not leader else None,
        "query": query,
        "ministries": result["ministries"],
        "metadata": result["metadata"],
    }
