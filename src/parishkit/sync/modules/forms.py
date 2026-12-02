"""The generated configuration form (Sync UI spec, "Configuration form").

A module writes no UI: its pages are drawn from its config schema
(``schema.read``). This module is the bridge between that field tree and
an HTML form:

* ``fields(node, values)`` gives the ``Field`` objects the templates render
  for one group (the module-level settings, or a record);
* ``parse(node, post, stored)`` reads a submitted form back into the same
  part of the document, for storage to validate (the server always
  validates, UI-R-015);
* ``place(errors, ...)`` puts storage's plain messages (keyed by document
  path) next to the fields that caused them, and the rest in the form's
  error summary.

The editable kinds are text, whole and decimal numbers, On/Off, choices,
lists of scalars (one item per line) and nested groups. Every other kind (a
discriminated union until #2216's phase 3, a list of groups or unions, a
reference until #2217, a nullable group) is a read-only summary "not
editable yet": its input is never read, and a save keeps its stored value.
So is a stored value its input can't show as it is (``misfit``: a list
item one item per line can't show, a line break in a one-line field),
rather than be changed by a save that never touched it.

A save never alters what the person didn't touch: a field whose submitted
text is exactly what the page showed keeps its stored value as it is
(``untouched``); only an edit is read, trimmed and typed. Every input is
named ``cfg:`` plus its path (``Field.name``), so no field can be mistaken
for the form's own inputs (base, from, the CSRF token).
"""

import copy
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from pydantic import ConfigDict, TypeAdapter, ValidationError

from . import schema

# Scalars a form edits directly, and the items a list field may hold.
SCALARS = ("text", "integer", "decimal", "bool", "choice")
LIST_ITEMS = ("text", "integer", "decimal", "choice")
NOT_YET = (
    "Not editable here yet: a later version of Sync adds this. "
    "Saving keeps it as it is."
)
LINES = (
    "Not editable here: an item is blank, has spaces at either end or more "
    "than one line, which one item per line can't show. Saving keeps it as "
    "it is."
)
KIND = (
    "Not editable here: its stored value isn't the kind of value this field "
    "holds. Saving keeps it as it is."
)
BREAKS = (
    "Not editable here: it has more than one line, which this one-line "
    "field can't show. Saving keeps it as it is."
)
ON, OFF = "on", "off"
# A number as the document stores it (model_dump(mode="json")): a whole
# number as an int, a decimal as its text, so a save accepted while the
# config still fails other checks (storage.toward_valid, which stores what
# it is given) never holds a number as typed text.
NUMBERS = {
    "integer": TypeAdapter(int),
    # Finite only, as ConfigModel's own rule: "inf", "nan" or "1e400" stays
    # as typed, so the check refuses it in Sync's words.
    "float": TypeAdapter(float, config=ConfigDict(allow_inf_nan=False)),
    "decimal": TypeAdapter(Decimal),
}
# Every generated input's name starts with this; the form's own inputs
# (base, from, csrfmiddlewaretoken) never do.
NAME_PREFIX = "cfg:"


def lines_problem(items, item: schema.Node) -> str:
    """Why a list wouldn't come back unchanged from the one-item-per-line
    editor, which trims each line, drops blank ones and reads each line
    back as the list's ``item`` (``value``), or "" when it would: an entry
    not of the item's own kind (``KIND``: None, an object, 5 in a text
    list, which reading its line back would turn into the text "None",
    "{...}" or "5"), or one blank, with spaces at either end or split over
    lines (``LINES``)."""
    for entry in items if isinstance(items, list) else []:
        if isinstance(entry, (dict, list)) or entry is None:
            return KIND
        text = str(entry)
        trimmed = text.strip()
        # Its line read back (spaces aside, which LINES is about).
        back = value(item, trimmed)
        if type(back) is not type(entry) or back != (
            trimmed if isinstance(entry, str) else entry
        ):
            return KIND
        if not text or text != trimmed or len(text.splitlines()) != 1:
            return LINES
    return ""


def misfit(node: schema.Node, value) -> str:
    """Why an editable field's stored value can't be shown in its input as
    it is (so it is shown read-only and kept), or "" when it can: a group
    or list holding something else (config that fails today's checks,
    which would otherwise show, and be saved as, its defaults or nothing),
    a list's items one item per line can't show, or a line break in a
    one-line field (a browser drops it from an <input>)."""
    if node.kind == "group":
        return "" if isinstance(value, dict) else KIND
    if node.kind == "list":
        if not isinstance(value, list):
            return KIND
        return lines_problem(value, node.item)
    if node.kind in ("text", "integer", "decimal") and node.widget != "textarea":
        text = shown(value, node)
        return BREAKS if "\n" in text or "\r" in text else ""
    return ""


def untouched(node: schema.Node, post, name: str, kept) -> bool:
    """Whether the submitted field is exactly what the page showed for the
    stored value ``kept``: then that value is kept as it is ("" stays "",
    " padded " stays, a number keeps its type), and only an edit is read.
    Browsers send line breaks as CRLF, so both sides count them as LF. An
    On/Off with no choice checked sends nothing, which is "" here."""
    sent = post.get(name)
    return lf("" if sent is None else str(sent)) == lf(shown(kept, node))


def lf(text: str) -> str:
    """Text with every line break as LF ("\r\n" and a lone "\r")."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def starting(node: schema.Node):
    """What a field the document doesn't hold yet starts from: its default,
    or, for a required group or list (no default), an empty one, which the
    form fills in (only a value actually stored can be the wrong kind)."""
    if node.default is None and node.kind == "group":
        return {}
    if node.default is None and node.kind == "list":
        return []
    return node.default


def editable(node: schema.Node) -> bool:
    """Whether the form edits this field, rather than summarizing it."""
    if node.kind in SCALARS:
        return True
    if node.kind == "list":
        return not node.nullable and node.item.kind in LIST_ITEMS
    if node.kind == "group":
        return not node.nullable
    return False


@dataclass
class Field:
    """One field of a rendered form.

    ``path`` is its dotted place in the form's part of the document (its
    input's ``name`` is that, prefixed); ``value`` is what the input shows
    (text, "on" or "off", a choice as text, a list as lines); ``error`` its
    message after a refusal; ``children`` a group's fields; ``summary`` a read-only
    field's words, and ``note`` why it is read-only.
    """

    node: schema.Node
    path: str
    value: Any = ""
    error: str = ""
    children: list["Field"] = field(default_factory=list)
    summary: str = ""
    note: str = ""

    @property
    def id(self) -> str:
        """The input's id (a group's fieldset, a read-only field's text).

        Lossless, so no two fields share one (UI-A-003): a field name has
        no hyphen, so its underscores stay and "--" parts the path's names
        ("smtp_host" is f-smtp_host, "smtp.host" f-smtp--host). The single
        hyphen of the suffixes (-error, -help, -on) never meets a name
        boundary, so "x.error" (f-x--error) is not f-x's error line.
        """
        return "f-" + self.path.replace(".", "--")

    @property
    def name(self) -> str:
        """The input's name: the path, in the fields' own namespace."""
        return NAME_PREFIX + self.path

    @property
    def target(self) -> str:
        """What the error summary links to: the first radio of an On/Off."""
        return f"{self.id}-on" if self.node.kind == "bool" else self.id

    @property
    def template(self) -> str:
        """The include that renders this field's kind."""
        if self.note:
            return "sync/modules/field_readonly.html"
        kind = "text" if self.node.kind in ("integer", "decimal") else self.node.kind
        return f"sync/modules/field_{kind}.html"

    @property
    def inputmode(self) -> str:
        """The keyboard a phone offers: numbers for a number field."""
        return {"integer": "numeric", "decimal": "decimal"}.get(self.node.kind, "")

    @property
    def choices(self) -> list[tuple[str, str]]:
        """A choice's options as (value, label) pairs. A stored value that
        is none of them (config that fails today's checks) is listed too,
        selected and said to be invalid, so it is seen, kept by a save
        that doesn't touch it, and marked by the check, never silently
        replaced by the first option ("" is Not set's, when there is one)."""
        found = [
            (str(value), schema.choice_label(value)) for value in self.node.choices
        ]
        known = [value for value, _ in found] + ([""] if self.node.nullable else [])
        if self.value not in known:
            found.append((self.value, schema.not_a_choice(self.value)))
        return found

    @property
    def odd(self) -> str:
        """An On/Off's label for a stored value that is neither On, Off nor
        Not set (config that fails today's checks), shown as an extra
        choice, checked, so it is seen, kept by a save that doesn't touch
        it (``untouched``) and changed by choosing On, Off or Not set; ""
        otherwise."""
        if self.node.kind != "bool" or self.value in (ON, OFF, ""):
            return ""
        return schema.not_a_choice(self.value)

    @property
    def described_by(self) -> str:
        """The ids of the help and error lines that describe the input."""
        ids = [f"{self.id}-help"] if self.node.help else []
        return " ".join(ids + [f"{self.id}-error"])


def fields(node: schema.Node, values: dict | None, prefix: str = "") -> list[Field]:
    """The fields of a group (collections are left out: records are edited
    on their own pages). A key missing from ``values`` shows its default."""
    values = values or {}
    found = []
    for child in node.children:
        if child.kind == "collection":
            continue
        path = prefix + child.name
        value = values[child.name] if child.name in values else starting(child)
        item = Field(child, path)
        if not editable(child):
            item.summary, item.note = summary(value, child), NOT_YET
        elif misfit(child, value) == KIND:
            # What it holds, said plainly, never as the kind it should be.
            item.summary, item.note = schema.unreadable(value), KIND
        elif misfit(child, value):
            item.summary, item.note = summary(value, child), misfit(child, value)
        elif child.kind == "group":
            item.children = fields(
                child, value if isinstance(value, dict) else {}, path + "."
            )
        else:
            item.value = shown(value, child)
        found.append(item)
    return found


def shown(value, node: schema.Node) -> str:
    """A stored (or submitted) value as its input shows it."""
    if value is None:
        return ""
    if node.kind == "bool":
        # Neither On, Off nor Not set (config that fails today's checks):
        # its own text, shown as an extra choice (field_bool.html).
        if value is True or value is False:
            return ON if value else OFF
        return "" if value is None else str(value)
    if node.kind == "list":
        return "\n".join(str(item) for item in value) if isinstance(value, list) else ""
    return str(value)


def summary(value, node: schema.Node) -> str:
    """A read-only field's value in words: a list by its items' titles
    ("Source 1 (Ministry), Source 2 (Workgroup)"), a union by its type.
    A value not in the shape its field reads (stored config that fails
    today's checks, or is damaged) is "can't be shown (stored as …)"."""
    if not schema.fits(value, node):
        return schema.unreadable(value)
    if value is None or (node.kind not in schema.SCALARS and value in ([], {})):
        return "None yet"
    if node.kind == "list" and isinstance(value, list) and node.item.kind in SCALARS:
        # A list editable as lines but not shown as lines (lines_problem).
        return "; ".join(
            schema.unreadable(item)
            if item is None
            else schema.display(item, node.item).strip() or "(blank)"
            for item in value
        )
    if node.kind == "list" and isinstance(value, list):
        return ", ".join(
            schema.item_title(item, node, index) for index, item in enumerate(value)
        )
    if node.kind == "union" and isinstance(value, dict):
        variant = schema.variant_of(node, value)
        return variant.title if variant else "Set"
    if node.kind == "group" and isinstance(value, dict):
        return "; ".join(
            f"{child.title}: {summary(value.get(child.name), child)}"
            for child in node.children
        )
    if node.kind in schema.SCALARS:
        return schema.display(value, node)
    return "Set"


def flat(found: list[Field]) -> dict[str, Field]:
    """Every field that can carry a mark (not a group), by path."""
    result = {}
    for item in found:
        if item.children:
            result.update(flat(item.children))
        else:
            result[item.path] = item
    return result


# ---- Reading a submitted form --------------------------------------------


def parse(node: schema.Node, post, stored: dict | None, prefix: str = "") -> dict:
    """A group's part of the document from a submitted form.

    Editable fields are read from ``post`` (a QueryDict or dict) by their
    input's name (``NAME_PREFIX`` and the path). One left as the page
    showed it keeps its value in ``stored`` (the part as saved) exactly
    (``untouched``); an edit is passed on in its JSON type where it reads
    as one (``value``), for the schema to validate (text that isn't a
    number stays text, so "abc" is refused in Sync's words). Read-only
    fields, and values their
    input can't show (``misfit``), keep their stored value (absent there,
    they are left out and take their default). A group missing from
    ``stored`` starts from its default, as ``fields`` shows it (Add).
    Collections are left out.
    """
    stored = stored or {}
    part = {}
    for child in node.children:
        if child.kind == "collection":
            continue
        path = prefix + child.name
        name = NAME_PREFIX + path
        kept = stored[child.name] if child.name in stored else starting(child)
        if not editable(child) or misfit(child, kept):
            if child.name in stored:
                part[child.name] = copy.deepcopy(stored[child.name])
        elif child.kind == "group":
            part[child.name] = parse(
                child, post, kept if isinstance(kept, dict) else {}, path + "."
            )
        elif child.name in stored and untouched(child, post, name, kept):
            # Kept as stored; a field with no stored value yet (Add) is read,
            # so an empty required one is refused as empty, not as missing.
            part[child.name] = copy.deepcopy(kept)
        elif child.kind == "list":
            lines = str(post.get(name, "")).splitlines()
            part[child.name] = [
                value(child.item, line.strip()) for line in lines if line.strip()
            ]
        else:
            # Browsers send line breaks as CRLF; the document holds LF.
            part[child.name] = value(child, lf(str(post.get(name, ""))).strip())
    return part


def value(node: schema.Node, text: str):
    """One submitted scalar in the document's JSON type: On/Off as a
    boolean, a choice as its own value (an Enum's or a Literal's, which may
    not be text), a number as the document stores it (``NUMBERS``), empty
    as ``None`` where the field allows it. Text that is none of these is
    left as typed, for the check to refuse and mark in Sync's words."""
    if text == "" and node.nullable:
        return None
    kind = node.number_type or node.kind  # a "decimal" is a float or a Decimal
    if kind in NUMBERS:
        adapter = NUMBERS[kind]
        try:
            return adapter.dump_python(adapter.validate_python(text), mode="json")
        except ValidationError:
            return text
    if node.kind == "bool":
        return {ON: True, OFF: False}.get(text, text)
    if node.kind == "choice":
        return next((choice for choice in node.choices if str(choice) == text), text)
    return text


def blank_unique(node: schema.Node, values: dict) -> dict:
    """A copy of a record's values for Duplicate: every field marked
    ``unique`` (``json_schema_extra``), in nested groups too, is left out,
    so it takes its default (empty when it has none) on the page and, for
    one the form can't edit, on the save (``parse`` keeps only what is
    given)."""
    copied = copy.deepcopy(values)
    for child in node.children:
        if child.unique:
            copied.pop(child.name, None)
        elif child.kind == "group" and isinstance(copied.get(child.name), dict):
            copied[child.name] = blank_unique(child, copied[child.name])
    return copied


# ---- Marks and the error summary (UI-R-015) ------------------------------


@dataclass
class Marks:
    """Where a refusal's messages go: on fields (by path), or, for problems
    no field here shows, in the summary's general list."""

    fields: dict[str, str] = field(default_factory=dict)
    general: list[str] = field(default_factory=list)


def place(
    errors: dict[str, str],
    found: dict[str, Field],
    prefix: str,
    tree,
    document=None,
) -> Marks:
    """Put storage's messages (keyed by document path) on the fields.

    ``prefix`` is the form's place in the document ("" for the module-level
    settings, "rules.3." for a record). A message about a list item goes on
    the list, naming the item ("Item 2: Enter a whole number."). A message
    no field here shows (another record's, or the whole document's) is
    listed in the summary by its titled path, naming records by name in
    the ``document`` the paths are in (``schema.titled``). The first
    message per field wins.
    """
    marks = Marks()
    for path, text in errors.items():
        local = path[len(prefix) :] if path.startswith(prefix) else None
        target = owner(local, found) if local is not None else None
        if target is None:
            where = schema.titled(path, tree, document) if path else ""
            marks.general.append(f"{where}: {text}" if where else text)
            continue
        rest = local[len(target.path) :].lstrip(".")
        if rest and target.node.kind == "list" and rest.split(".")[0].isdigit():
            text = f"{target.node.item.title} {int(rest.split('.')[0]) + 1}: {text}"
        marks.fields.setdefault(target.path, text)
    return marks


def owner(path: str, found: dict[str, Field]) -> Field | None:
    """The rendered field a document path belongs to: itself, or the
    nearest field above it (a list holding an item, a read-only union)."""
    parts = path.split(".") if path else []
    while parts:
        candidate = found.get(".".join(parts))
        if candidate is not None:
            return candidate
        parts.pop()
    return None


def mark(found: list[Field], marks: Marks) -> list[dict]:
    """Set each marked field's error; return the summary's entries in the
    form's order, each linking to its field (UI-R-015)."""
    entries = []
    for path, item in flat(found).items():
        if path in marks.fields:
            item.error = marks.fields[path]
            entries.append(
                {
                    "href": f"#{item.target}",
                    "id": item.target,
                    "text": f"{item.node.title}: {item.error}",
                }
            )
    return entries
