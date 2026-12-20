"""Static checks of the guarded host tests' own files.

The shared host modules' tests apply them to this directory
(``test_guard.py``), and each product's host tests to theirs (Sync's,
``tests/sync/host/test_tiers.py``): no fixture that outlives a module, no
foreign function interface but the guard's, and a conftest that imports
only the guard and the gate. They parse the files, never import them.
"""

import ast


def wide_fixtures(source):
    """Return the lines of ``source`` that may make a fixture outlive a module.

    A session-scoped fixture's teardown runs after the last test, outside
    any guarded run. Any call that gives a scope other than a literal
    function, class or module scope is found, wherever it is (a decorator,
    a fixture made by calling, a partial), and so is a fixture call that
    passes ``**`` arguments, whose scope can't be read here.
    """
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            hidden = keyword.arg is None and "fixture" in ast.unparse(node.func)
            wide = keyword.arg == "scope" and not (
                isinstance(keyword.value, ast.Constant)
                and keyword.value.value in ("function", "class", "module")
            )
            if hidden or wide:
                found.append(node.lineno)
    return found


def ffi_users(paths):
    """The names of the files of ``paths`` that import a foreign function
    interface (ctypes or cffi)."""
    interfaces = {"ctypes", "_ctypes", "cffi", "_cffi_backend"}
    users = set()
    for path in paths:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            if any(name.split(".")[0] in interfaces for name in names):
                users.add(path.name)
    return users


def conftest_imports(path):
    """What a conftest imports: each module (relative ones with their
    dots) and each name it takes from one."""
    imported = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported |= {f"{'.' * node.level}{node.module or ''}"}
            imported |= {alias.name for alias in node.names}
    return imported
