"""Every ssh call in the Stewardship operator tools requires a post-quantum key
exchange (#2594).

tools/stewardship-ops/ssh-kex.sh holds the one option list,
``STEWARDSHIP_SSH_OPTIONS``, that offers only hybrid post-quantum key
exchanges, so a connection whose other end supports none of them fails instead
of falling back to a classical one. Like the kill scan in
test_ops_pid_checks.py, the scan here reads the tools' text and runs nothing.
It fails closed: every line of their code that names anything of the ssh
family (``FAMILY``, in any spelling: a variable, an option, a longer word)
must be a call that passes the option list right after the word ssh, or be on
a list, kept by hand, of the lines that only mention one (a message, an rsync
inside the local VM). A new or changed line fails until it is looked at.
Stewardship's Python must not name any of them in a string it uses. Sync's
tools are not Stewardship's and are not scanned.

No test here connects anywhere: a stand-in ssh answers ``ssh -Q kex``, and the
local ssh is only asked the same.
"""

import ast
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from .shell_text import code, shell_files

ROOT = Path(__file__).resolve().parents[2]
OPS = ROOT / "tools" / "stewardship-ops"
KEX_FILE = OPS / "ssh-kex.sh"
# The list, pinned: ML-KEM's hybrid first, then Streamlined NTRU Prime's under
# both of its names. Every name is a hybrid with a post-quantum half.
ML, NTRU, NTRU_OLD = PQ_NAMES = (
    "mlkem768x25519-sha256",
    "sntrup761x25519-sha512",
    "sntrup761x25519-sha512@openssh.com",
)
PQ_KEX = ",".join(PQ_NAMES)
CLASSICAL = ("curve25519-sha256", "diffie-hellman-group14-sha256")
# The options as a recording ssh sees them.
SSH_OPTIONS = f"-o KexAlgorithms={PQ_KEX} -o ControlPath=none"


def ssh_q(*names):
    """The lines that make a stand-in ssh script answer `ssh -Q kex` with the
    names, unrecorded."""
    return (
        'if [ "$*" = "-Q kex" ]; then\n'
        f"    printf '%s\\n' {' '.join(names)}\n    exit 0\nfi\n"
    )


# A current ssh; OpenSSH 8.9 to 9.8; and one without any post-quantum exchange.
SSH_Q = ssh_q(*CLASSICAL, *PQ_NAMES)
SSH_Q_OLD = ssh_q(*CLASSICAL, NTRU_OLD)
SSH_Q_NONE = ssh_q(*CLASSICAL)
SSH_OPTIONS_OLD = f"-o KexAlgorithms={NTRU_OLD} -o ControlPath=none"
NO_PQ = "This machine's ssh knows no post-quantum key exchange"

# Anything that is, starts, configures or replaces an ssh connection, as part
# of any word.
FAMILY = re.compile(
    r"ssh|scp|sftp|rsync|rclone|slogin|(?<![a-z])rsh(?![a-z])|mosh|dbclient|plink"
    r"|unison|ansible|paramiko|limactl|docker_(host|context)"
    r"|\bdocker\s+(-|context\b)"
    r"|kexalgorithms|control(path|master|persist)|proxy(jump|command)",
    re.I,
)
# A routed call: the word ssh (with a path or not), the option list, numeric
# -o options or Lima's configuration at most, and the destination. Nothing
# else fits, such as a -S or -J that would choose another connection (ssh
# takes one after the destination too).
CALL = re.compile(
    r'(?<![\w.$-])ssh "\$\{STEWARDSHIP_SSH_OPTIONS\[@\]\}"'
    r'( -o [A-Za-z]+=\d+)*( -F "\$lima_home/\$vm/ssh\.config")?( --)?'
    r' "(\$host|\$STEWARDSHIP_HOST|lima-\$vm)"(?! -)'
)
# The helpers that hold the calls, and the file of the list.
HELPER = re.compile(
    r"(?<![\w.$-])(ops_ssh|ssh_vm|stewardship_ssh_(setup|failed)|ssh-kex\.sh)(?![\w.-])"
)
# How many calls in each file pass the option list. A file not named has none.
ROUTED = {
    "tools/stewardship-ops/lib.sh": 1,
    "tools/stewardship-upgrade.sh": 2,
    "tools/stewardship-dev-deploy.sh": 2,
    "tools/stewardship-local.sh": 1,
}
DESTINATION = "the ssh destination"
# Every other code line of the family, by file, its routed calls cut out: none
# of them starts ssh. lib.sh's ops_ssh line names its call for the timeout
# record; local-vm.sh's rsyncs copy within the VM; local.sh's limactl calls
# only start, stop and list it, and the VM's image installs its rsync.
MENTIONS = {
    "tools/stewardship-ops/lib.sh": [
        "if [[ $url =~ ^(https://github\\.com/|git@github\\.com:"
        "|ssh://git@github\\.com/)(.+)$ ]]; then",
        f'ops_refuse "Set STEWARDSHIP_HOST to {DESTINATION}"',
        'if [ "$1" = ssh ]; then stewardship_ssh_failed "$status" || true; '
        'ops_docker_failed "$status"; fi',
        'ops_limited "${STEWARDSHIP_REMOTE_SECONDS:-360}" '
        '"ssh to the host ($what)"   "$remote"',
    ],
    "tools/stewardship-ops/pk-restore": [
        "rsync or rclone cron job or timer; database.pgdump and files.tar match",
        "no backup, rsync or rclone cron job or timer; database.pgdump and",
        "} | grep -v '^[[:space:]]*#' | grep -iE 'backup|rsync|rclone' || true",
    ],
    "tools/stewardship-ops/predeploy-check.sh": [
        'ops_refuse "The checks did not run (ssh or psql exited $status; its '
        'error is above), so the deployment is not known to be clear"',
    ],
    "tools/stewardship-ops/send-report.sh": [
        'ops_refuse "The report did not run to its end (ssh or psql exited '
        '$status; its error is above)"',
    ],
    "tools/stewardship-ops/ssh-kex.sh": [
        "STEWARDSHIP_SSH_KEX=(",
        "sntrup761x25519-sha512@openssh.com",
        "STEWARDSHIP_SSH_OPTIONS=(",
        '-o "KexAlgorithms=$(IFS=,; printf \'%s\' "${STEWARDSHIP_SSH_KEX[*]}")"',
        "-o ControlPath=none",
        'known=$(ssh -Q kex </dev/null) || known=""',
        'for name in "${STEWARDSHIP_SSH_KEX[@]}"; do',
        "echo \"This machine's ssh knows no post-quantum key exchange, which these "
        'tools require (#2594); refusing."',
        "echo \"  'ssh -Q kex' must list one of: ${STEWARDSHIP_SSH_KEX[*]}. Upgrade "
        "OpenSSH on this machine to 8.9 or newer; there is no classical fallback "
        '(deployment runbook, \\"Before you start\\")."',
        'STEWARDSHIP_SSH_OPTIONS=(-o "KexAlgorithms=$kex" -o ControlPath=none)',
        'echo "ssh exited 255 (its error is above). If that is '
        "'no matching key exchange method found', the host offers no post-quantum "
        "key exchange, which these tools require (#2594): see the deployment "
        'runbook, \\"Before you start\\"." >&2',
    ],
    "tools/stewardship-dev-deploy.sh": [
        f"host=${{STEWARDSHIP_HOST:?set STEWARDSHIP_HOST to {DESTINATION}}}",
    ],
    "tools/stewardship-local-vm.sh": [
        'rsync -aHAX --delete --numeric-ids "${link[@]+"${link[@]}"}" '
        '"$root/" "$partial/root/"',
        "rsync -aHAX --checksum --inplace --delete --numeric-ids "
        '"${switch_keeps[@]}" "$dir/root/" "$root/"',
        "rsync -aHAX --checksum --inplace --delete --numeric-ids "
        '--exclude=/run/persistent/caddy/ "$dir/root/" "$root/"',
        "rsync -aHAX --checksum --inplace --delete --numeric-ids "
        '"$snapshots/$name/root/" "$root/"',
    ],
    "tools/stewardship-local.sh": [
        'limited 120 "limactl list $vm" limactl list "$vm" '
        "--format '{{.Status}}' 2>/dev/null || true",
        'need limactl "brew install lima"',
        'limited "$vm_limit" "creating the Lima instance $vm" '
        'limactl start --name="$vm" --tty=false "$vm_yaml" ;;',
        '1:start) limited "$vm_limit" "starting the Lima instance $vm" '
        'limactl start "$vm" ;;',
        '1:stop) limited "$vm_limit" "stopping the Lima instance $vm" '
        'limactl stop "$vm" ;;',
        'limited 120 "limactl list $vm" limactl list "$vm" 2>/dev/null '
        "|| echo \"No Lima instance '$vm'.\"",
    ],
    "deploy/stewardship/lima-local.yaml": ["apt-get install -y jq rsync"],
    "tools/stewardship-upgrade.sh": [
        f"host=${{STEWARDSHIP_HOST:?set STEWARDSHIP_HOST to {DESTINATION}}}",
        'echo "Neither timeout nor gtimeout is installed, so the ssh calls '
        'could not be time-limited;" >&2',
        "record_timeout \"TIMEOUT: the $mode's ssh to $host killed after "
        "${elapsed}s (limit ${upgrade_timeout}s); the host half may still be "
        'running, so check its log in /var/log on the host"',
        'record_timeout "TIMEOUT: the pruning ssh to $host killed after '
        '$(( $(date -u +%s) - started ))s (limit ${prune_timeout}s)"',
    ],
}


def tool_files():
    """The Stewardship operator tools' shell text, by repository path: every
    shell file in tools/stewardship-ops and of tools/stewardship-*, with a .sh
    suffix or not, and of scripts/ (Sync's aside), and every file of
    deploy/stewardship."""
    found = {f"tools/stewardship-ops/{n}": t for n, t in shell_files(OPS).items()}
    for name, text in shell_files(ROOT / "tools").items():
        if name.startswith("stewardship"):
            found[f"tools/{name}"] = text
    for directory in sorted((ROOT / "scripts").glob("*/")):
        if directory.is_dir() and directory.name != "parishkit-sync":
            for name, text in shell_files(directory).items():
                found[f"scripts/{directory.name}/{name}"] = text
    for path in sorted((ROOT / "deploy" / "stewardship").rglob("*")):
        if path.is_file():
            found[path.relative_to(ROOT).as_posix()] = path.read_text()
    return found


def scan(text):
    """A file's routed calls, and its other lines that name the family."""
    routed, mentions = 0, []
    for line in code(text):
        rest, calls = CALL.subn(" ", line)
        routed += calls
        if FAMILY.search(HELPER.sub(" ", rest)):
            mentions.append(rest)
    return routed, mentions


def test_the_scan_sees_the_tools():
    """The scan reads the files the calls are in, so an empty scan is real."""
    files = tool_files()
    assert set(ROUTED) | set(MENTIONS) <= set(files)
    assert "tools/stewardship-ops/release.sh" in files
    # A file without a suffix is read by its shebang.
    assert "tools/stewardship-ops/pk-admin" in files


@pytest.mark.parametrize("name", sorted(tool_files()))
def test_every_ssh_call_requires_a_post_quantum_key_exchange(name):
    """Each line of the ssh family is a call through the option list, or a
    known mention that starts nothing."""
    routed, mentions = scan(tool_files()[name])
    assert routed == ROUTED.get(name, 0), name
    assert mentions == MENTIONS.get(name, []), name


OPTION = '"${STEWARDSHIP_SSH_OPTIONS[@]}"'


@pytest.mark.parametrize(
    "bare",
    [
        'ssh "$host" true',
        'tar -czf - . | ssh -o BatchMode=yes "$host" "tar -xzf -"',
        'out=$(ssh "$host" uptime)',
        '/usr/bin/ssh "$host" true',
        'command ssh "$host" true',
        '\\ssh "$host" true',
        '"ssh" "$host" true',
        'scp file "$host:/tmp/"',
        'sftp "$host"',
        'rsync -a -e ssh dir/ "$host:dir/"',
        'rsync -essh dir/ "$host:dir/"',
        '"${limiter[@]}" ssh "$host" true',
        # A variable that holds the command, set or with a default.
        "SSH=ssh",
        "SSH=${SSH:-ssh}",
        "SSH=${SSH:=ssh}",
        '"${STEWARDSHIP_SSH:-ssh}" "$host" true',
        '"${SSH}" "$host" true',
        '"${RSH-ssh}" "$host" true',
        "runner=(ssh -o BatchMode=yes)",
        "alias s=ssh",
        'ssh() { command ssh "$@"; }',
        # git's own ways, and rsync's.
        "git -c core.sshCommand=/x/run fetch",
        "GIT_SSH=/x/run git fetch",
        "export GIT_SSH_COMMAND='/x/run -v'",
        "git clone ssh://git@host/x",
        'RSYNC_RSH=/x/run "$copy" dir/ "$host:dir/"',
        # Programs that start ssh, or stand in for it.
        'ssh-copy-id "$host"',
        "ssh-keyscan host",
        'sshpass -e "$command" "$host"',
        f'autossh {OPTION} "$host" true',
        'sshfs "$host:/" mnt',
        'mosh "$host"',
        'rclone copy dir "$remote:"',
        'limactl shell "$vm" true',
        'limactl copy file "$vm:/tmp/"',
        "docker context use other",
        "docker --context other ps",
        'docker -H "$url" ps',
        'DOCKER_HOST="$url" docker ps',
        "DOCKER_CONTEXT=other docker ps",
        # The option list changed, given elsewhere, or overridden.
        "STEWARDSHIP_SSH_OPTIONS=()",
        "STEWARDSHIP_SSH_OPTIONS+=(-v)",
        "unset STEWARDSHIP_SSH_OPTIONS",
        "STEWARDSHIP_SSH_KEX=(curve25519-sha256)",
        f'ssh -S /x/socket {OPTION} "$host" true',
        f'ssh {OPTION} -S /x/socket "$host" true',
        f'ssh {OPTION} -J jump "$host" true',
        f'ssh {OPTION} "$host" -S /x/socket true',
        f'ssh {OPTION} -o ControlPath=/x "$host" true',
        f'ssh {OPTION} -F /x/config "$host" true',
        'ssh "${STEWARDSHIP_SSH_OPTIONS[*]}" "$host" true',
        "run -o KexAlgorithms=curve25519-sha256",
        "run -o ProxyCommand=x",
    ],
)
def test_the_scan_catches_a_call_that_bypasses_the_option(bare):
    """Each way around the option list that a line could take is found."""
    assert scan(bare) == (0, [bare])


def test_the_scan_accepts_a_routed_call():
    """A routed call, a helper's name and a comment are not reported."""
    assert scan(f'ssh {OPTION} "$host" true') == (1, [])
    assert scan(f'x=$(ssh {OPTION} "$host" true) || f "$?"') == (1, [])
    assert scan(f'ssh \\\n    {OPTION} \\\n    "$host" true') == (1, [])
    assert scan(f'ssh {OPTION} -o ConnectTimeout=15 -- "$host" x') == (1, [])
    assert scan('ops_ssh true; ssh_vm true; stewardship_ssh_failed "$?"') == (0, [])
    assert scan('# ssh "$host" true') == (0, [])
    # What starts a routed call, or a second, bare call on its line, is.
    assert scan(f'sshpass -e ssh {OPTION} "$host" a') == (1, ["sshpass -e   a"])
    line = f'ssh {OPTION} "$host" a; ssh "$host" b'
    assert scan(line) == (1, ['  a; ssh "$host" b'])


def python_files():
    """Stewardship's Python: the package (Sync's and Statements' aside),
    tools/, its ops directory, and the scripts (Sync's aside), by shebang or
    suffix. Statements, a desktop app, runs no ssh (#3413). The shared host
    tools (parishkit.hosttools) are scanned: Stewardship's updater runs them
    on its host, and only the strings ``HOST_TOOLS_MENTIONS`` lists are
    exempt."""
    package = ROOT / "src" / "parishkit"
    paths = [
        p
        for p in package.rglob("*.py")
        if p.relative_to(package).parts[0] not in ("sync", "statements")
    ]
    paths += sorted((ROOT / "tools").glob("*.py"))
    for directory in [OPS, *sorted((ROOT / "scripts").glob("*/"))]:
        if directory.is_dir() and directory.name != "parishkit-sync":
            paths += [
                p
                for p in sorted(directory.iterdir())
                if p.suffix == ".py"
                or p.is_file()
                and re.match(rb"#!.*python", p.read_bytes())
            ]
    return paths


def python_mentions(text):
    """The line and text of each string a Python file uses (a docstring is
    not used), and each module it imports, that names the ssh family."""
    tree = ast.parse(text)
    docstrings = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    found = []
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Constant) and id(node) not in docstrings:
            value = node.value
            if isinstance(value, bytes):
                value = value.decode("latin-1")
            names = [value] if isinstance(value, str) else []
        elif isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        found += [(node.lineno, name) for name in names if FAMILY.search(name)]
    return found


def test_stewardship_python_starts_no_ssh():
    """No Stewardship Python names the ssh family in a string it uses or an
    import: it has no ssh calls, so none can bypass the option list."""
    paths = python_files()
    assert OPS / "release_evidence.py" in paths
    assert ROOT / "tools" / "stewardship-preflight.py" in paths
    assert ROOT / "src" / "parishkit" / "hosttools" / "platforms.py" in paths
    found = {
        path.relative_to(ROOT).as_posix(): python_mentions(path.read_text())
        for path in paths
    }
    # backup_sealing.py only parses the key type of a public-key line with a
    # regular expression (the one-time backup key switch); it runs no ssh.
    # Exempt exactly that one string, so any other ssh mention still fails.
    key_type_regex = r"(ssh-[a-z0-9-]+|ecdsa-sha2-[a-z0-9-]+|sk-[a-z0-9@.-]+) "
    found["src/parishkit/stewardship/backup_sealing.py"] = [
        hit
        for hit in found["src/parishkit/stewardship/backup_sealing.py"]
        if hit[1] != key_type_regex
    ]
    # quality_sharding.py names this test as a timing-hint key (#2739); a
    # test name runs nothing. Exempt exactly that string.
    found["src/parishkit/stewardship/quality_sharding.py"] = [
        hit
        for hit in found["src/parishkit/stewardship/quality_sharding.py"]
        if hit[1] != "test_stewardship_python_starts_no_ssh"
    ]
    for name, exempt in HOST_TOOLS_MENTIONS.items():
        # Each exempt string is still there, so the list cannot outlive it.
        assert exempt <= {text for _, text in found[name]}, name
        found[name] = [hit for hit in found[name] if hit[1] not in exempt]
    assert {name: lines for name, lines in found.items() if lines} == {}


# The shared host tools' platform check (HT-R-004, #3527) asks the host's own
# OpenSSH which key exchanges it offers (``ssh -Q kex``, ``sshd -T``) and
# connects nowhere by ssh. Exempt exactly its strings: the two programs'
# paths, the pinned names and its own words. Any other ssh mention in the
# shared host tools still fails, so a call that bypasses the option list
# cannot slip in beside them.
DOCKER_KEY = ROOT / "src/parishkit/stewardship/host/docker_key.py"
HOST_TOOLS_MENTIONS = {
    "src/parishkit/hosttools/layout.py": {
        "/usr/bin/ssh",
        "/usr/sbin/sshd",
        "/run/sshd",
    },
    "src/parishkit/hosttools/platforms.py": {
        NTRU_OLD,
        "kexalgorithms",
        "ssh -Q kex",
        "sshd -T",
        "Post-quantum SSH",
        "ssh and sshd offer one",
        "the openssh-client and openssh-server packages",
        "sudo systemctl start ssh",
        # The RHEL family's and Ubuntu 26.04's words for the same steps
        # (#3611): advice printed to a person, never run.
        "the openssh-clients and openssh-server packages",
        "sudo systemctl start sshd",
        "its host Python (3.13 or newer) and OpenSSH (10.x)",
        ", booted with systemd, with SELinux not enforcing, and with an "
        "OpenSSH that offers a post-quantum key exchange",
        " If OpenSSH is installed but the server cannot say (as when ",
        ", which the SSH service makes when it starts, is missing), start "
        "the SSH server (",
        ". ParishKit requires a host whose OpenSSH offers a post-quantum key "
        "exchange, so sessions recorded today stay private against a future "
        "quantum computer. Install OpenSSH 8.9 or newer (",
        "), and keep one of those names in the server's KexAlgorithms.",
    },
    # Stewardship's installer looks at the SSH connections to the server, so
    # that Docker's networks do not cut them off (#3662): a process name that
    # it compares, and words printed to a person. It starts no ssh.
    "src/parishkit/stewardship/host/install_host.py": {
        "sshd",
        "listing the SSH connections to this server",
        "An SSH connection to this server comes from ",
        "It may be SSH, by which you reach this server.",
        "Do not just stop it. Give SSH another port, try that in a second window "
        "before you close this one, and run the installer again. Or use another "
        "server, ",
    },
    # Advice printed to a person, and Docker's public signing key, whose
    # base64 text holds "scp" by chance (#3665).
    "src/parishkit/stewardship/host/install_docker.py": {
        "root's docker command asks a rootless Docker, one that an ordinary user "
        "runs, which Stewardship cannot use. Have it ask the server's own: sudo "
        "docker context use default",
    },
    "src/parishkit/stewardship/host/docker_key.py": {
        ast.parse(DOCKER_KEY.read_text()).body[1].value.value
    },
}


@pytest.mark.parametrize(
    "bare",
    [
        'run(["ssh", host])',
        'run(["/usr/bin/ssh", host])',
        'run(["sh", "-c", "tar -cf - . | ssh host tar -xf -"])',
        'run(f"scp {name} {host}:")',
        'run([b"rsync", a])',
        'env["GIT_SSH_COMMAND"] = x',
        "import paramiko",
        "from asyncssh import connect",
    ],
)
def test_the_python_scan_catches_a_call(bare):
    """A full path, a shell string, bytes, an f-string and a library count."""
    assert len(python_mentions(bare)) == 1


def test_the_python_scan_passes_docstrings():
    """A docstring that says ssh starts nothing."""
    assert python_mentions('"""Reach the host by ssh."""\nx = "other"\n') == []


def test_the_option_list_offers_only_post_quantum_key_exchanges():
    """ssh-kex.sh defines the pinned names, hybrids with a post-quantum half
    (no "+", "-" or "^" prefix, which would keep OpenSSH's classical ones)."""
    found = re.findall(
        r"^STEWARDSHIP_SSH_KEX=\((.*?)\)$", KEX_FILE.read_text(), re.M | re.S
    )
    assert [tuple(x.split()) for x in found] == [PQ_NAMES]
    for name in PQ_NAMES:
        assert re.fullmatch(
            r"(mlkem768|sntrup761)x25519-sha(256|512)(@openssh\.com)?", name
        )


def test_the_host_tools_require_the_same_post_quantum_list():
    """The shared host tools' platform check (HT-R-004) counts the same names
    as the operator tools: read from its source, never imported (only the host
    packages import it)."""
    source = ROOT / "src" / "parishkit" / "hosttools" / "platforms.py"
    found = [
        ast.literal_eval(node.value)
        for node in ast.parse(source.read_text()).body
        if isinstance(node, ast.Assign)
        and [target.id for target in node.targets if isinstance(target, ast.Name)]
        == ["KEX"]
    ]
    assert found == [PQ_NAMES]


def test_every_tool_that_calls_ssh_loads_and_sets_up_the_option_list():
    """lib.sh and each tools/stewardship-*.sh with a routed call source
    ssh-kex.sh and call stewardship_ssh_setup; lib.sh does in
    ops_require_host, which each ops script calls before its first call."""
    for name in ROUTED:
        text = (ROOT / name).read_text()
        assert re.search(r'^\s*\. ".*/ssh-kex\.sh"$', text, re.M), name
        assert re.search(r"^\s*stewardship_ssh_setup( \|\| .*)?$", text, re.M), name
    require = re.search(
        r"^ops_require_host\(\) \{\n.*?^\}", (OPS / "lib.sh").read_text(), re.M | re.S
    )
    assert "stewardship_ssh_setup || exit 1\n" in require.group()
    callers = []
    for name, text in shell_files(OPS).items():
        lines = code(text)
        first = [n for n, x in enumerate(lines) if re.search(r"\bops_(ssh|psql)\b", x)]
        if first and name != "lib.sh":
            assert "ops_require_host" in lines[: first[0]], name
            callers.append(name)
    assert callers == ["predeploy-check.sh", "send-monitor.sh", "send-report.sh"]


def test_the_local_ssh_knows_the_names():
    """Every name is one OpenSSH knows; this asks the local ssh, connecting
    nowhere. One older than 9.9 (as on CI's runners) knows only the
    @openssh.com name, which 8.9 first offered by default."""
    if shutil.which("ssh") is None:
        pytest.skip("ssh is not installed")
    result = subprocess.run(
        ["ssh", "-Q", "kex"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    known = set(result.stdout.split())
    assert NTRU_OLD in known
    if ML in known:
        assert set(PQ_NAMES) <= known


def run_setup(known, status=0, setup="stewardship_ssh_setup"):
    """Source ssh-kex.sh under set -e, as the tools do, with a stand-in ssh
    that knows the `known` names; run `setup` and print the options."""
    script = f"""set -euo pipefail
ssh() {{
    [ "$*" = "-Q kex" ] || return 99
    printf '%s\\n' {" ".join(known)}
    return {status}
}}
. "{KEX_FILE}"
{setup}
printf '%s\\n' "${{STEWARDSHIP_SSH_OPTIONS[@]}}"
"""
    return subprocess.run(
        ["bash", "-s"], input=script, capture_output=True, text=True, timeout=30
    )


@pytest.mark.parametrize(
    ("known", "offered"),
    [
        # OpenSSH 8.9 to 9.8, which would refuse the whole list.
        ([*CLASSICAL, NTRU_OLD], NTRU_OLD),
        # 9.9 and newer; the order is the list's, not ssh's.
        ([NTRU, *CLASSICAL, NTRU_OLD, ML], PQ_KEX),
        # Names match whole: the longer name is not the shorter one.
        ([NTRU_OLD, ML], f"{ML},{NTRU_OLD}"),
        ([NTRU], NTRU),
    ],
)
def test_only_the_names_this_ssh_knows_are_offered(known, offered):
    """The list is the pinned names filtered by `ssh -Q kex`."""
    result = run_setup(known)
    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout.splitlines() == [
        "-o",
        f"KexAlgorithms={offered}",
        "-o",
        "ControlPath=none",
    ]


@pytest.mark.parametrize(
    ("known", "status"),
    [(CLASSICAL, 0), ([], 0), (PQ_NAMES, 1), ([f"x{NTRU_OLD}", f"{ML}x"], 0)],
    ids=["none known", "empty answer", "failed query", "other names"],
)
def test_an_ssh_without_a_post_quantum_exchange_is_refused(known, status):
    """No name left, or no answer, stops the tool with a message; a caller
    that ignored it would still offer only post-quantum names."""
    result = run_setup(known, status)
    assert (result.returncode, result.stdout) == (1, "")
    assert NO_PQ in result.stderr
    assert "refusing" in result.stderr
    assert "8.9 or newer" in result.stderr
    result = run_setup(known, status, setup="stewardship_ssh_setup || true")
    assert result.stdout.splitlines()[1] == f"KexAlgorithms={PQ_KEX}"


def test_a_forgotten_setup_fails_closed():
    """Before the setup the options hold every name, never none."""
    result = run_setup([], setup=":")
    assert result.stdout.splitlines() == SSH_OPTIONS.split()


def run_failed(status):
    """Source ssh-kex.sh and run stewardship_ssh_failed with `status`."""
    script = f'. "{KEX_FILE}"\nstewardship_ssh_failed {status}\n'
    return subprocess.run(
        ["bash", "-s"], input=script, capture_output=True, text=True, timeout=30
    )


def test_a_failed_connection_is_explained():
    """Status 255 (ssh's own failure) names the key exchange error and where
    the fix is, in one line; the status is kept."""
    result = run_failed(255)
    assert result.returncode == 255
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    assert "'no matching key exchange method found'" in result.stderr
    assert "post-quantum key exchange, which these tools require" in result.stderr


@pytest.mark.parametrize("status", [0, 1, 3, 124])
def test_other_statuses_pass_through_silently(status):
    """Any other status (a remote command's own, a timeout's) is not about
    the key exchange: nothing is printed and the status is kept."""
    result = run_failed(status)
    assert (result.returncode, result.stdout, result.stderr) == (status, "", "")
