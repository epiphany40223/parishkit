"""The install guide's command, the same wherever it is given (tier L).

The command copies a downloaded installer into ``/root``, checks that
copy against ``SHA256SUMS`` and only then runs it (B-1). ``documented``
is its text. The host-tooling spec's Delivery and the install guide's
task (10.1) give it, and the tier P tests run it
(process/test_install_command.py), so none can drift from the others.
"""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
# A copy only root can read, of what the administrator's shell opened.
INSTALL = "sudo install -m 0600 -o root -g root /dev/stdin"


def documented(release):
    """The command for the installer of ``release`` (``1.2.3``), run in
    the download directory."""
    name = f"parishkit-sync-install-{release}.pyz"
    return (
        f"{INSTALL} /root/{name}.new < {name} && "
        f"""awk 'NF == 2 && ($2 == "{name}" || $2 == "*{name}") """
        f"""{{print $1 " *{name}.new"}}' SHA256SUMS | """
        "sudo sh -c 'cd /root && sha256sum -c --strict' && "
        f"sudo mv -f /root/{name}.new /root/{name} && "
        f"sudo python3 -IS /root/{name}"
    )


def test_the_install_commands_are_the_same_in_the_spec_and_guide_task():
    command = documented("X.Y.Z")
    assert command == (
        "sudo install -m 0600 -o root -g root /dev/stdin "
        "/root/parishkit-sync-install-X.Y.Z.pyz.new "
        "< parishkit-sync-install-X.Y.Z.pyz && "
        """awk 'NF == 2 && ($2 == "parishkit-sync-install-X.Y.Z.pyz" || """
        """$2 == "*parishkit-sync-install-X.Y.Z.pyz") """
        """{print $1 " *parishkit-sync-install-X.Y.Z.pyz.new"}' SHA256SUMS | """
        "sudo sh -c 'cd /root && sha256sum -c --strict' && "
        "sudo mv -f /root/parishkit-sync-install-X.Y.Z.pyz.new "
        "/root/parishkit-sync-install-X.Y.Z.pyz && "
        "sudo python3 -IS /root/parishkit-sync-install-X.Y.Z.pyz"
    )
    spec = (REPO / "docs/specs/sync/host-tooling/spec.md").read_text()
    tasks = (REPO / "docs/specs/sync/deployment/tasks.md").read_text()
    assert f"`{command}`" in spec
    # Task 10.1, whatever state its checkbox is in: ticking it must not
    # lose the task to this test.
    found = re.search(r"^- \[[ x~!-]\] 10\.1 ", tasks, re.MULTILINE)
    assert found, "task 10.1 is not in the deployment tasks"
    guide = tasks[found.start() :]
    assert f"`{command}`" in guide[: guide.index("\n\n")]
    # No step that only prints a hash, for an eye to compare, is left, and
    # no check of the whole manifest is given as a command (the spec says
    # why --ignore-missing is not used, in prose). No copy has root open
    # the download by its name, or is readable by others than root.
    assert "sudo sha256sum /root" not in spec + tasks
    assert "--ignore-missing' <" not in spec + tasks
    assert "--ignore-missing" not in tasks
    for text in (spec, tasks):
        copies = re.findall(r"sudo\s+install\s[^`]*/root/[^`]*", text)
        assert copies and all(
            " ".join(copy.split()).startswith(f"{INSTALL} /root/") for copy in copies
        ), copies
