"""Census changes on the shared review worklist (#1683).

``census_changes`` reads and words the rows; this module turns one page of
them into the review worklist's rows (``web/review_worklist.build``) and
records the worklist's decisions through the census services
(``CensusDecisions``, the stream's ``DecisionService``). The stages, words
and role actions are ``parishkit.stewardship.pipeline``'s; nothing here
restates them, and nothing here decides what is allowed: the services and
their SQL guards (migrations 0060, 0096, 0107, 0108 and 0128) refuse
anything a reader may not do (one rule is the service's alone,
``responses.census_resolution``).
"""

from dataclasses import replace
from uuid import UUID

from django.db import IntegrityError
from django.utils.html import format_html

from parishkit.stewardship.accounts.actor_names import FORMER, address_actors
from parishkit.stewardship.accounts.policy import Capability, allows
from parishkit.stewardship.accounts.templatetags.stewardship import (
    applied_filters,
    source_status,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.pipeline import (
    TERMINAL_STAGES,
    Action,
    Stage,
    Stream,
    allowed_actions,
    census_addition_actions,
    census_addition_placement,
    census_placement,
    may_add,
    role_actions,
)
from parishkit.stewardship.responses.capabilities import capability
from parishkit.stewardship.responses.census import (
    FAMILY_FIELDS,
    FORM_FIELDS,
    address_editor,
)
from parishkit.stewardship.responses.census_additions import (
    ADD_FIELDS,
    ADDED_PREFIX,
    FAMILY_ADD_FIELDS,
    AddRefusal,
    ReopenOverOpen,
    add_census_change,
    addition_state,
    addition_version,
    parse_add,
    resolve_census_additions,
    stale_additions,
)
from parishkit.stewardship.responses.census_resolution import (
    NoteRequired,
    ReopenCovered,
    by_hand,
    member_correctable,
    updates_on,
)
from parishkit.stewardship.responses.census_review import (
    FIELDS,
    REVIEWABLE,
    BulkStale,
    blank_answer,
    decide_census_changes,
    edit_limit,
    typed_twice,
)
from parishkit.stewardship.responses.comparison import ADDRESS_COMPONENTS, ValueKind
from parishkit.stewardship.responses.models import (
    CensusAddition,
    CensusAdditionResolution,
    ProposalResolution,
    ProposalReview,
    ProposedChange,
)
from parishkit.stewardship.responses.open_answers import (
    additions_open,
    answers_open,
)
from parishkit.stewardship.responses.refresh_checks import (
    FINAL_EXECUTIONS,
    check_states,
    replaced,
)
from parishkit.stewardship.source.source_status import source_status_label
from parishkit.stewardship.web.presentation import duid
from parishkit.stewardship.web.review_worklist import (
    ADD_BODY,
    ALL_OR_NONE,
    INCORRECT_WORDS,
    NOT_SEEN,
    REOPEN,
    RETIRED_DATES,
    TYPED_TWICE,
    WORDS,
    Column,
    Remark,
    StaleDecision,
    accepted_words,
    back_words,
    build,
    clamp_name,
    page_address,
    with_family,
)
from parishkit.stewardship.workflows.models import RefreshCheck

from .census_changes import (
    LABELS,
    OPEN_CHOICE,
    OPEN_CHOICE_LABEL,
    OPEN_STAGES,
    STAGES,
    added_lines,
    change_label,
    last_decision,
    stage_note,
)

# The census stream's identity columns, in the shared column order (UX
# conventions, "Table column order"), each sorted by ``census_change_views``'s
# whitelisted sort tokens. The Stage is chosen with the Stage filter. How
# it reaches ParishSoft is left out of the table, which it made too wide,
# and kept in the downloads and as a filter (R38 finding 16). Each name
# carries its DUID on the line under it (UX conventions, "Review work
# tables", #2124).
COLUMNS = (
    Column(
        "family",
        "Family",
        sort="family",
        detail="family_duid",
        detail_heading="Family DUID",
        detail_sort="duid",
    ),
    Column(
        "who",
        "Who",
        sort="who",
        detail="member_duid",
        detail_heading="Member DUID",
        detail_sort="member_duid",
    ),
    Column("what", "What changed", sort="what"),
)
# PostgreSQL's SQLSTATE for a unique violation: a racing second decision of
# the same version, which reads as the stale notice.
UNIQUE_VIOLATION = "23505"
EDIT_MATCHED = "accepted: the value matched the Family's answer."
# What census Add's dialog says (review pipeline spec, "Privacy and
# wording"): the reviewed Family form draws an added change in its field,
# editable, with an "Added by the parish" badge under it (#2008).
CENSUS_ADD_BODY = (
    f"{ADD_BODY} The Family will see this value on its form, marked Added by "
    "the parish, the next time it signs in."
)
# The ParishSoft Member DUID field of a New Member's Entered by hand dialog
# (#1749), named as the worklist's editor fields are (``read_decision``).
MEMBER_FIELD = "value_member"
MEMBER_TEMPLATE = "stewardship/census-worklist-member.html"
# A New Member Entered by hand and not Confirmed may have its ParishSoft
# Member DUID corrected, or added when its mark named none (#1773): the mark
# made again, one row at a time, in a dialog of its own asking for the DUID.
# Labelled, its words are "Fix DUID" (Correct) and "Add DUID" (Add), #2768,
# #3262; its name and tip say the rest, with the full "Member DUID"
# (UI-R-050, #3233). They are wider than the row's other words, so every New
# Member row keeps the room for the wider one, ``MEMBER_ID_ROOM``, from the
# start: gaining the button once marked never widens the Actions column and
# moves the other rows' cells (UI-R-011; test_census_worklist.py measures
# both words).
CORRECT_TEMPLATE = "stewardship/census-worklist-member-correct.html"
CORRECT_BODY = (
    "Record the DUID of the Member you added. Check the Member in "
    "ParishSoft first: the next refresh checks the entry again."
)
CORRECT_MEMBER_ID = Remark(
    icon="edit",
    label="Correct the ParishSoft Member DUID of {name}",
    title_one="Correct the ParishSoft Member DUID of {name}?",
    done="had its ParishSoft Member DUID corrected.",
    body=CORRECT_BODY,
    button="Fix DUID",
)
ADD_MEMBER_ID = Remark(
    icon="edit",
    label="Add the ParishSoft Member DUID of {name}",
    title_one="Add the ParishSoft Member DUID of {name}?",
    done="had its ParishSoft Member DUID added.",
    body=CORRECT_BODY,
    button="Add DUID",
)
MEMBER_ID_ROOM = ADD_MEMBER_ID.button


def _family(row):
    """The Family cell: the name, or the shared Not in ParishSoft badge."""
    if row["family_name"]:
        return row["family_name"]
    return format_html(
        '<span class="status-badge" data-source-status="missing">{}</span>',
        source_status_label("missing"),
    )


def _who(row):
    """The Who cell: the name, with the shared ParishSoft status badge beside it.

    A Member change whose Member the current data no longer lists, active
    and living, in the Family keeps its stage (rule 4, #1738), so the badge
    (Not in ParishSoft, Inactive or Deceased in ParishSoft) says why.
    """
    badge = source_status(row.get("member_status"))
    name = clamp_name(row["who"])
    if not badge:
        return name
    # The space keeps the name and badge apart in the cell's text, for
    # screen readers; the flex gap spaces them on screen.
    return format_html('<span class="cell-with-badge">{} {}</span>', name, badge)


def _member_duid(row):
    """The Member DUID cell: the DUID, "New Member" or blank (a household change)."""
    if row["member_duid"] is not None:
        return duid(row["member_duid"])
    return "New Member" if row["entity_kind"] == "proposed_member" else ""


def _withheld(row):
    """The actions this change cannot take whatever its stage.

    Edit for a field no value can be typed for (moved, deceased, the email
    opt-out, a New Member), and Accept and Edit on a Conflict whose
    ParishSoft value is unknown, which waits for a refresh: Accept on a
    Conflict is decided against ParishSoft's current value. Back to review
    on a change an open addition covers, on a terminal change a later
    response replaced.
    """
    withheld = set()
    if row["editor"] is None:
        withheld.add(Action.EDIT)
    if row["placement"].stage is Stage.CONFLICT and not row["resolvable"]:
        withheld |= {Action.ACCEPT, Action.EDIT}
    if row.get("covered"):
        # An open addition of the field stands in for it (#1710).
        withheld.add(Action.BACK_TO_REVIEW)
    if row.get("replaced") and row["placement"].stage in TERMINAL_STAGES:
        # A terminal change a later response of the Family replaced is
        # history: it takes no undo (#1840), as the service refuses.
        withheld.add(Action.BACK_TO_REVIEW)
    return withheld


def _new_member(row):
    """Whether ``row`` is a New Member, whose Entered by hand asks for the
    Member's ParishSoft Member DUID (#1749). Not one the Family took back
    (#3292): there is no Member to look for."""
    return (
        row["entity_kind"] == "proposed_member"
        and row["field"] == "new_member"
        and row["submitted_value"] is not None
    )


def _correctable(row):
    """Whether a New Member row may have its ParishSoft Member DUID corrected.

    Entered by hand (no refresh confirmed it at its current version) and no
    later response replaced it; the page's half of
    ``census_resolution.member_correctable``, from the shaped row.
    """
    return (
        _new_member(row)
        and row["placement"].stage is Stage.ENTERED_BY_HAND
        and not row.get("replaced")
    )


def _remark(row):
    """The row's Member DUID correction (#1773): Correct when its mark names a
    DUID, Add when it names none; None when the row offers neither."""
    if not _correctable(row):
        return None
    return CORRECT_MEMBER_ID if row.get("resolution_member") else ADD_MEMBER_ID


def _entered_template(row):
    """The row's own Entered by hand fields: a New Member's Member DUID for a
    first mark (#1749), or for its correction (#1773); None for any other."""
    if not _new_member(row):
        return None
    return CORRECT_TEMPLATE if _correctable(row) else MEMBER_TEMPLATE


def _name(row):
    """The row as its buttons and dialogs name it: what changed, and whose, with
    the Family's DUID (#4347). A Family's own change is named by the Family, and a
    New Member the Family took back (#3292) once, after what happened."""
    family = row["family_duid"]
    if row["entity_kind"] == "proposed_member" and not _new_member(row):
        who = row["who"].removeprefix("New Member")
        return with_family(f"{row['label']}{who}", family)
    who = row["family_name"] if row["entity_kind"] == "family" else row["who"]
    return f"{row['label']} for {with_family(who, family)}"


def worklist_rows(rows):
    """The review worklist's rows for one page of shaped census rows.

    Each keeps the shaped row's keys (the editor template reads ``editor``)
    and gains what ``review_worklist.build`` reads: the id, version and name,
    the placement and By hand flag, the actions it withholds, its identity
    cells and the shared value and decision columns.
    """
    found = []
    # The reviewers by name, linked to their Timelines (#2259), in one read
    # for the page; "Family" and the gone-account wording stay as they are.
    words = {"Family", FORMER}
    actors = address_actors(
        row.get("resolution_by")
        for row in rows
        if row.get("resolution_action") and row.get("resolution_by") not in words
    )
    for row in rows:
        decided_by, decided_at, note = last_decision(row)
        decided_by = actors.get(decided_by, decided_by)
        found.append(
            row
            | {
                "id": str(row["id"]),
                "name": _name(row),
                # Sent back with each decision: a refresh check, or an update of
                # the site, moves a change at the same version (#4406).
                "seen_stage": row["placement"].stage.value,
                "counted_also": (
                    (OPEN_CHOICE,) if row["placement"].stage in OPEN_STAGES else ()
                ),
                "by_hand": not row["automatic"],
                "withheld": _withheld(row),
                "family": _family(row),
                "family_duid": duid(row["family_duid"]),
                "who": _who(row),
                "member_duid": _member_duid(row),
                "what": row["label"],
                "reviewer_value": row["edited"],
                "decided_by": decided_by or "",
                "decided_at": decided_at,
                "note": note or "",
                "stage_note": stage_note(row),
                "marked": row["execution"] == "resolved_external",
                "entered_template": _entered_template(row),
                "remark": _remark(row),
                "remark_room": MEMBER_ID_ROOM if _new_member(row) else None,
                # A Family's reviewed form (#1705) shows ParishSoft's value
                # for an Ignored change of a Member's field or request, or of
                # a Family field it has a value for (the home address, #3257,
                # and the email opt-out, #3273). It has none for a mailing
                # address, which the form does not show at all (#3274), and
                # it leaves an Ignored New Member out.
                "shown_baseline": row["entity_kind"] == "member"
                or (row["entity_kind"] == "family" and row["current_available"]),
                # Its windows never say that the Family will see the value.
                "unshown": (row["entity_kind"], row["field"]) in UNSHOWN,
                # A change the parish added offers its own steps, not its
                # stage's review actions (#2041).
                "offers": census_addition_actions(ADDITION_STATES[row["stage"]])
                if row.get("added")
                else None,
            }
        )
    return found


# A parish-added change's state from its row's stage (``census_addition_
# placement`` the other way round).
ADDITION_STATES = {
    Stage.TO_ENTER_BY_HAND.value: "open",
    Stage.ENTERED_BY_HAND.value: "entered",
    Stage.HISTORY.value: "withdrawn",
}


def stage_counts(counts):
    """The Stage filter's counts without History, which Every stage leaves out.

    Not seen in ParishSoft (#1689) is a choice only while some change has
    the flag.
    """
    return {
        value: counts.get(value, 0)
        for value in (*(stage.value for stage in STAGES), NOT_SEEN)
        if counts.get(value)
    }


def history_choice(counts):
    """The Stage filter's History choice, listed before Every stage."""
    return (Stage.HISTORY.value, f"History ({counts.get(Stage.HISTORY.value, 0):,})")


# The filters a link may carry (R38 finding 6), with the value each takes
# when not chosen: never the name search, which stays in POST bodies.
LINK_DEFAULTS = {
    "stage": OPEN_CHOICE,
    "route": "any",
    "kind": "any",
}


def link_pairs(query, paging=None):
    """The view's choices a link may carry, as ``(name, value)`` pairs.

    The Stage and the closed filters other than their defaults, then the
    table's ``paging`` (its page, size and sort as the form sent them).
    ``page_address`` drops empty values.
    """
    pairs = [
        (name, "" if getattr(query, name) == default else getattr(query, name))
        for name, default in LINK_DEFAULTS.items()
    ]
    return pairs + sorted((paging or {}).items())


def worklist_page(
    result,
    query,
    table,
    action,
    *,
    mutable,
    paging=None,
    prefix="census",
    testing=False,
):
    """The page's ``worklist`` and its table, from ``census_changes``'s result.

    ``table`` is the shaped rows' page (``paginate``); its rows become the
    worklist's rows. ``mutable`` is false while other campaign work holds
    the campaign: the reader is then offered no action at all, as the
    services would refuse them. History (superseded and cancelled rows) is
    a Stage choice of its own, which Every stage does not count. ``paging``
    is the table's choices as sent, for the view's own address. ``prefix``
    keeps the element ids apart where another page draws these rows (the
    Family hub's tabs, #2064). ``testing`` says the rows are the current
    Testing rehearsal's (#3151): reviewed as live ones are, under the shared
    notice.
    """
    rows = worklist_rows(table.rows)
    table = replace(table, rows=rows, method="post", action=action)
    counts = result["stage_counts"]
    worklist = build(
        Stream.CENSUS,
        rows,
        result["roles"] if mutable else frozenset(),
        prefix=prefix,
        action=action,
        columns=COLUMNS,
        stage=query.stage,
        counts=stage_counts(counts),
        stages=STAGES,
        items="changes",
        caption="Census changes",
        fields={
            name: value
            for name, value in query.form_values().items()
            if name not in {"status", "history", *RETIRED_DATES}
        },
        filtered=bool(applied_filters(query, "stage,status,history")),
        filters_template="stewardship/census-worklist-filters.html",
        editor_template="stewardship/census-worklist-value.html",
        add_template="stewardship/census-worklist-add.html",
        add_body=CENSUS_ADD_BODY,
        export_template="stewardship/census-worklist-export.html",
        address=page_address(action, link_pairs(query, paging)),
        testing=testing,
    )
    worklist.stage_choices.insert(-1, history_choice(counts))
    # The page opens on To review and Conflict together (#2331), first, so
    # its count is the badge's and Home's.
    both = sum(counts.get(stage.value, 0) for stage in OPEN_STAGES)
    worklist.stage_choices.insert(0, (OPEN_CHOICE, f"{OPEN_CHOICE_LABEL} ({both:,})"))
    replacements = result.get("replacements", {})
    for row in worklist.rows:
        _added_words(row, replacements)
    _bulk_words(worklist)
    return worklist, table


# A parish-added change's actions are named for what they do, not Back to
# review, which would read as if it had been in review (#2041): Withdraw,
# and once Entered by hand, Not entered yet (the mark's undo, worded as
# every terminal stage's undo is, ``review_worklist.undo_body``, #1840).
WITHDRAW_LABEL = "Withdraw the added {name}"
WITHDRAW_TITLE = "Withdraw the added {name}?"
WITHDRAW_BODY = "The Family will no longer see it."
WITHDRAW_ENTERED_BODY = (
    "Entered by hand is undone and the added change is withdrawn: it moves to "
    "History. The Family will no longer see it. Say why."
)
# The same for a field the Family form does not show (``UNSHOWN``).
WITHDRAW_UNSHOWN_BODY = "It moves to History."
WITHDRAW_UNSHOWN_ENTERED_BODY = (
    "Entered by hand is undone and the added change is withdrawn: it moves to "
    "History. Say why."
)
NOT_ENTERED = "Not entered yet"
NOT_ENTERED_TITLE = "Mark {name} not entered yet?"
NOT_ENTERED_DONE = "marked not entered yet."
# The pressed Entered by hand icon, the mark's undo (#2131), as Not entered
# yet names it.
NOT_ENTERED_UNDO = "Entered by hand; select to mark {name} not entered yet"
# What Accept and Edit say on a Family's change whose field has an open
# addition, which accepting it withdraws (#2041): a paragraph of its own in
# the dialog's error notice (``warning``), never run on from its body, so
# the withdrawal is not missed (Administrator, R45 W).
ACCEPT_WITHDRAWS = "This also withdraws the parish's added {added}."
BULK_ACCEPT_WITHDRAWS = (
    "A ticked change whose field has a change the parish added, still To "
    "enter by hand, withdraws that addition too."
)
BULK_NOT_ENTERED = (
    "A ticked change the parish added that is Entered by hand goes back to To "
    "enter by hand (Not entered yet)."
)
BULK_WITHDRAW_TITLE = "Withdraw {count} changes the parish added?"
BULK_WITHDRAW_BODY = (
    "The ticked changes the parish added are withdrawn: nothing is entered in "
    "ParishSoft, they move to History, and the Family no longer sees any "
    "that its form showed. "
    "Withdrawing one that is Entered by hand undoes its mark too, which needs "
    "a note."
)


def _addition_icons(row):
    """Word a parish-added row's own actions (#2041), in place.

    Withdraw names the field and the Member and says the Family will no
    longer see it; on an entered one it undoes the mark too, so its note
    is required (the ``reopen`` choice). Back to review, offered only on an
    entered one, is Not entered yet: choosing the pressed Entered by hand
    icon again (#2131), whose tooltip and dialog say so. Accept, drawn
    selected as Added by the parish, is undone by no action of its own.
    """
    name = row["name"]
    entered = row["placement"].stage is Stage.ENTERED_BY_HAND
    for icon in row["icons"]:
        action = Action(icon["action"])
        if icon["undo"] or action is Action.BACK_TO_REVIEW:
            icon["label"] = icon["title"] = NOT_ENTERED_UNDO.format(name=name)
            icon["title_one"] = NOT_ENTERED_TITLE
            icon["done"] = "{name} " + NOT_ENTERED_DONE
        elif icon["selected"]:
            if action is Action.ACCEPT:
                icon["label"] = icon["title"] = row["placement"].decision.label
        elif action is Action.WITHDRAW:
            icon["label"] = icon["title"] = WITHDRAW_LABEL.format(name=name)
            icon["title_one"] = WITHDRAW_TITLE
            icon["body"] = (
                (WITHDRAW_UNSHOWN_ENTERED_BODY if entered else WITHDRAW_UNSHOWN_BODY)
                if row.get("unshown")
                else (WITHDRAW_ENTERED_BODY if entered else WITHDRAW_BODY)
            )
            icon["choice"] = REOPEN if entered else ""


# The icons that accept a Family's change (Edit records Accepted (edited)).
ACCEPTS = frozenset({Action.ACCEPT.value, Action.EDIT.value})


# What Accept says on a change that still holds a Reviewer's value, which an
# undone Edit leaves (#4374). Edit takes no blank value, but undoing an Accept
# drops the Reviewer's where the Family's answer is blank or Unknown (#4376). Such
# a row still has one after a Conflict, an undone Ignore or an older undo.
ACCEPTS_REVIEWED = "This accepts the Reviewer's value."
ACCEPT_FAMILYS = "To accept the Family's answer, choose Edit and enter it."
ACCEPT_BLANK = (
    "To accept the Family's answer, undo this Accept and choose Accept again."
)
BULK_ACCEPTS_REVIEWED = (
    "A ticked change that has a Reviewer's value is accepted with that value, "
    "not with the Family's answer."
)
# What the undo of an Edit says where it drops the value (#4376).
UNDO_REMOVES = "This removes the Reviewer's value."
BULK_UNDO_REMOVES = (
    "A ticked change whose Family's answer is blank or Unknown loses its "
    "Reviewer's value."
)


def _reviewed_words(row):
    """Say on a change's Accept that it accepts the Reviewer's value (#4374), and
    on its undo that it removes the value, where it does (#4376).

    In place. ``says_reviewed`` marks the row's box, so the bulk Accept or Back
    to review says it while such a row is ticked; no row offers both. Census
    alone needs this: an undone Edit is gone on the other lists, and Accept on a
    pledge in Conflict accepts the Family's answer.
    """
    if not row["reviewer_value"]:
        return
    blank = blank_answer(row["submitted_value"])
    if row["placement"].stage not in OPEN_STAGES:
        # As ``census_review._record`` decides it. A terminal step's undo keeps
        # the decision and the value.
        if blank and row["decision"] == "approved" and row["execution"] in REVIEWABLE:
            row["says_reviewed"] = True
            for icon in row["icons"]:
                if icon["undo"]:
                    icon["body"] = f"{icon['body']} {UNDO_REMOVES}"
        return
    row["says_reviewed"] = True
    words = [ACCEPTS_REVIEWED, ACCEPT_BLANK if blank else ACCEPT_FAMILYS]
    for icon in row["icons"]:
        accept = icon["action"] == Action.ACCEPT.value
        if icon["active"] and not icon["undo"] and accept:
            icon["body"] = " ".join([icon["body"], *words])


def _accept_words(row):
    """Warn on a Family change's Accept and Edit that accepting it withdraws
    the open addition of its field (``withdraws``, #2041), in place."""
    added = row.get("withdraws")
    if not added:
        return
    for icon in row["icons"]:
        if icon["active"] and not icon["undo"] and icon["action"] in ACCEPTS:
            icon["warning"] = ACCEPT_WITHDRAWS.format(added=added)


# The census fields whose earlier changes Staff still work but the Family form
# no longer shows (#3274).
UNSHOWN = frozenset(
    ("family", field.name) for field in FAMILY_FIELDS if field not in FORM_FIELDS
)


def _added_words(row, replacements):
    """Word a parish-added row's actions, and every row's Add history.

    A parish-added row's own actions are worded for it (``_addition_icons``)
    and a Family change whose Accept withdraws an addition says so
    (``_accept_words``, #2041), as does one whose Accept takes a kept
    Reviewer's value (``_reviewed_words``, #4374); an ignored change the
    parish added another in place of names that one under its stage
    ("Ignored. Added in its place: ..."), and an addition made in place of
    one says so (#1710), as does one whose field the Family has an open
    change of too.
    """
    parts = [row["decision_label"]] if row["decision_label"] else []
    if row.get("added"):
        _addition_icons(row)
    else:
        _reviewed_words(row)
        _accept_words(row)
    row["decision_label"] = " ".join(parts + added_lines(row, replacements))


def _bulk_words(worklist):
    """Word the bulk bar for the parish's additions on this page (#2041).

    Withdraw is offered only while the page lists a change the parish added
    that is not withdrawn (it is no choice otherwise); its note is required
    while a ticked one is Entered by hand (the ``reopen`` choice). Back to
    review says what it does to a ticked entered addition, and Accept warns
    that it withdraws a ticked change's open addition, each only while the
    page has such a row. The words on a Reviewer's value that Accept takes or
    Back to review removes are always there: the dialog says them only while
    such a row is ticked (#4374, #4376).
    """
    rows = worklist.rows
    added = [row for row in rows if row.get("added") and row.get("offers")]
    entered = any(row["placement"].stage is Stage.ENTERED_BY_HAND for row in added)
    withdraws = any(row.get("withdraws") for row in rows)
    kept = []
    for choice in worklist.bulk:
        value = choice["value"]
        if value == Action.WITHDRAW.value:
            if not added:
                continue
            choice |= {
                "title_one": WITHDRAW_TITLE,
                "title_many": BULK_WITHDRAW_TITLE,
                "body": BULK_WITHDRAW_BODY,
                "body_many": f"{BULK_WITHDRAW_BODY} {ALL_OR_NONE}",
                "choice": REOPEN,
            }
        elif value == Action.BACK_TO_REVIEW.value:
            choice["body_reviewed"] = BULK_UNDO_REMOVES
            if entered:
                for words in ("body", "body_many"):
                    choice[words] = f"{choice[words]} {BULK_NOT_ENTERED}"
        elif value == Action.ACCEPT.value:
            choice["body_reviewed"] = BULK_ACCEPTS_REVIEWED
            if withdraws:
                choice["warning"] = BULK_ACCEPT_WITHDRAWS
        kept.append(choice)
    worklist.bulk = kept


def add_fields():
    """What the Add dialog draws (#1710; ``census-worklist-add.html``).

    ``fields`` is each field an Add may be for, in ``ADD_FIELDS`` order,
    with its label and its value control: a date, its census choices,
    text no longer than the field takes (as Edit limits it, by the handling
    registry's handling), or a Family address's parts. ``address`` is the
    shared address editor's (``census.address_editor``, a blank address), and
    ``address_fields`` the choice value that shows it (data-show-when).
    """
    fields = []
    for name in ADD_FIELDS:
        if name in FAMILY_ADD_FIELDS:
            fields.append({"name": name, "label": LABELS[name], "kind": "address"})
            continue
        definition = FIELDS[name]
        handling = capability("member", name).handling.value
        fields.append(
            {
                "name": name,
                "label": LABELS[name],
                "kind": "date" if definition.kind is ValueKind.DATE else "text",
                "choices": [choice for choice in definition.choices if choice],
                "maxlength": edit_limit(name, handling),
            }
        )
    return {
        "fields": fields,
        "address_fields": "|".join(FAMILY_ADD_FIELDS),
        "address": address_editor(),
    }


def notice_name(proposal):
    """The changed row as a notice names it: what changed, and whose.

    DUIDs, not names, so the notice reads the same whatever the snapshot
    holds; the row itself shows the names.
    """
    who = (
        "the Family"
        if proposal.entity_kind == "family"
        else "a New Member"
        if proposal.entity_kind == "proposed_member"
        else f"Member DUID {proposal.entity_key}"
    )
    label = change_label(proposal.entity_kind, proposal.field, proposal.submitted_value)
    return f"{label} for {who} in Family DUID {proposal.submission.family.family_duid}"


def addition_name(addition):
    """A parish-added change as a notice names it, as ``notice_name`` does."""
    who = (
        "the Family"
        if addition.entity_kind == "family"
        else f"Member DUID {addition.entity_key}"
    )
    label = LABELS.get(addition.field, addition.field)
    return f"{label} for {who} in Family DUID {addition.family.family_duid}"


# The worklist decisions an added change takes: its own later steps.
# Back to review (Not entered yet) undoes an entered one's mark (#1840);
# Withdraw withdraws it (#2041).
ADDITION_STEPS = {
    Action.ENTERED_BY_HAND: "entered",
    Action.BACK_TO_REVIEW: "back_to_review",
    Action.WITHDRAW: "withdraw",
}


def _value(fields, field):
    """Edit's raw value from the editor's posted ``fields`` for ``field``.

    One ``value`` for a Member field; for a Family address, each part as
    ``value_<part>``. Anything else is a malformed form (a ValueError).
    """
    if field in ("home_address", "mailing_address"):
        expected = {f"value_{part}" for part in ADDRESS_COMPONENTS}
        if set(fields) != expected:
            raise ValueError("An address edit sends each of its parts once.")
        parts = {}
        for part in ADDRESS_COMPONENTS:
            (parts[part],) = fields[f"value_{part}"]
        return parts
    if set(fields) != {"value"} or len(fields["value"]) != 1:
        raise ValueError("An edit sends its value once.")
    return fields["value"][0]


def _gone_back(recorded):
    """The stages Back to review sent the changes of ``recorded`` to (#4447).

    A review undid a decision, so its change is to be reviewed again. Any other
    record undid a terminal step: an added change is to be entered by hand
    again, and a Family's change goes to the stage of the decision that it
    still has (``undo_decision``).
    """
    stages, undone = set(), []
    for row in recorded:
        if isinstance(row, ProposalResolution):
            undone.append(row.proposal_id)
        elif isinstance(row, ProposalReview):
            stages.add(Stage.TO_REVIEW)
        else:
            stages.add(Stage.TO_ENTER_BY_HAND)
    changes = ProposedChange.objects.filter(pk__in=undone)
    accepted = [change for change in changes if change.decision == "approved"]
    if len(accepted) < len(changes):
        stages.add(Stage.TO_REVIEW)
    return stages | _accepted_at(accepted)


def _accepted_at(proposals):
    """The stages where accepted changes wait: a person's work or the update's."""
    updates = updates_on()
    return {
        Stage.TO_ENTER_BY_HAND
        if by_hand(proposal, updates_on=updates)
        else Stage.READY_TO_UPDATE
        for proposal in proposals
    }


def _made_again(resolution):
    """Whether ``resolution`` marked a change Entered by hand again (#1737).

    Refresh checks exist only at a final change's versions, so a mark made
    at a version some check was made at was made over Entered incorrectly.
    Read from the recorded row, so a replayed first mark (its change is
    entered by now) is not worded "again".
    """
    return RefreshCheck.objects.filter(
        proposal_id=resolution.proposal_id, item_version=resolution.expected_version
    ).exists()


def _correction(resolution):
    """The ``Remark`` a New Member's Member DUID correction (#1773) is worded
    by (Correct, or Add over a mark that named none), or None.

    A first mark never follows an ``entered`` resolution at the version
    before it; only a mark made again does, and a New Member is never
    Entered incorrectly, so for one that is the correction. Read from the
    recorded rows, so a replay is worded alike.
    """
    if resolution.member_duid is None:
        return None
    earlier = list(
        ProposalResolution.objects.filter(
            proposal_id=resolution.proposal_id,
            expected_version=resolution.expected_version - 1,
            action="entered",
            proposal__entity_kind="proposed_member",
            proposal__field="new_member",
        ).values_list("member_duid", flat=True)[:1]
    )
    if not earlier:
        return None
    (earlier,) = earlier
    return ADD_MEMBER_ID if earlier is None else CORRECT_MEMBER_ID


class CensusDecisions:
    """The census stream's worklist decisions, one campaign's (``DecisionService``).

    ``decide`` checks that every chosen change is one this campaign may
    review now, the Family's or one the parish added (``open_answers``: live
    ones, or the current Testing rehearsal's; otherwise it is denied, as an unknown one
    is), records the decision through ``census_review.decide_census_changes``
    and ``census_additions`` all or none, and returns the notice the page
    shows. Add records a new addition (``census_additions.
    add_census_change``). A change someone else changed first is
    ``StaleDecision``, named when the service knows which.
    """

    def __init__(self, store, campaign_id):
        self.store = store
        self.campaign_id = campaign_id

    @staticmethod
    def _split(versions):
        """The chosen items as (proposals, additions), each id to version."""
        proposals, additions = {}, {}
        for key, version in versions.items():
            if key.startswith(ADDED_PREFIX):
                additions[UUID(key.removeprefix(ADDED_PREFIX))] = version
            else:
                proposals[UUID(key)] = version
        return proposals, additions

    def _additions(self, ids):
        """The chosen additions, by id, each this campaign's; and their latest steps.

        The latest steps map an addition id to its latest
        ``CensusAdditionResolution``, absent before any step.
        """
        found = {
            addition.pk: addition
            for addition in CensusAddition.objects.select_related("family").filter(
                additions_open(),
                pk__in=list(ids),
                family__campaign_id=self.campaign_id,
            )
        }
        if len(found) != len(ids):
            raise PermissionError("A census change is unavailable.")
        latest = {}
        for step in CensusAdditionResolution.objects.filter(
            addition_id__in=list(ids)
        ).order_by("addition_id", "sequence"):
            latest[step.addition_id] = step
        return found, latest

    def _proposals(self, ids):
        """The chosen changes, by id, each one this campaign may review now
        (live, or the current Testing rehearsal's: ``open_answers``)."""
        found = {
            proposal.pk: proposal
            for proposal in ProposedChange.objects.select_related("submission__family")
            .filter(
                answers_open("submission__"),
                pk__in=list(ids),
                submission__campaign_id=self.campaign_id,
            )
            .exclude(handling="report-only")
        }
        if len(found) != len(ids):
            raise PermissionError("A census change is unavailable.")
        return found

    @staticmethod
    def _roles(principal):
        """The reader's census roles: Staff, and an Administrator's too."""
        return frozenset(
            role
            for role, capability in (
                ("staff", Capability.MANUAL_CENSUS),
                ("administrator", Capability.PUBLISH_CENSUS),
            )
            if allows(principal, capability)
        )

    def _offered(
        self, principal, action, versions, proposals, added, seen, *, bulk=False
    ):
        """Refuse an action a chosen change's stage does not offer this reader.

        The services and their guards allow some decisions the worklist does
        not offer (Entered by hand on a Conflict, which is accepted first;
        Accept on an Ignored change, which goes back to review first), so the
        page's own offer (``pipeline.allowed_actions``) is checked here, as
        the ``DecisionService`` contract asks. A change whose version moved
        since the page was drawn is left to the service, which answers with
        the stale notice rather than a refusal. One at another stage than the
        page showed is answered with that notice here (``BulkStale``, #4406):
        ``seen`` maps an id to that stage, and has none from a page or command
        that sent none. So is a final change that a later response replaced: it
        is history, whose row offers nothing any more. ``added`` maps the
        chosen additions to their states, of those at the version the page
        showed, which offer only
        their own later steps (``pipeline.census_addition_actions``: Withdraw,
        and Not entered yet on an entered one, #2041). A New
        Member Entered by hand also offers Entered by hand again, one row at a
        time, to correct its ParishSoft Member DUID
        (``census_resolution.member_correctable``, #1773).
        """
        roles = self._roles(principal)
        # A final change is placed by its latest refresh check at its
        # current version (#1689, #1737). A change a later response replaced
        # is placed so too here; its fixes are refused by the service
        # (``refresh_checks.replaced``), as the page offers none.
        final = {
            pk: proposal
            for pk, proposal in proposals.items()
            if proposal.execution in FINAL_EXECUTIONS
        }
        checks = check_states(
            proposals=list(final),
            versions={str(pk): proposal.version for pk, proposal in final.items()},
        )
        updates = updates_on()
        stages = {
            pk: (
                census_placement(
                    decision=proposal.decision,
                    execution=proposal.execution,
                    handling=proposal.handling,
                    entity_kind=proposal.entity_kind,
                    admin_value_set=proposal.admin_value_set,
                    updates_on=updates,
                    check=checks[str(pk)].outcome if str(pk) in checks else None,
                ).stage,
                by_hand(proposal, updates_on=updates),
                proposal,
            )
            for pk, proposal in proposals.items()
            if proposal.version == versions[pk]
        }
        now = {pk: stage for pk, (stage, *_) in stages.items()} | {
            pk: census_addition_placement(state).stage for pk, state in added.items()
        }
        moved = [
            pk
            for pk, stage in now.items()
            if pk in seen
            and (seen[pk] != stage or (pk in final and replaced(final[pk])))
        ]
        if moved:
            raise BulkStale(moved)
        for stage, manual, proposal in stages.values():
            offered = allowed_actions(Stream.CENSUS, stage, roles, by_hand=manual)
            correction = (
                proposal is not None
                and action is Action.ENTERED_BY_HAND
                and Action.ENTERED_BY_HAND in role_actions(Stream.CENSUS, roles)
                and stage is Stage.ENTERED_BY_HAND
                and not bulk
                and member_correctable(proposal)
            )
            if action not in offered and not correction:
                raise ValueError("This census change does not offer that action now.")
        for pk, state in added.items():
            offered = allowed_actions(
                Stream.CENSUS,
                now[pk],
                roles,
                offers=census_addition_actions(state),
            )
            if action not in offered:
                raise ValueError("This census change does not offer that action now.")

    @staticmethod
    def _stale(error, decision, proposals, additions):
        """The notice of a ``BulkStale``: it names the first change it is about."""
        first = (error.marked or error.stale)[0]
        return StaleDecision(
            addition_name(additions[first])
            if first in additions
            else notice_name(proposals[first]),
            because=TYPED_TWICE if error.marked else None,
            count=len(error.marked) or 1,
            left=len(error.stale) < len(decision.versions),
        )

    def _add(self, principal, decision):
        """Record a parish-added change (#1710); the notice the page shows."""
        if decision.versions:
            raise ValueError("Add names no item.")
        if not may_add(Stream.CENSUS, self._roles(principal)):
            raise PermissionError("Census Add is unavailable.")
        add = parse_add(decision.fields)
        addition, created = add_census_change(
            self.store,
            principal.identity,
            self.campaign_id,
            add,
            note=decision.note,
            request_key=decision.key,
        )
        name = addition_name(addition)
        return f"{name} added." if created else f"{name} was already added."

    def decide(self, principal, decision):
        """Record ``decision`` for ``principal``; the notice the page shows.

        Add records a new addition. Any other decision may cover proposals
        and additions together (a bulk Entered by hand or Back to review):
        each is recorded by its own service in one work transaction, all or
        none. An addition takes only Entered by hand, Withdraw and Back to
        review (Not entered yet), which undoes an entered one's mark
        (#2041); accepting a Family's change withdraws its field's open
        addition in the same transaction (``census_review.
        withdraw_open_additions``).
        """
        if decision.action is Action.ADD:
            return self._add(principal, decision)
        proposal_ids, addition_ids = self._split(decision.versions)
        proposals = self._proposals(proposal_ids)
        additions, latest = self._additions(addition_ids)
        seen_proposals, seen_additions = self._split(decision.seen)
        try:
            self._offered(
                principal,
                decision.action,
                proposal_ids,
                proposals,
                {
                    pk: addition_state(latest.get(pk))
                    for pk in additions
                    if addition_ids[pk] == addition_version(latest.get(pk))
                },
                seen_proposals | seen_additions,
                bulk=decision.bulk,
            )
        except BulkStale as error:
            # The rows sent with them that are at another version count too, and
            # what somebody marked is said first (#4358), as below.
            error.stale += [
                pk for pk, row in proposals.items() if row.version != proposal_ids[pk]
            ]
            error.stale += [
                pk
                for pk in additions
                if addition_version(latest.get(pk)) != addition_ids[pk]
            ]
            error.marked += [
                pk
                for pk in error.stale
                if (
                    typed_twice(proposals[pk], decision.action.value, proposal_ids[pk])
                    if pk in proposals
                    else decision.action is Action.ENTERED_BY_HAND
                    and addition_state(latest.get(pk)) == "entered"
                )
            ]
            raise self._stale(error, decision, proposals, additions) from None
        value = member = None
        if decision.action is Action.EDIT:
            if additions or len(proposals) != 1:
                raise ValueError("An edit names one Family's change.")
            (proposal,) = proposals.values()
            value = _value(decision.fields, proposal.field)
        elif decision.action is Action.ENTERED_BY_HAND and decision.fields:
            # A New Member's own Entered by hand dialog sends the ParishSoft
            # Member DUID, blank or not (#1749); the service checks it.
            if (
                set(decision.fields) != {MEMBER_FIELD}
                or len(decision.fields[MEMBER_FIELD]) != 1
            ):
                raise ValueError("A Member DUID is sent once.")
            (member,) = decision.fields[MEMBER_FIELD]
        elif decision.fields:
            raise ValueError("Only Edit sends a value.")
        if additions and decision.action not in ADDITION_STEPS:
            raise ValueError("An added change takes no such decision.")
        try:
            with work_transaction():
                recorded = []
                if proposals:
                    try:
                        recorded += decide_census_changes(
                            self.store,
                            principal.identity,
                            decision.action.value,
                            proposal_ids,
                            note=decision.note,
                            request_key=decision.key,
                            bulk=decision.bulk,
                            value=value,
                            member=member,
                        )
                    except BulkStale as error:
                        # The additions sent with them count too (#4358).
                        if additions:
                            added = stale_additions(
                                additions.values(),
                                addition_ids,
                                ADDITION_STEPS[decision.action],
                            )
                            error.stale += added.stale
                            error.marked += added.marked
                        raise
                if additions:
                    recorded += resolve_census_additions(
                        self.store,
                        principal.identity,
                        self.campaign_id,
                        addition_ids,
                        ADDITION_STEPS[decision.action],
                        note=decision.note,
                        request_key=decision.key,
                        bulk=decision.bulk,
                    )
        except ReopenCovered:
            # Checked under the work order, so no Add slips in between; the
            # page withholds the icon, but a page drawn before the Add, or
            # the bulk bar, still posts it (#1710). An Entered by hand
            # addition made after the change covers it too (#2008).
            raise AddRefusal(
                "reopen_added",
                "A change the parish added for this field is still open, or was "
                "entered by hand after this change, so this change cannot go back "
                "to review.",
                field_ids=("bulk_note" if decision.bulk else "note",),
                fix="Withdraw the added change first, then send this one back.",
            ) from None
        except ReopenOverOpen:
            # An entered addition reopened while another open change of its
            # field exists (one added or answered after it was entered,
            # #1840): the field never has two open changes.
            raise AddRefusal(
                "reopen_open_change",
                "This field has another open change now, so this added change "
                "cannot be marked not entered yet or withdrawn.",
                field_ids=("bulk_note" if decision.bulk else "note",),
                fix="Decide or withdraw the other change first, then try again.",
            ) from None
        except NoteRequired:
            # The page's dialog requires the note too; a post without one
            # (an older page, a script) is refused in plain words at it.
            # Not entered yet or Withdraw of an entered addition needs one
            # too (#2041), named as the page names the action.
            again = (
                WORDS[Action.WITHDRAW].button
                if decision.action is Action.WITHDRAW
                else NOT_ENTERED
                if additions and not proposals
                else WORDS[Action.BACK_TO_REVIEW].button
            )
            raise AddRefusal(
                "note_required",
                "Undoing a mark or update already made needs a note saying why.",
                field_ids=("bulk_note" if decision.bulk else "note",),
                fix=f"Write a note, then choose {again} again.",
            ) from None
        except BulkStale as error:
            raise self._stale(error, decision, proposals, additions) from None
        except IntegrityError as error:
            # A racing write normally surfaces as a stale version, under the
            # row lock. Only the expected race (a second decision of the same
            # version: a unique violation) becomes the stale notice. Any other
            # refusal (a guard or audit mismatch) is logged and fails the
            # request, so a future bug is never hidden behind the race wording.
            if getattr(error.__cause__, "sqlstate", None) == UNIQUE_VIOLATION:
                raise StaleDecision() from None
            emit_failure(error, event=Event.TASK_FAILED)
            raise
        words = WORDS[decision.action].done
        if decision.action is Action.EDIT and not recorded[0].admin_value_set:
            words = EDIT_MATCHED
        if decision.action in (Action.ACCEPT, Action.EDIT):
            words = accepted_words(words, _accepted_at(proposals.values()))
        elif decision.action is Action.BACK_TO_REVIEW:
            words = back_words(_gone_back(recorded)).done
        if len(recorded) > 1:
            return f"{len(recorded):,} changes {words}"
        if additions:
            (addition,) = additions.values()
            if decision.action is Action.BACK_TO_REVIEW:
                words = NOT_ENTERED_DONE
            return f"{addition_name(addition)} {words}"
        (proposal,) = proposals.values()
        correction = (
            _correction(recorded[0])
            if decision.action is Action.ENTERED_BY_HAND
            else None
        )
        if correction is not None:
            # A New Member's Member DUID corrected or added (#1773), also on a
            # replay.
            return f"{notice_name(proposal)} {correction.done}"
        if decision.action in INCORRECT_WORDS and _made_again(recorded[0]):
            # Entered incorrectly's mark made again (#1737), worded as its
            # icon was, also when the answer is a replay.
            words = INCORRECT_WORDS[decision.action].done
        return f"{notice_name(proposal)} {words}"
