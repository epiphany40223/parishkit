"""What Stewardship's ``setup`` hook puts on the server outside the runtime
root (host-tooling spec, Stewardship, #3674): the firewall rule that keeps
the backup networks away from the server, with the systemd unit that brings
it back at each start, the directory that the updater tells the site its
status in, and the one that the site tells the updater its settings in.
``install_setup.setup`` calls all three, on a repair too.

``UNIT`` is the one copy of the unit's text that a program writes. A test
holds the backup runbook's to it.
"""

import stat

from parishkit.hosttools import records, selfupdate, statefiles
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import shown

from . import docker, install_host, paths

# The networks of the containers that back up and set up, and the rule as
# ``iptables`` lists it, which is also how an upgrade looks for it.
BLOCK = str(install_host.RANGES[2])
RULE = f"-A INPUT -s {BLOCK} -j DROP"
UNIT = f"""\
[Unit]
Description=Stewardship: drop traffic from the one-shot Docker networks to this host
After=ufw.service
Before=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStartPre=-{paths.IPTABLES} -w 5 -D INPUT -s {BLOCK} -j DROP
ExecStart={paths.IPTABLES} -w 5 -I INPUT 1 -s {BLOCK} -j DROP

[Install]
WantedBy=multi-user.target
"""


def give(path, uid, gid, mode):
    """The call that puts right the owner, group and mode of the directory
    ``path``, as the host half of the upgrade does. It changes nothing in it.
    A mode of five digits also takes away a set-user-ID or set-group-ID bit,
    which ``install`` and ``chmod`` keep on a directory otherwise."""
    owners = ("-o", str(uid), "-g", str(gid))
    return (str(paths.INSTALL), "-d", *owners, "-m", f"{mode:05o}", str(path))


# The update policy's directory and, before it, its parent, by the names of
# their calls: the path, owner, group and mode of each.
POLICY = {
    "policy parent": (paths.POLICY_DIR.parent, 0, 0, 0o700),
    "policy": (paths.POLICY_DIR, paths.ACCOUNT_UID, paths.STATUS_GID, 0o755),
}
CALLS = {
    "reload": selfupdate.RELOAD,
    "enable": (str(paths.SYSTEMCTL), "enable", paths.INPUT_DROP.name),
    "restart": (str(paths.SYSTEMCTL), "restart", paths.INPUT_DROP.name),
    "rules": (str(paths.IPTABLES), "-w", "5", "-S", "INPUT"),
    **{name: give(*folder) for name, folder in POLICY.items()},
}


def input_drop(context):
    """Have the unit as this release has it, turned on, and its rule first
    in the firewall. The unit is started again each time: that puts back a
    rule that is gone or no longer first, and finishes a run that stopped
    after it wrote the file."""
    store, path = context.store, paths.INPUT_DROP
    try:
        there = records.whole(store, path)
    except FileNotFoundError:
        there = None
    except ValueError:  # A link, cut short, or not root's alone.
        there = b""
    if there != UNIT.encode():
        if there is not None:
            context.note(
                f"{path}, which starts Stewardship's firewall rule, was changed or "
                "damaged. It is now written again as this release needs it."
            )
        # By the table's name, not ``path``: a structural test looks for it.
        store.write(paths.INPUT_DROP, UNIT.encode(), mode=selfupdate.UNIT_MODE)

    def call(name, what):
        """Make one of ``CALLS``; return what it wrote."""
        return docker.answer(context.run, name, what, table=CALLS)

    call("reload", "telling systemd to read the units again")
    call("enable", "turning the backup networks' firewall rule on for each start")
    try:
        call("restart", "adding the backup networks' firewall rule")
    except HookFailed as error:  # The unit removes the old rule first.
        raise HookFailed(
            f"{error}. The rule may be missing now, until the installer has run "
            "again to its end"
        ) from None
    listed = call("rules", "listing the firewall's rules").splitlines()
    rules = [line for line in listed if line.startswith("-A INPUT ")]
    if rules[:1] != [RULE]:
        found = (
            f'another rule now comes before it: "{shown(rules[0])}". Another firewall '
            "program may have changed the rules at the same moment"
            if rules
            else "the firewall does not list it"
        )
        raise HookFailed(
            "the firewall rule that keeps Stewardship's backup networks away from "
            f"this server was added, but {found}",
            advice="Run the installer again. If this happens a second time, ask for "
            "help and show this message.",
        )


def shape(store, path):
    """The owner, group and mode of the directory ``path``; a link or a file
    there is refused."""
    found = store.lstat(path)
    if not stat.S_ISDIR(found.st_mode):
        raise HookFailed(
            f"{path} is a link or a file, but the updater needs a folder of that name",
            advice=install_host.MOVE,
        )
    return found.st_uid, found.st_gid, found.st_mode & 0o7777


def status_directory(store):
    """Have the directory of the updater's status file, readable by the
    site's group. Without it Docker would make one of the wrong owner. One
    that is there is never replaced, since a site that runs holds it."""
    path = paths.FILES.status_dir
    mode, group = statefiles.GROUP_DIRECTORY, paths.STATUS_GID
    if not records.present(store, path):
        store.make_dir(path, mode, gid=group)
        return
    if shape(store, path) != (0, group, mode):
        raise HookFailed(
            f"{path} does not have the owner and permissions that Stewardship needs "
            "to show how its updates went. Run these two commands: "
            f'"sudo chown 0:{group} {path}" and "sudo chmod {mode:o} {path}"'
        )


def policy_directory(context):
    """Have the directory of the update policy, in which the site's account
    writes and which the updater reads (P-9; *Proposed, #3214*), and its
    parent, root's alone.

    One of another owner or mode is put right, not refused: a person who wrote
    the policy by hand made them root's, and so does Docker where they were
    missing. What is in one stays as it is, and it is never replaced, since a
    site that runs holds it. The parent is put right first: from then on nobody
    else can put a link in the directory's place, or reach what the site's
    account puts in it."""
    store = context.store
    for name, (path, *owned) in POLICY.items():
        uid, gid, mode = owned
        if not records.present(store, path):
            store.make_dir(path, mode, uid=uid, gid=gid)
            continue
        if shape(store, path) == (uid, gid, mode):
            continue
        what = f"putting right the owner and permissions of {path}"
        docker.answer(context.run, name, what, table=CALLS)
        store.flush(what, [path, path.parent])
        if shape(store, path) != (uid, gid, mode):
            raise HookFailed(
                f"{path} still does not have the owner and permissions that "
                f'Stewardship needs. Run these two commands: "sudo chown {uid}:{gid} '
                f'{path}" and "sudo chmod {mode:05o} {path}"'
            )
