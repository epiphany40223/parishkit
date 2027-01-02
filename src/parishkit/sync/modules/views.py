"""The generated module pages (Sync UI spec, "Configuration form"; #2216).

* **Modules** (``/modules/``): every installed module, with an On/Off switch
  that saves on change (UI-R-016) in place (UI-R-010).
* **A module** (``/modules/<name>/``): its module-level settings form,
  each collection's table (search, the Show filter, sorting and paging, in
  the address; Turn on, Turn off and Delete as one revision with Undo,
  ``<collection>/bulk/`` and ``<collection>/undo/``), and its History.
* **A record** (``/modules/<name>/<collection>/<id>/``): one record's form
  and its History; ``new/`` adds one, and ``new/?from=<id>`` duplicates one
  (fields marked ``unique`` left empty).

Every page is one region (``cf-region``) that a save or revert answers
with, so the form, History and revision tokens stay in step; History's
paging and Compare answer with its own region, and each collection table's
reads and changes with its own (``ct-<collection>``). Changes go through
``storage``, which refuses a stale revision token (409, naming who saved
last and when, UI-R-004), an invalid document (400, with the messages on
the fields, UI-R-015) and any change during an update (503, UI-R-013).
Only the in-place helper gets JSON refusals (UI-R-003); a browser posting
a form itself gets a page or a redirect.
"""

import copy
import re
from dataclasses import dataclass
from functools import partial, wraps
from urllib.parse import urlencode

from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.utils.timesince import timesince
from django.views.decorators.cache import never_cache
from django.views.decorators.http import (
    require_http_methods,
    require_POST,
    require_safe,
)

from parishkit.sync import inplace, maintenance
from parishkit.sync.accounts.models import AllowlistEntry
from parishkit.sync.core import credentials_page
from parishkit.sync.core.shell import previous_page
from parishkit.sync.secrets import slots

from . import (
    forms,
    lookups,
    needs,
    pickers,
    references,
    registry,
    runs,
    schema,
    storage,
    table,
)
from .manifest import Manifest
from .models import SYSTEM, ConfigRevision, ModuleState
from .table import number

LIST_TEMPLATE = "sync/modules/list.html"
PAGE_TEMPLATE = "sync/modules/page.html"
REGION = "sync/modules/region.html"
HISTORY = "sync/modules/history.html"
SWITCH = "sync/modules/switch.html"
TABLE = "sync/modules/table.html"
CHECK = "sync/modules/check_state.html"
CHECK_PROGRESS = "sync/modules/check_progress.html"
PICKER_STATE = "sync/modules/picker_state.html"
# The name of the form's second button, which previews instead of saving.
PREVIEW = "preview"

ROWS = ("25", "50", "100", "all")
SYSTEM_NAME = "ParishKit Sync"
# The HTTP status of each refusal code; any other is a conflict with the
# module's state (409): an upgrade that still fails, an unrevertable
# revision, config not upgraded.
STATUS = {
    "out_of_date": 409,
    "not_found": 404,
    "invalid": 400,
    "too_soon": 429,
    "maintenance": 503,
}
REFUSED = "Not saved: fix the problems shown, then save again."
NO_PREVIEW = "No Preview: fix the problems shown, then preview again."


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


def load_manifest(name: str) -> Manifest:
    """Module ``name``'s manifest; 404 for a module not installed."""
    try:
        return registry.get(name)
    except registry.UnknownModule:
        raise Http404 from None


def load(name: str) -> Loaded:
    """Module ``name``'s newest config; 404 for a module not installed."""
    manifest = load_manifest(name)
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


# ---- Refusals ----------------------------------------------------------------


def worded(message: str, previewing: bool) -> str:
    """A refusal's words, which speak of a save, as Preview says them."""
    return message.replace("Not saved:", "No Preview:", 1) if previewing else message


def unfixed(previewing: bool) -> str:
    """The status line of a form with problems in it."""
    return NO_PREVIEW if previewing else REFUSED


def new_id_of(post) -> str:
    """The id that an Add page was opened with, or one made now."""
    sent = post.get("new_id", "")
    return sent if re.fullmatch("[0-9a-f]{32}", sent) else schema.new_id()


def refusal(request, error: storage.Refused, previewing: bool = False):
    """Answer a change storage refused, or a Preview of it: JSON for the
    in-place helper (shown on the control's status line), a page for a browser
    posting itself.

    Out of date names who saved last and how long ago (UI-R-004): the
    helper's status line is text, so a clock time there would be in the
    server's zone rather than the browser's (UI-R-018).
    """
    if error.code == "maintenance":
        return maintenance.refusal(request)
    message = worded(error.message, previewing)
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
        defaults = {"tab": "settings", "rows": "25", "page": 1}
        kept = {
            key: value
            for key, value in values.items()
            if value not in (None, "") and defaults.get(key) != value
        }
        return "?" + urlencode(kept) if kept else ""


def history(
    path: str, loaded: Loaded, paging: Paging, record=None, keep: str = ""
) -> dict:
    """The History tab: one page of the revision table and, when asked,
    one revision compared with the one before it. ``keep`` is the rest of
    the page's address (its tables' views), which History's address keeps
    (UI-R-012).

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
        "url": address(path, view.query("history")[1:], keep),
    }


def address(path: str, *queries: str) -> str:
    """``path`` with the non-empty ``queries`` joined into its query."""
    query = "&".join(part for part in queries if part)
    return path + ("?" + query if query else "")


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
    document: dict | None = None,
    stale: storage.OutOfDate | None = None,
    refused: bool = False,
    locked: str = "",
    new: bool = False,
    keys: dict | None = None,
    manifest: Manifest,
    picks: pickers.Picks | None = None,
    previewing: bool = False,
    tried: int | None = None,
    unchanged: bool = False,
) -> dict:
    """One generated form's state: its fields and their marks, the revision
    token it carries (``base``), and whether it was refused, is out of date
    (``stale``, naming who saved and when) or ``locked`` (with the reason
    Save is unavailable). ``keys`` are a refused form's list items
    (``forms.parse``), and ``picks`` what was chosen on it
    (``pickers.sent``). ``previewing`` says that Preview was pressed and not
    Save, and ``tried`` is the run that tries what the form shows, which may
    be ``unchanged`` from what is saved."""
    uses = [*schema.references_in(values, node), *schema.references_in(document, tree)]
    with references.naming(uses):
        found = forms.fields(node, values, keys=keys)
        pickers.dress(found, manifest, pickers.Picks() if picks is None else picks)
        marks = forms.place(errors or {}, forms.flat(found), prefix, tree, document)
    summary = forms.mark(found, marks)
    return {
        "fields": found,
        "summary": summary,
        "general": marks.general,
        "problems": len(summary) + len(marks.general),
        "action": action,
        "base": base,
        "refused": refused and not unchanged,
        "stale": {"who": who(stale.who), "when": stale.when} if stale else None,
        "locked": locked,
        "new": new,
        "previewing": previewing,
        "tried": tried,
    }


def draws_the_form(request, name: str) -> bool:
    """Whether an answer has the form in it, and not one table, History's
    paging or the switch. Only then is it asked what Preview needs."""
    return regions(name).get(inplace.region(request), REGION) == REGION


def preview_part(request, name: str, record: str = "") -> dict:
    """Why Preview can't be used now, and what the last one of ``record``
    found, where they are shown."""
    if not draws_the_form(request, name):
        return {}
    lacking = runs.preview_lacking(name)
    return runs.preview(name, record, actor(request)) | {"preview_lacking": lacking}


@never_cache
@require_safe
def preview_panel(request, name):
    """The Preview panel of a record, or of the module's own settings, for its
    reads of itself and for its pages. It opens no credential."""
    try:
        registry.get(name)
    except registry.UnknownModule:
        raise Http404 from None
    page = number(request.GET.get("page")) or 1
    return runs.preview_answer(request, name, request.GET.get("record", ""), page)


def previewed(request, edit: storage.Edit, again):
    """Ask for a Preview of what the form shows (``edit``) and show the form
    as it was sent, which is saved as little as before, with the panel."""
    run = runs.start_preview(edit, actor(request))
    unchanged = runs.tries_what_is_saved(run)
    return again(200, "Asked for.", tried=run.pk, unchanged=unchanged)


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


def named(context):
    """A page's context, built with the names of every reference in the
    module's config asked for once, however many the page shows."""

    @wraps(context)
    def build(request, loaded: Loaded, *args, **kwargs):
        """Ask, then build the context."""
        uses = schema.references_in(loaded.document, loaded.tree)
        with references.naming(uses):
            return context(request, loaded, *args, **kwargs)

    return build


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


@named
def module_context(request, loaded: Loaded, *, tab="settings", state=None) -> dict:
    """The module page: the switch, the module-level form (``state`` when a
    save was refused, else as saved), each collection's table in the view
    the address names, and what ``page_state`` gives (History, the revert
    and reset tokens, every action's lock). Every request from the page
    carries the page's address (module-requests.js), writes included, so
    any answer shows the tables and History as the page showed them."""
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
            manifest=loaded.manifest,
        )
    # One read of who changed each record last, for every table's tokens:
    # as of the revision shown, so a token never runs ahead of its row.
    touches = storage.last_touches(name, loaded.revision.number)
    tables = [
        collection_table(loaded, key, node, request.GET, lock=locked, touches=touches)
        for key, node in schema.collections(loaded.tree).items()
    ]
    views = "&".join(t["query"] for t in tables if t["query"])
    page = page_state(request, loaded, tab=tab, keep=views)
    # Only the whole page shows the credentials and Check now.
    whole = draws_the_form(request, name)
    if whole:
        nodes = schema.collections(loaded.tree)
        for shown in tables:
            key = shown["key"]
            shown["check"] = check_bar(loaded.manifest, key, nodes[key])
    return {
        "title": loaded.manifest.title,
        "current": f"module:{name}",
        "kind": "module",
        "subject": loaded.manifest.title,
        "problem": loaded.problem,
        "form": state,
        "readonly": readonly(
            loaded.tree,
            loaded.document,
            "The settings",
        )
        if loaded.damage
        else None,
        "credentials": credential_rows(loaded.manifest) if whole else [],
        "tables": tables,
        "jobs": runs.schedule(name) if whole else [],
        **preview_part(request, name),
        "tab": tab,
        **page,
    }


def credential_rows(manifest: Manifest) -> list[dict]:
    """The module page's Credentials section: each slot it uses, Sync's own
    (``Manifest.core_credentials``) first, with its state, in the
    Credentials page's words, and the address that fills it. Never a value.
    A slot not set says what a module that is on would do without it, so
    the words hold whichever way the switch is turned meanwhile."""
    used = [
        slots.Owned(slots.CORE, slots.CORE_LABEL, True, name, slots.CORE_SLOTS[name])
        for name in sorted(manifest.core_credentials)
    ]
    used += [
        slots.Owned(manifest.name, manifest.title, True, name, slot)
        for name, slot in sorted(manifest.credentials.items())
    ]
    found = []
    for owned in used:
        status = slots.status(owned.owner, owned.name)
        found.append(
            {
                "label": owned.slot.label,
                "credential": status.credential,
                "badge": credentials_page.status_badge(status),
                "notes": credentials_page.status_notes(owned, status),
                "url": slots.binding_url(owned.owner, owned.name),
            }
        )
    return found


# Why a page can't act on a module's settings once a read found them
# changed in a way its own controls don't show (damaged, upgraded, or no
# longer damaged): the reload lock's words (config-form.js), as after the
# switch's upgrade (UPGRADED_RELOAD).
STATE_RELOAD = (
    "This module's stored settings changed since this page was opened; "
    "reload the page to see them and what can be changed now."
)


def page_state(request, loaded: Loaded, *, tab: str, keep: str) -> dict:
    """Everything on a module's page that depends on its newest revision,
    besides the form and the tables: History, the Revert and Reset tokens,
    the switch, and every action's lock and reason (``unavailable``, from
    ``lock_reason``; ``state``, its storage code). The page's own answers
    (Save, Revert, Reset) and a table's (its reads and writes, which put
    History, the tokens and, after a change of ``state``, the switch in
    place: table.html) both come from here, so they can't disagree.

    ``state`` is "ok", "not_upgraded" or "damaged". A table read names the
    state its page shows (``shown``); when the config is in another now,
    ``reload`` gives the words every action is then unavailable with
    (config-form.js's reload lock, UI-R-013): the form, the notices and the
    tables' own controls were drawn for the other state. Only a table's
    region read (a GET) is asked that way: a full page (an address with
    ``shown`` in it, bookmarked or from a read made without script), any
    other region, and a table's writes (bulk, Delete, Undo: POSTs that
    carry the page's address, which may still hold ``shown``) are drawn
    for the state now, so ``shown`` means nothing there.
    """
    name = loaded.name
    path = reverse("sync:module", args=[name])
    refused = storage.can_change(name, loaded.revision)
    code = refused.code if refused else "ok"
    asked = inplace.region(request) or ""
    read = request.method == "GET" and asked.startswith("ct-")
    shown = request.GET.get("shown") if read else None
    paging = Paging.of(request)
    return {
        "module": module_row(loaded.manifest),
        "repair": repair(loaded),
        "unavailable": lock_reason(loaded),
        "state": code,
        "reload": STATE_RELOAD if shown and shown != code else "",
        "history": history(path, loaded, paging, keep=keep),
        "url": address(path, paging.query(tab)[1:], keep),
        "revert": {
            "action": reverse("sync:module-revert", args=[name]),
            "base": loaded.revision.number,
            "next": loaded.revision.number + 1,
        },
    }


# ---- The collection table (Sync UI spec, "Collection table") ----------------


def collection_table(
    loaded: Loaded,
    key: str,
    node: schema.Node,
    params,
    *,
    lock: str,
    touches: dict,
) -> dict:
    """One collection's table (#2216 task 2.4): the view ``params`` (the
    page's address) names, its page of rows, and what its controls need.

    ``lock`` is why no change can be made (``lock_reason``: config not
    upgraded, or damaged), the reason storage refuses them with, so every
    action is unavailable with it (UI-R-013). Damaged config shows no
    action at all but its repair (``writable`` false). Config not
    upgraded is in its old shape (where today's collection may be a flag,
    or a dict), and damaged config may hold no list: then no row is
    listed, never a failed page, and ``unlisted`` says why. Each row
    carries its revision token, which a bulk change or Delete sends back
    (UI-R-004).
    """
    name = loaded.name
    item = node.item
    enabled = table.has_enabled(item)
    prefix = prefix_of(loaded, key)
    can_check = bool(lookups.kinds_for(loaded.manifest, item))
    broken = table.broken_uses(loaded.document, key, node, can_check=can_check)
    offered = table.filters(enabled, broken is not None)
    view = table.read_view(params, prefix, table.sort_keys(item), offered)
    noun = item.title.lower()
    nouns = f"{noun}s"
    unlisted = ""
    rows = []
    if not loaded.writable:
        unlisted = (
            f"{node.title} can't be listed until this module's settings are upgraded."
        )
    elif not isinstance(schema.fields_of(loaded.document).get(key, []), list):
        unlisted = (
            f"{node.title} can't be listed: they aren't stored as a list, which "
            "the notice above explains."
        )
    else:
        rows = table.rows_of(name, key, node, loaded.document, touches, who, broken)
    matched = table.matching(rows, view)
    page = table.paged(table.sorted_rows(matched, view), view)
    view.page = page.page
    filtered = bool(view.q) or view.status != table.ALL
    counts = {
        table.ALL: len(rows),
        table.BROKEN: sum(1 for row in rows if row.broken),
        table.OFF_ONLY: sum(1 for row in rows if row.state == table.OFF),
    }
    if matched:
        showing = f"Showing {page.first}–{page.last} of {len(matched)}"
        showing += f" ({len(rows)} in all)" if filtered else ""
    else:
        showing = f"No {nouns} shown"
    shown_headings = headings(item, view)
    # None when nobody can tell yet what is broken (``references``) and the
    # page can't ask either.
    notice = (
        table.broken_notice(rows, noun, item, broken)
        if table.BROKEN in offered and not unlisted
        else None
    )
    return {
        "key": key,
        "title": node.title,
        "item": item.title,
        "noun": noun,
        "nouns": nouns,
        "prefix": prefix,
        "subject": loaded.manifest.title,
        "region": f"ct-{key}",
        "path": reverse("sync:module", args=[name]),
        "query": view.query(prefix),
        # The view's names in the address, which a read owns (sends
        # itself) rather than carrying them from the page's address; the
        # no-script search's mark too, which a read never sends.
        "owns": " ".join(prefix + part for part in (*table.VIEW_KEYS, table.SEARCHED)),
        "view": view,
        "sort": view.sort_value(),
        "headings": shown_headings,
        # Every column: the headings, the selection and the actions.
        "width": len(shown_headings) + 2,
        "rows": page.rows,
        "has_enabled": enabled,
        # The Show filter's choices, with their counts; only All: no filter.
        "filters": [
            {"value": value, "title": value.capitalize(), "count": counts[value]}
            for value in offered
        ]
        if len(offered) > 1
        else [],
        "broken": notice,
        "showing": showing,
        "page": page.page,
        "previous": page.page - 1 if page.page > 1 else None,
        "next": page.page + 1 if page.page < page.pages else None,
        "sizes": table.SIZES,
        "empty": None
        if page.rows
        else empty(view, rows, noun, nouns, unlisted, lock, notice),
        "idle": idle_reason(lock, rows, page.rows, nouns, noun, enabled),
        "lock": lock,
        "writable": not loaded.damage,
        "unlisted": unlisted,
        "add": reverse("sync:record-new", args=[name, key]),
        "bulk": reverse("sync:table-bulk", args=[name, key]),
        "undo": reverse("sync:table-undo", args=[name, key]),
    }


def check_bar(manifest: Manifest, key: str, node: schema.Node) -> dict | None:
    """Check now under a table's notice (check.html), or ``None`` when no
    service can be asked about what its records refer to: why it is
    unavailable, if it is, where its credentials are chosen, and the check
    that is out now, whoever asked for it."""
    kinds = lookups.kinds_for(manifest, node.item)
    if not kinds:
        return None
    reason, used = "", {}
    for _, owner, name in kinds:
        used[owner, name] = pickers.slot_of(owner, name)
        reason = reason or used[owner, name]["reason"]
    out = [lookups.out(manifest.name, kind) for kind, _, _ in kinds]
    return {
        "reason": reason,
        "slots": list(used.values()),
        "action": reverse("sync:table-check", args=[manifest.name, key]),
        **progress(manifest.name, key, [each for each in out if each]),
    }


def progress(name: str, key: str, out: list) -> dict:
    """How the lookups ``out`` for table ``key`` stand, as one: what
    check_progress.html says, and the address that says it again (``poll``).
    One that this process doesn't know (``None``) was interrupted."""
    ids = [("id", each.id) for each in out if each]
    path = reverse("sync:table-check", args=[name, key])
    waiting = [each for each in out if each and not each.over]
    if waiting:
        state = lookups.RUNNING
        words = f"Checking {' and '.join(each.where for each in waiting)}…"
    elif None in out or any(each.state == lookups.FAILED for each in out):
        state = lookups.FAILED
        words = " ".join(
            each.words if each else lookups.INTERRUPTED
            for each in out
            if not each or each.state == lookups.FAILED
        )
    else:
        state = "unsure" if any(each.unsure for each in out) else lookups.DONE
        words = " ".join(each.words for each in out)
    return {
        "key": key,
        "poll": f"{path}?{urlencode(ids)}" if ids else "",
        "state": state,
        "words": words,
    }


def prefix_of(loaded: Loaded, key: str) -> str:
    """What a table's names in the address start with: nothing for the
    only collection, else its name and a dot, so views never mix."""
    return "" if len(schema.collections(loaded.tree)) == 1 else f"{key}."


def idle_reason(lock, rows, shown, nouns, noun, enabled) -> str:
    """Why the bulk actions are unavailable before anything is selected
    (UI-R-013), said on the bulk bar's reserved line: the lock storage
    refuses every change with, else no records, else none on this page,
    else that some must be selected. collection-table.js says the same
    until a row is ticked, and the reasons selection brings after."""
    if lock:
        return lock
    if not rows:
        return f"Add a {noun} to use these actions."
    if not shown:
        return f"No {nouns} match, so there is nothing to select."
    if enabled:
        return f"Select {nouns} to turn them on or off, or to delete them."
    return f"Select {nouns} to delete them."


def headings(item: schema.Node, view: table.View) -> list[dict]:
    """The table's sortable column headings, each with its aria-sort, the
    sort a click asks for (ascending first, then the other way) and its
    icon. The first is the record's name, the row header."""
    found = [(table.NAME, item.title, False)]
    found += [(c.name, c.title, c.kind in table.NUMERIC) for c in table.columns(item)]
    found.append((table.CHANGED, "Last change", False))
    if table.has_enabled(item):
        found.append((table.STATUS, "Status", False))
    result = []
    for key, title, numeric in found:
        current = key == view.sort
        result.append(
            {
                "key": key,
                "title": title,
                "numeric": numeric,
                "aria": ("descending" if view.descending else "ascending")
                if current
                else "",
                "icon": ("sort-down" if view.descending else "sort-up")
                if current
                else "sort",
                "next": f"-{key}" if current and not view.descending else key,
            }
        )
    return result


def empty(view, rows, noun, nouns, unlisted, lock, notice) -> dict:
    """Why a table shows no row, and what to do next (UI-R-031): nothing
    listed or stored yet, or nothing matching the search, the Show filter
    or both, naming them and offering to clear them (``action``: what its
    button clears, the search, the filter or both, and its words).
    ``notice`` is the table's, if it has one (``table.broken_notice``)."""
    if unlisted:
        return {"title": unlisted, "text": "", "action": None}
    if not rows:
        return {
            "title": f"No {nouns} yet",
            "text": "" if lock else f"Select Add {noun} to add the first.",
            "action": None,
        }
    total = table.plural(len(rows), noun) + " in all."
    if view.q and view.status != table.ALL:
        return {
            "title": f"No {nouns} that are {view.status} match “{view.q}”",
            "text": f"{total} Select Show all {nouns} to clear the search and "
            "the filter.",
            "action": ("all", f"Show all {nouns}"),
        }
    if view.q:
        return {
            "title": f"No {nouns} match “{view.q}”",
            "text": f"{total} Search looks at each {noun}'s name and the "
            "values in its columns.",
            "action": ("search", "Clear search"),
        }
    if view.status == table.BROKEN and not notice["good"]:
        return {
            "title": f"No {nouns} are known to be broken",
            "text": f"{total} {notice['text']}",
            "action": ("filter", f"Show all {nouns}"),
        }
    if view.status == table.BROKEN:
        return {
            "title": f"No {nouns} are broken",
            "text": f"{total} {notice['none']}",
            "action": ("filter", f"Show all {nouns}"),
        }
    return {
        "title": f"No {nouns} are off",
        "text": f"{total} Every {noun} is on.",
        "action": ("filter", f"Show all {nouns}"),
    }


@named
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
            manifest=loaded.manifest,
        )
    label = schema.label(record, node)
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
        **preview_part(request, name, record_id),
        "tab": tab,
        "url": url + paging.query(tab),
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
            manifest=loaded.manifest,
        )
    if state is not None:
        state["source"] = source.get("id") if source else ""
    if state is not None and source and "source_base" not in state:
        # The copy's revision token: Add refuses it if the source has
        # changed since (storage.add_record).
        state["source_base"] = storage.record_base(
            name, source["id"], loaded.revision.number
        )
    if state is not None:
        state.setdefault("new_id", schema.new_id())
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
        **(preview_part(request, name, state["new_id"]) if state else {}),
        "url": request.get_full_path(),
    }


def regions(name: str) -> dict:
    """The regions a module's pages answer for: the page's, History's, the
    switch's and each collection table's (ct-<collection>)."""
    found = {"cf-region": REGION, "history-region": HISTORY, f"switch-{name}": SWITCH}
    for key in schema.collections(registry.tree(name)):
        found[f"ct-{key}"] = TABLE
    return found


def answer(request, loaded, context, *, status=200, status_text=None):
    """The page, or the region the helper asked for. A collection table's
    region renders the one table it names (``table``), with ``answering``
    set: only an answer swapped in carries the counts and Undo that go
    outside the region (table.html's templates).

    With a Preview in it, which names people, no browser may keep it: Back
    would show it after a day, or to whoever uses the computer next."""
    wanted = inplace.region(request)
    if shown := context.get("preview"):
        other = not shows_what_it_tries(context["form"], shown)
        context = {**context, "preview_other": other}
    for each in context.get("tables", []):
        if each["region"] == wanted:
            context = {**context, "table": each, "answering": True}
    response = inplace.respond(
        request,
        PAGE_TEMPLATE,
        context,
        regions=regions(loaded.name),
        status=status,
        status_text=status_text,
    )
    if shown:
        add_never_cache_headers(response)
    return response


def shows_what_it_tries(state: dict | None, shown: dict) -> bool:
    """Whether a form (``form``) was drawn with just what the Preview that is
    ``shown`` tries: for its press, or from what is saved, if it tries that.
    config-form.js asks the same as the panel reads itself (``noteSince``).
    Damaged settings have no form to tell it from."""
    if state is None:
        return True
    if state["tried"] == shown["each"]["run"].pk:
        return True
    return shown["saved"] and not state["refused"]


def tab_of(request, tabs: tuple = ("history",)) -> str:
    """The tab the address asks for: one of the page's ``tabs``, else its
    first, Settings."""
    wanted = request.GET.get("tab")
    return wanted if wanted in tabs else "settings"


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

    If it needs modules that are off, or is needed by some that are on, the
    answer is the switch as it was with a question in a dialog, whose form
    names those the person was ``told`` of (needs.py).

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
    told = request.POST.getlist("told")
    context, status = {}, 200
    try:
        done = storage.set_module_enabled(name, on, actor=actor(request), told=told)
    except storage.Ask as error:
        if not inplace.is_script_request(request):
            return refusal(request, error)
        context["ask"] = needs.question(name, on, error.others)
        if on:
            context["ask"]["notes"] = lacking(error.others)
        # Asked again in the open dialog, as others are concerned by now.
        words, status = (needs.CHANGED, 409) if told else ("", 200)
    except storage.Refused as error:
        return refusal(request, error)
    else:
        if not inplace.is_script_request(request):
            return HttpResponseRedirect(previous_page(request), status=303)
        words = needs.outcome(name, on, done.changed)
        if done.upgraded:
            alone = done.changed == (manifest,)
            words = f"{'Turned on.' if alone else words} {UPGRADED_RELOAD}"
            context["reload"] = UPGRADED_RELOAD
        # Each that the question named has its switch drawn again, changed or not:
        # somebody else may have turned it on or off since the page was drawn.
        named = [each for each in registry.all() if each.name in told]
        context["others"] = [module_row(each) for each in named if each != manifest]
        context["answered"] = bool(told)
    return inplace.respond(
        request,
        LIST_TEMPLATE,
        {"module": module_row(manifest), **context},
        regions={f"switch-{name}": SWITCH},
        status=status,
        status_text=words,
    )


def lacking(modules) -> list[str]:
    """What is said of each of these modules that has no credential yet."""
    said = (runs.credential_lacking(each.name) for each in modules)
    return [f"{words} Until then its runs fail." for words in said if words]


def every_problem(loaded: Loaded, document: dict, wrong: dict, part: str = "") -> dict:
    """The marks for a form that holds IDs nobody looked up (``wrong``:
    ``pickers.unknown``), with whatever else is wrong in it, so that the
    person sees all of it at once. ``document`` is what the save would make,
    and ``part`` the place of the form's record in it ("" for the module's
    own fields)."""
    marks = {part + path: text for path, text in wrong.items()}
    if lock_reason(loaded):
        return marks  # nothing of it can be saved, whatever the fields hold
    records = schema.collections(loaded.tree)

    def mine(path):
        """Whether a problem is the form's own."""
        if part:
            return f"{path}.".startswith(part)
        return path.partition(".")[0] not in records

    try:
        storage.validate(loaded.name, document)
    except storage.Invalid as error:
        others = {path: text for path, text in error.errors.items() if mine(path)}
        return {**others, **marks}
    return marks


@require_http_methods(["GET", "HEAD", "POST"])
def module_page(request, name):
    """A module's page; a POST saves its module-level settings, or asks for a
    Preview of them."""
    loaded = load(name)
    if request.method != "POST":
        tab = tab_of(request, ("schedule", "history"))
        context = module_context(request, loaded, tab=tab)
        wanted = inplace.region(request)
        status = None
        if wanted == "history-region":
            status = history_words(context["history"])
        for each in context["tables"]:
            if each["region"] == wanted:
                status = f"{each['showing']}."  # what the read shows, said
        return answer(request, loaded, context, status_text=status)
    collections = list(schema.collections(loaded.tree))
    base = number(request.POST.get("base"))
    stored = storage.module_part(shown_at(loaded, base), collections)
    keys: dict[str, list[str]] = {}
    part = forms.parse(loaded.tree, request.POST, stored, keys=keys)
    picks = pickers.sent(name, request.POST)
    action = reverse("sync:module", args=[name])
    previewing = PREVIEW in request.POST

    def refused(status, words, **outcome):
        """The page again with the submitted values and the refusal."""
        state = form(
            loaded.tree,
            part,
            action=action,
            base=base,
            tree=loaded.tree,
            refused=True,
            keys=keys,
            manifest=loaded.manifest,
            picks=picks,
            previewing=previewing,
            **outcome,
        )
        return answer(
            request,
            loaded,
            module_context(request, loaded, state=state),
            status=status,
            status_text=words,
        )

    if wrong := pickers.unknown(loaded.tree, part, keys, picks):
        document = {**schema.fields_of(loaded.document), **part}
        wrong = every_problem(loaded, document, wrong)
        return refused(400, unfixed(previewing), errors=wrong, document=document)
    try:
        if previewing:
            edit = storage.edit_module(name, part, base=base or 0, keys=keys)
            return previewed(request, edit, refused)
        revision = storage.save(
            name, part, actor=actor(request), base=base or 0, keys=keys
        )
    except storage.OutOfDate as error:
        return refused(409, worded(error.message, previewing), stale=error)
    except storage.Invalid as error:
        marks = {"errors": error.errors, "document": error.document}
        return refused(400, unfixed(previewing), **marks)
    except storage.Refused as error:
        return refusal(request, error, previewing)
    pickers.remember(loaded.tree, part, picks)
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
    """A record's page; a POST saves the record, or asks for a Preview of it."""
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
    keys: dict[str, list[str]] = {}
    part = forms.parse(node.item, request.POST, then or record, keys=keys)
    picks = pickers.sent(name, request.POST)
    url = reverse("sync:record", args=[name, collection, record_id])
    previewing = PREVIEW in request.POST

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
            keys=keys,
            manifest=loaded.manifest,
            picks=picks,
            previewing=previewing,
            **outcome,
        )
        return answer(
            request,
            loaded,
            record_context(request, loaded, collection, record_id, state=state),
            status=status,
            status_text=words,
        )

    if wrong := pickers.unknown(node.item, part, keys, picks):
        records = [*storage.items_of(loaded.document, collection)]
        records[index] = {**part, "id": record_id}
        document = {**loaded.document, collection: records}
        wrong = every_problem(loaded, document, wrong, f"{collection}.{index}.")
        return refused(400, unfixed(previewing), errors=wrong, document=document)
    which = (name, collection, record_id, part)
    shown = {"base": base or 0, "keys": keys}
    try:
        if previewing:
            return previewed(request, storage.edit_record(*which, **shown), refused)
        revision = storage.save_record(*which, actor=actor(request), **shown)
    except storage.OutOfDate as error:
        return refused(409, worded(error.message, previewing), stale=error)
    except storage.Invalid as error:
        marks = {"errors": error.errors, "document": error.document}
        return refused(400, unfixed(previewing), **marks)
    except storage.Refused as error:
        return refusal(request, error, previewing)
    pickers.remember(node.item, part, picks)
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
    (``?from=<id>``); a POST adds it under the id that the page was opened
    with, and the page becomes the new record's (the helper puts its address in
    the bar), or asks for a Preview of it under that id."""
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
    # The read-only fields (a nullable group, say) come from the record
    # being duplicated, else their defaults; as on the page, its
    # fields marked unique are not copied (an id is never copied either).
    stored = forms.blank_unique(node.item, source) if source else {}
    stored.pop("id", None)
    keys: dict[str, list[str]] = {}
    part = forms.parse(node.item, request.POST, stored, keys=keys)
    picks = pickers.sent(name, request.POST)
    wrong = pickers.unknown(node.item, part, keys, picks)
    records = storage.items_of(loaded.document, collection)
    prefix = f"{collection}.{len(records)}."
    previewing = PREVIEW in request.POST
    new_id = new_id_of(request.POST)

    def again(status, words, **outcome):
        """The page again with the submitted values and the refusal."""
        state = form(
            node.item,
            part,
            action=reverse("sync:record-new", args=[name, collection]),
            base=None,
            tree=loaded.tree,
            prefix=prefix,
            refused=True,
            new=True,
            keys=keys,
            manifest=loaded.manifest,
            picks=picks,
            previewing=previewing,
            **outcome,
        )
        state |= {"source_base": source_base, "new_id": new_id}
        return answer(
            request,
            loaded,
            new_context(request, loaded, collection, source=source, state=state),
            status=status,
            status_text=words,
        )

    try:
        if wrong:
            records = [*records, {**part, "id": new_id}]
            document = {**schema.fields_of(loaded.document), collection: records}
            marks = every_problem(loaded, document, wrong, prefix)
            raise storage.Invalid(marks, {}, document=document)
        which = {
            "record_id": new_id,
            "source": (source_id, source_base or 0) if source else None,
        }
        if previewing:
            edit = storage.edit_new(name, collection, part, **which)
            return previewed(request, edit, again)
        revision, record_id = storage.add_record(
            name, collection, part, actor=actor(request), **which
        )
    except storage.Invalid as error:
        marks = {"errors": error.errors, "document": error.document}
        return again(400, unfixed(previewing), **marks)
    except storage.Refused as error:
        return refusal(request, error, previewing)
    pickers.remember(node.item, part, picks)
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


# ---- Collection table changes (Sync UI spec, "Collection table") -----------

BULK_ACTIONS = ("on", "off", "delete")


def bases_of(post) -> dict[str, int]:
    """The records a bulk change or Delete names (``ids``, in order, each
    once) with the revision token each row showed (``base-<id>``; none
    reads as 0, which is out of date for any record saved since)."""
    return {
        record_id: number(post.get(f"base-{record_id}")) or 0
        for record_id in dict.fromkeys(post.getlist("ids"))
    }


def table_refusal(request, loaded: Loaded, error: storage.Refused, doing: str):
    """A table change storage refused, said on the table's own line (the
    bar's, or the Delete dialog's). A refusal by the module's checks
    (``Invalid``) names what was refused (``doing``: "Deleting
    lectors@example.org") and each problem, by its field's title and in
    plain words: the table has no fields to mark, so the form's "fix the
    problems shown" would point at nothing."""
    if isinstance(error, storage.Invalid):
        # Each problem once: two records of one name (a duplicate's pair)
        # would read the same twice.
        uses = schema.references_in(error.document, loaded.tree)
        with references.naming(uses):
            problems = " ".join(
                dict.fromkeys(
                    sentence(
                        f"{schema.titled(path, loaded.tree, error.document)}: {text}"
                        if path
                        else text
                    )
                    for path, text in error.errors.items()
                )
            )
        error = storage.Refused(
            "invalid",
            f"Not saved: {doing} would break this module's checks. {problems}",
        )
    return refusal(request, error)


def sentence(text: str) -> str:
    """``text`` ending as a sentence does."""
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else text + "."


@require_POST
def table_bulk(request, name, collection):
    """Turn on, Turn off or Delete the records a table names, as one
    revision that Undo can take back (modules spec, "Revisions"). All or
    none: storage refuses the whole change when one record changed since
    its row was shown (409, naming who and when, UI-R-004), is gone (404),
    when the module's checks refuse the result (400, naming the records
    and the problems), when the config can't be changed (not upgraded, or
    damaged: the lock the table shows, UI-R-013) or during an update
    (503). The answer is the table in the view it was sent from, with its
    Undo, the outcome for the bar's reserved line, and the page's state
    for the new revision (``page_state``)."""
    loaded = load(name)
    node = collection_node(loaded, collection)
    item = node.item
    action = request.POST.get("action")
    bases = bases_of(request.POST)
    noun = item.title.lower()
    if action not in BULK_ACTIONS or (
        action != "delete" and not table.has_enabled(item)
    ):
        return refusal(
            request,
            storage.Refused("invalid", "Choose Turn on, Turn off or Delete."),
        )
    if not bases:
        return refusal(
            request,
            storage.Refused("invalid", f"Select the {noun}s to change first."),
        )
    # Named as the page showed them (the outcome says which went).
    chosen = {
        record_id: record
        for record in storage.items_of(loaded.document, collection)
        if (record_id := schema.id_of(record)) in bases
    }
    with references.naming(schema.references_in([*chosen.values()], node)):
        labels = {
            record_id: schema.label(record, node)
            for record_id, record in chosen.items()
        }
    verb = {"on": "Turning on", "off": "Turning off", "delete": "Deleting"}[action]
    what = (
        next(iter(labels.values()))
        if len(labels) == 1
        else table.plural(len(bases), noun)
    )
    try:
        if action == "delete":
            revision = storage.delete_records(
                name, collection, bases, actor=actor(request)
            )
        else:
            revision = storage.set_enabled(
                name, collection, bases, action == "on", actor=actor(request)
            )
    except storage.Refused as error:
        return table_refusal(request, loaded, error, f"{verb.lower()} {what}")
    if not inplace.is_script_request(request):
        return HttpResponseRedirect(back_to(request, name), status=303)
    words = bulk_words(action, revision, labels, noun)
    return table_answer(
        request,
        name,
        collection,
        words=words,
        undo=revision.number if revision else None,
        focus=action == "delete",
    )


def back_to(request, name: str) -> str:
    """The module page in the view a change was sent from (a browser
    posting the form itself)."""
    query = request.GET.urlencode()
    return reverse("sync:module", args=[name]) + ("?" + query if query else "")


def bulk_words(action, revision, labels: dict, noun: str) -> str:
    """The outcome of a bulk change, for the bar's reserved line: what was
    done to how many (a single record by name), and its revision; or that
    nothing needed changing (nothing saved, so no Undo)."""
    if revision is None:
        state = "on" if action == "on" else "off"
        which = f"selected {noun} was" if len(labels) == 1 else f"selected {noun}s were"
        return f"Nothing changed: the {which} already {state}."
    count = len(revision.touched.get("records", []))
    if action == "delete" and len(labels) == 1:
        what = next(iter(labels.values()))
    else:
        what = table.plural(count, noun)
    verb = {"on": "Turned on", "off": "Turned off", "delete": "Deleted"}[action]
    return f"{verb} {what}. Saved as revision {revision.number}; the next run uses it."


@require_POST
def table_undo(request, name, collection):
    """Undo a bulk change (the Undo beside its outcome), as a new revision
    that puts back the records it changed. Refused as out of date when a
    later revision changed any of them (409, naming who and when), when
    the module's checks refuse the result (400, naming the change and the
    problems), and like any change while the config can't be changed or
    during an update. The answer is the table in the view it was sent
    from, with focus on the table (the Undo button goes with it)."""
    loaded = load(name)
    collection_node(loaded, collection)
    wanted = number(request.POST.get("number"))
    if wanted is None:
        return refusal(request, storage.Refused("invalid", "Choose a change to undo."))
    try:
        revision = storage.undo(name, wanted, actor=actor(request))
    except storage.Refused as error:
        undone = ConfigRevision.objects.filter(module=name, number=wanted).first()
        what = f"revision {wanted}" + (f" ({undone.summary})" if undone else "")
        return table_refusal(request, loaded, error, f"undoing {what}")
    if not inplace.is_script_request(request):
        return HttpResponseRedirect(back_to(request, name), status=303)
    words = (
        f"Nothing changed: revision {wanted}'s changes were already undone."
        if revision is None
        else f"Undid revision {wanted}. Saved as revision {revision.number}; "
        "the next run uses it."
    )
    return table_answer(request, name, collection, words=words, focus=True)


# The most lookups one page waits for (one for each kind of reference).
MOST_LOOKUPS = 10


@require_http_methods(["GET", "HEAD", "POST"])
def table_check(request, name, collection):
    """Check now: ask the services about what a table's records refer to
    (modules spec, Lookups). Any administrator may: Sync has no lesser role.
    It needs no module that is on, and saves no config.

    A POST starts it, or joins the one that is out, and answers at once with
    the region that then reads itself. It is refused with the reason while
    a service was asked a moment ago or too many checks are out (429), while
    a credential can't be used (409), and like any change during an update
    (503). A GET says how the lookups it names stand (UI-R-012)."""
    if request.method != "POST":
        load_manifest(name)
        if collection not in schema.collections(registry.tree(name)):
            raise Http404
        ids = request.GET.getlist("id")[:MOST_LOOKUPS]
        if not ids or not inplace.region(request):
            return HttpResponseRedirect(reverse("sync:module", args=[name]))
        found = [lookups.find(name, each) for each in ids]
        return check_answer(request, progress(name, collection, found))
    loaded = load(name)
    node = collection_node(loaded, collection)
    kinds = lookups.kinds_for(loaded.manifest, node.item)
    # All that the module uses, not the table alone: whoever asks from another
    # of its tables joins this lookup.
    uses = set(schema.references_in(loaded.document, loaded.tree))
    out, refused = [], None
    for kind, owner, slot in kinds:
        ids = {use.id for use in uses if use.kind == kind}
        if not ids:
            continue
        try:
            value = partial(slots.value_for_lookup, request.user, owner, slot)
            out.append(lookups.start(name, kind, ids, value))
        except slots.SlotUnavailable:
            words = f"The {slots.called(owner, slot)} can't be used now."
            refused = storage.Refused("no_credential", words)
        except lookups.Refused as error:
            refused = storage.Refused("too_soon", str(error))
    if not out:
        nothing = storage.Refused("invalid", "There is nothing to check yet.")
        return refusal(request, refused or nothing)
    if not inplace.is_script_request(request):
        return HttpResponseRedirect(back_to(request, name), status=303)
    check = progress(name, collection, out)
    return check_answer(request, check, check["words"])


def check_answer(request, check: dict, words: str | None = None):
    """Check now's region, or the one in it that reads itself."""
    key = check["key"]
    return inplace.respond(
        request,
        CHECK,
        {"check": check},
        regions={f"ct-check-{key}": CHECK, f"ct-checking-{key}": CHECK_PROGRESS},
        status_text=words,
    )


# Where a picker shows what it asked for: a field's list, or the one entity
# looked up by its ID. Each holds, while it waits, the region that reads
# itself (picker_state.html).
PICKER = re.compile(r"f-[\w-]+-(list|one)(-reads)?")


@require_http_methods(["GET", "HEAD", "POST"])
def reference_choices(request, name):
    """What a field's picker can choose from (modules spec, Pickers): all
    there is of a ``kind``, or with an ``id`` the one entity that bears it.
    Like Check now (``table_check``), a POST starts the lookup, joins the one
    that is out or takes an answer still held, a GET says how the lookup it
    names stands, and nothing is saved."""
    manifest = load_manifest(name)
    asked = request.POST if request.method == "POST" else request.GET
    kind = asked.get("kind")
    kinds = lookups.kinds_for(manifest, registry.tree(name))
    used = {each: (owner, slot) for each, owner, slot in kinds}
    if kind not in used or kind not in lookups.LISTERS:
        raise Http404
    if "id" in asked and kind not in pickers.WHERE_IDS:
        raise Http404
    if not PICKER.fullmatch(inplace.region(request) or ""):
        return HttpResponseRedirect(reverse("sync:module", args=[name]), status=303)
    if request.method != "POST":
        found = lookups.find(name, asked.get("lookup", ""))
        return picker_answer(request, name, kind, found)
    owner, slot = used[kind]
    value = partial(slots.value_for_lookup, request.user, owner, slot)
    try:
        if "id" in asked:
            entity_id = pickers.typed(kind, asked["id"])
            if entity_id is None:
                raise storage.Refused("invalid", pickers.no_id(kind))
            out = pickers.of_one(name, kind, value, entity_id)
        else:
            out = pickers.of_list(name, kind, value)
    except storage.Refused as error:
        return refusal(request, error)
    except slots.SlotUnavailable:
        words = f"The {slots.called(owner, slot)} can't be used now."
        return refusal(request, storage.Refused("no_credential", words))
    except lookups.Refused as error:
        return refusal(request, storage.Refused("too_soon", str(error)))
    return picker_answer(request, name, kind, out)


def picker_answer(request, name: str, kind: str, out: lookups.Lookup | None):
    """How a picker's lookup stands, with what it found once it is over. With
    it goes the mark of what the kind is asked with now: a page that shows
    what was found with something else drops that."""
    region = inplace.region(request)
    source = lookups.source_of(name, kind)
    one = PICKER.fullmatch(region)[1] == "one"
    state = pickers.state(kind, out, source, one=one)
    state["mark"] = pickers.mark_of(source)
    poll = ""
    if state["state"] == lookups.RUNNING and not region.endswith("-reads"):
        query = urlencode({"kind": kind, "lookup": out.id})
        poll = f"{reverse('sync:reference-choices', args=[name])}?{query}"
    return inplace.respond(
        request,
        PICKER_STATE,
        {"picker": state, "poll": poll, "region": region},
        regions={region: PICKER_STATE},
        status_text=state["words"],
    )


def table_answer(request, name, collection, *, words, undo=None, focus=False):
    """A table change's answer: the table region in the view it was sent
    from, read fresh, with ``wrote`` set so its templates replace the
    counts and the Undo beside the bar (``undo``, the revision it undoes,
    or none), and the page's state for the new revision (History, the
    tokens: ``page_state``). With ``focus`` the table itself takes focus
    (data-inplace-focus) and the outcome goes on the bar's line: the
    control that acted (a row's Delete in its dialog, Undo) is gone with
    the answer."""
    fresh = load(name)
    context = module_context(request, fresh)
    for each in context["tables"]:
        if each["key"] == collection:
            each.update({"wrote": True, "undo_number": undo, "focus": focus})
    return answer(request, fresh, context, status_text=words)
