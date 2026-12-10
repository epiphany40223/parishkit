"""The installer's questions at the terminal (tier L, task 7.1e1).

``Installer.ask`` is the one place the installer asks anything (B-13,
B-14): the install log records that the question was asked, never the
answer, and a question that cannot be asked or is not answered refuses
before any change (R-REF-12, R-REF-15), each through ``refused``.
"""

import signal

import pytest

from parishkit.sync.host import installer as tool
from parishkit.sync.host.supervise import (
    BadAnswer,
    Interrupted,
    NoTerminal,
    Unanswered,
)

from .test_command import failing_log
from .test_installer import free, installer_run, log_of
from .test_installer_state import HELD_NOTE, host_with, refused

ASKING = "Asking at the terminal for the confirmation: Go on? "


@pytest.fixture
def got(monkeypatch):
    """Make the installer's flow one question: it takes the locks, asks,
    notes the answer here, and refuses as a check after it would."""
    answers = []

    def go(self, options, version):
        """Take the locks, ask once, then refuse."""
        self.target, self.proved = f"sync-v{version}", True
        self.held = self.locks.for_installer()
        answers.append(self.ask("the confirmation", "Go on? ", "Or give --yes."))
        raise tool.Refusal("Nothing was changed.")

    monkeypatch.setattr(tool.Installer, "go", go)
    return answers


@pytest.mark.parametrize("answer", ["Yes\x1b[2J", "", None])
def test_a_question_is_asked_once_and_logged_and_its_answer_never_is(got, answer):
    host = host_with()
    host.answers = [answer]
    # The question is the host's to show, at the terminal the answer
    # comes from: it is not said (standard output may be a pipe).
    assert refused(host) == "Nothing was changed.\n"
    assert got == [answer]
    assert host.asked == [("the confirmation", "Go on? ", 600.0)]
    logged = [line.partition(" ")[2] for line in log_of(host).splitlines()]
    assert logged == [ASKING, "Nothing was changed."]


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize(
    ("raised", "said"),
    [
        (
            NoTerminal("the confirmation needs the terminal; run it in the foreground"),
            "The confirmation needs the terminal; run it in the foreground.",
        ),
        (
            Unanswered("the confirmation", 600.0, 600.2),
            "No answer to the confirmation came within its limit (600.0 s); "
            "gave up after 600.2 s.",
        ),
        (
            BadAnswer("The answer to the confirmation was not UTF-8 text."),
            "The answer to the confirmation was not UTF-8 text.",
        ),
    ],
)
def test_a_question_unasked_or_unanswered_refuses_and_is_never_asked_again(
    got, raised, said, held
):
    host = host_with(held=held)
    host.answers = [raised]
    out = refused(host)
    assert out.startswith(f"{said} Nothing was changed. Or give --yes.")
    assert (out == f"{said} Nothing was changed. Or give --yes.\n") != held
    assert (HELD_NOTE in out) == held
    assert got == [] and len(host.asked) == 1
    assert log_of(host).splitlines()[0].endswith(ASKING)


def test_an_interrupt_at_a_question_ends_the_run_as_any_interrupt(got):
    host = host_with()
    host.answers = [Interrupted(signal.SIGTERM)]
    status, out, errors = installer_run(host)
    assert (status, out, errors) == (1, "Stopped by signal 15; cleaning up.\n", "")
    assert got == [] and free(host)


def test_a_question_the_log_failed_to_note_is_said_again_after_cleanup(got):
    host = host_with()
    host.answers = ["yes"]
    failing_log(host)
    status, out, errors = installer_run(host)
    assert (status, out, got) == (1, "Nothing was changed.\n", ["yes"])
    assert errors.startswith(f"{ASKING}\nNothing was changed.\n")
    assert "the 2 messages above could not be written to it" in errors
