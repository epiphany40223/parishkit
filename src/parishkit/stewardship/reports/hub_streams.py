"""The Family hub's other streams: Ministry, Financial and the last tab (#1678).

Slices 3 and 4 of the Family information hub (admin-portal spec, "Member
tabs' Ministry joins and leaves", "Hub Financial tab" and "Hub Cannot
participate and Additional information tab"). Each tab shows the Family's
answers for its stream beside their Baseline, with each item's
review-pipeline stage from the stream's own mapping in
``parishkit.stewardship.pipeline``, so the hub holds no second comparison
that could drift from the review pages.

Only the chosen tab reads its stream (the view decides), so each read here
costs nothing on the other tabs. Every ``read_*`` function runs its
statements under the page's read guard; every ``*_rows`` / ``*_tab``
function is pure, so a unit test drives it from plain values.
"""

import json
import logging
from dataclasses import dataclass, replace

from django.db import connection
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.accounts.leader_import import ministry_names
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.pipeline import (
    Placement,
    Stage,
    cannot_participate_placement,
    financial_placement,
    information_placement,
    ministry_placement,
)
from parishkit.stewardship.responses.limitation_review import answer_id
from parishkit.stewardship.source.source_status import (
    NAME_NOT_RECORDED,
    source_status_label,
)

from .financial import (
    FinancialQuery,
    family_answers,
    giving_proof,
    select_financial,
    shape_result,
    share_cell,
)
from .financial_documents import period_years
from .hub_census import FieldRow, Subject, scope_values
from .information_worklist import UNSTORED
from .ministries import outcome_label
from .questions import answer_to
from .response_metrics import ResponseScope

# --- Member tabs: Ministry joins and leaves --------------------------------

# One Member's requests among the Family's responses in the scope (live, or
# one rehearsal's Testing answers, #3151), as Ministry requests lists them:
# each one that stands, and each Ministry's newest (#3325), with its latest
# Entered in ParishSoft tick (the tick ``workflows.roster.roster_marks``
# reads: the entry with the highest sequence), and its Member's standing in
# ParishSoft as Ministry requests reads it (#1217,
# stewardship_ministry_request_member_status_v1: NULL for an added Member),
# and whether it is set aside with its ignored New Member (#3307).
# Takes %(family)s, %(campaign)s, %(response_mode)s, %(epoch)s, %(kind)s and
# %(key)s.
MINISTRY_REQUESTS = """
SELECT q.id::text, q.ministry_duid, q.action, q.state,
    q.outcome, q.resolution_source_id IS NOT NULL,
    coalesce((SELECT e.entered FROM stewardship_ministry_roster_entry e
        WHERE e.request_id=q.id ORDER BY e.sequence DESC LIMIT 1), false),
    stewardship_ministry_request_member_status_v1(q.id),
    stewardship_ministry_request_set_aside_v1(q.id)
FROM (SELECT r.*, row_number() OVER (PARTITION BY r.ministry_duid
        ORDER BY s.family_version DESC) AS revision
    FROM stewardship_ministry_request r
    JOIN stewardship_submission s ON s.id=r.submission_id
    WHERE s.family_id=%(family)s AND s.campaign_id=%(campaign)s
        AND s.mode=%(response_mode)s
        AND s.rehearsal_epoch_id IS NOT DISTINCT FROM %(epoch)s
        AND r.entity_kind=%(kind)s AND r.entity_key=%(key)s) q
WHERE q.revision=1
    OR stewardship_ministry_request_stands_v1(q.state, q.outcome, q.parish_added)
ORDER BY q.ministry_duid, q.revision
"""
REQUEST_COLUMNS = (
    "id",
    "ministry",
    "action",
    "state",
    "outcome",
    "resolved",
    "entered",
    "member_status",
    "set_aside",
)
# Where Ministry requests lists a request whose Member ParishSoft no longer
# lists as current in the Family (#1217): under that Members choice, at its own
# Stage, while the page opens at To review. Not "only": an accepted one, still
# roster work, is listed under the default Members choice too.
NOT_CURRENT = _(
    "%(status)s: to find this request on Ministry requests, set Members to "
    "No longer in ParishSoft and Stage to Every stage"
)
# A request whose New Member Staff ignored (#3307).
SET_ASIDE = _("Set aside: this New Member is Ignored")
# The roster the Family answered from, implied by the request: a join is
# asked by a Member not in the Ministry, a leave by one in it.
BASELINES = {"join": _("Not in this Ministry"), "leave": _("In this Ministry")}
ANSWERS = {"join": _("Join"), "leave": _("Leave")}


def read_member_ministry(campaign_id, family_id, entity, scope=None):
    """The chosen Member tab's Ministry rows: one statement, three with any.

    ``entity`` is the Member's ``(entity_kind, entity_key)``, as its
    requests name it, and ``scope`` the answers that count now (live ones
    when None). The Ministry names come from the current catalog, read only
    when there is a request to name.
    """
    kind, key = entity
    scope = scope or ResponseScope(campaign_id)
    with connection.cursor() as cursor:
        cursor.execute(
            MINISTRY_REQUESTS,
            {"family": family_id, "campaign": campaign_id, "kind": kind, "key": key}
            | scope_values(scope),
        )
        rows = [dict(zip(REQUEST_COLUMNS, values, strict=True)) for values in cursor]
    names = ministry_names([row["ministry"] for row in rows]) if rows else {}
    return ministry_rows(rows, names)


def ministry_rows(rows, names):
    """One ``FieldRow`` per request in force, by Ministry name.

    ``rows`` are ``MINISTRY_REQUESTS`` rows and ``names`` each Ministry
    DUID's display name. A superseded or cancelled request is history, not
    shown; a decided one carries its outcome's words as Ministry requests
    shows them. A request whose Member ParishSoft no longer lists as current
    (#1217) keeps its stage but says where Ministry requests lists it, since
    its default list leaves it out. One set aside with its ignored New Member
    (#3307) is at History, where Ministry requests lists it, and says why.
    """
    shown = []
    for row in rows:
        placement = _placed(
            ministry_placement,
            "hub_ministry_stage",
            state=row["state"],
            outcome=row["outcome"],
            source_resolved=row["resolved"],
            roster_entered=row["entered"],
        )
        if placement is not None and placement.stage is Stage.HISTORY:
            continue
        aside = row.get("set_aside")
        if aside:
            placement = Placement(Stage.HISTORY)
        shown.append(
            FieldRow(
                label=names.get(row["ministry"], ""),
                answer=str(ANSWERS.get(row["action"], row["action"])),
                changed=True,
                baseline=str(BASELINES.get(row["action"], "")),
                placement=placement,
                note=str(SET_ASIDE)
                if aside
                else member_note(row) or outcome_label(row["outcome"], row["action"]),
                item_id=row.get("id", ""),
            )
        )
    return tuple(sorted(shown, key=lambda row: row.label.casefold()))


def member_note(row):
    """The note for a request whose Member is not current in ParishSoft, or ""."""
    status = source_status_label(row.get("member_status"))
    return str(NOT_CURRENT % {"status": status}) if status else ""


def _placed(mapping, shaping, **state):
    """An item's ``Placement`` from its stream's mapping, or None.

    A mapping refuses a state the SQL guards never store. One such row must
    not take the whole Family page down, so it is logged and shown with no
    stage, as on the census tabs.
    """
    try:
        return mapping(**state)
    except ValueError as error:
        emit_failure(
            error,
            event=Event.REPORT_SHAPING_FAILED,
            level=logging.WARNING,
            shaping=shaping,
        )
        return None


# --- Financial tab ----------------------------------------------------------


@dataclass(frozen=True)
class HubFinancial:
    """The Financial tab: the Family's current pledge, if it has one.

    ``pledge`` is the pledge item (a ``Subject`` whose ``addition`` row
    carries the item's one stage and whose rows are its fields), None when
    the Family's current response has no financial answers. ``available``
    is False when the report's inputs cannot be read now. ``contributions``
    is the ParishSoft Contributed sum (a ``MoneyAmount``), ``years`` the
    comparison period's years and ``through`` the giving data's last day.
    ``cannot_give`` says the Family answered Cannot contribute financially
    (a Limitations answer too, which the review wizard's Limitations Family
    page shows by this pledge, #2123).
    """

    pledge: Subject | None = None
    available: bool = True
    contributions: object = None
    years: str = ""
    through: object = None
    cannot_give: bool = False


def read_hub_financial(campaign, family_duid, *, parish_name, scope=None):
    """The Financial tab, read as Financial stewardship detail reads it.

    The completeness proof (two statements), then the report's own
    selection, unpaged and narrowed by the Family's DUID (its search also
    matches longer DUIDs and names, so only the Family's own row is kept),
    then the configurations the answers were given under, which word the
    share methods. ``scope`` is the answers that count now (live ones when
    None, #3151), which the selection reads.
    """
    proof = giving_proof(campaign)
    # The Family's own row whatever its status today (historical, #2324):
    # the hub is a lookup, not a population report.
    query = FinancialQuery(scope="historical", search=str(family_duid))
    result = select_financial(campaign.pk, query, proof, scope=scope)
    if result is None or result.get("disabled") or result.get("unavailable"):
        return HubFinancial(available=False)
    result["rows"] = [
        row for row in result["rows"] if row["family_duid"] == family_duid
    ]
    if not result["rows"]:
        # Nothing to word: skip the configurations' read.
        return HubFinancial()
    # The tab shows the Family's own answer, with an Edit's Reviewer's value
    # beside it (hub_actions), where the selection has the values in force
    # (#2196).
    result = shape_result(
        family_answers(result),
        campaign_id=campaign.pk,
        parish_name=parish_name,
        configuration=campaign.active_configuration.values,
    )
    return financial_tab(result["rows"][0], result["metadata"])


def frequency_words(label, installment=""):
    """A pledge's Frequency cell: its word with its installment ("Monthly
    ($100.00 each)"), or the word alone without one ("No frequency")."""
    if not installment:
        return str(label)
    return str(
        _("%(frequency)s (%(installment)s each)")
        % {"frequency": label, "installment": installment}
    )


def financial_tab(row, metadata):
    """The pledge item from one shaped Financial stewardship row.

    ``row`` is a ``shape_result`` row and ``metadata`` its result's. The
    pledge is one item with one stage (``financial_placement``); only the
    annual amount has a ParishSoft Baseline.
    """
    years = period_years(metadata["comparison_start"], metadata["comparison_end"])
    if row["cannot_give"]:
        amount = str(_("Cannot contribute financially"))
    else:
        amount = row["annual"].display
    frequency = frequency_words(
        row["frequency_label"],
        row["installment"].display if row["installment"].available else "",
    )
    # Each method by its short label, the full one its tooltip (#2198).
    shares = share_cell(row["shares"], "; ") or str(_("None chosen"))
    if years:
        pledge_label = _("Annual pledge (ParishSoft %(years)s)") % {"years": years}
    else:
        pledge_label = _("Annual pledge")
    rows = (
        FieldRow(
            str(pledge_label), amount, True, baseline=row["source_pledge"].display
        ),
        FieldRow(str(_("Frequency")), frequency, True, baseline_read=False),
        FieldRow(str(_("Share methods")), shares, True, baseline_read=False),
    )
    stage = FieldRow(
        str(_("Pledge")),
        "",
        True,
        placement=financial_placement(),
        # The pledge item's id, its Family's current response (Pledges' row
        # id), for its row actions (#2064).
        item_id=str(row.get("id", "")),
    )
    return HubFinancial(
        Subject("financial", str(_("Financial stewardship")), rows, addition=stage),
        contributions=row["source_contributions"],
        years=years,
        through=metadata["giving_through"],
        cannot_give=bool(row["cannot_give"]),
    )


# --- Additional tab (cannot participate and Additional information) -------

# The Family's current response in the scope, with its cannot-attend and
# per-Member cannot-participate answers and its Additional information
# answer, and the Family's current Additional information item (the newest
# current, actionable one of its responses in the scope). The live
# response is the Family's effective one (the one the Limitations and
# Additional information pages read); a Testing one is the Family's latest
# in the rehearsal (#3151), which has no item when it came before migration
# 0238 (``information_testing``). The last three columns are everybody whose
# Ministries that response's page did not ask about (``card_answers.with_unseen``,
# #3490), and everybody whose "cannot participate" counts now, perhaps from an
# earlier response, as Limitations lists them (#3497), and the answers to the
# parish's own questions (#1063). Takes %(family)s, %(campaign)s,
# %(response_mode)s and %(epoch)s (``scope_values``).
OTHER = """
SELECT s.answers->'cannot_attend' = 'true'::jsonb,
    coalesce(s.answers->'service', '{}'::jsonb)::text,
    a.id, a.text, a.disposition, a.follow_up_needed, a.followed_up_at IS NOT NULL,
    nullif(s.answers->>'additional_information', ''),
    coalesce(s.card_answers->'not_asked', '[]'::jsonb)::text,
    (SELECT coalesce(jsonb_agg(jsonb_build_array(g.kind, g.member_key)), '[]')::text
        FROM stewardship_limitations_given_v1(s.id) g WHERE g.kind<>'family'),
    coalesce(s.answers->'questions', '{}'::jsonb)::text
FROM stewardship_family_campaign i
JOIN stewardship_submission s ON s.id=CASE WHEN %(epoch)s::uuid IS NULL
        THEN i.effective_submission_id
        ELSE (SELECT t.id FROM stewardship_submission t
            WHERE t.family_id=i.id AND t.campaign_id=i.campaign_id
                AND t.mode=%(response_mode)s AND t.rehearsal_epoch_id=%(epoch)s
            ORDER BY t.family_version DESC LIMIT 1) END
    AND s.mode=%(response_mode)s AND s.campaign_id=i.campaign_id
LEFT JOIN LATERAL (
    SELECT a.id, a.text, a.disposition, a.follow_up_needed, a.followed_up_at
    FROM stewardship_additional_information a
    JOIN stewardship_submission t ON t.id=a.submission_id
    WHERE t.family_id=i.id AND t.campaign_id=i.campaign_id
        AND t.mode=%(response_mode)s
        AND t.rehearsal_epoch_id IS NOT DISTINCT FROM %(epoch)s
        AND a.disposition='current_actionable'
    ORDER BY t.family_version DESC
    LIMIT 1
) a ON true
WHERE i.id=%(family)s AND i.campaign_id=%(campaign)s
"""
OTHER_COLUMNS = (
    "cannot_attend",
    "service",
    "item",
    "text",
    "disposition",
    "follow_up_needed",
    "followed_up",
    "answer",
    "not_asked",
    "unable",
    "questions",
)


@dataclass(frozen=True)
class HubOther:
    """The last tab: its fields (a ``Subject``) and the current item's id.

    ``subject`` is None before the Family's first response in the scope
    shown. ``item``
    is the current Additional information item's id, None without one.
    ``information`` says the campaign has Additional information, whose
    words the panel shows only then. ``actions`` are the worklists whose
    dialogs the tab's row actions open.
    """

    subject: Subject | None = None
    item: object = None
    information: bool = False
    # The worklists whose row actions the tab's answers offer (Limitations'
    # and Additional information's, ``hub_actions.other_tab``, #2064).
    actions: tuple = ()
    # The parish's own questions in its order, each as ``(its words, the answer's,
    # blank)`` in the words of Answers to your questions (``questions.answer_to``,
    # #1063). Nobody reviews them, so they have no stage and no action.
    questions: tuple = ()


def read_hub_other(
    campaign_id,
    family_id,
    members,
    *,
    ministry,
    information,
    family_duid=None,
    scope=None,
    questions=(),
):
    """The last tab's answers: one statement.

    ``members`` are the hub's Member subjects (their labels and entities,
    from the census read the page already made); ``ministry`` and
    ``information`` say whether those streams are in the campaign.
    ``family_duid``, when given, names each answer's Limitations item
    (``other_tab``). ``scope`` is the answers that count now (live ones
    when None). ``questions`` are the campaign's own, for a caller that shows
    their answers.
    """
    scope = scope or ResponseScope(campaign_id)
    with connection.cursor() as cursor:
        cursor.execute(
            OTHER, {"family": family_id, "campaign": campaign_id} | scope_values(scope)
        )
        found = cursor.fetchone()
    if found is None:
        return HubOther(information=information)
    row = dict(zip(OTHER_COLUMNS, found, strict=True))
    for name in ("service", "not_asked", "unable", "questions"):
        row[name] = json.loads(row[name])
    return other_tab(
        row,
        members,
        ministry=ministry,
        information=information,
        family_duid=family_duid,
        epoch=scope.rehearsal_epoch_id,
        questions=questions,
    )


def other_tab(
    row,
    members,
    *,
    ministry,
    information,
    family_duid=None,
    epoch=None,
    questions=(),
):
    """The last tab's rows from one ``OTHER`` row, in form order.

    A Yes to a cannot answer is an item (``cannot_participate_placement``);
    a No is unchanged. A Yes that a later response does not answer for shows
    too (#3497). Each Member's answer is labelled as its tab is, in
    tab order; one for a Member without a tab is ``unnamed`` until
    ``hub_actions.other_tab`` gives it Limitations' name. The current
    Additional information item is staged by ``information_placement``;
    without one, Additional information is unchanged ("None given").
    ``epoch`` is the Testing rehearsal the response is of (None for a live
    one, #3151): one from before migration 0238 made no item, so its own
    Additional information answer is shown in the item's place, at the stage an
    item nobody has decided yet is at, To review, with no action and the reason
    after its stage (``information_worklist.UNSTORED``). With ``family_duid``
    each Yes carries its Limitations item id, which names the rehearsal, and
    the current item its own, for their row actions (#2064). Each of
    ``questions`` is listed with its answer, beside the rows (#1063).
    """

    def item(kind, key=""):
        """The Limitations item id of one answer, or "" without the DUID."""
        return answer_id(family_duid, kind, key, epoch=epoch) if family_duid else ""

    rows = [
        cannot_row(
            _("Cannot attend Mass or prayer services"),
            row["cannot_attend"],
            item("family"),
        )
    ]
    if ministry:
        service = row["service"] or {}
        labels = {subject.entity: subject.label for subject in members}
        answered = {
            (kind, key): (entry or {}).get("cannot_serve") is True
            for kind, group in (
                ("member", "members"),
                ("proposed_member", "proposed_members"),
            )
            for key, entry in (service.get(group) or {}).items()
        } | {tuple(entity): True for entity in row.get("unable") or ()}
        # Tab order first, then any Member without a tab.
        order = {subject.entity: place for place, subject in enumerate(members)}
        # Nobody answered No for a person the submitted page did not ask about.
        not_asked = set(row.get("not_asked") or ())
        for entity in sorted(
            answered, key=lambda entity: (order.get(entity, len(order)), entity)
        ):
            unable = answered[entity]
            if entity[1] in not_asked and not unable:
                continue
            name = labels.get(entity) or str(NAME_NOT_RECORDED)
            drawn = cannot_row(participate_label(name), unable, item(*entity))
            rows.append(replace(drawn, unnamed=entity not in labels))
    if information:
        label = str(_("Additional information"))
        if row["item"] is None and epoch is not None and row.get("answer"):
            placement = _placed(
                information_placement,
                "hub_information_stage",
                disposition="current_actionable",
                follow_up_needed=False,
                followed_up=False,
            )
            # The reason it offers no action, under its stage, as the list
            # says it (#3151).
            rows.append(
                FieldRow(
                    label,
                    row["answer"],
                    True,
                    baseline_read=False,
                    placement=placement,
                    note=str(UNSTORED),
                )
            )
        elif row["item"] is None:
            rows.append(FieldRow(label, str(_("None given"))))
        else:
            placement = _placed(
                information_placement,
                "hub_information_stage",
                disposition=row["disposition"],
                follow_up_needed=row["follow_up_needed"],
                followed_up=row["followed_up"],
            )
            rows.append(
                FieldRow(
                    label,
                    row["text"],
                    True,
                    baseline_read=False,
                    placement=placement,
                    item_id=str(row["item"]),
                )
            )
    subject = Subject("other", str(_("Additional")), tuple(rows))
    asked = []
    for question in questions:
        _key, words, blank = answer_to(question, row.get("questions"))
        asked.append((question["words"], words, blank))
    return HubOther(subject, row["item"], information, questions=tuple(asked))


def participate_label(name):
    """What a Member's Cannot participate row is called."""
    return str(_("Cannot participate in Ministries: %(name)s") % {"name": name})


def cannot_row(label, yes, item_id=""):
    """One cannot answer: a Yes is a To review item, a No is unchanged.

    ``item_id`` is the Yes's Limitations item id, for its row actions.
    """
    if yes:
        return FieldRow(
            str(label),
            str(_("Yes")),
            True,
            baseline_read=False,
            placement=cannot_participate_placement(),
            item_id=item_id,
        )
    return FieldRow(str(label), str(_("No")))
