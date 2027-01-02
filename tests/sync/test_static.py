"""Static assets: the adopted family and Sync layers, served by staticfiles."""

import re
from pathlib import Path

import pytest
from django.apps import apps
from django.conf import settings
from django.contrib.staticfiles import finders
from test_ui_family_layer import light_half, rules, strip_comments

import parishkit.sync as sync
import parishkit.ui as ui
from parishkit.sync import cli

# Where each half of the assets ships: the shared family layer, and Sync's.
FAMILY = Path(ui.__file__).parent / "static" / "parishkit"
SYNC = Path(sync.__file__).parent

# The shared app's files that Sync does not load.
OPTIONAL = (
    "comfortable.css",
    "fallback-light.css",
    "toggletip.css",
    "toggletip.js",
    "help.css",
    "help.js",
    "reorder.css",
    "reorder.js",
    "pinned-actions.css",
    "pinned-actions.js",
    "tabs.js",
)

ASSETS = (
    "parishkit/parishkit.css",
    "parishkit/icons.svg",
    "parishkit/theme.js",
    "parishkit/fallback-light.css",
    "parishkit/shell.css",
    "parishkit/shell.js",
    "parishkit/nav-groups.css",
    "parishkit/nav-groups.js",
    "sync/sync.css",
    "sync/sync.js",
    "sync/components/shell.css",
    "sync/components/states.css",
    "sync/components/wizard.css",
    "sync/components/wizard.js",
    "sync/components/settings.css",
    "sync/components/settings.js",
    "sync/components/credentials.css",
    "sync/components/config-form.css",
    "sync/components/config-form.js",
    "sync/components/collection-table.css",
    "sync/components/collection-table.js",
    "sync/components/picker.css",
    "sync/components/picker.js",
    "sync/components/module-requests.js",
    "sync/components/runs.css",
    "sync/components/runs.js",
)


def test_staticfiles_is_installed_and_every_asset_is_found():
    """The finders locate each asset the shell links."""
    assert "django.contrib.staticfiles" in settings.INSTALLED_APPS
    assert settings.STATIC_URL == "/static/"
    for name in ASSETS:
        assert finders.find(name), name


def test_every_static_reference_in_a_template_is_found():
    """Each literal ``{% static %}`` in Sync's templates names a file the
    finders find, so a template left with a moved file's old path fails."""
    stale = []
    count = 0
    for template in sorted(SYNC.rglob("templates/**/*.html")):
        text = template.read_text()
        names = re.findall(r"""\{%\s*static\s+(?:"([^"]+)"|'([^']+)')\s*%\}""", text)
        # A computed name could not be checked, so none may slip past.
        assert len(names) == len(re.findall(r"\{%\s*static\s", text)), template
        count += len(names)
        for name in map("".join, names):
            if finders.find(name) is None:
                stale.append((template.name, name))
    assert stale == []
    assert count >= 100


def test_sync_layer_imports_the_shared_family_layer():
    """sync.css imports the shared app's parishkit.css, its fallback-light.css
    and then its shell.css by relative addresses, in that order, and only
    those copies ship: Sync keeps none of the family files (#2600) and no
    shell of its own (#2627, UI-R-007)."""
    text = Path(finders.find("sync/sync.css")).read_text()
    family = text.index('@import url("../parishkit/parishkit.css");')
    light = text.index('@import url("../parishkit/fallback-light.css");')
    shell = text.index('@import url("../parishkit/shell.css");')
    # The shared collapsible menu groups' sheet (UI-R-008), after the shell.
    assert (
        family
        < light
        < shell
        < text.index('@import url("../parishkit/nav-groups.css");')
    )
    for name in (
        "parishkit.css",
        "fallback-light.css",
        "icons.svg",
        "theme.js",
        "shell.css",
        "shell.js",
        "nav-groups.css",
        "nav-groups.js",
    ):
        (found,) = finders.find(f"parishkit/{name}", find_all=True)
        assert Path(found).parent == FAMILY, name
        # sync/components/shell.css is the Dashboard's own sheet, not a copy
        # (tests/test_ui_shell.py checks that no Sync sheet copies the shell).
        dashboard = SYNC / "core/static/sync/components/shell.css"
        copies = [p for p in SYNC.rglob(name) if p != dashboard]
        assert copies == [], name


def test_sync_loads_the_light_fallback_and_no_other_optional_family_file():
    """The shared app also holds files for products that choose them: two
    sheets (#2607), the toggletip (#2610), the Help panel (#2616), drag to
    reorder (#2995), the pinned row actions (#3277, until its work resumes)
    and the tab row's script (#3423). Only Settings' section links load
    ``tabs.js`` (#2517; Sync's two-tab rows fit), and only Logs and Audit
    the toggletip, for Search's help (#2517). Sync takes
    ``fallback-light.css`` for the browser floor (#2691), by ``@import``
    straight after the family layer, so it comes after ``parishkit.css`` and
    before the shared shell and Sync's accent as on Stewardship's pages; no
    other file of Sync's names it. Sync keeps the default density and has no
    Help panel or list to drag: none of its files, nor the family files they
    load (shell.css and shell.js included), name the other optional files."""
    text = Path(finders.find("sync/sync.css")).read_text()
    assert re.findall(r"@import[^;]*;", strip_comments(text)) == [
        '@import url("../parishkit/parishkit.css");',
        '@import url("../parishkit/fallback-light.css");',
        '@import url("../parishkit/shell.css");',
        '@import url("../parishkit/nav-groups.css");',
    ]
    loaded = [
        path
        for path in sorted(SYNC.rglob("*"))
        if path.suffix in (".html", ".css", ".js", ".py")
    ]
    family = ("parishkit.css", "theme.js", "shell.css", "shell.js")
    loaded += [FAMILY / name for name in family]
    assert SYNC / "core" / "templates" / "sync" / "base.html" in loaded
    sync_css = SYNC / "core" / "static" / "sync" / "sync.css"
    naming = {
        name: [path for path in loaded if name in path.read_text()] for name in OPTIONAL
    }
    # Found, so a renamed file fails here instead of passing unseen.
    assert all(finders.find(f"parishkit/{name}") for name in naming)
    templates = SYNC / "core" / "templates" / "sync"
    chosen = {
        "fallback-light.css": [sync_css],
        "tabs.js": [templates / "settings.html"],
        "toggletip.css": [templates / "logs.html"],
        "toggletip.js": [templates / "logs.html"],
    }
    assert naming == {name: chosen.get(name, []) for name in OPTIONAL}
    viewer = [templates / "logs_viewer.html"]
    used = {"data-tip-toggle": viewer, "tip-note": viewer}
    for name in ("data-density", "data-tip-toggle", "tip-note", "data-help-"):
        naming_it = [path for path in loaded if name in path.read_text()]
        assert naming_it == used.get(name, []), name


# Sync's sheets that use light-dark(), and the @supports test that gives
# browsers without it the light values (UI-B-001, #2691). The test names
# currentcolor, not a literal colour, so it reads as no colour of its own.
LIGHT_DARK_SHEETS = ("sync/sync.css", "sync/components/signin.css")
LIGHT_FALLBACK = "@supports not (color: light-dark(currentcolor, currentcolor))"


def keyed_declarations(css):
    """List ``((selector, property), value)`` for each innermost rule's
    declarations, once per selector in its list."""
    return [
        ((selector, name), value)
        for selectors, pairs in rules(css)
        for selector in selectors
        for name, value in pairs
    ]


def light_fallback_mismatches(css):
    """Name each light-dark() value in ``css`` whose light half its fallback
    blocks lack, repeat or change, and each fallback entry with no such value.

    Values are keyed by selector and property, so a token a component sets on
    its own element (``--logo-plate``) needs its fallback on that selector.
    """
    # Without comments or @import statements, which would read as part of
    # the next rule's selector.
    css = re.sub(r"@import[^;]*;", "", strip_comments(css))
    blocks, rest, start = [], "", 0
    # Each fallback block, found by brace depth; the rest is everything else.
    for match in re.finditer(re.escape(LIGHT_FALLBACK) + r"\s*\{", css):
        depth, end = 1, match.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(css[end], 0)
            end += 1
        blocks.append(css[match.end() : end - 1])
        rest += css[start : match.start()]
        start = end
    rest += css[start:]
    assert "light-dark(" not in "".join(blocks), "a fallback uses light-dark()"
    # Every light-dark() outside the blocks is in a rule the parser saw.
    uses = sum(
        value.count("light-dark(") for _, pairs in rules(rest) for _, value in pairs
    )
    assert uses == rest.count("light-dark(")
    wanted = {
        key: light_half(value)
        for key, value in keyed_declarations(rest)
        if "light-dark(" in value
    }
    entries = [entry for block in blocks for entry in keyed_declarations(block)]
    problems = []
    for key, want in wanted.items():
        got = [value for entry, value in entries if entry == key]
        if got != [want]:
            problems.append(f"{key}: fallback has {got}, light half is {want!r}")
    for key, _ in entries:
        if key not in wanted:
            problems.append(f"{key}: not a light-dark() value outside the fallback")
    return problems


@pytest.mark.parametrize("name", LIGHT_DARK_SHEETS)
def test_sync_light_dark_values_have_their_light_values(name):
    """Each light-dark() value in Sync's sheets has exactly one fallback
    entry, on the same selector, equal to its light half (the ui-conventions
    Tokens rule for a product that loads fallback-light.css)."""
    css = Path(finders.find(name)).read_text()
    assert light_fallback_mismatches(css) == []
    assert LIGHT_FALLBACK in css


def test_every_sync_sheet_with_light_dark_is_checked():
    """No Sync sheet beyond ``LIGHT_DARK_SHEETS`` uses light-dark(), so the
    check above cannot miss a new one; the counts keep the parser honest."""
    static = SYNC / "core" / "static"
    using = sorted(
        path.relative_to(static).as_posix()
        for path in static.rglob("*.css")
        if "light-dark(" in strip_comments(path.read_text())
    )
    assert using == sorted(LIGHT_DARK_SHEETS)
    sync_css = Path(finders.find("sync/sync.css")).read_text()
    assert strip_comments(sync_css).count("light-dark(") >= 8


def test_a_drifted_sync_fallback_is_named():
    """Mutation check: each kind of drift fails and names its token."""
    css = Path(finders.find("sync/sync.css")).read_text()
    (problem,) = light_fallback_mismatches(
        css.replace("--focus: #2563eb;", "--focus: #1d4ed8;")
    )
    assert problem.startswith("(':root', '--focus'): fallback has ['#1d4ed8']")
    (problem,) = light_fallback_mismatches(css.replace("--selection: #cddffd;", ""))
    assert problem.startswith("(':root', '--selection'): fallback has []")
    (problem,) = light_fallback_mismatches(
        css.replace("--focus: #2563eb;", "--focus: #2563eb; --x: #fff;")
    )
    assert problem.startswith("(':root', '--x'): not a light-dark() value")
    # A token a component sets on its own element: sign-in's logo backing.
    signin = Path(finders.find("sync/components/signin.css")).read_text()
    (problem,) = light_fallback_mismatches(
        signin.replace(".signin-logo { --logo-plate: transparent; }", "")
    )
    assert problem.startswith("('.signin-logo', '--logo-plate'): fallback has []")
    # The same token on another selector does not stand in for it.
    (first, second) = light_fallback_mismatches(
        signin.replace(".signin-logo { --logo-plate", ".signin-mark { --logo-plate")
    )
    assert first.startswith("('.signin-logo', '--logo-plate'): fallback has []")
    assert second.startswith("('.signin-mark', '--logo-plate'): not a light-dark()")


def test_the_shared_app_holds_only_the_family_layer():
    """The family layer's app is neither product's: static files and the
    family's shared partials, with no models or migrations, under a label
    of its own (#2600). Its templates are the family's alone, under
    templates/parishkit/ (the irreversible caution, UI-R-024, #3050)."""
    config = apps.get_app_config("parishkit_ui")
    assert config.name == "parishkit.ui"
    assert list(config.get_models()) == []
    package = Path(config.path)
    for name in ("models.py", "migrations"):
        assert not (package / name).exists(), name
    # Dot files (a stray .DS_Store) are not the app's.
    found = [
        path.name
        for path in (package / "templates").iterdir()
        if not path.name.startswith(".")
    ]
    assert found == ["parishkit"]


def test_sync_can_draw_the_familys_irreversible_caution():
    """Sync has no caution about what cannot be undone yet; when it gains
    one it draws the family's partial (UI-R-024), which its template loader
    finds, with the warning icon from Sync's own static files."""
    from django.template.loader import render_to_string
    from django.templatetags.static import static

    html = render_to_string(
        "parishkit/irreversible-caution.html", {"caution": "Removed for good."}
    )
    assert html == (
        '<p class="notice notice-warning" data-irreversible-caution><svg '
        f'class="icon" aria-hidden="true"><use href="{static("parishkit/icons.svg")}'
        '#i-warning"/></svg><span class="notice-body">Removed for good.</span></p>'
    )


def test_the_family_layer_declares_no_accent():
    """Product layer contract: the accent tokens live only in sync.css."""
    family = Path(finders.find("parishkit/parishkit.css")).read_text()
    product = Path(finders.find("sync/sync.css")).read_text()
    for token in ("--accent:", "--accent-hover:", "--focus:", "--selection:"):
        assert token not in family, token
        assert token in product, token


def test_no_prototype_only_code_shipped():
    """The demo frames and prototype-only classes stay in the prototypes."""
    for name in ASSETS:
        text = Path(finders.find(name)).read_text()
        for marker in (".proto-", ".shell-demo-", ".states-frame", "#menu-open"):
            assert marker not in text, (name, marker)


@pytest.mark.django_db
def test_pages_link_the_assets_by_static_url(signed_in):
    """Every page loads the layers and the script from STATIC_URL only."""
    body = signed_in.get("/").content.decode()
    for name in (
        "parishkit/theme.js",
        "parishkit/shell.js",
        "parishkit/nav-groups.js",
        "sync/sync.css",
        "sync/sync.js",
    ):
        assert f"/static/{name}" in body, name
    assert "/static/sync/components/shell.css" in body
    assert "/static/sync/components/states.css" in body


def test_static_root_is_a_bootstrap_path_with_a_cli_override():
    """STATIC_ROOT follows the data directory and can be overridden."""
    parser = cli.build_parser()
    options = parser.parse_args(["--static-root", "/srv/static", "check"])
    assert options.static_root == "/srv/static"
    from parishkit.sync.settings import base

    assert base.STATIC_ROOT is None
    from parishkit.sync import settings as settings_package

    source = (Path(settings_package.__file__).parent / "production.py").read_text()
    assert "STATIC_ROOT = _BOOTSTRAP.static_root" in source


def test_production_collects_hashed_names_and_rewrites_the_import(tmp_path):
    """Hashed, cache-safe names (production's storage, pinned in
    test_process; serving them is #2225's), and the manifest rewrites
    sync.css's @imports, which climb out of sync/, to the hashed family
    layer, its light values and the shell, so production never loads the
    unhashed files."""
    from django.contrib.staticfiles.storage import ManifestStaticFilesStorage
    from django.core.management import call_command
    from django.test import override_settings

    backend = "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"
    storages = {**settings.STORAGES, "staticfiles": {"BACKEND": backend}}
    with override_settings(STATIC_ROOT=tmp_path, STORAGES=storages):
        call_command("collectstatic", interactive=False, verbosity=0)
        storage = ManifestStaticFilesStorage()
        hashed = storage.stored_name("sync/sync.css")
        imported = {
            name: storage.stored_name(f"parishkit/{name}")
            for name in ("parishkit.css", "fallback-light.css", "shell.css")
        }
    assert hashed != "sync/sync.css"
    text = (tmp_path / hashed).read_text()
    for name, stored in imported.items():
        assert stored != f"parishkit/{name}"
        # The rewritten import is the hashed file's address from sync/.
        assert f'@import url("../{stored}");' in text
        assert f'@import url("../parishkit/{name}")' not in text
        assert (tmp_path / stored).is_file()


SCRIPTS = sorted([*SYNC.glob("**/static/**/*.js"), *FAMILY.rglob("*.js")])


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_no_script_has_two_functions_of_one_name(script):
    """Of two in the same scope the later one silently takes every call. Read by
    indentation: those of the script's outermost function, or of the script."""
    names = re.findall(
        r"^(?:  )?(?:async )?function\*? (\w+)", script.read_text("utf-8"), re.MULTILINE
    )
    assert [name for name in set(names) if names.count(name) > 1] == []
