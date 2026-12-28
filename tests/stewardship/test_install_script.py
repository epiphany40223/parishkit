"""The script behind ``curl … | sudo bash`` (host-tooling spec, HT-R-008, #3215).

Each test runs the script that release.yml's own command stamps, with nothing
of the real machine in reach: its ``PATH`` holds stand-ins alone, and every
path and value that names something real (``REPLACED``) is replaced by one of
the test's, each exactly where the script has it, or the test fails. So no
test can download anything, start a real installer or need root, and the
script signals nothing (``test_it_has_no_kill_path``). The whole script on a
real server is the "Stewardship install" workflow's.
"""

import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RELEASE = "1.51.0"
TOOL = "parishkit-stewardship-install"
PYZ = f"{TOOL}-{RELEASE}.pyz"
BUNDLE = f"{PYZ}.sigstore.json"
URL = f"https://github.com/epiphany40223/parishkit/releases/download/stewardship-v{RELEASE}"
SIGNER = "https://github.com/epiphany40223/parishkit/.github/workflows/release.yml"
UBUNTU = 'NAME="Ubuntu"\nVERSION_ID="24.04"\nID=ubuntu\nID_LIKE=debian\n'
BASH = shutil.which("bash")
# The only programs it may start (HT-R-008), and what it ends with.
NAMED = ("uname", "curl", "sha256sum", "mktemp", "chmod", "rm")

# Every stand-in is this one program, under each name. It records how it was
# called, then does what the real one would, inside the test's folder alone.
# ``world.json`` beside it says how this server differs.
STAND_IN = """\
#!PYTHON -IS
import hashlib, json, os, shutil, sys, time
from pathlib import Path
here, name, given = Path(HERE), Path(sys.argv[0]).name, sys.argv[1:]
world = json.loads((here / "world.json").read_text())
note = {"name": name, "given": given, "env": dict(os.environ)}
# The script's own few lines for the terminal, which start this again.
if name == "python3" and given[0] == "-ISc":
    os.execv(sys.executable, [sys.executable, *given])
if name == "python3" and os.isatty(0):
    # In the background a read would stop it.
    note["foreground"] = os.tcgetpgrp(0) == os.getpgrp()
    note["stdin"] = sys.stdin.readline() if note["foreground"] else None
else:
    note["stdin"] = sys.stdin.read()
if name == "python3":
    note["beside"] = sorted(p.name for p in Path(given[1]).parent.iterdir())
    note["installer"] = Path(given[1]).read_text()
    note["umask"] = os.umask(0)
with open(here / "calls", "a") as calls:
    calls.write(json.dumps(note) + "\\n")
if name in world["slow"]:
    (here / "slow").touch()
    time.sleep(3)
if name in world["fails"]:
    print(f"{name} says no", file=sys.stderr)
    sys.exit(7)
if name == "uname":
    print(world["machine"])
elif name == "mktemp":
    made = given[1].replace("XXXXXXXXXX", "0123456789")
    os.mkdir(made, 0o700)
    print(made)
elif name == "curl":
    url = given[-1]
    if url in world["missing"]:
        print("curl: (22) 404", file=sys.stderr)
        sys.exit(22)
    served = here / "served" / url.rsplit("/", 1)[1]
    shutil.copyfile(served, given[given.index("--output") + 1])
elif name == "sha256sum":
    print(hashlib.sha256(Path(given[0]).read_bytes()).hexdigest() + "  " + given[0])
elif name == "chmod":
    assert Path(given[1]).is_relative_to(here)
    os.chmod(given[1], int(given[0], 8))
elif name == "rm":
    for path in map(Path, given[2:]):
        assert path.is_relative_to(here / "root") and path != here / "root"
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
elif name == "cosign":
    os.mkdir(os.environ["HOME"] + "/.sigstore")
elif name == "python3":
    sys.exit(world["ends"])
"""


@pytest.fixture(scope="module")
def script(tmp_path_factory):
    """The script as release.yml makes it, for an installer of the test's."""
    folder = tmp_path_factory.mktemp("stamped")
    (folder / "built").write_text("the installer")
    subprocess.run(
        [sys.executable, "-B", "-m", "parishkit.stewardship.host.bootstrap"]
        + ["--release", RELEASE, "--installer", str(folder / "built")]
        + ["--out", str(folder / "made")],
        env={"PYTHONPATH": str(ROOT / "src")},
        check=True,
        timeout=60,
    )
    return (folder / "made").read_text()


class Server:
    """A made-up server in a folder, with the script changed to live there.
    Its terminal is a file, or with ``terminal`` the test's own."""

    def __init__(self, folder, script, terminal=False):
        self.folder = folder
        self.bin = folder / "bin"
        for name in ("bin", "root", "served"):
            (folder / name).mkdir()
        stand_in = STAND_IN.replace("PYTHON", sys.executable)
        stand_in = stand_in.replace("HERE", repr(str(folder)))
        for name in (*NAMED, "python3"):
            self.program(self.bin / name, stand_in)
        # cosign comes by curl, so it is one of the served files.
        (folder / "served/cosign-linux-amd64").write_text(stand_in)
        (folder / "served" / PYZ).write_text("the installer")
        (folder / "served" / BUNDLE).write_text("the bundle")
        (folder / "os-release").write_text(UBUNTU)
        (folder / "tty").write_text("typed\n")
        self.world = {"machine": "x86_64", "ends": 0}
        self.world |= {"fails": [], "missing": [], "slow": []}
        cosign = hashlib.sha256(stand_in.encode()).hexdigest()
        pin = re.search(r"cosign_sha256='([0-9a-f]{64})'", script)[1]
        replaced = {
            "PATH=/usr/sbin:/usr/bin:/sbin:/bin": (1, f"PATH={self.bin}"),
            "</etc/os-release": (1, f"<{folder}/os-release"),
            "-r /etc/os-release": (1, f"-r {folder}/os-release"),
            "/usr/bin/python3": (7, f"{self.bin}/python3"),
            '"/root/': (2, f'"{folder}/root/'),
            "/dev/tty": (2, "/dev/tty" if terminal else f"{folder}/tty"),
            '"$EUID"': (1, '"0"'),
            pin: (1, cosign),
        }
        for real, (times, made_up) in replaced.items():
            assert script.count(real) == times, real
            script = script.replace(real, made_up)
        self.script = script

    @staticmethod
    def program(path, text):
        """Write a program."""
        path.write_text(text)
        path.chmod(0o755)

    def ready(self):
        """Tell the stand-ins how this server differs."""
        (self.folder / "world.json").write_text(json.dumps(self.world))

    def run(self, *given, text=None, shell=BASH, **env):
        """Pipe the script, or ``text``, into the shell as the one command
        does; the result."""
        self.ready()
        # The script sets its own umask, whatever it is given.
        return subprocess.run(
            [shell, "-s", "--", *given],
            umask=0o077,
            input=self.script if text is None else text,
            env=env,
            cwd=self.folder,
            capture_output=True,
            text=True,
            timeout=60,
        )

    @property
    def calls(self):
        """Each stand-in's call, in order."""
        path = self.folder / "calls"
        lines = path.read_text().splitlines() if path.exists() else []
        return [json.loads(line) for line in lines]

    @property
    def names(self):
        """The names of the programs that ran, in order."""
        return [call["name"] for call in self.calls]

    @property
    def left(self):
        """What is left in root's folder."""
        return sorted(path.name for path in (self.folder / "root").iterdir())


@pytest.fixture
def server(tmp_path, script):
    """A server that the script accepts."""
    return Server(tmp_path, script)


def refused(server, result, *words):
    """It refused, saying ``words``, ran no installer and left nothing."""
    assert result.returncode == 1, result.stdout + result.stderr
    for each in (*words, "Nothing was changed on this server."):
        assert each in result.stderr
    assert "python3" not in server.names
    assert server.left == []


def test_it_checks_everything_and_then_starts_the_installer(server):
    """In HT-R-008's order: nothing is downloaded before the server is
    checked, and cosign runs only once it is the pinned one. The installer is
    then given the arguments, the terminal and an environment of the script's
    own, and finds nothing of the checks beside it."""
    result = server.run("--answers", "/a b", "--yes", HOSTILE="1", https_proxy="x")
    assert result.returncode == 0, result.stdout + result.stderr
    assert server.names == [
        *("uname", "mktemp", "curl", "sha256sum", "curl", "curl", "sha256sum"),
        *("chmod", "cosign", "rm", "python3"),
    ]
    made = str(server.folder / "root" / f"{TOOL}.0123456789")
    *before, last = server.calls
    assert last["given"] == [
        *("-IS", f"{made}/{PYZ}", "--answers", "/a b", "--yes"),
    ]
    assert (last["stdin"], last["installer"]) == ("typed\n", "the installer")
    assert last["beside"] == [PYZ]
    assert last["umask"] == 0o022
    # The installer starts its own file again, so that stays; it says where.
    assert server.left == [f"{TOOL}.0123456789"]
    assert f"{made}/{PYZ}" in result.stdout
    # No program reads what is left of the script, or the terminal.
    assert {call["stdin"] for call in before} == {""}
    for call in server.calls:
        shell = {"PWD", "OLDPWD", "SHLVL", "_", "__CF_USER_TEXT_ENCODING"}
        more = {"HOME"} if call["name"] == "cosign" else set()
        assert set(call["env"]) - shell == {"PATH", "LC_ALL"} | more
    cosign = "https://github.com/sigstore/cosign/releases/download/v3.1.6"
    assert [call["given"] for call in server.calls if call["name"] == "curl"] == [
        [
            *("-q", "--noproxy", "*", "--proto", "=https", "--proto-redir", "=https"),
            *("--tlsv1.2", "--globoff", "--location", "--max-redirs", "5"),
            *("--connect-timeout", "10", "--max-time", "900"),
            *("--max-filesize", str(most), "--fail", "--silent", "--show-error"),
            *("--output", f"{made}/{file}", url),
        ]
        for url, file, most in (
            (f"{URL}/{PYZ}", PYZ, 16 * 1024 * 1024),
            (f"{URL}/{BUNDLE}", BUNDLE, 16 * 1024 * 1024),
            (f"{cosign}/cosign-linux-amd64", "cosign", 256 * 1024 * 1024),
        )
    ]
    (cosign,) = [call for call in server.calls if call["name"] == "cosign"]
    assert cosign["env"]["HOME"] == made
    assert cosign["given"] == [
        *("verify-blob-attestation", "--timeout", "5m"),
        *("--bundle", f"{made}/{BUNDLE}"),
        *("--type", "https://slsa.dev/provenance/v1"),
        *("--certificate-identity", f"{SIGNER}@refs/tags/stewardship-v{RELEASE}"),
        "--certificate-oidc-issuer",
        "https://token.actions.githubusercontent.com",
        f"{made}/{PYZ}",
    ]


@pytest.mark.parametrize("ends", [0, 1, 64])
def test_the_check_of_the_server_leaves_nothing(server, ends):
    """``--check-host`` changes nothing (HT-R-036), so the installer's file
    goes too, and its answer is the script's."""
    server.world["ends"] = ends
    result = server.run("--check-host")
    assert result.returncode == ends, result.stderr
    assert server.names[-2:] == ["python3", "rm"]
    assert server.calls[-2]["given"][2:] == ["--check-host"]
    assert server.left == []


def test_a_function_of_the_callers_is_never_run(server):
    """bash passes exported functions on; none may stand in for a program."""
    names = ("curl", "sha256sum", "uname", "rm")
    given = {f"BASH_FUNC_{name}%%": "() { touch ran; }" for name in names}
    result = server.run("--yes", **given)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (server.folder / "ran").exists()
    assert set(names) <= set(server.names)


def test_the_installers_status_is_the_scripts(server):
    server.world["ends"] = 3
    assert server.run().returncode == 3
    assert server.calls[-1]["given"][2:] == []


def test_without_a_terminal_the_installer_decides(server):
    """It goes on only if it need ask nothing, so its standard input is empty."""
    (server.folder / "tty").unlink()
    result = server.run("--yes")
    assert result.returncode == 0
    assert result.stderr == ""
    assert server.calls[-1]["stdin"] == ""


def test_it_runs_from_a_file_too(server):
    """The cautious path: checked elsewhere, then run from the file."""
    path = server.folder / "script.sh"
    path.write_text(server.script)
    server.ready()
    result = subprocess.run(
        [BASH, str(path), "--yes"], env={}, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert server.calls[-1]["given"][2:] == ["--yes"]


# Refusals before anything is downloaded.


def test_only_root_may_run_it(server):
    server.script = server.script.replace('[ "0" -ne 0 ]', '[ "501" -ne 0 ]')
    refused(server, server.run(), "must run as root", "sudo")
    assert server.names == []


def test_another_shell_is_told_to_use_bash(server):
    """``| sudo sh`` gets words, not a syntax error (Ubuntu's sh is dash)."""
    result = server.run(shell=shutil.which("dash"))
    refused(server, result, "needs bash", "sudo bash")
    assert result.stderr.count("\n") == 1
    assert server.names == []


@pytest.mark.parametrize("machine", ["aarch64", "i686", "x86_64 x", "", "x86_64:*"])
def test_another_processor_is_refused(server, machine):
    server.world["machine"] = machine
    refused(server, server.run(), "processor is", "Supported: Ubuntu 24.04")
    assert server.names == ["uname"]


def test_an_unknown_processor_is_refused(server):
    server.world["fails"] = ["uname"]
    refused(server, server.run(), "of an unknown kind")
    assert server.names == ["uname"]


@pytest.mark.parametrize(
    ("text", "found"),
    [
        (UBUNTU.replace("24.04", "22.04"), "ubuntu 22.04"),
        (UBUNTU.replace("24.04", "24.04.1"), "ubuntu 24.04.1"),
        (UBUNTU.replace("24.04", "24.0"), "ubuntu 24.0"),
        # Never by ID_LIKE.
        ("ID=mint\nID_LIKE=ubuntu\nVERSION_ID=24.04\n", "mint 24.04"),
        # The last line of a name counts, as in the shell it is written for.
        (UBUNTU + "ID=other\n", "other 24.04"),
        ("ID=ubuntu\n", "ubuntu (no version)"),
        ("", "an unknown system (no version)"),
        # Read, never run, and shown only if it is plain.
        ('ID="$(touch ran)"\nVERSION_ID=24.04\n', "an unknown system 24.04"),
        ("ID=ubuntu\nVERSION_ID=\x1b[31m\n", "ubuntu (no version)"),
        ("ID=ubuntu:24.04:x86_64 \nVERSION_ID=1\n", "an unknown system 1"),
        (None, "an unknown system (no version)"),
    ],
)
def test_another_system_is_refused(server, text, found):
    path = server.folder / "os-release"
    path.unlink() if text is None else path.write_text(text)
    result = server.run()
    refused(server, result, f"This server runs {found} ", "Supported: Ubuntu 24.04")
    assert server.names == ["uname"]
    assert not (server.folder / "ran").exists()


@pytest.mark.parametrize(
    "text",
    ["ID='ubuntu'\nVERSION_ID='24.04'\n", 'VERSION_ID=24.04\nID="ubuntu"'],
)
def test_the_system_may_be_written_in_any_form(server, text):
    """os-release(5)'s quotes, and a last line without its end."""
    (server.folder / "os-release").write_text(text)
    assert server.run().returncode == 0


@pytest.mark.parametrize(
    ("gone", "lacks", "packages"),
    [
        (["curl"], " curl", " curl"),
        (["sha256sum"], " sha256sum", " coreutils"),
        (["mktemp", "rm", "chmod"], " mktemp chmod rm", " coreutils"),
        (["python3"], "/python3", " python3"),
        (["curl", "mktemp", "python3"], " curl mktemp ", " curl coreutils python3"),
    ],
)
def test_a_missing_program_is_named_with_its_package(server, gone, lacks, packages):
    for name in gone:
        (server.bin / name).unlink()
    result = server.run()
    refused(server, result, "lacks these programs", lacks, f"manager:{packages}. Then")
    assert server.names == ["uname"]


def test_no_folder_no_download(server):
    server.world["fails"] = ["mktemp"]
    refused(server, server.run(), "No folder could be made", "mktemp says no")
    assert server.names == ["uname", "mktemp"]


# Refusals of what was downloaded.


@pytest.mark.parametrize(
    ("url", "what", "ran"),
    [
        (f"{URL}/{PYZ}", "The installer", 1),
        (f"{URL}/{BUNDLE}", "The installer's signature", 2),
        (
            "https://github.com/sigstore/cosign/releases/download/v3.1.6/"
            "cosign-linux-amd64",
            "cosign v3.1.6",
            3,
        ),
    ],
)
def test_a_failed_download_stops_it(server, url, what, ran):
    server.world["missing"] = [url]
    said = f"{what} could not be downloaded from {url} "
    refused(server, server.run(), said, "curl: (22) 404")
    assert server.names.count("curl") == ran
    assert "cosign" not in server.names


@pytest.mark.parametrize(
    ("file", "what", "ran"),
    [(PYZ, "The installer", 1), ("cosign-linux-amd64", "cosign v3.1.6", 3)],
)
def test_a_changed_download_is_never_run(server, file, what, ran):
    path = server.folder / "served" / file
    path.write_text(path.read_text() + "#")
    refused(server, server.run(), f"{what} was downloaded, but it is not the right")
    assert server.names.count("curl") == ran
    assert "chmod" not in server.names and "cosign" not in server.names


def test_a_checksum_that_cannot_be_made_is_no_match(server):
    server.world["fails"] = ["sha256sum"]
    refused(server, server.run(), "sha256 none, not ")


@pytest.mark.parametrize(
    ("fails", "words"),
    [("cosign", "cosign did not confirm"), ("chmod", "could not be made ready")],
)
def test_an_installer_that_is_not_confirmed_is_never_run(server, fails, words):
    server.world["fails"] = [fails]
    refused(server, server.run(), words, f"{fails} says no")


# The form of the script.


def test_a_download_cut_short_runs_nothing(server):
    """Cut at the end of every line, at many places within one, and at every
    place of its last lines. ``--check-host`` is given each time, since a call
    that lost its arguments would install instead of checking."""
    text = server.script
    ends = {match.end() for match in re.finditer("\n", text)}
    cuts = ends | {end - 1 for end in ends} | set(range(0, len(text), 61))
    cuts |= set(range(len(text) - 120, len(text)))
    # Without its last line's end it is whole.
    whole = len(text) - 1
    for cut in sorted(cuts - {whole, len(text)}):
        result = server.run("--check-host", text=text[:cut])
        assert server.calls == [], cut
        assert result.stdout == "", cut
        assert "Nothing was changed" not in result.stderr, cut
    assert server.left == []
    assert server.run("--check-host", text=text[:whole]).returncode == 0
    assert "python3" in server.names


def test_all_of_it_is_one_function_called_on_the_last_line(script):
    lines = script.splitlines()
    assert script.endswith('\n}\n\n{ bootstrap "$@"; }\n')
    code = [line for line in lines if line and not line.startswith("#")]
    assert code[0] == "bootstrap() {"
    # Every other line stands inside the function.
    assert all(line.startswith("    ") for line in code[1:-2])


def test_the_guide_has_the_line_copied_from_the_releases_notes(script):
    """Never the latest's address, and no number to type (HT-R-009); that the
    notes have the spec's line, tests/test_release_please.py holds. It is for
    the script beside the installer that it fetches."""
    guide = (ROOT / "docs/guides/stewardship-install.md").read_text()
    spec = (ROOT / "docs/specs/host-tooling/spec.md").read_text()
    (line,) = re.findall(r"^ *(curl .* \| sudo bash)$", spec, re.M)
    address = f"{URL}/{PYZ}".replace(".pyz", ".sh").replace(RELEASE, "X.Y.Z")
    assert line.split()[-4] == address
    workflow = (ROOT / ".github/workflows/release.yml").read_text()
    (heading,) = re.findall(r"### ([A-Z][a-z ]+)\\n", workflow)
    assert f"**{heading}**" in guide
    assert not re.search(r"curl .*\| sudo bash", guide)
    assert "releases/latest" not in guide


def test_it_is_stamped_with_what_the_release_publishes(script):
    """The values that must be the release workflow's own; that the pin of
    cosign is the updater's, tests/stewardship/host/test_tools.py holds."""
    workflow = (ROOT / ".github/workflows/release.yml").read_text()
    stamps = dict(re.findall(r"^    ([a-z0-9_]+)='([^']*)'", script, re.M))
    assert f"SIGNER: {SIGNER}\n" in workflow
    assert stamps["signed_by"] == f"{SIGNER}@refs/tags/stewardship-v{RELEASE}"
    assert f"OIDC_ISSUER: {stamps['issuer']}\n" in workflow
    assert f"COSIGN_VERSION: {stamps['cosign_version']}\n" in workflow
    assert f"provenance={stamps['provenance']}\n" in workflow
    assert stamps["installer"] == PYZ
    assert stamps["installer_url"] == f"{URL}/{PYZ}"
    built = hashlib.sha256(b"the installer").hexdigest()
    assert stamps["installer_sha256"] == built
    assert not re.search(r"@[A-Z0-9_]+@", script)
    assert "latest" not in script and "/main/" not in script


def test_it_has_no_kill_path(script):
    """It signals nothing, starts nothing in the background and runs no text
    (HT-R-008; docs/specs/process-safety/spec.md, Shell scripts)."""
    code = "\n".join(
        line for line in script.splitlines() if not line.lstrip().startswith("#")
    )
    # Its texts aside, and curl's and cosign's options.
    words = set(re.findall(r"(?<![a-z-])[a-z]+", re.sub(r'"[^"]*"', "", code)))
    assert words.isdisjoint(
        {"kill", "pkill", "killall", "eval", "source", "nohup", "setsid", "timeout"}
    )
    assert not re.search(r"(?<!&)&(?!&)\s*$", code, re.M)
