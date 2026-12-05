"""The upgrade's switch to the openssl backup key (#2548, PR A).

The one-time switch to the openssl key (the deployment runbook's "The
backup key switch"; removed after the switch by #2564) moves the running
deployment's `backup_data` file to an ML-KEM-1024 public key during one attended
upgrade. These tests run both halves of
`tools/stewardship-upgrade.sh` with the stand-ins of
`test_upgrade_script.py`: the laptop half with a recording `ssh`, and the
host half with the stand-in `docker`, whose `backup-key-check` admits any
file holding a PEM public-key block and names it by the first 16 digits of
the file's SHA-256 (the real fingerprint, of the key's DER, is the image's
own business and is tested with it). No real key is made or read: the
"keys" are short texts in each test's temporary folder.
"""

import hashlib
import json
import os
import re
import signal
from dataclasses import dataclass
from pathlib import Path

import pytest

from parishkit.stewardship import backup_commands

from .test_upgrade_script import (
    CURRENT,
    HOST,
    ROOT,
    TARGET,
    UUID,
    executable_stub,
    first,
    interrupted_run,
    run_host,
    run_local,
)

# A target image whose command list has backup-key-check: the switch release.
KEY_HELP = "usage: pk-stewardship {backup-key-check,config-check,retarget-image,smoke}"
# What the installed file holds before the switch: one line of an X25519
# key (a stand-in), which backup-key-check does not admit.
OLD_KEY = "q" * 43 + "=\n"


def stand_in_key(letter):
    """A PEM block as long as an ML-KEM-1024 public key's (2,206 bytes)."""
    body = "MIIGMjALBglghkgBZQMEBAMDggYhA" + letter
    body += "A" * (2120 - len(body))
    lines = [body[start : start + 64] for start in range(0, len(body), 64)]
    return "\n".join(
        ["-----BEGIN PUBLIC KEY-----", *lines, "-----END PUBLIC KEY-----", ""]
    )


NEW_KEY = stand_in_key("A")
OTHER_KEY = stand_in_key("B")
STEP_4 = dict(noop="f", schema_change="1")
# The EXIT trap's last words once a refusal has named that section.
WAY_ON = (
    "The way on is in docs/guides/stewardship-deployment-runbook.md"
    '#the-backup-key-switch-2548, "If a run stops".'
)


def fingerprint(text):
    """The stand-in backup-key-check's fingerprint of a file holding TEXT."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


@dataclass
class Switch:
    """One test's key hand-off: the files, and what run_host needs."""

    source: Path
    credential: Path
    env: dict
    fake: dict
    prepare: object


def switch(tmp_path, *, key=NEW_KEY, installed=OLD_KEY, secrets_path=None):
    """Lay out a key hand-off as the operator leaves it before the upgrade.

    The new public key is copied into a private folder of the operator's
    (mode 0700, the file 0644, owned by the test's user, who is SUDO_UID);
    the deployment's backup_data file holds `installed` at its default path
    unless `secrets_path` makes the rendered document name another one.
    """
    source = tmp_path / "operator" / "stewardship-backup.pub"
    source.parent.mkdir(parents=True, mode=0o700)
    source.write_text(key)
    source.chmod(0o644)
    credential = tmp_path / "root" / "credentials" / "backup_data" / "credential"

    def prepare(root):
        credential.parent.mkdir(parents=True, mode=0o700)
        if installed is not None:
            credential.write_text(installed)
        document = {
            "deployment": {
                "paths": {"credentials": str(root / "credentials")},
                "secrets": {"backup_data": str(secrets_path or credential)},
            }
        }
        services = root / "config" / "services"
        (services / "backup-worker.yaml").write_text(json.dumps(document))

    env = {
        "STEWARDSHIP_BACKUP_PUBLIC_KEY": str(source),
        "STEWARDSHIP_BACKUP_KEY_FINGERPRINT": fingerprint(NEW_KEY),
        "SUDO_UID": str(os.getuid()),
    }
    fake = {
        # The target image is the switch release; the running one is not.
        "help": KEY_HELP,
        "help_running": "usage: pk-stewardship {config-check,retarget-image,smoke}",
        "running_image": CURRENT,
        "key_file": str(credential),
        "key_dir": str(credential.parent),
    }
    return Switch(source, credential, env, fake, prepare)


def run_switch(tmp_path, keys, *, env=None, prepare=None, **options):
    """run_host with the hand-off `keys` (and more env, a further prepare)."""

    def both(root):
        keys.prepare(root)
        if prepare is not None:
            prepare(root)

    return run_host(
        tmp_path,
        "upgrade",
        prepare=both,
        env={**keys.env, **(env or {})},
        **{**keys.fake, **options},
    )


def key_folder(keys):
    """The names in the backup_data folder."""
    return sorted(path.name for path in keys.credential.parent.iterdir())


def before_anything_stopped(calls, output):
    """The run refused while the site was still up, changing nothing."""
    assert "Failed before anything stopped; nothing changed" in output
    assert not any(" stop " in call for call in calls)
    assert not any("backup-worker" in call for call in calls)
    assert not any(call.startswith(("install ", "sync ")) for call in calls)


def normalized(output, tmp_path):
    """Output without its clock times, durations, run names and temporary paths."""
    output = re.sub(r"==> \d\d:\d\d:\d\d \(\+\d+s\)", "==> T", output)
    output = re.sub(r"\d{8}T\d{6}Z(-\d+)?", "STAMP", output)
    output = re.sub(r"\b\d+s\b", "Ns", output)
    return output.replace(str(tmp_path), "TMP")


# ---------------------------------------------------------------------------
# Inert without the variables.


def test_without_the_variables_a_switch_image_runs_exactly_as_before(tmp_path):
    """Without the two variables nothing new is read, run or printed.

    A run whose target image has backup-key-check prints and calls exactly
    what a run whose image lacks it does, and neither checks a key,
    renders the upgrade check with one, or touches the key file.
    """
    keys = switch(tmp_path / "with")
    with_calls, with_output, _ = run_host(
        tmp_path / "with", "upgrade", prepare=keys.prepare, help=KEY_HELP, **STEP_4
    )
    without = switch(tmp_path / "without")
    without_calls, without_output, _ = run_host(
        tmp_path / "without", "upgrade", prepare=without.prepare, **STEP_4
    )
    assert normalized(with_output, tmp_path / "with") == normalized(
        without_output, tmp_path / "without"
    )
    assert [normalized(c, tmp_path / "with") for c in with_calls] == [
        normalized(c, tmp_path / "without") for c in without_calls
    ]
    for calls, output, folder in (
        (with_calls, with_output, keys),
        (without_calls, without_output, without),
    ):
        assert "backup key" not in output and "backup-public-key" not in output
        assert not any("backup-key-check" in call for call in calls)
        assert not any("_backup_key_openssl" in call for call in calls)
        assert not any(call.startswith(("install ", "sync ")) for call in calls)
        assert folder.credential.read_text() == OLD_KEY
        assert key_folder(folder) == ["credential"]


# ---------------------------------------------------------------------------
# The install in step 4.


def test_the_switch_installs_the_key_right_after_the_migration(tmp_path):
    """Checked before anything stops, installed after the backup key
    migration, then a new backup.

    The staged copy is admitted and its fingerprint compared before web
    stops; the upgrade check takes it; the file is replaced right after the
    migration and before database-grants, in the install's order (the
    `.next` file written and flushed, the rename, the folder flushed, a
    `credential` file after each step); and after the checks one backup,
    sealed to the new key, is taken with the new release.
    """
    keys = switch(tmp_path)
    calls, output, _ = run_switch(tmp_path, keys, **STEP_4)
    new, old = fingerprint(NEW_KEY), fingerprint(OLD_KEY)
    checks = (tmp_path / "state" / "key-checks").read_text().splitlines()
    # The staged copy (seen at a fixed path in the container), then the
    # installed file (through the read-only runtime root).
    assert "target=/run/backup-public-key.pem,readonly" in checks[0]
    assert (
        f"source={tmp_path / 'root'},target={tmp_path / 'root'},readonly" in checks[1]
    )
    assert checks[1].endswith(f"backup-key-check --public-key {keys.credential}")
    assert len(checks) == 2
    stop = first(calls, " stop ")
    assert first(calls, "backup-key-check") < first(calls, " upgrade-check ") < stop
    render = calls[first(calls, " upgrade-check ")]
    assert render.endswith(
        f"--confirm-deployment {UUID} --backup-public-key /run/backup-public-key.pem"
    )
    assert "source=" in render and "backup-public-key.pem,readonly" in render
    assert f"new public key's fingerprint: {new} (expected: {new})" in output
    # Exit 2 is any refusal, so the image's own words are shown.
    assert (
        f"{keys.credential} holds no admitted key; "
        "backup-key-check said:\n    | ERROR: This is a key in the old format"
    ) in output
    # Only its sentence, not the JSON log line before it.
    assert "startup_rejected" not in output
    # That migration is not applied on a first run, so nothing is installed
    # in step 1.
    assert "installed right after the backup key migration commits, in step 4" in output
    migration = next(i for i, c in enumerate(calls) if c.endswith("--rm -T migration"))
    grants = first(calls, "database-grants --config")
    install = first(calls, "install -o 10001 -g 10001 -m 0600 ")
    syncs = [i for i, call in enumerate(calls) if call.startswith("sync ")]
    assert migration < install < syncs[0] < syncs[1] < grants
    assert calls[install].endswith(f" {keys.credential}.next")
    assert calls[syncs[0]] == f"sync -- {keys.credential}.next"
    assert calls[syncs[1]] == f"sync -- {keys.credential.parent}"
    # What the folder held at each flush: the new file beside the old
    # one, then the new one alone under the credential's name.
    assert (tmp_path / "state" / "sync").read_text().splitlines() == [
        f"credential={old} credential.next={new} ",
        f"credential={new} ",
    ]
    assert keys.credential.read_text() == NEW_KEY
    assert key_folder(keys) == ["credential"]
    installing = (
        "4. Installing the new backup public key "
        "(the backup key migration has committed)"
    )
    assert installing in output
    # The first backup in the new format, after the checks, with web up,
    # as a named one-off with a time limit.
    backups = [i for i, call in enumerate(calls) if "backup-worker" in call]
    assert len(backups) == 2
    assert first(calls, "up --detach --wait web") < backups[1]
    assert first(calls, "curl ") < backups[1]
    assert re.search(
        r" run --name \S+-closing-backup --rm -T backup-worker$", calls[backups[1]]
    )
    assert "6. Closing backup with the new key" in output
    assert (
        f"sealed to the new key {new}; expect the backup_key_changed incident" in output
    )
    # The host half's last line still names the replaced release, which
    # the laptop half's pruning reads.
    lines = output.splitlines()
    sealed = next(i for i, line in enumerate(lines) if "sealed to the new key" in line)
    assert "Replaced release: " in lines[sealed + 2]
    assert sealed + 2 == max(i for i, line in enumerate(lines) if "Replaced" in line)
    backup_log = (tmp_path / "logs" / "stewardship-backup.log").read_text()
    assert f'"recipient_fingerprint": "{new}"' in backup_log


def test_a_switch_whose_check_answers_t_still_installs_after_step_4(tmp_path):
    """A schema already current (the migration applied) installs at step 4 all the
    same."""
    keys = switch(tmp_path)
    calls, output, _ = run_switch(tmp_path, keys)
    assert "skipped: the upgrade check answered t" in output
    install = first(calls, "install -o 10001")
    assert (
        first(calls, " retarget-image ")
        < install
        < first(calls, "up --detach --wait web")
    )
    assert keys.credential.read_text() == NEW_KEY


def test_the_same_key_again_installs_nothing(tmp_path):
    """A repeated run finds the key installed: accepted, nothing written.

    The run that installed it may have died before its closing backup, so
    step 1's backup must be sealed to the key and the closing backup is
    taken all the same.
    """
    keys = switch(tmp_path, installed=NEW_KEY)
    calls, output, _ = run_switch(tmp_path, keys, **STEP_4)
    new = fingerprint(NEW_KEY)
    assert f"{keys.credential} already holds this key; nothing to install" in output
    assert not any(call.startswith(("install ", "sync ")) for call in calls)
    assert f"the backup is sealed to the new key {new}" in output
    assert "6. Closing backup with the new key" in output
    assert len([call for call in calls if "backup-worker" in call]) == 2
    assert keys.credential.read_text() == NEW_KEY
    assert f"Upgraded to {TARGET} in" in output


def test_a_key_already_installed_needs_step_1_backup_sealed_to_it(tmp_path):
    """With the key in place, a step-1 backup sealed to another key abandons."""
    keys = switch(tmp_path, installed=NEW_KEY)
    # The stand-in backup reports this file's fingerprint as its key.
    other = tmp_path / "other.pub"
    other.write_text(OTHER_KEY)
    calls, output, _ = run_switch(
        tmp_path, keys, status=1, **{**STEP_4, "key_file": str(other)}
    )
    assert (
        f"The backup was sealed to {fingerprint(OTHER_KEY)}, not the new key "
        f"{fingerprint(NEW_KEY)};"
    ) in output
    assert "restarting the background services" in output
    assert not any(" stop web" in call for call in calls)


def test_a_missing_key_file_is_installed(tmp_path):
    """No backup_data file at all is no key: the new one is installed."""
    keys = switch(tmp_path, installed=None)
    calls, output, _ = run_switch(tmp_path, keys, **STEP_4)
    assert f"    {keys.credential} does not exist\n" in output
    assert "installed right after the backup key migration commits" in output
    assert len((tmp_path / "state" / "key-checks").read_text().splitlines()) == 1
    assert keys.credential.read_text() == NEW_KEY


def test_a_stale_next_file_is_removed_first(tmp_path):
    """A credential.next an earlier, killed install left is replaced."""
    keys = switch(tmp_path)

    def leftover(root):
        keys.credential.with_name("credential.next").write_text("stale\n")

    calls, output, _ = run_switch(tmp_path, keys, prepare=leftover, **STEP_4)
    assert f"removed {keys.credential}.next, left by an earlier install" in output
    first_sync = (tmp_path / "state" / "sync").read_text().splitlines()[0]
    assert f"credential.next={fingerprint(NEW_KEY)}" in first_sync
    assert key_folder(keys) == ["credential"]


# ---------------------------------------------------------------------------
# Refusals before anything stops.


def test_a_different_admitted_key_is_never_replaced(tmp_path):
    """An upgrade never replaces a working key: that is the page's job."""
    keys = switch(tmp_path, installed=OTHER_KEY)
    calls, output, _ = run_switch(tmp_path, keys, status=1, **STEP_4)
    assert "already holds another admitted backup key" in output
    assert fingerprint(OTHER_KEY) in output
    assert "Backup encryption key page" in output
    before_anything_stopped(calls, output)
    assert keys.credential.read_text() == OTHER_KEY


def test_an_installed_key_the_image_cannot_read_is_never_replaced(tmp_path):
    """A file backup-key-check cannot read may hold a working key: refused.

    Exit 2 is any refusal, so the fixed sentence tells an unreadable file
    (its owner or mode, say) from one that holds no admitted key.
    """
    keys = switch(tmp_path, installed=OTHER_KEY)
    calls, output, _ = run_switch(
        tmp_path, keys, status=1, key_unreadable=str(keys.credential), **STEP_4
    )
    assert f"{TARGET} cannot read the installed key file {keys.credential}" in output
    assert "an upgrade never replaces a working key" in output
    assert "owned by 10001:10001" in output
    assert "holds no admitted key" not in output
    assert "Nothing was stopped or changed; refusing." in output
    before_anything_stopped(calls, output)
    assert not any(" upgrade-check " in call for call in calls)
    assert keys.credential.read_text() == OTHER_KEY


def test_the_unreadable_sentence_is_the_commands():
    """The host half matches backup-key-check's own sentence, word for word.

    Until the switch release's command lands (#2548's second part) its
    module has no such sentence to compare.
    """
    sentence = re.findall(r'^key_unreadable="([^"]+)"$', HOST.read_text(), re.M)
    assert sentence == ["The backup public key file cannot be read."]
    source = ROOT / "src" / "parishkit" / "stewardship"
    if list(source.glob("schema/migrations/*_backup_key_openssl.sql")):
        assert f'"{sentence[0]}"' in (source / "backup_sealing.py").read_text()


def test_an_image_without_backup_key_check_refuses_the_variables(tmp_path):
    """A target release before the switch cannot take a key: refused, not ignored."""
    keys = switch(tmp_path)
    fake = {**keys.fake}
    fake.pop("help")
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        status=1,
        prepare=keys.prepare,
        env=keys.env,
        **fake,
        **STEP_4,
    )
    assert (
        f"{TARGET} has no backup-key-check, so it cannot take a new backup key"
        in output
    )
    before_anything_stopped(calls, output)
    assert not any("backup-key-check --public-key" in call for call in calls)
    assert not any(" upgrade-check " in call for call in calls)
    assert keys.credential.read_text() == OLD_KEY


def test_a_fingerprint_that_differs_is_refused(tmp_path):
    """The staged copy must be the key whose fingerprint was given."""
    keys = switch(tmp_path)
    calls, output, _ = run_switch(
        tmp_path,
        keys,
        status=1,
        env={"STEWARDSHIP_BACKUP_KEY_FINGERPRINT": "0123456789abcdef"},
        **STEP_4,
    )
    assert f"fingerprint: {fingerprint(NEW_KEY)} (expected: 0123456789abcdef)" in output
    assert "not the key whose fingerprint was given" in output
    before_anything_stopped(calls, output)


def test_a_key_the_image_refuses_is_refused_with_its_message(tmp_path):
    """backup-key-check's refusal (exit 2) is shown, and nothing stops."""
    keys = switch(tmp_path, key="ssh-rsa AAAAB3NzaC1yc2E operator\n")
    calls, output, _ = run_switch(tmp_path, keys, status=1, **STEP_4)
    assert f"{TARGET} does not admit the new public key:" in output
    assert "startup_rejected" not in output
    assert "This is a key in the old format" in output
    before_anything_stopped(calls, output)


def test_a_key_check_that_does_not_answer_refuses(tmp_path):
    """Any exit but 0 or 2 is a failure to ask, never read as an answer."""
    keys = switch(tmp_path)
    calls, output, _ = run_switch(tmp_path, keys, status=1, key_check_rc=125, **STEP_4)
    assert "Could not check the new public key with" in output
    assert "(exit 125)" in output
    before_anything_stopped(calls, output)


def test_an_expired_key_check_is_logged_and_refuses(tmp_path):
    """A check killed at its limit says what, the limit and the time taken."""
    keys = switch(tmp_path)
    calls, output, _ = run_switch(
        tmp_path, keys, status=1, timeout="backup-key-check", **STEP_4
    )
    assert (
        "TIMEOUT: checking the backup public key /run/backup-public-key.pem" in output
    )
    assert "(limit 120s)" in output
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    assert "TIMEOUT: checking the backup public key" in log
    before_anything_stopped(calls, output)


@pytest.mark.parametrize("where", ["inside the root", "outside the root"])
def test_a_backup_data_file_off_its_default_path_is_refused(tmp_path, where):
    """Only the default path is in step 1's set and every retarget's view."""
    elsewhere = (
        tmp_path / "root" / "run" / "backup.pub"
        if where == "inside the root"
        else tmp_path / "elsewhere" / "credential"
    )
    keys = switch(tmp_path, secrets_path=elsewhere)
    calls, output, _ = run_switch(tmp_path, keys, status=1, **STEP_4)
    assert "needs the backup_data key file at its default path" in output
    assert str(keys.credential) in output and str(elsewhere) in output
    assert (
        "stewardship-backup-runbook.md#moving-the-key-file-to-the-default-path"
        in output
    )
    assert (
        "remove backup_data" in output
        and "retarget-image with the current digest" in output
    )
    before_anything_stopped(calls, output)
    # Refused before the image is even pulled.
    assert not any(" pull " in call for call in calls)


def credentials_elsewhere(tmp_path):
    """Render a credentials folder outside the root, the file at its default path."""

    def prepare(root):
        credential = tmp_path / "elsewhere" / "backup_data" / "credential"
        credential.parent.mkdir(parents=True)
        credential.write_text(OLD_KEY)
        document = {
            "deployment": {
                "paths": {"credentials": str(tmp_path / "elsewhere")},
                "secrets": {"backup_data": str(credential)},
            }
        }
        services = root / "config" / "services"
        (services / "backup-worker.yaml").write_text(json.dumps(document))

    return prepare


# Each destination the install could not write, made before the run (from
# the Switch, the test's folder and the runtime root), and the refusal's
# words, in which {file} and {folder} stand for the key file and its folder.
BAD_DESTINATIONS = {
    "a symbolic link as the key file": (
        lambda keys, tmp_path, root: link_aside(keys.credential),
        "{file} is a symbolic link: the new key cannot be installed there",
    ),
    "a folder as the key file": (
        lambda keys, tmp_path, root: (
            keys.credential.unlink() or keys.credential.mkdir()
        ),
        "{file} is not a regular file: the new key cannot be installed there",
    ),
    "a symbolic link as its folder": (
        lambda keys, tmp_path, root: link_aside(keys.credential.parent),
        "The key file's folder {folder} is a symbolic link: the new key",
    ),
    "a missing folder": (
        lambda keys, tmp_path, root: (
            keys.credential.unlink() or keys.credential.parent.rmdir()
        ),
        "The key file's folder {folder} does not exist or is not a directory",
    ),
    "credentials outside the root": (
        lambda keys, tmp_path, root: credentials_elsewhere(tmp_path)(root),
        "needs the credentials folder inside the runtime root",
    ),
}


@pytest.mark.parametrize("case", sorted(BAD_DESTINATIONS))
def test_a_destination_the_install_cannot_write_is_refused_first(tmp_path, case):
    """The install's own checks run before anything stops, not after the migration.

    A key file that is a link or not a file, a folder that is a link or
    missing, and a credentials folder outside the runtime root (which step
    1's checks of the installed file cannot see) would otherwise pass step
    1 and fail only in step 4, after the migration committed, with the
    maintenance page up.
    """
    make, message = BAD_DESTINATIONS[case]
    keys = switch(tmp_path)
    calls, output, _ = run_switch(
        tmp_path,
        keys,
        prepare=lambda root: make(keys, tmp_path, root),
        status=1,
        **STEP_4,
    )
    assert message.format(file=keys.credential, folder=keys.credential.parent) in output
    before_anything_stopped(calls, output)
    assert not any(" pull " in call or "backup-key-check" in call for call in calls)


def owned_by_someone_else(keys):
    """SUDO_UID names another user than the file's owner."""
    return {"SUDO_UID": str(os.getuid() + 1)}


def folder_owned_by_someone_else(keys):
    """A `stat` ahead of the others says another user owns the source's folder.

    The test cannot give a folder away, so this stand-in answers for the
    folder alone with the next user id in place of the owner (the first
    field of the host half's format) and passes every other call on.
    """
    wrap = keys.source.parent.parent / "wrap"
    executable_stub(
        wrap,
        "stat",
        'if [ "${@: -1}" = "$FAKE_OWNED_FOLDER" ]; then '
        'PATH=${PATH#*:} stat "$@" | sed "s/^[0-9]*/$FAKE_FOLDER_OWNER/"; '
        'else PATH=${PATH#*:} exec stat "$@"; fi',
    )
    return {
        "PATH": f"{wrap}:{keys.source.parent.parent / 'bin'}:{os.environ['PATH']}",
        "FAKE_OWNED_FOLDER": str(keys.source.parent),
        "FAKE_FOLDER_OWNER": str(os.getuid() + 1),
    }


def link_aside(path):
    """Move PATH aside and put a symbolic link to it in its place."""
    real = path.with_name("real-" + path.name)
    path.rename(real)
    path.symlink_to(real)


# Each bad hand-off: how to make it (from the Switch), the environment it
# adds (or a function of the Switch that returns it), and the refusal's
# words, in which {source}, {folder}, {me} and {other} stand for the
# source, its folder, the test's user id and the next one.
BAD_SOURCES = {
    "a symbolic link": (lambda keys: link_aside(keys.source), {}, "is a symbolic link"),
    "a folder": (
        lambda keys: keys.source.unlink() or keys.source.mkdir(),
        {},
        "is not a regular file",
    ),
    "a FIFO": (
        lambda keys: keys.source.unlink() or os.mkfifo(keys.source),
        {},
        "is not a regular file",
    ),
    "a file over the limit": (
        lambda keys: keys.source.write_text(NEW_KEY + "A" * 4096),
        {},
        "more than a public key's 4096",
    ),
    "a group-writable file": (
        lambda keys: keys.source.chmod(0o664),
        {},
        "can be written by a group or other users (mode 664)",
    ),
    "an other-writable folder": (
        lambda keys: keys.source.parent.chmod(0o1777),
        {},
        "can be written by a group or other users (mode 1777)",
    ),
    "a group-writable folder": (
        lambda keys: keys.source.parent.chmod(0o770),
        {},
        "never /tmp",
    ),
    "a symbolic link as its folder": (
        lambda keys: link_aside(keys.source.parent),
        {},
        "The new public key's folder {folder} is a symbolic link.",
    ),
    "a folder owned by someone else": (
        lambda keys: None,
        folder_owned_by_someone_else,
        "The new public key's folder {folder} is owned by user {other}, not root",
    ),
    "a file owned by someone else": (
        lambda keys: None,
        owned_by_someone_else,
        "The new public key {source} is owned by user {me}, not root",
    ),
    "a file not owned by root without sudo": (
        lambda keys: None,
        {"SUDO_UID": ""},
        "not root or the operator who ran sudo",
    ),
    "a relative path": (
        lambda keys: None,
        {"STEWARDSHIP_BACKUP_PUBLIC_KEY": "operator/stewardship-backup.pub"},
        "must be an absolute path",
    ),
    "a fingerprint in capitals": (
        lambda keys: None,
        {"STEWARDSHIP_BACKUP_KEY_FINGERPRINT": "0123456789ABCDEF"},
        "16 lowercase hexadecimal digits",
    ),
    "a path without its fingerprint": (
        lambda keys: None,
        {"STEWARDSHIP_BACKUP_KEY_FINGERPRINT": ""},
        "needs both",
    ),
    "a fingerprint without its path": (
        lambda keys: None,
        {"STEWARDSHIP_BACKUP_PUBLIC_KEY": ""},
        "needs both",
    ),
}


@pytest.mark.parametrize("case", sorted(BAD_SOURCES))
def test_an_unsafe_hand_off_is_refused_before_anything_stops(tmp_path, case):
    """Each unsafe source, or bad variable, ends the run while the site is up."""
    make, env, message = BAD_SOURCES[case]
    if "owned" in case and os.getuid() == 0:
        pytest.skip("run as root, the test's own files are root's")
    keys = switch(tmp_path)
    make(keys)
    calls, output, _ = run_switch(
        tmp_path,
        keys,
        status=1,
        env=env(keys) if callable(env) else env,
        **STEP_4,
    )
    assert (
        message.format(
            source=keys.source,
            folder=keys.source.parent,
            me=os.getuid(),
            other=os.getuid() + 1,
        )
        in output
    )
    assert "Nothing was stopped or changed; refusing." in output
    before_anything_stopped(calls, output)
    # Refused on the host before the image is pulled or any key checked.
    assert not any(" pull " in call or "backup-key-check" in call for call in calls)
    assert keys.credential.read_text() == OLD_KEY


def test_a_rollback_refuses_the_variables(tmp_path):
    """A rollback never installs a key."""
    keys = switch(tmp_path)
    calls, output, _ = run_host(
        tmp_path,
        "rollback",
        status=1,
        kept="kept\n",
        prepare=keys.prepare,
        env=keys.env,
        **keys.fake,
    )
    assert "A rollback never installs a backup key" in output
    before_anything_stopped(calls, output)


@pytest.mark.parametrize(
    ("replacement", "message"),
    [
        (NEW_KEY + "A" * 4096, "has 4097 bytes, not 1 to 4096"),
        (OTHER_KEY, f"fingerprint: {fingerprint(OTHER_KEY)} (expected: "),
    ],
)
def test_a_source_changed_after_its_checks_is_caught_by_the_copy(
    tmp_path, replacement, message
):
    """Every deciding check runs on the staged copy, never on the source again.

    A stand-in `head` rewrites the source between its checks and the one
    bounded read: an oversized file stages 4097 bytes and is refused, and
    another key fails the fingerprint.
    """
    keys = switch(tmp_path)
    swap = tmp_path / "swap.pub"
    swap.write_text(replacement)

    def swapping_head(root):
        executable_stub(
            tmp_path / "bin",
            "head",
            'if [ "$1" = -c ]; then cat "$FAKE_KEY_SWAP" >"${@: -1}"; fi; '
            'PATH=${PATH#*:} exec head "$@"',
        )

    calls, output, _ = run_switch(
        tmp_path,
        keys,
        prepare=swapping_head,
        status=1,
        key_swap=str(swap),
        **STEP_4,
    )
    assert message in output
    before_anything_stopped(calls, output)
    assert keys.credential.read_text() == OLD_KEY


# ---------------------------------------------------------------------------
# Failures: what the key file holds afterwards.


@pytest.mark.parametrize(
    ("fake", "says"),
    [
        (dict(backup_fail=True), "restarting the background services"),
        (dict(stop_fail=True), "starting everything again"),
        (dict(retarget_fail=True), "caddy serves the maintenance page"),
        (dict(migrate_fail=True), "caddy serves the maintenance page"),
    ],
)
def test_a_failure_before_the_migration_commits_leaves_the_key_file_alone(
    tmp_path, fake, says
):
    """Before the migration commits, every failure leaves the old file alone.

    Before the retarget the old release runs again (or its services
    start); after it, the maintenance page stays up; in every case no
    credential.next exists and nothing was installed.
    """
    keys = switch(tmp_path)
    calls, output, _ = run_switch(tmp_path, keys, status=1, **STEP_4, **fake)
    assert says in output
    assert keys.credential.read_text() == OLD_KEY
    assert key_folder(keys) == ["credential"]
    assert not any(call.startswith(("install ", "sync ")) for call in calls)


@pytest.mark.parametrize(
    ("fake", "says"),
    [
        (dict(install_fail=True), "Writing"),
        (dict(sync_fail="credential.next"), "Writing"),
        (dict(mv_fail=True), "Renaming"),
    ],
)
def test_a_failed_install_removes_its_next_file_and_keeps_the_old_key(
    tmp_path, fake, says
):
    """Install step 2 or 3 failing removes credential.next; the page stays up."""
    keys = switch(tmp_path)

    def failing_mv(root):
        executable_stub(
            tmp_path / "bin",
            "mv",
            'if [ -n "$FAKE_MV_FAIL" ] && [[ "$*" == *credential.next* ]]; '
            'then exit 1; fi; PATH=${PATH#*:} exec mv "$@"',
        )

    calls, output, _ = run_switch(
        tmp_path, keys, prepare=failing_mv, status=1, **STEP_4, **fake
    )
    assert f"{says} {keys.credential}.next" in output
    assert "it was removed and" in output and "is unchanged" in output
    assert "Repeat the run with the same digest and both STEWARDSHIP_BACKUP_*" in output
    assert "caddy serves the maintenance page" in output
    assert keys.credential.read_text() == OLD_KEY
    assert key_folder(keys) == ["credential"]
    assert not any("database-grants --config" in call for call in calls)
    assert not any("up --detach --wait web" in call for call in calls)


def test_a_failed_folder_flush_says_the_key_is_in_place(tmp_path):
    """After the rename the new key is the file; the repeat installs nothing."""
    keys = switch(tmp_path)
    calls, output, _ = run_switch(
        tmp_path, keys, status=1, sync_fail="backup_data", **STEP_4
    )
    assert f"The new key is {keys.credential} now, but flushing" in output
    assert "caddy serves the maintenance page" in output
    assert keys.credential.read_text() == NEW_KEY
    assert not any("up --detach --wait web" in call for call in calls)


def test_a_path_that_changes_at_the_retarget_refuses_the_install(tmp_path):
    """The install reads the path again and refuses one that is not the default."""
    keys = switch(tmp_path)
    moved = tmp_path / "elsewhere" / "credential"
    calls, output, _ = run_switch(
        tmp_path, keys, status=1, retarget_key_path=str(moved), **STEP_4
    )
    assert f"now names {moved} backup_data file, not the default path" in output
    assert "caddy serves the maintenance page" in output
    assert keys.credential.read_text() == OLD_KEY
    assert not any(call.startswith(("install ", "sync ")) for call in calls)


# ---------------------------------------------------------------------------
# A re-run after the backup key migration committed.


@pytest.mark.parametrize(
    ("kill_at", "fake", "after"),
    [
        ("before writing", dict(install_hang=True), "old"),
        ("after writing credential.next", dict(sync_hang="credential.next"), "next"),
        ("after the rename", dict(sync_hang="backup_data"), "new"),
    ],
)
def test_a_rerun_after_a_kill_in_the_install_finishes_it(
    tmp_path, kill_at, fake, after
):
    """A run killed in the install is repeated: the key is installed first.

    The first run dies (SIGKILL, so no trap runs) at the install step,
    after the backup key migration committed. The repeat finds the documents
    naming the switch release and the migration applied: unless the key is already
    in place, it installs it before step 1's backup (removing a stale
    credential.next). Either way that backup must be sealed to the new key,
    and the closing backup is taken.
    """
    keys = switch(tmp_path)
    # The killed run's work folder is never removed: keep it in tmp_path.
    temporary = tmp_path / "tmp"
    temporary.mkdir()
    run_switch(
        tmp_path,
        keys,
        env={"TMPDIR": str(temporary)},
        status=-signal.SIGKILL,
        interrupt=("hanging ", signal.SIGKILL),
        **STEP_4,
        **fake,
    )
    expected = {
        "old": (OLD_KEY, ["credential"]),
        "next": (OLD_KEY, ["credential", "credential.next"]),
        "new": (NEW_KEY, ["credential"]),
    }[after]
    assert (keys.credential.read_text(), key_folder(keys)) == expected
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        again=True,
        env=keys.env,
        **keys.fake,
        **STEP_4,
    )
    assert "web is not running: repeating a run" in output
    backup = first(calls, "backup-worker")
    new = fingerprint(NEW_KEY)
    if after == "new":
        assert f"{keys.credential} already holds this key; nothing to install" in output
        assert not any(call.startswith(("install ", "sync ")) for call in calls)
        assert not any("_backup_key_openssl" in call for call in calls)
    else:
        query = first(calls, "_backup_key_openssl")
        assert "default_transaction_read_only=on" in calls[query]
        assert query < first(calls, "install -o") < backup
        assert (
            "1. Installing the new backup public key "
            "(the backup key migration is already applied)" in output
        )
        assert ("left by an earlier install" in output) == (after == "next")
    # Either way step 1's backup, the first after the install, is checked
    # for the new key, and the closing backup is taken.
    assert f"the backup is sealed to the new key {new}" in output
    assert "6. Closing backup with the new key" in output
    assert f'"recipient_fingerprint": "{new}"' in calls_output(
        output, "backup_recorded"
    )
    assert keys.credential.read_text() == NEW_KEY
    assert key_folder(keys) == ["credential"]
    assert f"Upgraded to {TARGET} in" in output


def calls_output(output, marker):
    """The output's lines that carry MARKER, joined."""
    return "\n".join(line for line in output.splitlines() if marker in line)


def test_a_rerun_before_the_migration_commits_is_refused(tmp_path):
    """Between the retarget and the migration's commit no re-run can work.

    The documents name the switch release, whose backup refuses the pending
    migration and the old key, so step 1's backup could never be taken: the
    repeat refuses with the ways back and promises no install in step 4.
    The first run's own advice says which re-run works.
    """
    keys = switch(tmp_path)
    _, output, _ = run_switch(tmp_path, keys, status=1, migrate_fail=True, **STEP_4)
    assert "Backup key switch: re-run with the same two" in output
    assert "if not, it refuses and" in output
    before = len((tmp_path / "docker.log").read_text().splitlines())
    _, output, _ = run_host(
        tmp_path, "upgrade", again=True, status=1, env=keys.env, **keys.fake, **STEP_4
    )
    calls = (tmp_path / "docker.log").read_text().splitlines()[before:]
    assert "web is not running: repeating a run" in output
    assert "its backup key migration is not applied" in " ".join(output.split())
    assert "neither this upgrade nor --rollback can go on" in output
    assert "stewardship-deployment-runbook.md#the-backup-key-switch-2548" in output
    assert "The key file was not changed; refusing." in output
    assert "in step 4" not in output
    # The last words point only at the ways back, never at what was refused.
    last = output[output.index("==> Failed before the retarget") :]
    assert "with web already stopped when this run began" in last
    assert WAY_ON in last
    assert "Re-run with the same" not in last and "roll back" not in last
    assert "replaces it" not in output
    # Nothing ran after the question: no backup, migration or install.
    assert any("_backup_key_openssl" in call for call in calls)
    for fragment in ("backup-worker", "-T migration", " upgrade-check ", "install "):
        assert not any(fragment in call for call in calls), fragment
    assert not any(" stop " in call for call in calls)
    assert keys.credential.read_text() == OLD_KEY
    assert key_folder(keys) == ["credential"]


@pytest.mark.parametrize("answer", ["t", "f"])
def test_a_rollback_before_the_migration_commits_names_the_by_hand_steps(
    tmp_path, answer
):
    """In the same window the scripted rollback is refused, saying what works.

    With nothing committed the previous image's check answers t, and step
    1's backup (the switch release's own) refuses; with some of the
    release's migrations committed the check answers f and refuses first.
    Either way the runbook's section is named, the key file and the
    documents are unchanged, and the last words advise neither a re-run nor
    a rollback.
    """
    keys = switch(tmp_path)
    run_switch(tmp_path, keys, status=1, migrate_fail=True, **STEP_4)
    before = len((tmp_path / "docker.log").read_text().splitlines())
    _, output, root = run_host(
        tmp_path,
        "rollback",
        again=True,
        status=1,
        image=CURRENT,
        noop=answer,
        # The other way round from the upgrade: the documents name the
        # switch release, and the target is the release before it.
        running_image=TARGET,
        help_running=KEY_HELP,
        key_file=keys.fake["key_file"],
    )
    calls = (tmp_path / "docker.log").read_text().splitlines()[before:]
    assert "This rolls back the backup key switch (#2548)" in output
    if answer == "t":
        assert "ERROR: backup refused" in output
        assert "The backup did not complete with its off-host copy" in output
        assert "STEWARDSHIP_USERS_" not in output
    else:
        assert "image-only" in output
        assert not any("backup-worker" in call for call in calls)
    last = output[output.index("==> Failed before the retarget") :]
    assert WAY_ON in last
    assert "Re-run with the same" not in last and "or roll back" not in last
    assert not any(" retarget-image --" in call for call in calls)
    compose = json.loads((root / "config" / "services" / "compose.json").read_text())
    assert compose["services"]["web"]["image"] == TARGET
    assert keys.credential.read_text() == OLD_KEY
    assert key_folder(keys) == ["credential"]


def test_a_rollback_between_releases_with_the_key_names_no_switch(tmp_path):
    """A later rollback's refused backup says nothing about the switch."""
    _, output, _ = run_host(
        tmp_path, "rollback", status=1, help=KEY_HELP, backup_unrecorded=True
    )
    assert "The backup did not complete with its off-host copy" in output
    assert "backup key switch" not in output


def test_a_running_switch_release_without_the_migration_is_refused(tmp_path):
    """The same refusal with web up: nothing was stopped or changed."""
    keys = switch(tmp_path)

    def switched(root):
        compose = root / "config" / "services" / "compose.json"
        compose.write_text(json.dumps({"services": {"web": {"image": TARGET}}}))

    calls, output, _ = run_switch(tmp_path, keys, prepare=switched, status=1, **STEP_4)
    assert "migration is not applied: an earlier run stopped" in output
    assert "Nothing was stopped or changed; refusing." in output
    before_anything_stopped(calls, output)
    assert keys.credential.read_text() == OLD_KEY


@pytest.mark.parametrize(
    ("migration", "words"),
    [
        ({"migrate_fail": True}, "ERROR: backup refused or incomplete"),
        ({"install_fail": True}, "ERROR: backup refused: the backup encryption key"),
    ],
)
def test_the_switch_releases_step_1_backup_refuses_before_the_install(
    tmp_path, migration, words
):
    """What the refusal above spares: step 1's own backup refuses either way.

    With a pending migration, and after it commits with the old key still
    installed, the release the documents name takes no backup, so a run
    that reaches step 1's backup is abandoned. (The real release's upgrade
    check also refuses this run, without the two settings, before it; the
    stand-in's check does not.)
    """
    keys = switch(tmp_path)
    run_switch(tmp_path, keys, status=1, **STEP_4, **migration)
    _, output, _ = run_host(
        tmp_path, "upgrade", again=True, status=1, **keys.fake, **STEP_4
    )
    assert words in output
    # The stand-in's words are the real backup's, once that part lands here.
    real = getattr(backup_commands, "KEY_UNUSABLE", None)
    if real is not None and "install_fail" in migration:
        assert real in output
    assert "The backup did not complete with its off-host copy; abandoning" in output
    assert keys.credential.read_text() == OLD_KEY


def test_a_refusal_with_web_already_stopped_does_not_claim_it_stopped_nothing(
    tmp_path,
):
    """A re-run that found the maintenance page up says only the key is unchanged."""
    keys = switch(tmp_path)
    run_switch(tmp_path, keys, status=1, migrate_fail=True, **STEP_4)
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        again=True,
        status=1,
        env={**keys.env, "STEWARDSHIP_BACKUP_KEY_FINGERPRINT": "0123456789abcdef"},
        **keys.fake,
        **STEP_4,
    )
    assert "not the key whose fingerprint was given" in output
    assert "The key file was not changed; refusing." in output
    assert "Nothing was stopped" not in output
    assert "with web already stopped when this run began" in output
    assert keys.credential.read_text() == OLD_KEY


@pytest.mark.parametrize("web", ["running", "stopped"])
def test_a_failure_after_a_step_1_install_says_the_key_stays(tmp_path, web):
    """After the re-run's step-1 install, the failure message names that change.

    The documents name the switch release and the migration is applied, so step 1
    installs the key; the upgrade check's rendering then fails. With web
    still running the failure is before anything stopped, which must not
    say that nothing changed; with web already stopped the resumed run's
    message gains the key's line.
    """
    keys = switch(tmp_path)
    if web == "stopped":
        # A run whose migration failed after the retarget: the maintenance
        # page is up and the documents name the switch release.
        run_switch(tmp_path, keys, status=1, migrate_fail=True, **STEP_4)
        calls, output, _ = run_host(
            tmp_path,
            "upgrade",
            again=True,
            status=1,
            env=keys.env,
            key_migration="t",
            render_fail=True,
            **keys.fake,
            **STEP_4,
        )
    else:

        def switched(root):
            compose = root / "config" / "services" / "compose.json"
            compose.write_text(json.dumps({"services": {"web": {"image": TARGET}}}))

        calls, output, _ = run_switch(
            tmp_path,
            keys,
            prepare=switched,
            status=1,
            key_migration="t",
            render_fail=True,
            **STEP_4,
        )
    assert "Could not render the upgrade check" in output
    assert keys.credential.read_text() == NEW_KEY
    assert "nothing changed" not in output
    if web == "running":
        assert (
            "Failed before anything stopped; only the new backup key was installed "
            "in step 1, and it stays." in output
        )
    else:
        assert "with web already stopped when this run began" in output
        assert (
            "The new backup key was installed in step 1 (the backup key migration "
            "is applied) and stays." in output
        )


def test_an_expired_closing_backup_is_logged_and_fails_the_run(tmp_path):
    """The closing backup runs under a limit; a kill is logged, and web serves on."""
    keys = switch(tmp_path)
    calls, output, _ = run_switch(
        tmp_path, keys, status=1, timeout="-closing-backup --rm", **STEP_4
    )
    assert re.search(
        r"TIMEOUT: the closing backup with the new key killed after \d+s "
        r"\(limit 9675s\)\. Web keeps serving\.",
        output,
    )
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    assert "TIMEOUT: the closing backup with the new key killed" in log
    assert any(re.search(r"^rm --force \S+-closing-backup$", call) for call in calls)
    assert "but the closing backup was not sealed to the new key" in output
    assert keys.credential.read_text() == NEW_KEY


def test_an_unanswered_migration_question_refuses(tmp_path):
    """Anything but t or f from the read-only query refuses the re-run."""
    keys = switch(tmp_path)

    def switched(root):
        compose = root / "config" / "services" / "compose.json"
        compose.write_text(json.dumps({"services": {"web": {"image": TARGET}}}))

    calls, output, _ = run_switch(
        tmp_path,
        keys,
        prepare=switched,
        status=1,
        key_migration='ERROR:  relation "x" does not exist',
        **STEP_4,
    )
    assert (
        "Could not ask the database whether the backup key migration is applied"
        in output
    )
    assert keys.credential.read_text() == OLD_KEY
    assert not any(" stop " in call for call in calls)


def test_the_limit_admits_an_ml_kem_public_key():
    """The host's bounded read takes a whole ML-KEM-1024 PEM, 2,206 bytes or
    2,242 with CR LF (#2548), and no more than the admitted-key limit."""
    assert len(NEW_KEY) == len(OTHER_KEY) == 2206 and NEW_KEY != OTHER_KEY
    assert len(NEW_KEY.replace("\n", "\r\n")) == 2242
    limit = re.findall(r"^key_limit=(\d+)$", HOST.read_text(), re.M)
    assert limit == ["4096"]


def test_the_question_names_the_migration_that_ships_it():
    """The re-run's query matches the Django migration of its frozen file.

    The switch release (#2548's second part) adds the frozen file
    NNNN_backup_key_openssl.sql (its number is assigned when it merges)
    and its Django migration, whose name ends the same way: the host half
    finds it by that suffix, whatever the app's own number. Until that
    release lands neither exists.
    """
    patterns = re.findall(r"name ~ '\^\[0-9\]\{4\}_([a-z_]+)\\\$'", HOST.read_text())
    assert patterns == ["backup_key_openssl"]
    source = ROOT / "src" / "parishkit" / "stewardship"
    frozen = sorted(source.glob("schema/migrations/*_backup_key_openssl.sql"))
    wrappers = sorted(
        source.glob("*/migrations/[0-9][0-9][0-9][0-9]_backup_key_openssl.py")
    )
    assert len(frozen) == len(wrappers) <= 1
    if frozen:
        assert re.fullmatch(r"\d{4}_backup_key_openssl\.sql", frozen[0].name)
        assert frozen[0].name in wrappers[0].read_text()


# ---------------------------------------------------------------------------
# The laptop half.

KEY_ENV = {
    "STEWARDSHIP_BACKUP_PUBLIC_KEY": "/home/operator/stewardship-backup.pub",
    "STEWARDSHIP_BACKUP_KEY_FINGERPRINT": "0123456789abcdef",
}
KEY_PREFIX = (
    "STEWARDSHIP_BACKUP_PUBLIC_KEY=/home/operator/stewardship-backup.pub "
    "STEWARDSHIP_BACKUP_KEY_FINGERPRINT=0123456789abcdef "
)


def test_the_laptop_half_forwards_the_key_variables_in_the_env_prefix(tmp_path):
    """Both values, unquoted (their patterns need none), before the host half."""
    result, calls, _ = run_local(tmp_path, env=KEY_ENV)
    assert result.returncode == 0, result.stderr
    assert f'cat > "$f" && env {KEY_PREFIX}bash "$f" ' in calls[0]
    # Beside the users upgrade's inputs, after them.
    users = {
        "STEWARDSHIP_USERS_OPERATION": "11111111-2222-4333-8444-555555555555",
        "STEWARDSHIP_USERS_OPERATOR": "Op",
        "STEWARDSHIP_USERS_REASON": "Why",
        "STEWARDSHIP_USERS_ADMINISTRATORS": "a@example.test",
    }
    result, calls, _ = run_local(tmp_path / "users", env=KEY_ENV | users)
    assert result.returncode == 0, result.stderr
    assert (
        'cat > "$f" && env '
        "STEWARDSHIP_USERS_OPERATION=11111111-2222-4333-8444-555555555555 "
        "STEWARDSHIP_USERS_OPERATOR=Op STEWARDSHIP_USERS_REASON=Why "
        f'STEWARDSHIP_USERS_ADMINISTRATORS=a@example.test {KEY_PREFIX}bash "$f" '
    ) in calls[0]


def test_the_host_sudo_option_runs_the_host_half_under_sudo(tmp_path):
    """STEWARDSHIP_HOST_SUDO=1 puts `sudo -n` before the env prefix; 0 is default."""
    result, calls, _ = run_local(tmp_path, env={"STEWARDSHIP_HOST_SUDO": "1"})
    assert result.returncode == 0, result.stderr
    assert 'cat > "$f" && sudo -n bash "$f" ' in calls[0]
    result, calls, _ = run_local(
        tmp_path / "key", env={"STEWARDSHIP_HOST_SUDO": "1"} | KEY_ENV
    )
    assert result.returncode == 0, result.stderr
    assert f'cat > "$f" && sudo -n env {KEY_PREFIX}bash "$f" ' in calls[0]
    unset, _, _ = run_local(tmp_path / "unset")
    zero, _, _ = run_local(tmp_path / "zero", env={"STEWARDSHIP_HOST_SUDO": "0"})
    unset_calls = (tmp_path / "unset" / "ssh.calls").read_text()
    assert (tmp_path / "zero" / "ssh.calls").read_text() == unset_calls
    assert "sudo" not in unset_calls


@pytest.mark.parametrize(
    ("args", "env", "message"),
    [
        ((), {"STEWARDSHIP_BACKUP_PUBLIC_KEY": "home/op/k.pub"}, "absolute host path"),
        (
            (),
            {"STEWARDSHIP_BACKUP_PUBLIC_KEY": "/home/op/my key.pub"},
            "absolute host path",
        ),
        (
            (),
            {"STEWARDSHIP_BACKUP_PUBLIC_KEY": "/home/op/k.pub;id"},
            "absolute host path",
        ),
        (
            (),
            {"STEWARDSHIP_BACKUP_PUBLIC_KEY": "/home/$USER/k.pub"},
            "absolute host path",
        ),
        (
            (),
            {"STEWARDSHIP_BACKUP_PUBLIC_KEY": "/home/op/'k'.pub"},
            "absolute host path",
        ),
        (
            (),
            {"STEWARDSHIP_BACKUP_KEY_FINGERPRINT": "0123456789ABCDEF"},
            "16 lowercase",
        ),
        ((), {"STEWARDSHIP_BACKUP_KEY_FINGERPRINT": "0123456789abcde"}, "16 lowercase"),
        (
            (),
            {"STEWARDSHIP_BACKUP_KEY_FINGERPRINT": "0123456789abcdef0"},
            "16 lowercase",
        ),
        ((), {"STEWARDSHIP_BACKUP_KEY_FINGERPRINT": ""}, "needs both"),
        ((), {"STEWARDSHIP_BACKUP_PUBLIC_KEY": ""}, "needs both"),
        (("--rollback",), {}, "A rollback never installs a backup key"),
        ((), {"STEWARDSHIP_HOST_SUDO": "yes"}, "STEWARDSHIP_HOST_SUDO must be 0 or 1"),
    ],
)
def test_the_laptop_half_refuses_bad_key_inputs_before_ssh(
    tmp_path, args, env, message
):
    """A bad path, fingerprint, half a pair, a rollback or a bad sudo choice."""
    result, calls, _ = run_local(tmp_path, *args, env=KEY_ENV | env)
    assert result.returncode == 1
    assert message in result.stderr
    assert calls == []


def test_every_docker_call_of_the_switch_runs_under_a_time_limit(tmp_path):
    """PS-R-012 (#2671): the key checks and the closing backup are limited too."""
    keys = switch(tmp_path)
    calls, output, _ = run_switch(tmp_path, keys, **STEP_4)
    assert "6. Closing backup with the new key" in output
    assert any(call.endswith("-closing-backup --rm -T backup-worker") for call in calls)
    unlimited = tmp_path / "state" / "unlimited"
    assert not unlimited.exists(), unlimited.read_text()


def test_a_signal_during_the_key_check_acts_at_once(tmp_path):
    """PS-R-016 (#2671): the check no longer runs inside $(...).

    A signal there used to act only once the check ended; now its trap runs
    at once and removes the named container.
    """
    keys = switch(tmp_path)
    calls, log = interrupted_run(
        tmp_path,
        signal.SIGINT,
        "INT",
        # Not the container's name, which the kill and removal carry.
        "backup-key-check --public-key",
        "prepare",
        run=lambda path, **kw: run_switch(path, keys, **STEP_4, **kw),
    )
    name = next(c for c in calls if "backup-key-check" in c).split("--name ")[1]
    name = name.split()[0]
    assert f"one-off container {name} killed and removed (SIGINT)" in log
    assert keys.credential.read_text() == OLD_KEY
