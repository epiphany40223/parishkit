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
from dataclasses import dataclass

from django.db import connection
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.accounts.leader_import import ministry_names
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.pipeline import (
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
    shape_result,
    share_cell,
)
from .financial_documents import period_years
from .hub_census import FieldRow, Subject, scope_values
from .ministries import outcome_label
from .response_metrics import ResponseScope

# --- Member tabs: Ministry joins and leaves --------------------------------

# Each Ministry's newest request for one Member among the Family's
# responses in the scope (live, or one rehearsal's Testing answers, #3151;
# ``responses.ministry_requests.request_index``'s rule, restated
# because that function takes the response work lock), with its latest
# Entered in ParishSoft tick (the tick ``workflows.roster.roster_marks``
# reads: the entry with the highest sequence), and its Member's standing in
# ParishSoft as Ministry requests reads it (#1217,
# stewardship_ministry_request_member_status_v1: NULL for an added Member).
# Takes %(family)s, %(campaign)s, %(response_mode)s, %(epoch)s, %(kind)s and
# %(key)s.
MINISTRY_REQUESTS = """
SELECT DISTINCT ON (r.ministry_duid) r.id::text, r.ministry_duid, r.action, r.state,
    r.outcome, r.resolution_source_id IS NOT NULL,
    coalesce((SELECT e.entered FROM stewardship_ministry_roster_entry e
        WHERE e.request_id=r.id ORDER BY e.sequence DESC LIMIT 1), false),
    stewardship_ministry_request_member_status_v1(r.id)
FROM stewardship_ministry_request r
JOIN stewardship_submission s ON s.id=r.submission_id
WHERE s.family_id=%(family)s AND s.campaign_id=%(campaign)s
    AND s.mode=%(response_mode)s AND s.rehearsal_epoch_id IS NOT DISTINCT FROM %(epoch)s
    AND r.entity_kind=%(kind)s AND r.entity_key=%(key)s
ORDER BY r.ministry_duid, s.family_version DESC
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
)
# Where Ministry requests lists a request whose Member ParishSoft no longer
# lists as current in the Family (#1217): only under that Status choice.
NOT_CURRENT = _(
    "%(status)s: Ministry requests lists this request only with Status set "
    "to Members no longer in ParishSoft"
)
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
    its default list leaves it out.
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
        shown.append(
            FieldRow(
                label=names.get(row["ministry"], ""),
                answer=str(ANSWERS.get(row["action"], row["action"])),
                changed=True,
                baseline=str(BASELINES.get(row["action"], "")),
                placement=placement,
                note=member_note(row) or outcome_label(row["outcome"], row["action"]),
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
    share methods. ``scope`` is the answers that count now: a Testing scope
    is read by ``read_testing_financial``, since the report's selection
    reads live answers only.
    """
    if scope is not None and scope.mode == "testing":
        return read_testing_financial(
            campaign, family_duid, scope, parish_name=parish_name
        )
    proof = giving_proof(campaign)
    # The Family's own row whatever its status today (historical, #2324):
    # the hub is a lookup, not a population report.
    query = FinancialQuery(scope="historical", search=str(family_duid))
    filters = query.sql_filters()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_financial_report_v1(%s,%s::jsonb,NULL,NULL)::text",
            [campaign.pk, json.dumps({"filters": filters, "proof": proof})],
        )
        value = cursor.fetchone()
    result = json.loads(value[0]) if value and value[0] else {"unavailable": True}
    if result.get("disabled") or result.get("unavailable"):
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


# The Family's latest response in one Testing rehearsal (#3151), with its
# pledge as the report's selection words a row with no Edit in force: the
# annual pledge as canonical text, the financial answers, the configuration
# answered under, whether Staff entered it, and the rehearsal's first
# submission. Takes %(campaign)s, %(duid)s, %(response_mode)s and %(epoch)s.
TESTING_PLEDGE = """
SELECT s.id::text, s.annual_pledge::numeric(24,2)::text,
    s.answers->'financial', s.configuration_id::text, s.entered_by_id IS NOT NULL,
    s.submitted_at, (SELECT min(f.submitted_at) FROM stewardship_submission f
        WHERE f.family_id=s.family_id AND f.mode=s.mode
            AND f.rehearsal_epoch_id=s.rehearsal_epoch_id)
FROM stewardship_family_campaign i
JOIN stewardship_submission s ON s.family_id=i.id AND s.campaign_id=i.campaign_id
WHERE i.campaign_id=%(campaign)s AND i.family_duid=%(duid)s
    AND s.mode=%(response_mode)s AND s.rehearsal_epoch_id=%(epoch)s
ORDER BY s.family_version DESC
LIMIT 1
"""


def read_testing_financial(campaign, family_duid, scope, *, parish_name):
    """The Financial tab of a Testing rehearsal's answers (#3151).

    Financial stewardship's selection (``stewardship_financial_report_v1``)
    reads live answers only, so the hub reads the Family's latest Testing
    response itself (``TESTING_PLEDGE``) and its ParishSoft pledges and
    contributions for the comparison period as the Family form reads them
    (``load_financial_inputs``, the same completeness rule), then words them
    through the report's own ``shape_result``, so the tab reads as in
    Production. A Testing pledge has no review yet, so no Edit is in force.
    """
    from parishkit.stewardship.responses.inputs import FormInputsUnavailable
    from parishkit.stewardship.responses.source_inputs import load_financial_inputs
    from parishkit.stewardship.source.snapshot_models import SourceCurrent

    values = campaign.active_configuration.values
    with connection.cursor() as cursor:
        cursor.execute(
            TESTING_PLEDGE,
            {"campaign": campaign.pk, "duid": family_duid} | scope_values(scope),
        )
        found = cursor.fetchone()
    # The latest response, as the report's effective one: without financial
    # answers there is no pledge to show.
    if found is None or found[2] is None:
        return HubFinancial()
    financial = found[2]
    financial = json.loads(financial) if isinstance(financial, str) else financial
    snapshot = SourceCurrent.objects.values_list("snapshot_id", flat=True).first()
    if snapshot is None:
        return HubFinancial(available=False)
    try:
        giving = load_financial_inputs(
            snapshot, family_duid, configuration=values, campaign_id=campaign.pk
        )
    except FormInputsUnavailable:
        return HubFinancial(available=False)
    result = shape_result(
        testing_pledge_result(found, financial, giving, values, family_duid),
        campaign_id=campaign.pk,
        parish_name=parish_name,
        configuration=values,
    )
    return financial_tab(result["rows"][0], result["metadata"])


def testing_pledge_result(found, financial, giving, values, family_duid):
    """One Testing pledge as the report's selection would return it (#3151).

    ``found`` is ``TESTING_PLEDGE``'s row, ``financial`` its decoded
    financial answers, ``giving`` the Family's ``FinancialInputs`` (its
    ParishSoft pledge and contribution totals, unavailable without a proven
    giving read) and ``values`` the campaign configuration's values. The
    row carries the keys ``shape_result`` reads, with no Edit in force.
    """
    pledge_id, annual, _answers, configuration_id, staff, submitted, first = found
    row = {
        "id": pledge_id,
        "family_duid": family_duid,
        "annual_pledge": annual,
        "frequency": financial.get("frequency") or None,
        "cannot_give": financial.get("cannot_give") is True,
        "shares": financial.get("shares") or {},
        "configuration_id": configuration_id,
        "family_answer": None,
        "edited": False,
        "staff_entered": staff,
        "submitted_at": submitted.isoformat(),
        "first_submitted_at": first.isoformat(),
        "pledge_total": giving.pledge.canonical,
        "contribution_total": giving.contributions.canonical,
    }
    window = values.get("financial") or {}
    through = giving.observation.through_date if giving.observation else None
    return {
        "rows": [row],
        # One Family's row: the summary and the data's date are not shown,
        # but the shaping reads their keys.
        "summary": {"frequencies": {}, "shares": {}, "annual_total": annual},
        "metadata": {
            "comparison_start": window.get("comparison_start"),
            "comparison_end": window.get("comparison_end"),
            "source_as_of": submitted.isoformat(),
            "giving_through": through.isoformat() if through else None,
        },
    }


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
# in the rehearsal (#3151), which has no item, since a Testing response
# makes none (``responses.followup``). Takes %(family)s, %(campaign)s,
# %(response_mode)s and %(epoch)s (``scope_values``).
OTHER = """
SELECT s.answers->'cannot_attend' = 'true'::jsonb,
    coalesce(s.answers->'service', '{}'::jsonb)::text,
    a.id, a.text, a.disposition, a.follow_up_needed, a.followed_up_at IS NOT NULL,
    nullif(s.answers->>'additional_information', '')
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
)


@dataclass(frozen=True)
class HubOther:
    """The last tab: its fields (a ``Subject``) and the current item's id.

    ``subject`` is None before the Family's first response in the scope
    shown. ``item``
    is the current Additional information item's id, None without one.
    ``ministry`` says the campaign has Ministry stewardship, whose
    Limitations page the panel links to, and ``information`` that it has
    Additional information, whose page and words the panel shows only then.
    ``actions`` are the worklists whose dialogs the tab's row actions open.
    """

    subject: Subject | None = None
    item: object = None
    ministry: bool = False
    information: bool = False
    # The worklists whose row actions the tab's answers offer (Limitations'
    # and Additional information's, ``hub_actions.other_tab``, #2064).
    actions: tuple = ()


def read_hub_other(
    campaign_id,
    family_id,
    members,
    *,
    ministry,
    information,
    family_duid=None,
    scope=None,
):
    """The last tab's answers: one statement.

    ``members`` are the hub's Member subjects (their labels and entities,
    from the census read the page already made); ``ministry`` and
    ``information`` say whether those streams are in the campaign.
    ``family_duid``, when given, names each answer's Limitations item
    (``other_tab``). ``scope`` is the answers that count now (live ones
    when None).
    """
    scope = scope or ResponseScope(campaign_id)
    with connection.cursor() as cursor:
        cursor.execute(
            OTHER, {"family": family_id, "campaign": campaign_id} | scope_values(scope)
        )
        found = cursor.fetchone()
    if found is None:
        return HubOther(ministry=ministry, information=information)
    row = dict(zip(OTHER_COLUMNS, found, strict=True))
    row["service"] = json.loads(row["service"])
    return other_tab(
        row,
        members,
        ministry=ministry,
        information=information,
        family_duid=family_duid,
        testing=scope.mode == "testing",
    )


def other_tab(row, members, *, ministry, information, family_duid=None, testing=False):
    """The last tab's rows from one ``OTHER`` row, in form order.

    A Yes to a cannot answer is an item (``cannot_participate_placement``);
    a No is unchanged. Each Member's answer is labelled as its tab is, in
    tab order; a Member the response answered for without a tab is named
    as an unnamed Member is. The current Additional information item is
    staged by ``information_placement``; without one, Additional
    information is unchanged ("None given"). With ``testing`` (a Testing
    response, which makes no item, #3151) the response's own Additional
    information answer, if any, is shown in the item's place, at the stage
    an item nobody has saved yet is at, To review. With ``family_duid``
    each Yes carries its Limitations item id and the current item its own,
    for their row actions (#2064).
    """

    def item(kind, key=""):
        """The Limitations item id of one answer, or "" without the DUID."""
        return answer_id(family_duid, kind, key) if family_duid else ""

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
        answered = [
            (("member" if group == "members" else "proposed_member", key), entry)
            for group in ("members", "proposed_members")
            for key, entry in (service.get(group) or {}).items()
        ]
        # Tab order first, then any Member without a tab.
        order = {subject.entity: place for place, subject in enumerate(members)}
        answered.sort(key=lambda item: (order.get(item[0], len(order)), item[0]))
        for entity, entry in answered:
            name = labels.get(entity) or str(NAME_NOT_RECORDED)
            rows.append(
                cannot_row(
                    _("Cannot participate in Ministries: %(name)s") % {"name": name},
                    (entry or {}).get("cannot_serve") is True,
                    item(*entity),
                )
            )
    if information:
        label = str(_("Additional information"))
        if row["item"] is None and testing and row.get("answer"):
            placement = _placed(
                information_placement,
                "hub_information_stage",
                disposition="current_actionable",
                follow_up_needed=False,
                followed_up=False,
            )
            rows.append(
                FieldRow(
                    label, row["answer"], True, baseline_read=False, placement=placement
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
    return HubOther(subject, row["item"], ministry, information)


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
