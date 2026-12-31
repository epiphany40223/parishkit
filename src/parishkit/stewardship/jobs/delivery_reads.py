"""Sent mail and refused address reads, moved out of the delivery views.

The Admin pages (``jobs.delivery_views``, which ``pk-admin get`` reaches
too) read their rows, filters, sort orders and offered actions through
these functions. Nothing
here takes a request or checks authority: each caller admits first, reads
inside its own transaction and rechecks afterwards. ``parameters`` is the
page's query (a ``QueryDict``); repeated, unknown or malformed options are
refused (``ValueError``) as on the page.
"""

import logging
import re
from datetime import timedelta
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.campaigns.deliverability_recovery import MESSAGE_REMADE_SQL
from parishkit.stewardship.campaigns.family_send_stop import (
    MESSAGE_LATE_SQL,
    MESSAGE_STOPPED_SQL,
)
from parishkit.stewardship.campaigns.restore_review import MESSAGE_OVERTAKEN_SQL
from parishkit.stewardship.observability import emit_failure
from parishkit.stewardship.web.contracts import PageWindow, expected_version, filters
from parishkit.stewardship.web.tables import Sorting, bounded_count, read_window

from .closed_mail import campaign_closed, closed_unsent
from .delivery_metadata import (
    DELIVERY_SORTING,
    EVIDENCE_PURPOSES,
    FIELDS,
    MODES,
    PURPOSES,
    family_duid,
    listed_messages,
    listing,
    messages,
    needs_attention,
    with_name_keys,
)
from .stuck_mail import STUCK, WAITING_STATES, is_stuck, stuck

# Every Refused addresses column but Email sorts on the server; the default
# keeps the old Family DUID, then address, order. Family (name) sorts as
# Sent mail's does: surname, then the whole shown name, then Family DUID
# (so each Family's addresses stay together) and address, read from the latest
# ParishSoft data (delivery_metadata.with_name_keys), with Families that
# data no longer has last in both directions. id has no column (no
# page shows it, #2199) but keeps its sort
# for the command line's --sort id, and is the unique tiebreak. No index
# orders these keys (the recipient_refusal_identity index leads with
# organization_id, then family_duid), so each is a top-N sort over the
# unresolved refusals, a small set (one row per refused Family address).
REFUSAL_SORTING = Sorting.by_column(
    {
        "address": ("address",),
        "name": ("family_sort_surname", "family_sort_name", "family_duid", "address"),
        "duid": ("family_duid", "address"),
        "refused": ("created_at",),
        "id": ("id",),
    },
    default="duid",
    descending_first={"refused"},
    tiebreak=("id",),
)
# The coverage decisions on a report email (#1872), each stored as an
# evidence note plus the decision of the same id
# (``ReportEmailCoverageDecision``).
COUNT_ACTIONS = {"count_delivered": "delivered", "count_unsent": "unsent"}


def parse_window(parameters, allowed, sorting=None):
    """Bound all lists and reject repeated, unknown or malformed query options.

    A list passes its ``sorting``, which accepts and validates ``sort``.
    Returns ``(values, window)``.
    """
    names = {"page", "size", *allowed, *({"sort"} if sorting else ())}
    values = filters(parameters, allowed=names)
    if sorting is not None:
        values["sort"] = sorting.parse(values)
    return values, PageWindow(
        expected_version(values.get("page", "1")),
        expected_version(values.get("size", "25")),
    )


# Sent mail's filters (#1562), as query parameters: the Recipient text,
# the Purpose and Delivery choices, the From and Through days with the
# browser zone they are in, the mode and a Family email send.
LISTING_FILTERS = {
    "state",
    "recipient",
    "purpose",
    "start",
    "end",
    "zone",
    "mode",
    "send",
}


def day_bounds(values):
    """Sent mail's From and Through days as UTC bounds on When (#1562).

    Returns ``(since, until)``: the instant ``start`` begins and the instant
    the day after ``end`` begins, in the browser zone ``zone`` names, or
    None for a blank day. A malformed day, a Through before From, or a day
    without a known zone raises ``ValueError`` (``UnknownZone`` for the
    zone), so a filter is never read in another zone than the reader's.
    """
    from datetime import date

    from parishkit.stewardship.web.dates import browser_day_start

    days = []
    for name in ("start", "end"):
        text = values.get(name, "")
        try:
            # Only the date control's own spelling, as System logs reads it.
            if text and not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
                raise ValueError
            days.append(date.fromisoformat(text) if text else None)
        except ValueError:
            raise ValueError("Use whole dates for From and Through.") from None
    start, end = days
    if start and end and end < start:
        raise ValueError("Through must not be before From.")
    zone = values.get("zone", "")
    return (
        browser_day_start(start, zone) if start else None,
        browser_day_start(end + timedelta(days=1), zone) if end else None,
    )


def read_listing(parameters, *, actor=None, default_mode=None):
    """Sent mail: one filtered page of messages, never their content.

    Returns ``values`` (the validated filters), ``window``, ``rows``,
    ``has_next``, ``total`` (a ``bounded_count``), ``send`` (the described
    Family email send it is limited to, or None) and ``snapshot``: the
    current ParishSoft snapshot id the Family sort read, which the page
    passes to ``with_family_names`` so the shown names match the order (or
    None before the first ParishSoft sync). A malformed or
    unknown send is refused rather than ignored, so a filtered link never
    silently lists every email instead (#432).

    ``actor`` is the admitted Administrator, whom the address filter's
    definer read names. ``mode`` defaults to the named send's mode, else to
    ``default_mode``: Production on the page; both modes (None) on the
    command line, as before (#1562).
    """
    from .send_history import SendKey, describe

    values, window = parse_window(parameters, LISTING_FILTERS, DELIVERY_SORTING)
    state, query = values.get("state", "all"), values.get("recipient", "")
    purpose = values.get("purpose", "all")
    send = described = None
    if "send" in values:
        send = SendKey.parse(values["send"])
        described = describe(send)
        if described is None:
            raise ValueError("Unknown Family email send.")
    mode = values.get("mode") or (send.mode if send else default_mode)
    if mode not in (None, *MODES):
        raise ValueError("Invalid delivery filter.")
    since, until = day_bounds(values)
    snapshot = current_snapshot()
    window, rows, has_next, total = listing(
        window,
        state=state,
        query=query,
        sort=values["sort"],
        send=send,
        snapshot=snapshot,
        purpose=purpose,
        mode=mode,
        since=since,
        until=until,
        actor=actor,
    )
    return dict(
        values=values
        | {"state": state, "recipient": query, "purpose": purpose, "mode": mode},
        window=window,
        rows=rows,
        has_next=has_next,
        total=total,
        send=described,
        snapshot=snapshot,
    )


def current_snapshot():
    """The current ParishSoft snapshot id, or None before the first sync."""
    from parishkit.stewardship.source.snapshot_models import SourceCurrent

    return SourceCurrent.objects.values_list("snapshot_id", flat=True).first()


def with_family_names(rows, snapshot, key="family__family_duid"):
    """Each listed row with its Family's name, for the Admin mail pages (#931).

    ``family_name`` is the directory's surname-and-heads name from
    ``snapshot`` (the one the list was sorted by), read by
    ``snapshot_family_names`` as the Timeline names a Family ("Name
    not recorded in ParishSoft" for a blank surname, #1216), or None for an
    Administrator report and for a Family that snapshot lacks.
    The email itself stores no name, so the names are read for the shown
    page only: at most two small queries (its Families and their heads),
    however many rows. ``key`` names each row's Family DUID: an email's
    ``family__family_duid`` on Sent mail, a refusal's ``family_duid`` on
    Refused addresses (#935).
    """
    from parishkit.stewardship.source.snapshot_names import snapshot_family_names
    from parishkit.stewardship.source.source_status import NAME_NOT_RECORDED

    duids = {row[key] for row in rows} - {None}
    names = snapshot_family_names(snapshot, duids, NAME_NOT_RECORDED)
    return [row | {"family_name": names.get(row[key])} for row in rows]


def unresolved_refusals():
    """Every refused address not yet cleared or superseded (#935).

    A refusal is resolved by exactly one resolution row (a verified
    clearance, or ParishSoft's address changing), so the unresolved ones are
    those without one. The set stays small: one row per permanently refused
    Family address.
    """
    from .recipient_models import RecipientRefusal, RecipientRefusalResolution

    return RecipientRefusal.objects.exclude(
        pk__in=RecipientRefusalResolution.objects.values("refusal_id")
    )


def recording_message():
    """The email whose delivery outcome recorded a refusal, as a subquery.

    A refusal keeps only its outbox event (``event_id``); the event names its
    message. The web login reads both columns, never the event's evidence.
    """
    from django.db.models import OuterRef, Subquery

    from .outbox_models import OutboxEvent

    return Subquery(
        OutboxEvent.objects.filter(pk=OuterRef("event_id")).values("message_id")[:1]
    )


def with_refusal_counts(rows):
    """Each listed email with how many of its refused addresses are unresolved.

    Sent mail marks such an email ("1 address refused", #935): a refused
    address does not fail an email another address accepted, so without the
    mark a Delivered email would hide that one head of household never got
    it. Each address counts once: a retry that is refused again records a
    second refusal of the same address against the same email. One grouped
    query for the shown page, however many rows; an email with none counts 0.
    """
    from django.db.models import Count

    from .outbox_models import OutboxEvent

    ids = [row["id"] for row in rows]
    counts = dict(
        unresolved_refusals()
        .filter(
            event_id__in=OutboxEvent.objects.filter(message_id__in=ids).values("id")
        )
        .annotate(message=recording_message())
        .values("message")
        .annotate(count=Count("address", distinct=True))
        .values_list("message", "count")
    )
    return [row | {"refused": counts.get(row["id"], 0)} for row in rows]


def email_refusals(message_id):
    """The unresolved refused addresses one email's delivery recorded (#1015).

    The Mail message page names them, each linking its refusal's own page,
    since the web login never reads the email's recipient list (its
    rendering) and the refused addresses are the ones an Administrator acts
    on. Each address is listed once, by its newest refusal: a retry refused
    again records a second refusal of the same address, as
    ``with_refusal_counts`` counts them. Returns ``[{"id", "address",
    "kind"}]`` in address order, ``kind`` saying whether the provider refused
    it or an Administrator reported it bounced (#806 slice 4); one query.
    """
    from .outbox_models import OutboxEvent

    newest = {}
    for row in (
        unresolved_refusals()
        .filter(
            event_id__in=OutboxEvent.objects.filter(message_id=message_id).values("id")
        )
        .order_by("address", "-created_at", "-id")
        .values("id", "address", "kind")
    ):
        newest.setdefault(row["address"], row)
    return list(newest.values())


# What an address's latest attempt recorded (#806), as the Mail message page
# says it after the address; the keys are the outcomes
# stewardship_delivery_recipient_outcomes_v1 (frozen migration 0068) returns.
OUTCOME_LABELS = {
    "delivered": _("delivered"),
    "refused_for_now": _("refused for now"),
    "refused_permanently": _("refused permanently"),
    "unknown": _("not sure it arrived"),
    "not_delivered": _("not delivered"),
    # From the email's follow-up to its addresses refused for now (#806
    # slice 2, stewardship_delivery_address_retries_v1, frozen migration
    # 0077): still being tried, or a try whose outcome is unknown.
    "retrying": _("refused for now, trying again"),
    "retry_unknown": _("not sure it arrived"),
}
# What the page says instead of "refused for now" when the follow-up ended
# early for one of these reasons (#4136; address_retry.retry_disposition).
FOLLOW_UP_ENDS = {
    "family_responded": _(
        "refused for now; not tried again because the Family has answered"
    ),
    "workgroup_excluded": _(
        "refused for now; not tried again because the Family is in the "
        "No-reminders WorkGroup"
    ),
    "send_stopped": _("refused for now; not tried again because the send was stopped"),
    # Said from the close on, before the follow-up's next turn ends it (#4439).
    "campaign_closed": _(
        "refused for now; not tried again because the campaign has closed"
    ),
}
# The email states after which nothing more is sent for it.
FINAL_STATES = frozenset({"delivered", "permanent_failure", "cancelled"})


def outcome_label(outcome, state):
    """The label to show after an address, given the email's current state.

    The outcome is what the latest attempt's evidence recorded; ``state`` is
    the email's state now, which an Administrator's resolution or a retry
    may have moved on since. "Not sure it arrived" is shown only while the
    email is still in that state: once an Administrator confirms delivery or
    records that it was not sent, or a resend is authorized, the provider's
    uncertainty no longer describes the email, so the address shows nothing.
    "Not delivered" reads "not delivered yet" while the email may still be
    sent (it waits for a retry or is being sent again). Returns None when
    nothing should be shown.
    """
    if outcome == "unknown" and state != "delivery_unknown":
        return None
    if outcome == "not_delivered" and state not in FINAL_STATES:
        return _("not delivered yet")
    return OUTCOME_LABELS[outcome]


def _definer_rows(sql, parameters):
    """Run one Administrator-only definer read; its rows, or None if refused.

    When the function refuses (SQLSTATE 42501), for example because the
    actor stopped being an Administrator after the page admitted them, this
    returns None and the page renders without what it read: the page's
    final authority recheck then refuses the whole answer, rather than the
    read failing as a database error. The call runs in its own savepoint so
    the refusal does not abort the page's transaction. Any other database
    error is raised.
    """
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, parameters)
            return cursor.fetchall()
    except DatabaseError as error:
        if getattr(error.__cause__, "sqlstate", None) != "42501":
            raise
        return None


def address_deliveries(address, actor_id):
    """The ids of the emails meant for ``address``, for Sent mail (#1562).

    Read through ``stewardship_delivery_ids_for_address_v1`` (frozen
    migration 0116), which compares in lower case over the renderings'
    intended recipients, through their index, and returns nothing else.
    Raises ``PermissionError`` when it refuses ``actor_id`` (see
    ``_definer_rows``): the page then answers with its denial.
    """
    rows = _definer_rows(
        "SELECT * FROM public.stewardship_delivery_ids_for_address_v1(%s,%s)",
        (address, actor_id),
    )
    if rows is None:
        raise PermissionError("Email recipients require an Administrator.")
    return [row[0] for row in rows]


def address_users(addresses):
    """``{lower-cased address: (record id, Name)}`` for each current user (#1885).

    Reads the current configuration's users (``AddressRule`` rows with a
    role; older exact-address rules have none) whose address, compared in
    lower case, is one of ``addresses``, in one query. The record id is the
    user's stable id, the one their Timeline's address carries
    (``admin:user_timeline``, #1866), so a page links a user's address
    without ever putting the address in a URL. The Name is "" when the
    entry has none. An address that is not a current user is left out.
    """
    from django.db.models import Subquery
    from django.db.models.functions import Lower

    from parishkit.stewardship.accounts.policy_models import AddressRule
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration

    wanted = {address.lower() for address in addresses}
    if not wanted:
        return {}
    active = SystemConfiguration.objects.values("active_configuration_id")[:1]
    return {
        lowered: (record_id, name or "")
        for lowered, record_id, name in AddressRule.objects.filter(
            configuration_id=Subquery(active), role__isnull=False
        )
        .annotate(lowered=Lower("email"))
        .filter(lowered__in=wanted)
        .values_list("lowered", "record_id", "name")
    }


def administrator_names(addresses, users=None):
    """The Users-page Name of each address, lower-cased, that has one (#1562).

    Taken from the current configuration's users (``address_users``, one
    query), or from ``users``, that read's answer when the caller already
    has it. An address with no entry there (a former Administrator, or a
    Ministry leader with no user entry), or whose entry has no Name, is
    left out, so the page shows the address itself.
    """
    if users is None:
        users = address_users(addresses)
    return {address: name for address, (_, name) in users.items() if name}


# The most ids one call of stewardship_delivery_page_recipients_v1 takes.
PAGE_RECIPIENTS_LIMIT = 500


def administrator_addresses(ids, actor_id):
    """``{message id: address}`` for emails with no Family (#1562, #1592).

    Read through ``stewardship_delivery_page_recipients_v1`` (frozen
    migration 0116), one call per ``PAGE_RECIPIENTS_LIMIT`` ids: a page
    makes one, the Recipient sort one per 500 such emails. A report, a
    notice or a Ministry leader email goes to one address; the first is
    kept. Raises
    ``PermissionError`` when the read refuses ``actor_id``.
    """
    ids = list(ids)
    addresses = {}
    for start in range(0, len(ids), PAGE_RECIPIENTS_LIMIT):
        found = _definer_rows(
            "SELECT message_id, address FROM "
            "public.stewardship_delivery_page_recipients_v1(%s::uuid[],%s)",
            (ids[start : start + PAGE_RECIPIENTS_LIMIT], actor_id),
        )
        if found is None:
            raise PermissionError("Email recipients require an Administrator.")
        for message_id, address in found:
            addresses.setdefault(message_id, address)
    return addresses


def member_names(ids, actor_id):
    """``{message id: name}``: a ParishSoft Member's name for each email.

    Read through ``stewardship_delivery_page_member_names_v1`` (frozen
    migration 0145, #1562), one call per ``PAGE_RECIPIENTS_LIMIT`` ids: for
    each email with no Family, the one name of a Member whose contact
    record in the current ParishSoft data lists its address, in the Users
    page's default-Name order (a Member of an active Family first, then a
    head of household, then by name and Member DUID). An email no Member's
    address matches is left out. Raises ``PermissionError`` when the read
    refuses ``actor_id``.
    """
    ids = list(ids)
    names = {}
    for start in range(0, len(ids), PAGE_RECIPIENTS_LIMIT):
        found = _definer_rows(
            "SELECT message_id, name FROM "
            "public.stewardship_delivery_page_member_names_v1(%s::uuid[],%s)",
            (ids[start : start + PAGE_RECIPIENTS_LIMIT], actor_id),
        )
        if found is None:
            raise PermissionError("Email recipients require an Administrator.")
        names.update(found)
    return names


def person_names(addresses, actor_id, users=None):
    """``{message id: name}`` Sent mail shows for each email to a person.

    ``addresses`` maps each email's id to its address
    (``administrator_addresses``). The name is the address's Users-page
    Name (``administrator_names``), else, by Administrator decision
    (2026-10-20, #1562), a ParishSoft Member's name for it
    (``member_names``), read only for the emails whose address has no
    Users-page Name; an email with neither is left out, so the page shows
    the address itself. ``users`` is ``address_users``'s answer for these
    addresses when the caller already read it.
    """
    users = administrator_names(addresses.values(), users)
    unnamed = [
        key for key, address in addresses.items() if address.lower() not in users
    ]
    members = member_names(unnamed, actor_id) if unnamed else {}
    named = {key: users.get(address.lower()) for key, address in addresses.items()}
    return {
        key: named[key] or members[key]
        for key in addresses
        if named[key] or key in members
    }


def with_recipients(rows, actor_id):
    """Each listed email with whom it is for, for Sent mail's Recipient (#1562).

    A Family email is named by its Family (``with_family_names``). An email
    with no Family (a report or notice, sent to one Administrator address,
    or a Ministry leader's sign-in email, to one leader's address) gains
    ``recipient_address``, read for the shown page through
    ``stewardship_delivery_page_recipients_v1`` (frozen migration 0116),
    and ``recipient_name``, its name (``person_names``: the Users-page
    Name, else a ParishSoft Member's) or None: one definer read and one
    query, however many rows (and the Member-name read when an address has
    no Users-page Name), and none when the page lists only Family emails.
    ``recipient_user_id`` is the record id of the current user whose
    address it is, for the link to that user's Timeline (#1885), or None;
    it comes from the same query of the users as the names.
    Raises ``PermissionError`` when a read refuses ``actor_id``.
    """
    addresses = administrator_addresses(
        [row["id"] for row in rows if row["family_id"] is None], actor_id
    )
    users = address_users(addresses.values())
    names = person_names(addresses, actor_id, users)
    return [
        row
        | {
            "recipient_address": addresses.get(row["id"]),
            "recipient_name": names.get(row["id"]),
            "recipient_user_id": users.get(
                (addresses.get(row["id"]) or "").lower(), (None,)
            )[0],
        }
        for row in rows
    ]


def email_recipients(message_id, actor_id, state):
    """One email's recipient addresses, for its Mail message page (#1024).

    The addresses live only in the email's rendering, which the web login
    may not read; ``stewardship_delivery_recipients_v1`` (frozen migration
    0058) returns them, and nothing else from the rendering, only when
    ``actor_id`` is an Administrator. Returns ``{"intended": [...],
    "routed": [...]}``, each list in its stored order: whom the email is
    for, and where it was sent (the same addresses in Production; the
    Testing recipient in Testing mode). Both lists are empty for an email
    with no rendering yet.

    Each list also comes as ``intended_rows`` and ``routed_rows``: pairs of
    an address and the label of what the latest attempt recorded for it,
    given the email's current ``state`` (#806, see ``address_outcomes`` and
    ``outcome_label``), or None where there is none to show. An address whose
    follow-up ended early, or only waits for the campaign's close to end it,
    says why (``FOLLOW_UP_ENDS``); its outcome stays as recorded.
    ``reached`` is ``(delivered, total)`` when an accepted attempt reached
    only some of its addresses, ``refused_for_now`` says whether any
    address was refused for now and not tried again, and ``retrying``
    whether any is still being tried again (#806 slice 2). ``outcomes`` maps
    each routed address to what was recorded for it, an ``OUTCOME_LABELS``
    key, for ``delivery_reach`` (#3743); it is empty where there is none.

    Returns None when either definer read refuses (see ``_definer_rows``).
    """
    rows = _definer_rows(
        "SELECT kind, address FROM public.stewardship_delivery_recipients_v1(%s,%s)",
        (message_id, actor_id),
    )
    outcomes = None if rows is None else address_outcomes(message_id, actor_id)
    if outcomes is None:
        return None
    # An address refused for now may have been followed up since (#806):
    # what the follow-up did replaces the attempt's "refused for now".
    ended = None
    if any(pair[1] == "refused_for_now" for pair in outcomes):
        follow_ups = address_follow_ups(message_id, actor_id)
        if follow_ups is None:
            return None
        outcomes = followed_up(outcomes, follow_ups)
        if any(pair[1] == "refused_for_now" for pair in follow_ups):
            ended = FOLLOW_UP_ENDS.get(follow_up_reason(message_id))
        elif any(pair[1] == "retrying" for pair in follow_ups) and closed_follow_up(
            message_id
        ):
            ended = FOLLOW_UP_ENDS["campaign_closed"]
    recipients = {"intended": [], "routed": []}
    for kind, address in rows:
        recipients[kind].append(address)
    # The outcomes describe the routed envelope. Use them only when they
    # are for exactly the list shown: the two reads are separate statements,
    # so a rendering made between them must not mislabel an address.
    labels = dict(outcomes)
    if [pair[0] for pair in outcomes] != recipients["routed"]:
        labels = {}
    for kind in ("intended", "routed"):
        # In Production the routed list is the intended one, so the To: line
        # carries the outcomes; in Testing mode they follow the Testing line.
        shown = kind == "routed" or recipients["routed"] == recipients["intended"]
        recipients[kind + "_rows"] = [
            (
                address,
                (
                    ended
                    if ended and labels[address] in {"refused_for_now", "retrying"}
                    else outcome_label(labels[address], state)
                )
                if shown and labels
                else None,
            )
            for address in recipients[kind]
        ]
    # Counted over the envelope, so a repeated address counts each time.
    found = [pair[1] for pair in outcomes] if labels else []
    delivered = found.count("delivered")
    recipients["reached"] = (
        (delivered, len(found)) if 0 < delivered < len(found) else None
    )
    recipients["refused_for_now"] = "refused_for_now" in found
    recipients["retrying"] = "retrying" in found
    recipients["outcomes"] = labels
    return recipients


def with_user_links(recipients, users=None):
    """One email's recipients with the user each intended address is (#1885).

    Adds ``intended_links`` to ``email_recipients``'s answer: the
    ``intended_rows`` pairs, each with the record id of the current user
    whose address it is (``address_users``, one query, unless ``users``
    gives its answer), or None, so the Mail message page links that
    address to the user's Timeline. Returns None for None (a refused read)
    and reads nothing for an email with no intended address.
    """
    if recipients is None:
        return None
    if users is None:
        users = address_users(recipients["intended"])
    return recipients | {
        "intended_links": [
            (address, outcome, users.get(address.lower(), (None,))[0])
            for address, outcome in recipients["intended_rows"]
        ]
    }


def followed_up(outcomes, follow_ups):
    """``outcomes`` with each followed-up position's outcome replaced.

    ``follow_ups`` are ``(position, outcome)`` pairs indexing the same
    routed envelope; a position outside it is ignored.
    """
    merged = list(outcomes)
    for position, outcome in follow_ups:
        if 0 <= position < len(merged):
            merged[position] = (merged[position][0], outcome)
    return merged


def address_follow_ups(message_id, actor_id):
    """What the email's follow-up did for each address refused for now.

    Read through ``stewardship_delivery_address_retries_v1`` (frozen
    migration 0077, #806), with the same caller checks as the outcomes read,
    for the same attempt: ``(position, outcome)`` pairs, the outcome being
    "delivered", "refused_permanently", "retrying", "retry_unknown" or
    "refused_for_now" (given up). None of them when the attempt opened no
    follow-up. Returns None when refused (see ``_definer_rows``).
    """
    rows = _definer_rows(
        "SELECT envelope_position, outcome"
        " FROM public.stewardship_delivery_address_retries_v1(%s,%s)",
        (message_id, actor_id),
    )
    return None if rows is None else [tuple(row) for row in rows]


def follow_up_reason(message_id):
    """Why the email's newest follow-up ended, as its row records it.

    The definer read of ``address_follow_ups`` says only that it gave up, so
    this reads the row's reason by a column grant (``runtime_grants``): the
    web login reads neither the sealed code and link nor any other outcome.
    A delivered email is never sent as a whole again, so its newest row is
    the follow-up that read reported.
    """
    from .address_retry_models import AddressRetry

    return (
        AddressRetry.objects.filter(message_id=message_id)
        .order_by("-created_at")
        .values_list("reason", flat=True)
        .first()
    )


def closed_follow_up(message_id):
    """Whether the email's follow-up only waits to be ended by the close (#4439).

    Not while a try is under way, which may still reach the address. Read only
    for an address still being tried.
    """
    from .outbox_models import OutboxMessage

    return (
        OutboxMessage.objects.filter(pk=message_id, address_retries__state="waiting")
        .filter(campaign_closed())
        .exists()
    )


def address_outcomes(message_id, actor_id):
    """What the latest attempt recorded for each of an email's routed addresses.

    Read through ``stewardship_delivery_recipient_outcomes_v1`` (frozen
    migration 0068, #806), which validates the attempt's stored evidence
    and returns ``(address, outcome)`` pairs in envelope order, outcome
    being a key of ``OUTCOME_LABELS``; it returns none before the newest
    rendering's first finished attempt. Returns None when refused (see
    ``_definer_rows``).
    """
    rows = _definer_rows(
        "SELECT address, outcome"
        " FROM public.stewardship_delivery_recipient_outcomes_v1(%s,%s)",
        (message_id, actor_id),
    )
    return None if rows is None else [tuple(row) for row in rows]


# Why the Mail message page's "Report a bounced address" is unavailable
# (#806 slice 4), by the first missing prerequisite.
BOUNCE_UNAVAILABLE = {
    "not_delivered": _(
        "Available once this email is delivered: only a delivered email can bounce."
    ),
    "closed": _(
        "Not available right now. It needs a current campaign that accepts "
        "changes and up-to-date ParishSoft data."
    ),
    # One refusal per attempt and address is kept for good, so an address whose
    # refusal was resolved is not set aside, yet can't be reported here (#4380).
    "resolved": _(
        "An address of this email was already refused or reported as bounced, and "
        "has been cleared or corrected since, so it can't be reported here again. "
        "If a later email to it bounces, report that on the later email's page."
    ),
    "none_left": _("Every address of this email is already set aside."),
}


def current_recipients(family_id):
    """The Family's current, unrefused addresses, as preparation reads them.

    An invoker read of ParishSoft data web already reads; a reported bounce
    of the only one leaves the Family with no campaign email (#806).
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT jsonb_array_elements_text("
            "public.stewardship_family_mail_recipients_v1(%s))",
            [family_id],
        )
        return [address for (address,) in cursor.fetchall()]


def reported_bounces(message_id):
    """The bounce reports recorded for one email, oldest first (#806 slice 4).

    Each has its ``id``, ``address`` and ``created_at``, ``cleared`` when it no
    longer sets the address aside, and ``verified`` when an Administrator
    cleared it, rather than ParishSoft's address changing.
    """
    from django.db.models import Exists, OuterRef

    from .outbox_models import OutboxEvent
    from .recipient_models import RecipientRefusal, RecipientRefusalResolution

    resolved = RecipientRefusalResolution.objects.filter(refusal_id=OuterRef("pk"))
    return list(
        RecipientRefusal.objects.filter(
            kind="reported_bounce",
            event_id__in=OutboxEvent.objects.filter(message_id=message_id).values("id"),
        )
        .annotate(
            cleared=Exists(resolved),
            verified=Exists(resolved.filter(reason="verified_admin")),
        )
        .order_by("created_at", "id")
        .values("id", "address", "created_at", "cleared", "verified")
    )


def bounce_panel(delivery, recipients, *, can_change):
    """What the Mail message page's "Report a bounced address" panel shows.

    Only a Production Family email has the panel (#806 slice 4); returns None
    for Testing mail and Administrator reports. Otherwise returns
    ``addresses``, the email's addresses an Administrator may report (those
    the Family has no unresolved refusal of, and none recorded against the
    email's newest delivered attempt, which a report would name),
    ``unavailable``, the reason the report cannot be made now (a
    ``BOUNCE_UNAVAILABLE`` text) or None, and ``reported``, the bounce
    reports already recorded for this email (``reported_bounces``).
    ``last`` is the Family's only
    address left, when it is one of the offered ones: its current recipients
    (the ParishSoft addresses with no unresolved refusal, as the next email
    would read them) are that one address, so reporting it would leave the
    Family with no campaign email; otherwise None. ``recipients`` is
    ``email_recipients``' answer (None when its definer refused, which
    leaves no address to offer); ``can_change`` says the campaign accepts
    Admin changes (the page offers its evidence note).
    """
    from .outbox_models import OutboxEvent
    from .recipient_models import RecipientRefusal

    if delivery["mode"] != "production" or delivery["family__family_duid"] is None:
        return None
    events = OutboxEvent.objects.filter(message_id=delivery["id"])
    delivered = (
        events.filter(state="delivered")
        .order_by("-version")
        .values_list("id", flat=True)
        .first()
    )
    aside = set(
        unresolved_refusals()
        .filter(family_duid=delivery["family__family_duid"])
        .values_list("address", flat=True)
    )
    recorded = set(
        RecipientRefusal.objects.filter(event_id=delivered).values_list(
            "address", flat=True
        )
    )
    shown = (recipients or {}).get("intended", [])
    addresses = [
        address for address in dict.fromkeys(shown) if address not in aside | recorded
    ]
    current = current_recipients(delivery["family_id"])
    last = current[0] if len(current) == 1 and current[0] in addresses else None
    if delivery["state"] != "delivered" or delivered is None:
        reason = "not_delivered"
    elif not can_change:
        reason = "closed"
    elif not addresses:
        # With none offered, an address not set aside has a resolved refusal.
        reason = "resolved" if set(shown) - aside else "none_left"
    else:
        reason = None
    return dict(
        addresses=addresses,
        unavailable=BOUNCE_UNAVAILABLE[reason] if reason else None,
        reported=reported_bounces(delivery["id"]),
        last=last,
        command_id=uuid4(),
    )


def offered_actions(
    state, task_state, *, campaign_state, can_resolve, can_retry, countable=False
):
    """The resolutions a message's page offers now, in the page's order.

    ``state`` is the message's state and ``task_state`` its latest delivery
    task's (None without one); ``can_resolve`` is the campaign's export
    admission and ``can_retry`` the message's resend admission
    (``stewardship_delivery_retry_admitted_v1``). The bulk actions on
    Sent mail (``delivery_bulk``) select by these same rules, so a bulk
    action never touches a message whose own page would not offer it.
    ``countable`` says the message is a report email that was once unknown
    and then cancelled, with no coverage decision yet (#1872): it is
    offered both decisions, whatever its task's state, since neither sends.
    """
    actions = ["note"] if campaign_state != "archived" and can_resolve else []
    if countable and actions and state == "cancelled":
        return actions + list(COUNT_ACTIONS)
    if task_state == "failed" and actions:
        if state == "delivery_unknown":
            # Both settle the attempt from external evidence without a
            # send, so neither depends on the resend admission (can_retry).
            actions += ["accept", "confirm_unsent"]
            if can_retry:
                actions.append("resend")
        elif can_retry:
            if state == "permanent_failure":
                actions.append("retry_failed")
            elif is_stuck(state, task_state):
                actions.append("retry_unsent")
    return actions


# The question each state's outcome panel asks (#1563), as (choice,
# action) pairs in the page's order: each answer is exactly one existing
# resolution action. Not sure it arrived asks "What did you find?" ("It
# was sent", "It was not sent" then "Send it again?" Yes or No, "I can't
# tell yet"); Failed asks "Send it again?"; an email that failed before it
# was sent (stuck_mail, #3734) offers only "Try again now".
QUESTIONS = {
    "delivery_unknown": (
        ("sent", "accept"),
        ("resend", "resend"),
        ("not_sent", "confirm_unsent"),
        ("unsure", "note"),
    ),
    "permanent_failure": (("send_again", "retry_failed"), ("keep_failed", "note")),
    "pending": (("try_again", "retry_unsent"),),
    "retry_wait": (("try_again", "retry_unsent"),),
    # A report email once unknown and then cancelled, which a later send of
    # its report waits on (#1872), asks "Did it reach its recipient?"; any
    # other cancelled email asks nothing.
    "cancelled": (("reached", "count_delivered"), ("not_reached", "count_unsent")),
}
# A notice's question (#2295), and a Ministry leader email's (#2300): its
# page never sends it again, so one that is Not sure it arrived asks "What
# did you find?" without the send-again question, and every other state
# asks nothing (a Failed one is final here), so its page never shows an
# answer it can never give.
NOTICE_QUESTIONS = {
    "delivery_unknown": (
        ("sent", "accept"),
        ("not_sent", "confirm_unsent"),
        ("unsure", "note"),
    ),
}
# Why a Family email of a stopped send is not sent again (#531): its page's
# reason, and resolve_delivery's refusal of a resend.
SEND_STOPPED_TEXT = _(
    "This send was stopped, so this email is not sent again. “Send to "
    "the rest”, below the Mail queue's Family send panel, emails the "
    "Families a stopped send skipped."
)
# Why a failed reminder is not sent again once a later one reached the Family
# (#4143): its page's reason, and resolve_delivery's refusal of a resend.
LATER_REMINDER_TEXT = _(
    "A later reminder has reached this Family, or may have, so this earlier one is "
    "not sent again."
)
# Why a reminder email planning cancelled for a Family whose invitation
# reached it after a stopped reminder's time is not sent again (#2563): its
# page's reason, and resolve_delivery's refusal of a resend.
INVITATION_AFTER_REMINDER_TEXT = _(
    "This Family's invitation reached it after this reminder's time, so the "
    "Family skips this reminder and it is not sent again."
)
# Why an invitation is not sent again once planning made a newer one (#4454): its
# page's reason, beside the link to the newer one (delivery_reach.failed_next), and
# resolve_delivery's refusal of a resend.
NEWER_INVITATION_TEXT = _(
    "A newer invitation was made for this Family, so this one is not sent again."
)
# Why a failed email is not tried again while a confirmed change to the
# campaign's email waits to be applied (#4122): resolve_delivery's refusal and a
# bulk action's reason. The page names the change instead (resume-change.html).
CHANGE_WAITING_TEXT = _(
    "A change to the campaign's emails, their dates or the sender's settings is "
    "waiting to be applied, and email sent now would go out without it. Settle any "
    "email marked Not sure it arrived, wait until the change is applied, then try "
    "again."
)
# Why a report email is not sent again by hand while a change that takes its own
# recipient away waits to be applied, however long (#4137): its page's reason, a
# bulk action's, and resolve_delivery's refusal. A change to Users does so by
# removing the person or by a new role.
RECIPIENT_LEAVING_TEXT = _(
    "A change to the report or to Users that takes this recipient off the report, or "
    "deletes it, is waiting to be applied, so this email is not sent again."
)
# The warning once such a change is overdue, where the page can't name it: a
# report's Send now dialog (#4129).
CHANGE_OVERDUE_TEXT = _(
    "A change to the campaign's emails, their dates or the sender's settings has "
    "still not been applied. Email sent now goes out without it. To have it go out "
    "with the change, ask the server operator why it is not applied, and wait until "
    "it is."
)
# The actions that a waiting change refuses. Never the resend of an email that is
# Not sure it arrived: that email may be what holds the change.
CHANGE_WAITS_FOR = frozenset({"retry_failed", "retry_unsent"})
# The actions that send the email again, whose refusal the page explains by
# the admission condition that failed (retry_refusal).
SENDING_ACTIONS = frozenset({"resend", "retry_failed", "retry_unsent"})
# Why an answer is unavailable, in the order the codes are checked (#1563;
# admin-portal spec, Resolution questions). From ``send_stopped`` on they
# explain a refused send only.
UNAVAILABLE_REASONS = {
    "archived": _("The campaign is archived, so its email can't be changed."),
    "held": _(
        "Other campaign work (a restore review, or a cleanup, purge or go-live "
        "step) is under way, so this email can't be resolved until it "
        "finishes or is cancelled."
    ),
    "task_running": _(
        "This email's background task has not finished, so it can be "
        "answered once it has."
    ),
    # A notice's or Ministry leader email's own two (#2295, #2300), in
    # place of held and task_running: it belongs to no campaign, and its
    # page shows only this line.
    "notice_held": _(
        "This email can be settled once the system's setup is active and "
        "no restore is waiting for review."
    ),
    "notice_task_running": _(
        "This email's background task has not finished, so it can be "
        "settled once it has."
    ),
    # A Family email of a send an Administrator stopped (#531): the stop
    # covers the whole send, so a resend would only be cancelled.
    # SEND_STOPPED_TEXT is the same words, for the server's refusal.
    "send_stopped": SEND_STOPPED_TEXT,
    # A reminder email of a stopped reminder's resend that the Family is not
    # owed, its invitation having come later (#2563): the Family skips that
    # reminder. INVITATION_AFTER_REMINDER_TEXT is the same words.
    "invitation_after_reminder": INVITATION_AFTER_REMINDER_TEXT,
    # A reminder email that a later reminder overtook (#4143).
    # LATER_REMINDER_TEXT is the same words.
    "later_reminder": LATER_REMINDER_TEXT,
    "campaign_ended": _("The campaign has ended, so it is not sent again."),
    "family_responded": _("The Family has already responded, so it is not sent again."),
    "family_unreachable": _(
        "The Family can't be emailed now: its addresses were refused or bounced, "
        "ParishSoft gives no address for it that can be used, or it is not in the "
        "campaign (it left, or has no active Member)."
    ),
    # An invitation that planning made again (#4454). NEWER_INVITATION_TEXT is the
    # same words.
    "newer_invitation": NEWER_INVITATION_TEXT,
    "paused": _("Campaign email is paused; it can be sent again once mail is resumed."),
    "not_admitted": _(
        "Sending it again is not available right now. It needs the campaign "
        "to be open, campaign email not paused, up-to-date ParishSoft data, "
        "and no other email already covering this one."
    ),
    "recipient_leaving": RECIPIENT_LEAVING_TEXT,
    "change_waiting": CHANGE_WAITING_TEXT,
}


def email_outcome(state, refused):
    """Which outcome panel one email's page shows (#1563).

    ``refused`` says the email's delivery recorded unresolved refused
    addresses: a delivered email with one still needs the Administrator,
    who checks and clears it. ``state`` is the state the email reads as, so
    ``STUCK`` for one nothing will send without a person (``stuck_mail``).
    """
    if state == STUCK:
        return STUCK
    if state == "delivered":
        return "needs_resolution" if refused else "delivered"
    if state == "cancelled":
        return "cancelled"
    if state in {"delivery_unknown", "permanent_failure"}:
        return "needs_resolution"
    return "still_sending"


def question_choices(
    state, task_state, actions, *, blocked, refusal, countable=False, notice=False
):
    """The answers an email's outcome panel offers, with why any is unavailable.

    Returns ``[{"choice", "action", "unavailable"}]`` in the page's order
    (``QUESTIONS``); ``unavailable`` is None for an answer whose action is
    offered now (it is in ``actions``, from ``offered_actions``, so the
    page never offers what the server would refuse) or else a key of
    ``UNAVAILABLE_REASONS``. ``blocked`` is the reason nothing can be
    changed (no campaign, archived, held) or None; ``refusal`` is why the
    resend admission refused a send (``retry_refusal``), or None. A
    still-sending email asks nothing until its background task has failed,
    as before. A cancelled email asks only when ``countable`` (a report
    email whose coverage decision is still to be made, #1872); its answers
    send nothing, so they never wait for a task. A ``notice`` (an
    operational or security notice, #2295, or a Ministry leader email,
    #2300: ``EVIDENCE_PURPOSES``) asks ``NOTICE_QUESTIONS``, and
    an answer of one is unavailable only as ``notice_held`` (its ``blocked``)
    or ``notice_task_running``, never for a campaign's reason.
    """
    if state in WAITING_STATES and not is_stuck(state, task_state):
        return []
    if state == "cancelled" and not countable:
        return []
    rows = []
    for choice, action in (NOTICE_QUESTIONS if notice else QUESTIONS).get(state, ()):
        if action in actions:
            reason = None
        elif blocked:
            reason = blocked
        elif task_state != "failed":
            reason = "notice_task_running" if notice else "task_running"
        else:
            # Every other answer is offered whenever the campaign accepts
            # changes and the task failed, so only a send can be refused here.
            reason = refusal or "not_admitted"
        rows.append(dict(choice=choice, action=action, unavailable=reason))
    return rows


def overtaken_change(campaign_id, reader_id=None):
    """The confirmed change that an email of the campaign sent or made by hand now
    would go out without (``change_waits.mail_change``), or None (#4122, #4129)."""
    from parishkit.stewardship.accounts.change_waits import mail_change
    from parishkit.stewardship.campaigns.models import Campaign

    return mail_change(Campaign.objects.get(pk=campaign_id), reader_id)


def recipient_leaving(message_id, purpose):
    """Whether a waiting change takes the recipient of this report email away
    (``leaving_recipients``, #4137). Nothing is read for any other email."""
    if purpose != "admin_report":
        return False
    from parishkit.stewardship.reports.report_email_cohort import leaving_recipients

    return bool(leaving_recipients([message_id]))


def retry_refusal(message, *, remade=False):
    """Which condition refuses sending ``message`` again, for its page (#1563).

    Called only after ``stewardship_delivery_retry_admitted_v1`` refused, or for
    an invitation with a newer one (``remade``, ``MESSAGE_REMADE_SQL``, #4454),
    which is ``newer_invitation`` unless the campaign ended, the Family responded
    or it can't be emailed. So the admitted or refused answer is always the
    server's own; this only names a likely cause, and returns None (the generic
    reason) when none of these explains it. One query of columns the web login
    reads, in the order the page names them: a Production invitation or reminder
    whose campaign is no longer scheduled or active or whose end has passed
    (``campaign_ended``), or whose Family has responded
    (``family_responded``); a Production Family email whose Family is no
    longer active, eligible and deliverable (``family_unreachable``); or
    Production campaign email paused, which fences every send but the
    resend of a delivery that may have arrived (``paused``). Testing mail
    is never diagnosed: its admission follows the rehearsal instead.
    A campaign with no active configuration reads as not ended: the
    answer then names the generic reason rather than "campaign ended".
    """
    if message["mode"] != "production":
        return None
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT c.state IN ('scheduled','active')"
            " AND COALESCE(p.ends_at>now_at, true),"
            " f.effective_submission_id IS NOT NULL,"
            " f.active AND f.email_eligible AND f.email_deliverable,"
            " c.delivery_paused"
            " FROM stewardship_campaign c"
            " CROSS JOIN LATERAL (SELECT stewardship_campaign_now_v1() AS now_at) n"
            " LEFT JOIN stewardship_campaign_configuration p"
            " ON p.id=c.active_configuration_id"
            " LEFT JOIN stewardship_family_campaign f ON f.id=%s"
            " WHERE c.id=%s",
            (message["family_id"], message["campaign_id"]),
        )
        found = cursor.fetchone()
    if found is None:
        return None
    open_now, responded, reachable, paused = found
    invitation = message["purpose"] in {"initial", "reminder"}
    for reason, holds in (
        ("campaign_ended", invitation and not open_now),
        ("family_responded", invitation and responded),
        ("family_unreachable", message["family_id"] is not None and not reachable),
        # After it: while the Family can't be emailed, the newer invitation may be
        # cancelled, which the page doesn't link.
        ("newer_invitation", remade),
        ("paused", paused and message["state"] != "delivery_unknown"),
    ):
        if holds:
            return reason
    return None


def coverage_undecided(message):
    """Whether a report email may take a coverage decision now (#1872).

    It must be a report email that ended cancelled after its outcome was
    once unknown, with no decision yet, and nobody recorded since that it was
    not sent (#4128): no outcome can ever settle it, so a later send of its
    report would wait on it for good. That is the comparison's own rule
    (``was_unknown`` of frozen file 0293). The decision guard (frozen file
    0164) admits the decision for any once unknown email, and also checks that
    the email belongs to a report cohort, that the evidence note of the same
    id is this Administrator's, at the email's current version and from the
    same transaction, and that the campaign accepts Admin changes.
    """
    from parishkit.stewardship.reports.models import ReportEmailCoverageDecision

    from .outbox_models import OutboxEvent

    # "It was not sent", then Yes or No.
    answered = OutboxEvent.objects.filter(
        Q(action="authorize_resend")
        | Q(action="fail_unaccepted", reason="admin_confirmed_unsent"),
        message_id=message["id"],
        version__gt=OuterRef("version"),
    )
    return (
        message["purpose"] == "admin_report"
        and message["state"] == "cancelled"
        and OutboxEvent.objects.filter(
            ~Exists(answered), message_id=message["id"], state="delivery_unknown"
        ).exists()
        and not ReportEmailCoverageDecision.objects.filter(
            message_id=message["id"]
        ).exists()
    )


def with_coverage_decisions(message, notes):
    """Each note, named by the coverage decision recorded with it (#1872).

    A decision is stored as an evidence note plus the decision of the same
    id, so its note reads ``count_delivered`` or ``count_unsent`` rather
    than a bare note. Only a report email can have one, so other emails'
    notes are returned as they are, with no query.
    """
    if message["purpose"] != "admin_report" or not notes:
        return notes
    from parishkit.stewardship.reports.models import ReportEmailCoverageDecision

    decided = dict(
        ReportEmailCoverageDecision.objects.filter(
            pk__in=[note["id"] for note in notes]
        ).values_list("id", "decision")
    )
    actions = {value: key for key, value in COUNT_ACTIONS.items()}
    return [
        note | {"action": actions[decided[note["id"]]]}
        if note["id"] in decided
        else note
        for note in notes
    ]


def report_waiting(actor_id):
    """The report sends waiting on an earlier email, for an Administrator (#1872).

    Read through ``stewardship_report_email_waiting_v1`` (frozen file
    0165): one row per waiting send and per earlier email it waits on, as
    ``{"send", "due_at", "message_id"}``, ids and times only, never an
    address. Raises ``PermissionError`` when the read refuses ``actor_id``
    (see ``_definer_rows``).
    """
    rows = _definer_rows(
        "SELECT preparation_id, due_at, message_id "
        "FROM public.stewardship_report_email_waiting_v1(%s)",
        (actor_id,),
    )
    if rows is None:
        raise PermissionError("Waiting report sends require an Administrator.")
    return [
        dict(send=send, due_at=due_at, message_id=message_id)
        for send, due_at, message_id in rows
    ]


def waiting_emails(actor_id):
    """Sent mail's waiting note (#1872): each email a report send waits on.

    One entry per earlier email, oldest first, with its id, when it was
    created and how many sends wait on it. One definer read, and one query
    for the emails' times only when any send waits.
    """
    from .outbox_models import OutboxMessage

    counts = {}
    for row in report_waiting(actor_id):
        counts[row["message_id"]] = counts.get(row["message_id"], 0) + 1
    if not counts:
        return []
    created = dict(
        OutboxMessage.objects.filter(pk__in=counts).values_list("id", "created_at")
    )
    return sorted(
        (
            dict(id=message, created_at=created.get(message), sends=count)
            for message, count in counts.items()
        ),
        key=lambda entry: (
            entry["created_at"] is None,
            entry["created_at"],
            entry["id"],
        ),
    )


def _running_senders(now):
    """The running mail senders, grouped as System health's panel groups them."""
    from parishkit.stewardship.system_health import group_processes

    from .service_status_models import ServiceStatus

    rows = ServiceStatus.objects.filter(service="mail-dispatch").values(
        "service",
        "process",
        "target",
        "started_at",
        "reported_at",
        "application_version",
        "debug_logging",
        "sender_state",
        "sender_since",
        "sender_until",
    )
    return [line for line in group_processes(list(rows), now) if line.running]


def _sender_hold(purpose):
    """Why the mail sender sends no email of ``purpose`` now, or None.

    It is what the running senders last reported (one query). The daily
    limit holds only the purposes dispatch counts against it.
    """
    from parishkit.stewardship.accounts.sessions import database_now

    from .family_mail_dispatch import BULK_PURPOSES
    from .mail_holds import Hold

    states = {line.sender_state for line in _running_senders(database_now())}
    for hold in (Hold.HALTED, Hold.OUTAGE, Hold.GMAIL):
        if hold in states:
            return hold
    return Hold.DAILY if Hold.DAILY in states and purpose in BULK_PURPOSES else None


def _wait_context(message, reason, other):
    """What the pages say of one waiting email's ``reason``, or None.

    ``mail_holds.WORDS`` with its link made: ``href`` opens the other email,
    this Family's Timeline or refused addresses, or the page that settles it.
    """
    from django.urls import reverse

    from .mail_holds import WORDS

    if reason is None:
        return None
    words = WORDS[reason]
    href = ""
    if words.page == "delivery":
        href = reverse("admin:delivery", args=[other["id"]])
    elif words.page == "timeline":
        href = reverse("admin:timeline", args=[message["family_id"]])
    elif words.page:
        href = reverse("admin:" + words.page)
        if words.page == "delivery_refusals" and message["family__family_duid"]:
            href += f"?duid={message['family__family_duid']}"
    return words._asdict() | dict(reason=str(reason), href=href, other=other)


def _hint(read):
    """What ``read()`` gives, or None, logged, if it fails.

    A wait's reason is only a hint, so no failure to read it may take down the
    page where the emails themselves are settled. It is read in a savepoint, so
    a refused statement or a time limit does not abort the page's transaction.
    """
    try:
        with transaction.atomic():
            return read()
    except Exception as error:
        emit_failure(error, level=logging.WARNING, name_class=True)
        return None


def _reasons(emails):
    """``{id: (Hold, other email or None)}`` for these waiting emails of the campaign.

    A Family email's is mail dispatch's own decision (``hold_facts.read_waits``).
    Of a report email's only one is named: a change not applied yet takes its
    recipient away (``leaving_recipients``, #4144). If that can't be read, the
    Family emails keep theirs.
    """
    from parishkit.stewardship.reports.report_email_cohort import leaving_recipients

    from .hold_facts import read_waits
    from .mail_holds import Hold

    reports = [row["id"] for row in emails if row["purpose"] == "admin_report"]
    found = read_waits([row["id"] for row in emails if row["id"] not in reports])
    if reports:
        leaving = _hint(lambda: leaving_recipients(reports)) or ()
        found |= {each: (Hold.LEAVING, None) for each in leaving}
    return found


def with_waits(rows):
    """Each listed email with ``wait``: what a waiting email waits for.

    It is mail dispatch's own decision, read without its locks (``_reasons``),
    for the page's rows together: the number of queries does not grow with the
    rows, and a page with no waiting Family or report email takes none. None for
    every other email, for one that waits only for its turn, and for all of them
    if the reasons could not be read (``_hint``).
    """
    from .hold_facts import FAMILY_PURPOSES

    named = FAMILY_PURPOSES | {"admin_report"}
    waiting = {
        row["id"]: row
        for row in rows
        if row["shown_state"] in WAITING_STATES and row["purpose"] in named
    }

    def read():
        """Each waiting email's reason, in words."""
        return {
            identifier: _wait_context(waiting[identifier], *found)
            for identifier, found in _reasons(list(waiting.values())).items()
        }

    waits = (_hint(read) if waiting else None) or {}
    return [row | {"wait": waits.get(row["id"])} for row in rows]


def email_wait(message):
    """What one still-waiting email waits for, for its page, or None.

    Its own reason (``with_waits``); for a Family email that waits only for its
    turn, why the mail sender sends nothing (``_sender_hold``). None as well if
    the reason could not be read (``_hint``).
    """
    from .hold_facts import FAMILY_PURPOSES

    family = message["purpose"] in FAMILY_PURPOSES
    if not family and message["purpose"] != "admin_report":
        return None

    def read():
        """The email's reason, in words."""
        reason, other = _reasons([message]).get(message["id"], (None, None))
        if reason is None and family:
            reason = _sender_hold(message["purpose"])
        return _wait_context(message, reason, other)

    return _hint(read)


def read_detail(message_id, parameters, actor=None):
    """One delivery: its metadata, history, latest task, notes and actions.

    The history's upper version is pinned to the message read, so a page
    and its history agree. ``actions`` are the resolutions the page offers
    now, in its order; ``retry_unavailable`` says a retry would be offered
    but the campaign's resend admission refuses it. ``refused`` are the
    email's unresolved refused addresses (``email_refusals``).

    The outcome panel (#1563): ``outcome`` (``email_outcome``) and
    ``choices``, its question's answers with why any is unavailable
    (``question_choices``): nothing can be changed on an archived campaign
    (``archived``), or while other campaign work holds it (``held``, the
    export admission refusing, #1331); a
    refused send is named by ``retry_refusal``. ``change`` is the change that
    a failed email tried again now would miss (``overtaken_change``): until it is
    overdue the email can't be (``change_waiting``). ``paused`` says campaign
    email is paused and ``last_attempt_at`` is when the provider was last
    asked to send it (None before any attempt). Raises
    ``OutboxMessage.DoesNotExist`` for an unknown message. The delivery's
    ``shown_state`` is the state it reads as (``STUCK`` for one that nothing
    will send without a person, #3734), and ``wait`` what a still-waiting
    email waits for (``email_wait``). ``cancel_reason`` is why a report email or
    an alert was cancelled (``_cancel_reason``), and ``off_list`` whether an
    invitation that failed is off Sent mail's Needs attention, such as because of
    a newer one (#4456).

    ``actor`` is the admitted Administrator, for whom ``report_waiting``
    (the report sends waiting on this email, #1872) is read; without one it
    is empty. A note recorded with a coverage decision is named by that
    decision (``with_coverage_decisions``).

    Every email Sent mail lists opens here, operational and security
    notices and Ministry leader emails too (#1562). Those belong to no
    campaign. A notice or Ministry leader email (``EVIDENCE_PURPOSES``)
    takes a note, and while it is Not sure it arrived it is settled from
    evidence (#2295, #2300, ``NOTICE_QUESTIONS``); its page never sends it
    again, so no resend admission is read for it. Its answers are admitted,
    as the resolution guard admits them (frozen files 0190 and 0191), while
    the deployment has an active configuration and no restore under review
    (``notice_admitted``). ``notice`` says the email is one, so its panel
    names a notice's own reasons (``notice_held``, ``notice_task_running``)
    and draws no unavailable answer. Every other listed email belongs to a
    campaign (the outbox_routing check), so ``resolvable`` always holds for
    it; were it ever not, nothing would be offered, as on an archived
    campaign.
    """
    from parishkit.stewardship.campaigns.models import Campaign

    from .delivery_resolution_models import DeliveryResolution
    from .models import TaskRun
    from .outbox_models import OutboxEvent

    window = parse_window(parameters, set())[1]
    message = listed_messages().values(*FIELDS, "not_before").get(pk=message_id)
    events, events_following = window.rows(
        OutboxEvent.objects.filter(
            message_id=message_id, version__lte=message["version"]
        )
        .order_by("-version")
        .values("created_at", "version", "state", "action", "attempt", "reason")
    )
    task = (
        TaskRun.objects.filter(root_id=message["task_id"])
        .order_by("-retry_sequence")
        .values("id", "state", "version", "retry_sequence")
        .first()
    )
    resolvable = message["purpose"] in PURPOSES and message["campaign_id"]
    notice = message["purpose"] in EVIDENCE_PURPOSES
    campaign_state, can_resolve, can_retry = "archived", False, False
    paused = stopped = late = overtaken = remade = False
    if notice:
        # No campaign: not archived, and never sent again (can_retry False).
        campaign_state, can_resolve = None, notice_admitted()
    elif resolvable:
        campaign_state, paused = (
            Campaign.objects.filter(pk=message["campaign_id"])
            .values_list("state", "delivery_paused")
            .get()
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT stewardship_export_admitted_v1(%s,true), "
                "stewardship_delivery_retry_admitted_v1(%s), "
                + MESSAGE_STOPPED_SQL.format(message="%s")
                + ", "
                + MESSAGE_LATE_SQL.format(message="%s")
                + ", "
                + MESSAGE_OVERTAKEN_SQL.format(message="%s")
                + ", "
                + MESSAGE_REMADE_SQL.format(message="%s"),
                (message["campaign_id"], *[message_id] * 5),
            )
            can_resolve, can_retry, stopped, late, overtaken, remade = cursor.fetchone()
        # A stopped send's email is not sent again (#531), nor a reminder
        # the Family skips because its invitation came later (#2563) or that
        # a later reminder overtook (#4143), nor an invitation with a newer one
        # (#4454); its page says why.
        can_retry = can_retry and not (stopped or late or overtaken or remade)
    countable = resolvable and coverage_undecided(message)
    actions = offered_actions(
        message["state"],
        task and task["state"],
        campaign_state=campaign_state,
        can_resolve=can_resolve,
        can_retry=can_retry,
        countable=countable,
    )
    # Read only for an email that could be tried again otherwise, and for a report
    # that can be sent again, which the change may then cancel.
    held_back = CHANGE_WAITS_FOR.intersection(actions)
    # Looked at first (#4137): once that change is applied, or overdue, the email is
    # still not for this recipient. So with one that is Not sure it arrived (#4144),
    # whose other answers still settle it: so if this can't be read, the page is
    # shown without a way to send it.
    leaving = bool(SENDING_ACTIONS.intersection(actions)) and (
        _hint(lambda: recipient_leaving(message_id, message["purpose"])) is not False
    )
    change = (
        overtaken_change(message["campaign_id"], actor)
        if not leaving
        and (
            held_back or ("resend" in actions and message["purpose"] == "admin_report")
        )
        else None
    )
    change_holds = bool(held_back) and change is not None and not change.overdue
    if leaving or change_holds:
        refused_now = SENDING_ACTIONS if leaving else CHANGE_WAITS_FOR
        actions = [action for action in actions if action not in refused_now]
    notes, notes_following = window.rows(
        DeliveryResolution.objects.filter(message_id=message_id)
        .order_by("-created_at", "-id")
        .values("id", "created_at", "action", "evidence_note")
    )
    refused = email_refusals(message_id)
    task_state = task and task["state"]
    shown = STUCK if is_stuck(message["state"], task_state) else message["state"]
    retry_unavailable = bool(
        resolvable
        and task
        and task["state"] == "failed"
        and not can_retry
        and message["state"]
        in {"delivery_unknown", "permanent_failure", "pending", "retry_wait"}
    )
    blocked = (
        ("notice_held" if not can_resolve else None)
        if notice
        else "archived"
        if campaign_state == "archived"
        else "held"
        if not can_resolve
        else None
    )
    # The cause is looked up only for a send the admission refused, and
    # only on a page that would otherwise offer it. A stopped send (#531), or
    # a reminder the Family skips (#2563) or that a later one overtook
    # (#4143), is the cause whatever the admission said. The later reminder comes
    # first: Send to the rest, which the stop's words name, leaves the Family out.
    refusal = (
        "recipient_leaving"
        if leaving
        else "change_waiting"
        if change_holds
        else (
            "later_reminder"
            if overtaken
            else "send_stopped"
            if stopped
            else "invitation_after_reminder"
            if late
            else retry_refusal(message, remade=remade)
        )
        if retry_unavailable and blocked is None
        else None
    )
    return dict(
        delivery=message | {"shown_state": shown},
        wait=email_wait(message) if shown in WAITING_STATES else None,
        events=events,
        task=task,
        notes=with_coverage_decisions(message, notes),
        window=window,
        has_next=events_following or notes_following,
        actions=actions,
        retry_unavailable=retry_unavailable,
        refused=refused,
        # The outcome panel (#1563): which one, its answers, whether
        # campaign email is paused (a still-sending email waits for
        # resume) and when the provider was last asked to send it.
        outcome=email_outcome(shown, bool(refused)),
        cancel_reason=_cancel_reason(message),
        choices=question_choices(
            message["state"],
            task_state,
            actions,
            blocked=blocked,
            refusal=refusal,
            countable=countable,
            notice=notice,
        ),
        change=change,
        # A failed invitation can be off Needs attention, because of a newer one
        # (#4456) or once recorded as not sent. One more query, for these alone.
        off_list=message["purpose"] == "initial"
        and message["state"] == "permanent_failure"
        and not needs_attention(listed_messages().filter(pk=message_id)).exists(),
        notice=notice,
        # The report sends waiting on this email (#1872), read for the
        # admitted Administrator; none for any other email, or without one.
        report_waiting=[]
        if actor is None or message["purpose"] != "admin_report"
        else [row for row in report_waiting(actor) if row["message_id"] == message_id],
        paused=paused,
        last_attempt_at=OutboxEvent.objects.filter(
            message_id=message_id, action="submit", version__lte=message["version"]
        )
        .order_by("-version")
        .values_list("created_at", flat=True)
        .first(),
    )


def _cancel_reason(message):
    """Why this report email or alert was cancelled, or None for any other.

    For a report email (#4144) mail dispatch's ``recipient_revoked``, say, or the
    ``schedule_replaced`` or ``schedule_removed`` of a change to the report itself;
    for an alert only ``later_alert`` (#4434), since the page's other reasons speak
    of a report."""
    from .outbox_models import OutboxEvent

    if message["state"] != "cancelled" or message["purpose"] not in (
        "admin_report",
        "operational",
    ):
        return None
    reason = (
        OutboxEvent.objects.filter(message_id=message["id"], action="cancel_unsent")
        .order_by("-version")
        .values_list("reason", flat=True)
        .first()
    )
    alert = message["purpose"] == "operational"
    return None if alert and reason != "later_alert" else reason


def notice_admitted():
    """Whether a notice's or leader email's resolutions are admitted now.

    The resolution guard (frozen files 0190 and 0191, #2295 and #2300)
    admits a notice's or Ministry leader email's answers while the
    deployment has an active configuration and no restore is under review:
    the part of a campaign's export admission that does not name a
    campaign. The page itself is withheld during a restore review, so this
    mostly guards a deployment that is not set up yet.
    """
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration

    return SystemConfiguration.objects.filter(
        active_configuration_id__isnull=False, restore_review_required=False
    ).exists()


def _long_retry():
    """The wait past which a retry is on a limit or throttle backoff, not the usual.

    The ordinary retry schedule (``family_mail_dispatch.retry_delay``) waits
    at most 10 minutes; the recipient-throttle backoff and a Gmail limit
    refusal wait at least 15. Halfway between keeps a few seconds of clock
    difference between the message's ``updated_at`` and ``not_before`` from
    mattering.
    """
    from .family_mail_dispatch import (
        LIMIT_RETRY_SECONDS,
        MAX_ATTEMPTS,
        RECIPIENT_RETRY_SECONDS,
        retry_delay,
    )

    usual = max(retry_delay(attempt) for attempt in range(1, MAX_ATTEMPTS + 1))
    longer = min(*RECIPIENT_RETRY_SECONDS, *LIMIT_RETRY_SECONDS.values())
    return timedelta(seconds=(usual + longer) / 2)


def read_sending_holds(now):
    """Why Family email is waiting to be sent, for Sent mail's note (#382 M3a).

    Returns None when nothing is, else ``halted`` and ``outage`` (a running
    mail sender is halted, or paused after a mail outage, while one of the
    Family emails counted below waits: a sender with nothing to send holds
    nothing), ``outage_until`` (the latest time such a pause names, or None),
    ``daily_limit`` (a running mail
    sender waits for this server's daily limit), ``gmail_until`` (a running
    sender is held at Gmail's limit; the latest time it names, or None when
    none does), ``gmail_held``, and ``throttled`` and ``throttled_due``: how
    many of the current campaign's Family emails, in the current mode, wait
    to retry on a longer backoff, and when the first of them is due (None
    once that time has passed: the mail sender picks the email up at its
    next pass, so a past time would only mislead). A longer backoff is one
    whose latest outcome was a refusal for now (``smtp_transient``) and
    whose wait is longer than the ordinary schedule's (``_long_retry``): the
    receiving side throttling every address (#801), a policy refusing them
    (#3747) or a Gmail limit answering that one message. Nothing stored
    tells these apart, so the note's words hold for each. The web login may
    read every column used here; the refused addresses themselves stay in the
    event's evidence, which it may not.

    The sender states come from the same service status rows, grouped the
    same way, as System health's Mail sender panel, so the two pages agree.
    """
    from django.db.models import Count, Exists, F, Min, OuterRef

    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration

    from .outbox_models import OutboxEvent

    senders = _running_senders(now)
    held = [line for line in senders if line.sender_state == "gmail_held"]
    outage = [line for line in senders if line.sender_state == "outage_paused"]
    halted = any(line.sender_state == "halted" for line in senders)
    # Only the current campaign's emails in the current mode: a Testing
    # rehearsal's or an earlier campaign's waiting emails are not what the
    # Administrator is looking at.
    configuration = SystemConfiguration.objects.only(
        "mode", "current_campaign_id"
    ).first()
    current = messages().none()
    if configuration is not None and configuration.current_campaign_id:
        current = messages().filter(
            campaign_id=configuration.current_campaign_id, mode=configuration.mode
        )
    # An email whose tries ended waits for a person, not for the sender, and an
    # invitation or reminder that the close left unsent waits for nothing (#4426).
    waiting = current.filter(state__in=WAITING_STATES, family_id__isnull=False).filter(
        ~stuck(), ~closed_unsent()
    )
    stopped = bool(halted or outage) and waiting.exists()
    throttled = (
        waiting.filter(
            state="retry_wait", not_before__gt=F("updated_at") + _long_retry()
        )
        .filter(
            Exists(
                OutboxEvent.objects.filter(
                    message_id=OuterRef("pk"),
                    version=OuterRef("version"),
                    reason="smtp_transient",
                )
            )
        )
        .aggregate(count=Count("id"), due=Min("not_before"))
    )
    holds = dict(
        halted=stopped and halted,
        outage=stopped and bool(outage),
        outage_until=max(
            (line.sender_until for line in outage if line.sender_until), default=None
        ),
        daily_limit=any(line.sender_state == "daily_limit" for line in senders),
        gmail_held=bool(held),
        gmail_until=max(
            (line.sender_until for line in held if line.sender_until), default=None
        ),
        throttled=throttled["count"],
        throttled_due=throttled["due"]
        if throttled["due"] and throttled["due"] > now
        else None,
    )
    named = ("halted", "outage", "daily_limit", "gmail_held", "throttled")
    return holds if any(holds[name] for name in named) else None


def read_refusals(parameters):
    """Refused addresses: one page of the unresolved refusals.

    Returns ``values``, ``window``, ``rows``, ``has_next``, ``total`` and
    ``snapshot``, the current ParishSoft snapshot id the Family sort read
    and the page names its Families from (``with_family_names``). Each row
    has the refusal's ``id``, ``created_at``, ``family_duid`` and
    ``address``, and ``message_id``: the email whose delivery recorded it
    (#935), and ``kind``: ``reported_bounce`` for an Administrator's bounce
    report (#806 slice 4), else ``provider``. ``duid`` keeps one Family's
    refusals.
    """
    values, window = parse_window(parameters, {"duid"}, REFUSAL_SORTING)
    query = unresolved_refusals()
    if values.get("duid"):
        query = query.filter(family_duid=family_duid(values["duid"]))
    total = bounded_count(query)
    # One snapshot read names the page's Families and sorts them, so the
    # order and the shown names agree.
    snapshot = current_snapshot()
    if REFUSAL_SORTING.tokens[values["sort"]][0] == "name":
        query = with_name_keys(query, snapshot, duid="family_duid")
    window, rows, has_next = read_window(
        window,
        REFUSAL_SORTING.order(query, values["sort"]).values(
            "id",
            "created_at",
            "family_duid",
            "address",
            "kind",
            message_id=recording_message(),
        ),
        total,
    )
    return dict(
        values=values,
        window=window,
        rows=rows,
        has_next=has_next,
        total=total,
        snapshot=snapshot,
    )


def read_refusal(refusal_id, parameters):
    """One refusal, its resolution if any, and the source version to verify.

    ``can_clear`` says the current campaign's source generation is the one
    its Family credentials were built from, so a verified clearance can be
    recorded now; while it cannot, ``clear_blocked`` names the first reason
    (``CLEAR_BLOCKS``), which the page shows by its unavailable Clear
    (#1331). The server checks again when Clear is sent. ``message_id`` is
    the email whose delivery recorded the refusal (#935). Raises
    ``RecipientRefusal.DoesNotExist`` for an unknown refusal.
    """
    from parishkit.stewardship.source.snapshot_models import SourceCurrent

    from .recipient_models import RecipientRefusal, RecipientRefusalResolution

    filters(parameters, allowed=set())
    refusal = RecipientRefusal.objects.annotate(message_id=recording_message()).get(
        pk=refusal_id
    )
    resolved = RecipientRefusalResolution.objects.filter(refusal_id=refusal_id).first()
    source = SourceCurrent.objects.first()
    # Each condition the clearance needs, read apart so the page can say
    # which one is missing: a current campaign, not archived, no other
    # campaign work holding it, and Family credentials built from the
    # current ParishSoft data.
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT c.id IS NOT NULL, c.state='archived', "
            "c.id IS NOT NULL AND stewardship_export_admitted_v1(c.id,true), "
            "EXISTS(SELECT 1 FROM stewardship_source_current cur "
            "WHERE cur.organization_id=%s AND cur.snapshot_id=k.source_snapshot_id "
            "AND cur.generation=k.source_generation AND NOT k.population_dirty) "
            "FROM stewardship_system_configuration r "
            "LEFT JOIN stewardship_campaign c ON c.id=r.current_campaign_id "
            "LEFT JOIN stewardship_campaign_credentials k ON k.campaign_id=c.id",
            (refusal.organization_id,),
        )
        current, archived, admitted, fresh = cursor.fetchone() or (
            False,
            False,
            False,
            False,
        )
    blocked = clear_blocked(
        current=current, archived=archived, admitted=admitted, fresh=fresh
    )
    return dict(
        refusal=refusal,
        message_id=refusal.message_id,
        resolved=resolved,
        source=source,
        can_clear=blocked is None,
        clear_blocked=blocked,
        command_id=uuid4(),
    )


# Why a refused address cannot be cleared now (read_refusal), in the order
# the page names them: the first that applies. "busy" covers every refusal
# of the campaign's export admission (stewardship_export_admitted_v1):
# usually campaign work under way, but also no active configuration, no
# credentials row or a held go-live gate, so the page words it as the
# campaign not accepting changes rather than naming one cause.
CLEAR_BLOCKS = ("no_campaign", "archived", "busy", "stale")


def clear_blocked(*, current, archived, admitted, fresh):
    """The first ``CLEAR_BLOCKS`` reason a clearance is refused now, or None."""
    for reason, holds in zip(
        CLEAR_BLOCKS, (not current, archived, not admitted, not fresh), strict=True
    ):
        if holds:
            return reason
    return None
