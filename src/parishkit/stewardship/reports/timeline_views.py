"""The Timeline page of one Family, for Administrators and Staff (#477, #1570).

``reports/families/<family>/`` shows one Family of the current campaign
(``timeline``): its summary and full timeline, for Administrators and Staff
(Staff since the Administrator's decision of 2026-10-19, #1774), with its
export (Staff's since #1799). ``<family>`` is the Family's campaign record id, an
opaque random UUID that, like a Mail message's, names no person; the Family's
name, DUID, envelope number and code never enter the URL, and the page's title
leaves the name out so browser history does not keep it. The page replaced
the Family timeline at the same address (#1570): nothing is redirected.

Admission, the campaign read guard, the role recheck inside it and the audit
follow the other campaign report pages (the response dashboard's
``response_dashboard``, say). The page shows the answers that count now
(``counted_now``, #3151): while the site is in Testing mode with an active
rehearsal, that rehearsal's Testing records, with a notice above the tabs;
otherwise Production records. That replaced #1570's Production records only
(the Administrator's rule of 2026-12-12). The page has no mode choice, so a
``mode`` in the address is refused like any unknown filter. Its in-place
reads send the answers the page was drawn with, and one drawn with others
than count now is refused
(``web/drawn_answers.py``), so an open page never mixes the two. The
export holds the same records as the page. The Family code is decrypted under
the credential key-set lock inside the guard, as the directory page does.

The timeline is a shared Admin table (``web/tables.py``)
whose When heading sorts it in place, newest first by default. Its rows are
few (one Family's lines), so it shows them all: no paging, no navigator. A
filter bar (``TimelineQuery``) narrows its lines by kind and by From and
Through days in the browser's zone, in place. The URL carries only closed
choices: ``kind``, ``start``, ``end``, ``zone``, ``sort`` and ``size=all``,
plus the hub's ``tab``.

The page is the Family's information hub (#1678, admin-portal spec "Family
information hub"): a header strip, then the shared tabs (``web/tabs.py``).
The Timeline tab holds everything above, with the review lines
(``timeline_reviews``) read only while it is chosen. The Family tab and one tab per
Member (slice 2) show the Family's census answers against their baseline,
with each change's review-pipeline stage (``hub_census``); the Member tabs
also show Ministry joins and leaves, and the Financial and the Cannot
participate and Additional information tabs their streams (slices 3 and 4,
``hub_streams``), each read only while its tab is chosen (``hub_reads``).

For Administrators only (``MANAGE_USERS``, the roles that may open a
user's Timeline), the summary also lists the Family's users, each linking
the user's Timeline (#1867, ``person_identity.family_user_rows``); the page
never shows their Admin activity, which Staff could otherwise read.
"""

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import date, timedelta
from urllib.parse import urlencode

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST, require_safe

from parishkit.stewardship.accounts.assisted_entry import (
    campaign_refusal,
    one_rehearsal_reading,
    refusal,
)
from parishkit.stewardship.accounts.authentication import denial, runtime
from parishkit.stewardship.accounts.campaign_family_test import link_email_reasons
from parishkit.stewardship.accounts.cryptography import CryptographicError
from parishkit.stewardship.accounts.family_authentication import (
    runtime as family_runtime,
)
from parishkit.stewardship.accounts.person_identity import family_user_rows
from parishkit.stewardship.accounts.policy import Capability, allows
from parishkit.stewardship.accounts.role_refusal import require, role_denied_for
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import (
    authenticated_admin,
    automatic_read,
    database_now,
)
from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.credential_keys import key_set_lock
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.family_identity import code_context
from parishkit.stewardship.campaigns.family_pages import questions
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.responses.census_review import campaign_today
from parishkit.stewardship.responses.financial import FREQUENCIES
from parishkit.stewardship.responses.source_inputs import primary_addresses
from parishkit.stewardship.schema_primitives import timezone_names
from parishkit.stewardship.source.family_names import street
from parishkit.stewardship.source.snapshot_models import SourceCurrent
from parishkit.stewardship.source.snapshot_names import snapshot_family_facts
from parishkit.stewardship.source.source_status import NAME_NOT_RECORDED
from parishkit.stewardship.source.workgroups import applied_evidence
from parishkit.stewardship.storage import StorageInvariantError
from parishkit.stewardship.web import drawn_answers, review_live
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.dates import browser_day_start
from parishkit.stewardship.web.report_errors import report_unavailable
from parishkit.stewardship.web.responses import campaign_response
from parishkit.stewardship.web.security import private_response
from parishkit.stewardship.web.tables import ALL, paginate
from parishkit.stewardship.web.tabs import PARAMETER as TAB
from parishkit.stewardship.web.tabs import Tab, tab_set

from .export_views import SAFE_FAILURES
from .financial import FREQUENCY_LABELS
from .hub_actions import census_tab, financial_tab, ministry_tab, other_tab
from .hub_census import HubCensus, read_hub_census
from .hub_streams import read_hub_financial, read_hub_other, read_member_ministry
from .read_admission import admit_report_read
from .response_dashboard import counted_now
from .response_metrics import ResponseScope
from .timelines import KINDS, REACH, TIMELINE_SORTING, narrow, read_timeline

# The days a From or Through filter accepts, as on Census changes.
EARLIEST, LATEST = date(2000, 1, 1), date(2999, 12, 31)
# The hub's content sections, in tab order (#1678). "members" stands for
# the Member tabs, one per Member (``hub_census``); "other" is the Cannot
# participate and Additional information tab (``hub_sections``).
SECTIONS = ("family", "members", "financial", "other")
# The Family and Member tabs' one panel template; the context's
# ``hub_subject`` is the chosen tab's subject.
CENSUS_PANEL = "stewardship/hub-census-panel.html"
# The last two tabs, with their labels and panels (slices 3 and 4).
STREAM_TABS = (
    (
        "financial",
        _("Financial stewardship"),
        "stewardship/hub-financial-panel.html",
    ),
    (
        "other",
        _("Additional"),
        "stewardship/hub-other-panel.html",
    ),
)


@dataclass(frozen=True)
class TimelineQuery:
    """The timeline's filters: a ``KINDS`` key and From and Through days.

    ``start`` and ``end`` are ISO days ("2026-10-04", or "" when unset) in
    the browser's IANA ``zone``, which the page script fills in (the Admin
    portal requires JavaScript, #565), as on System logs and Census changes.
    The zone is kept only while a day needs it.
    """

    kind: str = "all"
    start: str = ""
    end: str = ""
    zone: str = ""

    @classmethod
    def parse(cls, values):
        """Accept only closed choices; ValueError for anything else.

        ``values`` holds single strings already checked by ``filters``. A day
        must be a whole ISO date in range, From may not follow Through, and a
        day needs a zone from the IANA catalog; without days, any zone is
        dropped, so it never stays in the page's links.
        """
        query = cls(**values)
        if query.kind not in KINDS:
            raise ValueError("Invalid timeline kind.")
        for value in (query.start, query.end):
            if not value:
                continue
            # fromisoformat() alone also takes "20261004" and week dates.
            day = date.fromisoformat(value)
            if day.isoformat() != value or not EARLIEST <= day <= LATEST:
                raise ValueError("Invalid timeline day.")
        if query.start and query.end and query.start > query.end:
            raise ValueError("From is after Through.")
        if not (query.start or query.end):
            return replace(query, zone="")
        if query.zone not in timezone_names():
            raise ValueError("Timeline days need the browser's time zone.")
        return query

    @property
    def bounds(self):
        """The From and Through days as a half-open UTC interval; None if unset.

        Through is inclusive, so its bound is the start of the next day: a
        daylight-saving day is 23 or 25 hours (``browser_day_start``).
        """
        start = date.fromisoformat(self.start) if self.start else None
        end = date.fromisoformat(self.end) if self.end else None
        return (
            browser_day_start(start, self.zone) if start else None,
            browser_day_start(end + timedelta(days=1), self.zone) if end else None,
        )

    @property
    def carry(self):
        """The filters as (name, value) pairs, defaults left out, for links."""
        pairs = [("kind", self.kind if self.kind != "all" else "")]
        pairs += [("start", self.start), ("end", self.end), ("zone", self.zone)]
        return [(name, value) for name, value in pairs if value]

    @property
    def applied(self):
        """Whether any filter other than the default is applied."""
        return bool(self.carry)


def timeline_url(family_id, sort=None):
    """A Family's timeline URL, keeping a ``sort`` other than the default."""
    path = reverse("admin:timeline", args=[family_id])
    if sort is None or sort == TIMELINE_SORTING.default:
        return path
    return path + "?" + urlencode([("sort", sort)])


def parse_query(parameters):
    """The page's URL choices: ``(query, table values)``; anything else refused.

    The filters are ``TimelineQuery``'s. The table's ``sort`` must be one of
    the timeline's tokens and its ``size``, which the sort heading carries,
    may only be ``all``: the timeline is never paged. ``mode`` is no longer a
    choice (#1570), so it is refused as an unknown filter.
    """
    values = filters(
        parameters, allowed={"kind", "start", "end", "zone", "sort", "size", TAB}
    )
    # The hub's tab (#1678): tab_set reads it from the address itself, and
    # any key it does not know shows the first tab, as the tab rules say.
    values.pop(TAB, None)
    table = {key: values.pop(key) for key in ("sort", "size") if key in values}
    if table.get("size", ALL) != ALL:
        raise ValueError("The timeline is never paged.")
    TIMELINE_SORTING.parse(table)
    return TimelineQuery.parse(values), table


def timeline_table(lines, query, values):
    """The filtered timeline as one unpaged page of the shared table."""
    return paginate(
        narrow(lines, query.kind, query.bounds),
        values,
        default=ALL,
        carry=query.carry,
        sorting=TIMELINE_SORTING,
    )


# The header a periodic re-read of the Timeline table sends with the digest
# of the lines it drew (ui-v1.js SEEN_HEADER, #2197).
SEEN_HEADER = "X-ParishKit-Seen"


def lines_digest(table, *, mail_links=False, filtered_out=False):
    """A short digest of what the Timeline table draws, or "" without one.

    Its rows' times, words, details and Mail message links (in the order
    shown), whether those links are drawn, and which empty-table sentence
    shows: everything the table region draws that a newer read could
    change. A periodic re-read sends the digest its table drew, and an
    answer whose digest is the same is empty (#2197).
    """
    if table is None:
        return ""
    lines = [
        [
            event.at.isoformat(),
            str(event.what),
            str(event.cell),  # as drawn: a pledge line's short labels (#2198)
            # A line's actor and the words around it as the page draws them
            # (#2259): a reviewer's Name can change while their address stays.
            str(getattr(event.cell, "before", "")),
            str(getattr(event.cell, "actor", "")),
            str(getattr(event.cell, "after", "")),
            str(event.message_id or ""),
        ]
        for event in table.rows
    ]
    shown = json.dumps([lines, bool(mail_links), bool(filtered_out)])
    return hashlib.sha256(shown.encode()).hexdigest()[:32]


@dataclass(frozen=True)
class Identity:
    """Who the page is about: name (None when ParishSoft no longer has the
    Family), DUID, envelope number, Family code (None without one), whether
    campaign email can reach it (``reach``, a ``REACH`` key), its
    Registration date (None without one, #3306), and its street ("" without
    one, or for a reader who may not see it, #4378)."""

    duid: int
    name: str | None = None
    envelope: int | None = None
    code: str | None = None
    email_deliverable: bool = False
    reach: str = ""
    # The campaign's Reminder WorkGroup name when this Family is in it now
    # (#861): its Reminders are skipped.
    reminder_workgroup: str | None = None
    registered: date | None = None
    street: str = ""

    @property
    def reach_label(self):
        """Whether campaign email can reach the Family, and if not why, in words."""
        if self.reach in REACH:
            return REACH[self.reach]
        return REACH["deliverable"] if self.email_deliverable else _("No")


def open_form(identity, *, current=True, eligible=True, campaign=None):
    """Whether Open form is offered, and if not, why: ``(available, refusal)``.

    The form is opened with the Family's code, which signs in to Testing too
    (#205). The decision is the hand-off's own (``assisted_entry.refusal``),
    so the page shows its refusals rather than offering a button that fails
    (#1331): a campaign that is not the current one (``current``), a Family
    that may not use the Family form (``eligible``, its ``portal_eligible``)
    and a campaign that refuses Open form now (``campaign``, its
    ``campaign_refusal``, #3142).
    """
    why = refusal(
        has_code=identity.code is not None,
        current=current,
        eligible=eligible,
        campaign=campaign,
    )
    return why is None, why


def hub_sections(values, *, pledges=True):
    """The hub's content sections that apply to a campaign, as ``SECTIONS`` keys.

    ``values`` is the campaign configuration's values. The Family tab needs
    census; the Member tabs census or Ministry stewardship; Financial needs
    Financial stewardship, and a reader with the Family pledges designation
    (``pledges``, #3018). The last tab is in every campaign, since every
    form asks whether the Family cannot attend Mass (#3895). A tab whose
    subject is not in the campaign is left out (ui-conventions
    "Conditional fields").
    """
    modules = set(values.get("modules", ()))
    applies = {
        "family": "census" in modules,
        "members": "census" in modules or "ministry" in modules,
        "financial": "financial" in modules and pledges,
        "other": True,
    }
    return tuple(key for key in SECTIONS if applies[key])


def hub_tabs(page_url, parameters, sections, census=None):
    """The hub's ``TabSet``: Timeline, Family, the Members, then the rest.

    ``parameters`` is the address's (``request.GET``); ``sections`` are the
    ``hub_sections`` keys that apply and ``census`` the ``HubCensus`` read
    for them (None reads as no response yet). The Family tab is drawn
    whenever census applies, saying so when the Family has no census
    answers; each Member tab is named by its Member (its census fields, its
    Ministry joins and leaves, or both). Every tab is built, so none is
    unavailable. A tab's link carries nothing but ``tab``: the Timeline's
    filters are its panel's own.
    """
    census = census or HubCensus()
    tabs = [Tab("timeline", _("Timeline"), template="stewardship/timeline-panel.html")]
    if "family" in sections:
        tabs.append(Tab("family", _("Family"), template=CENSUS_PANEL))
    if "members" in sections:
        tabs += [
            Tab(member.key, member.label, template=CENSUS_PANEL)
            for member in census.members
        ]
    tabs += [
        Tab(key, label, template=template)
        for key, label, template in STREAM_TABS
        if key in sections
    ]
    return tab_set(page_url, parameters, tabs)


def hub_reads(campaign, family, census, chosen, *, principal, parish_name, scope=None):
    """The chosen tab's stream, read only while that tab is chosen.

    ``census`` is the page's ``HubCensus`` and ``chosen`` the address's
    ``tab``. Returns the extra context: ``hub_ministry`` (the chosen Member
    tab's Ministry rows, in a campaign with Ministry stewardship, each with
    its row actions, and ``hub_ministry_actions``, their worklist, #2064),
    ``hub_financial`` (``HubFinancial``) or ``hub_other`` (``HubOther``),
    each None when its tab is not the chosen one. A tab whose stream the
    reader's role may not see reads nothing (both hub roles may, today).
    ``scope`` is the answers that count now (``counted_now``; live ones when
    None): a Testing answer offers the actions a live one does (#3151).
    """
    scope = scope or ResponseScope(campaign.pk)
    values = campaign.active_configuration.values
    sections = hub_sections(
        values, pledges=allows(principal, Capability.FINANCIAL_DETAIL)
    )
    modules = set(values.get("modules", ()))
    reads = {
        "hub_ministry": None,
        "hub_ministry_actions": None,
        "hub_financial": None,
        "hub_other": None,
    }
    subject = census.subject(chosen) if chosen.startswith("member-") else None
    # A Member of a Family with no response has no requests to read; a
    # pre-census response's Members (No census answers yet) keep theirs.
    if subject and subject.mark != "unsubmitted" and "ministry" in modules:
        rows = read_member_ministry(campaign.pk, family.pk, subject.entity, scope)
        # The form did not ask about a joined Member, so only a request (an
        # earlier one, or the parish's) gives the tab its Ministry part (#3483).
        if rows or subject.mark != "joined":
            reads["hub_ministry"], reads["hub_ministry_actions"] = ministry_tab(
                campaign.pk, rows, subject.key, principal, scope
            )
    if (
        chosen == "financial"
        and "financial" in sections
        and allows(principal, Capability.FINANCIAL_DETAIL)
    ):
        financial = read_hub_financial(
            campaign, family.family_duid, parish_name=parish_name, scope=scope
        )
        reads["hub_financial"] = financial_tab(
            campaign.pk, family.family_duid, financial, principal, scope
        )
    if chosen == "other" and "other" in sections:
        other = read_hub_other(
            campaign.pk,
            family.pk,
            census.members,
            ministry="ministry" in modules,
            information=bool(values.get("additional_information"))
            and allows(principal, Capability.ADDITIONAL_FOLLOWUP),
            family_duid=family.family_duid,
            scope=scope,
            questions=questions(values),
        )
        reads["hub_other"] = other_tab(
            campaign.pk, family.family_duid, other, principal, scope
        )
    return reads


def page_context(campaign, family_id, identity, timeline, as_of, **options):
    """The page's template context; a pure function of its inputs.

    ``timeline`` is the ``timelines.Timeline``. The ``options`` are ``full``
    (the timeline and its filters: Administrators' and Staff's view),
    ``show_codes`` (the role may see Family codes; without it the code and
    Open form are left out), ``current`` and ``eligible`` (whether the
    campaign is the current one and the Family may use the Family form, for
    Open form), ``campaign_refusal`` (why the campaign refuses Open form now,
    or None), ``query``, the validated ``TimelineQuery``, ``values``, the
    timeline table's validated ``sort`` and ``size``, ``export``, the
    export form's values (``export_context``), shown only on the full view,
    ``mail_links``, whether the role may open the Mail message page its
    email lines link,
    and for the hub's tabs (``hub_tabs``) ``parameters``, the address's,
    ``sections``, the content tabs that apply (``hub_sections``),
    ``census``, the Family and Member tabs' ``HubCensus``, and the chosen
    tab's stream (``hub_reads``): ``hub_ministry``, ``hub_financial`` and
    ``hub_other``, and ``ministry`` and ``information``, whether the
    campaign has Ministry stewardship (its Member tabs list Ministry joins
    and leaves) and Additional information (the last tab shows it), and
    ``family_users``, the Family's users for an Administrator
    (``person_identity.family_user_rows``; empty for anyone else), and
    ``testing``, whether the records shown are the current rehearsal's
    Testing ones (``counted_now``, #3151), and ``answers_scope``, their
    ``drawn_answers.token``, which the page's in-place reads send back, and
    ``link_email``, Send to the Testing recipient's reasons
    (``link_email_reasons``; None where it is not offered).
    """
    full = options.get("full", False)
    query = options.get("query") or TimelineQuery()
    table = None
    if full:
        table = timeline_table(timeline.events, query, options.get("values", {}))
    available, reason = open_form(
        identity,
        current=options.get("current", True),
        eligible=options.get("eligible", True),
        campaign=options.get("campaign_refusal"),
    )
    link_email = options.get("link_email")
    page_url = reverse("admin:timeline", args=[family_id])
    census = options.get("census") or HubCensus()
    tabs = hub_tabs(
        page_url,
        options.get("parameters", {}),
        options.get("sections", ()),
        census,
    )
    filtered_out = table is not None and not table.rows and bool(timeline.events)
    mail_links = full and options.get("mail_links", False)
    return {
        "campaign": campaign,
        "identity": identity,
        "full": full,
        "timeline": timeline,
        # The hub's Last portal action (#1678), for Administrators and Staff
        # (Administrator decision, 2026-10-18).
        "last_action": timeline.last_action,
        "tabs": tabs,
        # The chosen Family or Member tab's subject (None on another tab, and
        # on the Family tab before any census answers); its panel is the only
        # one drawn.
        "hub_subject": census.subject(tabs.selected),
        "census_tabs": "family" in options.get("sections", ()),
        # Which of the other content tabs the About panel explains.
        "financial_tab": "financial" in options.get("sections", ()),
        "other_tab": "other" in options.get("sections", ()),
        "information_tab": options.get("information", False),
        "ministry_tabs": options.get("ministry", False),
        # The chosen tab's stream (``hub_reads``), None on every other tab.
        "hub_ministry": options.get("hub_ministry"),
        "hub_ministry_actions": options.get("hub_ministry_actions"),
        "hub_financial": options.get("hub_financial"),
        "hub_other": options.get("hub_other"),
        "table": table,
        "query": query,
        "kinds": KINDS,
        # Every line was filtered out, rather than none recorded yet.
        "filtered_out": filtered_out,
        # What the table draws, for its periodic re-read (#2197).
        "table_digest": lines_digest(
            table, mail_links=mail_links, filtered_out=filtered_out
        ),
        "as_of": as_of,
        "show_codes": options.get("show_codes", False),
        "open_form": available,
        "open_form_reason": reason,
        # Open form posts here (#529); the code never goes into a URL.
        "open_form_url": reverse("admin:family_open_form", args=[family_id]),
        # Send to the Testing recipient (#3235): its form's Family, and why
        # it is unavailable (None while it can be sent).
        "link_email": link_email is not None,
        "link_email_reason": link_email[identity.duid] if link_email else None,
        "family_id": family_id,
        "page_url": page_url,
        "export": options.get("export") if full else None,
        # Email lines link their Mail message page only for roles that may
        # open it (Administrators); Staff see the lines unlinked (#1774).
        "mail_links": mail_links,
        # People in this Family who are users (#1867), Administrators only.
        "family_users": options.get("family_users", ()),
        # The chosen tab's own address, which a row action's dialog redraws
        # the tab from once its decision is applied (#2064).
        "hub_tab_url": tabs.chosen.href,
        # The latest date a census Edit may give a birth or death date, as
        # on Census changes (its value editor reads it).
        "edit_today": options.get("edit_today", ""),
        # The frequencies a pledge's Edit offers, as on Pledges.
        "frequencies": [(key, FREQUENCY_LABELS[key]) for key in FREQUENCIES],
        # The page shows the current rehearsal's Testing records (#3151):
        # the notice above the tabs says so.
        "testing": options.get("testing", False),
        # The answers the page is drawn with, named in its head, which its
        # in-place reads send back (``drawn_answers``, #3151).
        "answers_scope": options.get("answers_scope", ""),
    }


def export_context(campaign_id, family_id):
    """The export form's values: its address, key and availability."""
    from uuid import uuid4

    from .export_services import admit_campaign

    try:
        admit_campaign(campaign_id, mutating=True)
        mutable = True
    except PermissionError:
        mutable = False
    return {
        "url": reverse("admin:timeline_export", args=[family_id]),
        "request_key": uuid4(),
        "mutable": mutable,
    }


def _principal(request, store, *, read_only=False):
    """A current Admin or Staff user, reloaded from policy on every call."""
    # A tab's review region check (#2174) and the table's own periodic
    # re-read (#2197) never extend the sign-in.
    principal = authenticated_admin(
        request,
        store=store,
        activity=not read_only
        and not automatic_read(request)
        and not review_live.checking(request),
        read_only=read_only,
    )
    return require(principal, Capability.CAMPAIGN_REPORT)


def _full(principal):
    """Administrators and Staff see the full timeline (#1774) and export it.

    Any other role that may open the page (none today: Ministry leaders
    hold no ``CAMPAIGN_REPORT``) would get the summary and the Last portal
    action only, and no export. The export's SQL (migration 0144, #1799)
    admits the same two roles.
    """
    return bool({"administrator", "staff"} & principal.roles)


def _audit(principal, campaign_id, family_id, outcome, *, automatic=False):
    """Record the view: who, which Family of which campaign, and how it ended.

    The subject is the Family's opaque campaign record id, as a Mail message
    view names its message (``DELIVERY_VIEWED``), so a later review can tell
    who looked at which Family; a view left unrecorded could never be filled
    in. No name, DUID, code, filter or shown value is copied. The
    Administrator confirmed recording the Family on 2026-10-05 (reports
    spec). An append takes no row locks, so it runs after the read guard
    closes. ``automatic`` marks a tab's review region check (#2174) or the
    table's own re-read (#2197) that brought changed rows in, as a report's
    automatic view is marked (#1620).
    """
    context = {"outcome": outcome}
    if automatic:
        context["automatic"] = True
    with transaction.atomic():
        system = SystemConfiguration.objects.select_related(
            "active_configuration__parish"
        ).get()
        record_action(
            Action.FAMILY_TIMELINE_VIEWED,
            actor_kind=ActorKind.PORTAL_USER,
            actor_id=principal.identity,
            subject_id=family_id,
            parish_id=system.active_configuration.parish.pk,
            campaign_id=campaign_id,
            context=context,
        )


def read_identity(family, *, codes, workgroup=None, address=False):
    """The Family's name, envelope number, Registration date, code and reach.

    The first three come from the latest ParishSoft data (two
    snapshot reads, ``snapshot_family_facts``). The code is decrypted only
    when ``codes`` (the role may see Family codes), under the key-set lock,
    so a rotation cannot change keys between the read and the decryption;
    the caller holds the read guard's transaction. ``workgroup`` is the
    campaign's configuration values, to tell whether its Reminder WorkGroup
    holds this Family now. While a rename waits for a refresh, that is the
    previous WorkGroup, whose name is the one shown (#1305). ``address``
    (the reader may see addresses, as the directory's Contact details shows
    them) adds the street: one more read, of the same snapshot's address
    record, made for no other reader (#4378).
    """
    workgroup_name = None
    if workgroup is not None:
        evidence = applied_evidence(workgroup)
        if evidence is not None and family.family_duid in evidence["family_duids"]:
            workgroup_name = evidence["name"]
    snapshot = SourceCurrent.objects.values_list("snapshot_id", flat=True).first()
    # A blank surname is a data gap, worded as the name (#1216).
    facts = snapshot_family_facts(
        snapshot, [family.family_duid], NAME_NOT_RECORDED
    ).get(family.family_duid)
    duid = family.family_duid
    lines = primary_addresses(snapshot, [duid]).get(duid, {}) if address else {}
    code = None
    if codes and family.code_ciphertext:
        rings = family_runtime()
        with key_set_lock(rings.general, rings.mac):
            code = rings.general.decrypt(
                family.code_ciphertext, context=code_context(family.pk)
            ).decode("ascii")
    return Identity(
        family.family_duid,
        facts.name if facts else None,
        facts.envelope if facts else None,
        code,
        family.email_deliverable,
        family.deliverability_reason,
        workgroup_name,
        facts.registered if facts else None,
        street(lines),
    )


@require_safe
def timeline(request, campaign_id, family_id):
    """One Family's hub: its summary and timeline, for Admin and Staff."""
    finish, handed_off = None, False
    try:
        service = runtime()
        principal = _principal(request, service.store)
        try:
            # A tab's review region check (#2174) reads the tab's own
            # address with its drawn items; the rest of the address is the
            # page's as ever.
            live = review_live.drawn(request)
            parameters = request.GET.copy()
            parameters.pop(review_live.LIVE, None)
            parameters.pop(review_live.COLUMNS, None)
            query, values = parse_query(parameters)
        except ValueError:
            return private_response("Invalid report filters.\n", status=400)
        admit_report_read(campaign_id)
        # The table's own periodic re-read (#2197) sends the digest of the
        # lines it drew; only an automatic read may, so a page the reader
        # opens is always drawn and audited.
        seen = request.headers.get(SEEN_HEADER, "") if automatic_read(request) else ""
        finalized, found, changed, unchanged = False, False, 0, False

        def finish(completed):
            """Audit completion once, after the read-only transaction closes.

            Only a view of a Family that exists in this campaign is audited,
            as a Mail message view is only once its message is found: an
            unknown id or another campaign's Family must not leave a record
            pairing the two.
            """
            nonlocal finalized
            if finalized or not found:
                return
            finalized = True
            # A check or re-read that found nothing changed showed nothing
            # (#2174, #2197).
            if completed and (unchanged or (live is not None and not changed)):
                return
            try:
                _audit(
                    principal,
                    campaign_id,
                    family_id,
                    Outcome.SUCCEEDED if completed else Outcome.FAILED,
                    automatic=live is not None or automatic_read(request),
                )
            except (DatabaseError, StorageInvariantError) as error:
                emit_failure(error, event=Event.REPORT_AUDIT_FAILED)

        def authorize(guard):
            """A role change while the page is produced ends it."""
            nonlocal principal
            fresh = _principal(request, service.store, read_only=True)
            if fresh.identity != principal.identity:
                raise PermissionError("Timeline access changed.")
            principal = fresh
            admit_report_read(campaign_id)

        def content():
            """Read the Family once under the guard and render the page.

            A tab's review region check answers the page only when one of
            its drawn items is drawn differently now, and nothing otherwise.
            The table's periodic re-read whose lines are the same as those
            it drew (``seen``) is answered empty, so nothing is swapped and
            nothing is recorded.
            """
            nonlocal found, changed, unchanged
            campaign = Campaign.objects.select_related("active_configuration").get(
                pk=campaign_id
            )
            # A Family of another campaign is refused like a missing one.
            family = FamilyCampaign.objects.get(pk=family_id, campaign_id=campaign_id)
            # Read once: the runtime mode attributes sign-ins.
            system = SystemConfiguration.objects.select_related(
                "active_configuration__parish"
            ).get()
            # The answers that count now (#3151): the current rehearsal's
            # Testing records in Testing mode, the live ones otherwise, chosen
            # once and passed to every read below, so the page never mixes
            # the two. There is no mode choice on the page. An in-place read
            # (a tab panel, the table's re-read, a row action's redraw, a
            # review check) of a page drawn with other answers is refused
            # before anything is read or audited (``drawn_answers``): its
            # answer would put this scope's records beside the other's.
            scope = counted_now(campaign_id, system.mode)
            drawn_answers.check(request, scope)
            testing = scope.mode == "testing"
            found = True
            full = _full(principal)
            codes = allows(principal, Capability.FAMILY_CODES)
            # The hub's Family and Member tabs (#1678): read on every load,
            # whichever tab is chosen, since the Member tabs' names need it.
            # The Financial tab only for the Family pledges designation
            # (#3018).
            sections = hub_sections(
                campaign.active_configuration.values,
                pledges=allows(principal, Capability.FINANCIAL_DETAIL),
            )
            census = None
            if "members" in sections:
                census = read_hub_census(
                    campaign_id, family.pk, census="family" in sections, scope=scope
                )
            # The review lines (#1774) are read only while the Timeline tab
            # is the one drawn, the tab the address chooses or falls back to.
            chosen = hub_tabs("", parameters, sections, census).selected
            # The chosen census tab's row actions (#2064): its changes as
            # Census changes reads and decorates them, read only while that
            # tab is drawn, Testing answers' too (#3151).
            if census is not None:
                census = census_tab(
                    campaign_id, family.pk, census, chosen, principal, scope
                )
            records = read_timeline(
                scope,
                family.pk,
                full=full,
                current_mode=system.mode,
                reviews=full and chosen == "timeline",
                # Back to review notes, for the streams this reader works.
                reader=principal,
            )
            # The chosen tab's other stream (slices 3 and 4), if any.
            streams = hub_reads(
                campaign,
                family,
                census or HubCensus(),
                parameters.get(TAB, ""),
                principal=principal,
                parish_name=system.active_configuration.parish.name,
                scope=scope,
            )
            # The Family's users, only for a reader who may open their
            # Timelines (#1867), and only while the Timeline tab (the only
            # panel that shows them) is chosen, as hub_reads reads the other
            # streams: one identity read and one users read.
            chosen = hub_tabs("", parameters, sections, census or HubCensus()).selected
            members = ()
            if chosen == "timeline" and allows(principal, Capability.MANAGE_USERS):
                members = family_user_rows(family.family_duid, principal.identity)
            rehearsal = one_rehearsal_reading()
            context = page_context(
                campaign,
                family.pk,
                read_identity(
                    family,
                    codes=codes,
                    workgroup=campaign.active_configuration.values,
                    address=allows(principal, Capability.FAMILY_DIRECTORY),
                ),
                records,
                database_now(),
                full=full,
                show_codes=codes,
                current=system.current_campaign_id == campaign_id,
                eligible=family.portal_eligible,
                campaign_refusal=campaign_refusal(campaign, system, rehearsal=rehearsal)
                if codes
                else None,
                # Send to the Testing recipient (#3235), for the roles of the
                # send itself; drawn on the Timeline tab only.
                link_email=link_email_reasons(
                    system, campaign, [family.family_duid], rehearsal=rehearsal
                )
                if chosen == "timeline" and allows(principal, Capability.CONFIGURE)
                else None,
                query=query,
                values=values,
                export=export_context(campaign_id, family.pk) if full else None,
                mail_links=allows(principal, Capability.BACKGROUND_WORK),
                parameters=parameters,
                sections=sections,
                census=census,
                ministry="ministry"
                in campaign.active_configuration.values.get("modules", ()),
                information=bool(
                    campaign.active_configuration.values.get("additional_information")
                ),
                family_users=members,
                edit_today=campaign_today(campaign).isoformat(),
                testing=testing,
                answers_scope=drawn_answers.token(scope),
                **streams,
            )
            if seen and seen == context["table_digest"]:
                unchanged = True
                return iter((b"",))
            page = render_to_string(
                "stewardship/timeline.html", context, request=request
            )
            if live is not None:
                changed = review_live.changed_count(page, live)
                if not changed:
                    return iter((b"",))
            return iter((page.encode(),))

        response = campaign_response(
            request,
            [campaign_id],
            authorize=authorize,
            open_content=content,
            on_close=finish,
        )
        # Admission refused before streaming (busy or closing): the Admin
        # report error page, as the other campaign reports answer.
        if response.status_code == 503 and not response.streaming:
            return report_unavailable()
        handed_off = response.status_code == 200 and response.streaming
        return response
    except drawn_answers.AnswersChanged:
        return drawn_answers.refusal()
    except (PermissionError, ObjectDoesNotExist):
        return denial()
    except (*SAFE_FAILURES, StorageInvariantError, CryptographicError):
        return report_unavailable()
    except ValueError as error:
        # The filters were validated above, so this is a shaping fault.
        emit_failure(error, event=Event.REPORT_SHAPING_FAILED)
        return report_unavailable()
    finally:
        if finish is not None and not handed_off:
            finish(False)


@require_POST
def export(request, campaign_id, family_id):
    """Queue this Family's timeline file, as the page's export form posts it.

    Administrators and Staff may export it (``_full``, #1799;
    ``create_timeline_export`` rechecks inside its lock). The form carries
    the format, the time zone and a one-time request key; anything else
    (a ``mode`` included, since #1570) is refused, and the export is of the
    records the page shows: the answers that count now (#3151). The file can
    hold the Family's live code.
    """
    from uuid import UUID

    from parishkit.stewardship.web.dates import parish_zone, unasked_zone

    from .directories import NoRehearsal
    from .export_services import ExportRequestBound
    from .export_ui import _redirect
    from .privileged_exports import privileged_export
    from .timeline_exports import create_timeline_export

    try:
        service = runtime()
        principal = _principal(request, service.store)
        if not _full(principal):
            raise role_denied_for("staff")
        parameters = request.POST.copy()
        parameters.pop("csrfmiddlewaretoken", None)
        # The browser's zone is posted unasked, so it is optional and never
        # refused: a missing or unknown one is the parish's (#1679).
        fields = {"format", "request_key"}
        if (
            request.GET
            or set(parameters) - {"browser_timezone"} != fields
            or any(len(parameters.getlist(key)) != 1 for key in parameters)
        ):
            return private_response("Invalid timeline export.\n", status=400)
        admit_report_read(campaign_id)
        # A post from a page drawn with other answers is refused, and the
        # service checks the rehearsal again in its lock (#3151).
        scope = counted_now(campaign_id)
        drawn_answers.check(request, scope)
        # The file can hold the Family's live code: a privileged action
        # (#547), so an automation session's post needs --yes and records its
        # fresh-gate event and notice here, rolled back with a refused export
        # (#2780).
        with privileged_export(request, campaign_id):
            result = create_timeline_export(
                service.store,
                principal.identity,
                campaign_id=campaign_id,
                family_id=family_id,
                mode=scope.mode,
                rehearsal=scope.rehearsal_epoch_id,
                format=parameters["format"],
                browser_timezone=unasked_zone(parameters.get("browser_timezone"), None)
                or parish_zone(),
                request_key=UUID(parameters["request_key"]),
            )
        return _redirect(result.pk)
    except ExportRequestBound:
        return private_response(
            "This export form was already used for a different export.\n", status=409
        )
    except (drawn_answers.AnswersChanged, NoRehearsal):
        return drawn_answers.refusal(export=True)
    except (PermissionError, ObjectDoesNotExist):
        return denial()
    except (*SAFE_FAILURES, StorageInvariantError):
        return report_unavailable()
    except ValueError:
        return private_response("Invalid timeline export.\n", status=400)
