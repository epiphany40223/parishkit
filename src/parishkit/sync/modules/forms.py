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
lists of scalars (one item per line), nested groups, discriminated unions
and lists of them. Every other kind (a list of groups, a nullable group) is
a read-only summary "not editable yet": its input is never read, and a save
keeps its stored value. A reference sends its ID from a hidden input, which
its picker fills in (``pickers``, ``field_reference.html``), and a list of
them its IDs from one too, one per line; those of a kind Sync can't list yet
are read-only, with their Change button unavailable.
So is a stored value its input can't show as it is (``misfit``: a list
item one item per line can't show, a line break in a one-line field),
rather than be changed by a save that never touched it.

A save never alters what the person didn't touch: a field whose submitted
text is exactly what the page showed keeps its stored value as it is
(``untouched``); only an edit is read, trimmed and typed. Every input is
named ``cfg:`` plus its path (``Field.name``), so no field can be mistaken
for the form's own inputs (base, from, the CSRF token).

A union is a Type select and every variant's fields, all but the chosen
one's hidden and disabled, so a browser sends only the chosen one's
(UI-R-014) and ``parse`` reads no other. Changing the type starts the new
variant from its defaults and drops the old one's fields. A variant's
fields have the variant in their inputs' names (``Field.key``,
"source.ministry.names"), as two variants may have a field of one name;
the document, and so a message's place, has no such part (``Field.path``,
"source.names").

A list of unions sends one hidden input per item, in order, named as the
list, whose value is the item's key: its index in the stored list, or
"n<number>" for one added on the page. So an item still finds the value it
was stored with after another is removed, and after a refusal draws the
form again (``parse`` gives the keys to ``fields`` in ``keys``). One more,
empty, is always sent: a form without it never showed the list (a page
drawn before an update of Sync), which then keeps its stored items.
"""

import copy
import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from decimal import Decimal
from functools import cached_property
from typing import Any

from pydantic import ConfigDict, TypeAdapter, ValidationError

from . import lookups, references, schema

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
UNKNOWN = (
    "Not editable here: this type is no longer one of the choices. Saving "
    "keeps it as it is until you choose another type."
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
# A list item's key: its stored index, or "n" and a number from 1 for a new
# one. Written one way only: no leading zeros.
ITEM_KEY = re.compile(r"0|n?[1-9][0-9]{0,5}")
# The key in the blank item config-form.js copies for Add.
BLANK_KEY = "NEW"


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
    if node.kind == "union" or is_items(node):
        return "" if schema.fits(value, node) else KIND
    if node.kind == "list":
        if not isinstance(value, list):
            return KIND
        return lines_problem(value, node.item)
    if node.kind in ("text", "integer", "decimal") and node.widget != "textarea":
        text = shown(value, node)
        return BREAKS if "\n" in text or "\r" in text else ""
    if node.kind == "reference":
        wanted = references.KINDS[node.reference].id_type
        return "" if value in (None, "") or type(value) is wanted else KIND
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
        known = node.item.kind in LIST_ITEMS or is_items(node) or has_picker(node)
        return not node.nullable and known
    if node.kind == "group":
        return not node.nullable
    return node.kind == "union" or has_picker(node)


def has_picker(node: schema.Node) -> bool:
    """Whether a field holds a reference, or a list of them, of a kind that
    Sync can list."""
    return is_reference(node) and (node.item or node).reference in lookups.LISTERS


def is_reference(node: schema.Node) -> bool:
    """Whether a field holds a reference, or a list of them."""
    return "reference" in (node.kind, node.item.kind if node.item else "")


def is_items(node: schema.Node) -> bool:
    """Whether a field is a list of unions, edited as numbered items."""
    return node.kind == "list" and node.item.kind == "union"


@dataclass
class Variant:
    """One variant of a union on a form: its type as the select sends it,
    its title, its fields and whether it is the one chosen. A stored type
    that is none of them has one too, its fields read-only."""

    id: str
    kind: str
    title: str
    fields: list["Field"]
    chosen: bool

    @property
    def held(self) -> str:
        """What config-form.js needs to say which fields a save drops once
        another type is chosen: each field's input name, title and value
        when it holds nothing of its own (its default), as JSON; one with
        no input says whether it holds something (``kept``), and a list of
        unions lists its items' fields (``inside``): editing one of its
        default items leaves the items' keys as they were."""
        return json.dumps(leaves(self.fields, self.title))


def leaves(found: list["Field"], where: str) -> list[dict]:
    """The fields of ``Variant.held``, nested ones included, by title."""
    result = []
    for item in found:
        title = f"{where}{schema.SEPARATOR}{item.node.title}"
        if item.note:
            result.append({"title": title, "kept": item.kept})
        elif item.picker:
            result.append(
                {"title": title, "name": item.picker.name, "value": item.picker.start}
            )
            for variant in item.variants:
                result += leaves(variant.fields, title)
        elif item.node.kind == "group":
            result += leaves(item.children, title)
        else:
            result.append({"title": title, "name": item.name, "value": item.start})
            if is_items(item.node):
                result[-1]["inside"] = leaves(item.children, title)
    return result


@dataclass
class Field:
    """One field of a rendered form.

    ``path`` is its dotted place in the form's part of the document (its
    input's ``name`` is that, prefixed); ``value`` is what the input shows
    (text, "on" or "off", a choice as text, a list as lines); ``error`` its
    message after a refusal; ``children`` a group's fields, or a list's
    items; ``summary`` a read-only field's words, ``note`` why it is
    read-only, and ``kept`` whether it holds more than its default.

    ``key`` is its place in the form, when that isn't its ``path`` (in a
    union's variant or a list's item; the module docstring). ``start`` is
    what its input shows for its default. A union has its Type select
    (``picker``, which carries its marks) and ``variants``. A list's item
    also has its ``item_key`` and its ``number`` from 1. ``crumbs`` name the
    items (or the union) it is in, for the error summary: each one's words
    and, for an item, the id of its title, whose number config-form.js may
    change.

    A reference, or a list of them, also has its value as it is (``stored``)
    and what ``pickers.dress`` gives it: a second line for its name
    (``detail``), the name it had until lately (``was``), the ``proof`` a
    refused form sent, that Sync can no longer find it (``missing``) and its
    picker's credential (``slot``). A list has its ``entries`` instead, each
    with these of its own (``pickers.chip``).
    """

    node: schema.Node
    path: str
    value: Any = ""
    error: str = ""
    children: list["Field"] = field(default_factory=list)
    summary: str = ""
    note: str = ""
    kept: bool = False
    key: str = ""
    start: str = ""
    picker: "Field | None" = None
    variants: list[Variant] = field(default_factory=list)
    item_key: str = ""
    number: int = 0
    crumbs: tuple[tuple[str, str], ...] = ()
    stored: Any = None
    detail: str = ""
    proof: str = ""
    missing: str = ""
    was: str = ""
    slot: dict = field(default_factory=dict)
    entries: list[dict] = field(default_factory=list)

    def __post_init__(self):
        """A field's place in the form is its place in the document,
        unless said otherwise."""
        self.key = self.key or self.path

    @property
    def id(self) -> str:
        """The input's id (a group's fieldset, a read-only field's text).

        Lossless, so no two fields share one (UI-A-003): a field name has
        no hyphen, so its underscores stay and "--" parts the path's names
        ("smtp_host" is f-smtp_host, "smtp.host" f-smtp--host). The single
        hyphen of the suffixes (-error, -help, -on) never meets a name
        boundary, so "x.error" (f-x--error) is not f-x's error line.
        """
        return "f-" + self.key.replace(".", "--")

    @property
    def name(self) -> str:
        """The input's name: the key, in the fields' own namespace."""
        return NAME_PREFIX + self.key

    @property
    def target(self) -> str:
        """What the error summary links to: the first radio of an On/Off,
        the Add button of a list of unions, a picker's Change button."""
        if is_items(self.node) and not self.note:
            return f"{self.id}-add"
        if has_picker(self.node) and not self.note:
            return f"{self.id}-change"
        return f"{self.id}-on" if self.node.kind == "bool" else self.id

    @property
    def template(self) -> str:
        """The include that renders this field's kind."""
        if is_reference(self.node):
            return "sync/modules/field_reference.html"
        if self.note:
            return "sync/modules/field_readonly.html"
        if is_items(self.node):
            return "sync/modules/field_items.html"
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
        replaced by the first option ("" is Not set's, when there is one).
        A union's are its variants, by title; with none chosen and no Not
        set, "" asks for one (field_type.html)."""
        if self.node.kind == "union":
            found = [
                (str(kind), variant.title)
                for kind, variant in self.node.variants.items()
            ]
            known = [value for value, _ in found] + [""]
        else:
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
    def keys(self) -> str:
        """A list's item keys as drawn, joined: config-form.js compares
        them with those there now (an item added or removed is a change)."""
        return ",".join(item.item_key for item in self.children)

    @property
    def several(self) -> bool:
        """Whether it is a list of references."""
        return self.node.kind == "list" and is_reference(self.node)

    @property
    def reference(self) -> str:
        """The kind of a reference, or of the references in a list."""
        return (self.node.item or self.node).reference

    @property
    def reference_kind(self) -> references.Kind:
        """What is known of that kind."""
        return references.KINDS[self.reference]

    @property
    def gone(self) -> list[dict]:
        """The ``entries`` that Sync can no longer find."""
        return [each for each in self.entries if each["missing"]]

    @property
    def there(self) -> list[dict]:
        """The other ``entries``."""
        return [each for each in self.entries if not each["missing"]]

    @cached_property
    def blank(self) -> "Field":
        """The item Add copies: the first variant, with its defaults."""
        first = next(iter(self.node.item.variants))
        return list_item(self, {"type": first}, 0, BLANK_KEY, {}, {})

    @property
    def described_by(self) -> str:
        """The ids of the help and error lines that describe the input."""
        ids = [f"{self.id}-help"] if self.node.help else []
        return " ".join(ids + [f"{self.id}-error"])


def fields(
    node: schema.Node,
    values: dict | None,
    prefix: str = "",
    *,
    keys: dict[str, list[str]] | None = None,
    form_prefix: str | None = None,
    starts: dict | None = None,
    crumbs: tuple = (),
) -> list[Field]:
    """The fields of a group (collections are left out: records are edited
    on their own pages). A key missing from ``values`` shows its default.
    ``prefix`` is the group's place in the document and ``form_prefix`` its
    place in the form, when that differs; ``keys`` the item keys a refused
    form was sent with (``parse``); ``starts`` the values the group has by
    default, where they aren't its fields' own (``Field.start``)."""
    values = values or {}
    starts = starts if isinstance(starts, dict) else {}
    form_prefix = prefix if form_prefix is None else form_prefix
    keys = keys or {}
    found = []
    for child in node.children:
        if child.kind == "collection":
            continue
        path, key = prefix + child.name, form_prefix + child.name
        value = values[child.name] if child.name in values else starting(child)
        start = starts[child.name] if child.name in starts else starting(child)
        item = Field(child, path, key=key, crumbs=crumbs)
        if is_reference(child):
            item.stored = value
        if not editable(child):
            item.summary = summary(value, child)
            item.note = references.PICKERS if is_reference(child) else NOT_YET
        elif misfit(child, value) == KIND:
            # What it holds, said plainly, never as the kind it should be.
            item.summary, item.note = schema.unreadable(value), KIND
        elif misfit(child, value):
            item.summary, item.note = summary(value, child), misfit(child, value)
        elif child.kind == "group":
            item.children = fields(
                child,
                value if isinstance(value, dict) else {},
                path + ".",
                keys=keys,
                form_prefix=key + ".",
                starts=start,
                crumbs=crumbs,
            )
        elif child.kind == "union":
            choose(item, value, keys, start)
        elif is_items(child):
            items = value or []
            its_keys = keys.get(key, [])
            if len(its_keys) != len(items):
                its_keys = [str(index) for index in range(len(items))]
            defaults = dict(enumerate(start or []))
            item.children = [
                list_item(item, each, index, its_key, keys, defaults.get(index))
                for index, (each, its_key) in enumerate(
                    zip(items, its_keys, strict=True)
                )
            ]
        else:
            item.value = shown(value, child)
            if has_picker(child) and item.value:
                item.summary = summary(value, child)
        item.kept = bool(item.note) and not schema.same(value, start)
        item.start = started(child, start)
        found.append(item)
    return found


def started(node: schema.Node, default) -> str:
    """What a field's input shows for its default: a union's type, a list
    of unions' item keys, else its value."""
    if node.kind == "union":
        return type_text(default)
    if is_items(node):
        return ",".join(str(index) for index in range(len(default or [])))
    return shown(default, node)


def type_text(value) -> str:
    """A union value's type as its select shows it ("" for none)."""
    kind = value.get("type") if isinstance(value, dict) else None
    return "" if kind is None else str(kind)


def choose(item: Field, value, keys: dict, start) -> None:
    """Give a union's field its Type select and every variant's fields: the
    chosen one's from ``value``, the others' at their defaults. ``start``
    is the value the union has by default."""
    node = item.node
    item.picker = Field(
        replace(node, title="Type", help=""),
        item.path,
        value=type_text(value),
        key=item.key + ".type",
        crumbs=item.crumbs or ((node.title, ""),),
    )
    item.picker.start = type_text(start)
    chosen = schema.variant_of(node, value)
    usual = schema.variant_of(node, start)
    for kind, variant in node.variants.items():
        place = f"{item.key}.{schema.segment(kind)}"
        item.variants.append(
            Variant(
                id="v-" + place.replace(".", "--"),
                kind=str(kind),
                title=variant.title,
                fields=fields(
                    variant,
                    value if variant is chosen else {},
                    item.path + ".",
                    keys=keys,
                    form_prefix=place + ".",
                    starts=start if variant is usual else {},
                    crumbs=item.crumbs,
                ),
                chosen=variant is chosen,
            )
        )
    known = [variant.kind for variant in item.variants]
    if chosen is None and isinstance(value, dict) and item.picker.value not in known:
        item.variants.append(unknown(item, value))


def unknown(item: Field, value: dict) -> Variant:
    """The fields of a stored union whose type is none of its variants,
    read-only, so they can be seen, and named once another type drops
    them."""
    stand_in = schema.unknown_variant(value)
    kind = item.picker.value
    place = f"{item.key}.{schema.segment(kind)}."
    return Variant(
        id="v-" + place.removesuffix(".").replace(".", "--"),
        kind=kind,
        title=stand_in.title or "No type",
        fields=[
            Field(
                child,
                f"{item.path}.{child.name}",
                key=place + child.name,
                summary=summary(value[child.name], child) or "(blank)",
                note=UNKNOWN,
                kept=value[child.name] not in (None, "", [], {}),
            )
            for child in stand_in.children
        ],
        chosen=True,
    )


def list_item(parent: Field, value, index: int, key: str, keys: dict, start) -> Field:
    """One item of a list of unions, numbered from 1. ``start`` is the item
    the list has there by default, if any."""
    node = parent.node.item
    item = Field(
        node,
        f"{parent.path}.{index}",
        key=f"{parent.key}.{key}",
        item_key=key,
        number=index + 1,
    )
    item.crumbs = (*parent.crumbs, (f"{node.title} {index + 1}", f"{item.id}-title"))
    choose(item, value, keys, start)
    return item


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
        items = distinct(node, value) if isinstance(value, list) else []
        return "\n".join(str(item) for item in items)
    return str(value)


def distinct(node: schema.Node, values: list) -> list:
    """A list's values; of references each entity once, its first ID. One
    that config stores twice is so on the page once, and once after an edit."""
    if not is_reference(node):
        return values
    key, first = references.KINDS[node.item.reference].key, {}
    for each in values:
        first.setdefault(str(key(each)), each)
    return list(first.values())


def summary(value, node: schema.Node) -> str:
    """A read-only field's value in words: a list by its items' titles
    ("Source 1 (Ministry), Source 2 (Workgroup)"), a union by its type.
    A value not in the shape its field reads (stored config that fails
    today's checks, or is damaged) is "can't be shown (stored as …)"."""
    if not schema.fits(value, node):
        return schema.unreadable(value)
    if value is None or (node.kind not in schema.SCALARS and value in ([], {})):
        return "None yet"
    if node.kind == "list" and node.item.kind in schema.SCALARS:
        # References, or a list not shown as lines (lines_problem).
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
    """Every field that can carry a mark (not a group), by document path,
    in the form's order: a union's Type select stands for the union, and of
    its variants only the chosen one's fields count."""
    result = {}
    for item in found:
        if item.picker:
            result[item.path] = item.picker
            for variant in item.variants:
                if variant.chosen:
                    result.update(flat(variant.fields))
        elif is_items(item.node):
            result[item.path] = item
            result.update(flat(item.children))
        elif item.children:
            result.update(flat(item.children))
        else:
            result[item.path] = item
    return result


def every(found: Iterable[Field]) -> Iterator[Field]:
    """All there is on a form that holds a value: the fields of each variant,
    chosen or not, and of the blank item that Add copies, too."""
    for item in found:
        yield item
        yield from every(item.children)
        for variant in item.variants:
            yield from every(variant.fields)
        if is_items(item.node) and not item.note:
            yield from every([item.blank])


# ---- Reading a submitted form --------------------------------------------


def parse(
    node: schema.Node,
    post,
    stored: dict | None,
    prefix: str = "",
    keys: dict[str, list[str]] | None = None,
) -> dict:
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
    ``prefix`` is the group's place in the form, and ``keys`` is filled
    with each list of unions' item keys (``parse_items``).
    """
    stored = stored or {}
    keys = {} if keys is None else keys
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
                child, post, kept if isinstance(kept, dict) else {}, path + ".", keys
            )
        elif child.kind == "union" or is_items(child):
            sent = name if is_items(child) else f"{name}.type"
            if sent in post:
                read = parse_items if is_items(child) else parse_union
                part[child.name] = read(child, post, kept, path, keys)
            elif child.name in stored:  # the page never showed it
                part[child.name] = copy.deepcopy(kept)
        elif child.name in stored and untouched(child, post, name, kept):
            # Kept as stored; a field with no stored value yet (Add) is read,
            # so an empty required one is refused as empty, not as missing.
            part[child.name] = copy.deepcopy(kept)
        elif child.kind == "list":
            lines = str(post.get(name, "")).splitlines()
            read = [value(child.item, line.strip()) for line in lines if line.strip()]
            part[child.name] = distinct(child, read)
        else:
            # Browsers send line breaks as CRLF; the document holds LF.
            part[child.name] = value(child, lf(str(post.get(name, ""))).strip())
    return part


def parse_union(node: schema.Node, post, kept, path: str, keys: dict):
    """A union from its Type select and the chosen variant's fields. The
    type it has in ``kept`` keeps what the form can't show of it; another
    starts from that variant's defaults, and everything the old variant
    held is dropped. A type that is none of the variants (config that fails
    today's checks) is kept whole until another is chosen."""
    sent = str(post.get(f"{NAME_PREFIX}{path}.type", ""))
    same = sent == type_text(kept)
    if same and kept is not None and schema.variant_of(node, kept) is None:
        return copy.deepcopy(kept)
    for kind, variant in node.variants.items():
        if str(kind) == sent:
            held = kept if same else {}
            place = f"{path}.{schema.segment(kind)}."
            return {"type": kind, **parse(variant, post, held, place, keys)}
    if sent:
        return {"type": sent}  # for the check to refuse
    return None if node.nullable else {}


def parse_items(node: schema.Node, post, kept, path: str, keys: dict) -> list:
    """A list of unions from its items' keys, in the order sent, each read
    against the stored item its key names (a new one against nothing). The
    keys go in ``keys``, for a refused form to draw the same items."""
    name = NAME_PREFIX + path
    sent = post.getlist(name) if hasattr(post, "getlist") else post[name]
    keys[path] = [key for key in dict.fromkeys(sent) if ITEM_KEY.fullmatch(key)]
    kept = kept or []
    items = []
    for key in keys[path]:
        known = key.isdigit() and int(key) < len(kept)
        held = kept[int(key)] if known else {}
        items.append(parse_union(node.item, post, held, f"{path}.{key}", keys))
    return items


def value(node: schema.Node, text: str):
    """One submitted scalar in the document's JSON type: On/Off as a
    boolean, a choice as its own value (an Enum's or a Literal's, which may
    not be text), a number as the document stores it (``NUMBERS``), empty
    as ``None`` where the field allows it. Text that is none of these is
    left as typed, for the check to refuse and mark in Sync's words."""
    if text == "" and node.nullable:
        return None
    kind = node.number_type or node.kind  # a "decimal" is a float or a Decimal
    if kind == "reference" and references.KINDS[node.reference].id_type is int:
        kind = "integer"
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
    ``unique`` (``json_schema_extra``), in nested groups and unions too, is
    left out, so it takes its default (empty when it has none) on the page and, for
    one the form can't edit, on the save (``parse`` keeps only what is
    given)."""
    copied = copy.deepcopy(values)
    for child in node.children:
        inside = copied.get(child.name)
        if child.unique:
            copied.pop(child.name, None)
        elif child.kind in ("group", "union") and inside is not None:
            copied[child.name] = blank_inside(child, inside)
        elif is_items(child) and isinstance(inside, list):
            copied[child.name] = [blank_inside(child.item, item) for item in inside]
    return copied


def blank_inside(node: schema.Node, value):
    """``blank_unique`` for a group's or a union's value, whatever it is."""
    group = schema.variant_of(node, value) if node.kind == "union" else node
    return blank_unique(group, value) if group and isinstance(value, dict) else value


# ---- Marks and the error summary (UI-R-015) ------------------------------


@dataclass
class Marks:
    """Where a refusal's messages go: on fields (by path), or, for problems
    no field here shows, in the summary's general list."""

    fields: dict[str, str] = field(default_factory=dict)
    general: list[dict] = field(default_factory=list)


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
    the list, naming the item ("Item 2: Enter a whole number."); one about
    a union, on its Type. A message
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
            marks.general.append({"text": f"{where}: {text}" if where else text})
            continue
        rest = local[len(target.path) :].lstrip(".")
        if rest and target.node.kind == "union" and not target.note:
            # About a part of the union no field here shows: not its type's.
            above = schema.titled(path[: -len(rest) - 1], tree, document)
            where = schema.titled(path, tree, document)[len(above) :]
            tail = f"{where.removeprefix(schema.SEPARATOR)}: {text}"
            marks.general.append(entry(target, tail) | {"inside": target.id})
            continue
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
            words = f"{item.node.title}: {item.error}"
            entries.append(
                {"href": f"#{item.target}", "id": item.target} | entry(item, words)
            )
    return entries


def entry(item: Field, text: str) -> dict:
    """An error summary entry's words: what the field is in, each with the
    id of its title, if it has one (``Field.crumbs``), then ``text``."""
    return {"crumbs": item.crumbs, "text": text}
