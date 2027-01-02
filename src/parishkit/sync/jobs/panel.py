"""The Preview panel on a module's pages (Sync UI spec, "Configuration form";
#2214 task 9): what the last Preview of a record, or of a module's own
settings, would do, or how far it is.

It names people. ``previews.shown`` lets go of it a day after its end.
"""

from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone

from parishkit.sync import inplace, maintenance
from parishkit.sync.modules import storage
from parishkit.sync.modules.views import actor as actor_of

from . import catalog, previews, views
from .models import ACTIVE, State

TEMPLATE = "sync/jobs/preview.html"
REGION = "cf-preview-region"
# How many changes a page of the list has.
PAGE = 50
FINISHED = ("Finished", "success", "ok")
OUT_OF_DATE = ("Out of date", "warning", "warning")
# How each count is said in the headline.
COUNTS = (("added", "adds"), ("removed", "removes"), ("updated", "changes"))


def context(module: str, record: str, actor: str, now, *, page: int = 1) -> dict:
    """What the template draws: the panel, whose Preview of this module is
    under way, for the page's button, and where the panel reads itself again.
    The button's line says how a Preview ended only to who asked for it."""
    shown = panel(module, record, now, page=page)
    if shown and shown["each"]["run"].actor != actor:
        shown.pop("said", None)
    going = previews.under_way(module)
    here = shown["list"]["page"] if shown and "list" in shown else 1
    path = reverse("sync:module-preview", args=[module])
    query = urlencode({"record": record, "page": here})
    return {
        "preview": shown,
        "preview_busy": previews.busy(going, record, actor),
        "preview_elsewhere": previews.is_elsewhere(going, record),
        "preview_path": path,
        "preview_url": f"{path}?{query}",
        "preview_record": record,
        "updating": maintenance.active(),
    }


def answer(request, module, record, *, page=1, run=None, status=200, status_text=None):
    """The panel alone: for its own reads, a page of its list, and Cancel of
    ``run``, whose end is then said on the panel's line alone. The heading has
    the focus if Cancel is gone. Refused with ``status``, it asks about the run
    again."""
    found = context(module, record, actor_of(request), timezone.now(), page=page)
    if run is not None:
        found["answered"] = True
        found["to_heading"] = not (found["preview"] or {}).get("can_cancel")
        if status != 200:
            found["ask"] = views.described(run, catalog.entries(), found["updating"])
    return inplace.respond(
        request,
        TEMPLATE,
        found,
        regions={REGION: TEMPLATE},
        status=status,
        status_text=status_text,
    )


def panel(module: str, record: str, now, *, page: int = 1) -> dict | None:
    """What the panel shows, or nothing if there is no Preview to show."""
    result = previews.shown(module, record, now)
    if result is None:
        return None
    each = views.described(result.run, catalog.entries(), maintenance.active())
    steps = each["steps"]
    saved = previews.current_mark(module, record) == result.mark
    found = {
        "result": result,
        "each": each,
        "can_cancel": each["can_cancel"],
        "saved": saved,
        "base": base_of(module, record),
    }
    if result.run.ended_at is None:
        number = next(
            (n for n, step in enumerate(steps) if step["step"].state in ACTIVE), 0
        )
        return found | {
            "state": "under_way",
            "badge": each["badge"],
            "step": steps[number],
            "number": number + 1,
            "of": len(steps),
        }
    own = next(step for step in steps if step["step"].module == module)
    if own["step"].state != State.SUCCEEDED:
        # What stopped it may be another job's end, which its own step was only
        # skipped or not started for.
        bad = next(step for step in steps if step["step"].state != State.SUCCEEDED)
        return found | {
            "state": "ended",
            "badge": bad["badge"],
            "bad": bad,
            "own": own,
            # A person cancelled it in line: there is nothing more to say.
            "never": result.run.cancel_at and not result.run.started_at,
            "said": "The Preview was cancelled."
            if result.run.cancel_at
            else "The Preview couldn't finish.",
        }
    stale = not saved and changed_since(module, record, result.number)
    would = headline(own["step"].counts, len(result.changes) + result.dropped)
    return found | {
        "state": "finished",
        "said": f"The Preview has finished. {would}.",
        "badge": OUT_OF_DATE if stale else FINISHED,
        "stale": stale,
        "headline": would,
        "errors": numbered(own["step"].counts.get("errors", 0), "error"),
        "summary": own["step"].summary,
        "list": listed(result, page),
    }


def base_of(module: str, record: str) -> int:
    """The revision token of a page's form that shows what is saved now."""
    if record:
        return storage.record_base(module, record)
    return storage.module_base(module)


def changed_since(module: str, record: str, number: int) -> bool:
    """Whether anything that a Preview goes by was saved after the revision
    that it was made from."""
    if not record:
        return storage.newest(module).number > number
    last = storage.record_base(module, record), storage.module_base(module)
    return max(last) > number


def headline(counts: dict, listed: int) -> str:
    """What it would do, such as "Adds 14, removes 2, 41 unchanged"."""
    # No line ends between a word and its number.
    words = [
        f"{verb}\N{NO-BREAK SPACE}{counts[name]:,}"
        for name, verb in COUNTS
        if counts.get(name)
    ]
    if not words and listed:
        words = [f"makes\N{NO-BREAK SPACE}{numbered(listed, 'change')}"]
    if not words:
        return "This would change nothing"
    if counts.get("unchanged"):
        words.append(f"{counts['unchanged']:,}\N{NO-BREAK SPACE}unchanged")
    text = ", ".join(words)
    return text[0].upper() + text[1:]


def listed(result, page: int) -> dict:
    """One page of the changes, each as (what, whom, why)."""
    total = len(result.changes)
    pages = max(1, -(-total // PAGE))
    page = min(max(page, 1), pages)
    first = (page - 1) * PAGE
    last = min(first + PAGE, total)
    which = "The first" if result.dropped else "The"
    return {
        "page": page,
        "rows": result.changes[first:last],
        "heading": f"{which} {numbered(total, 'change')}"
        if total > 1
        else "The change",
        "range": f"{first + 1:,}–{last:,} of {total:,}" if pages > 1 else "",
        "previous": page - 1 if page > 1 else None,
        "next": page + 1 if page < pages else None,
        "more": numbered(result.dropped, "more change"),
    }


def numbered(number: int, word: str) -> str:
    """A number of things, such as "1,200 more changes", or nothing for none."""
    return f"{number:,} {word}{'s' if number > 1 else ''}" if number else ""
