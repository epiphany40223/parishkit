"""The prototypes' copy of the family layer is the shipped one, byte for byte.

The UI conventions name docs/specs/sync/ui/prototypes/static/parishkit.css
as the approved reference of the shipped family layer and say it has the
same bytes (docs/specs/ui-conventions/spec.md, "Visual foundation"), so the
prototypes show the look that ships. The prototypes are Sync's and live
only in a checkout, which Sync's run always has, so the check runs here
and not in the shared tests that also run inside the Stewardship image.
"""

from pathlib import Path

import parishkit.ui as ui

SHIPPED = Path(ui.__file__).parent / "static" / "parishkit" / "parishkit.css"
PROTOTYPE = (
    Path(__file__).resolve().parents[2]
    / "docs/specs/sync/ui/prototypes/static/parishkit.css"
)


def first_difference(shipped, copy):
    """Return the offset of the first byte where two files differ, or None."""
    for offset, (left, right) in enumerate(zip(shipped, copy, strict=False)):
        if left != right:
            return offset
    return None if len(shipped) == len(copy) else min(len(shipped), len(copy))


def test_the_prototype_copy_is_the_shipped_family_layer():
    """The prototypes' parishkit.css is byte for byte the shipped one."""
    assert first_difference(SHIPPED.read_bytes(), PROTOTYPE.read_bytes()) is None


def test_a_one_byte_drift_in_the_prototype_copy_is_caught():
    """Mutation check: one changed, added or missing byte is found."""
    shipped = SHIPPED.read_bytes()
    middle = len(shipped) // 2
    changed = shipped[:middle] + bytes([shipped[middle] ^ 1]) + shipped[middle + 1 :]
    assert first_difference(shipped, changed) == middle
    assert first_difference(shipped, shipped + b"\n") == len(shipped)
    assert first_difference(shipped, shipped[:-1]) == len(shipped) - 1
