"""The restore by hand takes the same steps as ``pk-restore`` (#3800).

The backup runbook's "Restore for real" is for when the script can't run, so a
step added to one of the two alone leaves a restore that nobody finishes. Both
are read as text; nothing runs. What is compared is the application commands
and the Docker commands that change something, and the load and its mark. Not
seen are a step that only moves files or runs SQL, a second use of the same
command, and the order.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tools/stewardship-ops/pk-restore"
RUNBOOK = ROOT / "docs/guides/stewardship-backup-runbook.md"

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
