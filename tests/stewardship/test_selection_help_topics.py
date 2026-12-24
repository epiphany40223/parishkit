"""Which database tests a changed help topic selects (``TopicRules``, #3854).

Nothing here starts git, so unlike test_quality_select.py this module runs
anywhere.
"""

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

import parishkit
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


HELP = "src/parishkit/stewardship/help"
TOPIC = f"{HELP}/en/users.md"
CONTEXT = "src/parishkit/stewardship/context.py"
VIEW = "src/parishkit/stewardship/view.py"
IMPORTS = (
    "from parishkit.stewardship.help.access import visible\n"
    "from parishkit.stewardship.help.topics import load_topics\n\n\n"
)
HELP_TREE = {
    TOPIC: "# Users\n",
    f"{HELP}/__init__.py": '"""Help."""\n',
    f"{HELP}/access.py": "def visible(actor, topics):\n    return list(topics)\n",
    f"{HELP}/topics.py": (
        "from functools import cache\n\n\n@cache\ndef load_topics():\n    return {}\n"
    ),
    f"{HELP}/control.py": (
        "from .topics import load_topics\n\n\n"
        "def page_help(slug):\n    return load_topics()[slug]\n"
    ),
    CONTEXT: IMPORTS
    + "def menu(actor):\n    return visible(actor, load_topics().values())\n",
    VIEW: IMPORTS + "def page(slug):\n    return load_topics().get(slug)\n",
    READER: "X = 1\n",
}
HELP_MAP = {
    "tests": [f"{READER}::{name}" for name in "abcdefg"],
    "files": {
        f"{HELP}/access.py": [0],
        f"{HELP}/topics.py": [1],
        f"{HELP}/control.py": [1, 2],
        VIEW: [3],
        CONTEXT: [4],
        "src/parishkit/stewardship/other.py": [5, 6],
    },
}


def topic_rules(tmp_path, changes=None, files=None, map_text=None):
    """``TopicRules`` for the small help package, with some files changed
    and the map's ``files`` replaced when given."""
    tree = {**HELP_TREE, **(changes or {})}
    root = checkout(tmp_path, tree)
    texts = {name: text for name, text in tree.items() if name.endswith(".py")}
    graph = qs.import_graph(root)

    def mentions(path):
        """The test-tree files whose code names ``path``."""
        wanted = qs.needles(path)
        return {
            name
            for name, text in texts.items()
            if name.startswith("tests/") and qs.names_in_code(name, text, wanted, {})
        }

    return qs.TopicRules(
        root,
        {**HELP_MAP, "files": HELP_MAP["files"] if files is None else files},
        lambda path: qs.importers_of(path, graph),
        mentions,
        lambda: texts,
        map_text or HELP_TREE.get,
    )


def test_a_help_topic_selects_the_tests_that_run_the_help_package(tmp_path):
    """Every module of the package and a view reading the topics itself
    count; a caller that only filters them, and other code, do not."""
    numbers, files, entry = topic_rules(tmp_path)(TOPIC)
    assert numbers == {0, 1, 2, 3} and files == set()
    assert VIEW in entry["readers"] and CONTEXT not in entry["readers"]
    # A deleted topic is judged the same way: nothing reads its text.
    gone = topic_rules(tmp_path)(f"{HELP}/en/gone.md")
    assert gone[0] == numbers


def test_a_help_topic_selects_the_test_files_that_read_the_topics(tmp_path):
    """A database test using the cached reader, or naming the topic's file
    or directory, runs whole, with the files importing it."""
    use, name, top = (f"{DB}/test_{i}_postgresql.py" for i in ("use", "name", "top"))
    changes = {
        use: "from parishkit.stewardship.help import topics\n\n\n"
        "def test_x():\n    assert topics.load_topics()\n",
        name: 'PATH = "help/en"\n',
        top: "from .test_use_postgresql import test_x\n",
    }
    numbers, files, _ = topic_rules(tmp_path, changes)(TOPIC)
    assert numbers == {0, 1, 2, 3} and files == {use, name, top}


@pytest.mark.parametrize(
    ("changes", "files", "why"),
    [
        (
            {f"{DB}/conftest.py": IMPORTS + "X = load_topics\n"},
            None,
            f"load_topics is used by shared test code {DB}/conftest.py",
        ),
        (
            {f"{DB}/conftest.py": 'PATH = "help/en"\n'},
            None,
            f"named by shared test code {DB}/conftest.py",
        ),
        (
            {VIEW: "def (load_topics, topics\n"},
            None,
            "cannot be parsed",
        ),
        ({f"{HELP}/new.py": "X = 1\n"}, None, f"{HELP}/new.py may read the topics"),
        ({}, {VIEW: [3]}, "no database test ran the help package"),
        (
            {
                f"{HELP}/access.py": "from functools import cache\n\n\n"
                "@cache\ndef visible(actor, topics):\n    return 1\n"
            },
            None,
            "has no uncached visible",
        ),
        ({f"{HELP}/access.py": "X = 1\n"}, None, "has no uncached visible"),
        (
            {f"{HELP}/topics.py": "def load_topics():\n    return {}\n"},
            None,
            "caches no function",
        ),
        # Outside code that keeps what the package gives it for every test.
        (
            {
                VIEW: "from functools import cache\n\n"
                "from parishkit.stewardship.help.control import page_help\n\n\n"
                "@cache\ndef page():\n    return page_help(1)\n"
            },
            None,
            f"{VIEW} runs the help package once per process",
        ),
        (
            {
                VIEW: "from parishkit.stewardship.help import control\n\n"
                "PAGE = control.page_help(1)\n"
            },
            None,
            f"{VIEW} runs the help package once per process",
        ),
    ],
)
def test_a_help_topic_keeps_every_doubt(tmp_path, changes, files, why):
    """Whatever the rule cannot attribute to a test runs the whole group,
    with its reason."""
    numbers, _, reason = topic_rules(tmp_path, changes, files)(TOPIC)
    assert numbers is None and why in reason
    assert reason.startswith(TOPIC)


def test_an_unmapped_reader_counts_only_if_the_map_saw_the_same_text(tmp_path):
    """A help module no database test ran adds nothing while it is the same
    as at the map's commit; ``help/__init__.py`` is one here."""
    assert topic_rules(tmp_path)(TOPIC)[0] is not None
    numbers, _, reason = topic_rules(tmp_path, map_text=lambda path: None)(TOPIC)
    assert numbers is None and "the map lacks it" in reason


@pytest.mark.parametrize(
    ("body", "filtered"),
    [
        ("visible(actor, load_topics().values())\n", True),
        ("access.visible(actor, topics.load_topics().values())\n", True),
        ("found = load_topics()\nvisible(actor, found.values())\n", False),
        ("visible(actor, load_topics().values())\nload_topics()\n", False),
        ("read = load_topics\n", False),
        ('getattr(topics, "load_topics")\n', False),
    ],
)
def test_only_topics_handed_straight_to_the_filter_need_no_credit(body, filtered):
    """Coverage credits the filter itself; any other use is a reader."""
    assert qs.only_filtered(ast.parse(body), {"load_topics"}) is filtered


def test_select_judges_a_topic_only_with_the_rule(tmp_path):
    """The strict and refined rules still run everything for a topic; with
    the rule it selects its tests beside another path's."""
    other = "src/parishkit/stewardship/other.py"
    selection, reason = qs.select([TOPIC], HELP_MAP)
    assert selection is None and reason == f"{TOPIC} has no coverage record"
    selection, reason = qs.select(
        [TOPIC, other],
        HELP_MAP,
        global_change=lambda path: None,
        topics=topic_rules(tmp_path),
    )
    assert selection["tests"] == HELP_MAP["tests"][:4] + HELP_MAP["tests"][5:]
    assert set(selection["topics"]["paths"]) == {TOPIC}
    assert "1 help topics" in reason


def test_the_real_help_package_fits_the_topic_rule():
    """On the real tree: the outside readers are the ones the rule was
    written for, and the test of every topic through the portal is
    selected. A new reader needs a look at how its tests are credited."""
    paths = [*qs._graph_files(ROOT)]
    texts = {path.relative_to(ROOT).as_posix(): path.read_text() for path in paths}
    package = {
        path.relative_to(ROOT).as_posix(): [0]
        for path in (ROOT / qs.HELP_PACKAGE).glob("*.py")
    }
    views = "src/parishkit/stewardship/accounts/help_views.py"
    graph = qs.import_graph(ROOT)
    rules = qs.TopicRules(
        ROOT,
        {"files": {**package, views: [1]}},
        lambda path: qs.importers_of(path, graph),
        lambda path: set(),
        lambda: texts,
    )
    numbers, files, entry = rules(f"{qs.HELP_PACKAGE}en/users.md")
    assert numbers == {0, 1}, entry
    assert set(entry["readers"]) - set(package) == {views}
    assert files == {f"{DB}/test_admin_help_postgresql.py"}


def test_no_code_reads_the_topics_while_it_is_imported():
    """Coverage credits import-time code to no test, so the rule relies on
    the first read coming later, once every page's module is loaded."""
    source = Path(parishkit.__file__).resolve().parents[1]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import django; django.setup(); "
            "import parishkit.stewardship.urls; "
            "from parishkit.stewardship.help.topics import load_topics; "
            "print('reads', load_topics.cache_info().misses)",
        ],
        env={
            **os.environ,
            "PYTHONPATH": str(source),
            "DJANGO_SETTINGS_MODULE": "parishkit.stewardship.settings.test",
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.stdout.split() == ["reads", "0"], result.stderr
