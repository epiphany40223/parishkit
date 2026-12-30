"""Census changes: the worklist of reported census changes for ParishSoft (#528).

Every census change a Family reported becomes a proposed-change row (one per
atomic request, ``responses/proposals.py``). This report reads those rows for
one campaign's live responses (or, while the site is in Testing mode, the
current rehearsal's, read-only, #3151), as they are, and words them for the
Admin and
Staff who carry them into ParishSoft, by hand or by publication: who and what
changed, ParishSoft's value now, the Family's answer and any Administrator
edit, how the change reaches ParishSoft, and a status derived from the row's
decision and execution (reports spec, "Census change rows"). It adds no state
of its own and changes nothing.

The rows are read with one parameterised query on the web login, which may
read the proposal, submission and source tables (``responses/grants.py``);
filtering, sorting and wording happen here, in memory, as the Limitations report
does, so they are plain functions a unit test can call.
"""

import io
import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace

from django.db import connection
from django.utils.datastructures import MultiValueDict

from parishkit.stewardship.accounts.policy import Capability, allows
from parishkit.stewardship.campaigns.read_guards import ReadUnavailable
from parishkit.stewardship.pipeline import (
    TERMINAL_STAGES,
    TERMS,
    Decision,
    Placement,
    Stage,
    census_addition_placement,
    census_by_hand,
    census_placement,
)
from parishkit.stewardship.responses.census import (
    FAMILY_FIELDS,
    address_editor,
    country_name,
)
from parishkit.stewardship.responses.census_additions import ADDED_PREFIX
from parishkit.stewardship.responses.census_resolution import updates_on
from parishkit.stewardship.responses.census_review import (
    ADDRESS_FIELDS,
    FIELDS,
    edit_limit,
    editable,
    resolvable,
)
from parishkit.stewardship.responses.comparison import (
    ADDRESS_COMPONENTS,
    ValueKind,
    phone_record,
    value_key,
)
from parishkit.stewardship.responses.effective import ORDINARY_KINDS
from parishkit.stewardship.responses.home_address import holds_answer
from parishkit.stewardship.responses.member_census import (
    MEMBER_FIELDS,
    browser_value,
    gender_word,
)
from parishkit.stewardship.responses.member_requests import REQUEST_FIELDS
from parishkit.stewardship.responses.merge import KnownValue
from parishkit.stewardship.responses.publication import encode_member_value
from parishkit.stewardship.responses.refresh_checks import (
    FINAL_EXECUTIONS,
    check_states,
)
from parishkit.stewardship.responses.reviewed import searched
from parishkit.stewardship.responses.taken_back import NO_REPORT, says_no_report
from parishkit.stewardship.source.household import entity_order
from parishkit.stewardship.source.source_status import (
    MEMBER_STATUS_HEADING,
    NAME_NOT_RECORDED,
    STATUS_HEADING,
    family_status,
    source_status_label,
)
from parishkit.stewardship.web import dates
from parishkit.stewardship.web.content import bounded_text
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.exports import csv_cell, csv_writer
from parishkit.stewardship.web.presentation import duid
from parishkit.stewardship.web.review_worklist import (
    ALREADY_HELD,
    NOT_SEEN,
    stage_line,
)

from . import testing_files
from .file_data_age import data_details, data_lines
from .file_filters import filter_line
from .response_metrics import answers_read

# Plain labels for "What changed", from the census forms' own field labels.
LABELS = {
    **{field.name: field.label for field in FAMILY_FIELDS},
    **{field.name: field.label for field in MEMBER_FIELDS},
    **{field.name: field.label for field in REQUEST_FIELDS},
    "new_member": "New Member",
}
MEMBER_LABELS = {field.name: field.label for field in MEMBER_FIELDS}

# Statuses in the order the filter lists them; the first three are the work
# still open. History rows (superseded or cancelled) appear only on request.
STATUSES = {
    "to_review": "To review",
    "to_do": "To do",
    "conflict": "Conflict",
    "being_published": "Being published",
    "published": "Published",
    "already": "Already in ParishSoft",
    "entered": "Entered by hand",
    "ignored": "Ignored",
    "superseded": "Superseded",
    "cancelled": "Cancelled",
}
HISTORY = frozenset({"superseded", "cancelled"})
# The review worklist's Stage filter (#1683): the stages a census change
# reaches, in the order the filter lists them, then History (superseded and
# cancelled rows) and Every stage, which counts everything but History.
# Entered incorrectly and the Not seen in ParishSoft flag come from the
# refresh checks (#1689); the flag is a choice of its own, after the stages.
STAGES = (
    Stage.TO_REVIEW,
    Stage.CONFLICT,
    Stage.READY_TO_UPDATE,
    Stage.UPDATING,
    Stage.TO_ENTER_BY_HAND,
    Stage.ENTERED_BY_HAND,
    Stage.ENTERED_INCORRECTLY,
    Stage.UPDATED,
    Stage.CONFIRMED,
    Stage.IGNORED,
)
EVERY_STAGE = "all"
# The Stage choice the page opens on (#2331): To review and Conflict
# together, the two stages that need a person and that the menu's badge and
# Home count (``OPEN_STAGES``), so the page opens on the number they show.
OPEN_CHOICE = "to_review_conflict"
OPEN_CHOICE_LABEL = f"{Stage.TO_REVIEW.label} and {Stage.CONFLICT.label}"
STAGE_CHOICES = (
    OPEN_CHOICE,
    *(stage.value for stage in STAGES),
    NOT_SEEN,
    Stage.HISTORY.value,
    EVERY_STAGE,
)
# The history line of a change a Family's same answer reopened over an
# accepted ParishSoft value (the review pipeline's resubmission rule, #1683).
REOPENED = (
    "Reopened: the Family answered again, so the earlier Accept over"
    " ParishSoft's changed value no longer counts."
)
# The line under a row's stage (#1749): why a refresh put an Updated in
# ParishSoft change back in Conflict, and the Member DUID a New Member's
# mark named.
REFRESH_CONFLICT = "ParishSoft no longer holds the update."
MEMBER_DUID = "ParishSoft Member DUID {}."
# The lines of an ignored change and of the one the parish added for it (#1710),
# and of an addition whose field the Family has an open change of too.
IN_PLACE = "Added in place of an ignored change."
OVERLAP = (
    "The Family has an open change of this field too: accepting that one "
    "withdraws this one."
)
IN_ITS_PLACE = "Added in its place: {}"
# What a Family's answer did to a value entered in ParishSoft (#3281), under the
# stage of the entered change, and with that value under the stage of the change
# that takes it back. A change the parish added is the parish's own, so the
# Family turns it down rather than withdraws it.
WITHDRAWN_ENTERED = "Withdrawn by the Family after it was entered"
TURNED_DOWN_ENTERED = "Turned down by the Family after it was entered"
# What to do about it, on the change that takes the value back, until a refresh
# finds ParishSoft holding that change's own value. The entered value may never
# have been typed, or ParishSoft may have a third one by now.
CHECK_PARISHSOFT = "Check ParishSoft and correct it if needed."
# What Ignore on that change leaves as it is, said in its dialog.
IGNORE_KEEPS = "If ParishSoft still shows {}, it stays there."
# The same for a report the Family took back (#3292). A death date is named as
# any value is.
REPORT_KEEPS = {
    "moved_household": "If ParishSoft still shows this Member as no longer in the"
    " household, that stays.",
    "deceased_status": "If ParishSoft still shows this Member as deceased, that stays.",
    "new_member": "If ParishSoft still lists this person, they stay there.",
}
# The same for a New Member, whose Ministry requests go with them (#3307).
REQUESTS_SET_ASIDE = (
    "Any Ministry requests from this person are set aside too: nobody can accept"
    " them. Undo this, and they come back as they were. A request already marked"
    " Entered by hand stays."
)
# The Family's answer on a New Member the Family took back.
REMOVED_BY_FAMILY = "Removed by the Family"
# A Family's answer that is blank, as a file words it (#4277): someone typing from
# the file would take an empty cell, or a card without the line, for nothing to do.
BLANK = "(blank)"
# What follows it, or a birth date's Unknown, where someone has a value to remove.
REMOVE = "remove it in ParishSoft"
# The same where nobody could read whether ParishSoft has a value.
REMOVE_ANY = "remove any value in ParishSoft"
# What such a change is called wherever it is named, so that no row, dialog or
# Timeline line about it reads as the report itself ("Accepted: Deceased").
REPORT_TAKEN_BACK = "{} (taken back by the Family)"
NEW_MEMBER_TAKEN_BACK = "{} (removed by the Family)"
# A terminal execution is the outcome, whatever the decision says.
TERMINAL = {
    "published": "published",
    "resolved_upstream": "already",
    "resolved_external": "entered",
    "superseded": "superseded",
    "cancelled": "cancelled",
}
STATUS_CHOICES = ("open", *[key for key in STATUSES if key not in HISTORY], "all")
ROUTES = ("any", "automatic", "by_hand")
KINDS = ("any", "contact", "moved", "deceased", "new_member")
# The download's columns: the page's columns, names and order (#932), so
# Member DUID sits right after Who in every format. ParishSoft status follows
# Family, blank unless the data no longer has it: the page's badge beside the
# name has a column of its own in a file (#1216). Member's ParishSoft status
# follows Who in the same way, for the badge the page shows beside a Member
# no longer active and living in the Family (rule 4, #1738; #1752). Baseline
# stands before the answer that changes it, as on the page (#4322). The
# latest Entered in ParishSoft, Ignore or Reopen (#528) follows Submitted, as
# on the page: who, when and its note.
HEADINGS = (
    "Family",
    STATUS_HEADING,
    "Family DUID",
    "Who",
    MEMBER_STATUS_HEADING,
    "Member DUID",
    "What changed",
    "ParishSoft now",
    "Baseline",
    "Family's answer",
    "Reviewer's value",
    "How it reaches ParishSoft",
    "Stage",
    "Submitted",
    "Recorded by",
    "Recorded at",
    "Note",
)
# The PDF's card for one change (``pdf_design.CardLayout``, #4042), titled by its
# Family: whose detail it is, then the change with its values together, then its
# route and history. Seventeen columns can't keep a phone or an email whole.
PDF_LINES = (
    ("Who", "Member DUID"),
    ("What changed",),
    ("ParishSoft now", "Baseline"),
    ("Family's answer", "Reviewer's value"),
    ("Stage", "How it reaches ParishSoft"),
    ("Submitted", "Recorded by", "Recorded at", "Note"),
    (STATUS_HEADING, MEMBER_STATUS_HEADING),
)
PRIVACY = "Sensitive parish report. Share only with authorized recipients."
# The report's name: the PDF's page title, the XLSX sheet and workbook title.
TITLE = "Census changes"


@dataclass(frozen=True, repr=False)
class CensusQuery:
    """The page's filters; identifying search text travels only in POST bodies.

    ``stage`` is the review worklist's Stage filter (#1683), which the page
    always sends (To review and Conflict by default, ``OPEN_CHOICE``,
    #2331); when it is set, ``status`` and ``history`` are not used. Without
    a Stage they filter by status, whose "open" default is To do and
    Conflict, plus To review for an Administrator: the live read takes every
    status and History (``census_change_views``). The page has no date
    filter (#1888); the view drops a stale one's fields unread
    (``review_worklist.drop_retired_dates``).
    """

    search: str = ""
    stage: str = ""
    status: str = "open"
    history: str = ""
    route: str = "any"
    kind: str = "any"

    @classmethod
    def parse(cls, parameters):
        """Accept only single bounded values from the closed choices."""
        if type(parameters) is dict:
            parameters = MultiValueDict(
                {key: [value] for key, value in parameters.items()}
            )
        query = cls(**filters(parameters, allowed=set(cls.__dataclass_fields__)))
        bounded_text(query.search)
        if (
            query.status not in STATUS_CHOICES
            or (query.stage and query.stage not in STAGE_CHOICES)
            or query.history not in {"", "yes"}
            or query.route not in ROUTES
            or query.kind not in KINDS
        ):
            raise ValueError("Invalid census change filter.")
        return query

    def form_values(self):
        """Values for CSRF-protected re-submission and downloads."""
        return {name: getattr(self, name) for name in self.__dataclass_fields__}


def source_emails(change, snapshot):
    """SQL for the addresses ``snapshot`` holds for an email change's Member.

    ``change`` is the change's alias. A JSON list as text, for ``source_text``
    (#4364); NULL for any other field, and where the snapshot has none.
    """
    return f"""CASE WHEN {change}.entity_kind='member' AND {change}.field='email' THEN (
        SELECT jsonb_agg(e->>'value')::text
        FROM stewardship_snapshot_contact held
        JOIN stewardship_source_contact contact ON contact.id=held.payload_id
        CROSS JOIN LATERAL jsonb_array_elements(contact.canonical::jsonb->'emails') e
        WHERE held.snapshot_id={snapshot}
            AND held.source_key='member:'||{change}.entity_key) END"""


# One row per proposal of this campaign's responses in one answers scope
# (the unnamed-Family words, then the scope's submission mode and rehearsal
# epoch, then the campaign and the Family twice; #3151). Family names come
# from the current ParishSoft source as "Surname, heads", built by the shared
# SQL lookup (migration 0045's stewardship_family_display_name_v1, the twin of
# snapshot_family_names), so the page, its search and sort and the downloads
# name a Family as every Admin table does (#932); a
# Member's name is the Family's own corrected one first, then the parish
# record's. A Family the source no longer has reads as NULL, which the page
# marks "Not in ParishSoft"; one without a usable name reads as the shared
# "Name not recorded in ParishSoft" (the first parameter, #1216).
ROWS = f"""
SELECT p.id::text, p.entity_kind, p.entity_key, p.field,
    p.baseline_available, p.baseline_value::text, p.submitted_value::text,
    p.current_available, p.current_value::text, p.admin_value_set,
    p.admin_value::text,
    p.handling, p.decision, p.execution, s.submitted_at, f.family_duid,
    stewardship_family_display_name_v1(sc.snapshot_id, f.family_duid, %s)
        AS family_name,
    coalesce(nullif(btrim(concat_ws(' ',
            nullif(btrim(s.answers->'members'->p.entity_key->>'first_name'),''),
            nullif(btrim(s.answers->'members'->p.entity_key->>'last_name'),''))),''),
        nullif(btrim(concat_ws(' ',
            nullif(btrim(sm.canonical::jsonb->>'firstName'),''),
            nullif(btrim(sm.canonical::jsonb->>'lastName'),''))),'')) AS member_name,
    sc.snapshot_id,
    p.version, latest.action, latest.note, latest.created_at, latest.email,
    -- A Family's same answer that replaced an approval resting on an
    -- accepted ParishSoft value (#528, ADM-09.03): the base was not carried,
    -- so the change came back to review, which the page says (#1683).
    EXISTS (SELECT 1 FROM stewardship_proposed_change pr
        JOIN stewardship_proposal_review base ON base.proposal_id=pr.id
            AND base.accepted_base AND base.accepted_source_id=pr.current_source_id
        WHERE pr.superseded_by_id=p.id AND pr.decision='approved'
          -- The same answer again: a different one is a new request.
          AND stewardship_refresh_value_key_v1(p.field,pr.submitted_value)
              IS NOT DISTINCT FROM
              stewardship_refresh_value_key_v1(p.field,p.submitted_value)
          AND NOT EXISTS (SELECT 1 FROM stewardship_proposal_review later
              WHERE later.proposal_id=pr.id
                AND later.expected_version>base.expected_version
                AND later.decision<>'approved')) AS reopened,
    -- A Member change's Member standing in the current data, by the shared
    -- status (#1217): a change whose Member left the Family keeps its stage
    -- (rule 4, #1738), and the Who cell shows the shared badge for it.
    CASE WHEN p.entity_kind='member' THEN stewardship_member_source_status_v1(
        sc.snapshot_id, p.entity_key, f.family_duid) END AS member_status,
    -- The response's place in its Family's order, which tells a final change
    -- a later response replaced (#1737).
    s.family_version,
    -- The ParishSoft Member DUID a New Member's latest mark named (#1749).
    latest.member_duid,
    -- Whether a refresh put this Updated in ParishSoft change back in
    -- Conflict (#1749): its latest check says so and no review has decided
    -- it since.
    p.execution='conflict' AND coalesce((
        SELECT true
        FROM (SELECT k.outcome, k.item_version
            FROM stewardship_refresh_check k WHERE k.proposal_id=p.id
            ORDER BY k.created_at DESC, k.id DESC LIMIT 1) k
        WHERE k.outcome='conflict'
          AND NOT EXISTS (SELECT 1 FROM stewardship_proposal_review v
              WHERE v.proposal_id=p.id AND v.expected_version>k.item_version)),
        false) AS refresh_conflict,
    -- When the change was made, on the database's clock as an addition's
    -- own time is: an Entered by hand addition covers only changes made
    -- before it (``link_additions``, #2008).
    p.created_at,
    -- For the Member's place in its Family only (``entity_order``, #3259).
    sm.canonical::jsonb->>'memberType', sm.canonical::jsonb->>'birthdate',
    -- The entered value this change takes back (#3281), the change or the
    -- parish's addition it was entered for, and whether the latest refresh
    -- started to read ParishSoft after the Family answered (one that started
    -- before may have read it before the entry).
    taken.change_id::text, taken.addition_id::text, taken.entered_value::text,
    coalesce(latest_read.started_at>p.created_at,false) AS refreshed_since,
    -- Each address ParishSoft holds now, held when the current value was stored
    -- and held at the answer (#4364). The change's pins keep the last two.
    {source_emails("p", "sc.snapshot_id")},
    {source_emails("p", "p.current_source_id")},
    {source_emails("p", "s.validation_source_id")}
    -- A new column needs its name in COLUMNS.
FROM stewardship_campaign c
LEFT JOIN stewardship_source_current sc ON sc.singleton
LEFT JOIN stewardship_source_snapshot latest_read ON latest_read.id=sc.snapshot_id
-- One answers scope (#3151): live answers (mode 'live', no epoch), or one
-- Testing rehearsal's ('test' and its epoch), never both.
JOIN stewardship_submission s ON s.campaign_id=c.id AND s.mode=%s
    AND s.rehearsal_epoch_id IS NOT DISTINCT FROM %s::uuid
JOIN stewardship_proposed_change p ON p.submission_id=s.id
JOIN stewardship_family_campaign f ON f.id=s.family_id
LEFT JOIN stewardship_snapshot_member mm ON p.entity_kind='member'
    AND mm.snapshot_id=sc.snapshot_id AND mm.source_key=p.entity_key
LEFT JOIN stewardship_source_member sm ON sm.id=mm.payload_id
-- The latest Staff or Admin resolution or Administrator review (#528),
-- with who made it. Each advances the proposal's version, so the two
-- histories never share one.
LEFT JOIN LATERAL (
    SELECT h.action, h.note, h.created_at, u.email, h.member_duid
    FROM (
        SELECT r.action, r.note, r.created_at, r.actor_id, r.expected_version,
            r.member_duid
        FROM stewardship_proposal_resolution r WHERE r.proposal_id=p.id
        UNION ALL
        SELECT v.decision, v.note, v.created_at, v.actor_id, v.expected_version,
            NULL
        FROM stewardship_proposal_review v WHERE v.proposal_id=p.id
    ) h
    LEFT JOIN stewardship_portal_user u ON u.id=h.actor_id
    ORDER BY h.expected_version DESC LIMIT 1
) latest ON true
-- Only a By hand change whose answer was ParishSoft's value can be one. The
-- test comes first (OFFSET 0 and the field read from it keep it there), so
-- that no other row pays for the call, and is in a CASE so that none pays for
-- the comparison.
LEFT JOIN LATERAL (
    SELECT t.* FROM (
        SELECT p.field WHERE CASE WHEN p.handling='manual'
                AND p.baseline_available AND p.entity_kind IN ('family','member')
            THEN stewardship_refresh_value_key_v1(p.field,p.baseline_value)
                IS NOT DISTINCT FROM
                stewardship_refresh_value_key_v1(p.field,p.submitted_value)
            ELSE false END
        OFFSET 0) asked
    CROSS JOIN LATERAL stewardship_census_entry_taken_back_v1(
        s.id, p.entity_kind, p.entity_key, asked.field) t
    -- A report about a Member taken back (#3292). Only a change that says No or
    -- nothing can be one, and few do.
    UNION ALL
    SELECT r.change_id, NULL::uuid, r.entered_value FROM (
        SELECT p.field WHERE p.handling='manual'
            AND coalesce(p.submitted_value,'null'::jsonb)
                IN ('null'::jsonb,'false'::jsonb)
            AND (p.entity_kind='proposed_member' OR p.entity_kind='member'
                AND p.field IN ('moved_household','deceased_status','death_date'))
        OFFSET 0) asked
    CROSS JOIN LATERAL stewardship_census_report_taken_back_v1(
        s.id, p.entity_kind, p.entity_key, asked.field) r
) taken ON true
WHERE c.id=%s AND p.handling<>'report-only'
    AND (%s::uuid IS NULL OR f.id=%s::uuid)
ORDER BY f.family_duid, s.submitted_at, p.entity_kind,
    p.entity_key, p.field
"""
# One row per census change the parish added (#1710), named as ROWS names
# a change: the Family from the shared lookup, a Member from the current
# ParishSoft source (an addition has no Family answer to take a name from).
# Its creator, the note and its latest later step (Entered by hand,
# withdrawn, or reopened by Back to review, #1840) with that step's
# sequence come with it, and last ParishSoft's value of the field now, read
# from the current data as the refresh checks read a change's (#3714), since an
# addition stores none. Takes the unnamed-Family words, the campaign, the
# Family (or NULL) twice and the rehearsal epoch (NULL for live ones).
ADDITION_ROWS = f"""
SELECT a.id::text, a.entity_kind, a.entity_key, a.field, a.value::text,
    a.in_place_of_id::text, a.created_at, a.baseline::text, f.family_duid,
    stewardship_family_display_name_v1(sc.snapshot_id, f.family_duid, %s)
        AS family_name,
    nullif(btrim(concat_ws(' ',
        nullif(btrim(sm.canonical::jsonb->>'firstName'),''),
        nullif(btrim(sm.canonical::jsonb->>'lastName'),''))),'') AS member_name,
    sc.snapshot_id, u.email, a.note, r.action, r.note, r.created_at, ru.email,
    r.sequence, sm.canonical::jsonb->>'memberType',
    sm.canonical::jsonb->>'birthdate',
    stewardship_refresh_census_source_v1(
        sc.snapshot_id, a.family_id, a.entity_kind, a.entity_key, a.field)::text,
    {source_emails("a", "sc.snapshot_id")},
    {source_emails("a", "a.baseline_source_id")}
    -- A new column needs its name in ADDITION_COLUMNS.
FROM stewardship_census_addition a
JOIN stewardship_family_campaign f ON f.id=a.family_id
LEFT JOIN stewardship_source_current sc ON sc.singleton
LEFT JOIN stewardship_snapshot_member mm ON a.entity_kind='member'
    AND mm.snapshot_id=sc.snapshot_id AND mm.source_key=a.entity_key
LEFT JOIN stewardship_source_member sm ON sm.id=mm.payload_id
LEFT JOIN LATERAL (SELECT * FROM stewardship_census_addition_resolution x
    WHERE x.addition_id=a.id ORDER BY x.sequence DESC LIMIT 1) r ON true
LEFT JOIN stewardship_portal_user u ON u.id=a.actor_id
LEFT JOIN stewardship_portal_user ru ON ru.id=r.actor_id
WHERE f.campaign_id=%s AND (%s::uuid IS NULL OR f.id=%s::uuid)
    -- One answers scope (#3151), as ROWS reads: live additions (no epoch),
    -- or those added in one Testing rehearsal.
    AND stewardship_addition_rehearsal_v1(f.id, a.created_at)
        IS NOT DISTINCT FROM %s::uuid
ORDER BY f.family_duid, a.created_at, a.entity_kind, a.entity_key, a.field
"""
ADDITION_COLUMNS = (
    "id",
    "entity_kind",
    "entity_key",
    "field",
    "value",
    "in_place_of",
    "created_at",
    "baseline",
    "family_duid",
    "family_name",
    "member_name",
    "snapshot_id",
    "added_by",
    "added_note",
    "step",
    "step_note",
    "step_at",
    "step_by",
    "step_sequence",
    "member_type",
    "member_birthdate",
    "current",
    "now_emails",
    "baseline_emails",
)
# How an addition's state reads as a proposal's execution, so the shared
# shaping words it (``status``: To do, Entered by hand, Cancelled).
ADDITION_EXECUTION = {
    "open": "pending",
    "reopened": "pending",
    "entered": "resolved_external",
    "withdrawn": "cancelled",
}
COLUMNS = (
    "id",
    "entity_kind",
    "entity_key",
    "field",
    "baseline_available",
    "baseline_value",
    "submitted_value",
    "current_available",
    "current_value",
    "admin_value_set",
    "admin_value",
    "handling",
    "decision",
    "execution",
    "submitted_at",
    "family_duid",
    "family_name",
    "member_name",
    "snapshot_id",
    "version",
    "resolution_action",
    "resolution_note",
    "resolution_at",
    "resolution_by",
    "reopened",
    "member_status",
    "family_version",
    "resolution_member",
    "refresh_conflict",
    "created_at",
    "member_type",
    "member_birthdate",
    "taken_change",
    "taken_addition",
    "taken_value",
    "refreshed_since",
    "now_emails",
    "stored_emails",
    "baseline_emails",
)

# The menu's open count (#585, #1590; admin_context.OPEN_COUNTS embeds it):
# ROWS's rows, by the four columns ``status`` reads, each group with its
# size, as JSON text. Its FROM and WHERE are ROWS's without the joins that
# only name a row (they are LEFT joins, so they never add or drop one), so
# ``group_stages`` places exactly the rows the page places.
# Takes ``%(campaign)s`` and ``answers_parameters``' scope.
OPEN_GROUPS = """
SELECT coalesce(jsonb_agg(jsonb_build_array(
        g.handling, g.entity_kind, g.decision, g.execution, g.n)), '[]')::text
FROM (
    SELECT p.handling, p.entity_kind, p.decision, p.execution, count(*) AS n
    FROM stewardship_campaign c
    JOIN stewardship_submission s ON s.campaign_id=c.id AND s.mode=%(answers_mode)s
        AND s.rehearsal_epoch_id IS NOT DISTINCT FROM %(answers_epoch)s::uuid
    JOIN stewardship_proposed_change p ON p.submission_id=s.id
    JOIN stewardship_family_campaign f ON f.id=s.family_id
    WHERE c.id=%(campaign)s AND p.handling<>'report-only'
    GROUP BY 1, 2, 3, 4
) g
"""


# The stages at which a Family's change is still open: decided, or still
# to be, but not yet in ParishSoft. An addition of the same field beside one
# says so (#1710).
OPEN_CHANGE_STAGES = frozenset(
    stage.value
    for stage in (
        Stage.TO_REVIEW,
        Stage.CONFLICT,
        Stage.READY_TO_UPDATE,
        Stage.UPDATING,
        Stage.TO_ENTER_BY_HAND,
    )
)
# The stages the menu and Home count (``group_stages`` places them).
OPEN_STAGES = frozenset({Stage.TO_REVIEW, Stage.CONFLICT})


def group_stages(groups, *, updates_on):
    """``OPEN_GROUPS``' decoded groups counted by stage value (#2101).

    ``groups`` are ``[handling, entity_kind, decision, execution, count]``
    lists, each placed by ``census_placement``, the mapping the page itself
    places rows with, so a count cannot drift from the page's stages. The
    menu and Home count the groups at To review or Conflict
    (``OPEN_STAGES``), for every role that may read the page
    (Administrator decision, 2026-10-18); My review work's cards show each
    stage before a change's step. ``updates_on`` is whether the ParishSoft
    update is on (#3713). Ready to update is not in the menu's
    count: Update ParishSoft and the manual-entry report own it. An edited
    value never changes a stage, so the groups need not carry it. The
    groups hold no refresh check, so a final change is counted at its
    execution's stage: the stages after a step are read from the checks
    (``entered_stages``). A state the mapping does not place raises
    ValueError.
    """
    counts = Counter()
    for handling, entity_kind, decision, execution, count in groups:
        placement = census_placement(
            decision=decision,
            execution=execution,
            handling=handling,
            entity_kind=entity_kind,
            admin_value_set=False,
            updates_on=updates_on,
        )
        counts[placement.stage.value] += count
    return dict(counts)


# My review work's read of the changes Entered by hand that may now be
# Entered incorrectly or Not seen in ParishSoft (#2101; ``review_work.
# COUNTS`` embeds it): each entered change no later response of its Family
# replaced (``census_rows``' latest, ``refresh_checks.replaced``), with its
# version, as ``[id, version]`` lists. ``entered_stages`` places them.
# Takes ``%(campaign)s`` and ``answers_parameters``' scope.
ENTERED = """
SELECT coalesce(jsonb_agg(jsonb_build_array(p.id::text, p.version)), '[]')
FROM stewardship_submission s
JOIN stewardship_proposed_change p ON p.submission_id=s.id
WHERE s.campaign_id=%(campaign)s AND s.mode=%(answers_mode)s
    AND s.rehearsal_epoch_id IS NOT DISTINCT FROM %(answers_epoch)s::uuid
    AND p.handling<>'report-only' AND p.execution='resolved_external'
    AND NOT EXISTS (
        SELECT 1 FROM stewardship_submission ls
        JOIN stewardship_proposed_change lp ON lp.submission_id=ls.id
        WHERE ls.campaign_id=s.campaign_id AND ls.mode=s.mode
            AND ls.rehearsal_epoch_id IS NOT DISTINCT FROM s.rehearsal_epoch_id
            AND ls.family_id=s.family_id AND ls.family_version>s.family_version
            AND lp.handling<>'report-only' AND lp.entity_kind=p.entity_kind
            AND lp.entity_key IS NOT DISTINCT FROM p.entity_key
            AND lp.field=p.field)
"""
# My review work's read of the parish's additions (#1710, #2101): how many
# are at each latest step (None before any), as ``[step, count]`` lists,
# which ``addition_state`` names. Takes ``%(campaign)s`` and
# ``answers_parameters``' scope.
ADDITION_STEPS = """
SELECT coalesce(jsonb_agg(jsonb_build_array(g.step, g.n)), '[]')
FROM (
    SELECT r.action AS step, count(*) AS n
    FROM stewardship_census_addition a
    JOIN stewardship_family_campaign f ON f.id=a.family_id
    LEFT JOIN LATERAL (SELECT x.action FROM stewardship_census_addition_resolution x
        WHERE x.addition_id=a.id ORDER BY x.sequence DESC LIMIT 1) r ON true
    WHERE f.campaign_id=%(campaign)s
        AND stewardship_addition_rehearsal_v1(f.id, a.created_at)
            IS NOT DISTINCT FROM %(answers_epoch)s::uuid
    GROUP BY 1
) g
"""


def answers_parameters(scope):
    """The menu's and My review work's count parameters for ``scope`` (#3151).

    ``answers_mode`` is how submissions spell it and ``answers_epoch`` its
    rehearsal: live answers (None) unless the caller counts a Testing
    rehearsal's (a ``ResponseScope``), so a count is of one scope only.
    """
    mode, epoch = answers_read(scope)
    return {"answers_mode": mode, "answers_epoch": epoch}


def addition_state(step):
    """A parish-added change's state from its latest later step (None: none).

    Back to review (``reopened``) leaves it open again (#1840).
    """
    return "open" if step in (None, "reopened") else step


def addition_stages(steps):
    """``ADDITION_STEPS``' decoded groups counted by stage value (#2101)."""
    counts = Counter()
    for step, count in steps:
        counts[census_addition_placement(addition_state(step)).stage.value] += count
    return dict(counts)


def entered_stages(entered):
    """Entered incorrectly and Not seen in ParishSoft counts (#2101).

    ``entered`` are ``ENTERED``' ``[id, version]`` lists. Each change's
    refresh checks at its version place it as ``census_rows`` places it: a
    check that found a third value makes it Entered incorrectly, and an
    Entered by hand one still unseen after enough full refreshes carries
    the Not seen flag (``NOT_SEEN``, counted beside its stage, as the Stage
    choice counts it). Two queries, none without an entered change.
    """
    versions = {key: version for key, version in entered}
    counts = Counter()
    for state in check_states(proposals=list(versions), versions=versions).values():
        if state.outcome == "entered_incorrectly":
            counts[Stage.ENTERED_INCORRECTLY.value] += 1
        elif state.not_seen(True):
            counts[NOT_SEEN] += 1
    return dict(counts)


JSON_COLUMNS = (
    "baseline_value",
    "submitted_value",
    "current_value",
    "admin_value",
    "taken_value",
    "now_emails",
    "stored_emails",
    "baseline_emails",
)


def census_changes(campaign_id, query, principal, *, family=None, scope=None):
    """Read, word and filter the campaign's census changes for Admin or Staff.

    ``family`` (a Family record id) reads only that Family's changes: the
    Family hub's (#2064). Every rule that compares a change with others
    compares it with its own Family's, so the narrowing changes no row.
    ``scope`` is the answers scope read (live answers when None; #3151): a
    Testing rehearsal's changes, with those the parish added in it.
    """
    if not allows(principal, Capability.VIEW_CENSUS):
        raise PermissionError("Census changes are unavailable.")
    administrator = allows(principal, Capability.PUBLISH_CENSUS)
    changes = census_rows(campaign_id, family=family, scope=scope)
    added = addition_rows(campaign_id, family=family, scope=scope)
    result = select(changes + added, query, administrator=administrator)
    # What the worklist's Add needs from every row, whatever the filters:
    # the ignored changes an addition may be added in place of, and each
    # one's addition, which its history line names (#1710).
    result["replaceable"] = [
        (
            row["id"],
            f"{row['label']} for {row['who']}, Family DUID {row['family_duid']}",
        )
        for row in changes
        if row["stage"] == Stage.IGNORED.value
    ]
    result["replacements"] = link_additions(changes, added)
    # The reader's pipeline roles on the census stream (the review
    # worklist's icons and bulk bar follow them): Staff hold the census
    # capability, an Administrator also publishes.
    result["roles"] = frozenset(
        role
        for role, capability in (
            ("staff", Capability.MANUAL_CENSUS),
            ("administrator", Capability.PUBLISH_CENSUS),
        )
        if allows(principal, capability)
    )
    return result


def _key(row):
    """A row's Family, Member (or Family) and field."""
    return (row["family_duid"], row["entity_kind"], row["entity_key"], row["field"])


def link_additions(changes, added):
    """Tie the parish's additions to the Family's changes of the same field.

    Returns each ignored change's additions made in place of it (its
    history line names them), and marks rows in place: an open addition
    whose field the Family has an open change of too (``overlap``, from a
    later response); a change Accept or Edit would accept that has an open
    addition of its field (``withdraws``: the addition's field and value,
    which accepting it withdraws, #2041); and an ignored or terminal change
    a standing addition
    of its field covers (``covered``: it is not sent back to review while
    that addition is open, so the field never has two open changes, #1710,
    #1840, nor while one added after it is Entered by hand, which the
    Family's reviewed form draws over it, #2008). An entered addition the
    Family turned down says so (``entry_note``, #3281).
    """
    replacements = {}
    turned_down = {row.get("taken_addition") for row in changes}
    for row in added:
        if row["id"].removeprefix(ADDED_PREFIX) in turned_down:
            row["entry_note"] = f"{TURNED_DOWN_ENTERED}."
            # Blank, as on an entered change the Family withdrew (``shape``).
            row |= {"parishsoft_read": False, "parishsoft_now": ""}
            row["now_in_question"] = False
        if row["in_place_of"] and row["stage"] != Stage.HISTORY.value:
            replacements.setdefault(row["in_place_of"], []).append(
                f"{row['label']}: {row['edited']}"
            )
    # An open addition whose field the Family has an open change of too (a
    # later response asked again): the row says so, so one is withdrawn.
    asked = {_key(row) for row in changes if row["stage"] in OPEN_CHANGE_STAGES}
    for row in added:
        key = _key(row)
        row["overlap"] = row["stage"] == Stage.TO_ENTER_BY_HAND.value and key in asked
    # Accepting the Family's change withdraws its field's open addition (a
    # field has at most one), so the Accept and Edit dialogs name it.
    open_added = {
        _key(row): f"{row['label']} ({row['edited']})"
        for row in added
        if row["stage"] == Stage.TO_ENTER_BY_HAND.value
    }
    for row in changes:
        row["withdraws"] = (
            open_added.get(_key(row), "")
            if row["stage"] in (Stage.TO_REVIEW.value, Stage.CONFLICT.value)
            else ""
        )
    # An ignored change, or one whose terminal step Back to review would
    # undo (#1840), that a standing addition of its field covers is not
    # sent back to review (``census_resolution.covered_by_addition``
    # refuses it too): an open addition covers every change of its field,
    # and an Entered by hand one the changes made before it was added.
    # Each field's covering additions, by when each was added (None: open).
    covering = {}
    for row in added:
        if row["stage"] == Stage.TO_ENTER_BY_HAND.value:
            covering.setdefault(_key(row), []).append(None)
        elif row["stage"] == Stage.ENTERED_BY_HAND.value:
            covering.setdefault(_key(row), []).append(row["created_at"])
    for row in changes:
        row["covered"] = (
            row["stage"] == Stage.IGNORED.value
            or Stage(row["stage"]) in TERMINAL_STAGES
        ) and any(
            at is None or (row["created_at"] is not None and at > row["created_at"])
            for at in covering.get(_key(row), ())
        )
    return replacements


def census_rows(campaign_id, *, family=None, scope=None):
    """Every census change of the campaign, read and worded, unfiltered.

    ``family`` (a Family record id) narrows the read to that Family's
    changes, for the Family hub (#2064). ``scope`` is the answers scope
    read (a ``ResponseScope``; live answers when None): Census changes
    passes the answers that count now (#3151). The caller has checked who
    may read them. Update ParishSoft (#528)
    reads its plan's values from these rows, so both pages word a change
    the same way.
    """
    response_mode, epoch = answers_read(scope)
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM stewardship_campaign WHERE id=%s", [campaign_id])
        if cursor.fetchone() is None:
            raise ReadUnavailable("Census change inputs are unavailable.")
        cursor.execute(
            ROWS,
            [NAME_NOT_RECORDED, response_mode, epoch, campaign_id, family, family],
        )
        rows = [dict(zip(COLUMNS, values, strict=True)) for values in cursor]

    # The refresh checks (#1689) of the final changes, which place them: only
    # those at the change's current version, since a mark made again over
    # Entered incorrectly moves it on and the checks before no longer count
    # (#1737).
    # A final change a later response of the Family replaced (the same field
    # answered again; ``refresh_checks.replaced``) is history and placed by
    # its execution alone.
    def key(row):
        """The Family's field a change answers."""
        return (row["family_duid"], row["entity_kind"], row["entity_key"], row["field"])

    latest = {}
    for row in rows:
        latest[key(row)] = max(latest.get(key(row), 0), row["family_version"])
    final = [
        row
        for row in rows
        if row["execution"] in FINAL_EXECUTIONS
        and row["family_version"] == latest[key(row)]
    ]
    checks = check_states(
        proposals=[row["id"] for row in final],
        versions={row["id"]: row["version"] for row in final},
    )
    for row in rows:
        # JSON values arrive as text (cast in ROWS), whatever the driver's
        # own JSON handling, and are decoded once here.
        for name in JSON_COLUMNS:
            row[name] = None if row[name] is None else json.loads(row[name])
        row["check"] = checks.get(row["id"])
        # A New Member's ID correction (#1773) is not offered on history.
        row["replaced"] = row["family_version"] != latest[key(row)]
    withdrawn = {row["taken_change"] for row in rows if row["taken_change"]}
    for row in rows:
        row["withdrawn_entered"] = row["id"] in withdrawn
    # Each response's changes by the Member's place in the Family, then field.
    # ROWS gives a Family's responses oldest first.
    updates = updates_on()
    return sorted(
        (shape(row, updates_on=updates) for row in rows),
        key=lambda row: (row["family_duid"], row["submitted_at"], row["place"]),
    )


def _place(row):
    """Where a read row's subject stands in its Family's lists (#3259).

    The Family first, then its Members in household order. The Member's type
    and birth date are taken out of the row: no page or file shows them.
    """
    return entity_order(
        row["entity_kind"],
        row["entity_key"],
        row.pop("member_type", None),
        row.pop("member_birthdate", None),
    )


def addition_rows(campaign_id, *, family=None, scope=None):
    """Every census change the parish added in the campaign, worded (#1710).

    ``family`` narrows it to one Family and ``scope`` chooses the live ones
    or a Testing rehearsal's, as ``census_rows``'s do. The
    caller has checked who may read them. Each is shaped as a change is
    (``shape_addition``), so the page, its filters and the downloads treat
    both alike.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            ADDITION_ROWS,
            [
                NAME_NOT_RECORDED,
                campaign_id,
                family,
                family,
                None if scope is None else scope.rehearsal_epoch_id,
            ],
        )
        rows = [dict(zip(ADDITION_COLUMNS, values, strict=True)) for values in cursor]
    return [shape_addition(row) for row in rows]


def shape_addition(raw):
    """Word one parish-added change as ``shape`` words a Family's change.

    It reads as a change that is accepted with a reviewer's value and no
    Family's answer, By hand (nothing writes an addition to ParishSoft
    until #1688), in the stage ``census_addition_placement`` gives it:
    To enter by hand while open (or reopened by Back to review, #1840),
    then Entered by hand, or History once withdrawn. Its version is 1
    before any later step, then its latest step's sequence plus one. Its
    last decision is that step, else the Add itself (who, when, the
    note). Its Submitted time is when it was added, and its Baseline
    ParishSoft's value then, where the source could read it. ParishSoft now
    is the current data's value, shown until the addition is withdrawn: no
    refresh checks an addition, so Staff compare the two by eye (#3714).
    """
    step = raw["step"]
    state = addition_state(step)
    value = json.loads(raw["value"])
    # ParishSoft's value when the change was added, where it could be read.
    baseline = json.loads(raw["baseline"]) if raw["baseline"] else {}
    known = baseline.get("available") is True
    current = json.loads(raw["current"]) if raw["current"] else {}
    read = current.get("available") is True
    now = current.get("value") if read else None
    if raw["field"] == "gender":
        # ParishSoft gives a code (M), and the addition stores the word (#1621).
        now = gender_word(now)
    elif isinstance(now, dict) and "display" in now:
        # SQL built this phone's record. The compare rules refuse one that
        # differs from Python's own, which must not stop the whole list.
        now = phone_record(now["display"])
    shown = shape(
        {
            "id": ADDED_PREFIX + raw["id"],
            "entity_kind": raw["entity_kind"],
            "entity_key": raw["entity_key"],
            "field": raw["field"],
            "baseline_available": known,
            "baseline_value": baseline.get("value") if known else None,
            "submitted_value": None,
            "current_available": read,
            "current_value": now,
            "now_emails": json.loads(raw["now_emails"] or "null"),
            "baseline_emails": json.loads(raw["baseline_emails"] or "null"),
            "admin_value_set": True,
            "admin_value": value,
            "handling": "manual",
            "decision": "approved",
            "execution": ADDITION_EXECUTION[step or "open"],
            "submitted_at": raw["created_at"],
            "created_at": raw["created_at"],
            "family_duid": raw["family_duid"],
            "family_name": raw["family_name"],
            "member_name": raw["member_name"],
            "snapshot_id": raw["snapshot_id"],
            "member_type": raw.get("member_type"),
            "member_birthdate": raw.get("member_birthdate"),
            "version": (raw["step_sequence"] or 0) + 1,
            "resolution_action": raw["step"] or "added",
            "resolution_note": raw["step_note"] if raw["step"] else raw["added_note"],
            "resolution_at": raw["step_at"] if raw["step"] else raw["created_at"],
            "resolution_by": raw["step_by"] if raw["step"] else raw["added_by"],
            "reopened": False,
            "added": True,
        },
        # No update run carries an addition, whatever the setting.
        updates_on=False,
    )
    placement = census_addition_placement(state)
    return shown | {
        "in_place_of": raw["in_place_of"],
        "placement": placement,
        "stage": placement.stage.value,
        "stage_label": placement.stage.label,
        # No Family's answer here is no report taken back (#3292).
        "label": field_label(raw["field"]),
        "now_in_question": read and placement.stage is not Stage.HISTORY,
        # Nothing but its own later step: no review, edit or conflict.
        "family_answer": "",
        "editor": None,
        "resolvable": False,
    }


def automatic(row, *, updates_on):
    """Whether the update run, not a person, carries this change to ParishSoft.

    The resolution service applies the same rule (``pipeline.census_by_hand``):
    never while the ParishSoft update is off (``updates_on`` False, #3713), nor
    for a field the API cannot write, nor for a Family address (review pipeline
    spec, "Family addresses").
    """
    return not census_by_hand(
        row["handling"], row["entity_kind"], updates_on=updates_on
    )


def status(row):
    """The row's status key, from its decision and execution.

    A terminal execution decides first, since it is the outcome; then an
    ignored decision; then the execution. A pending automatic change no
    Administrator has decided yet is To review; other pending rows, and a
    failed publication, are To do. "Automatic" is here what the API could
    write, so an undecided change stays To review while the ParishSoft update
    is off (#3713).
    """
    execution, decision = row["execution"], row["decision"]
    if execution in TERMINAL:
        return TERMINAL[execution]
    if decision == "ignored":
        return "ignored"
    if execution == "queued":
        return "being_published"
    if execution == "conflict":
        return "conflict"
    writable = automatic(row, updates_on=True)
    if execution == "pending" and decision == "unreviewed" and writable:
        return "to_review"
    return "to_do"


def kind(row):
    """The kind-of-change filter's group for the row."""
    if row["field"] == "new_member":
        return "new_member"
    if row["field"] == "moved_household":
        return "moved"
    if row["field"] in {"deceased_status", "death_date"}:
        return "deceased"
    return "contact"


def display(value):
    """A stored value as plain text: an address on one line with its country's
    name, a Member's name and details, Yes or No for a choice, and an empty
    string for none."""
    if value is None:
        return ""
    if type(value) is bool:
        return "Yes" if value else "No"
    if isinstance(value, list):
        return "; ".join(display(item) for item in value)
    if not isinstance(value, dict):
        return str(value)
    if "display" in value:
        # A phone keeps its own display alongside its comparison key.
        return display(value["display"])
    if set(value) <= set(ADDRESS_COMPONENTS):
        value = value | {"country": country_name(display(value.get("country")))}
        return ", ".join(
            display(value[part]) for part in ADDRESS_COMPONENTS if value.get(part)
        )
    if set(value) <= set(MEMBER_LABELS):
        name = " ".join(
            display(value[part])
            for part in ("first_name", "last_name")
            if value.get(part)
        )
        details = [
            f"{MEMBER_LABELS[key]}: {field_text(key, item)}"
            for key, item in value.items()
            if key not in {"first_name", "last_name"} and display(item)
        ]
        return "; ".join(part for part in (name, *details) if part)
    return "; ".join(f"{key}: {display(item)}" for key, item in value.items())


def field_text(field, value):
    """``display`` of a value of ``field``, as Staff type it into ParishSoft.

    Several email addresses are stored with commas, but ParishSoft separates them
    only by ";": typed with commas they are one address that is not valid (#3717).
    """
    if field == "email":
        value = encode_member_value(field, value)
    return display(value)


def source_text(field, value, *held):
    """``field_text`` of ParishSoft's own value, with its own separator (#4364).

    Two addresses that ParishSoft holds with a comma are one that is not valid,
    but the stored value reads the same as two valid ones, which are joined with
    a comma too. Only the contact records tell them apart: ``held`` are the lists
    of addresses read from them (``source_emails``), and the first that gives
    this value is shown, each address as it is. Where none does (the record is
    gone, or ParishSoft has another value since), it reads as an answer does.
    """
    for addresses in held:
        if addresses and ", ".join(sorted(addresses)) == value:
            return "; ".join(sorted(addresses))
    return field_text(field, value)


def member_duid(row):
    """The ParishSoft Member DUID a Member row is about, else None.

    A Member change's entity key is the Member's DUID (the snapshot's source
    key). A proposed Member has no DUID yet and a household change is about
    the Family, so both give None; a key that is not a plain integer (which
    the schema does not produce) gives None rather than a broken page.
    """
    key = row["entity_key"]
    if row["entity_kind"] != "member" or not (key.isascii() and key.isdecimal()):
        return None
    return int(key)


def editor(row):
    """What a row's Edit draws on the review worklist (#1683), or None.

    The editor starts with the value carried forward (the reviewer's value,
    else the Family's answer), in the form the Family form shows it, but
    several email addresses as ``field_text`` words them. A
    Family address is ``census.address_editor``'s (its parts, the country
    shown and both State controls' values); a Member field is a date, a
    choice or text no longer than the field takes (for an Automatic change,
    ParishSoft's request schema; ``census_review.edit_limit``). None for a
    field no value can be typed for.
    """
    value = row["admin_value"] if row["admin_value_set"] else row["submitted_value"]
    if row["entity_kind"] == "family":
        if row["field"] not in ADDRESS_FIELDS:
            return None
        # Country first, with the US State drop-down (#1785).
        known = value if isinstance(value, dict) else None
        return {"kind": "address", **address_editor(known)}
    definition = FIELDS.get(row["field"]) if row["entity_kind"] == "member" else None
    if definition is None or definition.kind is ValueKind.BOOLEAN:
        return None
    return {
        "kind": "date" if definition.kind is ValueKind.DATE else "text",
        "value": field_text(
            row["field"], browser_value(definition, KnownValue(True, value))
        ),
        "choices": definition.choices,
        "maxlength": edit_limit(row["field"], row["handling"]),
    }


def placement(row, *, updates_on):
    """The row's pipeline stage, from its stored decision and execution.

    ``pipeline.census_placement`` derives it, as every stream's mapping
    does, with whether the ParishSoft update is on (``updates_on``). A change
    a Family's same answer reopened over an accepted ParishSoft value comes
    back as a Conflict that keeps the earlier Accepted visible, not in force
    (the resubmission rule's census case, #1683).
    """
    check = row.get("check")
    found = census_placement(
        decision=row["decision"],
        execution=row["execution"],
        handling=row["handling"],
        entity_kind=row["entity_kind"],
        admin_value_set=row["admin_value_set"],
        updates_on=updates_on,
        check=check.outcome if check else None,
    )
    if row.get("reopened") and found.stage is Stage.CONFLICT and not found.decision:
        held = Decision.ACCEPTED_EDITED if row["admin_value_set"] else Decision.ACCEPTED
        return Placement(Stage.CONFLICT, held_decision=held)
    return found


def _holds(row, answer):
    """Whether a row's stored ParishSoft value is ``answer``.

    That value is the latest refresh's (reconciliation keeps it current
    while the change is open). Only a Member's field and the Family's home
    address and email opt-out have a verified read; no other has a ParishSoft
    value here, except a change that takes a report back (``_standing``,
    #3292). A home address compares as its refresh check does
    (``holds_answer``, #3257), every other field by the census compare rules.
    """
    kind = ORDINARY_KINDS.get((row["entity_kind"], row["field"]))
    if row.get("report_back"):
        return row["current_available"] and row["current_value"] == answer
    if kind is None or not row["current_available"]:
        return False
    if row["field"] == "home_address":
        baseline = KnownValue(row["baseline_available"], row["baseline_value"])
        return holds_answer(row["current_value"], baseline, answer)
    return value_key(kind, row["current_value"]) == value_key(kind, answer)


def now_matches(row):
    """Whether ParishSoft now holds an Ignored change's Family answer.

    Refresh rule 1 leaves an Ignored change Ignored and only notes this for
    the reviewer (#1689).
    """
    return row["decision"] == "ignored" and _holds(row, row["submitted_value"])


# The stages before a change's step: ParishSoft already holding the value
# leaves the change there (strict phase order, #1890), and its row says so.
BEFORE_STEP = frozenset(
    {Stage.TO_REVIEW, Stage.READY_TO_UPDATE, Stage.TO_ENTER_BY_HAND}
)


def already_held(row, stage):
    """Whether ParishSoft already holds an open change's carried-forward value.

    Refresh rule 1 (#1890): a refresh no longer confirms a change before its
    review and step, so a To review, Ready or To enter by hand change keeps
    its stage and its row says ParishSoft already holds the value. C is the
    reviewer's value when it was Edited, else the Family's answer.
    """
    carried = row["admin_value"] if row["admin_value_set"] else row["submitted_value"]
    return stage in BEFORE_STEP and _holds(row, carried)


# The stages at which someone still has a value to type into ParishSoft.
TYPING = frozenset({Stage.TO_ENTER_BY_HAND, Stage.ENTERED_INCORRECTLY})
# The stages at which a change that takes an entered value back says so. After its
# own step the words would read as if they were about that step.
UNENTERED = BEFORE_STEP | {Stage.CONFLICT, Stage.IGNORED}


def entry_note(row, stage, held):
    """The line a withdrawal of an entered value puts on ``row`` (#3281).

    On the entered change, that the Family withdrew it. On the change To
    review that its answer made, the same with the entered value, and what to
    do about it: not once the row is Ignored, ParishSoft already holds its
    value (``held``) or a reviewer gave the entered value again. Empty on
    every other row.
    """
    if row.get("withdrawn_entered"):
        return f"{WITHDRAWN_ENTERED}."
    if stage not in UNENTERED:
        return ""
    words = (
        WITHDRAWN_ENTERED
        if row.get("taken_change")
        else TURNED_DOWN_ENTERED
        if row.get("taken_addition")
        else ""
    )
    if not words:
        return ""
    entered = entered_value(row)
    # A value such as "Dr." brings its own full stop.
    note = f"{words}: {entered.removesuffix('.')}."
    kept = row["admin_value_set"] and _named(row, row["admin_value"])
    if held or stage is Stage.IGNORED or kept == entered:
        return note
    return f"{note} {CHECK_PARISHSOFT}"


def entered_value(row):
    """The entered value ``row`` takes back, as its note and dialog name it: for a
    New Member, the name alone."""
    value = row["taken_value"]
    if row["field"] == "new_member":
        value = {key: value.get(key) for key in ("first_name", "last_name")}
    return _named(row, value)


def ignore_note(row):
    """What Ignore on ``row``, a change that takes an entry back, leaves as it is."""
    return REPORT_KEEPS.get(row["field"]) or IGNORE_KEEPS.format(entered_value(row))


def _named(row, value):
    """A value of ``row``'s field in a sentence, where a blank needs a word."""
    return _answer(row, value) or BLANK


def _answer(row, value):
    """An answer for ``row``'s field as text. A birth date given as Unknown is
    stored as None (never one left unanswered, which the form refuses), which
    would otherwise show blank like a removed value, or not at all among a New
    Member's details."""
    if value is None and row["field"] == "birth_date":
        return "Unknown"
    if value is None and row["field"] == "new_member":
        return REMOVED_BY_FAMILY
    if row["field"] == "new_member" and value.get("birth_date", "") is None:
        value = value | {"birth_date": "Unknown"}
    return field_text(row["field"], value)


def field_label(field, taken_back=False):
    """What a change is of, saying so when it takes a report back (#3292)."""
    label = LABELS.get(field, field)
    if not taken_back:
        return label
    words = NEW_MEMBER_TAKEN_BACK if field == "new_member" else REPORT_TAKEN_BACK
    return words.format(label)


def change_label(entity, field, answer):
    """``field_label`` of a stored change, whose Family's answer is ``answer``."""
    return field_label(field, says_no_report(entity, field, answer))


def family_answer(row):
    """The Family's answer as text."""
    return _answer(row, row["submitted_value"])


def _standing(row):
    """ParishSoft's current value for a change that takes a report back (#3292).

    Reconciliation never stores one on a move or a death (a Member who is gone
    proves neither), so it is read from the Member's status in the current data,
    as their refresh checks read it (``refresh_checks.census_source``). A death
    date has its own. A New Member has none: only the mark that was replaced
    names the Member Staff added.
    """
    status, field = row["member_status"], row["field"]
    if field == "moved_household" and status not in (None, "deceased"):
        return {"current_available": True, "current_value": status != "current"}
    if field == "deceased_status" and status in ("current", "inactive", "deceased"):
        return {"current_available": True, "current_value": status == "deceased"}
    if field == "death_date":
        return {}
    return {"current_available": False, "current_value": None}


def _gone(row):
    """Whether the row is about a Member or Family not in ParishSoft (#4428).

    No refresh reads a value for one (rule 4), nor for a Member who is now in
    another Family, so the stored one is from before they left and may not be
    in the record that was kept. A move is the exception: that the Member is
    gone is its value.
    """
    if row["entity_kind"] == "family":
        return row["family_name"] is None
    left = row.get("member_status") in ("missing", "moved")
    return left and row["field"] != "moved_household"


def shape(row, *, updates_on):
    """Word one proposal row for the page and the downloads.

    ``updates_on`` is whether the ParishSoft update is on, which decides who
    carries the row into ParishSoft and so where it waits (#3713).
    """
    # A change that takes an entered report back, rather than an answer.
    report = (row["entity_kind"], row["field"]) in NO_REPORT and row.get("taken_change")
    if report:
        row = row | {"report_back": True} | _standing(row)
    # Whether ParishSoft's current value was read and verified: never for the
    # mailing address. The page tells a field never read ("(not read)") from
    # one read empty ("(blank)") (#1472); the downloads leave both blank.
    read = bool(row["current_available"])
    held = (row.get("now_emails"), row.get("stored_emails"))
    place = _place(row)
    shown = row | {
        "place": place,
        "status": status(row),
        "automatic": automatic(row, updates_on=updates_on),
        "kind": kind(row),
        "label": change_label(row["entity_kind"], row["field"], row["submitted_value"]),
        "family_answer": family_answer(row),
        "edited": (
            field_text(row["field"], row["admin_value"])
            if row["admin_value_set"]
            else ""
        ),
        # Blank where no verified ParishSoft read exists rather than a value
        # that is not there. A home address shows no country (#3257):
        # ParishSoft gives none.
        "parishsoft_read": read,
        "parishsoft_now": (
            source_text(row["field"], row["current_value"], *held) if read else ""
        ),
        "baseline": (
            source_text(row["field"], row["baseline_value"], row.get("baseline_emails"))
            if row["baseline_available"]
            else ""
        ),
    }
    # ParishSoft's stored value says nothing about a change that takes an
    # entered value back until a refresh has read it since (#3281): one that
    # started after the answer, or any that found another value than the one
    # stored at the answer, which was the answer. The entered change itself
    # keeps the value from before its mark. Nor does it say anything about a
    # Member or Family no longer there (``_gone``), whatever the change.
    takes_back = bool(row.get("taken_change") or row.get("taken_addition"))
    gone = _gone(row)
    fresh = not gone and (not takes_back or row["refreshed_since"])
    known = not gone and (fresh or not _holds(row, row["submitted_value"]))
    # A value that cannot be read says nothing, on a row that shows it only to
    # compare it with the entered one.
    known = known and (read or not report)
    if not known or row.get("withdrawn_entered"):
        shown |= {"parishsoft_read": False, "parishsoft_now": ""}
    shown["member_duid"] = member_duid(row)
    if row["entity_kind"] == "family":
        shown["who"] = "Family"
    elif row["entity_kind"] == "proposed_member":
        name = display(
            {
                # One the Family took back is named as it was entered (#3292).
                key: (row["submitted_value"] or row.get("taken_value") or {}).get(key)
                for key in ("first_name", "last_name")
            }
        )
        shown["who"] = f"New Member: {name}" if name else "New Member"
    else:
        shown["who"] = row["member_name"] or "Unavailable name"
    shown["status_label"] = STATUSES[shown["status"]]
    shown["placement"] = placement(row, updates_on=updates_on)
    shown["stage"] = shown["placement"].stage.value
    shown["stage_label"] = shown["placement"].stage.label
    # What the refresh checks found for a final change (#1689): ParishSoft's
    # value now (the change's own stored value is frozen at its mark), and
    # whether an Entered by hand change is still not seen there.
    check = row.get("check")
    if check is not None and check.observed and not gone:
        shown["parishsoft_read"] = bool(check.observed.get("available"))
        shown["parishsoft_now"] = source_text(
            row["field"], check.observed.get("value"), *held
        )
    shown["not_seen"] = bool(
        check is not None
        and check.not_seen(shown["placement"].stage is Stage.ENTERED_BY_HAND)
    )
    stage = shown["placement"].stage
    matches = fresh and stage is Stage.IGNORED and now_matches(row)
    already = fresh and already_held(row, stage)
    # Addresses that ParishSoft holds with a comma compare equal to the answer
    # but are not right: the row shows them, and no line says so (#4364).
    comma = (
        (matches or already)
        and row["field"] == "email"
        and ("," in source_text("email", row["current_value"], *held))
    )
    shown["held_with_comma"] = comma
    shown["now_matches"] = matches and not comma
    shown["already_held"] = already and not comma
    shown["now_in_question"] = comma or (takes_back and known and stage in UNENTERED)
    shown["entry_note"] = entry_note(row, stage, shown["already_held"])
    shown["ignore_note"] = (
        ignore_note(row)
        if takes_back and not shown["already_held"]
        else REQUESTS_SET_ASIDE
        if row["field"] == "new_member" and not takes_back
        else ""
    )
    # The row's state, as the review rules read it: what the worklist's Edit
    # may change, and whether a Conflict can be accepted.
    state = SimpleNamespace(
        handling=row["handling"],
        entity_kind=row["entity_kind"],
        field=row["field"],
        execution=row["execution"],
        decision=row["decision"],
        current_available=row["current_available"],
    )
    shown["editor"] = editor(row) if editable(state) else None
    # A Conflict can be accepted only against a known ParishSoft value.
    shown["resolvable"] = resolvable(state)
    if isinstance(shown.get("resolution_at"), str):
        shown["resolution_at"] = datetime.fromisoformat(shown["resolution_at"])
    if shown.get("resolution_action") and not shown.get("resolution_by"):
        # The actor's portal user row is gone; the Additional information
        # queue words its completer the same way.
        shown["resolution_by"] = "Former portal user"
    shown["route_label"] = "Automatic" if shown["automatic"] else "By hand"
    if isinstance(shown["submitted_at"], str):
        shown["submitted_at"] = datetime.fromisoformat(shown["submitted_at"])
    return shown


def wanted(row, query, *, administrator):
    """Whether the Stage filter (or, without one, the status filter) keeps ``row``."""
    if query.stage == NOT_SEEN:
        return row["not_seen"]
    if query.stage == OPEN_CHOICE:
        return row["stage"] in {stage.value for stage in OPEN_STAGES}
    if query.stage:
        return query.stage == row["stage"] or (
            query.stage == EVERY_STAGE and row["stage"] != Stage.HISTORY.value
        )
    status_key = row["status"]
    if status_key in HISTORY:
        return bool(query.history)
    if query.status == "all":
        return True
    if query.status == "open":
        return status_key in {"to_do", "conflict"} or (
            administrator and status_key == "to_review"
        )
    return status_key == query.status


def select(rows, query, *, administrator):
    """The rows the filters keep, with every change's count by stage.

    ``stage_counts`` counts, by review stage, the rows the other filters
    (route, kind and search) keep, for the Stage filter's choices, as every
    review worklist counts them (#2331).
    """
    needle = searched(query.search)

    def matches(row):
        """Whether every filter but the Stage (and status) keeps ``row``."""
        return (
            (query.route == "any" or (query.route == "automatic") == row["automatic"])
            and (query.kind == "any" or query.kind == row["kind"])
            and (
                not needle
                or needle in searched(row["family_name"])
                or needle in searched(row["who"])
                or needle in str(row["family_duid"])
            )
        )

    matching = [row for row in rows if matches(row)]
    kept = [row for row in matching if wanted(row, query, administrator=administrator)]
    # The Stage filter's counts: the rows the other filters keep, at each
    # stage, so a choice's count is what choosing it lists, as on the
    # other review worklists. With no other filter (the page's default)
    # they count every row, as the menu's badge and Home do.
    stages = {}
    for row in matching:
        stages[row["stage"]] = stages.get(row["stage"], 0) + 1
        if row["not_seen"]:
            # A flag on Entered by hand, counted beside it.
            stages[NOT_SEEN] = stages.get(NOT_SEEN, 0) + 1
    return {
        "rows": kept,
        "stage_counts": stages,
        "administrator": administrator,
    }


def export_member_duid(row):
    """The Member DUID cell as the page words it.

    The Member's DUID, "New Member" for a Member added on the form, and
    blank for a household change.
    """
    if row["member_duid"] is not None:
        return str(row["member_duid"])
    return "New Member" if row["entity_kind"] == "proposed_member" else ""


def answer_cell(row):
    """The Family's answer as a file words it, a blank one included (#4277).

    A cleared value, or a birth date answered Unknown, which nobody can type, is one
    to remove while its row waits for someone to type it, or ParishSoft was found to
    differ. Not where a reviewer's value is typed instead, nor where the row knows of
    no value to remove: what ParishSoft has now, else what it had before the answer
    or the entered value the Family took back. A change the parish added has no
    Family's answer at all.
    """
    answer = row["family_answer"]
    if row.get("added"):
        return answer
    if answer and not (row["field"] == "birth_date" and row["submitted_value"] is None):
        return answer
    answer = answer or BLANK
    if row["admin_value_set"] or not (
        row["placement"].stage in TYPING or row["not_seen"]
    ):
        return answer
    if row["parishsoft_read"]:
        return f"{answer}: {REMOVE}" if row["parishsoft_now"] else answer
    if row["baseline"] or field_text(row["field"], row.get("taken_value")):
        return f"{answer}: {REMOVE}"
    return answer if row["baseline_available"] else f"{answer}: {REMOVE_ANY}"


def last_decision(row):
    """(who, when, note) of the row's latest review or mark, for page and files.

    A change the Family's same answer reopened over an accepted ParishSoft
    value has none of its own: its history line says why it is back, with
    the Family as actor, as the pipeline's audit rule words a resubmission.
    """
    if row.get("resolution_action"):
        return row["resolution_by"], row["resolution_at"], row["resolution_note"]
    if row.get("reopened") and row["decision"] == "unreviewed":
        return "Family", row["submitted_at"], REOPENED
    return "", None, ""


def stage_note(row):
    """The census line under a row's stage: what a Family's answer did to a
    value entered in ParishSoft (``entry_note``, #3281), then ``_source_note``."""
    return f"{row.get('entry_note', '')} {_source_note(row)}".strip()


def _source_note(row):
    """``REFRESH_CONFLICT``, ``ALREADY_HELD`` for a change ParishSoft already
    holds before its step (#1890), or ``MEMBER_DUID``; else empty."""
    if row.get("refresh_conflict"):
        return REFRESH_CONFLICT
    if row.get("already_held"):
        return ALREADY_HELD
    if row.get("resolution_member") and row.get("resolution_action") == "entered":
        return MEMBER_DUID.format(duid(row["resolution_member"]))
    return ""


def added_lines(row, replacements):
    """What the page and the files say, last under the stage, of a change the
    parish added (#1710).

    An addition says that it was made in place of an ignored change and that
    the Family has an open change of its field too; an ignored change names the
    ones added in its place (``replacements``, ``link_additions``'s).
    """
    if row.get("added"):
        lines = (
            IN_PLACE if row.get("in_place_of") else "",
            OVERLAP if row.get("overlap") else "",
        )
        return [line for line in lines if line]
    added = replacements.get(str(row["id"]))
    return [IN_ITS_PLACE.format("; ".join(added))] if added else []


def stage_cell(row, replacements=None):
    """The Stage as a file words it: with the Not seen flag, then all that the
    page says under it (#4322) and whether it is Late (#4329)."""
    label = row["stage_label"]
    if row.get("not_seen"):
        label = f"{label}, {TERMS[NOT_SEEN]}"
    line = stage_line(
        row["placement"],
        now_matches=bool(row.get("now_matches")),
        note=stage_note(row),
        late=bool(row.get("late")),
    )
    lines = [line] if line else []
    lines += added_lines(row, replacements or {})
    return f"{label}. {' '.join(lines)}" if lines else label


def filter_words(query):
    """``query``'s filters in words, for a file."""
    stage = OPEN_CHOICE_LABEL if query.stage == OPEN_CHOICE else query.stage
    narrowed = (
        # Without a Stage, an older form's status filter chose the rows.
        not query.stage or query.search or query.route != "any" or query.kind != "any"
    )
    return filter_line(stage, narrowed=bool(narrowed))


def iso_time(moment):
    """A file's machine-readable time: ISO 8601 to the second, with offset."""
    return moment.isoformat(timespec="seconds")


def export_rows(result, zone, *, time_text=iso_time):
    """The filtered rows' cells, times in the requested timezone.

    ``time_text`` words the Submitted and Recorded at times already placed
    in ``zone``: ISO 8601 for the CSV, the parish's compact date format for
    the PDF. None (the XLSX) keeps them times, which ``xlsx_cell`` writes as
    date cells (#4067), and a missing one None, a truly empty cell.
    """

    def instant(value):
        """One time in the display zone, or blank."""
        if not value:
            return None if time_text is None else ""
        local = value.astimezone(zone)
        return local if time_text is None else time_text(local)

    def decided(row):
        """The latest Entered in ParishSoft, Ignore or Reopen (#528)."""
        by, at, note = last_decision(row)
        return by or "", instant(at), note or ""

    replacements = result.get("replacements")
    return [
        (
            # A Family the data no longer has: a blank name and the shared
            # words in their own column (#1216). A Family no longer in this
            # campaign says so too, as the page's badge does, once
            # ``link_families`` has set ``family_active`` (#2331).
            row["family_name"] or "",
            source_status_label(
                family_status(
                    row["family_name"], active=row.get("family_active") is not False
                )
            ),
            str(row["family_duid"]),
            row["who"],
            # The Who cell's badge (rule 4, #1738) in its own column (#1752).
            source_status_label(row.get("member_status")),
            export_member_duid(row),
            row["label"],
            row["parishsoft_now"],
            # Never empty, as on the page: an empty cell would read as "not known".
            row["baseline"] or BLANK,
            answer_cell(row),
            row["edited"],
            row["route_label"],
            stage_cell(row, replacements),
            instant(row["submitted_at"]),
            *decided(row),
        )
        for row in result["rows"]
    ]


def census_csv(result, zone, *, testing=False):
    """One CSV of the filtered rows: the page's columns in the page's order."""
    buffer = io.BytesIO()
    with csv_writer(buffer) as writer:
        testing_files.open_csv(writer, testing)
        writer.writerow(HEADINGS)
        writer.writerows(
            [csv_cell(value) for value in row] for row in export_rows(result, zone)
        )
    return buffer.getvalue()


def report_information(
    count,
    zone,
    *,
    parish,
    campaign,
    as_of,
    data_as_of=None,
    filters="",
    testing=False,
):
    """The XLSX "Report information" rows: what the PDF's page frame states.

    The parish and campaign, the time of the ParishSoft data ``data_as_of``
    and the download time ``as_of`` in ``zone`` (native date-time cells), the
    filters in words (``filter_words``), the
    row count and the privacy line, labeled as
    the Limitations download labels them (#926). The CSV holds only the table
    (#966).
    """
    return (
        ("Report", TITLE),
        ("Parish", parish),
        ("Campaign", campaign),
        *data_details(data_as_of, zone),
        ("Downloaded at", as_of.astimezone(zone)),
        ("Display time zone", zone.key),
        *((("Filters", filters),) if filters else ()),
        ("Changes in this file", f"{count:,}"),
        ("Privacy", PRIVACY),
        *testing_files.details(testing),
    )


def census_xlsx(
    result,
    zone,
    *,
    parish,
    campaign,
    as_of,
    data_as_of=None,
    filters="",
    testing=False,
):
    """A sheet of the filtered rows, then report information.

    Text is literal and the two times are date cells.

    ``parish`` and ``campaign`` are names and ``as_of`` the download time,
    as for ``census_pdf``; the "Report information" sheet and the
    workbook's created time state them.
    """
    # Imported here, like the other export writers, to keep web startup light.
    from .xlsx_design import table_workbook

    return table_workbook(
        HEADINGS,
        export_rows(result, zone, time_text=None),
        sheet_title=TITLE,
        freeze_first_column=True,
        information=report_information(
            len(result["rows"]),
            zone,
            parish=parish,
            campaign=campaign,
            as_of=as_of,
            data_as_of=data_as_of,
            filters=filters,
            testing=testing,
        ),
        created=as_of,
    )


def census_pdf(
    result,
    zone,
    *,
    parish,
    campaign,
    as_of,
    data_as_of=None,
    filters="",
    testing=False,
):
    """The filtered rows as one record card for each change (``pdf_design``).

    A card holds ``HEADINGS`` over ``export_rows``: the CSV's and XLSX's
    columns and values, so the three files never disagree (#966); only the
    Submitted and Recorded at times read in the parish's compact date format.
    The page frame names the parish and campaign, the download time
    ``as_of`` in ``zone``, the row count, the ``filters`` in words and the
    ParishSoft data's time ``data_as_of``; values are drawn in full. The caller lends
    the parish's date format (``dates.using``) for the header's times.
    """
    from .pdf_design import (
        CardLayout,
        PdfFrame,
        escape_note,
        row_records,
        write_records,
    )

    count = len(result["rows"])
    rows = export_rows(
        result, zone, time_text=lambda moment: dates.display_text(moment, compact=True)
    )
    frame = PdfFrame(
        title=TITLE,
        eyebrow=f"{parish} · {campaign}",
        stamp=f"Downloaded {dates.display_text(as_of.astimezone(zone))} ({zone.key})",
        details=(
            f"{count:,} {'change' if count == 1 else 'changes'} in this file."
            f" {filters}".rstrip(),
            *data_lines(data_as_of, zone),
            *escape_note((parish, campaign, filters), *rows),
        ),
        notice=PRIVACY,
        note=testing_files.note(testing),
    )
    layout = CardLayout(title="Family", lines=PDF_LINES)
    output = io.BytesIO()
    write_records(
        output,
        frame,
        lambda: row_records(HEADINGS, rows, layout),
        requested_at=as_of,
    )
    return output.getvalue()
