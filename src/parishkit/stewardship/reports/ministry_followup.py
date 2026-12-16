"""Bounded, scoped Ministry follow-up queue, detail and history reads."""

import json
from dataclasses import dataclass, replace
from datetime import datetime

from django.core.exceptions import ObjectDoesNotExist
from django.db import connection
from django.utils.datastructures import MultiValueDict

from parishkit.stewardship.accounts.policy import Capability, allows
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.audit.schemas import Action
from parishkit.stewardship.campaigns.read_guards import ReadUnavailable
from parishkit.stewardship.source.source_status import source_status_label
from parishkit.stewardship.web.content import bounded_text
from parishkit.stewardship.web.contracts import PageWindow, filters
from parishkit.stewardship.web.tables import PAGE_SIZES, Sorting
from parishkit.stewardship.workflows.followup import RETIRED_OUTCOMES
from parishkit.stewardship.workflows.models import (
    MinistryRequest,
    MinistryWorkflowRevision,
)

from .information import parse_page
from .ministries import outcome_choices, outcome_label, within_principal

PAGE_SIZE = 50
# The installed selection (schema/ministry_followup.sql) orders and pages the
# queue, so a heading can only choose one of its existing sort values; the
# schema is frozen for v1. Member and Ministry sort A-Z only (the selection
# has no Z-A order for them). The Member DUID, Request, Status and Last
# contact columns are not sortable: the selection has no order for them
# (#932). The default is the newest requests first; since the queue has no
# Submitted column (Administrator decision, #1064) no heading shows or
# chooses that order, and the selection's oldest-first order is no longer
# offered (a remembered view that used it opens the default queue).
SORTING = Sorting(
    {
        "newest": ("submitted", True),
        "name": ("member", False),
        "ministry": ("ministry", False),
    },
    "newest",
)
# Current statuses, offered as filters. Follow-up has no assignee (#552); a
# request still stored as `assigned` from before then reads as New
# (followup_page), because `assigned` only ever meant "has an assignee".
# Withdrawn and Replaced by Family are system bookkeeping for a Family's
# resubmission, never a leader's choice, and the queue lists current
# requests only, so they are not filters (#1131); a request page reached by
# an old link still names them (STATE_LABELS).
STATES = {
    "new": "Not contacted",
    "in_progress": "Contacting",
    "resolved": "Done",
    "closed_no_response": "Closed: no response",
}
STATE_LABELS = STATES | {
    "cancelled": "Withdrawn by Family",
    "superseded": "Replaced by Family",
}
# History shows what each past edit recorded, including an old assignment.
# A cancelled edit withdrew a request the parish added (#1684); the Family's
# own withdrawals are never edits.
WITHDRAWN = "Withdrawn by the parish"
HISTORY_STATES = STATE_LABELS | {"assigned": "Assigned", "cancelled": WITHDRAWN}
# A New Member's request withdrawn because Staff ignored the New Member (#3307).
PERSON_IGNORED = "Withdrawn: New Member ignored"
# The Status filter's one extra choice for Staff and Administrators (#1217):
# the current requests, of any status, whose Member ParishSoft no longer
# lists in that Family, or lists as inactive or deceased. The default queue
# and every other choice leave them out, and a Ministry leader never gets
# them (the selection itself refuses: schema/ministry_followup.sql).
NOT_IN_SOURCE = "not_in_parishsoft"
# How a Member's standing in ParishSoft (stewardship_member_source_status_v1)
# is marked: the badge's words, the shared phrases (source_status.py, #1216),
# and the specific reason the request page gives. A Member who moved to
# another Family reads as not in ParishSoft, as a deleted one does.
MEMBER_STATUS_MARKS = {
    status: (source_status_label(status), reason)
    for status, reason in (
        (
            "missing",
            "ParishSoft no longer has this Member; the record may have been "
            "deleted or merged into another",
        ),
        ("moved", "ParishSoft now lists this Member in another Family"),
        ("inactive", "ParishSoft marks this Member inactive"),
        ("deceased", "ParishSoft marks this Member deceased"),
    )
}
# The Outcome filter's choices: every outcome a person can record, with the
# combined labels (both meanings of declined, #1132), plus Closed: no
# response's. A retired outcome (Duplicate request, #1131) is not offered;
# rows resolved that way still match "Any outcome".
FILTER_OUTCOMES = {
    key: label
    for key, label in outcome_choices("any").items()
    if key not in RETIRED_OUTCOMES
}
# The most requests Export these requests writes as a PDF (#1157). A PDF is
# rendered on request inside the 60-second interactive read guard, and the
# shared PDF writers take about 19 ms a row (timed on 2026-10-12: 3,002
# requests from 1,000 synthetic Families took 58 s as record cards and 50 s
# as a table; CSV took 1.2 s and XLSX 2.7 s). 1,000 rows is about 20 s,
# leaving room for the slower production VM. CSV and XLSX are not limited.
# Administrator's default decision, 2026-10-12; it may be revisited.
EXPORT_PDF_LIMIT = 1_000
CHANNELS = {
    "email": "Email",
    "phone": "Phone",
    "in_person": "In person",
    "other": "Other",
}


@dataclass(frozen=True, repr=False)
class FollowupQuery:
    """Search is private POST state, never a query-string or audit payload.

    ``history`` stays a selection input: the request page and Roster changes
    to enter read every version (``all``). The queue itself lists current
    requests only (#1131), so ``parse``, which reads the queue's form and
    its remembered views, accepts only ``current``.
    """

    search: str = ""
    ministry: str = ""
    action: str = "any"
    state: str = "unresolved"
    outcome: str = "any"
    history: str = "current"
    sort: str = "newest"
    page: int = 1
    # Rows per page (web/tables.py PAGE_SIZES); the selection takes any LIMIT.
    size: str = str(PAGE_SIZE)

    @classmethod
    def parse(cls, parameters):
        """Accept only single bounded values from closed vocabularies."""
        if not hasattr(parameters, "getlist"):
            if not isinstance(parameters, dict) or any(
                type(value) is not str for value in parameters.values()
            ):
                raise ValueError("Follow-up filters require text values.")
            parameters = MultiValueDict(
                {key: [value] for key, value in parameters.items()}
            )
        values = filters(parameters, allowed=set(cls.__dataclass_fields__))
        query = cls(**(values | {"page": parse_page(values.get("page", "1"))}))
        if (
            query.action not in {"any", "join", "leave"}
            or query.state not in {"any", "unresolved", NOT_IN_SOURCE, *STATES}
            or query.outcome not in {"any", *FILTER_OUTCOMES}
            or query.history != "current"
            or query.sort not in SORTING.tokens
            or query.size not in {str(size) for size in PAGE_SIZES}
            or (query.ministry and not valid_ministry(query.ministry))
        ):
            raise ValueError("Invalid follow-up filters.")
        bounded_text(query.search)
        return query

    def form_values(self):
        """The filters and sort the selection reads; page and size only window it."""
        return {
            key: getattr(self, key)
            for key in self.__dataclass_fields__
            if key not in {"page", "size"}
        }

    @property
    def page_size(self):
        """The validated rows-per-page choice as an integer."""
        return int(self.size)


def valid_ministry(value):
    """One canonical positive signed-32-bit DUID spelling, as source rows use."""
    return (
        value.isascii()
        and value.isdecimal()
        and str(int(value)) == value
        and 0 < int(value) < 2**31
    )


def can_follow_up(principal):
    """Allow global operational roles or a leader with at least one current scope."""
    return allows(principal, Capability.MINISTRY_FOLLOWUP) or any(
        allows(principal, Capability.MINISTRY_FOLLOWUP, ministry_id=duid)
        for duid in getattr(principal, "ministries", ())
    )


def selection_filters(query, *, every_member=False):
    """The selection's ``filters`` JSON for ``query``.

    The frozen selection still reads an assignee filter
    (schema/ministry_followup.sql); without one every row fails it, so
    always send the neutral "any" (#552). The menu's open count (#585,
    admin_context._open_counts) sends the default query through here too.
    The Status choice for Members no longer in ParishSoft (#1217) is the
    selection's ``presence`` filter with any status; every other choice
    lists only Members still current there. ``every_member`` lists both,
    for Staff and Administrators only (the selection gives a leader only
    current ones): the roster rows, whose roster work may still be
    real.
    """
    values = query.form_values() | {"assignee": "any", "presence": "current"}
    if query.state == NOT_IN_SOURCE:
        values |= {"state": "any", "presence": "gone"}
    if every_member:
        values["presence"] = "any"
    return json.dumps(values)


def _select(
    campaign_id,
    query,
    principal,
    *,
    request_id=None,
    limit,
    offset=0,
    every_member=False,
    scope=None,
):
    """Run the installed follow-up selection for ``principal``; None if absent.

    The selection derives the principal's current role scope in SQL from the
    signed-in actor (stewardship_ministry_followup_v2, #389 L3) and
    intersects it with the campaign's Ministries itself, so every caller sees
    exactly what the queue would show this person. Callers cross-check the
    result with ``in_scope``. ``scope`` is the answers read (a
    ``ResponseScope``): live ones by default, through v2 as before; a
    Testing rehearsal's through its scoped twin (v4, frozen migration 0233,
    #3151), which reads that rehearsal's requests in the same reader scope.
    """
    if scope is not None and scope.mode == "testing":
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT stewardship_ministry_followup_v4("
                "campaign_uuid => %s, filters => %s::jsonb, actor_uuid => %s, "
                "answers_mode => %s, answers_epoch => %s, "
                "request_uuid => %s, page_limit => %s, page_offset => %s)::text",
                [
                    campaign_id,
                    selection_filters(query, every_member=every_member),
                    principal.identity,
                    scope.response_mode,
                    scope.rehearsal_epoch_id,
                    request_id,
                    limit,
                    offset,
                ],
            )
            value = cursor.fetchone()
        return None if value is None or value[0] is None else json.loads(value[0])
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_ministry_followup_v2("
            "campaign_uuid => %s, filters => %s::jsonb, actor_uuid => %s, "
            "request_uuid => %s, page_limit => %s, page_offset => %s)::text",
            [
                campaign_id,
                selection_filters(query, every_member=every_member),
                principal.identity,
                request_id,
                limit,
                offset,
            ],
        )
        value = cursor.fetchone()
    return None if value is None or value[0] is None else json.loads(value[0])


def followup_counts(sql, scope):
    """``sql``, a count over the follow-up selection, reading ``scope``.

    The menu's and My review work's counts call the selection inside their
    own statements, as ``_select`` does: v2 for live requests, unchanged; for
    a Testing rehearsal's (#3151) its scoped twin, whose two arguments are
    ``census_changes.answers_parameters``'.
    """
    if scope is None or scope.mode != "testing":
        return sql
    return sql.replace(
        "stewardship_ministry_followup_v2(",
        "stewardship_ministry_followup_v4(answers_mode => %(answers_mode)s, "
        "answers_epoch => %(answers_epoch)s::uuid, ",
    )


def in_scope(principal, authorized, ministries):
    """Whether a selection result is authorized and within Python's own scope.

    SQL's scope (from the actor) is authoritative; Python's view of the same
    actor is a cross-check (#389 L3). A result naming a Ministry Python does
    not hold means the two have drifted, so it is treated as unauthorized.
    The result names its Ministries but not an operational flag; an
    operational principal passes the cross-check before that matters.
    """
    return bool(authorized) and within_principal(
        principal, Capability.MINISTRY_FOLLOWUP, False, ministries
    )


def my_ministries(campaign_id, principal, scope=None):
    """A Ministry leader's Home panel: join and leave requests To review per Ministry.

    Reads the same selection as the follow-up queue, with its default
    filters (requests To review, current requests), so a
    leader is never shown a count the queue would not list for them. Each
    count is the selection's exact ``total`` for one Ministry and action,
    read with no rows (``page_limit`` 0), so no request details are read
    and no count is capped. Returns None when follow-up is off, unavailable
    or outside this person's scope; otherwise, by name, each Ministry of the
    campaign in scope, plus any Ministry since removed from the campaign
    that still has open requests (marked, as the queue marks it). A leader
    whose Ministries are all outside the campaign leads none of them here
    (#922): the selection reads, but authorizes and names no Ministry, so
    the list is empty and My review work says plainly that nothing is
    waiting (#2405). ``scope`` is the answers counted (live ones when None):
    in Testing mode the current rehearsal's, as the queue lists them (#3151).
    """
    if not can_follow_up(principal):
        return None

    def total(**filters):
        """The open requests matching ``filters``, or None if unreadable."""
        result = _select(
            campaign_id,
            replace(FollowupQuery(), **filters),
            principal,
            limit=0,
            scope=scope,
        )
        if result is None or result.get("disabled") or result.get("unavailable"):
            return None, None
        return result, result["total"]

    overall, count = total()
    if (
        overall is not None
        and not overall["authorized"]
        and not overall["ministries"]
        and not allows(principal, Capability.MINISTRY_FOLLOWUP)
    ):
        # SQL derives this leader's scope and finds no Ministry of the
        # campaign in it: nothing of theirs to count, and nothing shown.
        # Campaign-wide readers (Staff, Administrators) keep None.
        return {"ministries": []}
    if overall is None or not in_scope(
        principal,
        overall["authorized"],
        [item["duid"] for item in overall["ministries"]],
    ):
        return None
    ministries = []
    for item in overall["ministries"]:
        entry = {
            "duid": item["duid"],
            "name": item["name"],
            "in_campaign": item["in_campaign"],
            "join": 0,
            "leave": 0,
        }
        if count:
            # All reads share one snapshot, so a per-Ministry read can come
            # back unavailable or disabled only in a very narrow race; it
            # then shows no request to review rather than failing Home.
            for action in ("join", "leave"):
                entry[action] = total(ministry=str(item["duid"]), action=action)[1] or 0
        # A removed Ministry stays only while it still has open requests.
        if item["in_campaign"] or entry["join"] or entry["leave"]:
            ministries.append(entry)
    return {"ministries": ministries}


def member_duids(rows):
    """Add each row's ``member_duid`` (the Member's DUID, or None) and
    ``proposed_id`` (a Member the Family added: their form reference).

    The installed selection returns each request's id and entity kind but
    not its Member key, so the keys of the rows shown are read in one
    primary-key query (#932); a schema change was not needed for a column.
    The ids come from the scoped selection, so nothing outside the reader's
    scope is read. A Member added on the form (``proposed_member``) has no
    DUID yet, so the page shows "New Member" instead; their reference is
    never shown, only matched to their contact details (#2398).
    """
    keys = {
        str(pk): (kind, key)
        for pk, kind, key in MinistryRequest.objects.filter(
            pk__in=[row["id"] for row in rows]
        ).values_list("pk", "entity_kind", "entity_key")
    }
    for row in rows:
        kind, key = keys.get(row["id"], (None, None))
        row["member_duid"] = int(key) if kind == "member" and key else None
        row["proposed_id"] = key if kind == "proposed_member" else None


def _admit(result, principal, *, empty=False):
    """Refuse a selection result the page may not show (followup_page).

    No result or unavailable inputs are a temporary failure; follow-up
    turned off, or a result outside Python's view of the actor's scope
    (the cross-check, ``in_scope``), is refused. With ``empty``, a campaign
    that asks about no Ministry at all reads as an empty queue for Staff
    and Administrators, as the Ministry report reads (an unfinished draft
    they may inspect). The selection names no operational flag, so the
    caller must also read the Ministry report's selection, whose own
    cross-check refuses a principal SQL does not treat as operational:
    Ministry requests does, through its By Ministry read (#1133). A
    Ministry leader's page skips that read (#2395): Python claims no
    operational scope for a leader, so there is no such claim to refuse,
    and SQL scope wider than the leader's Ministries is still refused here.
    """
    if result is None:
        raise ReadUnavailable("Ministry follow-up inputs are unavailable.")
    if result.get("disabled"):
        raise PermissionError("Ministry follow-up is not enabled for this campaign.")
    if result.get("unavailable"):
        raise ReadUnavailable("Ministry follow-up inputs are unavailable.")
    if (
        empty
        and not result["authorized"]
        and not result["ministries"]
        and allows(principal, Capability.MINISTRY_FOLLOWUP)
    ):
        return
    if not in_scope(
        principal,
        result["authorized"],
        [ministry["duid"] for ministry in result["ministries"]],
    ):
        raise PermissionError("Ministry follow-up access is unavailable.")


def person_ignored(rows):
    """The ids of the withdrawn ``rows`` closed by an ignored New Member (#3307).

    The response that withdrew a request is the last one whose form records it,
    as a form records every request in force. The Family did not withdraw it if
    that form had left the New Member out, as it does when Staff ignored them.
    One statement, none when no row was withdrawn.
    """
    ids = [
        row["id"]
        for row in rows
        if row["state"] == "cancelled" and not row.get("parish_added")
    ]
    if not ids:
        return frozenset()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT r.id::text FROM stewardship_ministry_request r "
            "JOIN stewardship_submission s ON s.id=r.submission_id "
            "CROSS JOIN LATERAL (SELECT later.shown_items "
            "FROM stewardship_submission later WHERE later.family_id=s.family_id "
            "AND later.campaign_id=s.campaign_id AND later.mode=s.mode "
            "AND later.rehearsal_epoch_id IS NOT DISTINCT FROM s.rehearsal_epoch_id "
            "AND EXISTS (SELECT 1 FROM jsonb_array_elements(later.shown_items) e "
            "WHERE e->>'item'=r.id::text) "
            "ORDER BY later.family_version DESC LIMIT 1) closing "
            "WHERE r.id=ANY(%s::uuid[]) AND r.entity_kind='proposed_member' "
            "AND EXISTS (SELECT 1 FROM jsonb_array_elements(closing.shown_items) e "
            "WHERE e->>'stream'='census' AND e->>'entity'='proposed_member' "
            "AND e->>'key'=r.entity_key AND e->>'shown'='baseline')",
            [ids],
        )
        return frozenset(key for (key,) in cursor.fetchall())


def followup_page(
    campaign_id,
    query,
    principal,
    *,
    request_id=None,
    whole=False,
    every_member=False,
    empty=False,
    scope=None,
):
    """Read one coherent page under the response guard's freshly resolved actor.

    SQL derives the actor's current role scope (stewardship_ministry_followup_v2,
    #389 L3) and intersects it with the campaign's Ministries before reading
    any request, so an out-of-scope request UUID yields no row rather than a
    different error. Python's scope is a pre-check and a cross-check. No
    contact, address or financial column is selected. ``whole`` reads every
    matching row (no LIMIT), for a list that is filtered and paged in memory
    (the roster rows, #528). ``every_member`` also lists requests
    for Members no longer in ParishSoft, marked (``selection_filters``).
    ``empty`` admits a campaign with no Ministry for Staff and
    Administrators (``_admit``). ``scope`` is the answers read: live ones
    when None, else the answers that count now (``_select``, #3151).
    """
    if not can_follow_up(principal):
        raise PermissionError("Ministry follow-up access is unavailable.")
    if query.state == NOT_IN_SOURCE and not allows(
        principal, Capability.MINISTRY_FOLLOWUP
    ):
        # Only Staff and Administrators are offered it (#1217); the
        # selection would list a leader none of these requests anyway.
        raise ValueError("Invalid follow-up filters.")
    result = _select(
        campaign_id,
        query,
        principal,
        request_id=request_id,
        limit=None if whole else query.page_size,
        offset=0 if whole else (query.page - 1) * query.page_size,
        every_member=every_member,
        scope=scope,
    )
    _admit(result, principal, empty=empty)
    if request_id is not None and not result["rows"]:
        raise ObjectDoesNotExist("Ministry request is unavailable.")
    ignored = person_ignored(result["rows"])
    for row in result["rows"]:
        # A request assigned before assignment was removed (#552) reads, and
        # is edited, as New; its next save stores New with no assignee.
        if row["state"] == "assigned":
            row["state"] = "new"
        row.pop("assignee_id", None)
        row["state_label"] = STATE_LABELS[row["state"]]
        # A request the parish added was withdrawn by Back to review until
        # #2173 (now it goes back to To review), never by the Family (#1684);
        # those withdrawn before keep this word.
        if row["state"] == "cancelled" and row.get("parish_added"):
            row["state_label"] = WITHDRAWN
        row["person_ignored"] = row["id"] in ignored
        if row["person_ignored"]:
            row["state_label"] = PERSON_IGNORED
        # The exact outcome labels, by the row's kind of request (#1132).
        row["outcome_label"] = outcome_label(row["outcome"], row["action"])
        # A Member ParishSoft no longer lists here (#1217): marked with the
        # shared badge ({% source_status row.member_status %}), and nothing
        # can be recorded for the request (workflows/followup.py).
        row["source_mark"] = MEMBER_STATUS_MARKS.get(row.get("member_status"))
        # The selection gives no name for a Member the data no longer has in
        # this Family (#1216): its name cell holds the badge alone and a file
        # leaves the name blank; a heading or confirmation names it by its
        # ParishSoft status instead.
        row["member_name"] = row["member_name"] or ""
        row["member_label"] = row["member_name"] or source_status_label(
            row.get("member_status")
        )
        for field in (
            "submitted_at",
            "resolved_at",
            "email_contact_at",
            "phone_contact_at",
            "last_contact_at",
        ):
            row[field] = datetime.fromisoformat(row[field]) if row[field] else None
    if result["rows"]:
        member_duids(result["rows"])
    # JSON carries instants as text, and Django's date filter renders text as
    # nothing at all rather than failing. Only this one is displayed.
    result["metadata"]["source_as_of"] = datetime.fromisoformat(
        result["metadata"]["source_as_of"]
    )
    return result


def followup_history(request_id, page):
    """Bounded Staff history across same-intent Family resubmissions, newest first.

    A raw queryset cannot be sliced without loading every row, so the window and
    its one has-next sentinel row are bound in SQL. Each revision's ``bulk``
    says whether a bulk outcome on the queue recorded it (#1131): that action
    records one ministry_followup_bulk_applied event sharing its revisions'
    correlation id, read here for the shown revisions in one query.
    """
    window = PageWindow(page=page)
    rows = list(
        MinistryWorkflowRevision.objects.raw(
            "SELECT r.* FROM stewardship_ministry_workflow_chain_v1(%s) c "
            "JOIN stewardship_ministry_revision r ON r.request_id=c.request_id "
            "ORDER BY c.depth,r.expected_version DESC LIMIT %s OFFSET %s",
            [request_id, window.size + 1, (page - 1) * window.size],
        )
    )
    shown = rows[: window.size]
    bulk = set(
        AuditEvent.objects.filter(
            event_type=Action.MINISTRY_FOLLOWUP_BULK_APPLIED,
            correlation_id__in={row.correlation_id for row in shown},
        ).values_list("correlation_id", flat=True)
        if shown
        else ()
    )
    for row in shown:
        row.bulk = row.correlation_id in bulk
    return shown, len(rows) > window.size
