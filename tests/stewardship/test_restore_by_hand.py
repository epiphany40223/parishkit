"""The restore by hand takes the same steps as ``pk-restore`` (#3800).

The backup runbook's "Restore for real" is for when the script can't run, so a
step added to one of the two alone leaves a restore that nobody finishes. Both
are read as text; nothing runs but the three blocks that move files for "The
database is gone, the server is not" (#3850), on a test's own folders. What is
compared is the application commands
and the Docker commands that change something, and the load and its mark. Not
seen are a step that only moves files or runs SQL, a second use of the same
command, and the order.
"""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tools/stewardship-ops/pk-restore"
RUNBOOK = ROOT / "docs/guides/stewardship-backup-runbook.md"
INSTALLER = ROOT / "src/parishkit/stewardship/host/install_start.py"

# Docker commands that only look, and ``exec``, whose command decides. The
# script's drill makes, disconnects and starts web in three calls, which the
# steps by hand never do.
LOOKS = {"ps", "ls", "inspect", "config", "logs", "image", "network ls"}
LOOKS |= {"network inspect", "exec", "images", "info", "stats", "top", "version"}
DRILL = {"create", "start", "network disconnect"}
# The script gets a set that a person opened, on the computer with the key.
OPENING = {"backup-open"}
# One command by hand for the script's four: it removes the project's
# containers and networks.
FULL_STOP = {"rm", "network rm"}


def steps(text, docker, application):
    """The Docker commands that change something, and the application's."""
    verbs = re.findall(docker + r" ((?:network )?[a-z]+)", text)
    return set(verbs) - LOOKS, set(re.findall(application, text))


def script_steps():
    """What the script's code runs, its comments and printed lines left out."""
    lines = SCRIPT.read_text().replace("\\\n", " ").splitlines()
    code = [x for x in lines if not re.match(r"\s*(#|echo |refuse )", x)]
    # A command starts a line or a substitution, or follows a quoted argument
    # of ``limited``, an operator or a shell word.
    before = r'^|" +|\$\(|[!|&;] *|\b(?:if|then|else|do|while|until) +'
    return steps(
        re.sub(r'\b(?:refuse|echo) "[^"\n]*"', "", "\n".join(code)),
        rf'(?m)(?:"\$\{{dc\[@\]\}}"|(?:{before})\s*docker(?: compose)?)',
        r'(?:"\$image"|pk-stewardship|oneoff +"[^"]+" +[a-z-]+) +([a-z]+(?:-[a-z]+)*)',
    )


def runbook_code():
    """The code blocks of the numbered steps by hand, one command a line."""
    section = RUNBOOK.read_text().split("\n## Restore for real\n")[1]
    numbered = section.split("\n1. **Stop.**")[1].split("\n### ")[0]
    blocks = re.findall(r"(?ms)^ +```(?:sh|bash|text)\n(.*?)^ +```", numbered)
    return re.sub(r" *\\\n *", " ", "\n".join(blocks))


def runbook_steps():
    """What those code blocks run."""
    return steps(
        runbook_code(),
        r"docker(?: compose(?: \.\.\.| -\S+ \S+)+)?",
        r"(?:\bIMAGE|pk-stewardship|run --rm(?: -T)? [a-z][a-z-]*)"
        r" +([a-z]+(?:-[a-z]+)*)",
    )


def test_the_restore_by_hand_and_the_script_run_the_same_commands():
    docker, application = script_steps()
    by_hand, commands = runbook_steps()
    assert docker >= FULL_STOP and "down" in by_hand
    for kind, script, runbook in (
        ("Docker", docker - DRILL - FULL_STOP, by_hand - {"down"}),
        ("application", application, commands - OPENING),
    ):
        assert script == runbook, (
            f"{kind} commands: pk-restore alone runs {sorted(script - runbook)}, the "
            f'runbook\'s "Restore for real" alone {sorted(runbook - script)}. Add the '
            "step to the other, or, if it only looks, its command to LOOKS here."
        )


def test_the_load_by_hand_leaves_the_scripts_mark():
    """``database-grants --after-restore`` refuses a load without it."""
    lines = runbook_code().splitlines()
    (load,) = [x for x in lines if "--single-transaction" in x]
    folder = " -f /var/lib/postgresql/pk-restore-by-hand/"
    files = [f"{folder}{name}.sql" for name in ("prefix", "restore", "suffix")]
    assert "".join(files) in load
    (grants,) = [x for x in lines if " database-grants " in x]
    assert grants.endswith(" --after-restore SET_NAME")
    mark = "COMMENT ON SCHEMA public IS '%s';\\n"
    assert mark in SCRIPT.read_text() and mark in RUNBOOK.read_text()
    assert 'loaded_marker="pk-restore:$set_name:$manifest_sha"' in SCRIPT.read_text()
    assert '"pk-restore:SET_NAME:MANIFEST_SHA256"' in RUNBOOK.read_text()


def test_only_the_load_by_hand_can_be_ended():
    """The command that ends a session names the load's own, and its number."""
    code = runbook_code()
    assert code.count(" -e PGAPPNAME=pk-restore-by-hand postgres ") == 1
    (ending,) = re.findall(r'"SELECT pg_terminate_backend[^"]*"', code)
    assert " ".join(ending.split()) == (
        '"SELECT pg_terminate_backend(pid, 60000) FROM pg_stat_activity '
        "WHERE pid = LOAD_PID AND application_name = 'pk-restore-by-hand'\""
    )


GONE = "The database is gone, the server is not"


def gone_part():
    """The runbook's part, and its code blocks without their indent."""
    (part,) = re.findall(rf"(?ms)^### {GONE}\n(.*?)(?=^##)", RUNBOOK.read_text())
    blocks = re.findall(r"(?ms)^( *)```sh\n(.*?)^ *```", part)
    return part, [re.sub(f"(?m)^{indent}", "", code) for indent, code in blocks]


def test_the_way_back_from_a_lost_database_is_found_and_fits_the_script():
    """What a stuck operator reads names the runbook's part, and that part
    quotes those messages, moves aside just what ``--replacement`` refuses,
    uses only options the script has, and deletes nothing (#3850)."""
    script = SCRIPT.read_text()
    part, blocks = gone_part()
    said, code = " ".join(part.split()), "\n".join(blocks)
    # The store is lost, its start fails, it gives no answer, or it is another.
    refusals = [x for x in script.splitlines() if f"runbook, {GONE}" in x]
    assert len(refusals) == 4
    signs = ("postgres is not running", "holds no file", "cannot read the database")
    for sign in (*signs, "its provisioning marker differs"):
        assert sign in script and f"`{sign}`" in said
    # Its command and the script look for the same thing: any file at all.
    assert 'find "$STORE" ! -type d -print -quit' in code
    assert 'find -H "$store_dir" ! -type d -print -quit' in script
    lost = INSTALLER.read_text().split("\ndef lost(")[1].split("\ndef ")[0]
    assert f'"{GONE}"' in lost
    (five,) = re.findall(r"(?m)^FIVE=\((.*)\)$", code)
    assert re.findall(r'"\$(\S+)"', five) == [
        "ROOT/config",
        "ROOT/credentials",
        "ROOT/run/persistent/media",
        "STORE",
        "ROOT/.stewardship-provisioned.json",
    ]
    assert '"$config_dir" "$credentials_dir" "$media_dir" "$record"' in script
    (options,) = re.findall(r"(?s)restore=\((.*?)\)", code)
    for option in re.findall(r"--[a-z-]+", options):
        assert f"        {option}) " in script, option
    assert not re.search(r"\brm (?!backup)|--volumes| -v\b", code)


@pytest.fixture
def moves(tmp_path):
    """Run one of the part's three moving blocks on a small site; return its
    exit status and last line. ``site()`` tells what is where."""
    if subprocess.run(["mv", "--version"], capture_output=True).returncode:
        pytest.skip("needs GNU mv, as the server has")
    _, blocks = gone_part()
    (values,) = [x for x in blocks if x.startswith("ROOT=")]
    names = ("aside", "clear", "back")
    code = dict(zip(names, [x for x in blocks if x.startswith("(\n")], strict=True))
    root = tmp_path / "root"
    values = values.replace("ROOT=/opt/parishkit\n", f"ROOT='{root}'\n")

    def run(name, after=""):
        done = subprocess.run(
            ["bash", "-c", f"{values}{after}\n{code[name]}"],
            capture_output=True,
            text=True,
            timeout=30,
            cwd=tmp_path,
        )
        return done.returncode, (done.stdout.splitlines() or [""])[-1]

    def put(text, *leave_out):
        for name in ("config", "credentials", "media", "postgresql"):
            if name not in leave_out:
                inside = "" if name[0] == "c" else "run/persistent/"
                (root / inside / name).mkdir(parents=True)
                (root / inside / name / "file").write_text(text)
        (root / ".stewardship-provisioned.json").write_text(text)

    def site(text):
        """The folders, from the root, that hold ``text``'s files."""
        found = [x for x in root.rglob("*") if x.is_file() and x.read_text() == text]
        return sorted(
            {
                str((x.parent if x.name == "file" else x).relative_to(root))
                for x in found
            }
        )

    run.root, run.put, run.site = root, put, site
    return run


HOME = [
    ".stewardship-provisioned.json",
    "config",
    "credentials",
    "run/persistent/media",
    "run/persistent/postgresql",
]


def folder(name, *leave_out):
    """What a folder that took the five holds."""
    names = (x.rsplit("/", 1)[-1] for x in HOME)
    return [f"{name}/{x}" for x in names if x not in leave_out]


@pytest.mark.parametrize("lost", [(), ("postgresql",)])
def test_the_moves_can_be_repeated_at_any_time(moves, lost):
    """Also after the restore has filled the places again, and where the
    store was missing at first: a repeat hides nothing the restore made, and
    going back never mixes the old site with the restored one."""
    there = [x for x in HOME if x.rsplit("/", 1)[-1] not in lost]
    moves.put("old", *lost)
    assert moves("aside") == (0, "all aside")
    assert moves.site("old") == folder("database-gone-DATE", *lost)
    again = (0, "all aside already, nothing moved")
    assert moves("aside") == again
    moves.put("new")
    assert moves("aside") == again
    assert moves.site("new") == HOME
    # The old ones never go back while a restored one is in a place.
    assert moves("back")[0] == 1
    assert moves.site("new") == HOME
    for _ in range(2):
        assert moves("clear") == (0, "the places are free")
        assert moves.site("new") == folder("not-used-DATE")
    # Another set: a new name for what is not used.
    moves.put("newer")
    assert moves("clear")[0] == 1
    assert moves.site("newer") == HOME
    assert moves("clear", 'NOT_USED="$ROOT/other"')[0] == 0
    assert moves.site("newer") == folder("other")
    for _ in range(2):
        assert moves("back") == (0, "all back")
        assert moves.site("old") == there
        assert moves("clear") == (0, "nothing was restored")
    assert moves("aside") == (0, "all aside")


def test_the_moves_stop_at_the_first_trouble(moves):
    """A value that is not set, a folder that can't be made or a move that
    fails moves nothing further, and an interrupted move is finished or
    undone without the old site ever counting as the restored one."""
    moves.put("old")
    for name in ("aside", "clear", "back"):
        for unset in ("ASIDE", "FIVE"):
            assert moves(name, f"unset {unset}")[0] != 0
    assert moves("clear", "unset NOT_USED")[0] != 0
    (moves.root / "file").write_text("")
    assert moves("aside", 'ASIDE="$ROOT/file/x"')[0] != 0
    assert moves.site("old") == HOME
    failing = 'mv() { case $2 in *media) return 1 ;; esac; command mv "$@"; }'
    status, last = moves("aside", failing)
    assert status == 1 and last.startswith("moved: ") and "credentials" in last
    assert len([x for x in moves.site("old") if x in HOME]) == 3
    assert moves("clear") == (0, "nothing was restored")
    assert moves("back") == (0, "all back")
    assert moves.site("old") == HOME
    moves("aside", failing)
    assert moves("aside") == (0, "all aside")
    assert moves.site("old") == folder("database-gone-DATE")
