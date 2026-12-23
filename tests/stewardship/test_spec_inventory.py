"""Every surface Stewardship offers is named in a Stewardship spec (#3020).

Each collector below reads one kind of surface from the code, and the test
looks for each item's own name in the specs under docs/specs/stewardship.
Items no spec named when this began stand in ``LISTED``. That list can only
shrink: an unlisted item no spec names (a new one, or one whose last mention
was removed), and a listed item that is now specified or gone, both fail with
what to do. A deliberate exception stands there with its reason.

A name counts only where a spec writes it as code (in backticks or a fenced
block) and as a whole word, because many names (``backup``, ``initial``) are
also ordinary English. What counts for each kind is its ``Kind``'s ``written``.

Left out, because no simple and reliable reading of the code gives them or
because no spec should have to name each one:

- SQL functions and triggers: nearly all are internal helpers and guards.
- Audit types a trigger builds from a prefix and a state (``BUILT_TYPES``).
- The parish, campaign and schedule values of the active configuration: the
  validators hold their keys as literals inside functions.
- The operational log's ``Event`` types: of log types, only audit ones count.
- The names under ``password_files``, which are service identities.
- Environment variables: most are the YAML keys in another spelling, but a few
  (``PARISHKIT_DEBUG_LOGGING``) have no key and are not checked.
- Admin pages' navigation keys: test_admin_page_names.py holds every page with
  a fixed name to the spec's table, and all their addresses are checked here.
- ``pk-admin exports clean``, which only the host's shell wrapper knows.
"""

import ast
import re
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import NamedTuple

import pytest
import yaml

from parishkit.stewardship import (
    admin_cli,
    cli,
    deployment,
    local_urls,
    runtime_budget,
    runtime_network,
)
from parishkit.stewardship.accounts.configuration_schema import INTEGRATION_FIELDS
from parishkit.stewardship.audit.log_descriptions import DIRECT_AUDIT_TYPES
from parishkit.stewardship.audit.refusal_context import GENERIC_VERBS
from parishkit.stewardship.audit.schemas import Action
from parishkit.stewardship.jobs.outbox_models import DELIVERY_PURPOSES
from parishkit.stewardship.jobs.queue_wait import TASK_QUEUES

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "src/parishkit/stewardship"
SPECS = ROOT / "docs/specs/stewardship"
# Under docs/, so that shortening the list runs no heavy CI job.
LISTED = ROOT / "docs/development/stewardship-unspecified.yaml"


# --- What the specs name ------------------------------------------------------


class Code(NamedTuple):
    """The specs' code: each inline span, and all of it as one text."""

    spans: frozenset
    text: str

    def word(self, name):
        """Whether ``name`` stands in the code as a whole word."""
        return bool(re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", self.text))


def code_in(markdown):
    """The ``Code`` of one Markdown text; a wrapped span reads as one line."""
    fences = []

    def fence(match):
        """Keep a fenced block's content, and take it out of the prose."""
        fences.append(match[2])
        return "\n\n"

    prose = re.sub(
        r"^ *(`{3,}|~{3,})[^\n]*\n(.*?)^ *\1[^\n]*$", fence, markdown, flags=re.S | re.M
    )
    spans = [
        " ".join(match[2].split())
        # By paragraph, so a stray backtick cannot turn the rest inside out.
        for paragraph in re.split(r"\n\s*\n", prose)
        for match in re.finditer(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", paragraph, re.S)
    ]
    return Code(frozenset(spans), "\n".join([*spans, *fences]))


@cache
def specified():
    """The ``Code`` of every Stewardship spec."""
    files = sorted(SPECS.rglob("*.md"))
    assert files, "No Stewardship spec was found."
    return code_in("\n\n".join(path.read_text(encoding="utf-8") for path in files))


def named(name, code):
    """A name of several words anywhere in code; a plain word as a whole span."""
    return name in code.spans if name.isalpha() else code.word(name)


def route_named(path, code):
    """The whole path from the root, whatever its parameters are called."""
    if path == "/":
        return "/" in code.spans
    text = re.sub(r"https?://[\w.:-]+", "", code.text)
    text = re.sub(r"<[^<>\s]*>|\{[^{}\s]*\}", "<>", text)
    # No longer path may count: not one before it, nor one that goes on.
    end = r"(?![\w<-])" if path.endswith("/") else r"(?![\w</-])"
    return bool(re.search(r"(?<![\w/<>.-])" + re.escape(path) + end, text))


def key_named(name, code):
    """``section.key``, or the key alone when it is no ordinary word."""
    key = name.rpartition(".")[2]
    return code.word(name) or ("_" in key and code.word(key))


def command_named(name, code):
    """After ``pk-stewardship`` or, unless a plain word, by itself."""
    return code.word(f"pk-stewardship {name}") or (
        not name.isalpha() and code.word(name)
    )


# --- What the code offers -----------------------------------------------------


def routes(patterns=None, prefix="/"):
    """Every address of the LOCAL URL configuration, which holds them all.

    Parameters read ``<>``. A page's form without its trailing slash only
    redirects to the page, so it is not a surface of its own.
    """
    found = set()
    for pattern in local_urls.urlpatterns if patterns is None else patterns:
        path = prefix + re.sub(r"<[^>]*>", "<>", str(pattern.pattern))
        if hasattr(pattern, "url_patterns"):
            found |= routes(pattern.url_patterns, path)
        elif not hasattr(pattern.callback, "redirect_target"):
            found.add(path)
    return found


def admin_routes():
    """The addresses under /admin/."""
    return {path for path in routes() if path.startswith("/admin/")}


def family_routes():
    """Every other address: public, Family, health and metrics."""
    return routes() - admin_routes()


# Where the deployment loader's sections stand, by the label it gives each.
# A new section's label is missing here and fails the collector.
SECTIONS = {
    "deployment": "deployment",
    "paths": "paths",
    "postgres": "postgres",
    "valkey": "valkey",
    "secrets": "secrets",
    "authentication limits": "authentication_limits",
    "operational alerts": "operational_alerts",
}
# Other tools' sections, and maps keyed by service identity.
NOT_KEYS = {"top-level", "database password files", "Valkey password files"}


def configuration_keys():
    """The keys the deployment loader admits, recorded as it checks them.

    A key reads ``section.key``; one outside any section, ``deployment.key``.
    """
    found = set()
    admit = deployment._mapping

    def record(value, keys, label):
        """Note the section's keys, then check it as the loader does."""
        if label not in NOT_KEYS:
            found.update(f"{SECTIONS[label]}.{key}" for key in keys)
        return admit(value, keys, label)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(deployment, "_mapping", record)
        deployment.load_deployment(document={}, environ={})
    # These two sections' keys are their dataclasses' fields.
    for section, owner in (
        ("runtime_budget", runtime_budget.RuntimeBudget),
        ("runtime_network", runtime_network.RuntimeNetwork),
    ):
        found |= {f"{section}.{key}" for key in owner.__dataclass_fields__}
    # Accepted from old documents and ignored, so nothing to specify.
    return found - {f"deployment.{key}" for key in deployment.RETIRED_KEYS}


def integration_settings():
    """Each integration's settings, as ``integration.setting``."""
    required = {
        f"{kind}.{name}" for kind, names in INTEGRATION_FIELDS.items() for name in names
    }
    # The one optional setting, which the validator holds as a literal.
    return required | {"email.sender_name"}


def task_kinds():
    """The string each module's ``TASK_TYPE`` (or ``…_TASK_TYPE``) constant holds."""
    found = set()
    for path in PACKAGE.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if "TASK_TYPE = " not in source:
            continue
        for node in ast.parse(source).body:
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id.endswith("TASK_TYPE")
            ):
                found.add(node.value.value)
    # The queue registry is pinned to the scheduler's real handlers.
    assert set(TASK_QUEUES) <= found
    return found


def stewardship_commands():
    """The flat parser's commands, and those handed over before it runs.

    The latter are every string cli.py compares ``arguments`` with, however
    it writes the comparison.
    """
    first = set()
    for test in ast.walk(ast.parse(Path(cli.__file__).read_text(encoding="utf-8"))):
        if isinstance(test, ast.Compare):
            parts = list(ast.walk(test))
            if any(isinstance(p, ast.Name) and p.id == "arguments" for p in parts):
                values = {p.value for p in parts if isinstance(p, ast.Constant)}
                first |= {value for value in values if isinstance(value, str)}
    assert first, "cli.main no longer hands over any command this way."
    return {*cli._COMMAND_OPTIONS, *first}


class Kind(NamedTuple):
    """One kind of surface, and when a spec names one of its items."""

    collect: Callable
    named: Callable
    # How a spec writes the name so that it counts, for the failure text.
    written: str


ROUTE = "its whole path in backticks, with parameters as `<name>`"
KEY = "`section.key`, or the key alone if it has an underscore"
VALUE = "the name in backticks, alone if it is one plain word"
KINDS = {
    "admin_routes": Kind(admin_routes, route_named, ROUTE),
    "family_routes": Kind(family_routes, route_named, ROUTE),
    "pk_stewardship_commands": Kind(
        stewardship_commands,
        command_named,
        "`pk-stewardship NAME`, or `NAME` alone if it has a hyphen",
    ),
    # The specs introduce these few by themselves (`get`, `post`).
    "pk_admin_commands": Kind(
        lambda: set(admin_cli.BY_NAME) | GENERIC_VERBS,
        lambda name, code: named(name, code) or code.word(f"pk-admin {name}"),
        "`pk-admin NAME`, or `NAME` alone",
    ),
    "configuration_keys": Kind(configuration_keys, key_named, KEY),
    "integration_settings": Kind(integration_settings, key_named, KEY),
    "task_kinds": Kind(task_kinds, named, VALUE),
    "audit_actions": Kind(
        lambda: {str(action) for action in Action} | DIRECT_AUDIT_TYPES, named, VALUE
    ),
    "email_kinds": Kind(lambda: set(DELIVERY_PURPOSES), named, VALUE),
}


# --- The list, and the check --------------------------------------------------


def problems(kind, offered, missing, listed, exceptions):
    """What to do about each item the list and the specs disagree on.

    ``offered`` is what the code has, ``missing`` the part no spec names.
    """
    where = LISTED.relative_to(ROOT).as_posix()
    known = set(listed) | set(exceptions)
    found = [
        f"{kind}: no Stewardship spec names {name!r}: it is new, or its last mention "
        f"was removed. Describe it in the spec it belongs to under "
        f"{SPECS.relative_to(ROOT).as_posix()}, written as {KINDS[kind].written}. "
        f"Only if no spec should name it, add it with the reason under 'exceptions' "
        f"in {where}."
        for name in sorted(missing - known)
    ]
    for name in sorted(known - missing):
        why = "a spec names it now" if name in offered else "the code no longer has it"
        found.append(f"{kind}: {name!r}: {why}. Delete its line from {where}.")
    return found


@cache
def lists():
    """The list file: ``not_yet_specified`` and ``exceptions``, each by kind."""
    return yaml.safe_load(LISTED.read_text(encoding="utf-8"))


@pytest.mark.parametrize("kind", KINDS)
def test_every_surface_is_specified_or_listed(kind):
    """A new surface needs a spec, and the list of those without one shrinks."""
    offered = KINDS[kind].collect()
    assert offered, f"Nothing was collected for {kind}."
    code = specified()
    missing = {name for name in offered if not KINDS[kind].named(name, code)}
    found = problems(
        kind,
        offered,
        missing,
        lists()["not_yet_specified"].get(kind, []),
        lists()["exceptions"].get(kind, {}),
    )
    assert not found, "\n" + "\n".join(found)


def test_the_list_is_sorted_and_each_exception_has_a_reason():
    """One place per item, in order, so that two changes seldom collide."""
    listed, exceptions = lists()["not_yet_specified"], lists()["exceptions"]
    assert set(listed) | set(exceptions) <= set(KINDS)
    for kind, names in listed.items():
        assert names == sorted(set(names)), f"Sort {kind}, each name once."
        assert not set(names) & set(exceptions.get(kind, {})), f"{kind}: listed twice."
    for kind, reasons in exceptions.items():
        for name, reason in reasons.items():
            assert isinstance(reason, str) and reason.strip(), f"{kind}: why {name}?"


# --- The check's own parts ----------------------------------------------------


def test_only_code_counts_and_only_as_a_whole_word():
    code = code_in(
        "The receipt and family_login.\n\n`family_logout_all`, `pk-stewardship\n"
        "backup`, `digest`, `the reminder`\n\n```sh\npk-admin login start --name x\n"
        "```\n"
    )
    assert named("digest", code) and not named("receipt", code)
    # A plain word inside a longer span is prose, not the name.
    assert not named("reminder", code)
    assert not named("family_login", code) and not named("family_logout", code)
    assert command_named("backup", code) and named("login start", code)
    assert not command_named("backup", code_in("`backup`, `pk-stewardship backup-x`"))


def test_a_route_counts_only_by_its_whole_path():
    code = code_in("`/admin/users/<user>/edit/`, `/admin/login`, `/admin/setup/source`")
    assert route_named("/admin/users/<>/edit/", code)
    assert route_named("/admin/login", code)
    assert not route_named("/admin/users/", code)
    assert not route_named("/admin/setup", code)
    assert not route_named("/", code) and route_named("/", code_in("`/`"))


def test_an_ordinary_word_needs_its_section():
    code = code_in("`port`, `valkey.host`, `mail_consumers: 2`")
    assert key_named("valkey.host", code) and not key_named("valkey.port", code)
    assert key_named("deployment.mail_consumers", code)


def test_the_messages_say_what_to_do():
    unnamed, specified_now, gone = problems(
        "email_kinds", {"a", "b", "c"}, {"a", "c"}, ["b", "d"], {"c": "Internal."}
    )
    assert "names 'a': it is new, or its last mention was removed" in unnamed
    assert "'b': a spec names it now" in specified_now
    assert "'d': the code no longer has it" in gone
