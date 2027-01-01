"""The Users page (#952 slice 5): its tabs, New and Edit user, and Delete.

Who may sign in to the Admin portal is the active configuration's list of
users, each one email address with a Name and one role (admin-portal
specification, "Portal user management"). Every route here is
Administrator-only (``Capability.MANAGE_USERS``) and checks that again after
building its answer, so an Administrator demoted meanwhile is refused:

- ``users`` (``/admin/users/``) lists the users in one table sorted on the
  server, on the first of its tabs (``user_tabs``, #3146), and is where a
  reviewed change is applied (``action=confirm``).
- ``user_new`` and ``user_edit`` are one page: Email, Name and Role. Its
  Review answers with a fragment the shared review dialog shows (UX
  conventions, "Review dialog", #750): each changed value before and after,
  signed for one Apply, which posts to ``users``; once applied the page
  returns to Users. A refusal of a field's value is this page again, with
  each error at its field, which the page script marks on the form.
- ``user_delete`` answers the table's confirmation dialog: it records one
  configuration change at once, as Dates and mail schedules' Delete does.
- ``user_name_suggestions`` answers the New page's Email field in place: is
  the address valid and new, and which ParishSoft Members list it.

The second tab, Leaders to add, draws the ParishSoft Ministry leaders who
have no user yet, whose import ``users``' Apply records
(``leader_import_views``, #952 slice 6); the third, Email leaders, draws the
Email Ministry leaders table, whose review and Apply have their own route
(``leader_email_views``, #1592).

Nothing here edits configuration directly. Every change is one
``ConfigurationChangeRequest`` built by ``user_changes.plan_changes`` and
recorded through ``admin_editing.confirm_intent``, which rechecks the
session, the capability and the applied version under the work lock; the
installer activates it, and SQL repeats the last-Administrator guard and
raises the security event when someone is made an Administrator. Other
people's changes since a page was opened, or a review signed, refuse a change
only when they touch what it rests on (``user_meanwhile``, #4002). Each
recorded change also gets a ``user_change_requested`` audit event naming the
request, whose patch holds the address, Name and role; an import of
ParishSoft leaders gets ``user_leaders_import_requested`` instead, and one
``user_leader_imported`` per new user.

An Administrator never demotes or deletes their own user here (Administrator
decision, 2026-10-11): their row has no Delete, their Edit page offers only
Administrator, ``plan_changes`` refuses it at Review and Delete, and the
request's own transaction refuses it again (``_audit_change``). Without
this, the change would end the Administrator's access to its own Change
status page partway through.
"""

import logging
from uuid import UUID, uuid4

from django import forms
from django.core import signing
from django.db import DatabaseError, transaction
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django.views.decorators.http import require_http_methods, require_POST

from parishkit.config import ConfigError
from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.work_locks import read_transaction
from parishkit.stewardship.observability import (
    Event,
    debug_swallowed,
    emit_failure,
)
from parishkit.stewardship.source.snapshot_models import SourceCurrent
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web.admin_forms import AdminForm
from parishkit.stewardship.web.contracts import filters
from parishkit.stewardship.web.field_rules import EMAIL, email_input
from parishkit.stewardship.web.refusals import (
    UserFacingError,
    only_reads,
    stale_page,
    stale_typed,
    unexpected_fields,
    with_default_code,
)
from parishkit.stewardship.web.tables import paginate, table_parameters
from parishkit.stewardship.web.tabs import PARAMETER as TAB
from parishkit.stewardship.web.tabs import Tab, tab_set

from . import admin_navigation
from .admin_editing import (
    confirm,
    confirm_intent,
    editable_configuration,
    error_response,
    form_action,
    principal,
    sign_preview,
)
from .authentication import runtime
from .campaign_mail import counting_email
from .going_live import under_way
from .hosted_files import public_origin
from .leader_email_views import PREFIX as EMAIL_PREFIX
from .leader_email_views import emails_context
from .leader_import import imported_ids
from .leader_import_views import PREFIX as LEADER_PREFIX
from .leader_import_views import leaders_context
from .limiting import Counter, LimiterUnavailable
from .ministries_without_leader import asks_about_ministries
from .ministry_leaders import read_leader_list
from .ministry_views import current_catalog
from .policy import Capability
from .policy_models import PortalUser
from .policy_schema import without_invisible
from .request_patch import build_candidate
from .sessions import passive_read
from .user_changes import (
    DEFAULT_ROLE,
    MESSAGES,
    LookupLimited,
    UserRefused,
    acting_email,
    clean_email,
    high_impact,
    member_names,
    only_administrator,
    own_user_ids,
    plan_changes,
    pledges_shown,
    refuse_own_demotion,
    saved_users,
)
from .user_meanwhile import added, changed, meanwhile, missing, since
from .user_reads import USER_SORTING, applied_users, policy_identities, user_list
from .user_rows import (
    PLEDGES_ALWAYS,
    PLEDGES_HELP,
    PLEDGES_LABEL,
    PLEDGES_NOT_OFFERED,
    PLEDGES_SHOWN,
    ROLE_HELP,
    ROLE_LABELS,
)
from .users_schema import NAME_LIMIT, PLEDGES_ROLE

SALT = "stewardship-users-preview-v1"
# The users table's query-string prefix. Each other tab's table has its own
# (``leader_import_views.PREFIX``, ``leader_email_views.PREFIX``).
PREFIX = "users_"
# The tab row's id, which names each panel (``<id>-panel-<key>``), and the
# page's view: its tab and each tab's table's page, size and sort (#3146).
TABS_ID = "user-tabs"
VIEW_FIELDS = frozenset(
    {
        TAB,
        *table_parameters(PREFIX),
        *table_parameters(LEADER_PREFIX),
        *table_parameters(EMAIL_PREFIX),
    }
)
ERRORS = (
    ConfigError,
    DatabaseError,
    LimiterUnavailable,
    PermissionError,
    ValueError,
    LookupError,
    StaleRecordError,
    signing.BadSignature,
)
# New user's Name lookups the page admits for one Administrator in a minute
# (#952 review), ahead of the lookup definer's 60 an hour (migration 0053).
LOOKUP_LIMIT = 20
LOOKUP_SECONDS = 60
# Only one of these refusals concerns the change as a whole; the rest are a
# field's (``UserRefused.field``).
LAST_ADMINISTRATOR = _(
    "This is the only Administrator, so it must stay an Administrator. Make "
    "another user an Administrator first."
)
# The acting Administrator's own user, on Edit user and under the table.
OWN_ROLE = _(
    "This is your own user, so it must stay an Administrator. Another "
    "Administrator can change your role."
)
OWN_DELETE = _(
    "Your own user has no Delete: you can't delete yourself. Another Administrator can."
)
# What the Delete dialog says, and what it says of a Ministry leader: deleting
# one ends no role in ParishSoft, so the next import would add them (#4227).
# Only for one who stops leading: a leader's address is changed by a deletion
# too, and they keep their role. A report email names a user, not an address, so
# one added again isn't in it (#4302); no report email names a Ministry leader.
DELETE_BODY = _(
    "This person can no longer sign in to the Admin portal, and their open "
    "sessions end on their next request. The address can be added again later "
    "as a new user. If a report email names this person, it no longer goes to "
    "them. If you add them again, choose the new user there."
)
DELETE_LEADER_BODY = _(
    "This person can no longer sign in to the Admin portal, and their open "
    "sessions end on their next request. If they no longer lead a Ministry, end "
    "their role in ParishSoft too: otherwise Import all adds them again."
)

# What New and Edit user's reviews and the Delete dialog add while a test email
# counts for going live (#4500): the users are part of the configuration version
# that a test belongs to, so each change of a user, its Name alone too, ends that.
TEST_VOIDED = _(
    "After this change, the test email no longer counts for going live: send a new "
    "one last of all, on Preview and test email in Campaign setup."
)


class UserForm(AdminForm):
    """New and Edit user's three fields; Edit's Email is shown, not posted.

    Only shape is checked here: ``plan_changes`` decides everything else
    (a valid, new address, a usable Name, the last-Administrator guard).
    """

    # Required in the browser too, so the shared page script marks an empty
    # field as the reader leaves it; ``plan_changes`` words the server's
    # refusal. Each field is described by its reserved error line (and the
    # Name by its help line), whose ids user-entry.html draws.
    # The address's format is the shared email rule (#1577), which
    # ``clean_email`` (normalized_email) admits exactly: the browser checks
    # it as the field is left, in its reserved line, and Review's complete
    # gate says what it waits for (#1330).
    email = forms.CharField(
        label=_("Email"),
        max_length=254,
        required=False,
        widget=email_input(
            {
                "autocomplete": "off",
                "required": True,
                "aria-describedby": "id_email_error",
                "data-user-email": True,
                **EMAIL.worded(
                    MESSAGES["email_invalid"],
                    code="email_invalid",
                    empty=MESSAGES["email_required"],
                ).attrs(),
            }
        ),
    )
    name = forms.CharField(
        label=_("Name"),
        max_length=NAME_LIMIT,
        required=False,
        strip=False,
        widget=forms.TextInput(
            attrs={
                "autocomplete": "off",
                "list": "user-names",
                "required": True,
                "aria-describedby": "id_name_format id_name_help id_name_error",
                "data-user-name": True,
                "data-missing-hint": MESSAGES["name_required"],
            }
        ),
    )
    role = forms.ChoiceField(
        label=_("Role"),
        choices=[(role, ROLE_LABELS[role]) for role in reversed(ROLE_LABELS)],
        initial=DEFAULT_ROLE,
        widget=forms.RadioSelect,
    )
    # The Family pledges designation (#3018), offered only while Staff is
    # chosen (the page's data-show-when disables it otherwise, so it is not
    # sent); ``_entries`` drops it for any other role.
    pledges = forms.BooleanField(
        label=PLEDGES_LABEL,
        required=False,
        widget=forms.CheckboxInput(
            attrs={"aria-describedby": "id_pledges_help id_pledges_error"}
        ),
    )

    def __init__(self, *args, new=True, **kwargs):
        """Edit leaves Email out of the posted fields: it never changes."""
        super().__init__(*args, **kwargs)
        if not new:
            del self.fields["email"]

    def clean_email(self):
        """The typed address without invisible characters (#4330)."""
        return without_invisible(self.cleaned_data["email"])


def _users(service):
    """The applied users, and the configuration they come from.

    ``user_reads.applied_users``, named here so this page's callers (and
    their tests) reach it through one module attribute.
    """
    return applied_users(service)


def _scope(service):
    """User changes pin YAML only; they do not depend on a source refresh."""
    return editable_configuration(service), None


def _audit_change(actor):
    """``confirm_intent``'s ``attach``: refuse self-demotion, then audit it.

    First the request's own own-Administrator check (``refuse_own_demotion``
    against the request's base), which rolls the request back with a plain
    refusal. Then one event names the request, whose patch names the
    address, Name and role and whose base names what they were; the context
    counts the users the change touches, never an address (audit context
    holds no personal data). That event is ``user_change_requested``, or,
    for a reviewed import of ParishSoft leaders (signed with
    ``leader_import``), ``user_leaders_import_requested``, followed by one
    ``user_leader_imported`` per new user, whose subject is that user's
    record ID.
    """

    def attach(request, extra):
        """Check, then record the events, in the request's own transaction."""
        try:
            refuse_own_demotion(
                request.base.canonical_document["sections"]["login_rules"],
                request.patch,
                acting_email(actor.identity),
            )
        except UserRefused as refused:
            raise UserFacingError(
                refused.message, fix=_("Nothing was changed.")
            ) from None
        imported = bool((extra or {}).get("leader_import"))
        record_action(
            Action.USER_LEADERS_IMPORT_REQUESTED
            if imported
            else Action.USER_CHANGE_REQUESTED,
            actor_kind=ActorKind.PORTAL_USER,
            actor_id=actor.identity,
            subject_id=request.pk,
            context={"outcome": Outcome.SUCCEEDED, "count": len(request.patch)},
        )
        if imported:
            for identifier in imported_ids(request.patch):
                record_action(
                    Action.USER_LEADER_IMPORTED,
                    actor_kind=ActorKind.PORTAL_USER,
                    actor_id=actor.identity,
                    subject_id=identifier,
                    context={"outcome": Outcome.SUCCEEDED},
                )

    return attach


def _high_impact(request):
    """``confirm_intent``'s ``policy_change`` test for a recorded user change.

    True when the request grants, demotes or deletes an Administrator, so an
    automation session that makes it records the ``policy_change`` notice
    and incident with it (admin-automation spec, "High-impact changes";
    #2779). Read from the request's own base and patch.
    """
    return high_impact(
        request.base.canonical_document["sections"]["login_rules"], request.patch
    )


def _recheck(request, service, actor):
    """Refuse an answer whose reader lost access while it was built."""
    current = principal(
        request, service, read_only=True, capability=Capability.MANAGE_USERS
    )
    if current.identity != actor.identity:
        raise PermissionError("Users reader changed.")
    return current


def table_rows(rows, users, own_email=None):
    """Add each row's Edit and Timeline addresses and whether it may be deleted.

    The reader's own row and the only Administrator's offer no Delete
    (#563); the reason is said once under the table (the only Administrator
    is always the reader, who must be one), and the server refuses either
    deletion anyway. ``confirm_name`` is how the Delete dialog names the
    user, and ``confirm_body`` what it says of a Ministry leader, None for
    the dialog's own words (``DELETE_BODY``).
    """
    own = own_user_ids(users, own_email)
    return [
        row
        | {
            "role_label": ROLE_LABELS[row["role"]],
            "edit_url": reverse("admin:user_edit", args=[row["id"]]),
            # The row's Email opens the user's Timeline (#1866).
            "timeline_url": reverse("admin:user_timeline", args=[row["id"]]),
            "deletable": row["id"] not in own
            and not only_administrator(users, row["id"]),
            # The delete dialog names the user's address, Name and role.
            "confirm_name": _("%(email)s (%(name)s, %(role)s)")
            % {
                "email": row["email"],
                "name": row["name"],
                "role": ROLE_LABELS[row["role"]],
            },
            "confirm_body": DELETE_LEADER_BODY
            if row["role"] == "ministry_leader"
            else None,
        }
        for row in rows
    ]


def never_signed_in(rows):
    """The line on who has never signed in: Ministry leaders and Staff (#1593).

    Counted over every user, not only the shown page, from the rows the page
    already read, so the line under the table adds no query. An address with
    no Google Account is the usual reason, and Staff can be stuck there as
    leaders can (#4227). Administrators aren't counted: they read this page.
    With no leader and no Staff user at all there is no line (None).
    """
    if all(row["role"] == "administrator" for row in rows):
        return None
    waiting = [row["role"] for row in rows if not row["last_login"]]
    leaders, staff = waiting.count("ministry_leader"), waiting.count("staff")
    if leaders and staff:
        return _("%(leaders)s and %(staff)s have never signed in.") % {
            "leaders": ngettext(
                "%(count)s Ministry leader", "%(count)s Ministry leaders", leaders
            )
            % {"count": leaders},
            "staff": ngettext("%(count)s Staff user", "%(count)s Staff users", staff)
            % {"count": staff},
        }
    if leaders:
        return ngettext(
            "%(count)s Ministry leader has never signed in.",
            "%(count)s Ministry leaders have never signed in.",
            leaders,
        ) % {"count": leaders}
    if staff:
        return ngettext(
            "%(count)s Staff user has never signed in.",
            "%(count)s Staff users have never signed in.",
            staff,
        ) % {"count": staff}
    return _("Every Ministry leader and Staff user has signed in.")


def user_tabs(path, parameters, tables):
    """The page's tabs (#3146): Users (the default), Leaders to add, Email leaders.

    ``path`` is the page's own path and ``parameters`` its validated query;
    no tab carries another's view. ``tables`` is each tab's table by key, or
    None where there is none to show (the leaders could not be read, or
    there is nothing to email), whose tab then has no count rather than 0.
    """
    return tab_set(
        path,
        parameters,
        [
            Tab(
                key,
                label,
                template=template,
                count=tables[key].count if tables[key] else None,
            )
            for key, label, template in (
                ("users", _("Users"), "stewardship/users-users.html"),
                ("leaders", _("Leaders to add"), "stewardship/users-leaders.html"),
                ("emails", _("Email leaders"), "stewardship/users-emails.html"),
            )
        ],
    )


@require_http_methods(["GET", "HEAD", "POST"])
def users(request):
    """Draw the page's chosen tab, or apply a reviewed change (``action=confirm``).

    All three tabs' tables are read whichever tab is chosen, since each tab's
    label carries its table's count (#3146). The users are observed in one
    read-only snapshot and rendered after it, then the reader's access is
    rechecked and the view audited with the number of rows the chosen tab
    shows, never an address or role. The ParishSoft Ministry leaders are
    read through their definer, which audits itself
    (``leader_import_views.leaders_context``). Apply records the signed
    review (a user change, or an import of leaders) as one configuration
    change and answers with its Change status page, which the review
    dialog follows (never shown as a page) before it returns here or redraws
    this page in place.
    """
    try:
        service = runtime()
        # The page's own re-read once its leaders can be read again (#1863)
        # is passive: it never extends the sign-in, though it is audited,
        # and marked automatic. The header can only add that mark.
        automatic = request.method == "GET" and passive_read(request)
        actor = principal(
            request, service, passive=automatic, capability=Capability.MANAGE_USERS
        )
        if request.method == "POST":
            if request.GET or request.FILES:
                raise unexpected_fields(request.GET, request.FILES, allowed=())
            form_action(request.POST, preview_fields=set())
            if request.POST.get("action") != "confirm":
                # No sources: an unknown action value, not an unexpected field.
                raise unexpected_fields()
            response = confirm(
                request,
                service,
                actor,
                salt=SALT,
                current_scope=_scope,
                capability=Capability.MANAGE_USERS,
                attach=_audit_change(actor),
                policy_change=_high_impact,
                meanwhile=meanwhile,
            )
            _recheck(request, service, actor)
            response["Cache-Control"] = "no-store"
            return response
        paging = filters(request.GET, allowed=VIEW_FIELDS)
        with read_transaction():
            configuration, records = _users(service)
            rows = user_list(records, policy_identities(records))
            saved = saved_users(records)
            own = acting_email(actor.identity)
            # The chrome presents this verified observation, never a newer one.
            request._stewardship_display_configuration = configuration
            # Each address's latest leader email, read in the same snapshot.
            emails = emails_context(rows, paging, [(TAB, "emails")])
            voided = voided_test(configuration)
        table = paginate(
            table_rows(rows, saved, own),
            paging,
            prefix=PREFIX,
            carry=[(TAB, "users")],
            sorting=USER_SORTING,
        )
        leaders = leaders_context(request, paging, [(TAB, "leaders")])
        drawn = {
            "users": table,
            "leaders": leaders["leaders"],
            "emails": None if emails["emails_unavailable"] else emails["emails"],
        }
        tabs = user_tabs(request.path, paging, drawn)
        shown = drawn[tabs.selected]
        response = render(
            request,
            "stewardship/users.html",
            leaders
            | emails
            | {
                "tabs": tabs,
                "tabs_id": TABS_ID,
                "table": table,
                "base_digest": configuration.active_configuration.digest,
                "refresh_url": request.get_full_path(),
                "new_url": reverse("admin:user_new"),
                "delete_url": reverse("admin:user_delete"),
                # The leader import's review dialog applies here.
                "apply_url": reverse("admin:users"),
                # Why the reader's own row has no Delete, said whichever page
                # it is on. The reader is always an Administrator, so the
                # only Administrator, when there is one, is the reader too,
                # and the own-Administrator rule is the one that governs.
                "delete_reason": OWN_DELETE,
                "delete_body": DELETE_BODY,
                "test_voided": voided,
                "never_signed_in": never_signed_in(rows),
            },
        )
        with transaction.atomic():
            current = _recheck(request, service, actor)
            record_action(
                Action.USERS_VIEWED,
                actor_kind=ActorKind.PORTAL_USER,
                actor_id=current.identity,
                context={
                    "outcome": Outcome.SUCCEEDED,
                    "count": len(shown.rows) if shown else 0,
                }
                | ({"automatic": True} if automatic else {}),
            )
        response["Cache-Control"] = "no-store"
        return response
    except ERRORS as error:
        return error_response(error)


def recorded_identities(email):
    """The recorded Google identities of one address, in ID order."""
    return [
        {"id": str(row["id"]), "disabled": row["disabled"]}
        for row in PortalUser.objects.filter(email=email)
        .order_by("id")
        .values("id", "disabled")
    ]


def _entry_context(
    request,
    form,
    *,
    user=None,
    user_id=None,
    users,
    digest,
    identities=(),
    own_email=None,
):
    """Everything New and Edit user draw besides the form itself.

    On Edit, the lower roles are unavailable for the reader's own user and
    for the only Administrator, with the reason in a line that is always
    there (#563, no layout shift); the recorded Google identities of the
    address (``recorded_identities``) give its disabled-identity line and one
    Sign-in activity button each.
    """
    own = user_id is not None and user_id in own_user_ids(users, own_email)
    locked = own or (user_id is not None and only_administrator(users, user_id))
    identities = list(identities)
    return {
        "form": form,
        "new": user is None,
        "user": user,
        "pledges_role": PLEDGES_ROLE,
        "pledges_help": PLEDGES_HELP,
        "pledges_always": PLEDGES_ALWAYS,
        "pledges_not_offered": PLEDGES_NOT_OFFERED,
        "roles": [
            {
                "value": role,
                "label": ROLE_LABELS[role],
                "help": ROLE_HELP[role],
                "locked": locked and role != "administrator",
            }
            for role in reversed(ROLE_LABELS)
        ],
        "locked": locked,
        "locked_reason": (OWN_ROLE if own else LAST_ADMINISTRATOR) if locked else "",
        "identities": identities,
        "disabled_count": sum(row["disabled"] for row in identities),
        "base_digest": digest,
        "post_url": request.path,
        # The review dialog's Apply posts to Users, then returns there.
        "apply_url": reverse("admin:users"),
        "list_url": reverse("admin:users"),
        "names_url": reverse("admin:user_name_suggestions"),
        # Edit user links the user's Timeline (#1866).
        "timeline_url": None
        if user_id is None
        else reverse("admin:user_timeline", args=[user_id]),
    }


def _entry_page(request, context, *, status=200):
    """Render New or Edit user; a refused one gets the error summary."""
    form = context["form"]
    if status == 400:
        context = context | {
            "errors": [
                {
                    "message": message,
                    # A radio group's first choice stands for the group.
                    "field_id": None
                    if field == "__all__"
                    else f"{form[field].auto_id}_0"
                    if field == "role"
                    else form[field].auto_id,
                }
                for field, messages in form.errors.items()
                for message in messages
            ]
        }
    response = render(request, "stewardship/user-entry.html", context, status=status)
    if status == 400:
        response.stewardship_safe_error = True
        # The refusal log's code for this page's own refusal (#1444).
        with_default_code(response)
    return response


def _entries(form, user_id):
    """The change document's one entry for a valid page.

    The Family pledges designation (#3018) is sent for a Staff user only:
    the box is offered only then, and any other role drops it.
    """
    data = form.cleaned_data
    entry = {"name": data["name"], "role": data["role"]}
    entry["pledges"] = data["pledges"] and data["role"] == PLEDGES_ROLE
    if user_id is None:
        return [{"email": data["email"]} | entry]
    return [{"id": user_id} | entry]


def _refuse(form, refused):
    """Show a builder refusal at its field, or refuse the change as a whole.

    A refusal of a field's value stays on the form (the page again, marked
    at the field). Any other (an unchanged review, a guard on the change as
    a whole) is a plain refusal, which the review dialog shows (UX
    conventions, "Review dialog", #750).
    """
    if refused.field not in form.fields:
        raise UserFacingError(
            _refusal_message(refused), fix=_("Nothing was changed.")
        ) from None
    form.add_error(
        refused.field,
        forms.ValidationError(_refusal_message(refused), code=refused.code),
    )


def _refusal_message(refused):
    """A builder refusal in the page's words: the guards name the user."""
    return {
        "last_administrator": LAST_ADMINISTRATOR,
        "own_administrator": OWN_ROLE,
    }.get(refused.code, refused.message)


def review_lines(change):
    """Edit user's compact review (#1356): one line per changed field.

    Each is the field's label with its old and new value in words, which
    components/compact-review.html draws as "Field: old → new". New user's
    confirmation draws none (``change.before`` is None).
    """
    if change.before is None:
        return []
    fields = {
        "name": (_("Name"), lambda values: values["name"]),
        "role": (_("Role"), lambda values: ROLE_LABELS.get(values["role"])),
        # "Family pledges: No → Yes", or "Always" for an Administrator (#3018).
        "pledges": (
            _("Family pledges"),
            lambda values: PLEDGES_SHOWN[pledges_shown(values)],
        ),
    }
    return [
        {"label": label, "before": shown(change.before), "after": shown(change.after)}
        for key, (label, shown) in fields.items()
        if key in change.changed
    ]


def _leaders_known(configuration):
    """Whether the current ParishSoft data can say who leads a Ministry.

    It takes a current campaign with Ministries of its own and promoted data
    of the configured organization (``current_catalog``). Until then an
    address that leads nothing says nothing about the person.
    """
    document = configuration.active_configuration.canonical_document
    values = next(
        (
            row["values"]
            for row in document["sections"].get("campaigns", [])
            if row["id"] == str(configuration.current_campaign_id)
        ),
        None,
    )
    return (
        asks_about_ministries(values)
        and bool(values["ministry_duids"])
        and current_catalog(document, SourceCurrent.objects.first()) is not None
    )


def voided_test(configuration):
    """``TEST_VOIDED`` while a change of a user would void a test email, else None.

    That is while the current campaign is a Testing draft with a test that counts
    for going live, by Check's own rule (``counting_email``). Not once go-live has
    started: a user added then stops nothing. It only informs, so a failed read is
    logged and says nothing; its savepoint keeps the caller's transaction usable.
    """
    try:
        with transaction.atomic():
            campaign = configuration.current_campaign
            if (
                configuration.mode != "testing"
                or campaign is None
                or campaign.state != "draft"
                or under_way(campaign.pk)
            ):
                return None
            version = configuration.active_configuration
            return TEST_VOIDED if counting_email(version, campaign.pk) else None
    except Exception as error:  # noqa: BLE001 -- a note never stops the change
        emit_failure(
            error,
            event=Event.REPORT_SHAPING_FAILED,
            level=logging.WARNING,
            name_class=True,
        )
        return None


def _leads_none(request, email):
    """Whether the address leads none of the campaign's Ministries (#4054).

    Asks the leaders list the Ministries page's tabs show, so nothing here
    restates who leads what: an address is listed when any Member who leads a
    Ministry lists it. The list's definer records its own audit event, so call
    this outside a read-only snapshot. It only informs: a list that can't be
    read says nothing, but a refused session raises.
    """
    try:
        listed = read_leader_list(request.session.session_key)
    except DatabaseError:
        debug_swallowed("Ministry leader list unavailable for a new user")
        return False
    return all(row["email"] != email for row in listed.rows)


def _review(service, actor, configuration, changes, patch):
    """The signed review of one user change: user-review.html's context.

    That is a fragment, not a page: the New or Edit page's script shows it in
    the shared review dialog, whose Apply posts the signed preview to Users.
    """
    base = service.store.active()
    if base is None or base.digest != configuration.active_configuration.digest:
        raise StaleRecordError("The applied configuration changed.")
    # The whole resulting configuration is validated now, so a change the
    # installer would refuse is refused here, before anything is signed.
    build_candidate(base, patch, candidate_id=uuid4())
    (change,) = changes
    return {
        "change": change,
        "lines": review_lines(change),
        "sign_in_address": sign_in_address(),
        "preview": sign_preview(
            actor=actor, configuration=configuration, patch=patch, salt=SALT
        ),
    }


def sign_in_address():
    """Where to tell a new user to sign in: this portal's Home (#4330).

    Built on the deployment's configured origin, never on the request's
    host; "" while none is configured, and the dialog then names no address.
    """
    origin = public_origin().rstrip("/")
    return origin + reverse("admin:index") if origin else ""


def _entry(request, service, actor, user_id=None):
    """New user (``user_id`` None) or Edit user, GET or POST (Review).

    A POST reviews the change and answers with the review dialog's fragment
    (``_review``), whose Apply posts to Users; one refused for a field's
    value shows this page again with each error at its field (status 400),
    which the page script turns into marks on the form it already shows.
    Any other refusal (``_refuse``, an invalid resulting configuration, a
    user changed since the page was opened) is a plain refusal for the dialog.
    """
    filters(request.GET, allowed=set())
    if request.FILES:
        raise unexpected_fields(request.FILES, allowed=())
    new = user_id is None
    posted = request.POST if request.method == "POST" else None
    if posted is not None and (
        form_action(
            posted,
            preview_fields={
                "base_digest",
                "name",
                "role",
                "pledges",
                *(["email"] if new else []),
            },
        )
        != "preview"
    ):
        # No sources: an unknown action value, not an unexpected field.
        raise unexpected_fields()
    with read_transaction():
        configuration, records = _users(service)
        users = saved_users(records)
        user = None
        if not new:
            user = users.get(str(user_id))
            if user is None:
                raise missing()
        digest = configuration.active_configuration.digest
        if posted is not None:
            # First, since a user changed meanwhile may refuse a field for that
            # reason alone. The page keeps the version it was opened at, also
            # when it is drawn again for a refused value: what it holds was
            # typed then.
            digest = posted.get("base_digest")
            versions = since(digest, configuration)
            if versions is None:
                raise stale_typed()
            if not new and versions.user(user_id) is not None:
                raise changed()
        initial = (
            {"role": DEFAULT_ROLE}
            if new
            else {
                "name": user["name"],
                "role": user["role"],
                "pledges": user.get("pledges") is True,
            }
        )
        form = UserForm(posted, initial=initial, new=new)
        own = acting_email(actor.identity)
        context = _entry_context(
            request,
            form,
            user=user,
            user_id=None if new else str(user_id),
            users=users,
            digest=digest,
            identities=() if new else recorded_identities(user["email"]),
            own_email=own,
        )
        request._stewardship_display_configuration = configuration
        admin_navigation.place(request, flow="change", step="edit")
        if posted is None:
            return _entry_page(request, context)
        if not form.is_valid():
            return _entry_page(request, context, status=400)
        try:
            changes, patch = plan_changes(
                records,
                _entries(form, None if new else str(user_id)),
                own_email=own,
            )
        except UserRefused as refused:
            if refused.code == "missing":
                raise missing() from None
            _refuse(form, refused)
            return _entry_page(request, context, status=400)
        # An address that is a user now was refused at its field just above;
        # here is one that was a user since the page was opened (#4002).
        if new and (state := versions.address(changes[0].email)) is not None:
            raise added(state)
        try:
            review = _review(service, actor, configuration, changes, patch)
        except ConfigError:
            raise UserFacingError(
                MESSAGES["invalid"], fix=_("Nothing was changed.")
            ) from None
        review["test_voided"] = voided_test(configuration)
        change = review["change"]
        ask = (
            new
            and change.after["role"] == "ministry_leader"
            and _leaders_known(configuration)
        )
    # After the snapshot: reading the leaders records an audit event.
    review["leads_none"] = ask and _leads_none(request, change.email)
    return render(request, "stewardship/user-review.html", review)


def _answer(request, user_id=None):
    """New or Edit user, rechecked after it was built and never cached."""
    try:
        service = runtime()
        actor = principal(request, service, capability=Capability.MANAGE_USERS)
        response = _entry(request, service, actor, user_id)
        _recheck(request, service, actor)
        response["Cache-Control"] = "no-store"
        return response
    except ERRORS as error:
        return error_response(error)


@require_http_methods(["GET", "HEAD", "POST"])
def user_new(request):
    """New user: Email, Name (from ParishSoft when it can) and Role."""
    return _answer(request)


@require_http_methods(["GET", "HEAD", "POST"])
def user_edit(request, user_id):
    """Edit user: the New page filled in, its Email fixed."""
    return _answer(request, user_id)


def _chosen(parameters):
    """The one user a Delete names: users are deleted one at a time.

    The CSRF token is the browser's (the middleware checks it); ``pk-admin
    post`` of the row's own form sends none, since its dispatcher has no
    CSRF to pass (#2779). Every other field is required, once.
    """
    required = {"base_digest", "user_id"}
    allowed = required | {"csrfmiddlewaretoken"}
    if set(parameters) - {"csrfmiddlewaretoken"} != required or any(
        len(values) != 1 for _name, values in parameters.lists()
    ):
        raise unexpected_fields(parameters, allowed=allowed)
    try:
        return str(UUID(parameters["user_id"]))
    except ValueError:
        # No sources: the fields were allowed; a value is malformed.
        raise unexpected_fields() from None


@require_POST
def user_delete(request):
    """Delete one user in one configuration change, as the dialog confirmed.

    The change is planned and signed as a review would be, then recorded at
    once (``confirm_intent`` rechecks the session, the capability and the
    user itself under the work lock). A refusal changes nothing and is
    shown in the dialog. The answer is the change's status page, which the
    dialog follows until the change is applied.
    """
    try:
        service = runtime()
        actor = principal(request, service, capability=Capability.MANAGE_USERS)
        filters(request.GET, allowed=set())
        if request.FILES:
            raise unexpected_fields(request.FILES, allowed=())
        user_id = _chosen(request.POST)
        listing = reverse("admin:users")
        with read_transaction():
            configuration, records = _users(service)
            versions = since(request.POST["base_digest"], configuration)
            if versions is None:
                raise stale_page()
            if versions.user(user_id) == "changed":
                # The dialog named another Name or role than the user has now.
                raise changed(deleting=True)
            try:
                _changes, patch = plan_changes(
                    records,
                    [{"id": user_id, "delete": True}],
                    own_email=acting_email(actor.identity),
                )
            except UserRefused as refused:
                if refused.code == "missing":
                    raise missing() from None
                raise UserFacingError(
                    OWN_DELETE
                    if refused.code == "own_administrator"
                    else _refusal_message(refused),
                    fix=_("Nothing was deleted."),
                ) from None
            token = sign_preview(
                actor=actor, configuration=configuration, patch=patch, salt=SALT
            )
        receipt = confirm_intent(
            request,
            service,
            actor,
            token=token,
            salt=SALT,
            link=listing,
            current_scope=_scope,
            capability=Capability.MANAGE_USERS,
            attach=_audit_change(actor),
            policy_change=_high_impact,
            meanwhile=meanwhile,
        )
        admin_navigation.remember_origin(request, receipt.request_id, path=listing)
        _recheck(request, service, actor)
        return HttpResponseRedirect(
            reverse("admin:configuration_request", args=[receipt.request_id])
        )
    except ERRORS as error:
        return error_response(error)


def _lookup_delay(service, actor):
    """Count one Name lookup against the Administrator's per-minute window.

    The page's own limit, ahead of the definer's hourly one: a lookup that
    would be the ``LOOKUP_LIMIT``th within ``LOOKUP_SECONDS`` for this
    Administrator answers 429 with the seconds to wait. An unavailable
    limiter raises ``LimiterUnavailable`` (503): the lookup fails closed,
    never unlimited. Call it outside any transaction, as the limiter needs.
    """
    limiter = service.limiter
    counter = Counter(
        "admin_user_names",
        limiter.fingerprint("user_names", str(actor.identity)),
        LOOKUP_LIMIT,
        LOOKUP_SECONDS,
    )
    return limiter.counters([counter], failure=True)


def _lookup_limited(retry):
    """New user's lookup refused for now; the page asks the reader to type."""
    response = JsonResponse({"error": None, "names": []}, status=429)
    response["Retry-After"] = str(min(3600, max(1, int(retry))))
    response["Cache-Control"] = "no-store"
    return response


@only_reads()
@require_POST
def user_name_suggestions(request):
    """Check New user's Email in place, and suggest Names from ParishSoft.

    A CSRF-protected POST, so the address never appears in a URL. The answer
    is JSON: ``error``, the address's problem in the page's words (not an
    address, or already a user) or null, and ``names``, the distinct Names
    of the current ParishSoft Members that list it, best first. It saves
    nothing but the lookup's audit event, which the definer records itself
    with the count of names found, never the address. Two limits apply: the
    page's per-minute window (``_lookup_delay``) and the definer's 60 an
    hour for each Administrator; either answers 429.
    """
    try:
        service = runtime()
        actor = principal(request, service, capability=Capability.MANAGE_USERS)
        filters(request.GET, allowed=set())
        allowed = {"csrfmiddlewaretoken", "email"}
        if request.FILES or set(request.POST) != allowed:
            raise unexpected_fields(request.POST, request.FILES, allowed=allowed)
        error, names = None, []
        try:
            email = clean_email(without_invisible(request.POST["email"]))
        except UserRefused as refused:
            error = refused.message
        if error is None:
            delay = _lookup_delay(service, actor)
            if delay:
                return _lookup_limited(delay)
        try:
            with transaction.atomic():
                if error is None:
                    _configuration, records = _users(service)
                    if email in {
                        values["email"] for values in saved_users(records).values()
                    }:
                        error = MESSAGES["email_taken"]
                    else:
                        names = member_names(request.session.session_key, email)
                _recheck(request, service, actor)
        except LookupLimited:
            return _lookup_limited(LOOKUP_SECONDS)
        response = JsonResponse(
            {"error": None if error is None else str(error), "names": names}
        )
        response["Cache-Control"] = "no-store"
        return response
    except ERRORS as error:
        return error_response(error)
