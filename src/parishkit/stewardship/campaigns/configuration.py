"""Strict campaign/schedule configuration v3, independent of runtime lifecycle.

References are opaque version identities, not uploaded content or provider IDs
validated for existence. Readiness later resolves those references against the
source/content services. Drafts may omit financial periods and schedules while
being edited; a supplied financial period must nevertheless be internally valid.
"""

from datetime import date, datetime, time

from django.utils.text import slugify

from parishkit.stewardship.schema_primitives import (
    invalid,
    text,
    timezone_names,
    typed,
)
from parishkit.stewardship.web.content import validate_share_label

from .domain import EnabledModules
from .family_pages import BOXES as FAMILY_BOXES
from .family_pages import KEY as FAMILY_PAGES
from .family_pages import keeps_ids, validate_boxes
from .family_pages import validate as validate_family_pages
from .family_questions import KEY as FAMILY_QUESTIONS
from .family_questions import keeps_ids as keeps_question_ids
from .family_questions import validate as validate_questions
from .intervals import campaign_interval, financial_period_end, resolve_local

SCHEMA = "campaign-foundation-v3"
SECTIONS = frozenset({"campaigns", "schedules"})


def _date(value):
    """Require canonical date-only ISO serialization, including no basic ISO form."""
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value or parsed == date.max:
            invalid()
        return parsed
    except (TypeError, ValueError):
        invalid()


def _duids(values):
    """Require deterministic sets of positive source IDs without bool/int aliasing."""
    if (
        type(values) is not list
        or any(type(item) is not int or not 1 <= item <= 2**63 - 1 for item in values)
        or values != sorted(set(values))
    ):
        invalid()


# A share option's optional short label (#1569): what Admin tables and
# charts show instead of the full label. Plain text, so no placeholder
# braces; stored only when set.
SHORT_LABEL = "short_label"
SHORT_LABEL_LIMIT = 12


def validate_short_label(value):
    """Refuse a short label that is not bounded plain visible text.

    Raises ``ValueError``. Braces are refused outright: the short label is
    never rendered as a template, so a placeholder would show literally.
    """
    try:
        text(value, SHORT_LABEL_LIMIT)
    except ValueError:
        raise ValueError("A bounded short label is required.") from None
    if "{" in value or "}" in value:
        raise ValueError("A short label is plain text.")
    return value


def short_label_key(value):
    """The form two short labels are compared in: trimmed, case ignored.

    Upper then lower case is Unicode's full case mapping, which JavaScript's
    toUpperCase and toLowerCase also apply, so the Share options page's live
    check (ui-v1.js data-distinct) finds exactly the duplicates the server
    refuses; "Straße" and "STRASSE" are one label. (``casefold`` differs from
    it only for rare letters, such as the dotless i, and has no JavaScript
    equivalent.)
    """
    return value.strip().upper().lower()


def without_short_labels(options):
    """Share options with every short label left out (#1569).

    The short label is Admin-only wording: the Family form's digest, and the
    lock on a live campaign's structure, compare options in this form, so
    a short label alone never makes a Family form stale and stays editable
    on a live campaign. Anything that is not a list of objects is returned
    as it is, for the caller's own validation to refuse.
    """
    if type(options) is not list:
        return options
    return [
        {key: value for key, value in option.items() if key != SHORT_LABEL}
        if type(option) is dict
        else option
        for option in options
    ]


def _options(options, *, short_labels=False):
    """Validate an ordered option list (share methods or talents) by identity.

    Only share methods (``short_labels``) may carry a short label, each
    distinct from the others ignoring case.
    """
    if type(options) is not list or len(options) > 100:
        invalid()
    seen = set()
    shorts = set()
    for option in options:
        if type(option) is not dict or not (
            set(option) == OPTION_KEYS
            or (short_labels and set(option) == OPTION_KEYS | {SHORT_LABEL})
        ):
            invalid()
        if SHORT_LABEL in option:
            try:
                validate_short_label(option[SHORT_LABEL])
            except ValueError:
                invalid()
            key = short_label_key(option[SHORT_LABEL])
            if key in shorts:
                invalid()
            shorts.add(key)
        typed(option["id"], "uuid")
        text(option["label"], 1024)
        try:
            validate_share_label(option["label"])
        except ValueError:
            invalid()
        if option["id"] in seen or type(option["free_text"]) is not bool:
            invalid()
        seen.add(option["id"])


# Campaign artwork (#248): the optional theme banner and one icon per Family
# page, and the Family emails that should not show the banner.
ARTWORK_SLOTS = ("banner", "welcome", "member", "financial", "closing")
BANNER_EMAILS = ("initial", "reminder", "confirmation")


# The campaign's Reminder WorkGroup (#861): Families in this ParishSoft Family
# WorkGroup get no Reminders. ParishSoft names are free text; this bound only
# keeps the stored value sane. The key is absent, never empty, when unset.
REMINDER_WORKGROUP = "reminder_workgroup"
WORKGROUP_NAME_LIMIT = 200
# What staff see for that setting (#1061): its Admin page title, menu entry,
# breadcrumb, URL, send counts, System health notice and
# Timeline wording all derive from this one name, so renaming it is a
# one-line change here (the specs and guides quote it and need the same
# edit). The stored key above and the log event code stay as they are. The
# Administrator chose the name on 2026-10-11.
REMINDER_WORKGROUP_NAME = "No-reminders WorkGroup"
# The page's URL segment, e.g. "no-reminders-workgroup". The command line's
# ``workgroup`` commands do not derive from it.
REMINDER_WORKGROUP_SLUG = slugify(REMINDER_WORKGROUP_NAME)

# The campaign's Ministry leader roles (#922): people holding any of these
# ParishSoft Ministry role names in a Ministry lead it. The key is optional;
# an absent one means the default, which only SQL's
# stewardship_ministry_leader_roles_v1 writes down (read it through
# campaigns.leader_roles). A present value is a non-empty list of distinct
# names, compared as SQL compares them: ASCII case-insensitively.
MINISTRY_LEADER_ROLES = "ministry_leader_roles"
LEADER_ROLE_LIMIT = 50
ROLE_NAME_LIMIT = 200
# The campaign's Ministry roles that do NOT count as active (#3369): a
# membership with such a role leaves its Member out of the Ministry. The key
# is optional; absent or empty, every role counts. Each entry is a ParishSoft
# role name, compared as the leader roles are, or null for a membership with
# no role, so that choice never meets a real role of any name. The one rule
# that reads it is campaigns.active_roles in Python and
# stewardship_ministry_role_counts_v1 in SQL.
MINISTRY_INACTIVE_ROLES = "ministry_inactive_roles"
INACTIVE_ROLE_LIMIT = 200


def leader_role_label(name):
    """A role label with each run of Unicode whitespace as one space, trimmed.

    ``str.split()`` splits on exactly the characters ``str.isspace()``
    accepts, the no-break space included; SQL's
    stewardship_ministry_leader_role_key_v1 collapses the same set.
    """
    return " ".join(name.split())


def leader_role_key(name):
    """The form SQL compares a role name in (#922).

    Whitespace collapsed as ``leader_role_label`` does, then ASCII letters
    lowercased, otherwise exact: the same rule as SQL's
    stewardship_ministry_leader_role_key_v1, which never applies
    locale-dependent or Unicode case folding either.
    """
    return leader_role_label(name).translate(
        str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
    )


def ministry_role_key(name):
    """The form a membership's role, or a saved inactive role, is compared in.

    ``leader_role_key`` of a name; None for no role (#3369): null, a missing
    field, anything but text, "" and whitespace alone. The same rule as SQL's
    stewardship_ministry_role_key_v1.
    """
    return (leader_role_key(name) or None) if type(name) is str else None


def _inactive_roles(names, leaders):
    """Validate a present ``ministry_inactive_roles`` value (#3369).

    Distinct trimmed names and at most one null (no role given). None may be
    one of ``leaders``, the campaign's own ``ministry_leader_roles``, since a
    leader role always counts. The default leader roles are written down in SQL
    alone, so ``campaigns.admission`` and the configuration pointer's trigger
    check a campaign without a list of its own.
    """
    if type(names) is not list or len(names) > INACTIVE_ROLE_LIMIT:
        invalid()
    for name in names:
        if name is not None:
            text(name, ROLE_NAME_LIMIT)
    keys = {ministry_role_key(name) for name in names}
    if len(keys) != len(names) or keys & {leader_role_key(name) for name in leaders}:
        invalid()


def _leader_roles(names):
    """Validate a present ``ministry_leader_roles`` value.

    One to LEADER_ROLE_LIMIT trimmed names, none repeated even in another
    case, since SQL would treat such a repeat as the same role.
    """
    if type(names) is not list or not 1 <= len(names) <= LEADER_ROLE_LIMIT:
        invalid()
    for name in names:
        text(name, ROLE_NAME_LIMIT)
    if len({leader_role_key(name) for name in names}) != len(names):
        invalid()


def _artwork(artwork):
    """Validate the optional ``artwork`` value; it is absent rather than empty.

    ``images`` maps slots to branding asset UUIDs; ``hide_banner`` lists, in
    canonical order, the Family emails that skip the banner (all show it by
    default). Each part is absent, never empty, so "no artwork" has one form.
    """
    if type(artwork) is not dict or not artwork:
        invalid()
    if set(artwork) - ARTWORK_KEYS:
        invalid()
    images = artwork.get("images", {"banner": None})
    if type(images) is not dict or not images or not set(images) <= set(ARTWORK_SLOTS):
        invalid()
    if "images" in artwork:
        for reference in images.values():
            typed(reference, "uuid")
    if "hide_banner" in artwork:
        hidden = artwork["hide_banner"]
        if (
            type(hidden) is not list
            or not hidden
            or hidden != [slot for slot in BANNER_EMAILS if slot in hidden]
        ):
            invalid()


def commitment_start(values):
    """The first day of a campaign's commitment period, or None without one.

    The commitment period (data spec, "Commitment period", #2293) is the
    one period pledges and Ministry requests apply to. It is still stored
    as the ``financial`` period, so it exists only while Financial
    stewardship is enabled. The database reads the same value
    (``stewardship_ministry_roster_date_v1``, frozen migration 0189).
    """
    financial = values.get("financial")
    return date.fromisoformat(financial["start"]) if financial else None


# Every key of a campaign's values and of one Family mailing's schedule. The
# campaign setup file (accounts/campaign_setup_file.py) decides about each one,
# so a key added here fails its test until somebody has.
CAMPAIGN_KEYS = frozenset(
    {
        "name",
        "year_label",
        "timezone",
        "start_date",
        "end_date",
        "modules",
        "ministry_duids",
        "financial",
        "share_options",
        "content_versions",
        "additional_information",
    }
)
FINANCIAL_KEYS = frozenset(
    {
        "start",
        "end",
        "comparison_start",
        "comparison_end",
        "fund_duids",
        "comparison_fund_duids",
        "overlap_confirmed",
    }
)
SCHEDULE_KEYS = frozenset(
    {
        "campaign_id",
        "kind",
        "date",
        "time",
        "weekday",
        "subject",
        "template_version",
    }
)


# A share option's keys beside its ``SHORT_LABEL``, and the campaign images'.
OPTION_KEYS = frozenset({"id", "label", "free_text"})
ARTWORK_KEYS = frozenset({"images", "hide_banner"})


def optional_campaign_keys():
    """The keys a campaign's values may have beside ``CAMPAIGN_KEYS``."""
    from .campaign_families import KEY as FAMILIES

    return {
        "talent_options",
        "artwork",
        REMINDER_WORKGROUP,
        MINISTRY_LEADER_ROLES,
        MINISTRY_INACTIVE_ROLES,
        FAMILIES,
        FAMILY_PAGES,
        FAMILY_BOXES,
        FAMILY_QUESTIONS,
    }


def campaign_values(values):
    """Validate the full draft structure and return its canonical UTC interval.

    ``talent_options`` is optional and inert: the Member talents list a
    campaign edited before talents were retired (#970). It is never offered,
    but it is still validated, since the form definition digest hashes it
    (see responses.service.configured_talent_options).
    ``reminder_workgroup`` is optional too (#861): the name of the ParishSoft
    Family WorkGroup whose Families get no Reminders; absent means none. So is
    ``ministry_leader_roles`` (#922); absent means the default role names.
    So is ``ministry_inactive_roles`` (#3369); absent means every role counts.
    So is ``campaign_families`` (#1393), the Families rule; absent means the
    legacy rule, which only campaigns created before the rule existed use.
    So is ``family_pages`` (#1063), the order of the Family form's pages and the
    parish's own ones; absent means the built-in order and no own page. So is
    ``family_boxes`` (#1063); absent means the three "cannot" boxes where they
    always were. So is ``family_questions`` (#1063); absent means that the parish never
    had a question of its own.
    """
    from .campaign_families import KEY as FAMILIES
    from .campaign_families import validate as validate_families

    if set(values) - optional_campaign_keys() != CAMPAIGN_KEYS:
        invalid()
    text(values["name"])
    if values["year_label"] is not None:
        text(values["year_label"], 64)
    text(values["timezone"])
    if values["timezone"] not in timezone_names():
        invalid()
    try:
        modules = EnabledModules.from_list(values["modules"]).to_list()
        if modules != values["modules"]:
            invalid()
        interval = campaign_interval(
            _date(values["start_date"]), _date(values["end_date"]), values["timezone"]
        )
    except ValueError:
        invalid()
    _duids(values["ministry_duids"])
    if "ministry" not in modules and values["ministry_duids"]:
        invalid()
    if type(values["additional_information"]) is not bool:
        invalid()
    financial = values["financial"]
    if financial is not None:
        if (
            "financial" not in modules
            or type(financial) is not dict
            or set(financial) != FINANCIAL_KEYS
        ):
            invalid()
        for prefix in ("", "comparison_"):
            start, end = (
                _date(financial[prefix + "start"]),
                _date(financial[prefix + "end"]),
            )
            try:
                if financial_period_end(start) != end:
                    invalid()
            except (ValueError, OverflowError):
                invalid()
            _duids(financial[prefix + "fund_duids"])
        # The retired overlap confirmation (#2293), kept in stored values and
        # read by nothing: the commitment period may start before, during or
        # after the campaign (#3256).
        if type(financial["overlap_confirmed"]) is not bool:
            invalid()
    options = values["share_options"]
    _options(options, short_labels=True)
    if "financial" not in modules and options:
        invalid()
    # An edited talent list from before #970 stays as history; it still has
    # to be well formed, because the form definition digest hashes it.
    if "talent_options" in values:
        _options(values["talent_options"])
    if "artwork" in values:
        _artwork(values["artwork"])
    if FAMILY_PAGES in values:
        validate_family_pages(values[FAMILY_PAGES])
    if FAMILY_BOXES in values:
        validate_boxes(values)
    if FAMILY_QUESTIONS in values:
        validate_questions(values)
    if REMINDER_WORKGROUP in values:
        text(values[REMINDER_WORKGROUP], WORKGROUP_NAME_LIMIT)
    if MINISTRY_LEADER_ROLES in values:
        _leader_roles(values[MINISTRY_LEADER_ROLES])
    if MINISTRY_INACTIVE_ROLES in values:
        _inactive_roles(
            values[MINISTRY_INACTIVE_ROLES], values.get(MINISTRY_LEADER_ROLES, ())
        )
    if FAMILIES in values:
        validate_families(values[FAMILIES])
    content = values["content_versions"]
    if type(content) is not dict or not set(content) <= {
        "welcome",
        "census",
        "ministry",
        "financial",
        "closing",
        "additional",
        "review",
        "thank_you",
    }:
        invalid()
    for reference in content.values():
        typed(reference, "uuid")
    if any(
        name in content and name not in modules
        for name in ("census", "ministry", "financial")
    ):
        invalid()
    if "additional" in content and not values["additional_information"]:
        invalid()
    return interval


def schedule_values(values, campaign, *, interval=None):
    """Validate one schedule in its campaign zone; return one-time UTC due or None.

    A daily digest may also carry ``comparison`` (#1018): ``True`` adds the
    Compared with past campaigns section. It is absent when off, so the
    schedules saved before it existed stay exactly as they were. A daily or
    weekly digest may carry ``skip_dates`` (#1658, ``skip_dates``): the
    slots it never sends, absent (or, once dropped, empty) when there are
    none.
    """
    if set(values) - {"comparison", "skip_dates"} != SCHEDULE_KEYS:
        invalid()
    if "comparison" in values and (
        values["comparison"] is not True or values.get("kind") != "daily_digest"
    ):
        invalid()
    typed(values["campaign_id"], "uuid")
    typed(values["template_version"], "uuid")
    text(values["subject"], 254)
    kind = values["kind"]
    if type(kind) is not str or kind not in {
        "initial",
        "reminder",
        "daily_digest",
        "weekly_digest",
    }:
        invalid()
    if "skip_dates" in values:
        # Only a digest skips a send; Family mail never carries skip dates.
        if kind not in {"daily_digest", "weekly_digest"}:
            invalid()
        skip_dates(values["skip_dates"])
    try:
        local_time = time.fromisoformat(values["time"])
        if (
            local_time.tzinfo
            or local_time.isoformat(timespec="seconds") != values["time"]
        ):
            invalid()
    except (TypeError, ValueError):
        invalid()
    if kind == "weekly_digest":
        if type(values["weekday"]) is not int or not 0 <= values["weekday"] <= 6:
            invalid()
    elif values["weekday"] is not None:
        invalid()
    if kind in {"initial", "reminder"}:
        due = resolve_local(
            datetime.combine(_date(values["date"]), local_time), campaign["timezone"]
        )
        if not (campaign_values(campaign) if interval is None else interval).contains(
            due
        ):
            invalid()
        return due
    if values["date"] is not None:
        invalid()
    return None


# The retired Admin digest kinds (#1786): report emails replaced them.
DIGEST_KINDS = frozenset({"daily_digest", "weekly_digest"})

# The most sends one digest may skip: more than a year of daily digests.
SKIP_LIMIT = 400


def skip_dates(value):
    """Validate a digest's ``skip_dates`` (#1658); return them as dates.

    A list of at most ``SKIP_LIMIT`` canonical ISO dates in strictly
    ascending order, so each is listed once and a document has one form. It
    is empty once a change dropped every skip: a schedule update merges into
    the saved values, so the key cannot simply be left out.
    Each names a slot as the scheduler keys it (``SchedulePlan``): a weekly
    digest's send day, a daily digest's reported day. Only the form is
    checked here. A change that moves the digest's sends (its weekday or the
    campaign's dates) drops each skip of a send still ahead that is no
    longer a send; a past one is kept
    on every later revision, though it then skips nothing, since a skipped
    past slot has no fulfillment and a revision without it would plan that
    send again as missed.
    """
    if type(value) is not list or len(value) > SKIP_LIMIT:
        invalid()
    days = [_date(item) for item in value]
    if any(later <= earlier for earlier, later in zip(days, days[1:], strict=False)):
        invalid()
    return days


def validate_campaign_sections(document):
    """Validate cross-record ownership, distinct names, and chronological Family
    mail.
    """
    sections = document["sections"]
    campaigns = {row["id"]: row["values"] for row in sections.get("campaigns", [])}
    names, intervals = set(), {}
    for identifier, values in campaigns.items():
        intervals[identifier] = campaign_values(values)
        name = values["name"].casefold()
        if name in names:
            invalid()
        names.add(name)
    mail = {}
    digests = set()
    for row in sections.get("schedules", []):
        values = row["values"]
        identifier = values.get("campaign_id")
        if type(identifier) is not str or identifier not in campaigns:
            invalid()
        due = schedule_values(
            values, campaigns[identifier], interval=intervals[identifier]
        )
        if due is not None:
            mail.setdefault(identifier, []).append((due, values["kind"]))
        else:
            key = (identifier, values["kind"])
            if key in digests:
                invalid()
            digests.add(key)
    for schedules in mail.values():
        initial = [due for due, kind in schedules if kind == "initial"]
        if (
            len(initial) != 1
            or any(due <= initial[0] for due, kind in schedules if kind == "reminder")
            or len({due for due, _ in schedules}) != len(schedules)
        ):
            invalid()


def validate_campaign_change(before, after):
    """Never delete campaign identity or move/retype an existing logical schedule.

    No change adds a Daily or Weekly digest (#1786): report emails replaced
    them, and the offline conversion (``accounts.reports_upgrade``, which
    does not come through here) is the only change that retypes one. A
    digest record carried unchanged from before the conversion stays valid.
    No change gives the ID of an own page, a question or a choice again (#1063).
    """
    old, new = before["sections"], after["sections"]
    prior = {row["id"]: row["values"] for row in old.get("campaigns", [])}
    current = {row["id"]: row["values"] for row in new.get("campaigns", [])}
    if not prior.keys() <= current.keys() or any(
        not keeps_ids(values.get(FAMILY_PAGES), current[key].get(FAMILY_PAGES))
        or not keeps_question_ids(
            values.get(FAMILY_QUESTIONS), current[key].get(FAMILY_QUESTIONS)
        )
        for key, values in prior.items()
    ):
        invalid()
    definitions = {row["id"]: row["values"] for row in old.get("schedules", [])}
    for row in new.get("schedules", []):
        previous = definitions.get(row["id"])
        if previous is None and row["values"].get("kind") in DIGEST_KINDS:
            invalid()
        if previous is not None and any(
            row["values"][field] != previous[field] for field in ("campaign_id", "kind")
        ):
            invalid()


def schedule_window_changed(before, after, *, kind):
    """Timezone and digest date bounds reinterpret otherwise identical cadence.

    Date-only interval changes do not reinterpret an in-range Family mailing.
    Out-of-range Family mail must instead be explicitly edited or removed by
    the combined configuration validator; unrelated work stays unchanged.
    A report email (#1786) is replaced as a digest was, as the database's
    schedule activation (``stewardship_schedules_activate_v1``) replaces it.
    """
    return before["timezone"] != after["timezone"] or (
        kind in {"daily_digest", "weekly_digest", "report"}
        and any(before[field] != after[field] for field in ("start_date", "end_date"))
    )
