"""Every review answer's Apply form against the dialog it answers (#2779).

A review answer (a fragment the shared review dialog shows) draws its own
complete Apply form with ``{% reviewapply %}``, which the command line's
generic ``post`` submits, while the browser's dialog posts the same fields
to its own Apply address with its own action (components/confirm-dialog.html;
UX conventions, "Review dialog"). Both must name the same request, or the
command line applies something other than what a person's Apply does.
This test pairs every ``{% reviewapply %}`` in the templates with every
review dialog include it can answer, read from the compiled templates:

- **Form id.** The answer's form id is its dialog's ``<dialog_id>-apply``
  (the dialog's own Apply form id, which a field the answer draws names in
  its ``form`` attribute), and such a dialog exists.
- **Action.** The answer's ``action`` is the dialog's ``apply_action``
  (both ``confirm`` by default).
- **Address.** The answer's ``url`` (a ``{% url %}`` route) is the
  dialog's ``apply_url``. An answer without one posts to the address its
  review was posted to, so each form that opens that dialog
  (``data-review-open``) posts where the dialog's Apply does.

A dialog's ``apply_url`` or an opening form's action is a ``{% url %}``
in its own template, or a variable its view supplies: ``VIEW_ROUTES``
names the route of each such variable a comparison needs; any other
variable is compared by name, the page's view supplying both.
"""

import re
from functools import cache
from pathlib import Path

import pytest
from django.template import engines
from django.template.defaulttags import FirstOfNode, URLNode
from django.template.loader_tags import IncludeNode
from django.urls import reverse

from parishkit.stewardship.accounts.templatetags.stewardship import ReviewApplyNode

ROOT = Path(__file__).parents[2] / "src/parishkit/stewardship"
DIALOG = "stewardship/components/confirm-dialog.html"
# Review dialogs with no Apply, so no answer of theirs carries one: the
# report email preview's dialog only shows the rendered email (Close).
NO_APPLY = frozenset({"report-preview-dialog"})
# The route of each view-supplied address a pairing compares with a route,
# by the template that uses it and its variable: what the view puts there.
VIEW_ROUTES = {
    ("stewardship/users-leaders.html", "apply_url"): "admin:users",
    ("stewardship/users-emails.html", "emails_url"): "admin:user_leader_emails",
    ("stewardship/user-entry.html", "apply_url"): "admin:users",
    ("stewardship/schedule-entry.html", "apply_url"): "admin:schedule_settings",
    ("stewardship/schedule-calendar.html", "apply_url"): "admin:schedule_settings",
    ("stewardship/schedule-reconcile.html", "list_url"): "admin:schedule_settings",
    ("stewardship/artwork-settings.html", "page_url"): "admin:artwork_settings",
    ("stewardship/branding-settings.html", "page_url"): "admin:branding_settings",
}
OPENING = re.compile(r"<form\b[^>]*>")
URL_TAG = re.compile(r"""\{%\s*url\s+'([\w:]+)'\s*%\}""")
VARIABLE = re.compile(r"\{\{\s*([\w.]+)\s*\}\}")


def _walk(nodelist, seen):
    """Every node under ``nodelist``, each once (an ``if`` lists its
    branches twice: as child node lists and as conditions)."""
    for node in nodelist:
        if id(node) in seen:
            continue
        seen.add(id(node))
        yield node
        for attribute in getattr(node, "child_nodelists", ()):
            yield from _walk(getattr(node, attribute, None) or (), seen)
        for _, branch in getattr(node, "conditions_nodelists", ()):
            yield from _walk(branch, seen)


def _literal(expression):
    """A filter expression's string literal, or None for a variable."""
    token = expression.token
    return token[1:-1] if token[:1] in "\"'" and token[-1:] == token[:1] else None


@cache
def templates():
    """Every Stewardship template: name, source and compiled nodes."""
    engine = engines["django"].engine
    found = {}
    for path in sorted(ROOT.rglob("templates/**/*.html")):
        name = path.as_posix().split("/templates/", 1)[1]
        nodes = list(_walk(engine.get_template(name).nodelist, set()))
        found[name] = (path.read_text(encoding="utf-8"), nodes)
    return found


def _assigned(nodes):
    """What ``{% url … as x %}`` and ``{% firstof … as x %}`` assign, by name:
    routes and literal candidates."""
    assigned = {}
    for node in nodes:
        if isinstance(node, URLNode) and node.asvar:
            assigned.setdefault(node.asvar, set()).add(("route", node.view_name.var))
        if isinstance(node, FirstOfNode) and getattr(node, "asvar", None):
            assigned.setdefault(node.asvar, set()).update(
                ("literal", _literal(value)) for value in node.vars
            )
    return assigned


def address(template, expression):
    """Where an address expression in ``template`` points: ``("route", name)``
    for a ``{% url %}`` or a variable whose route is known, else
    ``("variable", name)``, the view's own value."""
    _, nodes = templates()[template]
    routes = {
        value for kind, value in _assigned(nodes).get(expression, ()) if kind == "route"
    }
    if len(routes) == 1:
        return ("route", routes.pop())
    if (template, expression) in VIEW_ROUTES:
        return ("route", VIEW_ROUTES[(template, expression)])
    return ("variable", expression)


@cache
def dialogs():
    """Every review dialog include: (template, dialog id, address, action)."""
    found = []
    for name, (_, nodes) in templates().items():
        for node in nodes:
            if not isinstance(node, IncludeNode):
                continue
            if _literal(node.template) != DIALOG:
                continue
            extra = node.extra_context
            if extra.get("review") is None or extra["review"].token != "True":
                continue
            action = extra.get("apply_action")
            found.append(
                (
                    name,
                    _literal(extra["dialog_id"]),
                    address(name, extra["apply_url"].token),
                    _literal(action) if action else "confirm",
                )
            )
    return found


@cache
def answers():
    """Every review answer's Apply: (template, form id, address, action).

    ``address`` is the route of its ``url``, or None for the address its
    review was posted to. An id chosen with ``{% firstof … as %}`` gives one
    entry per candidate.
    """
    found = set()
    for name, (_, nodes) in templates().items():
        assigned = _assigned(nodes)
        for node in nodes:
            if not isinstance(node, ReviewApplyNode) or name == DIALOG:
                continue
            arguments = node.arguments
            assert "id" in arguments, f"{name}: a review answer's Apply has no id"
            identifier = _literal(arguments["id"])
            ids = (
                {identifier}
                if identifier
                else {
                    value
                    for kind, value in assigned.get(arguments["id"].token, ())
                    if kind == "literal"
                }
            )
            assert ids, f"{name}: no id for {arguments['id'].token}"
            url = arguments.get("url")
            target = address(name, url.token) if url else None
            assert target is None or target[0] == "route", (name, url.token)
            action = _literal(arguments["action"]) if "action" in arguments else None
            for each in ids:
                found.add((name, each, target, action or "confirm"))
    return sorted(found, key=str)


def openings(dialog_id):
    """Where each form that opens ``dialog_id`` posts: (template, address)."""
    found = []
    for name, (source, _) in templates().items():
        for tag in OPENING.findall(source):
            if f'data-review-open="{dialog_id}"' not in tag:
                continue
            action = re.search(r'action="([^"]*)"', tag)
            assert action, f"{name}: the form opening {dialog_id} names no address"
            value = action.group(1).split("#", 1)[0]
            route = URL_TAG.fullmatch(value)
            variable = VARIABLE.fullmatch(value)
            assert route or variable, (name, value)
            found.append(
                (
                    name,
                    ("route", route.group(1))
                    if route
                    else address(name, variable.group(1)),
                )
            )
    return found


def test_every_answer_and_dialog_is_found():
    """The pairing below covers what the templates hold: at least the 24
    answer templates #2779 slice 2d gave an Apply form, and every review
    dialog with an Apply is answered by one."""
    assert len({name for name, *_ in answers()}) >= 24
    answered = {identifier.removesuffix("-apply") for _, identifier, *_ in answers()}
    with_apply = {dialog_id for _, dialog_id, *_ in dialogs()} - NO_APPLY
    assert with_apply <= answered, with_apply - answered
    for template, variable in VIEW_ROUTES:
        assert template in templates(), template
        reverse(VIEW_ROUTES[(template, variable)])


@pytest.mark.parametrize(
    ("template", "identifier", "target", "action"),
    answers(),
    ids=[f"{name.split('/')[-1]}:{identifier}" for name, identifier, *_ in answers()],
)
def test_each_answer_applies_as_its_dialog_does(template, identifier, target, action):
    """The answer's Apply form id, action and address are its dialog's."""
    assert identifier.endswith("-apply"), identifier
    dialog_id = identifier.removesuffix("-apply")
    paired = [entry for entry in dialogs() if entry[1] == dialog_id]
    assert paired, f"{template}: no review dialog {dialog_id}"
    for page, _, dialog_address, dialog_action in paired:
        assert action == dialog_action, (page, dialog_id)
        if target is not None:
            assert dialog_address == target, (page, dialog_id)
            continue
        # Posted to the review's own address: each form opening this dialog
        # on this page, or in a partial it includes, posts where Apply does.
        opened = openings(dialog_id)
        assert opened, f"{page}: nothing opens {dialog_id}"
        for opener, opening_address in opened:
            assert opening_address == dialog_address, (opener, page, dialog_id)
