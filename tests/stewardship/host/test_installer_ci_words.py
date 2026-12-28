"""The lines that the whole-install test (#3688) waits for are the installer's
own. Nothing of tools/ci/stewardship_install_e2e.py is called here: loading it
starts and writes nothing. Where it refuses to run has its own test
(../test_installer_ci_refusal.py); this one is here because only the host
tools' tests may import them.
"""

import ast
import importlib.util
from pathlib import Path

from parishkit.hosttools import install, install_steps, locks, questions
from parishkit.stewardship.host import docker, install_questions, install_start

FILE = Path(__file__).resolve().parents[3] / "tools/ci/stewardship_install_e2e.py"
SPEC = importlib.util.spec_from_file_location("ci_install_e2e", FILE)
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)


def texts(module):
    """Every text in a module's code, one written in parts as a whole."""
    tree = ast.parse(Path(module.__file__).read_text())
    return [
        each.value
        for each in ast.walk(tree)
        if isinstance(each, ast.Constant) and isinstance(each.value, str)
    ]


def test_the_installer_says_what_the_test_waits_for():
    """Else a changed word would show only after minutes on the runner."""
    first = f"Step {install_steps.FIRST} of {install_steps.LAST}"
    assert first == tool.FIRST_CHANGE
    held = [*texts(install), *texts(locks)]
    for words in tool.HELD:
        assert any(words in text for text in held), words
    assert any(text.startswith(tool.QUESTION) for text in texts(install_questions))
    assert any(tool.ENDED in text for text in texts(questions))
    commands = (tool.ACCOUNTS, tool.PREPARE, tool.MIGRATION, tool.GRANTS, tool.IMPORT)
    assert tuple(f"Now {each}" for each in install_start.STEPS.values()) == commands
    said = texts(install_start)
    assert "Now " in said
    for words in (tool.STORES, tool.WEB):
        assert words.removeprefix("Now ") in said, words
    assert docker.ONE_OFF == tool.ONE_OFF
