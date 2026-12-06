"""Helpers moved out of the Admin command line test files (#2780).

Other test files import these, so they can stay when the Admin command
line retirement deletes the files they came from. Each module is named
after the file it came from and holds that file's shared helpers,
unchanged.

The modules are registered for pytest's assertion rewriting, as they were
when they lived in test modules, so a failing ``assert`` in a helper still
reports its values. The package itself is already imported here, so only
its modules are registered.
"""

from pathlib import Path

import pytest

pytest.register_assert_rewrite(
    *(
        f"{__name__}.{path.stem}"
        for path in Path(__file__).parent.glob("*.py")
        if path.stem != "__init__"
    )
)
