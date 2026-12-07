"""The in-image test run can see every checkout file a test reads (#2823).

stewardship-compose-core runs the default suite inside the Stewardship image
(test_development_container_lifecycle in test_compose.py). That run sees only
the files the Dockerfile copies to their checkout paths and what
compose.development.yaml mounts into the tests service. A test that reads any
other checkout file passes on the host and fails only there, after a full CI
run in the queue (#2803, #2796, #2624, #2816; d9f8a283cc was the first).

This guard catches that in a second or two, with no Docker. It parses the tests
the in-image run collects (tests/conftest.py's own rule decides which), works
out the path expressions rooted at the checkout, and fails listing each
tracked checkout path that no mount or image copy covers, with the mount to
add. It follows ``Path(__file__)``, ``.parent``/``.parents[N]``, ``/``,
``joinpath``, ``with_name``, ``os.path.join``, names bound to those (also
imported from a sibling test module), loops over literal tuples, and one call
into a function handed a checkout directory (``ruff_lock(ROOT)`` reads
``ROOT / "requirements.txt"``). It is good enough, not complete: a path it
cannot resolve is not checked, and a directory counts as visible when
anything under it is mounted, so the in-image run stays the real proof.
"""

import ast
import gc
import os
import re
from pathlib import Path, PurePosixPath

import conftest
import pytest
import yaml

from .source_scope import tracked_paths

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy/stewardship"
# The image's WORKDIR, where the tests service mounts checkout files.
APP = PurePosixPath("/app")
# Checkout paths the in-image run need not see, for the named test files
# only, each with why: reads those tests skip themselves outside a checkout,
# from before this guard. Another test reading the same path still fails; a
# new read gets a mount instead, since a skip-if-missing can hide a real loss
# of the file (#2803).
ALLOWED = {
    "docs/specs/ui-conventions/spec.md": {
        "tests/test_browser_floor.py": "skips its spec check unless SPEC.is_file()",
        "tests/test_ui_shell.py": "skips its spec check unless SPEC.is_file()",
    },
    "requirements/stewardship-browser.txt": {
        "tests/stewardship/test_browser_ci.py": (
            "checks the playwright pin only if the file exists; every "
            "checkout run (the sharded suite) still checks it"
        ),
    },
}
# Calls whose result is their (single) argument's path, or the object's own.
SAME = {"str", "fspath", "abspath", "realpath", "normpath", "resolve", "absolute"}
PATH_TYPES = {"Path", "PurePath", "PosixPath", "PurePosixPath"}
# A product of loop values larger than this is not worth resolving.
MAX_VALUES = 64
# Statement fields holding nested statements, and the clauses that hold
# theirs in a .body of their own.
BODIES = ("body", "orelse", "finalbody", "handlers", "cases")
CLAUSES = (ast.ExceptHandler, ast.match_case)


def union(values):
    """Merge resolved value sets, dropping unresolved ones (None)."""
    merged = set().union(*(value for value in values if value))
    return merged if 0 < len(merged) <= MAX_VALUES else None


def joined(parts):
    """Every path ``parts[0] / parts[1] / ...`` can be, or None."""
    if any(part is None for part in parts):
        return None
    results = parts[0]
    for part in parts[1:]:
        results = union(
            [
                {left / right}
                for left in results
                for right in part
                if isinstance(left, PurePosixPath)
            ]
        )
        if results is None:
            return None
    return results


class Scanner:
    """Resolve checkout paths in test modules (see the module docstring).

    Values are sets of what an expression can be: ``str`` constants or
    absolute ``PurePosixPath``s. ``reads`` maps each absolute path found to
    ``{test file: first file:line there that names it}``.
    """

    def __init__(self, root, files, sources):
        self.root = root
        self.files = set(files)  # the test modules to scan
        # Tracked non-test .py files (absolute path strings) a test may load.
        self.sources = {str(source) for source in sources}
        # Per test file: the Python files it loads, by import or by path.
        self.loaded = {}
        self.reads = {}
        self.modules = {}
        self.functions = {}
        self.trees = {}
        self.lines = {}
        self.followed = set()
        self.directories = {}
        self.origin = None  # the call site while scanning a callee

    def module(self, path):
        """Scan one file once and return its module-level names."""
        if path not in self.modules:
            # Registered first, so an import cycle sees no names, not a loop.
            self.modules[path] = {"__file__": {PurePosixPath(path)}}
            self.block(self.tree(path).body, self.modules[path], path)
        return self.modules[path]

    def block(self, statements, env, path):
        """Walk statements in order, binding names and recording paths.

        A function body gets a copy of the enclosing names minus its
        parameters; other compound statements share their scope's names.
        """
        for node in statements:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for expression in [*node.decorator_list, *node.args.defaults]:
                    self.record(expression, env, path)
                if not self.mentions(node, env, path):
                    continue
                local = dict(env)
                for argument in ast.walk(node.args):
                    if isinstance(argument, ast.arg):
                        local.pop(argument.arg, None)
                self.block(node.body, local, path)
                continue
            if isinstance(node, ast.ImportFrom) and node.level:
                self.bind_import(node, env, path)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                self.load_package(node, path)
            for field, value in ast.iter_fields(node):
                if field in BODIES:
                    continue
                for child in value if isinstance(value, list) else [value]:
                    if isinstance(child, ast.withitem):
                        child = child.context_expr
                    if isinstance(child, ast.expr):
                        self.record(child, env, path)
            self.bind(node, env)
            for field in BODIES:
                for child in getattr(node, field, []):
                    # Except handlers and match cases hold statements in .body.
                    nested = child.body if isinstance(child, CLAUSES) else [child]
                    self.block(nested, env, path)

    def mentions(self, function, env, path):
        """Whether a function's text names any path-valued name in scope.

        Most test functions name none; skipping them by a text search keeps
        the guard fast. A path built inside from nothing in scope (only
        ``Path(__file__)``, itself a name in scope) is still found.
        """
        names = [
            re.escape(name)
            for name, values in env.items()
            if any(isinstance(value, PurePosixPath) for value in values)
        ]
        lines = self.lines[path][function.lineno - 1 : function.end_lineno]
        return bool(names) and bool(
            re.search(rf"\b(?:{'|'.join(names)})\b", "\n".join(lines))
        )

    def bind(self, node, env):
        """Bind the simple names one statement assigns (or loops over)."""
        pairs = []
        if isinstance(node, ast.Assign):
            pairs = [(target, node.value) for target in node.targets]
        elif isinstance(node, ast.AnnAssign) and node.value:
            pairs = [(node.target, node.value)]
        elif isinstance(node, ast.For):
            pairs = [(node.target, node.iter)]
        elif isinstance(node, ast.With):
            pairs = [(item.optional_vars, item.context_expr) for item in node.items]
        for target, value in pairs:
            if isinstance(target, ast.Name):
                resolved = self.value(value, env)
                if resolved:
                    env[target.id] = resolved
                else:
                    env.pop(target.id, None)

    def bind_import(self, node, env, path):
        """Bind names a relative import takes from a sibling test module."""
        base = path.parents[node.level - 1]
        source = base.joinpath(*(node.module or "").split(".")).with_suffix(".py")
        # Only scanned modules can export a checkout path (candidate_files).
        if source not in self.files:
            return
        names = self.module(source)
        for alias in node.names:
            if alias.name in names and alias.name != "__file__":
                env[alias.asname or alias.name] = names[alias.name]

    def record(self, expression, env, path):
        """Note every checkout path one expression (and its parts) names."""
        nodes = list(ast.walk(expression))
        # Only a bound name can lead to a checkout path: skip the rest fast.
        if not any(isinstance(node, ast.Name) and node.id in env for node in nodes):
            return
        local = dict(env)
        for node in nodes:
            if isinstance(node, ast.comprehension) and isinstance(
                node.target, ast.Name
            ):
                resolved = self.value(node.iter, local)
                if resolved:
                    local[node.target.id] = resolved
        # ROOT / "docs" / "guide.md" names ROOT / "docs" only on the way.
        partial = {
            id(node.left)
            for node in nodes
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)
        }
        for node in nodes:
            # A bare name or constant adds nothing: a name's paths were
            # recorded where it was bound.
            if isinstance(node, (ast.Name, ast.Constant)) or id(node) in partial:
                continue
            for value in self.value(node, local) or ():
                if isinstance(value, PurePosixPath) and value.is_absolute():
                    where = self.origin or f"{path}:{node.lineno}"
                    reader = where.rsplit(":", 1)[0]
                    self.reads.setdefault(value, {}).setdefault(reader, where)
                    # A module loaded by path (spec_from_file_location).
                    if str(value) in self.sources:
                        self.loaded.setdefault(path, set()).add(Path(value))
            if isinstance(node, ast.Call) and self.origin is None:
                self.follow(node, local, path)

    def follow(self, call, env, path):
        """Scan one call level into a function handed a checkout directory.

        The callee's parameters are bound to the directories the call
        passes, by position and keyword, in each function of that name the
        caller can reach (``definitions``). Matching by name alone can pick a
        wrong same-named function, which only adds paths to check.
        """
        name = getattr(call.func, "id", None) or getattr(call.func, "attr", None)
        passed = list(enumerate(call.args))
        passed += [(keyword.arg, keyword.value) for keyword in call.keywords]
        bound = {}
        for key, argument in passed:
            values = self.value(argument, env) or ()
            directories = {value for value in values if self.directory(value)}
            if directories and key is not None:
                bound[key] = directories
        key = (name, frozenset((k, frozenset(v)) for k, v in bound.items()))
        if not bound or key in self.followed:
            return
        self.followed.add(key)
        self.origin = f"{path}:{call.lineno}"
        try:
            for source, function in self.definitions(name, path):
                arguments = function.args
                positional = [a.arg for a in arguments.posonlyargs + arguments.args]
                keywords = {a.arg for a in arguments.args + arguments.kwonlyargs}
                names = {}
                for key, values in bound.items():
                    if isinstance(key, int) and key < len(positional):
                        names[positional[key]] = values
                    elif key in keywords:
                        names[key] = values
                if names:
                    self.block(function.body, names, source)
        finally:
            self.origin = None

    def directory(self, value):
        """Whether a value is a checkout directory a callee might read in."""
        if not isinstance(value, PurePosixPath):
            return False
        if value not in self.directories:
            self.directories[value] = value.is_relative_to(self.root) and (
                Path(value).is_dir()
            )
        return self.directories[value]

    def definitions(self, name, caller):
        """Functions called ``name`` the caller can reach, as (file, node).

        Those are in the caller's own file and in the files it loads by
        import or by path (``loaded``).
        """
        files = [caller, *sorted(self.loaded.get(caller, ()))]
        return [
            (source, node) for source in files for node in self.defined(source, name)
        ]

    def load_package(self, node, path):
        """Note the ``parishkit`` modules an absolute import loads."""
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        else:
            names = [
                node.module or "",
                *(f"{node.module}.{a.name}" for a in node.names),
            ]
        for name in names:
            stem = f"{self.root}/src/{name.replace('.', '/')}"
            for candidate in (f"{stem}.py", f"{stem}/__init__.py"):
                if candidate in self.sources:
                    self.loaded.setdefault(path, set()).add(Path(candidate))

    def defined(self, source, name):
        """The functions called ``name`` in one file.

        Definitions are statements, so only statement lists are walked, not
        the far more numerous expressions a full ``ast.walk`` would visit.
        """
        if source not in self.functions:
            self.functions[source] = {}
            pending = list(self.tree(source).body)
            while pending:
                node = pending.pop()
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.functions[source].setdefault(node.name, []).append(node)
                for field in BODIES:
                    for child in getattr(node, field, []):
                        pending.extend(
                            child.body if isinstance(child, CLAUSES) else [child]
                        )
        return self.functions[source].get(name, ())

    def tree(self, source):
        """Parse a file once."""
        if source not in self.trees:
            text = source.read_text(encoding="utf-8")
            self.lines[source] = text.splitlines()
            self.trees[source] = ast.parse(text)
        return self.trees[source]

    def value(self, node, env):
        """The set of values an expression can have, or None if unknown."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return {node.value}
        if isinstance(node, ast.Name):
            return env.get(node.id)
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            return union(self.value(item, env) for item in node.elts)
        if isinstance(node, ast.IfExp):
            return union([self.value(node.body, env), self.value(node.orelse, env)])
        if isinstance(node, ast.BoolOp):
            return union(self.value(item, env) for item in node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            return joined([self.value(node.left, env), self.value(node.right, env)])
        if isinstance(node, ast.Attribute) and node.attr == "parent":
            return self.paths(node.value, env, lambda path: path.parent)
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "parents"
            and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, int)
        ):
            level = node.slice.value
            return self.paths(node.value.value, env, lambda path: path.parents[level])
        if isinstance(node, ast.Call):
            return self.call(node, env)
        return None

    def paths(self, node, env, change):
        """Apply ``change`` to each absolute path an expression can be."""
        values = self.value(node, env) or ()
        try:
            return union([{change(v)} for v in values if isinstance(v, PurePosixPath)])
        except IndexError:
            return None

    def call(self, node, env):
        """Resolve the path-building calls the module docstring lists."""
        function = node.func
        name = getattr(function, "id", None) or getattr(function, "attr", None)
        arguments = [self.value(argument, env) for argument in node.args]
        method = isinstance(function, ast.Attribute)
        owner = self.value(function.value, env) if method else None
        module = getattr(function, "value", None)
        os_path = (
            getattr(module, "attr", None) or getattr(module, "id", None)
        ) == "path"
        if (name in PATH_TYPES or (name == "join" and os_path)) and arguments:
            first = {PurePosixPath(value) for value in arguments[0] or ()}
            return joined([first or None, *arguments[1:]])
        if name in SAME and len(arguments) == 1:
            return arguments[0]
        if name in SAME and not arguments and owner:
            return owner
        if name == "joinpath" and owner:
            return joined([owner, *arguments])
        if name == "dirname" and len(arguments) == 1:
            return self.paths(node.args[0], env, lambda path: path.parent)
        if name in ("with_name", "with_suffix") and owner and len(arguments) == 1:
            try:
                return union(
                    [
                        {getattr(path, name)(text)}
                        for path in owner
                        for text in arguments[0] or ()
                        if isinstance(path, PurePosixPath) and isinstance(text, str)
                    ]
                )
            except ValueError:  # an empty name or a suffix without a dot
                return None
        return None


def scan(files, root, sources):
    """Map each absolute path the given test files name to where.

    The cyclic garbage collector is paused meanwhile: the syntax trees make
    no cycles worth collecting, and its passes over them took a third of
    the time.
    """
    scanner = Scanner(root, files, sources)
    enabled = gc.isenabled()
    gc.disable()
    try:
        for path in files:
            scanner.module(path)
    finally:
        if enabled:
            gc.enable()
    return scanner.reads


def visible_roots(root, compose, dockerfile):
    """Checkout paths the in-image run sees at their own location.

    Those are tests-service mounts whose target is ``/app/<source>`` and
    Dockerfile COPYs into the WORKDIR at their own path (``src/`` is also
    mounted whole, so the Dockerfile's ignore list does not matter here).
    Other mounts (tmpfs, short syntax, binds from outside the checkout) and
    copies from another stage show no checkout path.
    """
    deploy = root / "deploy/stewardship"
    seen = set()
    for mount in yaml.safe_load(compose)["services"]["tests"]["volumes"]:
        if not isinstance(mount, dict) or mount.get("type", "bind") != "bind":
            continue
        source = Path(os.path.normpath(deploy / mount.get("source", "/")))
        if source.is_relative_to(root):
            relative = source.relative_to(root).as_posix()
            if PurePosixPath(mount["target"]) == APP / relative:
                seen.add(relative)
    for line in dockerfile.splitlines():
        if "--from=" in line:
            continue
        words = [w for w in line.split() if not w.startswith("--")]
        if words[:1] != ["COPY"] or len(words) < 3:
            continue
        *copied, destination = words[1:]
        for source in copied:
            name = "" if source.endswith("/") else PurePosixPath(source).name
            if PurePosixPath(destination, name) == PurePosixPath(source):
                seen.add(PurePosixPath(source).as_posix())
    return seen


def uncovered(reads, root, roots, tracked):
    """Tracked checkout paths read but not visible in the image, sorted.

    A path is visible when it is a visible root, lies under one, or is a
    directory containing one (the image has that directory). Untracked
    paths are local leftovers or names a test expects to be absent.
    """
    directories = set()
    for name in tracked:
        while "/" in name:
            name = name.rsplit("/", 1)[0]
            directories.add(name)
    missing = {}
    for path, readers in reads.items():
        path = PurePosixPath(os.path.normpath(path))  # parent / ".." / ...
        if not path.is_relative_to(root):
            continue
        relative = path.relative_to(root).as_posix()
        if relative not in tracked and relative not in directories:
            continue
        allowed = ALLOWED.get(relative, {})
        places = [
            where
            for reader, where in readers.items()
            if Path(reader).relative_to(root).as_posix() not in allowed
        ]
        if relative == "." or not places:
            continue
        if any(
            relative == seen
            or relative.startswith(seen + "/")
            or seen.startswith(relative + "/")
            for seen in roots
        ):
            continue
        missing.setdefault(relative, min(places))
    # Mounting a directory read as a whole covers the paths under it.
    return sorted(
        (relative, where)
        for relative, where in missing.items()
        if not any(relative.startswith(other + "/") for other in missing)
    )


def candidate_files(tracked):
    """The test files to scan, sorted.

    Those are the ones the in-image run collects (tests/conftest.py's own
    rule: under Stewardship's settings, everything but tests/sync) that can
    name a checkout path: files using ``__file__``, and files importing a
    path name from a sibling module that does.
    """
    texts = {
        ROOT / name: (ROOT / name).read_text(encoding="utf-8")
        for name in sorted(tracked)
        if name.startswith("tests/") and name.endswith(".py")
    }
    rooted = [path for path, text in texts.items() if "__file__" in text]
    names = re.compile(
        r"^[A-Z][A-Z0-9_]* = .*(?:__file__|\b(?:ROOT|REPO|CHECKOUT)\b)", re.MULTILINE
    )
    exported = {
        match.group(0).split(" =")[0]
        for path in rooted
        for match in names.finditer(texts[path])
    }
    # A parenthesised import list spans lines but holds no other brackets.
    importing = re.compile(
        rf"from \.[\w.]* import\s*\(?[\w\s,]*?\b({'|'.join(sorted(exported))})\b"
    )
    importers = [
        path
        for path, text in texts.items()
        if "from ." in text and path not in rooted and importing.search(text)
    ]
    return sorted(path for path in rooted + importers if not conftest.elsewhere(path))


def test_every_checkout_path_tests_read_is_mounted_for_the_image_run():
    """Mount each checkout file the in-image suite reads before CI finds it."""
    tracked = set(tracked_paths())
    files = candidate_files(tracked)
    sources = [
        ROOT / name
        for name in sorted(tracked)
        if name.endswith(".py") and not name.startswith("tests/")
    ]
    roots = visible_roots(
        ROOT,
        (DEPLOY / "compose.development.yaml").read_text(),
        (DEPLOY / "Dockerfile").read_text(),
    )
    missing = uncovered(scan(files, ROOT, sources), ROOT, roots, tracked)
    assert not missing, (
        "The in-image test run (stewardship-compose-core) cannot see these "
        "checkout paths tests read. Add each mount to the tests service in "
        "deploy/stewardship/compose.development.yaml (or, only if no in-image "
        "test reads it, an ALLOWED entry with the reason):\n"
        + "\n".join(
            f"{relative} (read at {Path(where).relative_to(ROOT)}):\n"
            f"      - <<: *test-bind\n"
            f"        source: ../../{relative}\n"
            f"        target: /app/{relative}"
            for relative, where in missing
        )
    )


def test_allowed_entries_give_reasons():
    """Every exemption names a tracked path and test file and says why."""
    tracked = set(tracked_paths())
    for relative, readers in ALLOWED.items():
        assert relative in tracked, relative
        for reader, reason in readers.items():
            assert reason.strip() and reader in tracked, (relative, reader)


@pytest.mark.parametrize(
    ("source", "read"),
    [
        # #2796: a module constant joined from the checkout root.
        (
            'NIGHTLY = ROOT / ".github/workflows/nightly-evidence.yml"\n',
            ".github/workflows/nightly-evidence.yml",
        ),
        # d9f8a283cc: names from a literal tuple, joined in a comprehension.
        (
            "LOADED = {\n"
            '    name: (ROOT / ".github/workflows" / name).read_text()\n'
            '    for name in ("ci.yml", "security-scan.yml")\n'
            "}\n",
            ".github/workflows/security-scan.yml",
        ),
        # d9f8a283cc: a function handed the checkout reads a file in it.
        (
            "def ruff_lock(checkout):\n"
            '    return (Path(checkout) / "requirements.txt").read_text()\n'
            "def test_pin():\n"
            "    assert ruff_lock(ROOT)\n",
            "requirements.txt",
        ),
        # #2624: a directory joined segment by segment.
        (
            'SYNC = ROOT / "docs" / "specs" / "sync" / "ui" / "prototypes"\n',
            "docs/specs/sync/ui/prototypes",
        ),
        # #2816: a read inside a test function.
        (
            "def test_guide():\n"
            '    assert (ROOT / "docs/guides/guide.md").read_text()\n',
            "docs/guides/guide.md",
        ),
    ],
    ids=["constant", "tuple-loop", "one-call", "segments", "in-test"],
)
def test_the_scanner_finds_the_reads_that_failed_in_the_image(
    tmp_path, monkeypatch, source, read
):
    """Each shape that once failed in the image is flagged until mounted."""
    root = tmp_path.resolve()
    test = root / "tests/stewardship/test_case.py"
    test.parent.mkdir(parents=True)
    header = "from pathlib import Path\nROOT = Path(__file__).resolve().parents[2]\n"
    test.write_text(header + source)
    reads = scan([test], root, [])
    tracked = {"tests/stewardship/test_case.py", read}
    # Only the tests tree itself is mounted.
    missing = uncovered(reads, root, {"tests"}, tracked)
    assert [relative for relative, _ in missing] == [read]
    assert missing[0][1].startswith(f"{test}:")
    # Mounting the path, or a directory holding it, covers it.
    for mount in (read, read.split("/")[0]):
        assert uncovered(reads, root, {"tests", mount}, tracked) == []
    # An exemption covers only the test files it names.
    monkeypatch.setitem(ALLOWED, read, {"tests/other.py": "another test"})
    assert [relative for relative, _ in uncovered(reads, root, {"tests"}, tracked)] == [
        read
    ]
    monkeypatch.setitem(ALLOWED, read, {"tests/stewardship/test_case.py": "it skips"})
    assert uncovered(reads, root, {"tests"}, tracked) == []


def test_visible_roots_are_mounts_and_copies_at_their_own_path(tmp_path):
    """A mount or COPY counts only where a test looks: /app/<checkout path>."""
    root = tmp_path.resolve()
    compose = yaml.safe_dump(
        {
            "services": {
                "tests": {
                    "volumes": [
                        {"source": "../../docs/a.md", "target": "/app/docs/a.md"},
                        {"source": "../../b.md", "target": "/app/elsewhere/b.md"},
                        {"source": "../../src", "target": "/app/src"},
                        {"type": "tmpfs", "target": "/tmp"},
                        {"type": "bind", "source": "/usr/share/fonts", "target": "/f"},
                        "../../short:/app/short",
                    ]
                }
            }
        }
    )
    dockerfile = (
        "COPY pyproject.toml README.md ./\n"
        "COPY requirements/x.txt requirements/\n"
        "COPY pyproject.toml baked/\n"
        "COPY --chown=1:1 tools/ tools/\n"
        "COPY --from=build docs/ docs/\n"
    )
    assert visible_roots(root, compose, dockerfile) == {
        "docs/a.md",
        "src",
        "pyproject.toml",
        "README.md",
        "requirements/x.txt",
        "tools",
    }
