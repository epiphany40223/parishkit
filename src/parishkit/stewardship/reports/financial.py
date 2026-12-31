"""Bounded Admin/Staff financial stewardship detail over effective responses.

The live responses, or, while the site is in Testing mode, the current
rehearsal's (the answers that count now, #3151; ``select_financial``).
"""

import json
import re
from dataclasses import dataclass, replace
from datetime import date, datetime

from django.db import connection
from django.utils.datastructures import MultiValueDict
from django.utils.html import format_html, format_html_join
from django.utils.translation import gettext_lazy as _

from parishkit.stewardship.accounts.policy import Capability, allows
from parishkit.stewardship.campaigns.credential_models import CampaignCredentialState
from parishkit.stewardship.campaigns.models import CampaignConfiguration
from parishkit.stewardship.campaigns.read_guards import ReadUnavailable
from parishkit.stewardship.responses.financial import FREQUENCIES, installment
from parishkit.stewardship.responses.financial_inputs import (
    InvalidFinancialSource,
    financial_definition,
    giving_observation,
)
from parishkit.stewardship.responses.financial_presentation import option_labels
from parishkit.stewardship.schema_primitives import timezone_names
from parishkit.stewardship.source.snapshot_models import SourceCurrent, SourceSnapshot
from parishkit.stewardship.source.snapshot_names import name_file_rows
from parishkit.stewardship.web.content import bounded_text
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.dates import UnknownZone
from parishkit.stewardship.web.filter_errors import FilterError, iso_date
from parishkit.stewardship.web.tables import Sorting

from .financial_documents import period_years
from .information import parse_page
from .money import MoneyAmount, source_cents
from .participation import DEFAULT_SCOPE, SCOPE_LABELS
from .response_metrics import answers_read

PAGE_SIZE = 50
# Rows per page the page offers; the selection accepts 1-200.
PAGE_SIZES = (25, 50, 100)
# The installed selection (stewardship_financial_report_v2; its dates are
# browser-zone days since migration 0110) orders and pages the pledges
# itself, so its closed ``sort`` vocabulary is the whole list of column
# sorts: Family by name (the shown surname-and-heads name), Family DUID
# (#960), Annual pledge and Responses (by the latest response time), each
# either way, largest and newest first on a first click. Frequency,
# share methods and the source pledge and contribution totals cannot be
# sorted without a schema change; share methods are also a list with no
# single value to order by.
FINANCIAL_SORTING = Sorting(
    {
        "name": ("family", False),
        "name_desc": ("family", True),
        "duid": ("duid", False),
        "duid_desc": ("duid", True),
        "pledge_desc": ("pledge", True),
        "pledge": ("pledge", False),
        "newest": ("responses", True),
        "oldest": ("responses", False),
    },
    "name",
)
MONEY = re.compile(r"(0|[1-9][0-9]{0,8})(\.[0-9]{2})?")
# A share method is a stable option identity in canonical lowercase form.
SHARE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# A chosen method the configuration no longer offers.
UNAVAILABLE_SHARE = "Unavailable share method"
# A Family that cannot contribute financially, as Pledges and this report
# word its answer.
CANNOT_GIVE = "Cannot contribute"
FREQUENCY_LABELS = {
    "weekly": "Weekly",
    "monthly": "Monthly",
    "quarterly": "Quarterly",
    "annual": "Annual",
    "none": "No frequency",
}
# The short unit after an installment on the page ("$1,000.00/mo", #1544).
FREQUENCY_UNITS = {"weekly": "wk", "monthly": "mo", "quarterly": "qtr", "annual": "yr"}
DATES = ("first_start", "first_end", "latest_start", "latest_end")
# The Family status refinement (#2324): every Family the Families counted
# population holds (blank), or only those that left the campaign
# ("inactive") or whose status is unknown ("unavailable"). It refines the
# historical population only: the current one holds no such Family. Its
# old "active" and "any" choices are now the two populations, and the
# default population changed, so an old link's ``active=active`` or
# ``active=any`` is refused rather than read as either (no legacy alias,
# #864); "any" is SQL's word only (``sql_filters``).
FAMILY_STATUSES = ("", "inactive", "unavailable")
# What each filter field the reader can fix says when the server refuses
# it (#1332): the words of the page's own hints (data-missing-hint), which
# the browser shows first, so the two never disagree. An end field's message
# covers both its own date and its order after the start.
FIELD_MESSAGES = {
    "first_start": _("Enter a first response From date, or clear it."),
    "first_end": _(
        "Enter a first response Through date no earlier than its From date, "
        "or clear it."
    ),
    "latest_start": _("Enter a latest response From date, or clear it."),
    "latest_end": _(
        "Enter a latest response Through date no earlier than its From date, "
        "or clear it."
    ),
    "pledge_min": _(
        "Enter At least in whole dollars or dollars and cents, such as 100 or "
        "100.50, without commas, or clear it."
    ),
    "pledge_max": _(
        "Enter At most in whole dollars or dollars and cents, no less than "
        "At least, or clear it."
    ),
}


@dataclass(frozen=True, repr=False)
class FinancialQuery:
    """Identifying values travel only in CSRF POST bodies, never links or logs.

    ``scope`` is the page's Families counted population (ui-conventions
    "Population of report figures", #2324) and ``active`` the Family
    status refinement of the historical one (``FAMILY_STATUSES``); SQL
    takes the two as its one ``active`` filter (``sql_filters``).
    """

    scope: str = DEFAULT_SCOPE
    search: str = ""
    active: str = ""
    first_start: str = ""
    first_end: str = ""
    latest_start: str = ""
    latest_end: str = ""
    pledge_min: str = ""
    pledge_max: str = ""
    amount: str = "any"
    frequency: str = "any"
    share: str = "any"
    sort: str = "name"
    # The browser's IANA time zone, which the page script fills (#558): the
    # four response dates are whole days there.
    zone: str = ""
    page: int = 1

    @classmethod
    def parse(cls, parameters):
        """Accept only single bounded values; SQL enforces the same closed shape.

        A rule the reader can fix at one field (a date, a pledge amount, a
        range's order) raises ``FilterError`` naming that field; anything
        else (an unknown field, a choice no form offers) is a plain
        ``ValueError``. A date needs the browser's zone; a blank or unknown
        one raises :class:`UnknownZone` (a tab opened before #558, or a zone
        outside the catalog), never read as another zone. Without dates the
        zone is unused, and one the catalog does not know is dropped.
        """
        if type(parameters) is dict:
            if any(type(value) is not str for value in parameters.values()):
                raise ValueError("Financial filters require text values.")
            parameters = MultiValueDict(
                {key: [value] for key, value in parameters.items()}
            )
        values = filters(parameters, allowed=set(cls.__dataclass_fields__))
        values["page"] = parse_page(values.get("page", "1"))
        query = cls(**values)
        bounded_text(query.search)
        if (
            query.scope not in SCOPE_LABELS
            or query.active not in FAMILY_STATUSES
            # The current population holds no Family that left or whose
            # status is unknown, so the page never sends both; a crafted
            # pair is refused rather than read as one or the other.
            or (query.scope == "current" and query.active)
            or query.amount not in {"any", "zero", "nonzero", "cannot_give"}
            or query.frequency not in {"any", "none", *FREQUENCIES}
            or query.sort not in FINANCIAL_SORTING.tokens
            or (query.share not in {"any", "none"} and not SHARE.fullmatch(query.share))
        ):
            raise ValueError("Invalid financial filters.")
        for name in DATES:
            if not iso_date(getattr(query, name)):
                raise FilterError(name, FIELD_MESSAGES[name], query)
        for name in ("pledge_min", "pledge_max"):
            value = getattr(query, name)
            if value and MONEY.fullmatch(value) is None:
                raise FilterError(name, FIELD_MESSAGES[name], query)
        # A range out of order is refused at its end, the field whose hint
        # names the order (data-not-before), with its start marked too:
        # fixing either end fixes it.
        for low, high, name, pair in (
            (query.first_start, query.first_end, "first_end", "first_start"),
            (query.latest_start, query.latest_end, "latest_end", "latest_start"),
        ):
            if low and high and low > high:
                raise FilterError(name, FIELD_MESSAGES[name], query, pair=pair)
        if (
            query.pledge_min
            and query.pledge_max
            and parse_money(query.pledge_min).cents
            > parse_money(query.pledge_max).cents
        ):
            raise FilterError(
                "pledge_max", FIELD_MESSAGES["pledge_max"], query, pair="pledge_min"
            )
        if query.zone not in timezone_names():
            if any(getattr(query, name) for name in DATES):
                raise UnknownZone("Financial date filters need the browser's zone.")
            query = replace(query, zone="")
        return query

    def form_values(self):
        """Return escaped-by-template values for CSRF-protected page navigation."""
        return {
            key: getattr(self, key)
            for key in self.__dataclass_fields__
            if key != "page"
        }

    @property
    def narrowed(self):
        """Whether a filter narrows the chosen population's responders.

        Sorting, paging and the browser's zone change no figure; anything
        else that differs from the population alone (the search, the Family
        status refinement, a date, pledge, amount, frequency or share
        filter) leaves only the matching Families.
        """
        unfiltered = FinancialQuery(scope=self.scope)
        return replace(self, sort=unfiltered.sort, zone="", page=1) != unfiltered

    def sql_filters(self):
        """The filters as ``stewardship_financial_report_v2`` takes them.

        Its closed shape (unchanged, so no migration) has no ``scope``: the
        historical population is its ``active`` "any" (every responding
        Family, including those that left the campaign or are gone from
        ParishSoft) or the refinement chosen, and the current one is its
        ``active`` "active" (today's campaign Families). Every read and
        export capture sends these, and ``financial_documents.scope_of``
        reads the population back from them.
        """
        values = self.form_values()
        scope = values.pop("scope")
        values["active"] = "active" if scope == "current" else values["active"] or "any"
        return values


def parse_money(value):
    """Parse decimal text exactly, never through a float; absence stays unavailable.

    Used for SQL's canonical two-decimal money and for an already validated
    whole-dollar or two-decimal pledge filter.
    """
    if value is None:
        return MoneyAmount(None)
    whole, _, fraction = value.partition(".")
    return MoneyAmount(source_cents(f"{whole}.{fraction or '00'}"))


def giving_proof(campaign):
    """Name exactly the snapshot and configuration whose giving read is proven.

    The one completeness rule, shared with the Family form, applied to the same
    snapshot SQL selects: an archived campaign's own pinned source, otherwise the
    current one. These reads are separate statements from the report, so SQL
    honors the proof only for the snapshot and configuration it then selects; a
    promotion or configuration change in between withholds money. Returns None
    when nothing is proven.
    """
    configuration = campaign.active_configuration
    if campaign.state == "archived":
        pinned = CampaignCredentialState.objects.filter(campaign_id=campaign.pk)
        snapshot_id = pinned.values_list("source_snapshot_id", flat=True).first()
    else:
        snapshot_id = SourceCurrent.objects.values_list(
            "snapshot_id", flat=True
        ).first()
    if snapshot_id is None:
        return None
    try:
        definition = financial_definition(configuration.values, campaign_id=campaign.pk)
    except InvalidFinancialSource:
        return None
    cursor = (
        SourceSnapshot.objects.filter(pk=snapshot_id)
        .values_list("cursor", flat=True)
        .first()
    )
    if giving_observation(cursor, definition) is None:
        return None
    return {"snapshot": str(snapshot_id), "configuration": str(configuration.pk)}


def share_wording(values, *, campaign_id, parish_name):
    """Each option's ``(label, short label)`` in one configuration, in order.

    The label is worded exactly as the Family form worded it (see
    ``share_labels``). The short label is the Admin's own compact name for
    the method (#1569), plain text, or the label when none is set: Admin
    tables, filters and charts show it, exports and the Family portal never.
    """
    try:
        definition = financial_definition(values, campaign_id=campaign_id)
    except InvalidFinancialSource:
        return {}
    # The definition is the Family form's and carries no short labels; they
    # are read from the same validated configuration.
    shorts = {
        option["id"]: option.get("short_label") for option in values["share_options"]
    }
    wording = {}
    for option in definition.options:
        label = option_labels(option, definition, parish_name=parish_name)["none"]
        wording[option.id] = (label, shorts.get(option.id) or label)
    return wording


def share_labels(values, *, campaign_id, parish_name):
    """Word one configuration's options exactly as its Family form did.

    The Family form owns this wording and its validated financial period. A
    report has no single household to address, so it uses that form's variant for
    a household with no listed Member. The browser never evaluates a template.
    """
    return {
        key: label
        for key, (label, _short) in share_wording(
            values, campaign_id=campaign_id, parish_name=parish_name
        ).items()
    }


def seen_configurations(campaign_id, identifiers):
    """Load the immutable configurations these Families actually answered."""
    rows = CampaignConfiguration.objects.filter(
        record_id=campaign_id, configuration_id__in=identifiers
    )
    return {
        str(key): values
        for key, values in rows.values_list("configuration_id", "values")
    }


def in_offered_order(by_option, labels):
    """Order share methods as the parish configured them, unknown ones last.

    Accepts any mapping keyed by option identity: a Family's chosen shares or the
    summary's counts. Option identities are opaque, so sorting by them would read
    as random and differ from the order the Family saw.
    """
    position = {key: index for index, key in enumerate(labels)}
    return sorted(
        by_option.items(),
        key=lambda item: (position.get(item[0], len(position)), item[0]),
    )


# The pledge selection (frozen migration 0234), taking the campaign, the
# filters with the giving proof, the answers read, and the page with its size.
SELECTION = (
    "SELECT stewardship_financial_report_v2(%s,%s::jsonb,%s,%s::uuid,%s,%s)::text"
)


def select_financial(campaign_id, query, proof, *, scope=None, page=None, size=None):
    """The pledge selection's decoded result, or None when it has none.

    The one read of Financial stewardship, Pledges and the Family hub's
    Financial tab. ``scope`` is the answers read (a ``ResponseScope``): live
    ones when None or Production, else a Testing rehearsal's (#3151).
    Without ``page`` every matching pledge is read. The caller has checked
    who may read them.
    """
    parameters = json.dumps({"filters": query.sql_filters(), "proof": proof})
    with connection.cursor() as cursor:
        cursor.execute(
            SELECTION, [campaign_id, parameters, *answers_read(scope), page, size]
        )
        value = cursor.fetchone()
    return json.loads(value[0]) if value and value[0] else None


def financial_page(
    campaign_id,
    query,
    principal,
    *,
    proof,
    parish_name,
    configuration,
    page_size,
    scope=None,
):
    """Read one coherent page for Admin or Staff; leaders never reach this query.

    ``scope`` is the answers read (live ones when None, #3151).

    A reader without the Family pledges designation (#3018) gets the summary
    of the whole chosen population only: no filter, and no rows.
    """
    detail = allows(principal, Capability.FINANCIAL_DETAIL)
    if not allows(principal, Capability.CAMPAIGN_REPORT) or (
        not detail and query.narrowed
    ):
        raise PermissionError("Financial stewardship detail is unavailable.")
    if proof is not None and (
        type(proof) is not dict or set(proof) != {"snapshot", "configuration"}
    ):
        raise TypeError("Giving proof must name its snapshot and configuration.")
    # SQL pages with this exact size, so the caller's next-page arithmetic can
    # never skip or repeat a Family.
    result = select_financial(
        campaign_id, query, proof, scope=scope, page=query.page, size=page_size
    )
    if result is None:
        raise ReadUnavailable("Financial report inputs are unavailable.")
    if result.get("disabled"):
        raise PermissionError("Financial stewardship is not enabled for this campaign.")
    if result.get("unavailable"):
        raise ReadUnavailable("Financial report inputs are unavailable.")
    if not detail:
        # The Family rows never leave this function for such a reader.
        result["rows"] = []
    result = shape_result(
        result,
        campaign_id=campaign_id,
        parish_name=parish_name,
        configuration=configuration,
    )
    name_families(result)
    metadata = result["metadata"]
    metadata["comparison_years"] = period_years(
        metadata["comparison_start"], metadata["comparison_end"]
    )
    return result


def name_families(result):
    """Name each row's Family as every Admin table does, "Squyres, Jeff and Tracy".

    The name (#932) is read from the snapshot the projection itself was read
    from, so the page and an export rendered later from its capture name a
    Family alike. SQL searches by that name and the Family surname, and
    orders by the Family surname, then that name; the surname leads the
    name unless no head shares it (#2320). Once the 15-minute refresh has
    compacted that snapshot, a late export render keeps the captured
    surname for every row rather than mixing in later data, and the file's
    "Family names" detail says which form it used.
    """
    name_file_rows(result["metadata"], result["rows"])
    return result


def family_answers(result):
    """Put each row's Family's own answer back where the values in force are.

    Since frozen migration 0182 (#2196) a row's annual pledge, frequency,
    Cannot contribute and share methods are the values in force, a
    reviewer's Edit while it is in force, with the Family's own answer
    beside it (``family_answer``). Pledges and the Family hub show the
    Family's answer with the Reviewer's value beside it, so they call this
    on the raw selection, before ``shape_result``; their rows then carry no
    Edited marker.
    """
    for row in result["rows"]:
        row.pop("edited", None)
        row.update(row.pop("family_answer", None) or {})
    return result


def word_shares(shares, labels, named):
    """``shares`` (option id to its Other text) as the page and files word them.

    In the order of ``labels`` (each option's ``(label, short label)``),
    unknown options last, each worded by ``labels`` or, when it has none,
    as an unavailable method. ``named`` holds the current options' short
    labels (None when unset), which name a method in every row (#1569).
    """
    unavailable = (UNAVAILABLE_SHARE, UNAVAILABLE_SHARE)
    worded = []
    for key, text in in_offered_order(shares, labels):
        label, short = labels.get(key, unavailable)
        if key in named:
            short = named[key] or label
        # ``id`` is the option's identity, which Pledges reads to word a
        # reviewer's share methods beside these (#2177).
        worded.append({"id": key, "label": label, "short": short, "text": text})
    return worded


def share_text(shares):
    """Worded share methods as one line: each full label, with its Other text.

    Pledges' cells and files and this report's Edited tip share it.
    """
    return ", ".join(
        f"{share['label']}: {share['text']}" if share["text"] else share["label"]
        for share in shares
    )


def share_name(share):
    """One worded share method's name as a table cell shows it (#2198).

    Its short label, with the full label as its tooltip and as the text a
    screen reader hears (UX conventions, "Short labels in tables"); just
    the label when the two are the same. Forms and files use the full
    label (``share_text``) instead.
    """
    if share["short"] == share["label"]:
        return format_html("{}", share["label"])
    return format_html(
        '<span title="{}"><span aria-hidden="true">{}</span>'
        '<span class="visually-hidden">{}</span></span>',
        share["label"],
        share["short"],
        share["label"],
    )


def share_cell(shares, separator=", "):
    """Worded share methods as one table cell's HTML, each by ``share_name``.

    Any Other text follows its method's name, as ``share_text`` words it.
    """
    return format_html_join(
        separator,
        "{}{}",
        (
            (share_name(share), f": {share['text']}" if share["text"] else "")
            for share in shares
        ),
    )


def each_payment(annual, frequency):
    """What one payment of a pledge is ("$100.00"), or "" where none is said.

    The annual amount divided by the payments in a year, rounded as the
    Family form rounds it. Nothing is said for a pledge with no frequency, a
    zero one, or one paid once a year: that payment is the annual amount.
    """
    if frequency not in FREQUENCIES or frequency == "annual" or not annual.cents:
        return ""
    return installment(annual, frequency).display


def frequency_words(label, payment=""):
    """A pledge's frequency with its ``each_payment`` ("Monthly ($100.00
    each)"), or the word alone without one ("Annual", "No frequency").

    The Family hub, Review one at a time and Pledges all word it here.
    """
    if not payment:
        return str(label)
    return str(
        _("%(frequency)s (%(installment)s each)")
        % {"frequency": label, "installment": payment}
    )


def answer_text(own, shares):
    """The Family's own answer as Pledges' Family's answer column words it.

    ``own`` is a row's ``family_answer`` and ``shares`` its share methods
    worded: "$1,000.00, Monthly; Online", or "Cannot contribute".
    """
    if own["cannot_give"]:
        return CANNOT_GIVE
    first = (
        f"{parse_money(own['annual_pledge']).display}, "
        f"{FREQUENCY_LABELS[own['frequency'] or 'none']}"
    )
    methods = share_text(shares)
    return f"{first}; {methods}" if methods else first


def shape_result(result, *, campaign_id, parish_name, configuration):
    """Word and type one projection for display, on the page or in an export.

    The page reads its projection live; an export renders the same projection
    from its immutable capture. Both pass through here, so money, wording and
    ordering cannot mean different things in the two places. A row with an
    Edit in force (0182, #2196) is marked ``edited`` and words the Family's
    own answer for the page's marker (``family_answer_text``); a capture
    made before 0182 has no marker (``edited`` None).
    """
    wording = share_wording(
        configuration, campaign_id=campaign_id, parish_name=parish_name
    )
    current = {key: label for key, (label, _short) in wording.items()}
    # Short labels are the Admin's current names for the methods, not part of
    # what a Family saw: one set on a locked campaign (#1569) names the method
    # in every row, also for answers given before it was set, and clearing
    # one shows the full label in every row. Every current option is here,
    # None when it has no short label.
    named = {
        option["id"]: option.get("short_label")
        for option in configuration.get("share_options") or ()
    }
    # Labels are versioned with the configuration each Family actually saw, so a
    # later edit of the year label or an option never rewords a retained answer.
    seen = {
        key: share_wording(values, campaign_id=campaign_id, parish_name=parish_name)
        for key, values in seen_configurations(
            campaign_id, {row["configuration_id"] for row in result["rows"]}
        ).items()
    }
    for row in result["rows"]:
        annual = parse_money(row["annual_pledge"])
        row["annual"] = annual
        row["installment"] = (
            installment(annual, row["frequency"])
            if row["frequency"] and annual.available
            else MoneyAmount(None)
        )
        row["frequency_short"] = FREQUENCY_UNITS.get(row["frequency"], "")
        # A Family that cannot contribute has no frequency; say why instead.
        row["frequency_label"] = (
            CANNOT_GIVE
            if row.get("cannot_give")
            else FREQUENCY_LABELS[row["frequency"] or "none"]
        )
        labels = seen.get(row.pop("configuration_id"), {})
        own = row.pop("family_answer", None)
        row["edited"] = row.get("edited")
        # ``label`` is the full wording (exports, tips); ``short`` the
        # compact name the page's cell shows (#1569): a current option's
        # short label, else its full label as seen; only an option no longer
        # offered keeps the short label it had then. A reviewer's share
        # methods (#2196) were chosen from the current options, so they are
        # worded as those first, as Pledges words them, and an option the
        # campaign no longer offers as the Family saw it. 0181 stores a
        # reviewer's share methods only when they differ from the Family's
        # own, so differing share methods are exactly a reviewer's.
        if own is not None and own["shares"] != row["shares"]:
            current_first = wording | {
                key: value for key, value in labels.items() if key not in wording
            }
            row["shares"] = word_shares(row["shares"], current_first, named)
        else:
            row["shares"] = word_shares(row["shares"], labels, named)
        row["family_answer_text"] = (
            answer_text(own, word_shares(own["shares"], labels, named)) if own else ""
        )
        row["source_pledge"] = parse_money(row.pop("pledge_total"))
        row["source_contributions"] = parse_money(row.pop("contribution_total"))
        for field in ("submitted_at", "first_submitted_at"):
            row[field] = datetime.fromisoformat(row[field])
        # Whether Staff entered the current response (#794); None for an
        # export captured before the projection carried it, shown blank.
        # financial_documents reads this key directly.
        row["staff_entered"] = row.get("staff_entered")
    summary = result["summary"]
    # The raw counts by stored key, for the command line's ``report
    # financial`` (ADM-11 PR 8c); the templates use the labeled pairs below.
    summary["frequency_counts"] = dict(summary["frequencies"])
    summary["share_counts"] = dict(summary["shares"])
    summary["annual_total"] = parse_money(summary["annual_total"])
    summary["frequencies"] = [
        (FREQUENCY_LABELS[key], summary["frequencies"].get(key, 0))
        for key in (*FREQUENCIES, "none")
    ]
    # The summary spans every page, so it can only use the current wording.
    # Counts stay separate per offered identity, even when two options happen to
    # be worded alike; only options no longer offered are counted together.
    offered = [
        (current[key], count)
        for key, count in in_offered_order(summary["shares"], current)
        if key in current
    ]
    retired = sum(
        count for key, count in summary["shares"].items() if key not in current
    )
    summary["shares"] = offered + ([(UNAVAILABLE_SHARE, retired)] if retired else [])
    metadata = result["metadata"]
    metadata["source_as_of"] = datetime.fromisoformat(metadata["source_as_of"])
    metadata["giving_through"] = (
        date.fromisoformat(metadata["giving_through"])
        if metadata["giving_through"]
        else None
    )
    # The filter offers the current options in that same configured order,
    # by their short labels, as the share-method chart names them (#1569).
    result["share_choices"] = [(key, short) for key, (_label, short) in wording.items()]
    return result
