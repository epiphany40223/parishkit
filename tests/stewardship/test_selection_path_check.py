"""Which own-diff paths keep every database test (``path_refusals``, #3854).

Nothing here starts git, so unlike test_quality_select.py this module runs
anywhere.
"""

import ast
from pathlib import Path

import pytest

from parishkit.stewardship import quality_paths
from parishkit.stewardship import quality_select as qs

ROOT = Path(__file__).parents[2]
DB = "tests/stewardship/database"
READER = f"{DB}/test_a_postgresql.py"


def checkout(tmp_path, files):
    """Write ``files`` (path: text) under ``tmp_path`` and return it."""
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    return tmp_path


def refusals(tmp_path, files, paths, loads=(READER,)):
    """``path_refusals`` for a made-up checkout whose database tests load
    ``loads``."""
    root = checkout(tmp_path, {READER: "", **files})
    return qs.path_refusals(root, paths, lambda: frozenset(loads), lambda path: set())


BROWSER_CONFTEST = "tests/stewardship/browser/conftest.py"


@pytest.mark.parametrize(
    ("source", "named"),
    [
        # A path in another directory is another file.
        ('NOTE = "see tests/conftest.py"\n', False),
        ('NOTE = "(PS-R-018, tests/conftest.py)"\n', False),
        ('PATH = f"{ROOT}/database/conftest.py"\n', False),
        # The file's own directory, however the path starts.
        ('PATH = "browser/conftest.py"\n', True),
        ('PATH = f"{ROOT}/browser/conftest.py"\n', True),
        # One path elsewhere does not hide another that may be this file.
        ('A = "tests/conftest.py"\nB = "browser/conftest.py"\n', True),
        # No directory, or one the scan cannot tell: it may be this file.
        ('NAME = "conftest.py"\n', True),
        ('PATH = f"{HERE}/conftest.py"\n', True),
        ('PATH = f"{START}ser/conftest.py"\n', True),
        ('PATH = "../conftest.py"\n', True),
        ('PATH = "./conftest.py"\n', True),
        ('PATH = "*/conftest.py"\n', True),
        ('PATH = "**/*ser/conftest.py"\n', True),
        ('RUN = "python $HERE/conftest.py"\n', True),
        ('RUN = "python ${HERE}/conftest.py"\n', True),
        ('PATH = "%s/conftest.py" % HERE\n', True),
        ('PATH = "%(here)s/conftest.py" % PLACES\n', True),
        ('PATH = "{}/conftest.py".format(HERE)\n', True),
        # The directory after a placeholder is a plain name again.
        ('PATH = "$HERE/database/conftest.py"\n', False),
    ],
)
def test_a_path_in_another_directory_is_not_the_changed_file(tmp_path, source, named):
    """A name written under another directory's name is another file; any
    name whose directory is unsaid or unclear still refuses."""
    files = {READER: source, BROWSER_CONFTEST: ""}
    found = refusals(tmp_path, files, [BROWSER_CONFTEST])
    assert found == ([f"{BROWSER_CONFTEST}, which {READER} names"] if named else [])


def test_the_top_conftests_file_lists_name_nothing(tmp_path):
    """The lists that steer collection are no use of the files they hold,
    while any other string in that conftest still names a file."""
    listed, run = "tests/stewardship/test_listed.py", "tests/stewardship/test_run.py"
    files = {
        "tests/conftest.py": (
            'FILES = RESERVED = ("stewardship/test_listed.py",)\n'
            'SYNC_SHARED_TESTS = frozenset({"test_listed.py"})\n'
            'OTHER = "stewardship/test_run.py"\n'
        ),
        listed: "",
        run: "",
    }
    loads = (READER, "tests/conftest.py")
    assert refusals(tmp_path, files, [listed, run], loads) == [
        f"{run}, which tests/conftest.py names"
    ]
    # The same names in another file are ordinary strings.
    files = {READER: 'FILES = ("stewardship/test_listed.py",)\n'}
    assert refusals(tmp_path, files, [listed], loads) == [
        f"{listed}, which {READER} names"
    ]


def test_the_top_conftest_uses_its_lists_only_to_steer_collection():
    """The lists the path check ignores are read in two places, neither of
    which opens or runs a listed file: a new use must be judged first."""
    ((path, lists),) = qs.COLLECTION_LISTS.items()
    tree = ast.parse((ROOT / path).read_text())
    uses = {name: set() for name in lists}

    def visit(node, owner):
        """Record which function or class reads each list."""
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            owner = (*owner, node.name)
        name = getattr(node, "id", None) or getattr(node, "attr", None)
        if name in lists and isinstance(node.ctx, ast.Load):
            uses[name].add(".".join(owner))
        for child in ast.iter_child_nodes(node):
            visit(child, owner)

    visit(tree, ())
    assert uses == {
        "FILES": {"ContainerOnlyGate.__init__"},
        "RESERVED": {"ContainerOnlyGate.__init__"},
        "SYNC_SHARED_TESTS": {"elsewhere"},
    }


@pytest.mark.parametrize("tree", qs.APART_TREES)
def test_a_helper_of_a_tree_no_database_test_loads_counts_only_once_named(
    tmp_path, tree
):
    """A helper of the browser, Sync, Statements or host tooling tests is
    let through, and what it names does not count, until something a
    database test may load or run names it."""
    helper, data = f"{tree}runner_x.py", "tests/stewardship/data/cases.json"
    files = {helper: 'DATA = "cases.json"\n', data: "{}"}
    judged = [data] if helper.startswith("tests/sync/") else [helper, data]
    assert refusals(tmp_path, files, judged) == []
    files = {READER: 'RUN = "runner_x.py"\n'}
    assert refusals(tmp_path, files, judged)[-1] == f"{data}, which {helper} names"
    assert len(refusals(tmp_path, files, judged)) == len(judged)


@pytest.mark.parametrize(
    ("source", "named"),
    [
        ("from tests.hosttools import guard\n", True),
        ("from tests.hosttools.guard import install_in\n", True),
        ("import tests.hosttools.guard\n", True),
        ('NAME = "tests.hosttools.guard"\n', True),
        ('PATH = "hosttools/guard"\n', True),
        ('PATH = TESTS / "hosttools" / "guard.py"\n', True),
        ('PATH = f"{HERE}/guard.py"\n', True),
        # The directory and the stem in strings of their own.
        ('H = TESTS / "hosttools"\nRUN = fake("guard")\n', True),
        # A common word, or a file of another directory.
        ('NAME = "guard"\n', False),
        ("from .schema_leak_guard import guard\n", False),
        ('PATH = "database/guard.py"\n', False),
        ('"""Like tests/hosttools/guard.py."""\n', False),
    ],
)
def test_a_host_tooling_helper_is_named_with_its_directory(tmp_path, source, named):
    """The stems of those trees' helpers are common words, so a stem counts
    only beside its directory, and a file name as for any other file."""
    helper = "tests/hosttools/guard.py"
    found = refusals(tmp_path, {READER: source, helper: ""}, [helper])
    assert found == ([f"{helper}, which {READER} names"] if named else [])


def test_a_host_tooling_test_module_is_named_by_its_stem_alone(tmp_path):
    """Only the helpers' stems are common words; a test module's is its own."""
    module = "tests/hosttools/test_guard.py"
    files = {READER: 'NAME = "test_guard"\n', module: ""}
    assert refusals(tmp_path, files, [module]) == [f"{module}, which {READER} names"]


@pytest.mark.parametrize("name", ["__init__.py", "conftest.py"])
def test_a_file_pytest_or_an_import_loads_needs_its_directory_beside_it(tmp_path, name):
    """The top conftest holds these words apart, which is no use of them."""
    path = f"tests/hosttools/{name}"
    files = {READER: 'A = "tests"\nB = "hosttools"\nC = "conftest"\n', path: ""}
    assert refusals(tmp_path, files, [path]) == []
    files = {READER: 'PLUGIN = "tests.hosttools.conftest"\n'}
    assert refusals(tmp_path, files, [path]) == [f"{path}, which {READER} names"]


def test_what_a_loaded_host_tooling_helper_names_counts(tmp_path):
    """One that the database tests load is a source like any other module."""
    helper, data = "tests/hosttools/fakes_x.py", "tests/stewardship/data/cases.json"
    files = {helper: 'DATA = "cases.json"\n', data: "{}"}
    assert refusals(tmp_path, files, [data], (READER, helper)) == [
        f"{data}, which {helper} names"
    ]


def test_the_real_host_tooling_helpers_do_not_count():
    """On the real tree no database test and no helper it may run names a
    host tooling or Sync helper, so a change to one, or to a browser
    conftest or a test they list, is let through. A helper a database test
    runs by path, or loads, is still refused."""
    loads = quality_paths.database_modules(ROOT)
    graph = qs.import_graph(ROOT)
    passing = [
        "tests/hosttools/guard.py",
        "tests/hosttools/tiers.py",
        "tests/stewardship/host/tiers.py",
        "tests/stewardship/browser/conftest.py",
        "tests/stewardship/test_build.py",
        "tests/stewardship/test_local_script.py",
    ]
    refused = [
        "tests/stewardship/compose_commands.py",
        "tests/stewardship/fake_gmail_helper.py",
    ]
    for path in (*passing, *refused):
        assert (ROOT / path).is_file(), path
    assert qs.path_refusals(
        ROOT,
        [*passing, *refused],
        lambda: loads,
        lambda path: qs.importers_of(path, graph),
    ) == [
        f"{refused[0]}, which the database tests load",
        f"{refused[1]}, a test-tree helper (tests may run it by path)",
    ]


def test_other_helpers_and_what_database_tests_load_still_refuse(tmp_path):
    """A helper elsewhere may be run by path, so it is refused unnamed; so
    is a host tooling helper the database tests load."""
    helper, host = "tests/stewardship/runner_x.py", "tests/hosttools/fakes_x.py"
    found = refusals(tmp_path, {helper: "", host: ""}, [helper, host], (READER, host))
    assert found == [
        f"{helper}, a test-tree helper (tests may run it by path)",
        f"{host}, which the database tests load",
    ]
