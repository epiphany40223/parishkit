"""The generic extractor: a rendered admin page's HTML to page-document members.

One extractor serves every page of every product (AUTO-R-005): it reads the
server-rendered HTML a browser receives, never a view's template context,
so the command line sees what a person sees. Server-rendered forms are the
source of truth (the Sync review of #2781, M2): a form is described from
its markup alone, including controls attached with the ``form`` attribute
and its named submitters, and script-only behaviour is never assumed.

What it reads, from the page's ``<main>`` region (the whole body when a
page has none):

- the title (the first ``h1``, else ``<title>``);
- notices: ``role="status"``/``"alert"`` regions and the product's notice
  classes, with their level;
- tables: caption, columns (``data-column`` or ``id``, else a slug of the
  heading) and rows keyed by column id, each with its own links and forms;
- links, resolved to admin page names by the dispatcher's resolver;
- forms (AUTO-R-006): id, target, method, fields with labels, types,
  choices, current values, limits, errors, conditions and disabled state,
  hidden fields (never the CSRF token), submitters, whether the server
  shows the action unavailable and why, client-only prerequisites (which
  never block a submission) and the ``confirm`` mark;
- outputs: each ``<output>`` element's name, label and text, a value the
  page shows for the reader to read or copy (not a field);
- the menu, when the product names its element.

A ``<time>`` element contributes its ``datetime`` value, never the
browser-local text a script would show. Secret inputs (``password``) never
carry a value. Product-specific markup is named in ``Markup``; nothing
here knows a product.
"""

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

VOID = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)
# An open element of these kinds ends when the key's element starts, as an
# HTML parser closes it (a new list item ends the previous one).
IMPLIED_END = {
    "li": {"li"},
    "option": {"option"},
    "tr": {"tr", "td", "th"},
    "td": {"td", "th"},
    "th": {"td", "th"},
    "dt": {"dt", "dd"},
    "dd": {"dt", "dd"},
    "p": {"p"},
}
# Block elements that end an open paragraph.
BLOCKS = frozenset(
    {
        "div",
        "section",
        "form",
        "table",
        "ul",
        "ol",
        "dl",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "details",
        "fieldset",
        "nav",
        "header",
        "footer",
        "aside",
        "pre",
        "blockquote",
    }
)
# Elements whose content is never page text.
SILENT = frozenset({"script", "style", "template"})
TEXT_INPUTS = frozenset(
    {
        "text",
        "email",
        "number",
        "date",
        "datetime-local",
        "time",
        "month",
        "week",
        "url",
        "tel",
        "search",
        "color",
        "range",
    }
)
SUBMIT_INPUTS = frozenset({"submit", "image"})
IGNORED_INPUTS = frozenset({"button", "reset"})


@dataclass(frozen=True)
class Markup:
    """The attribute names of the product's markers (AUTO-R-017).

    The meanings and values are the automation spec's; only the names are
    the product's. Standard HTML and ARIA are read without any of these.

    - ``csrf_fields``: hidden field names never put in a document.
    - ``form_id_field``: a hidden field whose value names a form that has no
      ``id`` (Stewardship's ``action``).
    - ``menu_class``: the class of the menu element, read on the home page.
      Its groups are its innermost ``<details>``, named by their
      ``<summary>``.
    - ``menu_group_class``: the class of a menu group drawn as a headed
      list rather than a ``<details>`` (the shared shell's sidebar), named
      by its first heading.
    - ``chrome_class``: the class of the page's own chrome drawn inside
      the main region (the shared shell's page foot, which holds the site
      footer): its links and forms are the site's, not the page's, so they
      are left out of the document.
    - ``unavailable_kind_attribute``: on an unavailable control, its kind,
      ``prerequisite`` (the person resolves it on the page; never blocks)
      or ``server`` (the server refuses the action now).
    - ``unavailable_class``: the class of an element that stands for an
      action the server shows unavailable without a form; its disabled
      control's ``aria-describedby`` gives the reason.
    - ``prerequisite_attributes``: attributes whose values are client-only
      hints ("Enter a reason to preview"), listed as ``prerequisites``.
    - ``show_when_attribute``: a field's condition, ``name=value`` or
      ``name!=value``, on the field or an ancestor.
    - ``live_attributes``: attributes that mark a page or region that
      keeps updating itself because work it follows is still running; the
      product decides which (a page waiting for a person need not be).
    - ``confirm_attribute``: on a form or submitter that needs ``--yes``,
      its kind (AUTO-R-010).
    - ``confirm_form_attribute``: on a confirmation dialog (the product's
      shared component that asks before a form is sent), the id of the
      form it confirms; that dialog's ``confirm_attribute`` value marks the
      form, unless the form or one of its submitters carries its own.
    - ``clear_attribute``: on a submitter that clears the form's filters (a
      filter form's Clear filters): submitting with it sends only the
      form's kept fields, never its own name, as the page's script does.
      The kept fields are its hidden fields without ``filter_attribute``
      (a hidden field that carries a filter) and its fields marked with
      ``view_attribute`` (a view choice, not a filter).
    - ``notice_attribute``: on a notice component, its level.
    - ``notice_classes``: transitional, until a product's notice components
      carry ``notice_attribute``: notice classes and their levels, in
      precedence order (level classes first, then the base class that
      gives the default level).
    - ``error_summary_attribute``: on the error notice the product's base
      template draws as its error summary, whose links point at the fields
      they concern. When set, only links inside that summary give field
      errors; when unset, the links of every error notice do.
    - ``outcome_attribute``: on the landed page's status line, a POST's
      result (``saved``, ``refused``, ``invalid`` or ``none``), with its
      closed reason in ``outcome_reason_attribute`` (AUTO-R-018).
    - ``column_attribute``: on a table heading, the column's id.
    """

    csrf_fields: frozenset = frozenset({"csrfmiddlewaretoken"})
    form_id_field: str | None = None
    menu_class: str | None = None
    menu_group_class: str | None = None
    chrome_class: str | None = None
    unavailable_kind_attribute: str | None = None
    unavailable_class: str | None = None
    prerequisite_attributes: frozenset = frozenset()
    show_when_attribute: str | None = None
    live_attributes: frozenset = frozenset()
    confirm_attribute: str = "data-pk-confirm"
    confirm_form_attribute: str | None = None
    clear_attribute: str | None = None
    filter_attribute: str | None = None
    view_attribute: str | None = None
    notice_attribute: str | None = None
    notice_classes: dict = field(default_factory=dict)
    error_summary_attribute: str | None = None
    outcome_attribute: str | None = None
    outcome_reason_attribute: str | None = None
    column_attribute: str | None = None


class Node:
    """One element of the parsed page: tag, attributes and children."""

    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag, attrs, parent=None):
        """Keep the attributes as a dict (a valueless attribute maps to "")."""
        self.tag = tag
        self.attrs = {name: "" if value is None else value for name, value in attrs}
        self.children = []
        self.parent = parent

    def get(self, name, default=None):
        """An attribute's value, or ``default``."""
        return self.attrs.get(name, default)

    def classes(self):
        """The element's classes."""
        return set(self.attrs.get("class", "").split())

    def iter(self):
        """Every descendant element, depth first, in document order.

        A ``<template>`` element's content is inert, never part of the page
        or of a form a browser submits, so it is not descended into.
        """
        for child in self.children:
            if isinstance(child, Node):
                yield child
                if child.tag != "template":
                    yield from child.iter()

    def ancestors(self):
        """The element's ancestors, nearest first."""
        node = self.parent
        while node is not None:
            yield node
            node = node.parent

    def inside(self, nodes):
        """Whether the element is one of ``nodes`` or inside one of them."""
        nodes = nodes if isinstance(nodes, (set, frozenset)) else set(nodes)
        return self in nodes or any(node in nodes for node in self.ancestors())

    def hidden(self):
        """Whether the element or an ancestor is hidden from every reader."""
        return any(
            "hidden" in node.attrs or node.get("aria-hidden") == "true"
            for node in (self, *self.ancestors())
        )

    def text(self, *, raw=False, skip=()):
        """The element's visible text, whitespace collapsed unless ``raw``.

        Hidden and ``aria-hidden`` descendants are skipped, and so are the
        elements in ``skip`` (a description drawn inside the element it
        describes); a ``time`` element gives its ``datetime``.
        """
        parts = []
        self._text(parts, skip)
        value = "".join(parts)
        return value if raw else " ".join(value.split())

    def _text(self, parts, skip=()):
        """Collect the text of this element's children into ``parts``."""
        for child in self.children:
            if isinstance(child, str):
                parts.append(child)
            elif (
                child.tag in SILENT
                or "hidden" in child.attrs
                or child.get("aria-hidden") == "true"
                or child in skip
            ):
                continue
            elif child.tag == "time" and child.get("datetime"):
                parts.append(child.get("datetime"))
            else:
                if child.tag in BLOCKS or child.tag in {"p", "li", "br", "tr"}:
                    parts.append(" ")
                child._text(parts, skip)
                if child.tag in BLOCKS or child.tag in {"p", "li", "tr"}:
                    parts.append(" ")


class _Parser(HTMLParser):
    """Build a ``Node`` tree, closing elements as an HTML parser would."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#document", [])
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        """Open an element, first ending any element it implicitly ends."""
        ends = IMPLIED_END.get(tag, set())
        if tag in BLOCKS:
            ends = ends | {"p"}
        while len(self.stack) > 1 and self.stack[-1].tag in ends:
            self.stack.pop()
        node = Node(tag, attrs, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        """A self-closing element never takes children."""
        node = Node(tag, attrs, self.stack[-1])
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag):
        """Close the nearest open element of this tag; ignore a stray end tag."""
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        """Text belongs to the innermost open element."""
        self.stack[-1].children.append(data)


def parse(html):
    """Parse ``html`` into a ``Node`` tree."""
    parser = _Parser()
    parser.feed(html)
    parser.close()
    return parser.root


def slug(text, default="item"):
    """A stable key from a label: lowercase words joined by underscores."""
    value = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return value or default


def _unique(key, seen):
    """``key``, or ``key_2``, ``key_3``… when already used."""
    candidate, number = key, 2
    while candidate in seen:
        candidate = f"{key}_{number}"
        number += 1
    seen.add(candidate)
    return candidate


class _Page:
    """One extraction: the tree, its id index and the product's markup."""

    def __init__(self, html, markup, resolve_link):
        """Parse and index the page."""
        self.root = parse(html)
        self.markup = markup
        self.resolve_link = resolve_link
        self.by_id = {}
        # The confirm kind each confirmation dialog gives the form it names
        # (``Markup.confirm_form_attribute``), by that form's id.
        self.dialog_marks = {}
        for node in self.root.iter():
            if node.get("id") is not None:
                self.by_id.setdefault(node.get("id"), node)
            named = (
                node.get(markup.confirm_form_attribute)
                if markup.confirm_form_attribute
                else None
            )
            if named and node.get(markup.confirm_attribute):
                self.dialog_marks.setdefault(named, node.get(markup.confirm_attribute))
        main = next((node for node in self.root.iter() if node.tag == "main"), None)
        body = next((node for node in self.root.iter() if node.tag == "body"), None)
        self.main = main or body or self.root

    def described(self, node, attribute="aria-describedby"):
        """The text of the elements an ``aria-describedby`` list names."""
        texts = [
            self.by_id[name].text()
            for name in (node.get(attribute) or "").split()
            if name in self.by_id
        ]
        return " ".join(text for text in texts if text) or None

    # ---------------------------------------------------------------- title

    def title(self):
        """The first ``h1`` of the main region, else the document's title."""
        for node in self.main.iter():
            if node.tag == "h1":
                return node.text() or None
        for node in self.root.iter():
            if node.tag == "title":
                return node.text() or None
        return None

    # -------------------------------------------------------------- notices

    def notice_level(self, node):
        """The notice level of ``node``, or None when it is no notice."""
        marker = self.markup.notice_attribute
        if marker and node.get(marker) in {"success", "info", "warning", "error"}:
            return node.get(marker)
        # The map's order is its precedence: a level class ("notice-error")
        # comes before the base class every notice carries ("notice"), so
        # the base class gives only the default level.
        classes = set(node.classes())
        for name, level in self.markup.notice_classes.items():
            if name in classes:
                return level
        role = node.get("role")
        if role == "alert":
            return "error"
        if role == "status":
            return "info"
        return None

    def notices(self):
        """Each notice in the main region, outermost only, with its level."""
        found, taken = [], set()
        for node in self.main.iter():
            level = self.notice_level(node)
            if level is None or node.hidden() or node.inside(taken):
                continue
            taken.add(node)
            text = node.text()
            if text:
                found.append({"level": level, "text": text})
        return found

    def outcome(self):
        """The outcome marker on the landed page's status line, or None.

        Returns ``{"result", "reason", "message"}`` from the first element
        carrying the adapter's outcome marker with a known value.
        """
        name = self.markup.outcome_attribute
        if not name:
            return None
        for node in self.root.iter():
            value = node.get(name)
            if value in {"saved", "refused", "invalid", "none"}:
                reason = node.get(self.markup.outcome_reason_attribute or "")
                return {
                    "result": value,
                    "reason": reason or None,
                    "message": node.text() or None,
                }
        return None

    def live(self):
        """Whether the page marks work it follows as still running (``live``)."""
        names = self.markup.live_attributes
        return any(
            any(name in node.attrs for name in names) for node in self.root.iter()
        )

    # ---------------------------------------------------------------- links

    def link(self, node):
        """One link as a page reference, or None for an in-page or inert link."""
        href = node.get("href")
        if (
            href is None
            or href.startswith("#")
            or href.lower().startswith("javascript:")
            or node.get("aria-disabled") == "true"
        ):
            return None
        return {"text": node.text(), **self.resolve_link(href)}

    def links(self, scope, exclude=()):
        """The links inside ``scope`` and outside ``exclude``, without repeats."""
        found, seen = [], set()
        for node in scope.iter():
            if node.tag != "a" or node.inside(exclude) or node.hidden():
                continue
            item = self.link(node)
            if item is None:
                continue
            key = repr(sorted(item.items()))
            if key not in seen:
                seen.add(key)
                found.append(item)
        return found

    # --------------------------------------------------------------- tables

    def tables(self):
        """Each table with its columns and rows (cells keyed by column id)."""
        tables, ids = [], set()
        for number, table in enumerate(
            (node for node in self.main.iter() if node.tag == "table"), start=1
        ):
            caption = next(
                (node.text() for node in table.iter() if node.tag == "caption"),
                None,
            )
            rows = [
                node
                for node in table.iter()
                if node.tag == "tr" and next(_tables_of(node), None) is table
            ]
            head = [
                row for row in rows if any(a.tag == "thead" for a in row.ancestors())
            ]
            if not head and rows and all(cell.tag == "th" for cell in _cells(rows[0])):
                head = rows[:1]
            columns, seen = [], set()
            for cell in _cells(head[0]) if head else []:
                label = cell.text()
                marker = self.markup.column_attribute
                key = (
                    (cell.get(marker) if marker else None)
                    or cell.get("id")
                    or slug(label, "column")
                )
                columns.append({"id": _unique(key, seen), "label": label})
            body = []
            for row in rows:
                if row in head:
                    continue
                cells = {}
                for index, cell in enumerate(_cells(row)):
                    key = (
                        columns[index]["id"]
                        if index < len(columns)
                        else f"column_{index + 1}"
                    )
                    cells[key] = cell.text()
                body.append(
                    {
                        "cells": cells,
                        "links": self.links(row),
                        "forms": self.forms(row),
                    }
                )
            key = (
                table.get("id")
                or (slug(caption, "") if caption else "")
                or f"table_{number}"
            )
            tables.append(
                {
                    "id": _unique(key, ids),
                    "caption": caption,
                    "columns": columns,
                    "rows": body,
                }
            )
        return tables

    # ---------------------------------------------------------------- forms

    def controls(self, form):
        """The form's own controls, then those attached by ``form="id"``."""
        nested = {node for node in form.iter() if node.tag == "form"}
        own = [
            node
            for node in form.iter()
            if node.tag in {"input", "select", "textarea", "button"}
            and not node.inside(nested)
        ]
        identifier = form.get("id")
        if identifier:
            # Only controls are submitted: an <output> naming the form is a
            # value to read (``outputs``), never a field.
            own += [
                node
                for node in self.root.iter()
                if node.get("form") == identifier
                and node.tag in {"input", "select", "textarea", "button"}
                and node not in own
            ]
        # A control naming another form belongs to that form.
        return [node for node in own if node.get("form") in (None, identifier)]

    def label(self, node, form):
        """A control's accessible name: its label, aria-label or legend."""
        identifier = node.get("id")
        if identifier:
            for candidate in self.root.iter():
                if candidate.tag == "label" and candidate.get("for") == identifier:
                    return candidate.text() or None
        for ancestor in node.ancestors():
            if ancestor.tag == "label":
                return ancestor.text() or None
            if ancestor is form:
                break
        if node.get("aria-label"):
            return node.get("aria-label")
        labelled = self.described(node, "aria-labelledby")
        if labelled:
            return labelled
        return node.get("placeholder") or None

    def legend(self, node, form):
        """The legend of the nearest fieldset around ``node`` within ``form``."""
        for ancestor in node.ancestors():
            if ancestor is form:
                return None
            if ancestor.tag == "fieldset":
                for child in ancestor.children:
                    if isinstance(child, Node) and child.tag == "legend":
                        return child.text() or None
        return None

    def condition(self, node, form):
        """The field's ``show when`` condition, from it or an ancestor."""
        name = self.markup.show_when_attribute
        if not name:
            return None
        for candidate in (node, *node.ancestors()):
            value = candidate.get(name)
            if value:
                match = re.fullmatch(r"\s*([\w.-]+)\s*(!=|=)\s*(.*?)\s*", value)
                if match:
                    return {
                        "field": match.group(1),
                        "op": match.group(2),
                        "value": match.group(3),
                    }
            if candidate is form:
                return None
        return None

    def field_errors(self, node):
        """The error messages a control's description or the summary gives."""
        errors = []
        for name in (node.get("aria-describedby") or "").split():
            target = self.by_id.get(name)
            if target is None:
                continue
            marked = "error" in " ".join(target.classes())
            if (marked or target.get("role") == "alert") and target.text():
                errors.append(target.text())
        identifier = node.get("id")
        if identifier:
            errors += [
                link.text()
                for link in self.summary_links()
                if link.get("href") == f"#{identifier}" and link.text()
            ]
        return list(dict.fromkeys(errors))

    def summary_links(self):
        """Links inside the error summary, which point at the fields they concern.

        The summary is an error notice carrying the adapter's error-summary
        marker; without a marker, every error notice counts as one.
        """
        if not hasattr(self, "_summary_links"):
            marker = self.markup.error_summary_attribute
            self._summary_links = [
                node
                for notice in self.root.iter()
                if self.notice_level(notice) == "error"
                and (marker is None or marker in notice.attrs)
                for node in notice.iter()
                if node.tag == "a"
            ]
        return self._summary_links

    @staticmethod
    def limits(node):
        """The control's limits: length, range, step and pattern."""
        names = ("maxlength", "minlength", "min", "max", "step", "pattern", "accept")
        found = {}
        for name in names:
            value = node.get(name)
            if value is None:
                continue
            if name in {"maxlength", "minlength"} and value.isdigit():
                value = int(value)
            found[
                {"maxlength": "max_length", "minlength": "min_length"}.get(name, name)
            ] = value
        return found

    def fields(self, form, controls):
        """The form's visible fields, hidden values, submitters and kept names.

        The kept names are the fields a clearing submitter sends
        (``Markup.clear_attribute``), or None when the form has none.
        """
        fields, hidden, submitters, groups = [], {}, [], {}
        kept, clears = [], False
        markup = self.markup
        for node in controls:
            kind = (node.get("type") or "").lower()
            name = node.get("name")
            if node.tag == "button" or (node.tag == "input" and kind in SUBMIT_INPUTS):
                if node.tag == "button" and kind not in {"", "submit"}:
                    continue
                item = {
                    "name": name,
                    "value": node.get("value"),
                    "label": (
                        node.text() or node.get("value") or node.get("aria-label") or ""
                    ),
                    "_node": node,
                }
                if markup.clear_attribute and markup.clear_attribute in node.attrs:
                    item["clears"] = clears = True
                submitters.append(item)
                continue
            if not name or (node.tag == "input" and kind in IGNORED_INPUTS):
                continue
            if node.tag == "input" and kind == "hidden":
                # A disabled control is never submitted; a repeated name
                # carries every value, in order.
                if name not in self.markup.csrf_fields and "disabled" not in node.attrs:
                    if (
                        not (
                            markup.filter_attribute
                            and markup.filter_attribute in node.attrs
                        )
                        and name not in kept
                    ):
                        kept.append(name)
                    value = node.get("value") or ""
                    if name in hidden:
                        previous = hidden[name]
                        hidden[name] = [
                            *(previous if isinstance(previous, list) else [previous]),
                            value,
                        ]
                    else:
                        hidden[name] = value
                continue
            entry = self.field(node, form, kind)
            if (
                markup.view_attribute
                and markup.view_attribute in node.attrs
                and name not in kept
            ):
                kept.append(name)
            if entry["type"] in {"checkbox", "radio"}:
                group = groups.get((entry["type"], name))
                if group is not None:
                    group["choices"] += entry["choices"]
                    if entry["value"]:
                        if entry["type"] == "checkbox":
                            group["value"] += entry["value"]
                        else:
                            group["value"] = entry["value"]
                    group["required"] = group["required"] or entry["required"]
                    # The group is disabled only when every choice is.
                    if not entry.get("disabled"):
                        group.pop("disabled", None)
                    continue
                groups[(entry["type"], name)] = entry
            fields.append(entry)
        by_name = {entry["name"]: entry for entry in fields}
        for entry in fields:
            condition = entry.pop("_condition", None)
            if condition is not None:
                entry["depends_on"] = _depends_on(condition, by_name)
        return fields, hidden, submitters, (kept if clears else None)

    def field(self, node, form, kind):
        """One field's description."""
        name = node.get("name")
        entry = {
            "name": name,
            "label": self.label(node, form),
            "type": node.tag
            if node.tag in {"select", "textarea"}
            else (kind or "text"),
            "required": "required" in node.attrs,
            "value": None,
            "errors": self.field_errors(node),
        }
        limits = self.limits(node)
        if limits:
            entry["limits"] = limits
        if "disabled" in node.attrs:
            entry["disabled"] = True
        condition = self.condition(node, form)
        if condition:
            # Resolved into ``depends_on`` once every field is known.
            entry["_condition"] = condition
        if node.tag == "textarea":
            entry["value"] = node.text(raw=True).removeprefix("\n")
        elif node.tag == "select":
            options = [item for item in node.iter() if item.tag == "option"]
            entry["choices"] = [
                {"value": item.get("value", item.text()), "label": item.text()}
                for item in options
            ]
            chosen = [
                item.get("value", item.text())
                for item in options
                if "selected" in item.attrs
            ]
            if "multiple" in node.attrs:
                entry["multiple"] = True
                entry["value"] = chosen
            else:
                # As a browser does: the last selected option, else the
                # first enabled one.
                enabled = [
                    item.get("value", item.text())
                    for item in options
                    if "disabled" not in item.attrs
                ]
                entry["value"] = (
                    chosen[-1] if chosen else (enabled[0] if enabled else None)
                )
        elif kind in {"checkbox", "radio"}:
            value = node.get("value", "on")
            text = self.label(node, form) or value
            entry["label"] = self.legend(node, form) or (
                text if kind == "checkbox" else None
            )
            choice = {"value": value, "label": text}
            if "disabled" in node.attrs:
                # This choice alone is unavailable; a browser never sends it.
                choice["disabled"] = True
            entry["choices"] = [choice]
            checked = "checked" in node.attrs and "disabled" not in node.attrs
            if kind == "checkbox":
                entry["multiple"] = True
                entry["value"] = [value] if checked else []
            else:
                entry["value"] = value if checked else None
        elif kind == "password":
            # A secret's value is never put in a document (AUTO-R-005).
            entry["secret"] = True
        elif kind == "file":
            entry["value"] = None
        else:
            entry["value"] = node.get("value", "")
        return entry

    def form(self, node, number):
        """One form's description (AUTO-R-006)."""
        controls = self.controls(node)
        fields, hidden, submitters, kept = self.fields(node, controls)
        identifier = node.get("id") or (
            hidden.get(self.markup.form_id_field) if self.markup.form_id_field else None
        )
        method = "post" if (node.get("method") or "get").lower() == "post" else "get"
        prerequisites = []
        for candidate in (node, *node.iter()):
            for name in self.markup.prerequisite_attributes:
                value = candidate.get(name)
                if value:
                    prerequisites.append(value)
        hinted = bool(prerequisites)
        kind_marker = self.markup.unavailable_kind_attribute
        for item in submitters:
            control = item["_node"]
            disabled = (
                "disabled" in control.attrs or control.get("aria-disabled") == "true"
            )
            kind = control.get(kind_marker) if kind_marker else None
            item["available"], item["reason"] = not disabled, None
            if not disabled:
                continue
            reason = self.described(control)
            if kind == "prerequisite" or (kind is None and hinted):
                # A client prerequisite never blocks: the caller supplies
                # the change or the selection (AUTO-R-006).
                item["available"] = True
                if reason:
                    prerequisites.append(reason)
            else:
                item["reason"] = reason
                if kind == "temporary":
                    # An update or maintenance in progress: retry (exit 3).
                    item["temporary"] = True
        # A form is unavailable when the server disables every way to submit
        # it. A form whose only control is a disabled plain button (a
        # stand-in for the submitter the server withholds) is unavailable
        # too, with that button's reason.
        available = not submitters or any(item["available"] for item in submitters)
        reason = None if available else submitters[0]["reason"]
        temporary = not available and bool(submitters[0].get("temporary"))
        if not submitters:
            stand_in = next(
                (
                    item
                    for item in controls
                    if item.tag == "button"
                    and (item.get("type") or "").lower() == "button"
                    and (
                        "disabled" in item.attrs or item.get("aria-disabled") == "true"
                    )
                ),
                None,
            )
            if stand_in is not None:
                available, reason = False, self.described(stand_in)
                temporary = bool(
                    kind_marker and stand_in.get(kind_marker) == "temporary"
                )
        confirm = (
            node.get(self.markup.confirm_attribute)
            or next(
                (
                    item["_node"].get(self.markup.confirm_attribute)
                    for item in submitters
                    if item["_node"].get(self.markup.confirm_attribute)
                ),
                None,
            )
            or self.dialog_marks.get(node.get("id"))
        )
        clean = [
            {key: value for key, value in item.items() if key != "_node"}
            for item in submitters
        ]
        default = next((item for item in clean if item["available"]), None)
        target = self.resolve_link(node.get("action") or "")
        return {
            "id": identifier or f"form_{number}",
            "target": target,
            "method": method,
            "action_label": (default or (clean[0] if clean else {})).get("label"),
            "submitters": clean,
            "available": available,
            "reason": reason,
            **({"temporary": True} if temporary else {}),
            "prerequisites": list(dict.fromkeys(prerequisites)),
            "confirm": confirm or None,
            "fields": fields,
            "hidden": hidden,
            **({"kept": kept} if kept is not None else {}),
        }

    def unavailable(self, node):
        """An action the server shows unavailable without a form."""
        control = next(
            (
                item
                for item in (node, *node.iter())
                if item.get("aria-disabled") == "true" or "disabled" in item.attrs
            ),
            node,
        )
        label = node.text()
        return {
            "id": slug(label, "unavailable"),
            "target": None,
            "method": "post",
            "action_label": label or None,
            "submitters": [],
            "available": False,
            "reason": self.described(control),
            "prerequisites": [],
            "confirm": None,
            "fields": [],
            "hidden": {},
        }

    def outputs(self, scope):
        """The values the page shows in ``<output>`` elements, each once.

        An output is a value the page gives the reader to read or copy, not
        a field: nothing submits it (a backup key's challenge). Each has its
        ``name``, its accessible name as ``label`` (None without one) and its
        text as ``value``. The same name and value shown in several places
        (one per kind of computer) is listed once.
        """
        found, seen = [], set()
        for node in scope.iter():
            if node.tag != "output":
                continue
            entry = {
                "name": node.get("name") or None,
                "label": self.label(node, None),
                "value": node.text(),
            }
            key = (entry["name"], entry["value"])
            if key not in seen:
                seen.add(key)
                found.append(entry)
        return found

    def forms(self, scope, exclude=()):
        """The forms inside ``scope`` and outside ``exclude``, in order."""
        found = []
        marker = self.markup.unavailable_class
        for node in scope.iter():
            if node.inside(exclude):
                continue
            if node.tag == "form":
                found.append(self.form(node, len(found) + 1))
            elif marker and marker in node.classes():
                found.append(self.unavailable(node))
        return found

    # ----------------------------------------------------------------- menu

    def menu(self):
        """The menu's groups and entries, or None when the page has no menu."""
        name = self.markup.menu_class
        menu = next(
            (node for node in self.root.iter() if name and name in node.classes()),
            None,
        )
        if menu is None:
            return None
        group_class = self.markup.menu_group_class
        groups = [
            node
            for node in menu.iter()
            if (
                node.tag == "details" or (group_class and group_class in node.classes())
            )
            and not any(child.tag == "details" for child in node.iter())
        ]
        result = []
        loose = [
            node for node in menu.iter() if node.tag == "a" and not node.inside(groups)
        ]
        if loose:
            result.append({"label": "", "entries": [self.entry(a) for a in loose]})
        for group in groups:
            # A <details> group is named by its <summary>, a headed one by its
            # first heading.
            name = next(
                (
                    child
                    for child in group.iter()
                    if child.tag in ("summary", "h1", "h2", "h3", "h4", "h5", "h6")
                ),
                None,
            )
            entries = [self.entry(a) for a in group.iter() if a.tag == "a"]
            result.append(
                {"label": name.text() if name is not None else "", "entries": entries}
            )
        return result

    def entry(self, node):
        """One menu entry: its page, or why it is unavailable now."""
        link = self.link(node)
        if link is not None:
            return {**link, "available": True, "reason": None}
        # The reason may be drawn inside the entry (the shared shell's
        # sidebar shows it in view under the entry's name): it is the
        # reason, not part of the entry's text.
        reasons = {
            self.by_id[name]
            for name in (node.get("aria-describedby") or "").split()
            if name in self.by_id
        }
        return {
            "text": node.text(skip=reasons),
            "available": False,
            "reason": self.described(node),
        }


def _depends_on(condition, fields):
    """A condition as ``depends_on``: the field and the values that enable it.

    ``name=value`` is enabled by that value alone. ``name!=value`` is
    enabled by every other choice of the field it names; when that field
    offers no choices, the disabling values are given as ``except``.
    """
    if condition["op"] == "=":
        # ``FIELD=VALUE[,VALUE…]``: any listed value enables the field.
        values = [value.strip() for value in condition["value"].split(",")]
        return {"field": condition["field"], "values": [v for v in values if v]}
    controlling = fields.get(condition["field"]) or {}
    choices = [choice["value"] for choice in controlling.get("choices") or ()]
    if choices:
        return {
            "field": condition["field"],
            "values": [value for value in choices if value != condition["value"]],
        }
    return {"field": condition["field"], "values": [], "except": [condition["value"]]}


def _tables_of(node):
    """The tables around ``node``, nearest first."""
    return (ancestor for ancestor in node.ancestors() if ancestor.tag == "table")


def _cells(row):
    """A row's own cells, in order."""
    return [
        child
        for child in row.children
        if isinstance(child, Node) and child.tag in {"td", "th"}
    ]


def extract(html, *, markup, resolve_link, menu=False):
    """Describe a rendered page: the members of its page document.

    ``resolve_link(href)`` returns ``{"page", "args", "query"}`` for an
    admin page or ``{"url"}`` otherwise (an empty ``href`` is the current
    page). ``menu`` adds the menu's groups (the home page only). An outcome
    marker on the page is returned as ``outcome_marker``, for the adapter's
    outcome reader, not as a document member.
    """
    page = _Page(html, markup, resolve_link)
    # Body rows carry their own links and forms; a header row's (a sort
    # control) belong to the page.
    rows = {
        node
        for node in page.main.iter()
        if node.tag == "tr" and any(cell.tag == "td" for cell in _cells(node))
    }
    menu_nodes = [
        node
        for node in page.root.iter()
        if markup.menu_class and markup.menu_class in node.classes()
    ]
    chrome = {
        node
        for node in page.main.iter()
        if markup.chrome_class and markup.chrome_class in node.classes()
    }
    members = {
        "title": page.title(),
        "notices": page.notices(),
        "live": page.live(),
        "tables": page.tables(),
        "links": page.links(page.main, exclude=rows | set(menu_nodes) | chrome),
        "forms": page.forms(page.main, exclude=rows | chrome),
    }
    outputs = page.outputs(page.main)
    if outputs:
        # Present only on a page that shows one, as ``menu`` is.
        members["outputs"] = outputs
    if menu:
        members["menu"] = page.menu() or []
    marked = page.outcome()
    if marked is not None:
        # Read by the adapter's outcome reader; never printed as a member.
        members["outcome_marker"] = marked
    return members
