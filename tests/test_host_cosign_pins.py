"""Every product's host tools pin the same cosign (#3526), and hold a site's
public name to the same rule (#3655).

Sync's installer and Stewardship's updater each pin cosign by release and
sha256 (``COSIGN_VERSION`` and ``COSIGN_PINS`` in each product's
``host/release.py``), and both release workflows sign with that release,
which each product's own tests hold its pin to. A bump that changed one
product's pin but not the other's would leave that product's hosts
refusing every cosign download, an outage only the hosts would show.
So while the versions are the same, the pins must be too.

Both products' runs collect this file (``SYNC_SHARED_TESTS`` in
``tests/conftest.py``), so a change to either pin or rule runs it. It reads each
module as text: a test may not import both products (the import
boundary, ``tests/test_import_boundary.py``).
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRODUCTS = ("sync", "stewardship")


def pinned(product):
    """``product``'s ``COSIGN_VERSION`` and ``COSIGN_PINS``, read from its
    host package's ``release.py`` as the literals they are."""
    path = ROOT / "src" / "parishkit" / product / "host" / "release.py"
    found = {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            name = getattr(node.targets[0], "id", None)
            if name in ("COSIGN_VERSION", "COSIGN_PINS"):
                found[name] = ast.literal_eval(node.value)
    return found["COSIGN_VERSION"], found["COSIGN_PINS"]


def test_every_product_pins_the_same_cosign():
    versions = {product: pinned(product)[0] for product in PRODUCTS}
    pins = {product: pinned(product)[1] for product in PRODUCTS}
    # When one product moves to a newer release first, this must change
    # with it, saying why the two differ.
    assert len(set(versions.values())) == 1, versions
    assert pins["sync"] == pins["stewardship"]


def name_rule(path):
    """The code of the public name's rule in the module at ``path``: its
    three values and its ``public`` function, without the docstring."""
    found = {}
    tree = ast.parse((ROOT / "src" / "parishkit" / path).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            name = getattr(node.targets[0], "id", None)
            if name in ("HOST", "SPECIAL_USE", "RULE"):
                found[name] = ast.unparse(node.value)
        elif isinstance(node, ast.FunctionDef) and node.name == "public":
            found["public"] = [ast.unparse(line) for line in node.body[1:]]
    return found


def test_every_product_holds_a_sites_public_name_to_the_same_rule():
    # Sync's installer keeps its own copy while its work is paused (#3655).
    shared = name_rule("hosttools/names.py")
    assert shared.keys() == {"HOST", "SPECIAL_USE", "RULE", "public"}
    assert shared == name_rule("sync/host/installer.py")
