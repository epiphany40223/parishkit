"""The generated module pages (Sync UI spec, "Configuration form"; #2216).

* **Modules** (``/modules/``): every installed module, with an On/Off switch
  that saves on change (UI-R-016) in place (UI-R-010).
* **A module** (``/modules/<name>/``): its module-level settings form, a
  plain list of each collection's records (until #2216's collection table,
  task 2.4, replaces it), and its History.
* **A record** (``/modules/<name>/<collection>/<id>/``): one record's form
  and its History; ``new/`` adds one, and ``new/?from=<id>`` duplicates one
  (fields marked ``unique`` left empty).

Every page is one region (``cf-region``) that a save or revert answers
with, so the form, History and revision tokens stay in step; History's
paging and Compare answer with its own region. Changes go through
``storage``, which refuses a stale revision token (409, naming who saved
last and when, UI-R-004), an invalid document (400, with the messages on
the fields, UI-R-015) and any change during an update (503, UI-R-013).
Only the in-place helper gets JSON refusals (UI-R-003); a browser posting
a form itself gets a page or a redirect.
"""

import copy
from dataclasses import dataclass
from urllib.parse import urlencode

from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import NoReverseMatch, reverse
from django.utils.timesince import timesince
from django.views.decorators.http import (
    require_http_methods,
    require_POST,
    require_safe,
)

from parishkit.sync import inplace, maintenance
from parishkit.sync.accounts.models import AllowlistEntry
from parishkit.sync.core.shell import previous_page

from . import forms, registry, schema, storage
from .manifest import Manifest
from .models import SYSTEM, ConfigRevision, ModuleState

LIST_TEMPLATE = "sync/modules/list.html"
PAGE_TEMPLATE = "sync/modules/page.html"
REGION = "sync/modules/region.html"
HISTORY = "sync/modules/history.html"
SWITCH = "sync/modules/switch.html"

ROWS = ("25", "50", "100", "all")
SYSTEM_NAME = "ParishKit Sync"
# The HTTP status of each refusal code; any other is a conflict with the
# module's state (409): an upgrade that still fails, an unrevertable
# revision, config not upgraded.
STATUS = {"out_of_date": 409, "not_found": 404, "invalid": 400, "maintenance": 503}
REFUSED = "Not saved: fix the problems shown, then save again."


# ---- Loading ---------------------------------------------------------------


@dataclass
class Loaded:
    """A module's newest config, as its pages show it.

    ``document`` is the config as the current model reads it, or, when the
    stored config fails today's checks, is not upgraded or is damaged, as
    stored; ``problem`` then says why (shown above the form), and
    ``writable`` is false when nothing can be saved until the config is
    upgraded. ``damage`` says where its shape is broken
    (``storage.Damaged``): then only a Revert or Reset can be made, and
    the damage notice says which.
    """

    manifest: Manifest
    tree: schema.Node
    revision: ConfigRevision
    document: dict
    problem: str = ""
    writable: bool = True
    damage: str = ""

    @property
    def name(self) -> str:
        """The module's name."""
        return self.manifest.name


def load(name: str) -> Loaded:
    """Module ``name``'s newest config; 404 for a module not installed."""
    try:
        manifest = registry.get(name)
    except registry.UnknownModule:
        raise Http404 from None
    tree = registry.tree(name)
    try:
        revision, config = storage.current(name)
    except storage.Refused as error:
        # Shown as stored, so the fixes can be made (storage.toward_valid).
        # Damage is shown, and its repair offered, against the revision
        # judged damaged: a repair saved since makes the page out of date.
        damage = error.problem if isinstance(error, storage.Damaged) else ""
        revision = error.revision if damage else storage.newest(name)
        return Loaded(
            manifest,
            tree,
            revision,
            copy.deepcopy(revision.document),
            "" if damage else error.message,  # the damage notice says it
            writable=error.code != "not_upgraded",
            damage=damage,
        )
    return Loaded(manifest, tree, revision, config.model_dump(mode="json"))


def collection_node(loaded: Loaded, collection: str) -> schema.Node:
    """One of the module's collections; 404 for any other name."""
    node = schema.collections(loaded.tree).get(collection)
    if node is None:
        raise Http404
    return node


def actor(request) -> str:
    """Who is acting, for revisions and the audit log: the administrator's
    address, as Settings records it."""
    entry = AllowlistEntry.objects.filter(user_id=request.user.pk).first()
    return entry.address if entry else request.user.get_username()


def who(name: str) -> str:
    """An actor as the pages name it (the system's own changes by name)."""
    return SYSTEM_NAME if name == SYSTEM else name


# Revision numbers and pages are far shorter; a longer string is nonsense
# (and past SQLite's integer range, or Python's int() digit limit).
MAX_DIGITS = 9


def number(text) -> int | None:
    """A posted or asked-for whole number, or ``None`` for anything else.
    ASCII only: ``isdigit()`` also accepts digits ``int()`` refuses ("²")."""
    text = str(text or "")
    if text.isascii() and text.isdigit() and len(text) <= MAX_DIGITS:
        return int(text)
    return None


# ---- Refusals ----------------------------------------------------------------


def refusal(request, error: storage.Refused):
    """Answer a change storage refused: JSON for the in-place helper (shown
    on the control's status line), a page for a browser posting itself.

    Out of date names who saved last and how long ago (UI-R-004): the
    helper's status line is text, so a clock time there would be in the
    server's zone rather than the browser's (UI-R-018).
    """
    if error.code == "maintenance":
        return maintenance.refusal(request)
    message = error.message
    if isinstance(error, storage.OutOfDate):
        message = (
            f"{message} {who(error.who)} saved a change {ago(error.when)}. "
            "Reload the page, then try again."
        )
    status = STATUS.get(error.code, 409)
    if inplace.is_script_request(request):
        return inplace.refuse(request, status, error.code, message)
    return render(
        request,
        "sync/modules/refused.html",
        {
            "title": "Nothing was changed",
            "message": message,
            "back": previous_page(request),
        },
        status=status,
    )


def ago(when) -> str:
    """How long ago ``when`` was, in words ("just now", "5 minutes ago")."""
    words = timesince(when)
    return "just now" if words.startswith("0\xa0") else f"{words} ago"


# ---- History (Sync UI spec, "Configuration form", History tab) -------------


@dataclass
class Paging:
    """History's view: rows per page ("25", "50", "100" or "all"), the page
    (from 1) and the revision being compared, all kept in the address."""

    rows: str = "25"
    page: int = 1
    compare: int | None = None

    @classmethod
    def of(cls, request) -> "Paging":
        """Read the view from the query string, ignoring nonsense."""
        rows = request.GET.get("rows", "25")
        return cls(
            rows if rows in ROWS else "25",
            number(request.GET.get("page")) or 1,
            number(request.GET.get("compare")),
        )

    def query(self, tab: str | None, **changes) -> str:
        """The address's query for this view on ``tab`` (defaults left out)."""
        values = {
            "tab": tab,
            "rows": self.rows,
            "page": self.page,
            "compare": self.compare,
        }
        values.update(changes)
        defaults = {"rows": "25", "page": 1}
        kept = {
            key: value
            for key, value in values.items()
            if value not in (None, "") and defaults.get(key) != value
        }
        return "?" + urlencode(kept) if kept else ""


def history(path: str, loaded: Loaded, paging: Paging, record=None) -> dict:
    """The History tab: one page of the revision table and, when asked,
    one revision compared with the one before it.

    The module's History lists every revision; a record's lists the
    revisions that changed it (``record`` is ``(collection, id)``), whose
    numbers have gaps. The newest listed one is current and cannot be
    restored (UI-R-013 gives the reason).
    """
    name = loaded.name
    if record is None:
        revisions = ConfigRevision.objects.filter(module=name).defer("document")
        total = revisions.count()
    else:
        revisions = storage.record_history(name, *record)
        total = len(revisions)
    size = None if paging.rows == "all" else int(paging.rows)
    pages = max(1, -(-total // size)) if size else 1
    page = min(paging.page, pages)
    start = (page - 1) * size if size else 0
    shown = list(revisions[start : start + size] if size else revisions)
    newest = revisions[0].number if total else None
    view = Paging(paging.rows, page, paging.compare)
    unrevertable = storage.can_revert(name, loaded.revision)
    return {
        "rows": [
            {
                "number": revision.number,
                "at": revision.at,
                "who": who(revision.actor),
                "system": revision.actor == SYSTEM,
                "kind": revision.get_kind_display(),
                "config_version": revision.config_version,
                "summary": revision.summary,
                "current": revision.number == newest,
            }
            for revision in shown
        ],
        "total": total,
        "first": start + 1 if shown else 0,
        "last": start + len(shown),
        "page": page,
        "pages": pages,
        "rows_per_page": paging.rows,
        "choices": ROWS,
        "previous": page - 1 if page > 1 else None,
        "next": page + 1 if page < pages else None,
        "newest": newest,
        # Why no revision can be restored now (UI-R-013), from the check
        # storage refuses a revert with.
        "unrevertable": unrevertable.message if unrevertable else "",
        "compare": compared(loaded, paging.compare, record),
        "record": record is not None,
        "path": path,
        "url": path + view.query("history"),
    }


def compared(loaded: Loaded, wanted: int | None, record) -> dict | None:
    """Revision ``wanted`` compared with the one before it: only the fields
    that changed (on a record's page, only that record's), each with its
    old and new value. Both sides are upgraded to the current version
    first; one that cannot be is named instead."""
    if not wanted or wanted < 2:
        return None
    try:
        after = storage.revision_of(loaded.name, wanted)
        before = storage.revision_of(loaded.name, wanted - 1)
    except storage.Refused as error:
        return {"to": wanted, "from": wanted - 1, "problem": error.message}
    try:
        old, new = (current_form(loaded, revision) for revision in (before, after))
    except (storage.UpgradeFailed, storage.Invalid):
        return {
            "to": wanted,
            "from": wanted - 1,
            "problem": f"Revision {wanted} can't be compared: one of the two "
            "revisions doesn't pass the current checks.",
        }
    changes = schema.diff(old, new, loaded.tree)
    if record is not None:
        changes = [change for change in changes if change.record == record[1]]
    return {
        "to": wanted,
        "from": wanted - 1,
        "changes": [
            {
                "where": where(change, loaded, record),
                "old": change.old,
                "new": change.new,
            }
            for change in changes
        ],
    }


def where(change: schema.Change, loaded: Loaded, record) -> str:
    """A change's place as the page names it. On a record's page its own
    prefix ("Rules › lectors@…") goes without saying, and the record
    itself (added, or removed) is called by its kind ("Rule")."""
    if record is None:
        return change.where
    inside = change.path[2:]
    if not inside:
        return collection_node(loaded, record[0]).item.title
    return schema.SEPARATOR.join(inside)


def current_form(loaded: Loaded, revision: ConfigRevision) -> dict:
    """A revision's document in the current version, for comparing.

    Config stored in today's version is used as stored when it fails the
    current checks or is damaged (stuck config can still be compared,
    ``schema.diff`` showing what it can); older config must upgrade
    cleanly.
    """
    try:
        return storage.upgrade_document(
            loaded.manifest,
            loaded.tree,
            revision.document,
            revision.config_version,
            revision.collections,
        )
    except (storage.Invalid, storage.UpgradeFailed):
        if revision.config_version != loaded.manifest.config_version:
            raise
        return copy.deepcopy(revision.document)


def shown_at(loaded: Loaded, base: int | None) -> dict:
    """The document a submitted form was drawn from: revision ``base`` (the
    page's token, the last revision to change its part, so that part is
    as the page showed it), in today's form. A form is parsed against it,
    not the newest, so which fields were editable and which were left as
    shown is judged as the person saw them, and a save refused as out of
    date (UI-R-004) shows what they submitted. The newest document when
    there is no such revision or it can't be read in today's form."""
    if base and base != loaded.revision.number:
        try:
            return current_form(loaded, storage.revision_of(loaded.name, base))
        except (storage.Refused, storage.UpgradeFailed, storage.Invalid):
            pass
    return loaded.document


def history_words(data: dict) -> str:
    """The History status line's words after a page or Compare is shown."""
    compare = data["compare"]
    if compare and compare.get("problem"):
        return compare["problem"]  # what the page shows, said (UI-R-010)
    if compare:
        return f"Showing the changes in revision {compare['to']}."
    return f"Showing revisions {data['first']}–{data['last']} of {data['total']}."


# ---- The form --------------------------------------------------------------


def form(
    node: schema.Node,
    values: dict,
    *,
    action: str,
    base: int | None,
    tree: schema.Node,
    prefix: str = "",
    errors: dict | None = None,
    stale: storage.OutOfDate | None = None,
    refused: bool = False,
    locked: str = "",
    new: bool = False,
) -> dict:
    """One generated form's state: its fields and their marks, the revision
    token it carries (``base``), and whether it was refused, is out of date
    (``stale``, naming who saved and when) or ``locked`` (with the reason
    Save is unavailable)."""
    found = forms.fields(node, values)
    marks = forms.place(errors or {}, forms.flat(found), prefix, tree)
    summary = forms.mark(found, marks)
    return {
        "fields": found,
        "summary": summary,
        "general": marks.general,
        "problems": len(summary) + len(marks.general),
        "action": action,
        "base": base,
        "refused": refused,
        "stale": {"who": who(stale.who), "when": stale.when} if stale else None,
        "locked": locked,
        "new": new,
    }


DAMAGED_LOCK = (
    "Unavailable: this module's stored settings are damaged. Repair them "
    "first, as the notice at the top of the page says."
)


def lock_reason(loaded: Loaded) -> str:
    """Why nothing but a repair can be saved, added or duplicated (Save,
    Add, Duplicate unavailable with it, UI-R-013), or "": the check storage
    refuses such a change with (``storage.can_change``), so the page and
    the server never disagree. Config not upgraded says so in storage's
    words; damaged config in the page's, which point at its notice."""
    refusal = storage.can_change(loaded.name, loaded.revision)
    if refusal is None:
        return ""
    return DAMAGED_LOCK if refusal.code == "damaged" else refusal.message


def repair(loaded: Loaded) -> dict | None:
    """How damaged config can be repaired, for its notice: the newest
    revision a whole Revert can restore (``None`` if none can), whether
    Reset to defaults is offered (only when the defaults pass today's
    checks), and Reset's form. ``None`` for config that isn't damaged."""
    if not loaded.damage:
        return None
    name = loaded.name
    return {
        "problem": loaded.damage,
        "revision": storage.restorable(name),
        # The check storage refuses a Reset with (only damaged config).
        "reset": storage.can_reset(name, loaded.revision) is None,
        "action": reverse("sync:module-reset", args=[name]),
        "base": loaded.revision.number,
        "next": loaded.revision.number + 1,
        "lost": stored_records(loaded.document, loaded.tree),
    }


def stored_records(document, tree: schema.Node) -> str:
    """What Reset would discard, counted honestly for its confirmation:
    each collection's records ("3 rules"), never an item that isn't a
    record, and "can't be counted" for a collection (or a document) not
    stored as a list (an object)."""
    if not isinstance(document, dict):
        return "the stored settings and records, which can't be counted"
    parts = []
    for key, node in schema.collections(tree).items():
        value = document.get(key, [])
        if isinstance(value, list):
            count = sum(1 for item in value if schema.id_of(item) is not None)
            noun = node.item.title.lower()
            parts.append(f"{count} {noun}{'' if count == 1 else 's'}")
        else:
            parts.append(f"the stored {node.title.lower()}, which can't be counted")
    return "; ".join(parts) or "no records"


def readonly(node: schema.Node, value, whole: str) -> list[dict]:
    """Damaged config shown with no inputs: each field's title and its
    value in words, read as tolerantly as Compare reads it
    (``forms.summary``: a part not in its field's shape is "can't be shown
    (stored as …)"). ``whole`` names the value when it isn't an object."""
    if not isinstance(value, dict):
        return [{"title": whole, "value": schema.unreadable(value)}]
    names = set(schema.collections(node)) if node.kind == "group" else set()
    return [
        {"title": child.title, "value": forms.summary(value.get(child.name), child)}
        for child in node.children
        if child.name not in names
    ]


# ---- Page contexts ---------------------------------------------------------


def module_row(manifest: Manifest) -> dict:
    """One module's line on the Modules page (and its switch)."""
    state = ModuleState.objects.filter(module=manifest.name).first()
    # The check storage refuses turning on with (UI-R-013); off is always
    # allowed.
    on_refused = storage.can_enable(manifest.name)
    return {
        "name": manifest.name,
        "title": manifest.title,
        "description": manifest.description,
        "enabled": bool(state and state.enabled),
        "upgrade_error": state.upgrade_error if state else "",
        "on_unavailable": on_refused.message if on_refused else "",
        "url": reverse("sync:module", args=[manifest.name]),
    }


def module_context(request, loaded: Loaded, *, tab="settings", state=None) -> dict:
    """The module page: the switch, the module-level form (``state`` when a
    save was refused, else as saved), the record lists and History."""
    name = loaded.name
    collections = list(schema.collections(loaded.tree))
    locked = lock_reason(loaded)
    if state is None and not loaded.damage:
        state = form(
            loaded.tree,
            storage.module_part(loaded.document, collections),
            action=reverse("sync:module", args=[name]),
            # As of the revision shown, not a fresh read (UI-R-004).
            base=storage.module_base(name, loaded.revision.number),
            tree=loaded.tree,
            locked=locked,
        )
    paging = Paging.of(request)
    path = reverse("sync:module", args=[name])
    return {
        "title": loaded.manifest.title,
        "current": f"module:{name}",
        "kind": "module",
        "module": module_row(loaded.manifest),
        "subject": loaded.manifest.title,
        "problem": loaded.problem,
        "repair": repair(loaded),
        "form": state,
        "readonly": readonly(
            loaded.tree,
            loaded.document,
            "The settings",
        )
        if loaded.damage
        else None,
        "unavailable": locked,
        # Replaced by the collection table (#2216 task 2.4).
        "collections": [
            {
                "name": key,
                "title": node.title,
                "item": node.item.title,
                "add": reverse("sync:record-new", args=[name, key]),
                "unavailable": locked,
                **record_links(loaded, key, node),
            }
            for key, node in schema.collections(loaded.tree).items()
        ],
        "history": history(path, loaded, paging),
        "tab": tab,
        "url": path + paging.query("history" if tab == "history" else None),
        "revert": {
            "action": reverse("sync:module-revert", args=[name]),
            "base": loaded.revision.number,
            "next": loaded.revision.number + 1,
        },
    }


def record_links(loaded: Loaded, key: str, node: schema.Node) -> dict:
    """One collection's records for the interim list: ``records`` (label
    and address) and ``unlisted``, why none can be listed. Config that
    isn't upgraded is in its old shape (where today's collection may be a
    flag, or a dict), and config that fails today's checks may hold an
    item that isn't a record; either is listed as far as it can be, never
    a failed page: an item without a usable id is left out."""
    if not loaded.writable:
        return {
            "records": [],
            "unlisted": f"{node.title} can't be listed until this module's "
            "settings are upgraded.",
        }
    value = schema.fields_of(loaded.document).get(key, [])
    if not isinstance(value, list):  # damaged: the notice above says so
        return {
            "records": [],
            "unlisted": f"{node.title} can't be listed: they aren't stored as "
            "a list, which the notice above explains.",
        }
    records = []
    for index, record in enumerate(value):
        record_id = record.get("id") if isinstance(record, dict) else None
        if not isinstance(record_id, str):
            continue
        try:
            url = reverse("sync:record", args=[loaded.name, key, record_id])
        except NoReverseMatch:  # an id no address can hold ("", "a/b")
            continue
        records.append({"label": schema.label(record, node, index), "url": url})
    return {"records": records, "unlisted": ""}


def record_context(
    request, loaded, collection, record_id, *, tab="settings", state=None
):
    """A record's page: its form (``state`` when a save was refused) and
    the revisions that changed it."""
    node = collection_node(loaded, collection)
    index, record = storage.find(loaded.document, collection, record_id)
    if record is None:
        raise Http404
    name = loaded.name
    url = reverse("sync:record", args=[name, collection, record_id])
    # As of the revision shown, not a fresh read: a save between the two
    # reads would otherwise pair old values with a new token (UI-R-004).
    token = storage.record_base(name, record_id, loaded.revision.number)
    locked = lock_reason(loaded)
    if state is None and not loaded.damage:
        state = form(
            node.item,
            record,
            action=url,
            base=token,
            tree=loaded.tree,
            prefix=f"{collection}.{index}.",
            locked=locked,
        )
    label = schema.label(record, node, index)
    paging = Paging.of(request)
    return {
        "title": label,
        "current": f"module:{name}",
        "kind": "record",
        "module": module_row(loaded.manifest),
        "collection": {
            "name": collection,
            "title": node.title,
            "item": node.item.title,
        },
        "subject": label,
        "problem": loaded.problem,
        "repair": repair(loaded),
        "form": state,
        "readonly": readonly(node.item, record, label) if loaded.damage else None,
        "unavailable": locked,
        "history": history(url, loaded, paging, (collection, record_id)),
        "tab": tab,
        "url": url + paging.query("history" if tab == "history" else None),
        "duplicate": reverse("sync:record-new", args=[name, collection])
        + "?"
        + urlencode({"from": record_id}),
        "revert": {
            "action": reverse("sync:record-revert", args=[name, collection, record_id]),
            "base": token,
            "next": loaded.revision.number + 1,
        },
    }


def new_context(request, loaded, collection, *, source=None, state=None):
    """The page that adds a record: its defaults, or (Duplicate) a copy of
    ``source`` with the fields marked ``unique`` left empty."""
    node = collection_node(loaded, collection)
    name = loaded.name
    locked = lock_reason(loaded)
    if state is None and not loaded.damage:
        values = forms.blank_unique(node.item, source) if source else {}
        values.pop("id", None)
        state = form(
            node.item,
            values,
            action=reverse("sync:record-new", args=[name, collection]),
            base=None,
            tree=loaded.tree,
            locked=locked,
            new=True,
        )
    if state is not None:
        state["source"] = source.get("id") if source else ""
    if state is not None and source and "source_base" not in state:
        # The copy's revision token: Add refuses it if the source has
        # changed since (storage.add_record).
        state["source_base"] = storage.record_base(
            name, source["id"], loaded.revision.number
        )
    title = f"New {node.item.title.lower()}"
    return {
        "title": title,
        "current": f"module:{name}",
        "kind": "new",
        "module": module_row(loaded.manifest),
        "collection": {
            "name": collection,
            "title": node.title,
            "item": node.item.title,
        },
        "subject": title,
        "problem": loaded.problem,
        "repair": repair(loaded),
        "form": state,
        "readonly": [] if loaded.damage else None,
        "unavailable": locked,
        "url": request.get_full_path(),
    }


def regions(name: str) -> dict:
    """The regions a module's pages answer for."""
    return {"cf-region": REGION, "history-region": HISTORY, f"switch-{name}": SWITCH}


def answer(request, loaded, context, *, status=200, status_text=None):
    """The page, or the region the helper asked for."""
    return inplace.respond(
        request,
        PAGE_TEMPLATE,
        context,
        regions=regions(loaded.name),
        status=status,
        status_text=status_text,
    )


def tab_of(request) -> str:
    """The tab the address asks for."""
    return "history" if request.GET.get("tab") == "history" else "settings"


def saved_words(revision, verb="Saved") -> str:
    """The status line after a change: the new revision, or nothing done."""
    if revision is None:
        return "Nothing changed: these settings were already saved."
    return f"{verb} as revision {revision.number}; the next run uses it."


# ---- Views -----------------------------------------------------------------


@require_safe
def modules_list(request):
    """The Modules page: every installed module and whether it is on."""
    rows = [module_row(manifest) for manifest in registry.all()]
    return inplace.respond(
        request,
        LIST_TEMPLATE,
        {"title": "Modules", "current": "modules", "modules": rows},
        regions={f"switch-{row['name']}": SWITCH for row in rows},
    )


# Why a page that showed a module's settings can't act on them after its
# switch's retry saved an upgrade: the switch's status line, and the reason
# its page's actions are unavailable (switch.html, config-form.js).
UPGRADED_RELOAD = (
    "Its settings were upgraded to the new version; reload the page to see "
    "and edit them."
)


@require_POST
def module_enabled(request, name):
    """Turn a module on or off (UI-R-016: the switch is the choice, so it
    saves on change). Turning on retries a failed config upgrade first and
    is refused, with the reason, while it still fails.

    The answer is only ever the switch's own region. When the retry saved
    the upgrade as a revision, the page around the switch shows settings
    no longer stored, so the switch says so with a Reload link, and its
    page makes Save, Revert, Reset, Add and Duplicate unavailable with
    that reason (config-form.js); edits typed there stay, and a save from
    it would be refused as out of date anyway (UI-R-004)."""
    try:
        manifest = registry.get(name)
    except registry.UnknownModule:
        raise Http404 from None
    on = request.POST.get("on") == forms.ON
    try:
        upgraded = storage.set_module_enabled(name, on, actor=actor(request))
    except storage.Refused as error:
        return refusal(request, error)
    if not inplace.is_script_request(request):
        return HttpResponseRedirect(previous_page(request), status=303)
    if upgraded:
        words = f"Turned on. {UPGRADED_RELOAD}"
    else:
        words = f"Saved: {manifest.title} is {'on' if on else 'off'}."
    return inplace.respond(
        request,
        LIST_TEMPLATE,
        {
            "module": module_row(manifest),
            "reload": UPGRADED_RELOAD if upgraded else "",
        },
        regions={f"switch-{name}": SWITCH},
        status_text=words,
    )


@require_http_methods(["GET", "HEAD", "POST"])
def module_page(request, name):
    """A module's page; a POST saves its module-level settings."""
    loaded = load(name)
    if request.method != "POST":
        context = module_context(request, loaded, tab=tab_of(request))
        status = (
            history_words(context["history"])
            if inplace.region(request) == "history-region"
            else None
        )
        return answer(request, loaded, context, status_text=status)
    collections = list(schema.collections(loaded.tree))
    base = number(request.POST.get("base"))
    stored = storage.module_part(shown_at(loaded, base), collections)
    part = forms.parse(loaded.tree, request.POST, stored)
    action = reverse("sync:module", args=[name])

    def refused(status, words, **outcome):
        """The page again with the submitted values and the refusal."""
        state = form(
            loaded.tree,
            part,
            action=action,
            base=base,
            tree=loaded.tree,
            refused=True,
            **outcome,
        )
        return answer(
            request,
            loaded,
            module_context(request, loaded, state=state),
            status=status,
            status_text=words,
        )

    try:
        revision = storage.save(name, part, actor=actor(request), base=base or 0)
    except storage.OutOfDate as error:
        return refused(409, error.message, stale=error)
    except storage.Invalid as error:
        return refused(400, REFUSED, errors=error.errors)
    except storage.Refused as error:
        return refusal(request, error)
    if not inplace.is_script_request(request):
        return HttpResponseRedirect(action, status=303)
    return answer(
        request,
        (fresh := load(name)),
        module_context(request, fresh),
        status_text=saved_words(revision),
    )


@require_POST
def module_revert(request, name):
    """Restore one revision of the whole module, as a new revision."""
    load(name)
    return revert(request, name, None, reverse("sync:module", args=[name]))


@require_POST
def module_reset(request, name):
    """Reset damaged config to the module's defaults, as a new revision
    (the damage notice offers it, behind a confirmation)."""
    load(name)
    url = reverse("sync:module", args=[name])
    base = number(request.POST.get("base"))
    try:
        revision = storage.reset(name, actor=actor(request), base=base or 0)
    except storage.Refused as error:
        return refusal(request, error)
    if not inplace.is_script_request(request):
        return HttpResponseRedirect(url, status=303)
    fresh = load(name)
    return answer(
        request,
        fresh,
        module_context(request, fresh),
        status_text=saved_words(revision, "Reset to the defaults. Saved"),
    )


@require_http_methods(["GET", "HEAD", "POST"])
def record_page(request, name, collection, record_id):
    """A record's page; a POST saves the record."""
    loaded = load(name)
    if request.method != "POST":
        context = record_context(
            request, loaded, collection, record_id, tab=tab_of(request)
        )
        status = (
            history_words(context["history"])
            if inplace.region(request) == "history-region"
            else None
        )
        return answer(request, loaded, context, status_text=status)
    node = collection_node(loaded, collection)
    index, record = storage.find(loaded.document, collection, record_id)
    if record is None:
        return refusal(request, storage.Refused("not_found", storage.NOT_FOUND))
    base = number(request.POST.get("base"))
    _, then = storage.find(shown_at(loaded, base), collection, record_id)
    part = forms.parse(node.item, request.POST, then or record)
    url = reverse("sync:record", args=[name, collection, record_id])

    def refused(status, words, **outcome):
        """The page again with the submitted values and the refusal."""
        state = form(
            node.item,
            part,
            action=url,
            base=base,
            tree=loaded.tree,
            prefix=f"{collection}.{index}.",
            refused=True,
            **outcome,
        )
        return answer(
            request,
            loaded,
            record_context(request, loaded, collection, record_id, state=state),
            status=status,
            status_text=words,
        )

    try:
        revision = storage.save_record(
            name, collection, record_id, part, actor=actor(request), base=base or 0
        )
    except storage.OutOfDate as error:
        return refused(409, error.message, stale=error)
    except storage.Invalid as error:
        return refused(400, REFUSED, errors=error.errors)
    except storage.Refused as error:
        return refusal(request, error)
    if not inplace.is_script_request(request):
        return HttpResponseRedirect(url, status=303)
    fresh = load(name)
    return answer(
        request,
        fresh,
        record_context(request, fresh, collection, record_id),
        status_text=saved_words(revision),
    )


@require_http_methods(["GET", "HEAD", "POST"])
def record_new(request, name, collection):
    """Add a record: the form with its defaults, or Duplicate's copy
    (``?from=<id>``); a POST adds it under a new id, and the page becomes
    the new record's (the helper puts its address in the bar)."""
    loaded = load(name)
    node = collection_node(loaded, collection)
    source_id = (
        request.POST.get("from")
        if request.method == "POST"
        else request.GET.get("from")
    )
    source = None
    source_base = number(request.POST.get("from_base"))
    if source_id:
        # On Add, the copy is of the source as the page showed it (its
        # base), and storage refuses it if the source changed since.
        shown = loaded.document
        if request.method == "POST":
            shown = shown_at(loaded, source_base)
        _, source = storage.find(shown, collection, source_id)
        if source is None:
            if request.method == "POST":
                return refusal(request, storage.Refused("not_found", storage.NOT_FOUND))
            raise Http404
    if request.method != "POST":
        return answer(
            request, loaded, new_context(request, loaded, collection, source=source)
        )
    # The read-only fields (unions, until #2216's phase 3) come from the
    # record being duplicated, else their defaults; as on the page, its
    # fields marked unique are not copied (an id is never copied either).
    stored = forms.blank_unique(node.item, source) if source else {}
    stored.pop("id", None)
    part = forms.parse(node.item, request.POST, stored)
    position = len(storage.items_of(loaded.document, collection))
    try:
        revision, record_id = storage.add_record(
            name,
            collection,
            part,
            actor=actor(request),
            source=(source_id, source_base or 0) if source else None,
        )
    except storage.Invalid as error:
        state = form(
            node.item,
            part,
            action=reverse("sync:record-new", args=[name, collection]),
            base=None,
            tree=loaded.tree,
            prefix=f"{collection}.{position}.",
            errors=error.errors,
            refused=True,
            new=True,
        )
        state["source_base"] = source_base
        return answer(
            request,
            loaded,
            new_context(request, loaded, collection, source=source, state=state),
            status=400,
            status_text=REFUSED,
        )
    except storage.Refused as error:
        return refusal(request, error)
    url = reverse("sync:record", args=[name, collection, record_id])
    if not inplace.is_script_request(request):
        return HttpResponseRedirect(url, status=303)
    fresh = load(name)
    # The answer is the new record's page; config-form.js puts its address
    # (the region's data-url) in the bar.
    return answer(
        request,
        fresh,
        record_context(request, fresh, collection, record_id),
        status_text=saved_words(revision, "Added"),
    )


@require_POST
def record_revert(request, name, collection, record_id):
    """Restore one record as it was in a revision, as a new revision."""
    loaded = load(name)
    collection_node(loaded, collection)
    url = reverse("sync:record", args=[name, collection, record_id])
    return revert(request, name, (collection, record_id), url)


def revert(request, name, record, url):
    """Revert (the module, or one record) and answer with the page on its
    History tab, saying which revision was restored as which."""
    wanted = number(request.POST.get("number"))
    base = number(request.POST.get("base"))
    if wanted is None or base is None:
        return refusal(
            request, storage.Refused("invalid", "Choose a revision to revert to.")
        )
    try:
        revision = storage.revert(
            name, wanted, actor=actor(request), base=base, record=record
        )
    except storage.Refused as error:
        return refusal(request, error)
    if not inplace.is_script_request(request):
        return HttpResponseRedirect(url + "?tab=history", status=303)
    fresh = load(name)
    if record is None:
        context = module_context(request, fresh, tab="history")
    else:
        context = record_context(request, fresh, *record, tab="history")
    words = (
        f"Nothing changed: revision {wanted} matches the current settings."
        if revision is None
        else f"Reverted to revision {wanted}. Saved as revision {revision.number}; "
        "the next run uses it."
    )
    return answer(request, fresh, context, status_text=words)
