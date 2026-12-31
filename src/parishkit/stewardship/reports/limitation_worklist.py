"""Limitations on the shared review worklist (#1685).

``limitations.limitations_report`` reads the current answers (each with its
latest review decision); this module puts them in one table, filters and
counts them by stage, turns one page of them into the review worklist's rows
(``web/review_worklist.build``) and records the worklist's decisions through
``responses.limitation_review`` (``LimitationDecisions``, the stream's
``DecisionService``). The stages, words and role actions are
``parishkit.stewardship.pipeline``'s; the service and its SQL guard
(migration 0126) refuse what a reader may not do.
"""

from collections import Counter
from dataclasses import dataclass, replace

from django.db import IntegrityError
from django.utils.datastructures import MultiValueDict
from django.utils.html import format_html

from parishkit.stewardship.accounts.actor_names import FORMER, address_actors
from parishkit.stewardship.accounts.templatetags.stewardship import applied_filters
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.pipeline import (
    Action,
    Stage,
    Stream,
    cannot_participate_placement,
)
from parishkit.stewardship.responses.information import StaleItem
from parishkit.stewardship.responses.limitation_review import (
    answer_id,
    decide_limitations,
    parse_answer,
)
from parishkit.stewardship.source.household import FAMILY_PLACE
from parishkit.stewardship.source.source_status import source_status_label
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.presentation import duid
from parishkit.stewardship.web.review_worklist import (
    EVERY_STAGE,
    WORDS,
    Column,
    StaleDecision,
    accepted_words,
    back_words,
    build,
    clamp_name,
    page_address,
    with_family,
)
from parishkit.stewardship.web.tables import Sorting, fold, name_order

from .limitations import (
    ANSWERS,
    EARLIER,
    STAGES,
    LimitationsQuery,
    last_decision,
)

STAGE_CHOICES = frozenset({*(stage.value for stage in STAGES), EVERY_STAGE})
# A Cannot contribute row's link to Pledges, where it is decided.
OPEN_IN_PLEDGES = "Open in Pledges"
# The menu's and My review work's read of the stream (#2101;
# ``admin_context.OPEN_COUNTS`` embeds it): the page's own selection with
# its default filters (every answer the page lists for the campaign), each
# answer grouped by its latest decision and whether that is in force, as
# JSON text; NULL when the report says its inputs are unavailable.
# ``group_stages`` places it. Takes ``%(campaign)s`` and
# ``%(limitation_filters)s`` (``limitations.menu_filters``).
OPEN_GROUPS = """
SELECT CASE WHEN v IS NULL OR v ? 'unavailable' THEN NULL ELSE (
    SELECT coalesce(jsonb_agg(jsonb_build_array(g.decision, g.in_force, g.n)),
        '[]')::text
    FROM (
        SELECT a->>'decision' AS decision,
            coalesce((a->>'in_force')::boolean, false) AS in_force,
            count(*) AS n
        FROM jsonb_array_elements(coalesce(v->'members', '[]'::jsonb)
            || coalesce(v->'families', '[]'::jsonb)) a
        GROUP BY 1, 2
    ) g) END
FROM stewardship_limitations_report_v3(
    %(campaign)s, %(limitation_filters)s::jsonb,
    %(answers_mode)s, %(answers_epoch)s::uuid) v
"""


def group_stages(groups, contributions=0):
    """``OPEN_GROUPS``' decoded groups counted by stage value (#2101).

    Each ``[decision, in_force, count]`` group is placed by
    ``cannot_participate_placement``, the mapping the page places each
    answer with (``limitations.shape_result``). ``contributions`` is how
    many Cannot contribute financially answers are at their Pledges To
    review stage: the page lists them under that Stage choice too (R39
    finding 11), and no other stage these counts serve can hold one. A
    state the mapping does not place raises ValueError.
    """
    counts = Counter()
    for decision, in_force, count in groups:
        placement = cannot_participate_placement(decision=decision, in_force=in_force)
        counts[placement.stage.value] += count
    if contributions:
        counts[Stage.TO_REVIEW.value] += contributions
    return dict(counts)


# The identity columns, in the shared column order (UX conventions, "Table
# column order"): the Family, then the Member, each with its DUID.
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
        "member",
        "Member",
        sort="member",
        detail="member_duid_cell",
        detail_heading="Member DUID",
        detail_sort="member_duid",
    ),
)
# PostgreSQL's SQLSTATE for a unique violation: a racing second decision of
# the same version, which reads as the stale notice.
UNIQUE_VIOLATION = "23505"


def _text(value):
    """Case-insensitive text sort key; a missing value sorts as empty."""
    return (value or "").casefold()


# The list is complete in memory, so every column sorts here. Rows equal in
# the chosen column keep the default order (UX conventions, "Default row
# order", #2124): the Family's name, its DUID (so a Family's rows stay together), the
# Family's own answer and then its Members' in household order (#3259), and
# the answer's own id.
SORTING = Sorting.by_column(
    {
        "family": lambda row: fold(row["family_name"]) or None,
        "duid": lambda row: row["family_duid"],
        "member": lambda row: _text(row.get("member_name")),
        # Members by DUID; proposed Members and the Family's own answer,
        # which have none, follow them.
        "member_duid": lambda row: (
            row.get("member_duid") is None,
            row.get("member_duid") or 0,
        ),
        "submitted": lambda row: row["submitted_at"],
    },
    default="family",
    descending_first={"submitted"},
    then=lambda row: name_order(
        row["family_name"],
        row["family_duid"],
        # Only a Member's answer carries a place (``limitations.order_members``).
        row.get("place", FAMILY_PLACE),
        str(row["id"]),
    ),
)


@dataclass(frozen=True, repr=False)
class WorklistQuery:
    """The worklist's filters: the Stage, then the report's own (search, Show)."""

    stage: str = Stage.TO_REVIEW.value
    limitations: LimitationsQuery = LimitationsQuery()

    @classmethod
    def parse(cls, parameters):
        """Single bounded values: a known Stage, then the report's filters."""
        if not hasattr(parameters, "getlist"):
            parameters = MultiValueDict(
                {key: [value] for key, value in parameters.items()}
            )
        values = filters(parameters, allowed={"stage", "search", "show"})
        stage = values.pop("stage", Stage.TO_REVIEW.value)
        if stage not in STAGE_CHOICES:
            raise ValueError("Invalid Limitations stage.")
        return cls(stage=stage, limitations=LimitationsQuery.parse(values))

    def form_values(self):
        """The fields every form posts so its answer shows the same view."""
        return {"stage": self.stage, **self.limitations.form_values()}


def answer_rows(result, *, scope=None):
    """One row per answer, Members' first, each with its worklist item id.

    ``scope`` is the answers ``result`` read (live ones when None): a Testing
    answer's id names its rehearsal, so its decision never lands on a live
    one (#3151).

    The Families' Cannot contribute financially answers (R39 finding 11)
    follow, each with an id of its own that no Limitations decision takes
    (its Pledges item), since it is decided on Pledges.
    """
    rows = []
    epoch = None if scope is None else scope.rehearsal_epoch_id
    for row in result["members"] + result["families"]:
        item = answer_id(
            row["family_duid"], row["kind"], row["member_key"], epoch=epoch
        )
        rows.append(row | {"id": item})
    for row in result.get("contributions", []):
        rows.append(row | {"id": f"pledge-{row['pledge_item']}"})
    return rows


def in_table_order(result, sort, *, scope=None):
    """``result`` with its rows in the table's order under ``sort`` (#4033).

    The table mixes the answers that a file splits into two tables, so each
    file table lists its own rows as they come on the page. ``family_table``
    is the Families' whole table, both kinds of their answers.
    """
    rows = SORTING.sort_rows(answer_rows(result, scope=scope), sort)
    both = ("family", "cannot_give")
    families = [row for row in rows if row["kind"] in both]
    return result | {
        "members": [row for row in rows if row["kind"] not in both],
        "families": [row for row in families if row["kind"] == "family"],
        "contributions": [row for row in families if row["kind"] == "cannot_give"],
        "family_table": families,
    }


def at_stage(rows, stage):
    """The rows the Stage choice lists, and each stage's count over all rows."""
    counts = {}
    for row in rows:
        value = row["placement"].stage.value
        counts[value] = counts.get(value, 0) + 1
    shown = [
        row
        for row in rows
        if stage == EVERY_STAGE or row["placement"].stage.value == stage
    ]
    return shown, counts


def answer_name(row):
    """How the icons, dialogs and the table name one answer."""
    whole = row["kind"] in ("family", "cannot_give")
    who = row["family_name"] if whole else row["member_name"]
    return f"the answer of {with_family(who, row['family_duid'])}"


def notice_name(answer):
    """A decided answer as a notice names it: by DUIDs, as census changes do."""
    if answer.kind == "family":
        return f"The answer of Family DUID {answer.family_duid}"
    if answer.kind == "proposed_member":
        return f"The answer of a New Member in Family DUID {answer.family_duid}"
    return (
        f"The answer of Member DUID {answer.member_key} "
        f"in Family DUID {answer.family_duid}"
    )


def _family(row):
    """The Family cell: the name, or the shared Not in ParishSoft badge."""
    if row["family_name"]:
        return row["family_name"]
    return format_html(
        '<span class="status-badge" data-source-status="missing">{}</span>',
        source_status_label("missing"),
    )


def _member_duid(row):
    """The Member DUID cell: the DUID, "New Member", or blank for the Family."""
    if row["kind"] == "proposed_member":
        return "New Member"
    return duid(row["member_duid"]) if row.get("member_duid") is not None else ""


def worklist_rows(rows):
    """The review worklist's rows for one page of placed answers.

    Each gains what ``review_worklist.build`` reads: the name, the identity
    cells, the Family's answer in words and, while it is in force, the
    answer's latest decision (who, when, the note). A decision a later
    response from the Family broke is no longer the row's.
    """
    found = []
    # The reviewers by name, linked to their Timelines (#2259), in one read
    # for the page. The read words a reviewer by address (or the gone
    # account's wording); a Cannot contribute financially row already
    # carries Pledges' ``Actor``.
    actors = address_actors(
        row["decided_by"]
        for row in rows
        if isinstance(row.get("decided_by"), str) and row["decided_by"] != FORMER
    )
    for row in rows:
        decided_by, decided_at, note = last_decision(row)
        earlier = EARLIER if row.get("earlier") else ""
        found.append(
            row
            | {
                "name": answer_name(row),
                "family": _family(row),
                "family_duid": duid(row["family_duid"]),
                "member": (
                    clamp_name(row["member_name"]) if row.get("member_name") else ""
                ),
                "member_duid_cell": _member_duid(row),
                "family_answer": ANSWERS[row["kind"]],
                "stage_note": earlier,
                "entry_note": earlier,
                "decided_by": actors.get(decided_by, decided_by),
                "decided_at": decided_at,
                "note": note,
                # A Cannot contribute financially row is decided on Pledges:
                # no box and no icons, only a link there (R39 finding 11).
                "elsewhere": (
                    {
                        "label": OPEN_IN_PLEDGES,
                        "aria_label": f"{OPEN_IN_PLEDGES}: {answer_name(row)}",
                        "url": row["pledges_url"],
                    }
                    if row["kind"] == "cannot_give"
                    else None
                ),
            }
        )
    return found


def worklist_page(
    counts,
    query,
    table,
    action,
    *,
    mutable,
    prefix="limitations",
    testing=False,
    no_ministries=False,
):
    """The page's ``worklist`` and its table, from the placed answers.

    ``table`` is the placed rows' page (``paginate``); its rows become the
    worklist's rows. ``mutable`` is false while other campaign work holds
    the campaign: the reader is then offered no action at all, as the
    service would refuse them. ``prefix`` keeps the element ids apart where
    another page draws these rows (the Family hub's Additional tab, #2064).
    ``testing`` says the rows are the current Testing rehearsal's (#3151):
    reviewed as live ones are, under the shared notice. ``no_ministries``
    leaves out the Member columns, which a campaign without Ministries has
    nothing for (#3895).
    """
    rows = worklist_rows(table.rows)
    table = replace(table, rows=rows, method="post", action=action)
    worklist = build(
        Stream.CANNOT_PARTICIPATE,
        rows,
        frozenset({"staff"}) if mutable else frozenset(),
        prefix=prefix,
        action=action,
        columns=COLUMNS[:1] if no_ministries else COLUMNS,
        stage=query.stage,
        # Every count, so Every stage also counts a Cannot contribute row
        # at a Pledges-only stage (To enter by hand, Entered by hand), which
        # no Limitations Stage choice names (R39 finding 11).
        counts=dict(counts),
        stages=STAGES,
        items="answers",
        caption="Limitations",
        baseline=False,
        reviewer=False,
        fields=query.limitations.form_values(),
        filtered=bool(applied_filters(query.limitations)),
        filters_template="stewardship/limitations-worklist-filters.html",
        export_template="stewardship/limitations-worklist-export.html",
        # The view's address carries its Stage alone (To review is the plain
        # address), the one choice its GET takes (#2101), so a reload or a
        # bookmark after an in-place Stage change draws the same Stage.
        address=page_address(
            action,
            [("stage", "" if query.stage == Stage.TO_REVIEW.value else query.stage)],
        ),
        testing=testing,
    )
    return worklist, table


class LimitationDecisions:
    """The stream's worklist decisions in one campaign (``DecisionService``).

    ``decide`` records the decision through ``decide_limitations``, all or
    none, and returns the notice the page shows. An answer someone else (or
    the Family answering again) changed first is ``StaleDecision``.
    """

    def __init__(self, store, campaign_id):
        self.store = store
        self.campaign_id = campaign_id

    def decide(self, principal, decision):
        """Record ``decision`` for ``principal``; the notice the page shows."""
        if decision.fields:
            raise ValueError("Limitations decisions take no value.")
        answers = {item: parse_answer(item) for item in decision.versions}
        try:
            recorded = decide_limitations(
                self.store,
                principal.identity,
                self.campaign_id,
                decision.action,
                dict(decision.versions),
                note=decision.note,
                request_key=decision.key,
                bulk=decision.bulk,
            )
        except StaleItem as error:
            raise StaleDecision(notice_name(answers[error.item_id])) from None
        except IntegrityError as error:
            # Only the expected race (a second decision of the same version)
            # becomes the stale notice; any other refusal is logged and fails.
            if getattr(error.__cause__, "sqlstate", None) == UNIQUE_VIOLATION:
                raise StaleDecision() from None
            emit_failure(error, event=Event.TASK_FAILED)
            raise
        words = WORDS[decision.action].done
        if decision.action is Action.ACCEPT:
            words = accepted_words(words, {Stage.TO_HANDLE})
        elif decision.action is Action.BACK_TO_REVIEW:
            # Handled's undo leaves the answer accepted, to be handled (#4447).
            words = back_words(
                Stage.TO_REVIEW if row.decision == "none" else Stage.TO_HANDLE
                for row in recorded
            ).done
        if len(recorded) > 1:
            return f"{len(recorded):,} answers {words}"
        (answer,) = answers.values()
        return f"{notice_name(answer)} {words}"
