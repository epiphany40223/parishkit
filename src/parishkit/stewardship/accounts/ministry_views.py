"""The Admin Ministries page: the ParishSoft Ministry catalog, read only.

Its Catalog tab lists the promoted catalog's Ministries in the shared Admin
table, with whether each is in the current campaign, and points to Campaign
settings, where a campaign's Ministries are chosen. There is no local
active/inactive override any more (#1267): every Ministry ParishSoft lists
can be chosen. Its Leaders and Leaders by Ministry tabs (#2418) list who
leads which of the campaign's Ministries, read through
``ministry_leaders``; only the chosen tab is drawn, so the Catalog never
reads a leader. This module also holds Change status, the shared
configuration request page.
"""

from dataclasses import replace

from django.core.paginator import InvalidPage
from django.db import DatabaseError, transaction
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_POST, require_safe

from parishkit.config import ConfigError
from parishkit.stewardship.campaigns import live_end_date
from parishkit.stewardship.campaigns.work_locks import read_transaction
from parishkit.stewardship.observability import current_correlation, debug_swallowed
from parishkit.stewardship.source.catalog_names import ministry_display_name
from parishkit.stewardship.source.snapshot_models import SourceCurrent
from parishkit.stewardship.source.version_models import SnapshotMinistry
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    filters,
    validation_response,
)
from parishkit.stewardship.web.part_status import (
    Part,
    current_generation,
    is_ready,
    parse_status,
    part_status,
)
from parishkit.stewardship.web.refusals import (
    Refusal,
    UserFacingError,
    UserFacingStale,
    UserFacingUnavailable,
    annotate,
    unexpected_fields,
)
from parishkit.stewardship.web.tables import Sorting, paginate, table_parameters
from parishkit.stewardship.web.tabs import Tab, tab_set

from . import admin_navigation, campaign_wizard
from .admin_editing import (
    editable_configuration,
    error_response,
)
from .admin_editing import (
    principal as admin_principal,
)
from .authentication import runtime
from .campaign_create_views import created_campaign_refresh
from .change_waits import applied_instead, follows_another, mail_wait
from .configuration_request_reads import (
    change_receipt,
    ministries_line,
    plain_text_line,
    readable_status,
)
from .content_tabs import origin_tab
from .limiting import LimiterUnavailable
from .ministries_without_leader import asks_about_ministries
from .ministry_leaders import (
    LEADER_SORTING,
    MINISTRY_SORTING,
    leader_rows,
    ministry_rows,
    read_leader_list,
)
from .policy import Capability, allows
from .role_refusal import role_denied
from .sessions import authenticated_admin, passive_read
from .user_reads import applied_users, policy_identities, user_list


def current_catalog(document, current):
    """The promoted source usable as this configuration's Ministry catalog, or None.

    One definition for every page that offers the catalog: the applied
    ParishSoft integration must name the promoted source's organization and a
    snapshot must be promoted, else there is no catalog to offer.
    """
    integration = next(
        (
            row["values"]
            for row in document["sections"].get("integrations", [])
            if row["values"]["kind"] == "parishsoft"
        ),
        None,
    )
    if (
        integration is None
        or current is None
        or current.snapshot_id is None
        or str(current.organization_id) != integration["settings"]["organization_id"]
    ):
        return None
    return current


def _state(service):
    """One coherent configuration and its catalog, from one snapshot.

    Returns the editable configuration, the promoted source current row
    (``SourceCurrent``), the catalog rows, each
    ``{"duid", "name", "included"}`` (in the current campaign), sorted by
    name, and the current campaign's settings (None without one). Without a
    promoted catalog for the configured organization the page has nothing
    to show and says so.
    """
    configuration = editable_configuration(service)
    document = configuration.active_configuration.canonical_document
    current = current_catalog(document, SourceCurrent.objects.first())
    if current is None:
        raise ConfigError("A current Ministry catalog is required.")
    records = list(
        SnapshotMinistry.objects.filter(snapshot_id=current.snapshot_id)
        .select_related("payload")
        .order_by("source_key")
    )
    campaign = next(
        (
            row["values"]
            for row in document["sections"].get("campaigns", [])
            if row["id"] == str(configuration.current_campaign_id)
        ),
        None,
    )
    selected = set(campaign["ministry_duids"]) if campaign else set()
    catalog = [
        {
            "duid": int(row.source_key),
            # Tolerates a blank, null or odd ParishSoft name (#341).
            "name": ministry_display_name(
                int(row.source_key), row.payload.payload.get("name")
            ),
            "included": int(row.source_key) in selected,
        }
        for row in records
    ]
    catalog.sort(key=lambda row: (row["name"].casefold(), row["duid"]))
    return configuration, current, catalog, campaign


def campaign_ministries_link(configuration):
    """Where the current campaign's Ministry selections change, or None.

    This page only lists the catalog, so it points Admins at the place that
    chooses a campaign's Ministries: Campaign settings' Ministry selections,
    a draft's or a live campaign's alike (#1119). Returns ``{"url", "label"}``.
    """
    if configuration.current_campaign_id is None:
        return None
    return {
        "url": reverse("admin:campaign_settings") + "#ministry-selections",
        "label": _("Campaign settings → Ministry selections"),
    }


# Every column sorts on the server over the whole catalog (read in name
# order, so equal values keep that order). Inclusion sorts "on" before
# "off". The Ministry DUID is neither shown, sorted nor searched: staff know
# a Ministry by its name (#1123).
CATALOG_SORTING = Sorting.by_column(
    {
        "name": lambda row: row["name"].casefold(),
        "included": lambda row: not row["included"],
    },
    default="name",
)
# The two leaders tables' query-string prefixes (#2418): each tab's table
# keeps its own place, and their regions' ids differ when both are drawn.
LEADERS_PREFIX = "leaders_"
BY_MINISTRY_PREFIX = "by_ministry_"
# The page's view: its tab, the Catalog's name search, and each table's
# sort and page. Anything else, such as the retired activity filter or a
# change's ``request``, is refused.
VIEW_FIELDS = frozenset(
    {
        "q",
        "tab",
        *table_parameters(),
        *table_parameters(LEADERS_PREFIX),
        *table_parameters(BY_MINISTRY_PREFIX),
    }
)
# The tab row's id, which names each panel (``<id>-panel-<key>``).
TABS_ID = "ministry-tabs"
# Each leaders tab's notice when the leaders could not be read: tried again
# a minute on, then only once newer ParishSoft data is in use (#1863). The
# follow-up re-read redraws that tab's own panel.
LEADERS_PART = Part(
    name="ministry-leaders",
    route="ministry_leaders_status",
    region=f"{TABS_ID}-panel-leaders",
    notice=gettext_lazy(
        "The ParishSoft Ministry leaders could not be read just now. They "
        "appear here by themselves once they can be read."
    ),
    notice_id="ministry-leaders-unavailable",
    notice_class="notice notice-error",
    interval=60000,
    view="tab=leaders",
)
PARTS = {
    "leaders": LEADERS_PART,
    "by-ministry": replace(
        LEADERS_PART,
        name="ministry-leaders-by-ministry",
        region=f"{TABS_ID}-panel-by-ministry",
        notice_id="ministry-coverage-unavailable",
        view="tab=by-ministry",
    ),
}


def page_people(service):
    """The page's users and their identities, as ``leader_rows`` takes them.

    Read in the same snapshot as the catalog (``_state``).
    """
    records = applied_users(service)[1]
    identities = policy_identities(records)
    return user_list(records, identities), identities


def tab_rows(chosen, listed, catalog, people):
    """A leaders tab's rows, unsorted.

    Shared by the tab and its download (``ministry_leader_exports``).
    ``listed`` is
    ``read_leader_list``'s answer; the rows are the leaders themselves
    (``leaders``) or the campaign's Ministries with theirs.
    """
    leaders = leader_rows(listed.rows, *people, no_email=listed.no_email)
    if chosen == "leaders":
        return leaders
    return ministry_rows(
        [
            {"duid": row["duid"], "name": row["name"]}
            for row in catalog
            if row["included"]
        ],
        leaders,
    )


def ministry_tabs(path, parameters):
    """The page's tabs (#2418): Catalog (the default), Leaders, Leaders by Ministry.

    ``path`` is the page's own path and ``parameters`` its validated query;
    no tab carries another tab's view.
    """
    return tab_set(
        path,
        parameters,
        [
            Tab(key, label, template=f"stewardship/ministries-{key}.html")
            for key, label in (
                ("catalog", _("Catalog")),
                ("leaders", _("Leaders")),
                ("by-ministry", _("Leaders by Ministry")),
            )
        ],
    )


def _catalog_context(selected, catalog):
    """The Catalog tab's table, searched by name, sorted and paged."""
    query = selected.get("q", "")
    if len(query) > 200:
        raise ValueError("Invalid catalog filter.")
    rows = [row for row in catalog if query.casefold() in row["name"].casefold()]
    return {
        "table": paginate(
            rows, selected, carry=(("q", query),), sorting=CATALOG_SORTING
        ),
        "query": query,
    }


def _leaders_context(request, chosen, selected, catalog, campaign, people):
    """A leaders tab's part of the context (#2418).

    With no current campaign that asks about Ministries nobody leads one,
    so nothing is read and the tab says why (``no_campaign``). Otherwise
    the leaders are read through the definer, which records its own audit
    event, so call this outside any read-only snapshot. A refused session
    raises (a ``PermissionError``), so the page fails closed; any other
    database failure shows the tab's notice instead of its table, which
    brings the leaders in by itself, as the Users page's import table does.
    An unknown sort is refused before anything is read. ``people`` is the
    page's users and their identities, as ``leader_rows`` takes them.
    """
    prefix = LEADERS_PREFIX if chosen == "leaders" else BY_MINISTRY_PREFIX
    sorting = LEADER_SORTING if chosen == "leaders" else MINISTRY_SORTING
    sorting.parse(selected, prefix)
    if not asks_about_ministries(campaign):
        return {"no_campaign": True}
    try:
        listed = read_leader_list(request.session.session_key)
    except DatabaseError:
        debug_swallowed("Ministry leader list unavailable")
        try:
            shown = current_generation()
        except DatabaseError:
            debug_swallowed("Ministry leader list generation unavailable")
            shown = 0
        return {
            "leaders_status": part_status(
                PARTS[chosen], shown=shown, retry=not passive_read(request)
            )
        }
    rows = tab_rows(chosen, listed, catalog, people)
    carry = (("tab", chosen),)
    if chosen == "leaders":
        # The line under the table counts the leaders the Users page can
        # import apart from those with no usable email, who it cannot.
        no_email = sum(1 for row in rows if row["no_email"])
        return {
            "leaders": paginate(
                rows, selected, prefix=prefix, carry=carry, sorting=sorting
            ),
            "not_users": sum(1 for row in rows if not row["user"]) - no_email,
            "no_email": no_email,
        }
    return {
        "coverage": paginate(
            rows, selected, prefix=prefix, carry=carry, sorting=sorting
        ),
        # Over every row, not only the page shown (#4054).
        "unled": sum(1 for row in rows if not row["leaders"]),
    }


@require_safe
def ministries(request):
    """Draw the Ministries page's chosen tab; this page changes nothing.

    The view (tab, search, sort and page) is validated like any other
    address. A leaders tab also needs user management (both are
    Administrator-only) and reads the users in the same snapshot as the
    catalog, then the leaders through their definer. The access recheck
    after rendering refuses a page whose Administrator lost access
    meanwhile. A leaders tab's automatic re-read, once its leaders can be
    read again, is passive: it never extends the sign-in.
    """
    try:
        service = runtime()
        automatic = passive_read(request)
        actor = admin_principal(request, service, passive=automatic)
        selected = filters(request.GET, allowed=VIEW_FIELDS)
        tabs = ministry_tabs(request.path, selected)
        leaders_tab = tabs.selected != "catalog"
        if leaders_tab and not allows(actor, Capability.MANAGE_USERS):
            # Both leaders tabs are Administrator-only: the refusal
            # ``admin_principal(..., capability=MANAGE_USERS)`` raises, without
            # reading the session a second time.
            raise role_denied(Capability.MANAGE_USERS)
        with read_transaction():
            configuration, _, catalog, campaign = _state(service)
            context = {
                "tabs": tabs,
                "tabs_id": TABS_ID,
                "campaign_link": campaign_ministries_link(configuration),
            }
            if leaders_tab:
                people = page_people(service)
                request._stewardship_display_configuration = configuration
            else:
                context |= _catalog_context(selected, catalog)
        if leaders_tab:
            context |= _leaders_context(
                request, tabs.selected, selected, catalog, campaign, people
            )
        response = render(request, "stewardship/ministries.html", context)
        fresh = authenticated_admin(request, store=service.store, read_only=True)
        if not allows(fresh, Capability.CONFIGURE) or (
            leaders_tab and not allows(fresh, Capability.MANAGE_USERS)
        ):
            raise PermissionError("Configuration access was revoked.")
        response["Cache-Control"] = "no-store"
        return response
    except (
        ConfigError,
        DatabaseError,
        LimiterUnavailable,
        PermissionError,
        ValueError,
        LookupError,
        InvalidPage,
    ) as error:
        return error_response(error)


@require_safe
def ministry_leaders_status(request):
    """A leaders tab's passive status, polled while the leaders are unreadable.

    Never reads a leader (the definer audits every read): it says only
    whether the page should re-read its tab now, as ``web.part_status``
    decides from ``shown`` and ``retry``; ``tab`` names which leaders tab
    asks, whose panel the re-read redraws. Administrators only, like the
    tabs; never audited and never extends the sign-in (#2418, #1863).
    """
    try:
        service = runtime()
        admin_principal(
            request, service, passive=True, capability=Capability.MANAGE_USERS
        )
        editable_configuration(service)
        parameters = request.GET.copy()
        tab = parameters.pop("tab", [""])
        try:
            if len(tab) != 1 or tab[0] not in PARTS:
                raise ValueError("Unknown leaders tab.")
            shown, retry = parse_status(parameters, retry=True)
        except ValueError:
            raise unexpected_fields(
                request.GET, allowed={"shown", "retry", "tab"}
            ) from None
        part = PARTS[tab[0]]
        ready = is_ready(shown, retry)
    except (
        ConfigError,
        DatabaseError,
        LimiterUnavailable,
        PermissionError,
        ValueError,
        LookupError,
    ) as error:
        return error_response(error)
    html = render_to_string(
        "stewardship/components/part-status.html",
        {"part_status": part_status(part, shown=shown, retry=retry, ready=ready)},
    )
    return HttpResponse(html, headers={"Cache-Control": "no-store"})


@require_safe
def configuration_request(request, request_id):
    """Passive status reads show Applied only for a committed activation receipt.

    The reader's own change, or another Administrator's live end-date
    change (#2874), which names who made it so a stuck one can be
    cancelled while its author is away; any other change of another
    actor is not found.
    """
    try:
        service = runtime()
        principal = admin_principal(request, service, passive=True)
        with transaction.atomic():
            receipt, author_id = change_receipt(request, service, request_id, principal)
            # Place the status under the page the change came from, when this
            # sign-in remembers it, as the last step of the edit flow (#196);
            # another Administrator's change under System logs, which links
            # to it (#2874).
            origin = admin_navigation.change_origin(
                request, request_id, others=author_id is not None
            )
            arguments, labels = dict(origin[1]) if origin else {}, {}
            if origin:
                # Name the integration a key or settings change came from.
                from .integration_views import integration_origin

                extra, labels = integration_origin(*origin)
                arguments |= extra
            query = origin and admin_navigation.change_query(request, request_id)
            admin_navigation.place(
                request,
                parent=origin[0] if origin else None,
                arguments=arguments,
                labels=labels,
                queries={origin[0]: query} if query else {},
                flow="change",
                step="apply",
            )
            # Cancel this change, for a stuck live end-date change (#2808).
            cancel, cancel_reason = live_end_date.cancel_offer(receipt)
            response = render(
                request,
                "stewardship/configuration-request.html",
                {
                    "receipt": receipt,
                    # Who made another Administrator's change (#2874).
                    "author": _author(author_id),
                    "cancel": cancel,
                    "cancel_reason": cancel_reason,
                    "cancel_limit": live_end_date.REASON_LIMIT,
                    "cancel_limit_text": f"{live_end_date.REASON_LIMIT:,}",
                    # The emails that hold the change, or the change before
                    # it, and whether this reader may settle emails and
                    # pause mail, as those pages ask (#4055).
                    "mail_wait": mail_wait(receipt, principal.identity),
                    "may_settle": allows(principal, Capability.BACKGROUND_WORK),
                    # The change applied before a refused one, and whether to
                    # keep the room of an earlier change's reason (#4103).
                    "applied_instead": applied_instead(receipt, principal.identity),
                    "follows_another": follows_another(receipt),
                    "refresh_key": created_campaign_refresh(receipt),
                    # What it did to the campaign's Ministries (#4054).
                    "ministries": ministries_line(receipt),
                    # An email's plain text it left as it was (#4400).
                    "plain_text": plain_text_line(request, receipt),
                    # The Campaign setup stepper's next page (#142).
                    "continue_step": campaign_wizard.continue_for(
                        receipt, tab=origin_tab(origin, query)
                    ),
                },
            )
            response["Cache-Control"] = "no-store"
            return response
    except (
        ConfigError,
        DatabaseError,
        LimiterUnavailable,
        PermissionError,
        ValueError,
        LookupError,
    ) as error:
        return error_response(error)


def _author(author_id):
    """The ``Actor`` who made another Administrator's change, else None.

    None for the reader's own change (``author_id`` None). An account the
    portal no longer has is named with the shared "former" wording.
    """
    if author_id is None:
        return None
    from .actor_names import actor_names, actor_of

    return actor_of(actor_names([author_id]), author_id)


# The dialog's reason field, which a refused reason is marked at (#2808).
CANCEL_REASON_FIELD = "change-cancel-reason"
# Change status's plain words for a cancellation the change no longer allows:
# it applied, the installer refused it, its base changed, or another
# cancellation was journaled since the page was drawn.
CANCEL_STALE = gettext_lazy(
    "This change can no longer be cancelled: since this page was drawn, it "
    "applied, was refused, or another cancellation was recorded."
)


@require_POST
def configuration_request_cancel(request, request_id):
    """Change status's Cancel this change for a stuck live end-date change (#2808).

    The confirmation dialog's form posts the change's own ``request`` id
    (binding the post to the change the page showed) and the required
    ``reason``. Its hidden field is not named ``action``, which would hide
    the form's own ``action`` address from the page script.

    Admits the current Administrator as any Admin post does (recording
    activity), finds the change as Change status does (the reader's own,
    or another Administrator's live end-date change, #2874), and runs the
    shared cancellation
    (``live_end_date.cancel_end_edit``, which the retired ``config request
    cancel`` command shared, #2780): its checks, abort journal and
    ``campaign_end_date_cancelled`` event, both attributed to the reader;
    the event's subject, the request, keeps its author, whom its context
    names as ``author_id`` (#2919). A recorded
    cancellation, or the same Administrator's repeat of it, redirects to
    Change status, which the dialog redraws its status region from. Each
    refusal is said in plain words: a reason that is blank or too long at
    the dialog's field, a change not started yet (which the page never
    offers) or one the cancellation no longer allows (including one another
    Administrator already cancelled, whatever the reason) as a stale page
    (409), one whose candidate was never
    prepared with the installer's explanation (400), and one that is not a
    live end-date change as not available (409).
    """
    try:
        service = runtime()
        actor = admin_principal(request, service)
        allowed = {"csrfmiddlewaretoken", "request", "reason"}
        if (
            set(request.POST) - allowed
            or request.POST.getlist("request") != [str(request_id)]
            or len(request.POST.getlist("reason")) != 1
        ):
            raise unexpected_fields(request.POST, allowed=allowed)
        try:
            reason = live_end_date.cancel_reason(request.POST["reason"])
        except ValueError:
            return _cancel_reason_refused()
        # The change Change status shows: the reader's own, or another
        # Administrator's live end-date change, whose author may be away
        # (#2874); any other, or an unknown one, is not found, as Change
        # status answers it. A change not started yet is offered no Cancel
        # (the installer applies or refuses it within seconds), so a post
        # naming one comes from a stale page.
        status, _author_id = readable_status(request_id, actor.identity)
        if status.state == "staged":
            raise StaleRecordError("The change has not started.")
        live_end_date.cancel_end_edit(
            request_id,
            reason=reason,
            actor_id=actor.identity,
            correlation_id=current_correlation(),
        )
    except live_end_date.NoEndChange:
        return error_response(
            UserFacingUnavailable(
                _("Only a live campaign's end-date change can be cancelled here.")
            )
        )
    except live_end_date.Unprepared:
        return error_response(UserFacingError(live_end_date.UNPREPARED_MESSAGE))
    except StaleRecordError:
        return error_response(
            UserFacingStale(
                CANCEL_STALE,
                fix=_("Reload the page to see its status."),
                reason="stale_page",
            )
        )
    except (
        ConfigError,
        DatabaseError,
        LimiterUnavailable,
        PermissionError,
        ValueError,
        LookupError,
    ) as error:
        return error_response(error)
    return HttpResponseRedirect(
        reverse("admin:configuration_request", args=[request_id]) + "#change-status"
    )


def _cancel_reason_refused():
    """The 400 that marks the dialog's reason field: blank or too long."""
    message = _("Give a reason of at most %(limit)s characters.") % {
        "limit": f"{live_end_date.REASON_LIMIT:,}"
    }
    error = UserFacingError(message)
    response = validation_response(
        [FieldError(ErrorCode.INVALID, CANCEL_REASON_FIELD)],
        refusal=Refusal(message),
    )
    return annotate(response, error)
