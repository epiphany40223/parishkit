"""The shared review worklist: one table every stream's review page uses.

The [review pipeline](docs/specs/stewardship/review-pipeline/spec.md#review-worklist)
gives every Family-submitted stream one review page:
``components/review-worklist.html`` draws it from what ``build`` returns
here, on top of the shared Admin table, ``table-selection.html`` and the
confirmation dialog. This module decides, for one reader, what each row
offers; ``parishkit.stewardship.pipeline`` holds the words, the stages and
the role-action table, so nothing here restates them.

- ``build`` turns a stream's rows (each with its ``Placement``) into the
  template's ``worklist``: the row icons (offered or selected), the
  selection boxes and their kinds, the bulk buttons, Add and the Stage
  filter's choices.
- ``read_decision`` parses the POST a row icon, the bulk bar or Add sends,
  the one contract every stream's view and ``pk-admin`` share (#463).
- ``DecisionService`` is the interface each stream's decisions implement;
  ``record`` calls it and words a race as the page's notice.

What a reader is offered never decides what is allowed: each stream's
service and its database guards refuse an action the reader may not take.
"""

import re
from dataclasses import dataclass, field, replace
from typing import Protocol
from urllib.parse import urlencode
from uuid import UUID, uuid4

from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.pipeline import (
    TERMINAL_STAGES,
    TERMS,
    Action,
    Decision,
    Stage,
    Stream,
    allowed_actions,
    may_add,
    role_actions,
    stage_actions,
    undo_needs_note,
    undo_stage,
)
from parishkit.stewardship.web.contracts import ErrorCode
from parishkit.stewardship.web.refusals import Refusal

# The row actions in their one order, so an action keeps its place from row
# to row (UX conventions, "Row actions and confirmation"); ``pk-admin`` lists
# them so too. A row never draws a Back to review icon of its own: its
# pressed icon is the undo (UX conventions, "Decision toggles", #2131), so
# ``row_icons`` skips it; ``pk-admin`` and the bulk bar keep it.
ROW_ORDER = (
    Action.ACCEPT,
    Action.EDIT,
    Action.IGNORE,
    Action.BACK_TO_REVIEW,
    Action.WITHDRAW,
    Action.ENTERED_BY_HAND,
    Action.HANDLED,
)
# The bulk bar's decisions. Edit and Add are one item at a time (spec,
# "Bulk actions"); starting an update is the update page's, not a row's.
BULK = (
    Action.ACCEPT,
    Action.IGNORE,
    Action.BACK_TO_REVIEW,
    Action.WITHDRAW,
    Action.ENTERED_BY_HAND,
    Action.HANDLED,
)
# Most items one bulk decision covers; the page offers the bulk bar only
# while it shows at most this many rows.
MAX_BULK = 100
MAX_NOTE = 2000


@dataclass(frozen=True, slots=True)
class Words:
    """How one action is worded: its icon, its button and its dialog.

    ``label`` names a row's icon ("Accept {name}") and ``button`` the bulk
    bar's; ``selected`` is the tooltip of the icon drawn selected (None
    for an action that records no state, which is never drawn so). Every
    icon tooltip is one short phrase with no full stop (UX conventions,
    "Row actions and confirmation"), as the portal's other icons are.
    ``done`` is what a dialog announces when the answer carries no notice.
    ``word`` is a toggle's shorter word, where the bulk bar's
    would widen a review table (``_icon``); the label still holds it.
    """

    icon: str
    button: str
    label: str
    title_one: str
    title_many: str
    done: str
    selected: str | None
    word: str | None = None


WORDS = {
    Action.ACCEPT: Words(
        "entered",
        "Accept",
        "Accept {name}",
        "Accept {name}?",
        "Accept {count} {items}?",
        "accepted.",
        "Accepted",
    ),
    Action.EDIT: Words(
        "edit",
        "Edit",
        "Edit {name}",
        "Edit {name}",
        "",
        "accepted (edited).",
        # Edit is Accept with a value: an edited item's Accept is drawn
        # selected (spec, "Selected-state icons"), so Edit is no toggle.
        None,
    ),
    Action.IGNORE: Words(
        "ignore",
        "Ignore",
        "Ignore {name}",
        "Ignore {name}?",
        "Ignore {count} {items}?",
        "ignored.",
        "Ignored",
    ),
    Action.BACK_TO_REVIEW: Words(
        "clear",
        "Back to review",
        "Send {name} back to review",
        "Send {name} back to review?",
        "Send {count} {items} back to review?",
        "sent back to review.",
        None,
    ),
    # Only a census change the parish added offers it (#2041), which the
    # census worklist words with the field and the Member.
    Action.WITHDRAW: Words(
        "remove",
        "Withdraw",
        "Withdraw {name}",
        "Withdraw {name}?",
        "Withdraw {count} {items}?",
        "withdrawn.",
        None,
    ),
    Action.ENTERED_BY_HAND: Words(
        "entered_box",
        "Entered by hand",
        "Mark {name} entered by hand",
        "Mark {name} entered by hand?",
        "Mark {count} {items} entered by hand?",
        "marked entered by hand.",
        "Entered by hand",
        word="Entered",
    ),
    Action.HANDLED: Words(
        "entered_box",
        "Handled",
        "Mark {name} handled",
        "Mark {name} handled?",
        "Mark {count} {items} handled?",
        "marked handled.",
        "Handled",
    ),
}

# Entered incorrectly's two fixes (#1737), worded for that stage: the mark is
# made again once ParishSoft is corrected. Back to review keeps its words;
# its dialog says what follows (``INCORRECT_BODIES``).
INCORRECT_WORDS = {
    Action.ENTERED_BY_HAND: replace(
        WORDS[Action.ENTERED_BY_HAND],
        label="Mark {name} entered by hand again",
        title_one="Mark {name} entered by hand again?",
        done="marked entered by hand again.",
    ),
}

# The status look a selected decision takes, as a status-* class beside
# is-selected: an accepted decision or a mark in force is the Working look,
# Ignored (nothing carried forward) the neutral one. A decision button draws
# the two (.decision-button.is-selected and its .status-unknown, in
# stewardship-parts.css).
SELECTED_LOOK = {
    Action.ACCEPT: "working",
    Action.IGNORE: "unknown",
    Action.ENTERED_BY_HAND: "working",
    Action.HANDLED: "working",
}
# The decision each decision icon shows in force. Edit is Accept with a
# value and an Added item starts Accepted (spec, "Reviewed stage"), so both
# select Accept; the Stage column's decision word tells them apart.
DECISION_ICON = {
    Decision.ACCEPTED: Action.ACCEPT,
    Decision.ADDED: Action.ACCEPT,
    Decision.ACCEPTED_EDITED: Action.ACCEPT,
    Decision.IGNORED: Action.IGNORE,
}
# The mark each terminal stage that has one shows in force.
MARK_ICON = {
    Stage.ENTERED_BY_HAND: Action.ENTERED_BY_HAND,
    Stage.HANDLED: Action.HANDLED,
}
# A stage's status look in the Stage column (UX conventions, "Status
# indicators": a needs-correction status takes the Error look). Every other
# stage is a plain badge.
STAGE_LOOK = {Stage.ENTERED_INCORRECTLY: "error"}
NOT_SEEN = "not_seen"
# A Confirmed pledge whose amount in ParishSoft is another one now (#4459).
AMOUNT_CHANGED = "amount_changed"
# The Stage choices that are flags, not stages: their items are counted under
# their own stage too.
FLAGS = {
    NOT_SEEN: TERMS["not_seen"],
    AMOUNT_CHANGED: "Confirmed, amount changed",
}
# The line an Ignored item gains when a refresh finds ParishSoft holding the
# Family's answer (refresh rule 1, #1689): the reviewer's note, never a
# change of stage. A pledge has its own words here and below (#4030).
NOW_MATCHES = "ParishSoft now matches the Family's answer."
# The line an item before its step gains when ParishSoft already holds its
# value (refresh rule 1, strict phase order, #1890): the item keeps its
# stage, so the reviewer can Accept quickly and Staff know there is nothing
# to type. A pledge, whose amount alone is compared, has its own words
# (``pledge_review_views.held_words``, #4030).
ALREADY_HELD = "ParishSoft already holds this value."
# A response at or after the campaign's end (#2294): what the Late chip beside
# a row's Submitted time says in full, and the Timeline and the files too.
LATE = _("Late: after the campaign closed")
EVERY_STAGE = "all"
# Why an item that withholds its undo cannot be changed on its row.
KEPT_REASON = "it can no longer be changed here"


# What a row's dialog says about each action. Choosing a decision's icon
# again undoes it, and a mark or other terminal step after it (spec,
# "Undoing a terminal stage", #1840; UX conventions, "Decision toggles",
# #2131): nothing is final. The mark is named by its row's button, "Entered"
# (``Words.word``): "Entered by hand" is also a Stage (#4343).
DECIDE_BODY = "Record this decision. Choose the same button again to undo it."
BODIES = {
    Action.ENTERED_BY_HAND: (
        "Record that you typed this into ParishSoft. Check ParishSoft first; "
        "choose Entered again to undo the mark."
    ),
    Action.HANDLED: "Record that this was handled. Choose Handled again to undo it.",
    Action.WITHDRAW: (
        "The item is withdrawn: nothing is entered in ParishSoft, and it moves "
        "to History."
    ),
    Action.BACK_TO_REVIEW: (
        "A decided item goes back to To review, to be decided again; a marked, "
        "handled, updated or confirmed one goes back to the stage before that "
        "step, with its decision kept. Undoing an update writes nothing to "
        "ParishSoft."
    ),
}
# What an Entered incorrectly row's Entered by hand again says (#1737). Its
# Back to review is a terminal undo (#1840), worded by ``undo_body``.
INCORRECT_BODIES = {
    Action.ENTERED_BY_HAND: (
        "Record that you corrected this in ParishSoft. Check ParishSoft first: "
        "the next refresh checks it again."
    ),
}
# What Back to review on an Ignored item says: its note is optional (#1889).
REOPEN_BODY = "The ignored item goes back to To review, to be decided again."
# What Back to review on a terminal stage says (#1840): which step it undoes
# and where the item goes. An undo back to Ready to update (Updated in
# ParishSoft, or a census change Confirmed or Already in ParishSoft that the
# update run carries) changes this portal only, which the dialog must say.
UNDO_BODY = "{step} is undone: the item goes back to {stage}{kept}. Say why."
UNDO_KEPT = ", with its decision kept"
UNDO_PORTAL_ONLY = (
    " Nothing is written to ParishSoft: only this portal's record changes, and "
    "a later update reads ParishSoft again first."
)
# The same after an update while the update is off (#3713): the change goes back
# to To enter by hand, and no later update is coming.
UNDO_UPDATED = " Nothing is written to ParishSoft: only this portal's record changes."
# What the reviewed Family form (#1705) shows a Family that signs in again,
# said in the dialogs whose decision it shows: Ignore on an item whose
# ParishSoft value the form shows (``shown_baseline`` rows), and Add.
IGNORE_SEEN = "The Family will see ParishSoft's value the next time it signs in."
ADD_BODY = (
    "Add a change the Family did not ask for. It starts Accepted, shown as "
    "Added by the parish."
)
# The choice of an action whose note is required (a terminal step's undo,
# #1840): the dialog's note is required while it holds (ui-v1.js
# data-required-when).
REOPEN = "reopen"
# The choice of an action whose decision records no note (a Ministry roster
# tick has none): its dialog hides the note (ui-v1.js data-note-field), and
# the stream's service refuses one (``build``'s ``silent``).
NO_NOTE = "no_note"
# What every bulk action says of several rows before it is chosen: a refused
# one records none of them (``not_recorded``, #4299).
ALL_OR_NONE = "If someone else changed one of them first, nothing is recorded."
BULK_BODY = f"Each item is recorded as its own button would record it. {ALL_OR_NONE}"
# What a bulk action says instead of ``BODIES``'s words, which are for one
# item, when several rows are ticked (#3759). The bar's own button is no
# toggle (its Back to review undoes several marks), so these words name each
# row's own button. Accept and Ignore say ``BULK_BODY`` of one or several.
BULK_MANY_BODIES = {
    action: f"{words} {ALL_OR_NONE}"
    for action, words in {
        Action.ENTERED_BY_HAND: (
            "Record that you typed them into ParishSoft. Check ParishSoft first; "
            "choose Entered again on a row to undo its mark."
        ),
        Action.HANDLED: (
            "Record that these were handled. Choose Handled again on a row to "
            "undo its mark."
        ),
        Action.WITHDRAW: (
            "The items are withdrawn: nothing is entered in ParishSoft, and they "
            "move to History."
        ),
        Action.BACK_TO_REVIEW: BODIES[Action.BACK_TO_REVIEW],
    }.items()
}


def words_for(action, stage):
    """How ``action`` is worded on an item at ``stage``: its own words, or
    Entered incorrectly's for the mark made again there (#1737)."""
    if stage is Stage.ENTERED_INCORRECTLY:
        return INCORRECT_WORDS.get(action, WORDS[action])
    return WORDS[action]


def back_words(stages):
    """Back to review's words where it sends its items to ``stages`` (#4447).

    Undoing a decision sends an item back to review; undoing a terminal step
    only to the stage before it (``pipeline.undo_stage``), which the dialog's
    title and the notice then name instead. Items that go to different stages
    each go back one step. The bulk bar's button stays "Back to review".
    """
    words, stages = WORDS[Action.BACK_TO_REVIEW], set(stages)
    if stages <= {Stage.TO_REVIEW}:
        return words
    where = f"to {stages.pop().label}" if len(stages) == 1 else "one step"
    return replace(
        words,
        label=f"Send {{name}} back {where}",
        title_one=f"Send {{name}} back {where}?",
        title_many=f"Send {{count}} {{items}} back {where}?",
        done=f"sent back {where}.",
    )


def accepted_words(done, stages):
    """Accept's or Edit's ``done`` words, then the stages it sent its items to.

    The rows leave the Stage list they were on, and an accepted item still has
    to be typed, sent or handled, so the notice says where that work waits:
    "accepted. Now at To enter by hand." (#4460). ``stages`` are the recorded
    items' own, named in the pipeline's order when they differ.
    """
    stages = set(stages)
    where = " or ".join(stage.label for stage in Stage if stage in stages)
    return f"{done} Now at {where}." if where else done


def selected_actions(placement):
    """The icons drawn selected for an item: its decision and mark in force.

    A Conflict's held decision is not in force (``Placement.held_decision``),
    so it selects nothing; neither does Entered incorrectly's old mark,
    which must be made again.
    """
    chosen = set()
    if placement.decision in DECISION_ICON:
        chosen.add(DECISION_ICON[placement.decision])
    if placement.stage in MARK_ICON:
        chosen.add(MARK_ICON[placement.stage])
    return chosen


def undo_body(stream, placement, *, by_hand=False):
    """What Back to review's dialog says on a terminal stage (#1840).

    It names the step undone and the stage the item returns to
    (``pipeline.undo_stage``), and, whenever it returns to Ready to update
    (Updated in ParishSoft, or a census change Confirmed or Already in
    ParishSoft that the update run carries), that nothing is written to
    ParishSoft. An undone update says so wherever it returns to.
    """
    stage = undo_stage(stream, placement, by_hand=by_hand)
    body = UNDO_BODY.format(
        step=placement.stage.label,
        stage=stage.label,
        kept=UNDO_KEPT if stage is not Stage.TO_REVIEW else "",
    )
    if stage is Stage.READY_TO_UPDATE:
        body += UNDO_PORTAL_ONLY
    elif placement.stage is Stage.UPDATED:
        body += UNDO_UPDATED
    return body


# What a pressed Accept says on a Confirmed item no decision was behind
# (ParishSoft already held the change, or a refresh found the Ministry
# request on the roster): the outcome Accept would have reached (#2131).
ALREADY_IN_PARISHSOFT = "Already in ParishSoft"


def _state(action, placement):
    """The state a selected icon shows: Accept names the decision exactly
    (Accepted, Accepted (edited), Added by the parish), or, with no
    decision behind a step, the step's own outcome."""
    if action is Action.ACCEPT and placement.decision is not None:
        return placement.decision.label
    if action is Action.ACCEPT and placement.stage is Stage.CONFIRMED:
        return ALREADY_IN_PARISHSOFT
    if action is Action.ACCEPT and placement.stage is not Stage.TO_REVIEW:
        return placement.stage.label
    return WORDS[action].selected


def undo_phrase(stream, placement, name, *, by_hand=False):
    """What choosing the pressed undo icon does, as its tooltip says it.

    Before a terminal step it sends the item back to review; on a terminal
    stage it undoes only that step (``pipeline.undo_stage``), so the phrase
    names the step.
    """
    if undo_stage(stream, placement, by_hand=by_hand) is Stage.TO_REVIEW:
        return f"select to send {name} back to review"
    return f"select to undo {placement.stage.label} for {name}"


def _unavailable_reason(action, placement, *, undo, kept=False):
    """Why an icon the row draws cannot be chosen now (UX conventions,
    "Decision toggles"): one short phrase, after the icon's own name.

    The stage machine decides it: a mark waits for an accepted decision, and
    a decision already made is changed only through its pressed icon (the
    undo). With no undo on the row, the item can no longer be changed here
    (``kept``: the item withholds its undo, as a census change an open
    addition covers does) or, on a terminal stage, only Staff and
    Administrators may undo it.
    """
    stage = placement.stage
    if stage is Stage.UPDATING:
        return "an update is running"
    if kept and not undo:
        return KEPT_REASON
    if stage in TERMINAL_STAGES and not undo:
        return "only Staff and Administrators can change it now"
    if action in (Action.ENTERED_BY_HAND, Action.HANDLED) and placement.decision in (
        None,
        Decision.IGNORED,
    ):
        return "accept it first"
    if stage in TERMINAL_STAGES:
        return f"undo {stage.label} first"
    return "send it back to review first"


def _drawn_actions(
    stream, placement, allowed, offered, selected, withheld, offers, by_hand
):
    """The decision icons one row draws, offered now or not (#2131).

    A row keeps the same icons whatever its stage, so none appears or
    disappears when a decision is made (UX conventions, "Decision
    toggles"): every action some stage of a Family's item offers and the
    reader's role allows, less those this item can never take
    (``withheld``). A census change the update run carries never takes
    Entered by hand. An item with its own actions (``offers``, a census
    addition, whose states offer the same icons) and an item in History
    draw only what they offer and what is in force.
    """
    if offers is not None or placement.stage is Stage.HISTORY:
        return offered | selected
    ever = frozenset().union(*(stage_actions(stream, stage) for stage in Stage))
    drawn = (ever & allowed) - withheld
    if Stream(stream) is Stream.CENSUS and not by_hand:
        drawn -= {Action.ENTERED_BY_HAND}
    return drawn | offered | selected


def row_icons(
    stream,
    placement,
    roles,
    *,
    name,
    leads=False,
    by_hand=False,
    withheld=(),
    offers=None,
):
    """One row's decision toggles for one reader, in ``ROW_ORDER`` (#2131).

    The row draws the same icons at every stage (``_drawn_actions``). Each
    is offered (``active``: it opens its dialog, ``aria-pressed`` false for
    an action that records a state), selected (the decision or mark in
    force: filled and ``aria-pressed`` true) or unavailable, with its
    tooltip saying why (``_unavailable_reason``). There is no separate Back
    to review icon: the latest state in force (the mark when a decision and
    a mark are both in force) is the undo, so choosing it again opens Back
    to review's own dialog (``undo`` true; ``_decorate`` words it), and an
    earlier selected icon waits for that undo. An item whose step had no
    decision behind it (a change ParishSoft already held, a Ministry
    request a refresh confirmed) draws Accept pressed as its undo, the
    outcome Accept would have reached ("Already in ParishSoft"). An action
    the reader's role does not allow is left out, selected or not (UX
    conventions, "By role"); so are ``withheld`` actions, which this one
    item cannot take whatever its stage (a census field no value can be
    typed for has no Edit), as the stream's service refuses them.
    ``offers`` are an item's own actions in place of its stage's (a census
    addition's, #2041).
    """
    withheld = frozenset(Action(action) for action in withheld)
    offered = (
        allowed_actions(
            stream, placement.stage, roles, leads=leads, by_hand=by_hand, offers=offers
        )
        - withheld
    )
    allowed = role_actions(stream, roles, leads=leads)
    selected = selected_actions(placement) & allowed
    undo = Action.BACK_TO_REVIEW in offered
    kept = Action.BACK_TO_REVIEW in withheld
    drawn = _drawn_actions(
        stream, placement, allowed, offered, selected, withheld, offers, by_hand
    )
    # The undo is the last state in force in ROW_ORDER: a mark after its
    # decision, since Back to review undoes the latest step.
    target = (
        next((a for a in reversed(ROW_ORDER) if a in selected), None) if undo else None
    )
    if undo and target is None and Action.ACCEPT in drawn:
        # Nothing in force to press: Accept stands for the step that had
        # no decision behind it, so the row keeps its icons (no layout
        # shift) and still has its undo.
        target = Action.ACCEPT
        selected = selected | {target}
    icons = []
    for action in ROW_ORDER:
        if action is Action.BACK_TO_REVIEW:
            continue
        if action not in drawn:
            continue
        on = action in selected
        if on and action is target:
            title = f"{_state(action, placement)}; " + undo_phrase(
                stream, placement, name, by_hand=by_hand
            )
        elif on and target is not None:
            title = (
                f"{_state(action, placement)}; undo {_state(target, placement)} first"
            )
        elif on:
            title = _state(action, placement)
            if kept or placement.stage in (*TERMINAL_STAGES, Stage.UPDATING):
                title += "; " + _unavailable_reason(
                    action, placement, undo=undo, kept=kept
                )
        elif action in offered:
            title = None
        else:
            title = (
                words_for(action, placement.stage).label.format(name=name)
                + "; "
                + _unavailable_reason(action, placement, undo=undo, kept=kept)
            )
        icons.append(
            _icon(
                action,
                placement,
                name,
                active=(on and action is target) or (not on and action in offered),
                on=on,
                title=title,
            )
        )
    return icons


def _icon(action, placement, name, *, active, on=False, title=None):
    """One decision icon's drawing: its glyph, name, tooltip and state.

    ``title`` is its accessible name and tooltip alike (one phrase, no
    full stop, R38 finding 5); None names it by its own label. A selected
    icon is filled with its state's status look; ``undo`` marks the pressed
    icon that opens Back to review. Back to review records no state, so its
    own icon (``action`` BACK_TO_REVIEW) is no toggle.
    """
    words = words_for(action, placement.stage)
    title = title or words.label.format(name=name)
    selected = f" is-selected status-{SELECTED_LOOK[action]}" if on else ""
    text = words.word or words.button
    return {
        "action": action.value,
        "icon": words.icon,
        "label": title,
        "title": title,
        "selected": on,
        "active": active,
        "undo": on and active,
        # Drawn labelled (Stewardship UI spec, "Exceptions": UI-R-032), its
        # icon beside its word, in the family's small button; the word never
        # changes with its state, so a decision changes only colours
        # (UI-R-011).
        "css": f"decision-button button-small{selected}",
        "text": text,
        # Where focus returns once the decision is redrawn: an Edit is
        # shown as its Accept drawn selected; a pressed icon's undo
        # returns to the same icon, now drawn unpressed.
        "focus": Action.ACCEPT.value if action is Action.EDIT else action.value,
        "pressed": on if words.selected else None,
    }


def labelled_name(icon):
    """A decision toggle's accessible name: its own name, which holds its
    word (WCAG 2.5.3, label in name), or, where that name lacks the word
    ("Already in ParishSoft; …", "Added by the parish; …"), the word and
    then the name. Worked out as the toggle is drawn, so a stream's later
    rewrite of the name (an unavailable reason) is kept."""
    word, label = icon["text"], icon["label"]
    if re.search(rf"\b{re.escape(word)}", label, flags=re.IGNORECASE):
        return label
    return f"{word}: {label}"


def bulk_buttons(stream, roles, *, items="items", silent=frozenset(), back=()):
    """The bulk bar's buttons this reader may use on ``stream``.

    Each is available only while every ticked row offers its action
    (ui-v1.js wireSelection: its value is the kind each row's box lists).
    A Ministry leader's actions count here as on a Ministry they lead; a
    row on another Ministry offers them nothing, so its box lists no kind.
    ``silent`` actions record no note, so their dialog shows none. ``back`` are
    the stages Back to review sends the page's rows to (``back_words``).
    """
    allowed = role_actions(stream, roles, leads=True)
    buttons = []
    for action in BULK:
        if action not in allowed:
            continue
        words = back_words(back) if action is Action.BACK_TO_REVIEW else WORDS[action]
        buttons.append(
            {
                "value": action.value,
                "label": words.button,
                "title_one": words.title_one.replace("{items}", items),
                "title_many": words.title_many.replace("{items}", items),
                "done_one": "{name} " + words.done,
                "done_many": f"{{count}} {items} {words.done}",
                "body": BODIES.get(action, BULK_BODY),
                "body_many": BULK_MANY_BODIES.get(action),
                # Undoing a terminal step needs a reason (spec, "Undoing a
                # terminal stage"); reopening an Ignored item does not
                # (#1889): the note is required while a ticked row needs
                # one (its box's data-confirm-choice).
                "choice": NO_NOTE
                if action in silent
                else REOPEN
                if action is Action.BACK_TO_REVIEW
                else "",
            }
        )
    return buttons


# A choice label's count: "(1,234)" at its end (``stage_choices``).
COUNT = re.compile(r"\(([0-9][0-9,]*)\)$")


def _widest_count(match):
    """``match``'s count as wide as "9,999", or as its own digits if longer."""
    digits = re.sub("[0-9]", "9", match[1])
    return f"({digits if len(digits) > len('9,999') else '9,999'})"


def stage_choices(counts, stages):
    """The Stage filter's choices with their counts, To review first.

    ``counts`` maps a stage value (or one of ``FLAGS``, such as the Not seen
    in ParishSoft flag) to its number of items; ``stages`` are the stages this
    stream shows, in order. Every stage ends with Every stage.
    """
    labelled = [(stage.value, stage.label) for stage in stages]
    labelled += [(flag, label) for flag, label in FLAGS.items() if flag in counts]
    choices = [
        (value, f"{label} ({counts.get(value, 0):,})") for value, label in labelled
    ]
    every = sum(count for value, count in counts.items() if value not in FLAGS)
    choices.append((EVERY_STAGE, f"Every stage ({every:,})"))
    return choices


def clamp_name(name):
    """A Family's or Member's name for a review work table's cell, as safe
    HTML: it wraps between words to at most two lines, then is clamped, and
    shows whole in the shared clipped-name tip on hover and focus (UX
    conventions, "Table fit and row height", cut-short values, #2124).
    """
    return format_html(
        '<span class="cell-clamp name-clamp" data-clip-tip>{}</span>', name
    )


def with_family(name, family_duid):
    """``name`` as a row's buttons and dialogs say it: with its Family's DUID, by
    which two rows of one name are told apart (UI-A-003, #4347), or that DUID
    alone where the data has no name."""
    family = f"Family DUID {family_duid}"
    return f"{name} ({family})" if name else family


@dataclass(frozen=True, slots=True)
class Column:
    """One of a stream's identity columns, in the shared column order.

    ``key`` names the row's value; ``sort`` the table's sortable column, if
    any; the first column is the row's header cell. ``family`` marks a
    Family's or Member's name that opens the Family hub for viewers who may
    open it (the row's ``family_id``; a "family" column always does, with
    the shared Family-name link), and ``link`` names the row's key holding
    the item's own page, which its cell opens for every viewer (UX
    conventions, "Admin tables", R38 finding 13).

    ``detail`` names the row's key of a second value stacked on the line
    under the first, muted (a name's DUID), headed ``detail_heading`` and
    sorted by ``detail_sort``; ``dated`` puts the column in the Submitted
    and Last decision cell as a labelled line instead of a column of its
    own (a Ministry request's Last contact). Both keep the review work
    tables narrow (UX conventions, "Review work tables", #2124).
    ``contact`` draws the row's ``contact`` (a Member's email and phones,
    ``components/member-contact.html``) on the lines after the name and its
    detail, in the same cell, so it takes no column (#2398).
    """

    key: str
    heading: str
    sort: str = ""
    numeric: bool = False
    family: bool = False
    link: str = ""
    detail: str = ""
    detail_heading: str = ""
    detail_sort: str = ""
    dated: bool = False
    contact: bool = False


HELD = "Earlier: {decision}, not in force."
FAILED = "The last update failed."


def decision_label(placement):
    """The line under a row's stage: the decision behind it, worded.

    The decision is shown only when the stage's word does not already say
    it (Ignored, Accepted (edited)). A Conflict keeps an earlier decision
    visible but not in force (spec, "Baseline refresh re-evaluation"), and
    a change whose last update failed says so, since its stage alone
    (Ready to update) reads as if nothing happened.
    """
    parts = []
    if placement.decision and placement.decision.label != placement.stage.label:
        parts.append(f"{placement.decision.label}.")
    if placement.held_decision:
        parts.append(HELD.format(decision=placement.held_decision.label))
    if placement.failed:
        parts.append(FAILED)
    return " ".join(parts)


def stage_line(placement, *, now_matches=False, note="", late=False):
    """All a row says under its stage, for its page and for a file (#4322).

    ``decision_label``, that ParishSoft now matches an ignored answer, then the
    stream's own ``note``, which may be translated only when shown. Only a file
    passes ``late`` (``LATE``, #4329): the page has its chip.
    """
    parts = (
        decision_label(placement),
        NOW_MATCHES if now_matches else "",
        note,
        f"{LATE}." if late else "",
    )
    return " ".join(str(part) for part in parts if part)


@dataclass(frozen=True, slots=True)
class Remark:
    """How a row words making its Entered by hand mark again (``remark``).

    ``label`` names the icon ("Correct … of {name}"), ``title_one`` the
    dialog, ``done`` what it announces and ``body`` what the dialog says;
    ``button`` is the toggle's own word (``_icon``).
    """

    icon: str
    label: str
    title_one: str
    done: str
    body: str
    button: str


def remark_icon(words, row, prefix, *, name):
    """The icon that makes a row's Entered by hand mark again, in ``words``
    (a ``Remark``).

    It opens the row's own Entered by hand dialog (``entered_template``) and
    posts Entered by hand, so the stream's service tells the mark made again
    from a first one. It records the same state again, so it is no toggle;
    the mark in force stays drawn selected beside it, and focus returns to
    that mark once the row is redrawn (the first ``data-row-action`` match).
    """
    key = uuid4()
    return {
        "action": Action.ENTERED_BY_HAND.value,
        "icon": words.icon,
        "label": words.label.format(name=name),
        "title": words.label.format(name=name),
        "selected": False,
        "active": True,
        "undo": False,
        "decide": Action.ENTERED_BY_HAND.value,
        "css": "decision-button button-small",
        "text": words.button,
        "focus": Action.ENTERED_BY_HAND.value,
        "pressed": None,
        "post": _posted(row, Action.ENTERED_BY_HAND, key),
        # Its own key, which the row's Entered by hand form then holds too.
        "key": key,
        "dialog": f"{prefix}-entered-dialog-{row['id']}",
        "title_one": words.title_one,
        "done": "{name} " + words.done,
        "choice": "",
        "body": words.body,
        "remark": True,
    }


def _posted(row, action, key):
    """A row icon's own fields, as its dialog posts them: the decision, the
    version, the request key and, on a row that gives it (``seen_stage``),
    the stage its reader sees (``WorklistDecision.seen``)."""
    fields = {"decide": action.value, "version": row["version"], "request_key": key}
    if row.get("seen_stage"):
        fields["seen_stage"] = row["seen_stage"]
    return urlencode(fields)


def counted_under(row):
    """The Stage choices that count ``row``, by value: its stage as its reader
    sees it, its flags, and Every stage, which leaves History out.

    The row carries them (data-live-stage), so that a check which redraws it
    also moves the Stage filter's counts, with no count read again (#4460).
    ``counted_also`` is the stream's own, such as a choice of two stages.
    """
    stage = row.get("seen_stage") or row["placement"].stage.value
    found = [stage, *row.get("counted_also", ())]
    if row.get("not_seen"):
        found.append(NOT_SEEN)
    if stage != Stage.HISTORY.value:
        found.append(EVERY_STAGE)
    return found


def _decorate(stream, row, roles, prefix, columns, silent=frozenset()):
    """Give one row what its cells, box and icons need.

    Each offered icon opens the page's one decision dialog (Edit: the
    row's own value editor) with its own title, words and fields, so one
    dialog serves every row. Back to review on a terminal stage carries the
    ``reopen`` choice, which makes the dialog's note required (on an Ignored
    item it stays optional, #1889), and a
    ``silent`` action the ``no_note`` choice, which hides it (ui-v1.js
    data-confirm-choice). A row whose Entered by hand asks for fields of its
    own (``entered_template``: a census New Member's ParishSoft Member DUID,
    #1749) opens a dialog of its own for it, drawn per row as Edit's is.
    A row that may make its Entered by hand mark again over the one in force
    (``remark``: a census New Member's Member DUID correction, #1773) gains
    that icon (``remark_icon``) after its selected mark. Such a row gives the
    widest word that icon may have (``remark_room``) at every stage, so that
    its toggles keep the room for it (UI-R-011, #3262).
    """
    placement = row["placement"]
    name = row["name"]
    # A row decided on another page (``elsewhere``: its label and link, a
    # Limitations page's Cannot contribute financially row, decided on
    # Pledges) offers no icon and so no box; its Actions cell is the link.
    icons = (
        []
        if row.get("elsewhere")
        else row_icons(
            stream,
            placement,
            roles,
            name=name,
            leads=row.get("leads", False),
            by_hand=row.get("by_hand", False),
            withheld=row.get("withheld", ()),
            offers=row.get("offers"),
        )
    )
    key = uuid4()
    # Undoing a terminal step needs a note; reopening an Ignored item does
    # not (#1889).
    reopen = undo_needs_note(placement.stage)
    own_entered = bool(row.get("entered_template"))
    # Where Back to review sends the row, which its words name (#4447).
    row["back_to"] = undo_stage(stream, placement, by_hand=row.get("by_hand", False))

    def worded(action):
        """How the row words ``action`` in its dialog and for pk-admin."""
        if action is Action.BACK_TO_REVIEW:
            return back_words([row["back_to"]])
        return words_for(action, placement.stage)

    for icon in icons:
        if not icon["active"]:
            continue
        # A pressed icon is the row's undo: it posts Back to review, with
        # Back to review's own dialog, words and note (#2131).
        action = Action.BACK_TO_REVIEW if icon["undo"] else Action(icon["action"])
        icon["decide"] = action.value
        words = worded(action)
        icon["post"] = _posted(row, action, key)
        icon["dialog"] = (
            f"{prefix}-edit-dialog-{row['id']}"
            if action is Action.EDIT
            else f"{prefix}-entered-dialog-{row['id']}"
            if action is Action.ENTERED_BY_HAND and own_entered
            else f"{prefix}-decide-dialog"
        )
        icon["title_one"] = words.title_one
        icon["done"] = "{name} " + words.done
        back = action is Action.BACK_TO_REVIEW
        icon["choice"] = (
            NO_NOTE if action in silent else REOPEN if back and reopen else ""
        )
        bodies = (
            INCORRECT_BODIES if placement.stage is Stage.ENTERED_INCORRECTLY else BODIES
        )
        if back and placement.stage is Stage.IGNORED:
            icon["body"] = REOPEN_BODY
        elif back and reopen:
            icon["body"] = undo_body(
                stream, placement, by_hand=row.get("by_hand", False)
            )
        elif action is Action.EDIT:
            # Edit opens the row's own editor, which draws its own body (the
            # Family will see the reviewer's value); an empty body keeps it.
            icon["body"] = ""
        else:
            icon["body"] = bodies.get(action, DECIDE_BODY)
        if action is Action.IGNORE and row.get("ignore_note"):
            icon["body"] = f"{icon['body']} {row['ignore_note']}"
        if action is Action.IGNORE and row.get("shown_baseline"):
            icon["body"] = f"{icon['body']} {IGNORE_SEEN}"
    if row.get("remark_room") and any(
        icon["action"] == Action.ENTERED_BY_HAND for icon in icons
    ):
        # Labelled toggles are drawn two to a line (stewardship-review.css),
        # so the remark's icon, always last, sits under the one two before
        # it: that one's word holds the room.
        for icon in icons[-2:-1]:
            icon["room"] = row["remark_room"]
    remark = row.get("remark")
    if remark is not None and any(
        icon["action"] == Action.ENTERED_BY_HAND and icon["selected"] for icon in icons
    ):
        icons.append(remark_icon(remark, row, prefix, name=name))
    row["icons"] = icons
    # Each decision as a complete form the server draws (AUTO-R-016,
    # #2780), since pk-admin post runs no page script: the decisions the
    # shared decision dialog records are the submitters of the row's own
    # decision form (``decide_form``, review-worklist-row-posts.html),
    # holding its item, version and key (``post_key``); Edit's and Entered
    # by hand's own forms hold theirs too (``entered_key``: a remark's own
    # key while it is offered). The browser's icons still open the dialogs,
    # whose script posts the same fields.
    shared = f"{prefix}-decide-dialog"
    row["decisions"] = [
        {
            "decide": icon["decide"],
            "label": worded(Action(icon["decide"])).label.format(name=name),
        }
        for icon in icons
        if icon["active"] and icon.get("dialog") == shared
    ]
    row["decide_form"] = f"{prefix}-decide-{row['id']}"
    row["post_key"] = key
    row["entered_key"] = next(
        (icon["key"] for icon in icons if icon.get("remark")), key
    )
    # A remark is one row at a time: it asks for the row's own fields. The
    # kinds keep BULK's order whatever order the icons are drawn in, so rows
    # offering the same kinds list them alike (ui-v1.js compares the lists).
    kinds = {
        icon["decide"] for icon in icons if icon["active"] and not icon.get("remark")
    }
    row["kinds"] = " ".join(kind.value for kind in BULK if kind.value in kinds)
    # A bulk Back to review asks for a note while a ticked row is at a
    # terminal stage.
    row["choice"] = REOPEN if reopen else ""
    # Each identity cell: its value, its column, the item page it opens
    # (its column's ``link``), if any, and the value stacked under it (its
    # column's ``detail``). A dated column is a labelled line of the
    # Submitted and Last decision cell instead (#2124).
    row["identity"] = [
        (
            row.get(column.key, ""),
            column,
            row.get(column.link, "") if column.link else "",
            row.get(column.detail, "") if column.detail else "",
        )
        for column in columns
        if not column.dated
    ]
    row["dated"] = [
        (column.heading, row.get(column.key, "")) for column in columns if column.dated
    ]
    row["counted"] = " ".join(counted_under(row))
    row["stage_label"] = placement.stage.label
    row["stage_look"] = STAGE_LOOK.get(placement.stage, "")
    # With the stream's own line about the row's stage (a census change a
    # refresh put back in Conflict says why, #1749).
    row["decision_label"] = stage_line(
        placement,
        now_matches=bool(row.get("now_matches")),
        note=row.get("stage_note") or "",
    )
    row["edit_form"] = f"{prefix}-edit-{row['id']}"
    row["edit_dialog"] = f"{prefix}-edit-dialog-{row['id']}"
    row["edit_hint"] = f"{prefix}-edit-hint-{row['id']}"
    row["offers_edit"] = any(icon.get("decide") == Action.EDIT for icon in icons)
    row["entered_form"] = f"{prefix}-entered-{row['id']}"
    row["entered_dialog"] = f"{prefix}-entered-dialog-{row['id']}"
    row["entered_hint"] = f"{prefix}-entered-hint-{row['id']}"
    row["offers_entered"] = own_entered and any(
        icon.get("decide") == Action.ENTERED_BY_HAND for icon in icons
    )
    # The ParishSoft now cell shows only where the value is in question, and not
    # as a label with nothing after it where a census row knows no value (#4428).
    unknown = row.get("parishsoft_read") is False and not row.get("parishsoft_now")
    row["shows_now"] = not unknown and (
        placement.stage in (Stage.CONFLICT, Stage.ENTERED_INCORRECTLY)
        or bool(row.get("not_seen") or row.get("now_in_question"))
    )
    return row


@dataclass
class Worklist:
    """What ``components/review-worklist.html`` draws for one reader.

    ``prefix`` keeps the page's element ids apart; ``action`` is the page
    the filters and every decision post back to, whose answer is the page
    again, redrawn in place. ``baseline`` is whether the stream has a
    Baseline column and ``reviewer`` whether it has a Reviewer's value
    column (a stream with no Edit has none). ``fields`` are the page's view
    (its filters, Stage included), which every form posts so its answer
    shows the same view. The templates are the stream's own: its filters
    after Stage, its value editor (Edit and Add), and its export pane
    below the table.
    """

    stream: Stream
    prefix: str
    action: str
    rows: list
    columns: tuple
    stage: str
    stage_choices: list
    bulk: list
    add: bool
    items: str
    caption: str
    fields: dict = field(default_factory=dict)
    baseline: bool = True
    reviewer: bool = True
    shows_now: bool = False
    bulk_too_many: bool = False
    bulk_key: UUID = field(default_factory=uuid4)
    add_key: UUID = field(default_factory=uuid4)
    filters_template: object = None
    editor_template: object = "stewardship/components/review-worklist-value.html"
    add_template: object = None
    export_template: object = None
    # The view's own address (``page_address``), which ui-v1.js puts in the
    # address bar after each in-place answer, so a reload shows the same
    # view; empty for a stream that keeps none.
    address: str = ""
    # What Add's dialog says (a stream whose Add a Family sees says so).
    add_body: str = ADD_BODY
    # Who reads a decision's note, said under it (#4060): Edit's and Add's,
    # and the dialogs' that also undo a step. Empty: the note says nothing.
    note_readers: str = ""
    undo_note_readers: str = ""
    # Whether the answer to a decision is this page, drawn from directly
    # (data-confirm-answer-page): a review worklist's is. The Family hub
    # (#2064) posts a row's decision to the stream's page and then redraws
    # its own tab from the tab's address, so its dialogs set it false.
    answer_page: bool = True
    # Where the table's review region sends its live read (#2174,
    # ``review_live``) when that is not ``action`` itself: Ministry requests
    # adds its remembered view's token, so a redrawn row's links keep it.
    live_address: str = ""
    # A review region's check (#2174, ``review_live.narrow``) sets whether
    # the page's table draws the selection column, so a changed row keeps
    # its table's cells even when the reader may no longer decide in bulk
    # (a held campaign); None is the table's own choice (``selectable``).
    select_column: bool | None = None
    # The rows are the current Testing rehearsal's answers (#3151): the
    # table region opens with the shared Testing answers notice. They are
    # reviewed as live ones are.
    testing: bool = False
    # The stream's own line about Testing answers, under that notice.
    testing_template: str | None = None
    # Whether the export pane's file would hold nothing (#3427), set by a
    # stream whose file is not simply the table's page of rows: Additional
    # information's To review and Ignored export both, and Ministry
    # requests' file is its whole selection. Its pane passes it to
    # export_actions' ``empty`` (None draws no reason line); the other
    # streams' panes pass ``table.empty``.
    export_empty: bool | None = None
    # Ministry requests' List for typing (#4306), set by its stream: whether its
    # reader is offered it, and the id of the line that says why it is unavailable
    # now ("" when it isn't).
    typing: bool = False
    typing_off: str = ""
    # Whether a filter besides the Stage is set, as the stream counts its own
    # (the shared ``applied_filters``): an empty table then blames the filters,
    # not the Stage (UI-R-031, #4378).
    filtered: bool = False

    max_bulk = MAX_BULK

    @property
    def searched(self):
        """Whether one of those filters is the search, which every stream has."""
        return bool(self.fields.get("search"))

    @property
    def pages_label(self):
        """The table navigator's name."""
        return f"{self.caption} pages"

    @property
    def stage_sizes(self):
        """The Stage menu's choices as its reserved width is measured.

        Each choice's count, which follows every decision (``syncControls``
        in ui-v1.js), is drawn as wide as "9,999" (or as its own digits,
        when longer), so the menu, sized by its widest label in the page's
        own font, keeps its width while a count changes digits (#3423,
        UI-R-011).
        """
        return [COUNT.sub(_widest_count, label) for _, label in self.stage_choices]

    @property
    def notice_id(self):
        """The notice line, where focus goes when a decided row is gone."""
        return f"{self.prefix}-notice"

    @property
    def bulk_dialog(self):
        """The bulk dialog's id, which the bulk buttons open."""
        return f"{self.prefix}-bulk-dialog"

    @property
    def add_dialog(self):
        """Add's dialog id, which the Add button opens."""
        return f"{self.prefix}-add-dialog"

    @property
    def add_post(self):
        """Add's own fields: a request key, so a repeated Add is a replay."""
        return urlencode({"request_key": self.add_key})

    @property
    def decide_hint(self):
        """The decision dialog's reserved reason line."""
        return f"{self.prefix}-decide-hint"

    @property
    def bulk_hint(self):
        """The bulk dialog's reserved reason line."""
        return f"{self.prefix}-bulk-hint"

    @property
    def add_hint(self):
        """Add's reserved reason line."""
        return f"{self.prefix}-add-hint"

    @property
    def dialogs(self):
        """The page's shared dialogs: (kind, form id, dialog id) each.

        The decision dialog always; the bulk dialog with the selection
        column; Add's for a reader allowed to add.
        """
        kinds = ["decide"]
        if self.selectable:
            kinds.append("bulk")
        if self.add:
            kinds.append("add")
        return [
            (kind, f"{self.prefix}-{kind}", f"{self.prefix}-{kind}-dialog")
            for kind in kinds
        ]

    @property
    def acting(self):
        """Whether any row offers or shows an action to this reader, so a
        page drawing only some rows (the Family hub, #2064) draws an Actions
        column and the rows' dialogs."""
        return any(row["icons"] for row in self.rows)

    @property
    def selectable(self):
        """Whether the page draws the selection column and bulk bar."""
        if self.select_column is not None:
            return self.select_column
        return bool(self.bulk) and not self.bulk_too_many

    @property
    def shown_columns(self):
        """The identity columns drawn as columns of their own (not dated)."""
        return tuple(column for column in self.columns if not column.dated)

    @property
    def live_columns(self):
        """The optional columns this table draws, as its review region sends
        them with each read (``review_live.COLUMNS``, #2174)."""
        shown = (("now", self.shows_now), ("select", self.selectable))
        return "-".join(name for name, on in shown if on)

    @property
    def span(self):
        """How many columns a full-width row (the empty table's) spans: the
        identity columns, then the values, Stage, Submitted and Last
        decision, and Actions cells (#2124), and the selection column."""
        return len(self.shown_columns) + 4 + int(self.selectable)


def build(
    stream,
    rows,
    roles,
    *,
    prefix,
    action,
    columns,
    stage,
    counts,
    stages,
    items="items",
    caption="Review worklist",
    baseline=True,
    reviewer=True,
    fields=None,
    address="",
    silent=frozenset(),
    add_body=ADD_BODY,
    testing=False,
    **templates,
):
    """The ``worklist`` for one reader of one page of ``stream``'s rows.

    Each row is a dict with ``id``, ``version``, ``name`` (how dialogs and
    icons name it), ``placement``, the identity values ``columns`` name,
    ``baseline``, ``family_answer``, ``reviewer_value``, ``parishsoft_now``,
    ``submitted_at`` and the last decision (``decided_by``, ``decided_at``,
    ``note``); ``items`` is the plural the bulk dialogs count ("changes")
    and ``caption`` the table's name; optionally ``leads`` (the reader
    leads its Ministry), ``by_hand`` (a By hand census change),
    ``not_seen`` (the Not seen in ParishSoft flag), ``seen_stage`` (the stage
    its reader sees, sent back with each decision, for a stream whose items can
    change stage at the same version, #3752, #4406), ``counted_also`` (the
    other Stage choices that count it, ``counted_under``), ``now_matches``
    (ParishSoft now holds an Ignored item's Family answer),
    ``now_in_question`` (show ParishSoft's value whatever the stage), ``stage_note``
    (the stream's own line under the stage), ``ignore_note`` (what its Ignore
    dialog says Ignore leaves as it is), ``entered_template`` (the
    fields its Entered by hand asks for, in a dialog of its own), ``remark``
    (a ``Remark``: the row may make its Entered by hand mark again, in that
    dialog), ``withheld`` (actions this item cannot take) and
    ``shown_baseline`` (a Family that signs in again sees ParishSoft's value
    for it once it is Ignored, #1705, which its Ignore dialog says),
    ``marked`` (it holds the Entered by hand mark, confirmed since or not,
    which its live tag says to this reader, #4358) and
    ``unshown`` (the Family's form does not show the row, such as an earlier
    mailing change, so its dialogs do not promise the Family anything). ``roles``
    is the reader's role set. ``add_body`` is what Add's dialog says.
    ``stage`` is the Stage filter's value and ``fields`` the stream's other
    filters, posted by every form; ``baseline`` and ``reviewer`` say whether
    the stream has those columns. ``address`` is the view's own address
    (``page_address``). ``silent`` names the actions whose decision records
    no note (a Ministry roster tick, R39 finding 2): their dialogs show no
    note, and the stream's service refuses one. ``templates`` takes the
    stream's ``filters_template``, ``editor_template``, ``add_template``,
    ``export_template`` and ``testing_template``, and its ``note_readers`` and
    ``undo_note_readers`` (who reads a note), and ``filtered``, whether a
    filter besides the Stage is set (#4378). ``testing`` says the rows
    are the current Testing rehearsal's answers (#3151), which the table
    says; the stream's decisions work on them as on live ones.
    """
    stream = Stream(stream)
    columns = tuple(columns)
    silent = frozenset(silent)
    decorated = [_decorate(stream, row, roles, prefix, columns, silent) for row in rows]
    add = may_add(stream, roles) and templates.get("add_template") is not None
    return Worklist(
        stream=stream,
        prefix=prefix,
        action=action,
        rows=decorated,
        columns=columns,
        stage=stage,
        stage_choices=stage_choices(counts, stages),
        bulk=bulk_buttons(
            stream,
            roles,
            items=items,
            silent=silent,
            back={
                row["back_to"]
                for row in decorated
                if Action.BACK_TO_REVIEW.value in row["kinds"].split()
            },
        ),
        add=add,
        items=items,
        caption=caption,
        fields={"stage": stage} | dict(fields or {}),
        baseline=baseline,
        reviewer=reviewer,
        shows_now=any(row["shows_now"] for row in decorated),
        bulk_too_many=len(decorated) > MAX_BULK,
        address=address,
        add_body=add_body,
        testing=testing,
        **templates,
    )


def page_address(action, pairs):
    """A worklist view's own address, for the address bar (R38 finding 6).

    ``pairs`` are the ``(name, value)`` choices a link may carry: the Stage,
    the stream's closed filters and the table's sort, size and page, never
    a private value such as a name search, which stays in POST bodies (UX
    conventions, "Admin tables"). Empty values are left out, so the default
    view is the page's plain address. After every in-place answer ui-v1.js
    puts it in the address bar (``a[data-page-address]``), and the stream's
    view draws the same view from it on a reload.
    """
    kept = [(name, value) for name, value in pairs if value not in ("", None)]
    return f"{action}?{urlencode(kept)}" if kept else action


# The Submitted From / Through filter Census changes and Additional
# information offered until #1888, with its browser zone. A page drawn
# before then, a bookmark or a typed address may still send them: the
# pages drop them unread (no error page, no redirect), while the
# ``pk-admin`` commands keep their own date options.
RETIRED_DATES = frozenset({"start", "end", "zone"})


def drop_retired_dates(parameters):
    """Remove the retired date filter's fields from a mutable QueryDict copy."""
    for name in RETIRED_DATES:
        parameters.pop(name, None)
    return parameters


def page_fields(values):
    """A query's ``form_values`` without the retired date fields.

    The pages' forms carry no date field (#1888); the shared query classes
    keep theirs for ``pk-admin``, whose output is unchanged.
    """
    return {name: value for name, value in values.items() if name not in RETIRED_DATES}


# --- The decision POST ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WorklistDecision:
    """One decision a page or command asks a stream's service to record.

    ``versions`` maps each item's id to the version the reader saw (empty
    for Add); ``key`` makes a repeated post a replay (a row's or Add's
    request key, the page's bulk key); ``fields`` are the stream editor's
    own fields (Edit's and Add's value), which the service checks. ``seen``
    maps an item's id to the stage its reader saw, for each item whose row
    sent one: Ministry requests' (#3752), Census changes' and Pledges' (#4406)
    do, and a page drawn before they did sends none.
    """

    action: Action
    versions: dict
    note: str
    key: UUID
    bulk: bool = False
    fields: dict = field(default_factory=dict)
    seen: dict = field(default_factory=dict)


ROW_FIELDS = ("decide", "version", "request_key", "note", "seen_stage")
BULK_FIELDS = ("bulk", "bulk_key", "bulk_note")
# A worklist post with none of these decides nothing (``read_decision``): it
# is the page's filters or table, so its view only reads (#3754).
DECISION_FIELDS = (*ROW_FIELDS, *BULK_FIELDS)
DECIDED = frozenset(ROW_ORDER) | {Action.ADD}
# The stages a row may say its reader saw: the pipeline's, and a Ministry
# leader's Accepted (``workflows.review.reader_stage``).
SEEN_STAGES = frozenset(stage.value for stage in Stage) | {Decision.ACCEPTED.value}


def _one(found, name):
    """The single value of ``name`` in a popped field list, else ValueError."""
    values = found.get(name)
    if values is None or len(values) != 1:
        raise ValueError(f"A worklist decision needs {name} once.")
    return values[0]


def _note(text):
    """A decision's note, trimmed; too long is a malformed form."""
    note = text.strip()
    if len(note) > MAX_NOTE:
        raise ValueError("A worklist note is too long.")
    return note


def _item(text):
    """One item id as the page drew it: short printable ASCII."""
    if not text or len(text) > 64 or not text.isascii() or not text.isprintable():
        raise ValueError("Invalid worklist item.")
    return text


def _version(text):
    """A version the page drew: a non-negative decimal number."""
    if not text.isascii() or not text.isdecimal():
        raise ValueError("Invalid worklist version.")
    return int(text)


def _seen(text):
    """The stage a page says its reader saw (``SEEN_STAGES``)."""
    if text not in SEEN_STAGES:
        raise ValueError("Invalid worklist stage.")
    return text


def read_decision(parameters):
    """Pop a decision's fields from a POST's ``parameters`` (a dict of lists).

    Returns None when there is none (the filters or a table control
    posted), leaving the page's own fields for the view. A row's icon
    sends ``decide``, ``item``, ``version``, ``request_key`` and ``note``,
    and ``seen_stage`` where its row gives one; Add sends ``decide=add``
    with no item; the bulk bar sends ``bulk``, ``bulk_key``, ``bulk_note``
    and each ticked ``item`` as ``<id>:<version>``, with ``:<seen stage>``
    after it where its row gives one. Edit's and Add's editor fields (``value``,
    ``value_<part>``) are the decision's ``fields``. Anything malformed
    raises ValueError (a 400).
    """
    row = {name: parameters.pop(name) for name in ROW_FIELDS if name in parameters}
    bulk = {name: parameters.pop(name) for name in BULK_FIELDS if name in parameters}
    items = parameters.pop("item", None)
    if not row and not bulk:
        if items is not None:
            raise ValueError("A worklist item needs a decision.")
        return None
    if row and bulk:
        raise ValueError("A worklist post is one decision.")
    if bulk:
        action = Action(_one(bulk, "bulk"))
        if action not in BULK or not items or len(items) > MAX_BULK:
            raise ValueError("Invalid bulk worklist decision.")
        versions, seen = {}, {}
        for value in items:
            identity, separator, rest = value.partition(":")
            if not separator:
                raise ValueError("Invalid worklist selection.")
            version, staged, stage = rest.partition(":")
            versions[_item(identity)] = _version(version)
            if staged:
                seen[identity] = _seen(stage)
        if len(versions) != len(items):
            raise ValueError("A worklist item was chosen twice.")
        return WorklistDecision(
            action,
            versions,
            _note(_one(bulk, "bulk_note")),
            UUID(_one(bulk, "bulk_key")),
            bulk=True,
            seen=seen,
        )
    action = Action(_one(row, "decide"))
    if action not in DECIDED:
        raise ValueError("Invalid worklist decision.")
    if action is Action.ADD:
        if items is not None or "version" in row or "seen_stage" in row:
            raise ValueError("Add names no item.")
        versions, seen = {}, {}
    else:
        if items is None or len(items) != 1:
            raise ValueError("A worklist decision names one item.")
        versions = {_item(items[0]): _version(_one(row, "version"))}
        seen = {}
        if "seen_stage" in row:
            seen[items[0]] = _seen(_one(row, "seen_stage"))
    # The editor's own fields are named value or value_<part> (a pledge's
    # amount and frequency); every other field is the page's view.
    fields = {
        name: parameters.pop(name)
        for name in list(parameters)
        if name == "value" or name.startswith("value_")
    }
    return WorklistDecision(
        action,
        versions,
        _note(_one(row, "note")),
        UUID(_one(row, "request_key")),
        fields=fields,
        seen=seen,
    )


class StaleDecision(Exception):
    """Someone else changed an item first; nothing was recorded.

    ``name`` is how the notice names the item (None when the race is only
    known to have happened, as a database's unique violation says), and
    ``because`` what happened to it, where the service knows more than that it
    changed: some words, or a ``Reason`` that also says what to do about it.
    ``count`` is how many of the rows sent have that ``Reason``, ``name``'s the
    first, and ``left`` whether a row is left that nobody changed.
    """

    def __init__(self, name=None, *, because=None, count=1, left=True):
        super().__init__(name)
        self.name, self.because = name, because
        self.count, self.left = count, left


class DecisionService(Protocol):
    """The decisions of one stream, shared by its page, bulk bar and pk-admin.

    ``decide`` records ``decision`` for ``principal`` and returns the
    notice the page shows. It checks every item's version and the
    principal's role itself, and records a bulk decision all or none. It
    raises ``StaleDecision`` when an item changed first, PermissionError
    for an item the principal may not decide, and ValueError for an
    action the item's stage does not offer.
    """

    def decide(self, principal, decision): ...


# Short, so a long item name still fits the notice's one reserved line on
# a desktop (R38 finding 10); the list redrawn with it shows the item's
# current state. The name leads, as in every other notice, because each
# stream words its names to start a sentence ("The request from ...").
STALE = "{name}: not recorded, changed by someone else."
# The same for several rows sent together, of which none is recorded: naming
# only the changed row would read as if the others were (#4299). What matters
# most comes first, since a notice longer than its line is cut short.
NONE_RECORDED = "None of the {count:,} was recorded."
# The changed row may have left the Stage shown or still stand there, but it
# has lost its tick either way, and the others keep theirs.
STALE_AMONG = "{name} was changed by someone else."
# Only where a row is left that nobody changed.
OTHERS_LEFT = " Choose the button again for the others."
# A row refused for its own reason has not changed itself, so where it is still
# listed it is still ticked, and the button waits until it is not.
REFUSED_AMONG = (
    "{name}: {because}. Untick it if it is still listed, then choose the button "
    "again for the others."
)


class Recorded(str):
    """The notice of a decision that stands (``record``): recorded now, or
    a repeat of the same request key returning the first one's notice.

    The worklist marks its notice line ``data-pk-outcome="saved"``
    (AUTO-R-018, #2780), since a decision answers in place with 200, which
    pk-admin's outcome convention would otherwise read as nothing changed.
    A race's notice is ``NotRecorded``.
    """

    saved = True


class NotRecorded(str):
    """The notice of a decision that lost a race: nothing was recorded.

    The worklist marks its notice line ``data-pk-outcome="refused"`` with
    ``refused`` as the closed reason, so pk-admin's post exits 1 and says
    why (AUTO-R-018, #3836). The reason is the one a stale edit's 409 page
    has.
    """

    refused = ErrorCode.STALE.value


@dataclass(frozen=True, slots=True)
class Reason:
    """Why a decision was not recorded, where the reader must act on it (#4358).

    ``one`` says it of the one row sent, ``among`` of one of several and ``some``
    of more of them. ``act`` is what to do in ParishSoft about one and ``acts``
    about more, before the row's name: the notice's one line cuts its end, and a
    name can be long.
    """

    one: str
    among: str
    some: str
    act: str
    acts: str


# Two people typed the same row into ParishSoft, or may have. Said only of a row
# that holds the mark when Entered by hand is chosen again, a refresh having
# confirmed it or not. ParishSoft decides whether there is a second entry, not
# what the reader remembers: somebody may have marked what the reader typed. The
# live check's tag (live-changed.html) and the refusal of a request's own page
# (ministry-followup-error.html) say the same.
TYPED_TWICE = Reason(
    one="already marked Entered",
    among="one is already marked Entered",
    some="{count:,} are already marked Entered",
    act="Look in ParishSoft: if it is there twice, remove one",
    acts="Look in ParishSoft: if any is there twice, remove one",
)
# The Family changed its pledge while somebody typed the earlier one.
ANSWERED_AGAIN = Reason(
    one="the Family has answered again",
    among="one Family has answered again",
    some="{count:,} Families have answered again",
    act="If you typed the earlier amount, correct it in ParishSoft",
    acts="If you typed an earlier amount, correct it in ParishSoft",
)


def not_recorded(error, count=1):
    """The notice of a lost race (a ``StaleDecision``) on ``count`` rows sent.

    A decision is recorded on all its rows or none, so with several the notice
    says first that none was, then which row stopped it and why (#4299). A
    ``Reason``'s row is named last, after what to do about it, with how many more
    have it; the button is offered again only where a row is left for it.
    """
    if isinstance(error.because, Reason):
        reason, more = error.because, error.count - 1
        named = f"{error.name} and {more:,} more" if more else error.name
        named = f" ({named})" if error.name else ""
        if count == 1:
            return NotRecorded(f"Not recorded: {reason.one}. {reason.act}{named}.")
        why = reason.some.format(count=error.count) if more else reason.among
        act = reason.acts if more else reason.act
        again = OTHERS_LEFT if error.left else ""
        return NotRecorded(
            f"{NONE_RECORDED.format(count=count).removesuffix('.')}: {why}. "
            f"{act}{named}.{again}"
        )
    if count == 1:
        name = error.name or "A chosen item"
        if error.because:
            return NotRecorded(f"{name}: not recorded, {error.because}.")
        return NotRecorded(STALE.format(name=name))
    name = error.name or "One of them"
    if error.because and error.left:
        why = REFUSED_AMONG.format(name=name, because=error.because)
    elif error.because:
        why = f"{name}: {error.because}."
    else:
        why = STALE_AMONG.format(name=name) + (OTHERS_LEFT if error.left else "")
    return NotRecorded(f"{NONE_RECORDED.format(count=count)} {why}")


def record(service, principal, decision):
    """Record ``decision`` through ``service``; the notice the page shows.

    A race is not the reader's mistake: the page answers with its current
    state and says so, naming the item when the service can.
    """
    try:
        return Recorded(service.decide(principal, decision))
    except StaleDecision as error:
        # Add sends no row, and is one change.
        return not_recorded(error, max(1, len(decision.versions)))


# A drawn form sent again with other choices after its first answer was
# lost (a request key already bound to another decision): nothing was
# recorded, and a reload draws fresh forms with fresh keys. Each stream's
# view answers it as a 409 with this refusal.
REBOUND = Refusal(
    "This page was already used to record different choices, so nothing was recorded.",
    "Reload the page, then try again.",
)
