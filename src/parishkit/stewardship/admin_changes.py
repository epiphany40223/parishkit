"""Schedule change logic the pages share, and the change commands' admission.

The ``schedule preview``, ``schedule confirm`` and ``config request
cancel`` commands were retired by #2780 in favour of ``pk-admin
get``/``post`` on Dates and mail schedules and Change status. What stays:

- ``review_change``, the Dates and mail schedules page's review of one
  change document (``{"window": {...}, "schedules": [...]}``, a saved
  schedule named by ``id`` keeping every field the document leaves out),
  which Send to the rest (#2546, ``family_send_rest_commands``) reviews
  through, with ``form_data`` binding such a document to the page's forms
  (also New and Edit scheduled email's and Campaign settings' live
  end-date check) and ``checked_rule``, a repeat rule's check (#1808);
- ``InvalidChange``, ``FieldProblem`` and the admission helpers
  (``_admit_change``, ``_ended_or_raise``) the remaining per-page commands
  share until #2780 retires them.
"""

from datetime import date

from django.http import QueryDict

from .admin_reads import NotAvailable, _recheck
from .campaigns.recurrence import RULE_ERRORS, canonical_rule, expand

# The page's limit: a signed preview of at most 256,000 characters.
TOKEN_LIMIT = 256_000
# The window's members. The overlap acknowledgement was retired (#2293):
# a commitment period must start after the campaign ends. As with
# ``weekday`` (#2102), a document may still carry it (true, false or null),
# so a script written for the old member keeps working; it is ignored.
WINDOW_FIELDS = ("timezone", "start_date", "end_date")
ROW_FIELDS = ("kind", "date", "time", "weekday", "template_version")
# The members the page's form posts. ``weekday`` belonged to the retired
# weekly digests and is no longer a form field (#2102): a document may still
# carry it as null, and a weekday is refused before anything is posted
# (``weekday_problems``).
FORM_FIELDS = tuple(name for name in ROW_FIELDS if name != "weekday")
NO_WEEKDAY = "No schedule is sent on a day of the week; leave weekday null."
# The most reminders one repeat adds, as on New scheduled email
# (schedule_entry_views.REPEAT_LIMIT).
REPEAT_LIMIT = 30
# The internal key naming an added entry in field errors: ``new<n>``, or
# ``new<n>.<date>`` for one date of a repeat.
LABEL = "_label"


class FieldProblem(dict):
    """One problem in an error's ``fields``, with what the refusal log may keep.

    In the error document it is the plain ``{"field", "code", "message"}``
    dict. The refusal log (#1403; admin-automation spec, Refusal entry)
    records a problem's field name only from one of these, and only its
    ``logged`` name: a server-owned name in the identifier shape, such as
    ``window-start_date`` or ``schedules-time``, never a key or id the
    caller sent. ``unexpected`` marks a problem about a key or id the caller
    sent that the command does not have; the log counts those
    (``unexpected_fields``) and never names them. A plain dict problem
    gives the log only its code.
    """

    def __init__(self, problem, *, logged=None, unexpected=False):
        """Keep the document's problem and the refusal log's view of it."""
        super().__init__(problem)
        self.logged = logged
        self.unexpected = unexpected


def unexpected_problem(field, message):
    """An ``invalid`` problem about a key or id the caller sent that the
    command does not have; the refusal log counts it and never names it."""
    return FieldProblem(
        {"field": field, "code": "invalid", "message": message}, unexpected=True
    )


class InvalidChange(ValueError):
    """The change is not valid; nothing changed (``invalid``, exit 1).

    ``fields`` lists each problem as ``{"field", "code", "message"}``:
    ``code`` is the closed ``web.contracts.ErrorCode`` value (``required``
    or ``invalid``); the field is
    ``window.<name>``, ``schedules.<id>.<name>`` for a saved schedule,
    ``schedules.new<n>.<name>`` for the n-th added one (from 0), or
    ``window``/``schedules`` for a problem between fields; the message is the
    page's own.
    """

    def __init__(self, fields):
        """Keep the field problems the error document lists."""
        super().__init__("The change is not valid.")
        self.fields = fields


class RuleRefused(ValueError):
    """A repeat rule ``checked_rule`` refuses, with why (#1808).

    ``reason`` is ``expand``'s error key for a rule it refuses
    (``RULE_ERRORS``), ``"missing"`` for a month the rule skips for want of
    its day (``months``, as ``YYYY-MM``), or ``"count"`` for a rule giving
    no dates or more than REPEAT_LIMIT (``count``). The message is the
    command line's; Edit scheduled email words each reason itself.
    """

    def __init__(self, message, reason, *, months=(), count=0):
        """Keep the command line's message and the reason's details."""
        super().__init__(message)
        self.reason = reason
        self.months = tuple(months)
        self.count = count


def checked_rule(value):
    """A repeat rule's canonical form and dates, or ``RuleRefused``.

    The rule must be valid in every member (``canonical_rule`` admits no
    stray types), skip no month for want of its day, and give from one to
    REPEAT_LIMIT dates. The command line's repeat and series entries and
    Edit scheduled email's Change the repeat (#1808) all check a rule here,
    so they cannot differ.
    """
    rule = canonical_rule(value)
    if rule is None:
        # canonical_rule refuses exactly the rules expand names an error for.
        error = expand(value)["error"]
        raise RuleRefused(RULE_ERRORS[error], error)
    expanded = expand(rule)
    if expanded["missing"]:
        months = ", ".join(
            date.fromisoformat(f"{month}-01").strftime("%B %Y")
            for month in expanded["missing"]
        )
        raise RuleRefused(
            f"The repeat's day of the month is not in {months}; choose a day "
            "every month in the range has, or a shorter range.",
            "missing",
            months=expanded["missing"],
        )
    dates = expanded["dates"]
    if not 1 <= len(dates) <= REPEAT_LIMIT:
        raise RuleRefused(
            f"A repeat adds from 1 to {REPEAT_LIMIT} reminders; this one gives "
            f"{len(dates)} dates.",
            "count",
            count=len(dates),
        )
    return rule, dates


def _text(value):
    """A value as the browser posts it: empty for None."""
    return "" if value is None else str(value)


def _window_initial(campaign):
    """The window's current values, as the page's form starts with them."""
    return {name: campaign[name] for name in WINDOW_FIELDS}


def form_data(changes, previous, campaign, *, editable, base_digest, end_only=False):
    """The page's posted form for this change document.

    ``previous`` is the campaign's saved schedule records and ``campaign``
    its applied values. Saved schedules are posted in the page's order
    (``schedule_order``), each with its own id, then the added ones, so the
    page's forms read exactly what a browser would have posted. A window
    change while the dates may not change is refused as the page refuses one
    (``StaleRecordError``); values equal to the current ones are no change.
    ``end_only`` (a live campaign, #912) admits a change to the end date
    alone.
    Returns ``(data, identifiers)``, the latter naming each form row for
    field errors.
    """
    from .accounts.schedule_forms import schedule_order
    from .storage import StaleRecordError

    rows = sorted(previous, key=schedule_order)
    saved = {row["id"] for row in rows}
    named = {entry["id"]: entry for entry in changes["schedules"] if "id" in entry}
    if set(named) - saved:
        raise InvalidChange(
            [
                unexpected_problem(
                    f"schedules.{identifier}",
                    "No saved schedule of this campaign has this id.",
                )
                for identifier in sorted(set(named) - saved)
            ]
        )
    added = [entry for entry in changes["schedules"] if "id" not in entry]
    weekday_problems(named, added)
    data = QueryDict(mutable=True)
    data["action"] = "preview"
    data["base_digest"] = base_digest
    data["schedules-TOTAL_FORMS"] = str(len(rows) + len(added))
    data["schedules-INITIAL_FORMS"] = str(len(rows))
    identifiers = []
    for index, row in enumerate(rows):
        entry = named.get(row["id"], {})
        values = row["values"] | {
            name: entry[name] for name in ROW_FIELDS if name in entry
        }
        data[f"schedules-{index}-id"] = row["id"]
        for name in FORM_FIELDS:
            data[f"schedules-{index}-{name}"] = _text(values.get(name))
        if entry.get("delete"):
            data[f"schedules-{index}-DELETE"] = "on"
        identifiers.append(row["id"])
    for offset, entry in enumerate(added):
        index = len(rows) + offset
        for name in FORM_FIELDS:
            data[f"schedules-{index}-{name}"] = _text(entry.get(name))
        # An added entry is numbered here unless it carries its own label.
        identifiers.append(entry.get(LABEL, f"new{offset}"))
    initial = _window_initial(campaign)
    window = initial | changes["window"]
    if not editable:
        changed = {name for name in window if window[name] != initial.get(name)}
        # A live campaign's end date alone may still change (#912).
        if changed - ({"end_date"} if end_only else set()):
            raise StaleRecordError("Campaign dates are structurally locked.")
        if end_only:
            # The page posts its one open window field, changed or not.
            data["window-end_date"] = window["end_date"]
        return data, identifiers
    for name in WINDOW_FIELDS:
        data[f"window-{name}"] = window[name]
    return data, identifiers


def weekday_problems(named, added):
    """Refuse a document that gives any schedule a weekday (``invalid``).

    ``named`` maps a saved schedule's id to its entry and ``added`` lists the
    added entries. The form had a weekday field, refused for Family mail,
    until #2102 removed it with the weekly digests, so each such entry is
    still one field problem at ``schedules.<id or label>.weekday``, as the
    form reported it.
    """
    labelled = [*named.items()] + [
        (entry.get(LABEL, f"new{offset}"), entry) for offset, entry in enumerate(added)
    ]
    problems = [
        FieldProblem(
            {
                "field": f"schedules.{identifier}.weekday",
                "code": "invalid",
                "message": NO_WEEKDAY,
            },
            logged="schedules-weekday",
        )
        for identifier, entry in labelled
        if entry.get("weekday") is not None
    ]
    if problems:
        raise InvalidChange(problems)


def _problem(field, item, logged=None):
    """One field problem: the closed error code and the page's message.

    Django's ``required`` is ``ErrorCode.REQUIRED``; every other form
    error is ``ErrorCode.INVALID``. ``logged`` is the server-owned name the
    refusal log may record for it (see ``FieldProblem``), if any.
    """
    from .web.contracts import ErrorCode

    code = ErrorCode.REQUIRED if item["code"] == "required" else ErrorCode.INVALID
    return FieldProblem(
        {"field": field, "code": code.value, "message": str(item["message"])},
        logged=logged,
    )


def form_problems(prefix, errors, logged):
    """Each problem of one form's ``errors``, at ``prefix.<name>`` (or
    ``prefix`` for the form as a whole), one per message.

    ``logged`` is the server-owned name the refusal log records in place of
    ``prefix``, which may hold a row's id: the field's name is the form's
    own, so ``logged-<name>`` names it without the id.
    """
    return [
        _problem(
            prefix if name == "__all__" else f"{prefix}.{name}",
            item,
            logged if name == "__all__" else f"{logged}-{name}",
        )
        for name, messages in errors.get_json_data().items()
        for item in messages
    ]


def field_errors(window, schedules, identifiers):
    """Every problem the page's forms found, with the page's messages."""
    # A schedule row's identifier is its id or the change's own label, so
    # the refusal log names its fields as "schedules-<name>" without it.
    problems = form_problems("window", window.errors, "window")
    for index, form in enumerate(schedules.forms):
        problems += form_problems(
            f"schedules.{identifiers[index]}", form.errors, "schedules"
        )
    problems.extend(
        _problem("schedules", item, "schedules")
        for item in schedules.non_form_errors().get_json_data()
    )
    return problems


def _admit_change(caller, service, *, read_only=False, capability=None):
    """The page's admission of a change, recording activity as its post does.

    A session that ended since the command was admitted is exit 5
    (``session_ended``), not the page's signed-out refusal. ``read_only``
    checks the same capability but renews nothing: a prompting command runs
    it before any lookup or prompt (#1339, #1341), so a session whose user
    lacks the capability is ``denied`` before anything is read, and the
    action admits again as its post does. ``capability`` is the one the
    command's page needs (``CONFIGURE``, an Administrator's, by default).
    """
    from .accounts.admin_editing import principal
    from .accounts.automation_sessions import SessionUnusable
    from .accounts.policy import Capability
    from .accounts.sessions import authenticated_admin

    try:
        return principal(
            caller,
            service,
            read_only=read_only,
            capability=capability or Capability.CONFIGURE,
        )
    except PermissionError:
        if authenticated_admin(caller, store=service.store, read_only=True) is None:
            raise SessionUnusable("session_ended") from None
        raise


def _ended_or_raise(caller, service, actor, error):
    """Re-raise a refusal, as exit 5 when the session ended meanwhile."""
    from .accounts.policy import Capability

    _recheck(caller, service.store, actor, Capability.CONFIGURE)
    raise error


def review_change(service, actor, target, parsed, *, expected_version):
    """The Dates and mail schedules page's review of one change document.

    ``parsed`` is the change for campaign ``target`` (``window``,
    ``schedules`` and the reminder ``series`` it remembers), made against
    the applied configuration ``expected_version``. Runs in the caller's
    work transaction: finds the campaign as the page does (an unknown
    campaign is ``not_available``; one not current, or held by background
    work, ``stale_version``), binds the change to the page's forms and
    returns ``build_preview``'s review, whose ``preview`` is the signed
    intent the page's confirmation takes (None while work blocks it). Forms
    that refuse the change raise ``InvalidChange`` with their problems.
    Send to the rest (#2546, ``family_send_rest_commands``) reviews through
    this.
    """
    from .accounts.content_views import _records
    from .accounts.schedule_changes import build_preview, preview_salt
    from .accounts.schedule_forms import Schedules, ScheduleWindow, schedule_action
    from .accounts.schedule_reads import (
        campaign_schedules,
        live_end_at,
        schedule_state,
    )

    try:
        state, campaign, editable = schedule_state(service, target)
    except KeyError:
        raise
    except LookupError:
        raise NotAvailable("No such campaign.") from None
    previous = campaign.active_configuration.values
    saved = campaign_schedules(state[0], target)
    # A live campaign's end date alone may still change (#912).
    live_at = None if editable else live_end_at(state, campaign)
    data, identifiers = form_data(
        parsed,
        saved,
        previous,
        editable=editable,
        base_digest=expected_version,
        end_only=live_at is not None,
    )
    window = ScheduleWindow(
        data,
        prefix="window",
        previous=previous,
        editable=editable,
        live_at=live_at,
    )
    schedule_action(data, window_fields=window.open_fields)
    schedules = Schedules(
        data,
        prefix="schedules",
        templates=_records(state[0], target),
        campaign_id=target,
        campaign=previous,
        previous=saved,
    )
    context = build_preview(
        service,
        actor,
        state,
        campaign,
        window,
        schedules,
        base_digest=expected_version,
        salt=preview_salt(target),
        series=parsed["series"],
        series_changes=[],
    )
    if context is None:
        raise InvalidChange(field_errors(window, schedules, identifiers))
    return context
