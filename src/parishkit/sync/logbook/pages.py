"""The Logs and Audit pages (#2215): one viewer, two kinds of record.

Sync UI spec, "Logs and Audit"; the prototype is ``prototypes/logs.html``.
Everything the page shows comes from ``query`` (filters, keyset pages and
the tail) and ``views`` (the exports), so the page and its address agree.

* **The heading** says how long the records are kept, and has the exports
  (#2517, results first). It is no part of the region below: the exports take
  the results' filters from it (``logs.js``).
* **The viewer region** (``VIEWER``) holds the filter bar, the results and
  the pager. Apply filters, Clear filters, Previous, Next and
  Rows per page are GET forms the in-place helper (``sync.js``,
  ``submitInPlace``) sends with the region header (UI-R-010); the answer
  is the region again, and ``logs.js`` writes its ``data-query`` into the
  address with ``history.replaceState``, so a reload shows the same view.
* **Field errors** (``Filters.errors``, the search syntax messages among
  them) are marked at their fields with a summary (UI-R-015), never a 400
  page: a page load with a bad value shows the page with the value marked
  and the results without it. An in-place Apply that is refused answers
  400 with the region, and the results stay those of the last filters that
  worked, which the form carries as ``shown``.
* **Newer records** (logs only, on the first page) asks for the region
  ``NEWER``: the rows after the newest one shown, read by
  ``views.tail_rows`` like ``/logs/tail.json`` and rendered by the same row
  template, which ``logs.js`` adds at the top of the table.

Reads only: every answer is a GET, served during maintenance like every
read, and behind sign-in (a script request without a session gets 401
``signed_out``, a browser is sent to sign in).
"""

import json
from dataclasses import replace
from urllib.parse import parse_qsl, urlencode

from django.http import QueryDict
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from parishkit.sync import inplace
from parishkit.sync.accounts.models import AllowlistEntry
from parishkit.sync.core.models import MIB, CoreSettings
from parishkit.sync.jobs import schedule
from parishkit.sync.modules import registry
from parishkit.sync.modules.manifest import ManifestError

from . import query
from .query import AUDIT, LOGS, Filters
from .views import tail_rows

TEMPLATE = "sync/logs.html"
VIEWER = "logs-viewer"
NEWER = "logs-newer"
REGIONS = {VIEWER: "sync/logs_viewer.html", NEWER: "sync/logs_newer.html"}
# Each filter's field on the page, for its error summary entry
# (UI-R-015), and the label the entry starts with.
FIELDS = {
    "range": ("lf-range", "Time range"),
    "from": ("lf-from", "From"),
    "to": ("lf-to", "To"),
    "level": ("lf-level", "Level"),
    "module": ("lf-module", "Module"),
    "job": ("lf-job", "Job"),
    "run": ("lf-run", "Run"),
    "step": ("lf-step", "Step"),
    "actor": ("lf-actor", "Actor"),
    "q": ("lf-q", "Search"),
    "size": ("logs-size", "Rows per page"),
}
# The filters in More filters' band; From and To count as one there.
IN_BAND = ("from", "to", "module", "job", "run", "step")
COUNTED = {LOGS: ("module", "job", "run", "step"), AUDIT: ("module",)}
# The filters that the line above the table names; any other is "matching".
NAMED = ("module", "run")
# The time range in that line.
WITHIN = {
    "all": "in everything kept",
    "1h": "in the last hour",
    "24h": "in the last 24 hours",
    "7d": "in the last 7 days",
    "30d": "in the last 30 days",
    query.CUSTOM: "in the custom range",
}
RANGES = (
    ("1h", "Last hour"),
    ("24h", "Last 24 hours"),
    ("7d", "Last 7 days"),
    ("30d", "Last 30 days"),
    ("all", "Everything"),  # the page's heading says how long that is
    (query.CUSTOM, "Custom range"),
)
# DEBUG records are never stored, so "Debug and above" is offered only when
# an address asks for it.
LEVEL_CHOICES = (
    ("debug", "Debug and above"),
    ("info", "Info and above"),
    ("warning", "Warning and above"),
    ("error", "Errors only"),
)
# A stored level's word and icon (UI-R-022), by the lowest number of each.
LEVEL_WORDS = (
    (50, "Critical", "error"),
    (40, "Error", "error"),
    (30, "Warning", "warning"),
    (20, "Info", "info"),
    (0, "Debug", "info"),
)
# An audit outcome's word and icon; any other outcome is its own word.
OUTCOMES = {"ok": ("Succeeded", "ok"), "refused": ("Refused", "error")}
PAGE_INTRO = {
    LOGS: "What Sync did, newest first, in your time zone.",
    AUDIT: "Who did what in Sync, newest first, in your time zone.",
}


@never_cache
@require_safe
def logs_page(request):
    """The Logs page, or one of its regions for the in-place helper."""
    if inplace.region(request) == NEWER:
        return newer(request)
    return viewer(request, LOGS)


@never_cache
@require_safe
def audit_page(request):
    """The Audit page, or its viewer region for the in-place helper."""
    return viewer(request, AUDIT)


def usable(asked, kind: str) -> Filters:
    """The filters ``asked`` (a ``QueryDict``) gives, less any value in error.

    A value in error keeps its default in ``Filters`` already; asking again
    without it also drops what depended on it (a custom range's ends).
    """
    first = Filters.from_query(asked, kind=kind)
    if not first.errors:
        return first
    kept = {name: value for name, value in asked.items() if name not in first.errors}
    second = Filters.from_query(kept, kind=kind)
    return Filters(kind=kind) if second.errors else second


def cursor(asked, name: str) -> int | None:
    """The keyset cursor ``name`` (``before`` or ``after``), if it is one."""
    value = str(asked.get(name, ""))
    return (
        int(value) if value.isascii() and value.isdigit() and len(value) < 19 else None
    )


def viewer(request, kind: str):
    """The page, or the viewer region, for ``kind``'s filters in the address.

    ``applied`` is what was asked for (shown in the form, with its errors);
    ``shown`` is what the results use. Without errors they are the same.
    With errors, an in-place answer keeps the results of the last filters
    that worked (the form's ``shown``), and a page load shows the results
    without the values in error.
    """
    region = inplace.region(request) == VIEWER
    applied = Filters.from_query(request.GET, kind=kind)
    errors = dict(applied.errors)
    # A refused in-place Apply keeps the results of the last filters that
    # worked (``shown``).
    keep = region and "shown" in request.GET
    source = QueryDict(request.GET["shown"]) if errors and keep else request.GET
    shown, before, after, found = read(source, kind)
    if found.error and keep and source is request.GET:
        # SQLite refused the search of filters that otherwise parse: the
        # Apply is refused, so the results are still the last that worked.
        errors["q"] = found.error
        source = QueryDict(request.GET["shown"])
        shown, before, after, found = read(source, kind)
    if found.error:
        # SQLite refused the search: say so at the search field, and show
        # the results without it.
        errors.setdefault("q", found.error)
        shown = replace(shown, q="", match="", errors={})
        found = query.page(shown, before=before, after=after)
    context = page_context(request, kind, applied, shown, found, errors)
    # The address keeps the cursor of a page past the first, so a reload
    # shows the same page (a cursor page that fell back to the first does
    # not keep it).
    moved = []
    if found.start > 1:
        moved = [("before", before)] if before else [("after", after)]
    context["address"] = urlencode(parse_qsl(shown.to_query()) + moved)
    return inplace.respond(
        request,
        TEMPLATE,
        context,
        regions=REGIONS,
        # A refused Apply is an error for the helper's status line; a page
        # load shows the marks with the page itself (never a 400 page). Its
        # summary, which takes focus, says so; the line under the bar is left
        # to Search's own error.
        status=400 if errors and region else 200,
        status_text=None if errors else context["showing"] + ".",
    )


def read(source, kind: str):
    """The usable filters ``source`` gives, its cursors, and their page."""
    shown = usable(source, kind)
    before, after = cursor(source, "before"), cursor(source, "after")
    return shown, before, after, query.page(shown, before=before, after=after)


def newer(request):
    """The Logs page's Newer records: the rows after ``after``, newest first.

    The answer is a table (``logs_newer.html``) whose rows ``logs.js`` adds
    at the top; ``data-more`` says more than ``query.TAIL_LIMIT`` were
    waiting, and then no rows are sent: the page offers its first page
    instead.
    """
    found = tail_rows(request)
    if not isinstance(found, tuple):
        return found
    rows, last, more = found
    labels = Labels()
    context = {
        "kind": LOGS,
        "rows": [] if more else [log_row(row, labels) for row in reversed(rows)],
        "last": last,
        "more": more,
    }
    words = None
    if rows and not more:
        words = f"{count_words(len(rows), 'newer record')} added at the top."
    return inplace.respond(
        request, TEMPLATE, context, regions=REGIONS, status_text=words
    )


def zone_known(settings) -> bool:
    """Whether an export's line stays short: it says more when its date is in
    UTC (views.UNKNOWN_ZONE), and the page then keeps room for that."""
    try:
        schedule.zone(settings.zone)
    except schedule.UnknownZone:
        return False
    return True


def page_context(request, kind, applied, shown, found, errors) -> dict:
    """Everything the page and its viewer region render."""
    settings = CoreSettings.load()
    labels = Labels()
    pairs = parse_qsl(shown.to_query())
    page_url = reverse(f"sync:{kind}")
    default = Filters(kind=kind)
    rows = found.rows
    if kind == LOGS:
        rows = [log_row(row, labels) for row in rows]
    else:
        rows = [audit_row(row, labels) for row in rows]
    steps, run_found = labels.step_choices(applied.run, applied.step)
    form = form_values(request, applied)
    return {
        "title": "Logs" if kind == LOGS else "Audit",
        "current": kind,
        "kind": kind,
        "intro": PAGE_INTRO[kind],
        "kept": kept_words(kind, settings),
        "page_url": page_url,
        "form": form,
        # How many filters are set in More filters' band, a custom range
        # counting as one, and whether one in it is in error: it then opens.
        "more_set": (form["range"] == query.CUSTOM)
        + sum(bool(form[name].strip()) for name in COUNTED[kind]),
        "more_open": not errors.keys().isdisjoint(IN_BAND),
        "errors": errors,
        "summary": [
            {"id": FIELDS[name][0], "text": f"{FIELDS[name][1]}: {text}"}
            for name, text in errors.items()
            if name in FIELDS
        ],
        "results_note": (
            "The results below are from the last filters that worked."
            if inplace.region(request)
            else "The results below leave out the values marked."
        ),
        # Clear filters' starting state: what is shown is the defaults, with
        # nothing in error; logs.js adds the fields' edits (data-default).
        "at_defaults": not errors and applied.to_query() == default.to_query(),
        "defaults": default,
        "ranges": RANGES,
        "levels": [
            choice
            for choice in LEVEL_CHOICES
            if choice[0] != "debug" or applied.level == "debug"
        ],
        "modules": labels.module_choices(applied.module),
        "jobs": labels.job_choices(applied.job),
        "steps": steps,
        "run_found": run_found,
        "actors": actor_choices(applied.actor),
        "sizes": query.SIZES,
        "size": shown.size,
        "rows": rows,
        "page": found,
        "empty": not rows and not query.model(kind).objects.exists(),
        "results": results_words(shown, found, labels),
        "showing": showing_words(found),
        # The results' filters, which the exports send (logs.js).
        "filters": shown.to_query(),
        "pairs": pairs,
        "size_pairs": [(k, v) for k, v in pairs if k != "size"],
        "exports": [
            (fmt, label, reverse(f"sync:{kind}-export-{fmt}"))
            for fmt, label in (("csv", "Export CSV"), ("jsonl", "Export JSON Lines"))
        ],
        "zone_known": zone_known(settings),
        "first_page": found.start <= 1,
        "newest": rows[0]["id"] if rows and found.start <= 1 else 0,
        "newer_url": f"{page_url}?{shown.to_query()}",
    }


def form_values(request, applied: Filters) -> dict:
    """What the filter form shows: the choices as ``applied`` read them (a
    choice in error at its default) and the typed values as typed."""
    typed = {name: request.GET.get(name, "") for name in ("run", "step", "q")}
    custom = applied.range == query.CUSTOM
    return {
        "range": applied.range,
        "level": applied.level,
        "module": applied.module,
        "job": applied.job,
        "actor": applied.actor,
        # The custom range's ends as sent (ISO 8601 with an offset), which
        # logs.js shows in the browser's zone; kept even when in error.
        "from": request.GET.get("from", "") if custom else "",
        "to": request.GET.get("to", "") if custom else "",
        **typed,
    }


class Labels:
    """The words the page shows for module and job names, read once."""

    def __init__(self):
        try:
            self.manifests = registry.all()
        except ManifestError:
            self.manifests = []
        self.titles = {m.name: m.title for m in self.manifests}
        self.jobs = {(m.name, j.name): j.title for m in self.manifests for j in m.jobs}

    def module(self, name: str) -> str:
        """A record's module as the page names it ("Sync itself" for none)."""
        if name in ("", query.SYNC_ITSELF):
            return "Sync itself"
        return self.titles.get(name, name)

    def job(self, module: str, name: str) -> str:
        """A record's job by its title, or its name for a job no module has now."""
        return self.jobs.get((module, name), name)

    def module_choices(self, chosen: str) -> list[tuple[str, str]]:
        """The Module filter: All modules, Sync itself, then each installed
        module, and a chosen name no installed module has (a hand-edited
        address, a removed module) as itself."""
        choices = [("", "All modules"), (query.SYNC_ITSELF, "Sync itself")]
        choices += [(m.name, m.title) for m in self.manifests]
        if chosen and chosen not in {value for value, _ in choices}:
            choices.append((chosen, chosen))
        return choices

    def job_choices(self, chosen: str) -> list[tuple[str, list[tuple[str, str]]]]:
        """The Job filter's option groups: each module's jobs under its title.

        A job filter matches the job name in any module; two modules with
        a job of the same name both match it.
        """
        groups = [
            (m.title, [(j.name, j.title) for j in m.jobs])
            for m in self.manifests
            if m.jobs
        ]
        names = {value for _, jobs in groups for value, _ in jobs}
        if chosen and chosen not in names:
            groups.append(("Other", [(chosen, chosen)]))
        return groups

    def step_choices(self, run: str, chosen: str) -> tuple[list, bool]:
        """The Step filter: the steps of ``run``, by their jobs, and a chosen
        one that it doesn't have as itself: the run was deleted with the logs
        of its time, or the address was edited by hand. And whether there is
        such a run, as each has a step."""
        from parishkit.sync.jobs.models import Step

        known = run.isdigit() and len(run) < 19
        steps = Step.objects.filter(run=run).order_by("position") if known else ()
        choices = [(str(step.pk), self.job(step.module, step.job)) for step in steps]
        found = bool(choices)
        if chosen and chosen not in dict(choices):
            choices.append((chosen, chosen))
        return choices, found


def actor_choices(chosen: str) -> list[tuple[str, str]]:
    """The Audit page's Actor filter: Everyone, each administrator, and Sync
    itself (``query.BY_SYNC``).

    An administrator acts under their allowlisted address (``sign_in``,
    Settings, the credential actions and the module pages all record it).
    A chosen actor not on the list (a removed administrator, or a host
    actor typed into the address) is offered as itself.
    """
    choices = [("", "Everyone")]
    choices += [
        (address, address)
        for address in AllowlistEntry.objects.order_by("address").values_list(
            "address", flat=True
        )
    ]
    choices.append((query.BY_SYNC, "Sync (on a schedule or the host)"))
    if chosen and chosen not in {value for value, _ in choices}:
        choices.append((chosen, chosen))
    return choices


def fields_list(values: dict) -> list[tuple[str, str]]:
    """A record's fields as (name, text) pairs for its expanded row: text
    as it is, anything else (numbers, lists, nested objects) as compact
    JSON. The template escapes both."""
    return [
        (str(key), value if isinstance(value, str) else compact(value))
        for key, value in values.items()
    ]


def compact(value) -> str:
    """``value`` as compact JSON, characters as they are."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def level_words(level: int) -> tuple[str, str]:
    """A stored level's word and icon."""
    return next((word, icon) for low, word, icon in LEVEL_WORDS if level >= low)


def log_row(record, labels: Labels) -> dict:
    """One log record as its table row shows it."""
    word, icon = level_words(record.level)
    known = [(name, getattr(record, name)) for name in ("run", "step")]
    fields = fields_list(record.fields if isinstance(record.fields, dict) else {})
    return {
        "id": record.id,
        "at": record.at,
        "level": word,
        "level_icon": icon,
        "module": labels.module(record.module),
        "job": labels.job(record.module, record.job),
        "message": record.message,
        "fields": [(name, value) for name, value in known if value]
        + fields
        + [("logger", record.logger), ("source", record.source)],
    }


def audit_row(record, labels: Labels) -> dict:
    """One audit record as its table row shows it.

    "What happened" is the action in words ("credential.revealed" reads
    "Credential revealed"), then its target; the action's exact name is
    among the fields.
    """
    words = record.action.replace(".", " ").replace("_", " ").strip()
    what = words[:1].upper() + words[1:]
    outcome, icon = OUTCOMES.get(
        record.outcome, (record.outcome.replace("_", " ").capitalize(), "warning")
    )
    details = record.details if isinstance(record.details, dict) else {}
    return {
        "id": record.id,
        "at": record.at,
        "actor": record.actor,
        "what": f"{what}: {record.target}" if record.target else what,
        "outcome": outcome,
        "outcome_icon": icon,
        "module": labels.module(record.module),
        "fields": [("action", record.action)]
        + ([("target", record.target)] if record.target else [])
        + fields_list(details),
    }


def count_words(count: int, noun: str) -> str:
    """``count`` with its noun ("1 record", "3,214 records")."""
    return f"{count:,} {noun}{'' if count == 1 else 's'}"


def showing_words(found: query.Page) -> str:
    """The pager's "Showing 1–50 of 3,214 records" (or that none match)."""
    if not found.count:
        return "No records match these filters"
    return (
        f"Showing {found.start:,}–{found.end:,} of {count_words(found.count, 'record')}"
    )


def results_words(shown: Filters, found: query.Page, labels: Labels) -> dict[str, str]:
    """The line above the table, in the parts that Newer records changes and
    the one it doesn't: "3,214 records" "of run 42 from Google Groups in the
    last 24 hours" "showing 1–50".

    It names the run and the module if the results are of one, and the time
    range, except for all that is kept of a run. The other filters stand in the
    bar and in More filters: if one is set, the records are "matching" ones, as
    there are more of the rest."""
    default = Filters(kind=shown.kind)
    others = [name for name in query.KIND_FIELDS[shown.kind] if name not in NAMED]
    matching = shown.match or any(
        getattr(shown, name) != getattr(default, name) for name in others
    )
    noun = "matching record" if matching else "record"
    about = []
    if shown.run:
        about.append(f"of run {shown.run}")
    if shown.module:
        about.append(f"from {labels.module(shown.module)}")
    if not (shown.run and shown.range == "all"):
        about.append(WITHIN[shown.range])
    return {
        "noun": noun,
        "count": count_words(found.count, noun) if found.count else f"No {noun}s",
        "about": " ".join(about),
        "showing": f"showing {found.start:,}–{found.end:,}" if found.count else "",
    }


def max_age(kind: str, settings: CoreSettings) -> int:
    """How many days ``kind``'s records are kept."""
    return settings.log_max_age_days if kind == LOGS else settings.audit_max_age_days


def age_words(days: int) -> str:
    """An age limit in words: whole years as years, else days."""
    if days % 365 == 0:
        years = days // 365
        return f"{years:,} year{'' if years == 1 else 's'}"
    return f"{days:,} day{'' if days == 1 else 's'}"


def size_words(size: int) -> str:
    """A size cap in words: whole gigabytes as GB, else megabytes."""
    if size % (1024 * MIB) == 0:
        return f"{size // (1024 * MIB):,} GB"
    return f"{size // MIB:,} MB"


def kept_words(kind: str, settings: CoreSettings) -> str:
    """How long the page's records are kept (logging spec, Retention)."""
    age = age_words(max_age(kind, settings))
    if kind == LOGS:
        size = size_words(settings.log_size_cap_bytes)
        return f"Kept {age}, or less once Sync's data reaches {size}."
    return f"Kept {age}; nothing else removes them, and nobody can edit or delete them."
