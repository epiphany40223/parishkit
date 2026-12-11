"""Shared test code never imports a test module (#3068).

CI's database selection (#2844) runs every test that reaches a changed
module through the imports of shared test code. When a builder or other
helper imports a ``test_*.py`` module, even inside a function or through
another helper, an edit to that test module runs most of the PostgreSQL
group instead of the tests that use it. So what tests share lives in
helper modules, which test modules import, never the other way round.

The guard reads imports with the selector's own edge functions, the ones
``quality_select.import_graph`` builds its graph from, so the two cannot
disagree about what a helper loads. That counts every name pytest's import
path resolves (``tests.…``, relative and bare names) and every quoted
``tests.…`` module name, such as an ``importlib.import_module``,
``__import__`` or ``pytest_plugins`` string.
"""

import functools
from pathlib import Path

from parishkit.stewardship.quality_paths import (
    _imported_names,
    bare_module_files,
    pytest_path,
)
from parishkit.stewardship.quality_select import _python_files, import_graph

ROOT = Path(__file__).resolve().parents[2]
STEWARDSHIP = Path("tests", "stewardship")


def is_test(path):
    """Whether ``path`` is a test module, as pytest collects them."""
    return path.name.startswith("test_")


@functools.cache
def entries(root):
    """pytest's import path for the checkout at ``root``, walked once."""
    return pytest_path(root)


@functools.cache
def module_files(name, root):
    """The checkout files test code's import of ``name`` can load.

    Looked up once per name, as ``import_graph`` does, because hundreds of
    modules import the same helpers.
    """
    return tuple(bare_module_files(name, entries(root)))


@functools.cache
def imports(path, root):
    """Every file ``path`` imports or names as a module, at any depth of
    its code (``import_graph``'s edges from ``path``)."""
    return {
        target
        for name in _imported_names(path, root)
        for target in module_files(name, root)
        if target != path
    }


def chain_to_test(path, root=ROOT):
    """The import chain from helper ``path`` to a test module, or None.

    Follows helper modules anywhere under ``tests`` breadth first, so the
    shortest chain is reported, as paths relative to ``root``.
    """
    seen, queue = {path}, [(path,)]
    while queue:
        chain = queue.pop(0)
        for target in sorted(imports(chain[-1], root)):
            if is_test(target):
                return [item.relative_to(root).as_posix() for item in (*chain, target)]
            if target not in seen:
                seen.add(target)
                queue.append((*chain, target))
    return None


def helpers(root):
    """Every Python module under ``root`` that is not a test module.

    ``_python_files`` never descends into ``node_modules``.
    """
    return [path for path in _python_files(root) if not is_test(path)]


def test_no_stewardship_helper_imports_a_test_module():
    """Builders, samples, components and conftests import only helpers."""
    found = helpers(ROOT / STEWARDSHIP)
    # A wrong root would pass with nothing to check.
    assert len(found) > 100, found
    chains = [" -> ".join(chain) for path in found if (chain := chain_to_test(path))]
    assert chains == [], "\n".join(chains)


def tree(tmp_path, files):
    """Write ``files`` (relative path: text) under ``tmp_path/tests``.

    ``tests/stewardship`` is a package, as in the checkout, so pytest's
    import path holds the checkout root and ``tests/``.
    """
    (tmp_path / STEWARDSHIP).mkdir(parents=True)
    (tmp_path / STEWARDSHIP / "__init__.py").write_text("")
    for name, text in files.items():
        (tmp_path / "tests" / name).write_text(text)
    for cached in (entries, module_files, imports):
        cached.cache_clear()
    return tmp_path / STEWARDSHIP


def test_the_guard_sees_function_level_and_indirect_imports(tmp_path):
    """A test module imported inside a function, or through another helper
    outside the Stewardship tests, is found."""
    package = tree(
        tmp_path,
        {
            "stewardship/test_a.py": "VALUE = 1\n",
            "stewardship/direct.py": (
                "def build():\n    from .test_a import VALUE\n    return VALUE\n"
            ),
            "stewardship/indirect.py": "from shared import helper\n",
            "stewardship/clean.py": "from . import direct as _\n",
            "shared.py": "import test_top\n",
            "test_top.py": "",
        },
    )
    assert chain_to_test(package / "direct.py", tmp_path) == [
        "tests/stewardship/direct.py",
        "tests/stewardship/test_a.py",
    ]
    assert chain_to_test(package / "indirect.py", tmp_path) == [
        "tests/stewardship/indirect.py",
        "tests/shared.py",
        "tests/test_top.py",
    ]
    assert chain_to_test(package / "clean.py", tmp_path) == [
        "tests/stewardship/clean.py",
        "tests/stewardship/direct.py",
        "tests/stewardship/test_a.py",
    ]
    (package / "direct.py").write_text("VALUE = 2\n")
    imports.cache_clear()
    assert chain_to_test(package / "clean.py", tmp_path) is None


def test_the_guard_sees_test_modules_loaded_by_name(tmp_path):
    """``import_module``, ``__import__`` and ``pytest_plugins`` strings load
    a test module as an import does, and the selector counts them, so the
    guard does too."""
    package = tree(
        tmp_path,
        {
            "stewardship/test_b.py": "",
            "stewardship/test_c.py": "",
            "test_top.py": "",
            "stewardship/loader.py": (
                "from importlib import import_module\n\n\n"
                "def build():\n"
                '    return import_module("tests.stewardship.test_b")\n'
            ),
            "stewardship/plugins.py": (
                'pytest_plugins = ["tests.stewardship.test_c"]\n'
            ),
            "stewardship/dunder.py": 'MODULE = __import__("tests.test_top")\n',
            "stewardship/through.py": "from .loader import build\n",
            "stewardship/plain.py": 'NAME = "not a module"\n',
        },
    )
    assert chain_to_test(package / "loader.py", tmp_path) == [
        "tests/stewardship/loader.py",
        "tests/stewardship/test_b.py",
    ]
    assert chain_to_test(package / "plugins.py", tmp_path) == [
        "tests/stewardship/plugins.py",
        "tests/stewardship/test_c.py",
    ]
    assert chain_to_test(package / "dunder.py", tmp_path) == [
        "tests/stewardship/dunder.py",
        "tests/test_top.py",
    ]
    assert chain_to_test(package / "through.py", tmp_path) == [
        "tests/stewardship/through.py",
        "tests/stewardship/loader.py",
        "tests/stewardship/test_b.py",
    ]
    assert chain_to_test(package / "plain.py", tmp_path) is None
    # The guard's edges are the selector's: import_graph maps each module
    # to its importers, the same edges the other way round.
    graph = import_graph(tmp_path)
    for path in helpers(package):
        source = path.relative_to(tmp_path).as_posix()
        expected = {target for target, found in graph.items() if source in found}
        assert {
            target.relative_to(tmp_path).as_posix()
            for target in imports(path, tmp_path)
        } == expected, source
