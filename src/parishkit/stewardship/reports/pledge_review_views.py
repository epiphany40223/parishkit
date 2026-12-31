"""Pledges: the financial stream's review worklist and report (#1686).

One row per Family's current pledge answer (the rows of Financial
stewardship detail with no filter), drawn by the shared review worklist
(``web/review_worklist``) with Stage first in its always-open filters (To
review by default), then a Family search. Each row offers Accept, Edit (the
annual pledge, frequency and share methods, #2177), Ignore, Back to review
and Entered by hand as
its stage allows (``pipeline``'s role table), one row or in bulk, recorded
by ``pledge_review.PledgeDecisions``. Stage To enter by hand is the
"Pledges" list Staff type into ParishSoft from: the shared export
buttons below the table download the applied Stage and search as CSV, XLSX
or PDF (review pipeline spec, "Manual handling reports").

The pledges come from the Financial stewardship selection
(``financial.select_financial``, read whole, without the ParishSoft
comparison money, with each Family's own answer put back in place of the
values in force, ``financial.family_answers``) and the stages from
``pledge_review.read_items``, in the same guarded read; filtering, sorting
and paging happen in memory, as the other worklists' do. The view and each
download are audited as a count only; a Ministry leader never reaches either
(``Capability.FINANCIAL_DETAIL``).

While the site is in Testing mode, the page lists the current rehearsal's
pledges (the answers that count now, #3151), each To review, read-only under
the shared Testing answers notice, and the download is refused.
"""

import io
import logging
from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, connection, transaction
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_http_methods, require_POST

from parishkit.stewardship.accounts.actor_names import (
    actor_html,
    actor_names,
    actor_of,
    actor_text,
)
from parishkit.stewardship.accounts.authentication import denial, runtime
from parishkit.stewardship.accounts.policy import Capability, allows
from parishkit.stewardship.accounts.role_refusal import require
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import (
    authenticated_admin,
    automatic_read,
    database_now,
)
from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.read_guards import ReadUnavailable
from parishkit.stewardship.observability import Event, debug_swallowed, emit_failure
from parishkit.stewardship.pipeline import TERMS, Stage, Stream
from parishkit.stewardship.responses.financial import FREQUENCIES
from parishkit.stewardship.schema_primitives import timezone_names
from parishkit.stewardship.source.source_status import (
    NAME_NOT_RECORDED,
    family_status,
    source_status_label,
)
from parishkit.stewardship.storage import StorageInvariantError
from parishkit.stewardship.web import dates, drawn_answers, pdf_deadline, review_live
from parishkit.stewardship.web.content import bounded_text
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    filters,
    validation_response,
)
from parishkit.stewardship.web.exports import (
    DEFAULT_EXPORT_FORMAT,
    csv_cell,
    csv_writer,
    download_headers,
    page_download,
)
from parishkit.stewardship.web.refusals import Refusal, only_reads, with_status_code
from parishkit.stewardship.web.responses import campaign_response
from parishkit.stewardship.web.review_worklist import (
    AMOUNT_CHANGED,
    DECISION_FIELDS,
    LATE,
    NOT_SEEN,
    Column,
    build,
    page_address,
    read_decision,
    record,
    with_family,
)
from parishkit.stewardship.web.tables import (
    Sorting,
    fold,
    name_order,
    paginate,
    table_parameters,
)

from . import testing_files
from .export_services import admit_campaign
from .export_views import SAFE_FAILURES
from .file_commitment import commitment_period, period_details, with_period
from .file_filters import filter_line
from .financial import (
    CANNOT_GIVE,
    FREQUENCY_LABELS,
    UNAVAILABLE_SHARE,
    FinancialQuery,
    each_payment,
    family_answers,
    frequency_words,
    in_offered_order,
    name_families,
    select_financial,
    shape_result,
    share_cell,
    share_text,
    share_wording,
)
from .information_rendering import plain
from .late_answers import mark_late
from .money import MoneyAmount
from .pledge_refresh import display, pledge_check_states
from .pledge_review import (
    WITHHELD,
    EditRefusal,
    PledgeDecisions,
    changed_after_mark,
    changed_since_confirmed,
    confirmed_pledges,
    holds_mark,
    in_force_shares,
    placement,
    read_items,
    reader_roles,
    share_options,
    version_of,
)
from .read_admission import admit_report_read
from .refused_refresh import refused_refresh_context
from .response_dashboard import counted_now

FORMATS = {
    "csv": "text/csv",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
}
# The Stage filter's choices, To review first and the default (review
# pipeline spec, "Review worklist"). The refresh places Conflict (#1747),
# Entered incorrectly and Confirmed, and sets the Not seen in ParishSoft
# flag, a choice of its own after the stages while some pledge has it
# (#1704). So is a Confirmed pledge whose amount changed since (#4459), which
# is read with the page.
STAGES = (
    Stage.TO_REVIEW,
    Stage.CONFLICT,
    Stage.TO_ENTER_BY_HAND,
    Stage.ENTERED_BY_HAND,
    Stage.ENTERED_INCORRECTLY,
    Stage.CONFIRMED,
    Stage.IGNORED,
)
EVERY = "all"
STAGE_VALUES = frozenset(
    {*(stage.value for stage in STAGES), NOT_SEEN, AMOUNT_CHANGED, EVERY}
)
DEFAULT_STAGE = Stage.TO_REVIEW.value
PREFIX = "pledges"
# The worklist's identity columns, in the shared order (UX conventions,
# "Table column order"): the Family's name, then its DUID. The worklist adds
# Family's answer, Reviewer's value, Stage, Submitted, Last decision and
# Actions.
COLUMNS = (
    Column(
        "family",
        "Family",
        sort="family",
        detail="family_duid",
        detail_heading="Family DUID",
        detail_sort="duid",
    ),
)
# The files' columns: the page's, without Actions, its combined cells split
# into their parts (UX conventions, "Downloaded files"), and the pledge to
# enter (the reviewer's value, else the Family's) spelled out.
HEADINGS = (
    "Family",
    # Blank while the Family is in the campaign; otherwise #1216's
    # phrase, the Family cell's badge, right after the name it describes
    # (UX conventions, "Members and Families no longer in ParishSoft").
    "ParishSoft status",
    "Family DUID",
    "Annual pledge",
    "Frequency",
    "Share methods",
    "Reviewer's annual pledge",
    "Reviewer's frequency",
    # Blank unless the Edit changed the Family's share methods (#2177).
    "Reviewer's share methods",
    "Annual pledge to enter",
    "Frequency to enter",
    "Share methods to enter",
    # ParishSoft's upcoming-year amount the latest refresh check found
    # (#1704), or the one it holds now where that changed after the pledge
    # was Confirmed (#4459); blank before any check.
    "ParishSoft annual pledge",
    "Stage",
    "Decision",
    "Entered by",
    "Entered at",
    "Submitted",
    "Last decision",
    "Last decision at",
    "Note",
)
# The PDF's card for one pledge (``pdf_design.CardLayout``, #4042): what Staff
# type into ParishSoft comes first and together, the Family and its DUID being
# the card's title; then the Family's own answer, the reviewer's and the
# history. Twenty-one columns can't keep an amount whole in a table.
PDF_LINES = (
    ("Annual pledge to enter", "Frequency to enter"),
    ("Share methods to enter", "ParishSoft annual pledge"),
    ("Annual pledge", "Frequency"),
    ("Share methods", "Submitted"),
    ("Reviewer's annual pledge", "Reviewer's frequency"),
    ("Reviewer's share methods",),
    ("Decision", "Last decision", "Last decision at", "Note"),
    ("Entered by", "Entered at"),
    ("ParishSoft status",),
)
# The heading above the Family's answer on every card, so that its amount is
# never read as the one to enter.
PDF_ANSWER = "The Family's answer and its review"
PRIVACY = "Sensitive parish report. Share only with authorized recipients."
FORMER = "Former portal user"
# The stages at which a file names the pledge to enter: accepted, and
# not yet or already entered (or confirmed by a refresh, #1704). At the
# others nothing is to be entered.
ENTERING = frozenset(
    {
        Stage.TO_ENTER_BY_HAND.value,
        Stage.ENTERED_BY_HAND.value,
        Stage.ENTERED_INCORRECTLY.value,
        Stage.CONFIRMED.value,
    }
)
# The stages before a pledge's mark, where ParishSoft already holding the
# amount leaves it (strict phase order, #1890).
BEFORE_STEP = frozenset({Stage.TO_REVIEW, Stage.TO_ENTER_BY_HAND})
NO_FREQUENCY = "No frequency"
CHANGED = "The Family changed its pledge after the last decision."
# The same once it had been marked Entered (``changed_after_mark``, #4358). An
# undone mark may have been a mistake, so it says "if".
CHANGED_ENTERED = (
    "The Family changed its pledge after it was marked Entered. If the old pledge "
    "is in ParishSoft, correct that one; don't add a second."
)
# A To review or To enter by hand pledge ParishSoft already holds (refresh
# rule 1, strict phase order, #1890): it keeps its stage, saying so. Until
# #1890 such a To review pledge was Confirmed with no reviewer ("Already in
# ParishSoft."); its stage is derived, so it now reads as this too. Only the
# amount is compared (``pledge_refresh``), so the words claim no more than
# that and ``held_words`` adds the frequency to check (#4030). Share methods
# are not named: ParishSoft does not hold them (review pipeline spec,
# "Baseline stage").
HELD = "ParishSoft already holds this amount."
# An Ignored pledge's own ``NOW_MATCHES``, for the same reason (#4030).
IGNORED_HELD = "ParishSoft now holds the Family's amount."
# ParishSoft's amount where nothing counts, instead of $0.00 (#4459): a pledge
# typed on another fund or with another year's dates is there all the same, and
# whoever reads "$0.00" may type a second one.
NONE_COUNTED = "Nothing on the campaign's funds and dates"
# ``HELD`` where nothing counts and there is none to enter (such as a Family that
# cannot contribute), so the words do not claim ParishSoft holds something.
NOTHING = "Nothing to enter: ParishSoft has nothing on the campaign's funds and dates."
# A Confirmed pledge whose amount in ParishSoft is another one now (#4459). The
# office may have changed it on purpose, so it is said, never flagged.
SINCE = (
    "The amount in ParishSoft changed after this was Confirmed. If nobody meant to "
    "change it, correct it there."
)
EDIT_REFUSED = "Correct the value, then save it again."


def _text(value):
    """Case-insensitive text sort key; a missing value sorts as empty."""
    return (value or "").casefold()


# Rows equal in the chosen column keep the default order (UX conventions,
# "Default row order", #2124): the Family's name, its DUID, then the
# response's own id (a pledge names no Member).
SORTING = Sorting.by_column(
    {
        "family": lambda row: fold(row["family_name"]) or None,
        "duid": lambda row: row["family_duid"],
        "submitted": lambda row: row["submitted_at"],
    },
    default="family",
    descending_first={"submitted"},
    then=lambda row: name_order(row["family_name"], row["family_duid"], str(row["id"])),
)


def _principal(request, store, *, read_only=False):
    """Admin and Staff only; a Ministry leader never sees pledges."""
    # A review region's check (#2174) never extends the sign-in.
    principal = authenticated_admin(
        request,
        store=store,
        activity=not read_only
        and not automatic_read(request)
        and not review_live.checking(request),
        read_only=read_only,
    )
    return require(principal, Capability.FINANCIAL_DETAIL)


def _changed_since_confirmed(campaign, items):
    """``changed_since_confirmed``, or nothing when ParishSoft's amounts can't be read.

    It is information beside a finished row, so a read that the database refuses is
    logged and doesn't keep whoever reviews from the list. One that is too slow
    does: the page's own time limit ends its whole transaction. Finish the campaign
    says Could not check. Without a Confirmed pledge not even a savepoint is made.
    """
    if not confirmed_pledges(items):
        return {}
    try:
        with transaction.atomic():
            return changed_since_confirmed(campaign, items)
    except DatabaseError as error:
        emit_failure(
            error,
            event=Event.REPORT_SHAPING_FAILED,
            level=logging.WARNING,
            shaping="pledges_now",
            name_class=True,
        )
        return {}


def pledge_rows(campaign_id, principal, search="", *, scope=None, amounts=True):
    """Every Family's current pledge with its item, stage and last decision.

    The Financial stewardship selection (no filter but ``search``, which
    matches the Family name or DUID as that report's does) names, words and
    types each pledge; ``read_items`` gives its stage. Two reads for the
    whole campaign, plus one for the deciding users' emails, two for the
    decided pledges' check runs (Not seen, #1704), one or two for the decided
    pledges' earlier marks (``changed_after_mark``) and a few for the Confirmed
    ones' amounts in ParishSoft now. Returns the rows, each
    carrying ``item`` (with its latest counting check, #1747), ``check``
    (a decided pledge's check run, or None), ``placement``,
    ``not_seen`` and ``amount_now`` (``changed_since_confirmed``'s, or None),
    and the selection's metadata. Each row also carries what
    an Edit's share methods are worded and offered from (#2177): the
    Family's own share methods as stored (``family_shares``), the
    campaign's current wording (``wording``) and its offered methods
    (``options``). ``scope`` is the answers read: live ones when None, or a
    Testing rehearsal's (#3151). Without ``amounts`` the Confirmed ones' amounts
    now aren't read, for a page that shows none (Limitations).
    """
    # Every pledge, whatever its Family's status today (historical, #2324):
    # Pledges is a worklist, not a population report.
    query = FinancialQuery(scope="historical", search=search)
    result = select_financial(campaign_id, query, None, scope=scope)
    if result is None:
        raise ReadUnavailable("Pledges are unavailable.")
    if result.get("disabled"):
        raise PermissionError("Financial stewardship is not enabled for this campaign.")
    if result.get("unavailable"):
        raise ReadUnavailable("Pledges are unavailable.")
    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=campaign_id
    )
    system = SystemConfiguration.objects.select_related(
        "active_configuration__parish"
    ).get()
    configuration = campaign.active_configuration.values
    parish_name = system.active_configuration.parish.name
    # The Family's own answer, where the selection has the values in force
    # (#2196): this page shows it beside the Reviewer's value.
    family_answers(result)
    # The Family's share methods as stored, before shaping words them.
    stored = {row["id"]: dict(row["shares"]) for row in result["rows"]}
    result = shape_result(
        result,
        campaign_id=campaign_id,
        parish_name=parish_name,
        configuration=configuration,
    )
    wording = share_wording(
        configuration, campaign_id=campaign_id, parish_name=parish_name
    )
    options = share_options(configuration, campaign_id)
    name_families(result)
    items = read_items(campaign_id, scope=scope)
    checks = pledge_check_states(items.values())
    entered_before = changed_after_mark(items.values())
    names = actor_names(item.review.actor_id for item in items.values() if item.review)
    rows = []
    for row in result["rows"]:
        item = items.get(UUID(row["id"]))
        if item is None:
            # The Family answered again between the two reads; the next view
            # shows its new answer.
            continue
        review = item.review
        row["item"] = item
        row["family_shares"] = stored[row["id"]]
        row["wording"] = wording
        row["options"] = options
        row["check"] = checks.get(item.submission_id)
        row["changed_entered"] = item.submission_id in entered_before
        row["placement"] = placement(item)
        row["stage"] = row["placement"].stage.value
        # The Not seen in ParishSoft flag, on Entered by hand only (#1704).
        row["not_seen"] = bool(
            row["check"]
            and row["check"].not_seen(row["placement"].stage is Stage.ENTERED_BY_HAND)
        )
        row["decided_by"] = actor_of(names, review.actor_id, FORMER) if review else ""
        row["decided_at"] = review.created_at if review else None
        row["note"] = review.note if review else ""
        rows.append(row)
    compared = [row["item"] for row in rows] if amounts else []
    changed = _changed_since_confirmed(campaign, compared)
    for row in rows:
        row["amount_now"] = changed.get(row["item"].submission_id)
    if allows(principal, Capability.CAMPAIGN_REPORT):
        # Each Family name opens its Timeline (#1570): the item already
        # holds the Family's campaign record id.
        for row in rows:
            row["family_id"] = row["item"].family_id
    return rows, result["metadata"]


def frequency_label(frequency):
    """A stored frequency's word ("" or None is No frequency)."""
    return FREQUENCY_LABELS[frequency or "none"]


def answer_parts(row):
    """The Family's answer as (annual pledge, frequency, share methods) text."""
    if row["cannot_give"]:
        return CANNOT_GIVE, "", ""
    shares = share_text(row["shares"])
    return row["annual"].display, frequency_label(row["frequency"]), shares


def worded_shares(row, shares):
    """``shares`` (option id to its text) worded as the Family's are (#2177).

    In the campaign's configured order, each by its current wording; a
    method the campaign no longer offers keeps the wording the Family's
    own answer has for it, else reads as an unavailable method.
    """
    seen = {share["id"]: share for share in row["shares"]}
    worded = []
    for key, text in in_offered_order(shares, row["wording"]):
        if key in row["wording"]:
            label, short = row["wording"][key]
        elif key in seen:
            label, short = seen[key]["label"], seen[key]["short"]
        else:
            label = short = UNAVAILABLE_SHARE
        worded.append({"id": key, "label": label, "short": short, "text": text})
    return worded


def reviewed_shares(row):
    """An Edit's share methods in force, worded, or None without any (#2177).

    None while no Edit is in force, and for an Edit that left the Family's
    own share methods (no ``reviewed_shares``, which an edited zero pledge
    never has).
    """
    review = row["item"].review
    if not reviewed_parts(row)[0] or review.reviewed_shares is None:
        return None
    return worded_shares(row, review.reviewed_shares)


def reviewed_amount(row):
    """The reviewer's annual pledge as a ``MoneyAmount``, or None without an Edit.

    An Edit counts only while it is in force: a pledge the Family changed
    since is To review again, with its own answer alone.
    """
    item = row["item"]
    review = item.review
    if not (item.in_force and review and review.decision == "accepted_edited"):
        return None
    return MoneyAmount(int(review.reviewed_annual_pledge * 100))


def reviewed_parts(row):
    """The reviewer's annual pledge and frequency, or blanks without an Edit."""
    amount = reviewed_amount(row)
    if amount is None:
        return "", ""
    return amount.display, frequency_label(row["item"].review.reviewed_frequency)


def reviewed_payment(row):
    """Each payment of an Edit in force ("$100.00"), or "" where none is said.

    Computed as the Family's own is (``financial.each_payment``), so the
    Family hub can word the reviewer's frequency as it words the Family's
    (#2064).
    """
    amount = reviewed_amount(row)
    if amount is None:
        return ""
    return each_payment(amount, row["item"].review.reviewed_frequency)


def amount_to_enter(row):
    """The annual pledge to type into ParishSoft, as a ``MoneyAmount``.

    The reviewer's, else the Family's; $0.00 for a Family that cannot give.
    """
    reviewed = reviewed_amount(row)
    if reviewed is not None:
        return reviewed
    return MoneyAmount(0) if row["cannot_give"] else row["annual"]


def to_enter(row):
    """The pledge to type into ParishSoft: the reviewer's value, else the Family's.

    (annual pledge, frequency, share methods) text. The share methods are an
    Edit's when it changed them, none for an edited zero pledge (the
    Family form clears them), else the Family's own (#2177).
    """
    amount = amount_to_enter(row).display
    _answer, frequency, shares = answer_parts(row)
    if reviewed_amount(row) is not None:
        edited = reviewed_shares(row)
        if edited is not None:
            shares = share_text(edited)
        elif row["item"].review.reviewed_annual_pledge == 0:
            shares = ""
        return amount, reviewed_parts(row)[1], shares
    if row["cannot_give"]:
        return amount, NO_FREQUENCY, ""
    return amount, frequency, shares


def pledge_terms(amount, frequency):
    """A pledge as the list words it: "$1,200.00 a year, Monthly ($100.00 each)".

    The amount is the whole year's, which beside "Monthly" alone read as each
    month's while it was typed into ParishSoft (#4460). Each payment is on a
    line of its own, so the column stays as narrow as it was. A pledge with
    no frequency is a zero one, and says nothing of a year. The files keep
    the two apart under their own headings (``reviewed_parts``).
    """
    label = frequency_label(frequency)
    if frequency not in FREQUENCIES:
        return f"{amount.display}, {label}"
    yearly = f"{amount.display} a year"
    payment = each_payment(amount, frequency)
    if not payment:
        return f"{yearly}, {label}"
    return format_html(
        '{}, <br><span class="nowrap">{}</span>',
        yearly,
        frequency_words(label, payment),
    )


def family_answer(row):
    """The Family's answer cell: its pledge and frequency, then its share methods.

    The share methods are named by their short labels (#2198); the files
    word them in full (``answer_parts``).
    """
    if row["cannot_give"]:
        return CANNOT_GIVE
    first = pledge_terms(row["annual"], row["frequency"])
    if not row["shares"]:
        return first
    return format_html(
        '{}<br><span class="help">{}</span>', first, share_cell(row["shares"])
    )


def reviewer_value(row):
    """The Reviewer's value cell: an Edit's pledge and frequency, else blank.

    Under them, as the Family's answer cell has its own, the Edit's share
    methods when it changed them (#2177), by their short labels (#2198).
    """
    amount = reviewed_amount(row)
    if amount is None:
        return ""
    first = pledge_terms(amount, row["item"].review.reviewed_frequency)
    edited = reviewed_shares(row)
    if edited is None:
        return first
    return format_html('{}<br><span class="help">{}</span>', first, share_cell(edited))


def edit_choices(row):
    """The editor's share-method checkboxes, ticked as the value in force (#2177).

    Every method the campaign offers now, in its order, by its full label
    with whether it takes details; then each method in force that it no
    longer offers (``retired``), ticked, which may be unticked but never
    chosen again. The value in force is an Edit's share methods, else the
    Family's own (``in_force_shares``).
    """
    kept = in_force_shares(row["item"], row["family_shares"])
    choices = [
        {
            "id": option.id,
            "label": row["wording"].get(option.id, (option.label,))[0],
            "free_text": option.free_text,
            "checked": option.id in kept,
            "text": kept.get(option.id, ""),
            "retired": False,
        }
        for option in row["options"]
    ]
    offered = {option.id for option in row["options"]}
    retired = {key: text for key, text in kept.items() if key not in offered}
    choices.extend(
        {
            "id": share["id"],
            "label": share["label"],
            "free_text": False,
            "checked": True,
            "text": share["text"],
            "retired": True,
        }
        for share in worded_shares(row, retired)
    )
    return choices


def mark(row):
    """Who marked the pledge entered by hand and when, or (None, None).

    A marked pledge a refresh Confirmed or found Entered incorrectly keeps
    its mark (#1704).
    """
    item = row["item"]
    if not holds_mark(item):
        return None, None
    return row["decided_by"], item.review.created_at


def gone(row):
    """Whether ParishSoft no longer has the row's Family (#4429).

    Such a Family gets no new check (``pledge_checks``), so its last one says
    nothing about the record that was kept. A Family that is there always has a
    name, if only ``NAME_NOT_RECORDED``.
    """
    return row["family_name"] is None


def found_amount(row):
    """ParishSoft's upcoming-year amount the latest counting check found, or None.

    The amount there now, once a Confirmed pledge's has changed (#4459).
    """
    if gone(row):
        return None
    now = row.get("amount_now")
    return row["item"].observed if now is None else now


def parishsoft_amount(row):
    """``found_amount`` as text, ``NONE_COUNTED`` for zero, or ""."""
    observed = found_amount(row)
    if observed is None:
        return ""
    return display(observed) if observed else NONE_COUNTED


def amount_cells(row):
    """The four amount columns' values: ``MoneyAmount``, words, or None.

    In ``HEADINGS``' order: Annual pledge, Reviewer's annual pledge, Annual
    pledge to enter and ParishSoft annual pledge. None is an amount there
    isn't (no Edit, nothing to enter, no check yet or a Family that is
    ``gone``): a blank cell, never a zero. A Family that cannot contribute
    gave no amount, and the file says so in no other column, so its first
    cell keeps those words; ParishSoft's says ``NONE_COUNTED`` for zero.
    """
    observed = found_amount(row)
    held = MoneyAmount(int(observed * 100)) if observed else NONE_COUNTED
    return (
        CANNOT_GIVE if row["cannot_give"] else row["annual"],
        reviewed_amount(row),
        amount_to_enter(row) if row["stage"] in ENTERING else None,
        None if observed is None else held,
    )


def stage_text(row):
    """The row's stage as a file words it, with the Not seen flag."""
    label = row["placement"].stage.label
    return f"{label}, {TERMS[NOT_SEEN]}" if row.get("not_seen") else label


def since_words(row):
    """``SINCE`` for a Confirmed pledge whose amount in ParishSoft changed, or ""."""
    return "" if row.get("amount_now") is None else SINCE


def changed_words(row):
    """``CHANGED`` for a pledge whose last decision a new answer broke, or "": under
    the Stage on the page, in the Stage cell of a file (#4322).

    ``CHANGED_ENTERED`` where an earlier amount may be in ParishSoft, which whoever
    types the new one must read too, so it stays after the Accept (#4358).
    """
    if row.get("changed_entered"):
        return CHANGED_ENTERED
    return CHANGED if row["item"].review and not row["item"].in_force else ""


def stage_words(row):
    """What a file says after a pledge's stage: ``since_words``, ``changed_words``,
    then that it is Late (#4329), which the page's chip says beside the Submitted
    time."""
    late = f"{LATE}." if row.get("late") else ""
    return " ".join(filter(None, (since_words(row), changed_words(row), late)))


def iso_time(moment):
    """A file's machine-readable time: ISO 8601 to the second, with offset."""
    return moment.isoformat(timespec="seconds")


def export_rows(rows, zone, *, time_text=iso_time):
    """The list's cells in ``HEADINGS``' order, times placed in ``zone``.

    ``time_text`` words a time: ISO 8601 for the CSV, the parish's compact
    date format for the PDF; money is then its text, with its cents. None (the
    XLSX) keeps times and amounts as values, which ``xlsx_cell`` writes as
    date and number cells, and a missing one as None, a truly empty cell.
    """
    blank = None if time_text is None else ""

    def instant(value):
        """One time in the display zone, or blank."""
        if not value:
            return blank
        local = value.astimezone(zone)
        return local if time_text is None else time_text(local)

    def money(value):
        """One amount cell (``amount_cells``), or blank."""
        if value is None:
            return blank
        return value if time_text is None else plain(value)

    lines = []
    for row in rows:
        amount, reviewed, entering, held = map(money, amount_cells(row))
        _amount, frequency, shares = answer_parts(row)
        decision = row["placement"].decision
        entered_by, entered_at = mark(row)
        in_force = row["item"].in_force
        lines.append(
            (
                row["family_name"] or "",
                source_status_label(
                    family_status(row["family_name"], active=row["active"] is not False)
                ),
                str(row["family_duid"]),
                amount,
                frequency,
                shares,
                reviewed,
                reviewed_parts(row)[1],
                share_text(reviewed_shares(row) or ()),
                entering,
                *(to_enter(row)[1:] if row["stage"] in ENTERING else ("", "")),
                held,
                ". ".join(filter(None, (stage_text(row), stage_words(row)))),
                decision.label if decision else "",
                actor_text(entered_by),
                instant(entered_at),
                instant(row["submitted_at"]),
                actor_text(row["decided_by"]) if in_force else "",
                instant(row["decided_at"] if in_force else None),
                row["note"] if in_force else "",
            )
        )
    return lines


def pledges_csv(rows, zone, *, testing=False):
    """One CSV with the page's columns."""
    buffer = io.BytesIO()
    with csv_writer(buffer) as writer:
        testing_files.open_csv(writer, testing)
        writer.writerow(HEADINGS)
        writer.writerows(
            [csv_cell(value) for value in row] for row in export_rows(rows, zone)
        )
    return buffer.getvalue()


def pledges_xlsx(
    rows, zone, *, parish, campaign, as_of, filters="", testing=False, period=""
):
    """A workbook of the list, then its "Report information" sheet.

    Its amounts are number cells and its times date cells (#4067), whose
    time zone a cell can't hold, so the second sheet states it, with what the
    PDF's page frame says, the ``filters`` in words and the
    ``commitment_period`` among it.
    """
    # Imported here, like the other export writers, to keep web startup light.
    from .xlsx_design import table_workbook

    return table_workbook(
        HEADINGS,
        export_rows(rows, zone, time_text=None),
        sheet_title="Pledges",
        freeze_first_column=True,
        information=(
            ("Report", "Pledges"),
            ("Parish", parish),
            ("Campaign", campaign),
            *period_details(period),
            ("Downloaded at", as_of.astimezone(zone)),
            ("Display time zone", zone.key),
            *((("Filters", filters),) if filters else ()),
            ("Pledges in this file", f"{len(rows):,}"),
            ("Privacy", PRIVACY),
            *testing_files.details(testing),
        ),
        created=as_of,
    )


def card_cells(rows, lines):
    """The PDF cards' cells: ``export_rows``' ``lines`` of ``rows``, worded for a
    card where the CSV and XLSX differ (#4042).

    A pledge with nothing to enter says so, and why, where the amount to enter
    stands: a card leaves a blank field out, so the Family's own amount would
    come first and could be typed in its place. And the page's words about an
    amount ParishSoft already holds (``found_words``) follow that amount.
    The Stage is the card's chip, which has no room for ``stage_words``:
    ``changed_words`` stand at Decision (#4322), and Late at Submitted, which a
    card has as text (#4329).
    """
    amount = HEADINGS.index("Annual pledge to enter")
    held = HEADINGS.index("ParishSoft annual pledge")
    stage_at, decision = HEADINGS.index("Stage"), HEADINGS.index("Decision")
    submitted = HEADINGS.index("Submitted")
    cells = []
    for row, line in zip(rows, lines, strict=True):
        line = list(line)
        if row["stage"] not in ENTERING:
            stage = row["placement"].stage
            none = "None" if stage is Stage.IGNORED else "None yet"
            line[amount] = f"{none}: {stage.label}"
        if words := found_words(row):
            # ``NOTHING`` says what the cell does, so it takes its place.
            alone = not line[held] or words == NOTHING
            line[held] = words if alone else f"{line[held]}. {words}"
        line[stage_at] = stage_text(row)
        if row.get("late"):
            line[submitted] = f"{line[submitted]}. {LATE}."
        if words := changed_words(row):
            line[decision] = f"{line[decision]}. {words}" if line[decision] else words
        cells.append(line)
    return cells


def pledges_pdf(
    rows, zone, *, parish, campaign, as_of, filters="", testing=False, period=""
):
    """The list as one record card for each pledge (``pdf_design``).

    A card holds ``HEADINGS`` over ``export_rows``, the CSV's and XLSX's
    columns and values (#966), but the times read in the
    parish's compact date format, which the caller lends (``dates.using``),
    and a few cells are worded for a card (``card_cells``). Every page
    says the ``filters`` in words and the ``commitment_period`` under its
    title.
    """
    from .pdf_design import (
        CardLayout,
        PdfFrame,
        escape_note,
        row_records,
        write_records,
    )

    count = len(rows)
    lines = card_cells(
        rows,
        export_rows(
            rows,
            zone,
            time_text=lambda moment: dates.display_text(moment, compact=True),
        ),
    )
    frame = PdfFrame(
        title="Pledges",
        eyebrow=f"{parish} · {campaign}",
        stamp=f"Downloaded {dates.display_text(as_of.astimezone(zone))} ({zone.key})",
        details=(
            with_period(
                f"{count:,} {'pledge' if count == 1 else 'pledges'}"
                f" in this file. {filters}".rstrip(),
                period,
            ),
            *escape_note((parish, campaign, filters), *lines),
        ),
        notice=PRIVACY,
        note=testing_files.note(testing),
    )
    layout = CardLayout(
        title="Family",
        tag="Stage",
        lines=PDF_LINES,
        below=("Annual pledge", PDF_ANSWER),
    )
    output = io.BytesIO()
    write_records(
        output,
        frame,
        lambda: row_records(HEADINGS, lines, layout),
        requested_at=as_of,
    )
    return output.getvalue()


def export_file_name(fmt, now, *, testing=False):
    """The download's file name, stamped with the UTC instant ``now``."""
    return testing_files.download_name(
        "stewardship-pledges", now.strftime("%Y%m%d-%H%M%SZ"), fmt, testing
    )


def export_body(campaign_id, rows, fmt, zone, *, filters="", testing=False):
    """The shown rows as the chosen file's bytes, times in ``zone``.

    The XLSX and the PDF name the parish and campaign and state the ``filters``
    in words and the download time, the PDF in the parish's date format, lent
    explicitly. ``testing`` says the rows are a Testing rehearsal's, which the file
    then says (``testing_files``). Every format says which pledges are Late, from
    one read (``mark_late``).
    """
    mark_late(campaign_id, rows)
    if fmt == "csv":
        return pledges_csv(rows, zone, testing=testing)
    parish = (
        SystemConfiguration.objects.select_related("active_configuration__parish")
        .get()
        .active_configuration.parish
    )
    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=campaign_id
    )
    details = {
        "parish": parish.name,
        "campaign": campaign.active_configuration.name,
        "as_of": dates.download_instant(database_now()),
        "filters": filters,
        "testing": testing,
        "period": commitment_period(
            campaign.active_configuration.values, parish.date_format
        ),
    }
    if fmt == "xlsx":
        return pledges_xlsx(rows, zone, **details)
    with dates.using(parish.date_format):
        return pledges_pdf(rows, zone, **details)


def _error(*, status):
    """No private values, and a way back to the list."""
    debug_swallowed("report request refused")
    response = HttpResponse(
        render_to_string("stewardship/pledges-error.html", {"status": status}),
        status=status,
        headers={"Cache-Control": "no-store"},
    )
    response.stewardship_safe_error = True
    if status == 503:
        response["Retry-After"] = "5"
    # The refusal log's codes for this page of its own (#1403).
    return with_status_code(response)


def _edit_refusal(error):
    """The page's answer to an Edit value it cannot take, shown at its field.

    Its static reason, shown in place at the editor's field and logged by
    the shared refusal hook with the field's name only.
    """
    fields = [FieldError(ErrorCode.INVALID, name) for name in error.fields]
    return validation_response(fields, refusal=Refusal(error.message, EDIT_REFUSED))


def _audit(
    action, principal, campaign_id, outcome, count=0, *, automatic=False, **extra
):
    """Retain access evidence as a count only.

    ``automatic`` marks a review region's check that brought changed rows in
    (#2174), as a report's automatic view is marked (#1620). ``extra`` is a
    Testing file's ``report_mode`` (``testing_files.audit_mode``).
    """
    context = {"outcome": outcome, "count": count} | extra
    if automatic:
        context["automatic"] = True
    with transaction.atomic():
        system = SystemConfiguration.objects.select_related(
            "active_configuration__parish"
        ).get()
        record_action(
            action,
            actor_kind=ActorKind.PORTAL_USER,
            actor_id=principal.identity,
            subject_id=campaign_id,
            parish_id=system.active_configuration.parish.pk,
            campaign_id=campaign_id,
            context=context,
        )


def export_choice(fmt, zone_name):
    """The download's format and display zone, as ``{"format", "zone"}``.

    UTC or one supported timezone name, and one of ``FORMATS``; anything
    else is a ``ValueError`` (a 400).
    """
    if fmt not in FORMATS or (zone_name != "UTC" and zone_name not in timezone_names()):
        raise ValueError("Invalid pledge export choice.")
    return {"format": fmt, "zone": ZoneInfo(zone_name)}


@dataclass(frozen=True, repr=False)
class PledgeQuery:
    """Pledges' filters: the Stage and the Family name or DUID search.

    The page (``_choices``) and the review wizard (``review_streams``)
    parse them here, so both refuse the same values. The search names a
    Family, so it travels only in POST bodies, never an address.
    """

    stage: str = DEFAULT_STAGE
    search: str = ""

    @classmethod
    def of(cls, stage=DEFAULT_STAGE, search=""):
        """A checked query: a known Stage, a bounded search; else ValueError."""
        bounded_text(search)
        if stage not in STAGE_VALUES or len(search) > 200:
            raise ValueError("Invalid pledge list choice.")
        return cls(stage=stage, search=search)

    @classmethod
    def parse(cls, parameters):
        """Single values of ``stage`` and ``search`` only (``filters``)."""
        values = filters(parameters, allowed={"stage", "search"})
        return cls.of(values.get("stage", DEFAULT_STAGE), values.get("search", ""))

    def form_values(self):
        """The fields a form posts so its answer shows the same view."""
        return {"stage": self.stage, "search": self.search}


def _choices(parameters, *, export, private):
    """The request's closed choices: Stage, search, and paging or format.

    The view is its Stage (To review by default) and search, with the
    table's sort, page and size; a download's is the same Stage, search and
    sort with its format and the browser's zone. The search names a Family, so
    it travels only in a POST body (``private``), never an address: a GET
    may carry only the Stage and table choices (a My review work card's
    ``?stage=``). Anything else, or a repeated value, is a ValueError.
    """
    allowed = {"stage"} | ({"search"} if private else set())
    allowed |= (
        {"sort", "format", "timezone", "browser_timezone", "csrfmiddlewaretoken"}
        if export
        else table_parameters()
    )
    values = filters(parameters, allowed=allowed)
    query = PledgeQuery.of(values.pop("stage", DEFAULT_STAGE), values.pop("search", ""))
    stage, search = query.stage, query.search
    if export:
        chosen = export_choice(
            values.get("format", DEFAULT_EXPORT_FORMAT),
            dates.download_zone(values.get("timezone"), values.get("browser_timezone")),
        )
        return stage, chosen | {"search": search, "sort": SORTING.parse(values)}
    # Refuse a bad sort, page or size now, as a 400, not while rendering.
    paginate([], values, sorting=SORTING)
    return stage, {"paging": values, "search": search}


def at_stage(rows, stage):
    """The rows at the chosen Stage (Every stage keeps every row).

    Not seen in ParishSoft and a Confirmed amount that changed since are flags,
    not stages: each keeps the flagged rows.
    """
    if stage == NOT_SEEN:
        return [row for row in rows if row.get("not_seen", False)]
    if stage == AMOUNT_CHANGED:
        return [row for row in rows if row.get("amount_now") is not None]
    return [row for row in rows if stage == EVERY or row["stage"] == stage]


def _respond(request, campaign_id, *, export, parameters, private, render):
    """Shared admission, guarded read, audit and failure handling.

    ``render(rows, stage, extra, principal)`` returns the bytes; ``rows``
    are every pledge matching the search, at every stage.
    """
    finish, handed_off = None, False
    action = (
        Action.PLEDGES_TO_ENTER_EXPORTED if export else Action.PLEDGES_TO_ENTER_VIEWED
    )
    try:
        service = runtime()
        principal = _principal(request, service.store)
        admit_report_read(campaign_id)
        # An in-place read of a page drawn with answers that no longer count
        # (#3151) is refused before anything is read or audited; ``content``
        # checks again inside the guard.
        drawn_answers.check(request, counted_now(campaign_id))
        try:
            # A review region's check (#2174) carries its drawn items alone:
            # every pledge at every stage, unpaged, kept to those items.
            live = None if export else review_live.drawn(request)
            if live is None:
                stage, extra = _choices(parameters, export=export, private=private)
            elif not review_live.alone(request):
                raise ValueError("A live read carries nothing else.")
            else:
                stage, extra = EVERY, {"paging": review_live.EVERY_ROW, "search": ""}
            extra["live"] = live
        except ValueError:
            return _error(status=400)
        finalized, count = False, 0

        def finish(completed, unfinished=Outcome.FAILED):
            """Audit completion once, after releasing the read transaction."""
            nonlocal finalized
            if finalized:
                return
            finalized = True
            # A check that found nothing changed showed nothing (#2174).
            if live is not None and completed and not count:
                return
            try:
                _audit(
                    action,
                    principal,
                    campaign_id,
                    Outcome.SUCCEEDED if completed else unfinished,
                    count,
                    automatic=live is not None,
                    **testing_files.audit_mode(extra.get("scope") if export else None),
                )
            except (DatabaseError, StorageInvariantError) as error:
                emit_failure(error, event=Event.REPORT_AUDIT_FAILED)

        def authorize(guard):
            """A role change while the list is produced ends it."""
            nonlocal principal
            fresh = _principal(request, service.store, read_only=True)
            if fresh.identity != principal.identity:
                raise PermissionError("Pledge list access changed.")
            principal = fresh
            admit_report_read(campaign_id)

        def content():
            """Only detached authorized data reaches the template or file."""
            nonlocal count
            # The answers that count now (#3151), chosen once inside the read
            # guard, which waits for go-live. An in-place read of a page
            # drawn with other answers is refused before anything is read,
            # and so is a download from one. A Testing rehearsal's file says
            # it is one (``testing_files``).
            scope = counted_now(campaign_id)
            drawn_answers.check(request, scope)
            extra["scope"] = scope
            rows, _metadata = pledge_rows(
                campaign_id, principal, extra["search"], scope=scope
            )
            rows = review_live.pick(rows, live)
            count = len(at_stage(rows, stage))
            page = render(rows, stage, extra, principal)
            # A check counts only the changed rows it brought in.
            count = extra.get("live_count", count)
            return iter((page,))

        response = campaign_response(
            request,
            [campaign_id],
            authorize=authorize,
            open_content=content,
            on_close=finish,
            # No filename: that would route the read through the download pool.
            **({"content_type": FORMATS[extra["format"]]} if export else {}),
        )
        if response.status_code == 503 and not response.streaming:
            return _error(status=503)
        handed_off = response.status_code == 200 and response.streaming
        if export and handed_off:
            for name, value in download_headers(
                export_file_name(
                    extra["format"],
                    datetime.now(UTC),
                    testing=testing_files.is_testing(extra["scope"]),
                ),
                content_type=FORMATS[extra["format"]],
            ).items():
                response[name] = value
        return response
    except drawn_answers.AnswersChanged:
        return drawn_answers.refusal(export=export)
    except pdf_deadline.PdfTooLong:
        finish(False, Outcome.DENIED)
        return pdf_deadline.refusal("pledges_to_enter")
    except (PermissionError, ObjectDoesNotExist):
        return denial()
    except (*SAFE_FAILURES, StorageInvariantError):
        return _error(status=503)
    except ValueError as error:
        emit_failure(error, event=Event.REPORT_SHAPING_FAILED)
        return _error(status=503)
    finally:
        if finish is not None and not handed_off:
            finish(False)


def row_label(row):
    """How the list's buttons and dialogs name a pledge: by its Family."""
    return with_family(row["family_name"], row["family_duid"])


def held_words(row):
    """``HELD``, then to check the frequency, which nothing compared (#4030).

    Only when the pledge to enter (``to_enter``) has a frequency.
    """
    _amount, frequency, _shares = to_enter(row)
    return HELD if frequency in ("", NO_FREQUENCY) else f"{HELD} Check the frequency."


def found_words(row):
    """What ParishSoft was found to hold that keeps the row's stage, or "".

    That it already holds the amount, or at $0.00 that there is nothing
    to enter, or that it now holds an Ignored pledge's, or that a Confirmed one's
    changed (``since_words``): the page's line under
    the Stage and the PDF card's ParishSoft annual pledge. Nothing for a Family
    that is ``gone``.
    """
    if gone(row):
        return ""
    if words := since_words(row):
        return words
    stage, item = row["placement"].stage, row["item"]
    if stage in BEFORE_STEP and item.check == "confirmed":
        nothing = item.observed is not None and item.observed == 0
        return NOTHING if nothing else held_words(row)
    if stage is Stage.IGNORED and item.check == "ignored_now_matches":
        return IGNORED_HELD
    return ""


def _stage_line(row, decision, principal=None):
    """The line under a row's Stage, as safe HTML (or "").

    The decision the stage word does not already say (Accepted (edited)),
    that ParishSoft already holds a To review or To enter by hand pledge's
    amount, which keeps its stage (#1890; its latest counting check, or the
    submit's, found the amount to enter), and to check its frequency there
    (``held_words``), or at $0.00 that there is nothing to enter
    (#1747), that ParishSoft now holds an Ignored pledge's amount (refresh
    rule 1: noted, never a stage), that a Confirmed one's amount there
    changed since (``SINCE``, #4459), who marked an entered
    pledge and when (by name, linked for a ``principal`` who may open users'
    Timelines, #2259), and, for a pledge the Family changed after its last
    decision, that the decision is no longer in force.
    """
    parts = [format_html("{}", decision)] if decision else []
    if words := found_words(row):
        parts.append(format_html("{}", words))
    if words := changed_words(row):
        parts.append(format_html("{}", words))
    by, at = mark(row)
    if by:
        when = format_html(
            '<time datetime="{}" data-local-instant data-compact>{}</time>',
            at.isoformat(),
            at.isoformat(),
        )
        parts.append(format_html("Entered by {}, {}", actor_html(by, principal), when))
    return format_html_join(mark_safe("<br>"), "{}", ((part,) for part in parts))


def decorate(rows):
    """Give each shown row what the worklist component reads.

    The row's id is the Family's current response and its version the
    item's latest row's sequence plus its refresh checks (``version_of``),
    so a decision made against an earlier answer, after someone else's, or
    over a check the reader never saw, is stale (``PledgeDecisions``). The
    Last decision cell shows the latest row only while it is in force.
    """
    decorated = []
    for row in rows:
        item = row["item"]
        in_force = item.in_force
        amount, frequency = reviewed_parts(row) if in_force else ("", "")
        carried = to_enter(row)
        decorated.append(
            {
                "id": str(item.submission_id),
                "version": version_of(item),
                # Sent back with each decision: an update of the site can move
                # a pledge to another stage at the same version (#4406).
                "seen_stage": row["placement"].stage.value,
                "name": row_label(row),
                "placement": row["placement"],
                "family": row["family_name"] or source_status_label("missing"),
                "family_name": row["family_name"],
                "family_id": row.get("family_id") if row["family_name"] else None,
                # The selection's own in-campaign flag: False marks a Family
                # no longer in this campaign with the shared badge (#2331).
                "family_active": row.get("active"),
                "family_duid": row["family_duid"],
                "baseline": "",
                "family_answer": family_answer(row),
                "reviewer_value": reviewer_value(row),
                # Its parts, which the Family hub's Financial tab shows
                # beside the fields they replace (#2064), with the
                # installment its Frequency row words.
                "reviewer_parts": (
                    amount,
                    frequency,
                    reviewed_payment(row) if amount else "",
                ),
                # An Edit's share methods when it changed them, worded (none
                # otherwise), for the Family hub's Share methods row (#2177).
                "reviewer_shares": reviewed_shares(row) or (),
                # Shown beside Entered incorrectly and Not seen in
                # ParishSoft (the component's shows_now), #1704.
                "parishsoft_now": parishsoft_amount(row),
                # Not known, so its label isn't drawn either.
                **({"parishsoft_read": False} if gone(row) else {}),
                "not_seen": row.get("not_seen", False),
                # Shown at Confirmed too, once it is another amount (#4459).
                "now_in_question": row.get("amount_now") is not None,
                # And why, on the Family's page and in Review one at a time.
                "entry_note": since_words(row),
                "counted_also": (
                    () if row.get("amount_now") is None else (AMOUNT_CHANGED,)
                ),
                "withheld": WITHHELD.get(row["placement"].stage, ()),
                "marked": holds_mark(item),
                "submitted_at": row["submitted_at"],
                "decided_by": row["decided_by"] if in_force else "",
                "decided_at": row["decided_at"] if in_force else None,
                "note": row["note"] if in_force else "",
                # The Edit editor starts from the value carried forward.
                "edit_amount": (amount or carried[0])
                .removeprefix("$")
                .replace(",", ""),
                "edit_frequency": (
                    item.review.reviewed_frequency if amount else row["frequency"]
                )
                or "",
                # The share methods it starts from: the Edit's in force,
                # else the Family's (#2177).
                "edit_shares": edit_choices(row),
                "_source": row,
            }
        )
    return decorated


def stage_table(rows, stage, extra, *, action):
    """The chosen Stage's table page, and every Stage's count.

    ``rows`` are every pledge matching the search; the Stage choices count
    them all, and the table holds the chosen Stage's, sorted and paged in
    memory, its controls posting the view to ``action``.
    """
    counts = Counter(row["stage"] for row in rows)
    # A flag on Entered by hand, counted beside it while some row has it.
    flagged = sum(row.get("not_seen", False) for row in rows)
    if flagged:
        counts[NOT_SEEN] = flagged
    # Finish the campaign links this one at zero too, so it is also a choice
    # while it is the one chosen.
    changed = len(at_stage(rows, AMOUNT_CHANGED))
    if changed or stage == AMOUNT_CHANGED:
        counts[AMOUNT_CHANGED] = changed
    table = paginate(
        at_stage(rows, stage),
        extra["paging"],
        carry=[("stage", stage)],
        sorting=SORTING,
    )
    return replace(table, method="post", action=action), counts


def page_context(
    rows,
    stage,
    extra,
    roles,
    *,
    mutable,
    notice,
    prefix=PREFIX,
    principal=None,
    testing=False,
):
    """The page's template context for the applied view.

    ``roles`` are the reader's pipeline roles, or none while other campaign
    work holds the list (``mutable`` False): every row is then drawn with no
    action and the selection bar is gone, and the page's notice says why.
    ``prefix`` keeps the element ids apart where another page draws these
    rows (the Family hub's Financial tab, #2064). ``principal`` is the
    reader, whose role decides whether an Entered by name links (#2259).
    ``testing`` says the rows are the current Testing rehearsal's (#3151):
    reviewed as live ones are, under the shared notice.
    """
    action = reverse("admin:pledges_to_enter")
    table, counts = stage_table(rows, stage, extra, action=action)
    worklist = build(
        Stream.FINANCIAL,
        decorate(table.rows),
        roles,
        prefix=prefix,
        action=action,
        columns=COLUMNS,
        stage=stage,
        counts=counts,
        stages=STAGES,
        items="pledges",
        caption="Pledges",
        baseline=False,
        fields={"search": extra["search"], "page": str(table.number)},
        filtered=bool(extra["search"]),
        filters_template="stewardship/pledges-filters.html",
        editor_template="stewardship/pledges-edit.html",
        export_template="stewardship/pledges-export.html",
        # The view's address carries its Stage alone (To review is the plain
        # address), the one choice the page's GET takes, so a reload after an
        # in-place Stage change draws the Stage on screen (#1820).
        address=page_address(
            action, [("stage", "" if stage == DEFAULT_STAGE else stage)]
        ),
        testing=testing,
    )
    for row in worklist.rows:
        row["decision_label"] = _stage_line(
            row.pop("_source"), row["decision_label"], principal
        )
    return {
        "worklist": worklist,
        # The component draws the table's rows: the decorated ones.
        "table": replace(table, rows=worklist.rows),
        "notice": notice,
        "search": extra["search"],
        "frequencies": [(key, FREQUENCY_LABELS[key]) for key in FREQUENCIES],
        # The export's hidden filters: the applied Stage and search.
        "export_fields": {"stage": stage, "search": extra["search"]},
        "mutable": mutable,
    }


def _render_page(request, campaign_id, rows, stage, extra, principal, notice):
    """The native page: the worklist over the applied view, and its notice."""
    mutable = True
    try:
        admit_campaign(campaign_id, mutating=True)
    except PermissionError:
        mutable = False
    context = page_context(
        rows,
        stage,
        extra,
        reader_roles(principal) if mutable else frozenset(),
        mutable=mutable,
        notice=notice,
        principal=principal,
        testing=extra["scope"].mode == "testing",
    ) | {
        # The answers the page is drawn with, which its in-place reads send
        # back (``drawn_answers``, #3151).
        "answers_scope": drawn_answers.token(extra["scope"]),
    }
    live = extra.get("live")
    if live is not None:
        # A review region's check: only the rows that changed, or nothing
        # (#2174).
        context["worklist"], context["table"], extra["live_count"] = review_live.narrow(
            context["worklist"], context["table"], live
        )
        if not context["table"].rows:
            return b""
    else:
        # That ParishSoft's new data is refused (#4463).
        context |= refused_refresh_context()
    return render_to_string(
        "stewardship/pledges-to-enter.html", context, request=request
    ).encode()


def pledge_name(campaign_id, item_id):
    """A pledge as a notice names it, or None: by its Family's name alone, since
    the notice has one line, which cuts what does not fit (#4299).

    Read from the current ParishSoft data through the shared Family name
    helper; any failure falls back to a notice that names no row.
    """
    from parishkit.stewardship.responses.models import Submission
    from parishkit.stewardship.source.snapshot_names import snapshot_family_names

    try:
        with transaction.atomic():
            duid = (
                Submission.objects.filter(pk=item_id, campaign_id=campaign_id)
                .values_list("family__family_duid", flat=True)
                .first()
            )
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT snapshot_id FROM stewardship_source_current WHERE singleton"
                )
                found = cursor.fetchone()
            if duid is None:
                return None
            names = (
                snapshot_family_names(found[0], {duid}, NAME_NOT_RECORDED)
                if found
                else {}
            )
            return names.get(duid) or with_family("", duid)
    except (DatabaseError, *SAFE_FAILURES, StorageInvariantError):
        return None


def _decide(request, campaign_id, decision):
    """Record one decision; its notice, or the refusal response.

    A race is the notice's to say (``record``). A pledge of another
    campaign, or a reader who may not see pledges, is denied like any
    unknown one; an Edit value it cannot take is shown at its field; a
    malformed decision is the plain 400 page; an outage is 503.
    """
    try:
        service = runtime()
        principal = _principal(request, service.store)
        # A page drawn with answers that no longer count (#3151) decides
        # nothing.
        drawn_answers.check(request, counted_now(campaign_id))
        decisions = PledgeDecisions(
            service.store,
            campaign_id,
            namer=lambda item_id: pledge_name(campaign_id, item_id),
        )
        return record(decisions, principal, decision)
    except drawn_answers.AnswersChanged:
        return drawn_answers.refusal()
    except EditRefusal as error:
        return _edit_refusal(error)
    except (PermissionError, ObjectDoesNotExist):
        return denial()
    except (*SAFE_FAILURES, StorageInvariantError):
        return _error(status=503)
    except ValueError:
        return _error(status=400)


@only_reads(*DECISION_FIELDS)
@require_http_methods(["GET", "POST"])
def page(request, campaign_id):
    """The list, filtered, sorted and paged in place, with each row's actions.

    A GET is the default view (or the Stage its query string names). The
    worklist's controls post its view to the page itself; a POST carrying a
    decision (a row's icon, an Edit's Save or the bulk bar) records it first
    and answers with the page redrawn from the same view, its notice saying
    what was recorded (``web.review_worklist``).
    """
    notice = None
    private = request.method == "POST"
    if private:
        if request.GET:
            return _error(status=400)
        parameters = request.POST.copy()
        parameters.pop("csrfmiddlewaretoken", None)
        try:
            decision = read_decision(parameters)
            # The view the answer is drawn from is checked before anything
            # is recorded, so a malformed post records nothing.
            _choices(parameters, export=False, private=True)
        except ValueError:
            return _error(status=400)
        if decision is not None:
            notice = _decide(request, campaign_id, decision)
            if not isinstance(notice, str):
                return notice
    else:
        parameters = request.GET

    def render(rows, stage, extra, principal):
        """The page for the applied view."""
        return _render_page(request, campaign_id, rows, stage, extra, principal, notice)

    return _respond(
        request,
        campaign_id,
        export=False,
        parameters=parameters,
        private=private,
        render=render,
    )


@page_download("pledges_to_enter")
@require_POST
def export(request, campaign_id):
    """Download the list as CSV, XLSX or PDF, in the table's sort."""

    def render(rows, stage, extra, principal):
        """The chosen file format, with times in the chosen timezone."""
        return export_body(
            campaign_id,
            SORTING.sort_rows(at_stage(rows, stage), extra["sort"]),
            extra["format"],
            extra["zone"],
            filters=filter_line(stage, narrowed=bool(extra["search"])),
            testing=testing_files.is_testing(extra["scope"]),
        )

    if request.GET:
        return _error(status=400)
    return _respond(
        request,
        campaign_id,
        export=True,
        parameters=request.POST,
        private=True,
        render=render,
    )
