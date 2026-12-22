"""The installer's questions, their checks and the saved answers, on the
fake host (tier L, #3653): HT-R-010 to HT-R-014. ``Install`` is a small
run in the order the install run will have: load, read ``--answers``,
collect, confirm, save, then a first change to the server."""

import errno
import hashlib
import io
import json
import signal
from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

from parishkit.hosttools import flow, questions, statefiles
from parishkit.hosttools.output import shown
from parishkit.hosttools.questions import Checked, Question, Refused, Wrong
from parishkit.hosttools.supervise import (
    ANSWER_LIMIT,
    BadAnswer,
    Interrupted,
    NoTerminal,
    Supervisor,
    Unanswered,
    Unfinished,
    Unwatched,
)

from .fakefs import PowerCut
from .fakehost import FakeHost
from .fakeproduct import FILES, LAUNCHER, SYSLOG
from .neutral import EXAMPLE

GIVEN = PurePosixPath("/root/answers.json")
KEY_FILE = PurePosixPath("/home/admin/key.json")
KEPT_AT = PurePosixPath("/opt/example/credentials/key")
CHANGED = PurePosixPath("/srv/example/changed")
# Secret strings that no pattern of the product's knows (neutral.SECRETS),
# so only ``hide`` can keep them out.
PASSWORD = "correct-horse battery"
SECRET = json.dumps({"password": PASSWORD}).encode()
DIGEST = hashlib.sha256(SECRET).hexdigest()


def check_name(given):
    """A name with a dot, lowercased."""
    if "." not in given:
        raise Wrong("it has no dot")
    return Checked(given.lower(), given.lower())


def check_key(given):
    """The password in a JSON file, hidden from then on."""
    if b"password" not in given:
        raise Wrong("it holds no password")
    password = json.loads(given)["password"]
    return Checked(password, "a key", (password,))


def name(**changes):
    """The text question."""
    fields = {"what": "the public name", "text": "Public name", "check": check_name}
    return Question("public_name", **{**fields, **changes})


def key(**changes):
    """The secret file question."""
    fields = {"what": "the key", "text": "Path of the key's file", "check": check_key}
    fields |= {"file": True, "secret": True, "destination": KEPT_AT}
    return Question("key", **{**fields, **changes})


class Install(flow.Run):
    """A run that asks, confirms, saves and then changes the server."""

    REFUSALS = (*flow.Run.REFUSALS, Refused)

    def go(self, asked, answers_file, yes):
        """The install run's order."""
        saved = questions.load(self.store, FILES)
        supplied = None
        if answers_file is not None:
            supplied = questions.given(self.store, answers_file, asked)
        self.answers = questions.collect(self, asked, supplied, not yes)
        summary = "\n".join(answer.shown for answer in self.answers.values())
        questions.confirm(self, summary, "Go on?", yes)
        questions.save(self, FILES, asked, self.answers, saved)
        self.store.write(CHANGED, b"changed")
        return 0


class Terminal(FakeHost):
    """A fake host where an answer that is a signal arrives as one: its
    handler runs, and the wait for an answer ends (``Interrupted``). One
    also arrives just after the answer to ``signal_after``."""

    supervisor = signal_after = None

    def answer(self, what, *arguments, **options):
        if self.answers and isinstance(self.answers[0], signal.Signals):
            self.supervisor.syscalls.handler(self.answers.pop(0))
            self.supervisor.check()
        typed = super().answer(what, *arguments, **options)
        if what == self.signal_after:
            self.supervisor.syscalls.handler(signal.SIGINT)
        return typed


def machine(*answers, key_file=SECRET):
    """A fake host before a first install, with the operator's key file."""
    host = Terminal()
    for directory in ("/run", "/var", "/var/lib", CHANGED.parent, GIVEN.parent):
        host.plant_dir(directory)
    host.plant_dir("/var/log", mode=0o775, gid=SYSLOG)
    host.plant_dir(KEY_FILE.parent.parent)
    host.plant_dir(KEY_FILE.parent, mode=0o750, uid=1000, gid=1000)
    if key_file is not None:
        host.plant(KEY_FILE, key_file, uid=1000, gid=1000)
    host.answers = list(answers)
    return host


def install(host, *asked, answers=None, yes=False, kind=Install):
    """Run ``Install`` (or a ``kind`` of it); return the run, its status
    and all it said."""
    from .test_supervise import Fake

    host.supervisor = Supervisor(Fake(), None, held=())
    out = io.StringIO()
    path = None
    if answers is not None:
        path = GIVEN
        content = answers if isinstance(answers, bytes) else json.dumps(answers)
        host.plant(path, content if isinstance(content, bytes) else content.encode())
    run = kind(
        EXAMPLE, host, host.supervisor, LAUNCHER, terminal=out, errors=io.StringIO()
    )
    status = run.perform(asked or (name(), key()), path, yes)
    return run, status, out.getvalue()


def save(host, answers):
    """Save ``answers`` to the text question alone, outside a run."""
    run = SimpleNamespace(store=host.durable())
    questions.save(run, FILES, [name()], answers, None)


def placed():
    """A host whose product has a key of its own in place."""
    host = machine()
    host.plant_dir(KEPT_AT.parent.parent)
    host.plant_dir(KEPT_AT.parent, mode=0o700, uid=1000)
    host.plant(KEPT_AT, b"the product's own form of it", uid=1000)
    return host


def form(**answers):
    """The fields of an answers file."""
    return {"format": 1, "answers": answers}


def saved(host):
    """The saved answers' fields, or None."""
    content = host.read(FILES.answers)
    return None if content is None else json.loads(content)


def log(host):
    """The run's log as text."""
    return host.read(EXAMPLE.log).decode()


def unchanged(host):
    """Whether the run saved nothing and changed nothing."""
    return host.read(FILES.answers) is None and host.read(CHANGED) is None


# Asking (HT-R-010).


def test_answers_come_back_checked_in_the_questions_order():
    """HT-R-010: each answer is checked as it is given, and nothing is
    changed before the whole set is confirmed."""
    host = machine(f" {KEY_FILE} ", "Example.ORG", "y")
    run, status, said = install(host, key(), name())
    assert status == 0
    assert [(k, a.value) for k, a in run.answers.items()] == [
        ("key", PASSWORD),
        ("public_name", "example.org"),
    ]
    assert [text for _, text, _ in host.asked] == [
        "Path of the key's file: ",
        "Public name: ",
        "Go on? [y/N] ",
    ]
    assert "a key\nexample.org\n" in said
    assert saved(host) == form(
        public_name="example.org", key={"file": str(KEPT_AT), "sha256": DIGEST}
    )
    assert host.read(KEY_FILE) == SECRET
    assert not host._handles
    # A supplied answer first does not change the order.
    host = machine(str(KEY_FILE), "yes")
    run, status, _ = install(host, key(), name(), answers=form(public_name="a.b"))
    assert (status, list(run.answers)) == (0, ["key", "public_name"])


def test_enter_takes_the_default_and_keeps_a_file_in_place():
    """HT-R-010: each question shows its current answer, and Enter keeps
    it; a saved value is checked again."""
    entry = {"file": str(KEPT_AT), "sha256": "a" * 64}
    host = machine("", "  ", "y")
    host.plant_dir(FILES.directory, mode=0o700)
    host.plant(FILES.answers, json.dumps(form(key=entry)).encode() + b"\n")
    asked = name(default="Old.example"), key(in_place="the key placed in May")
    run, status, _ = install(host, *asked)
    assert status == 0
    assert host.asked[0][1] == "Public name [Old.example] (Enter keeps this): "
    assert "[the key placed in May] (Enter keeps this): " in host.asked[1][1]
    assert run.answers["public_name"].value == "old.example"
    assert run.answers["key"] == questions.Answer(None, "the key placed in May")
    assert saved(host) == form(public_name="old.example", key=entry)
    # Without asking, the same answers are used.
    run, status, _ = install(machine(), *asked, yes=True)
    assert (status, run.answers["public_name"].value) == (0, "old.example")
    # A current answer that its check now refuses is a wrong answer.
    host = machine("", "", "")
    _, status, _ = install(host, name(default="nodot"))
    assert (status, unchanged(host)) == (1, True)


@pytest.mark.parametrize("current", ["é" * 9000, "\U0001f600" * 255, "\ud800\x1b" * 99])
def test_a_current_answer_never_makes_a_question_the_terminal_cannot_take(current):
    """HT-R-010: it is shown escaped and bounded (``supervise.question``)."""
    longest = "x" * questions.TEXT_LIMIT
    host = machine("a.b", "y")
    assert install(host, name(text=longest, default=current))[1] == 0
    whole = "x" * 250 + ".org"
    host = machine("", "y")
    assert install(host, name(text=longest, default=whole))[1] == 0
    assert f"[{whole}]" in host.asked[0][1]


def test_a_wrong_answer_says_why_and_asks_again_three_times():
    """HT-R-010 (Proposed, #3653): three tries for each question."""
    host = machine("typed-1", "", "ok.example", str(KEY_FILE), "y")
    _, status, said = install(host)
    assert status == 0
    assert "That answer cannot be used: it has no dot.\n" in said
    assert "That answer cannot be used: no answer was given.\n" in said
    assert "typed-1" not in said + log(host)
    host = machine("typed-1", "typed-2", "typed-3", "ok.example")
    _, status, said = install(host)
    assert (status, len(host.asked), unchanged(host)) == (1, 3, True)
    assert (
        "None of 3 answers for the public name could be used. Nothing was changed. "
        "Run the installer again. To answer without a terminal, give --answers FILE."
    ) in said


@pytest.mark.parametrize(
    ("ending", "why"),
    [
        (None, "The input ended before an answer for the public name."),
        (Unanswered("the public name", 600.0, 600.5), "No answer to the public name"),
        (NoTerminal("the public name needs a terminal"), "The public name needs a"),
        (BadAnswer("The answer to the public name was not UTF-8 text."), "The answer"),
    ],
)
def test_an_end_of_input_a_timeout_or_no_terminal_changes_nothing(ending, why):
    """HT-R-010: the run stops at once and says how to answer without a
    terminal."""
    host = machine(ending)
    _, status, said = install(host)
    assert (status, len(host.asked), unchanged(host)) == (1, 1, True)
    assert why in said
    assert "Nothing was changed. To answer without a terminal, give --answers" in said
    host = machine("a.example", ending)
    _, status, said = install(host, name())
    assert (status, unchanged(host)) == (1, True)
    assert "Nothing was changed. To go on without being asked, give --yes." in said


@pytest.mark.parametrize("answered", [0, 1, 2])
def test_an_interrupt_before_the_confirmation_saves_nothing(answered):
    """HT-R-010: a signal ends the run as any run's, with 128 plus it."""
    before = ["a.example", str(KEY_FILE)][:answered]
    host = machine(*before, signal.SIGINT)
    _, status, said = install(host)
    assert (status, unchanged(host)) == (130, True)
    assert "Stopped by signal 2" in said


@pytest.mark.parametrize(
    ("ending", "told"),
    [
        (Interrupted(15), "Stopped by signal 15"),
        (Unwatched("the lookup"), ""),
        (Unfinished("the lookup"), ""),
    ],
)
def test_the_end_of_a_checks_own_call_ends_the_run_as_any_calls(ending, told):
    """HT-R-010: a check's own supervised call may be interrupted, not be
    watched or not end (the supervisor has said those two), which is no
    fault of the check."""

    def ended(given):
        raise ending

    host = machine("a.example")
    _, status, said = install(host, name(check=ended))
    assert (status, unchanged(host)) == (1, True)
    assert told in said
    assert "fault of the tool" not in said


@pytest.mark.parametrize("yes", [False, True])
def test_a_signal_after_the_last_question_saves_nothing(yes):
    """HT-R-010: one that comes during a check that makes no call, with
    ``--yes``, or just after the confirmation is typed."""

    def signalled(given):
        if yes:
            host.supervisor.syscalls.handler(signal.SIGINT)
        return check_name(given)

    host = machine("y")
    host.signal_after = "the confirmation"
    asked = name(check=signalled)
    _, status, said = install(host, asked, answers=form(public_name="a.b"), yes=yes)
    assert (status, unchanged(host)) == (130, True)
    assert "Stopped by signal 2" in said


def test_an_empty_answer_for_a_file_that_is_missing_says_what_to_do():
    """HT-R-010, P-19: it stops the run at once, and is no wrong answer."""
    steps = "make the pair on another computer:\nrun the key maker there"
    host = machine("")
    _, status, said = install(host, key(missing=steps))
    assert (status, len(host.asked), unchanged(host)) == (1, 1, True)
    assert (
        "Make the pair on another computer:\nrun the key maker there. Nothing "
        "was changed.\n"
    ) in said
    assert "cannot be used" not in said
    # Without asking, it is said among the missing answers.
    _, status, said = install(machine(), key(missing=steps), yes=True)
    assert status == 1
    assert "- The key: make the pair on another computer:\n" in said
    # Another wrong answer is still asked again, and Enter keeps a file.
    host = machine("no", str(KEY_FILE), "y")
    assert install(host, key(missing=steps))[1] == 0
    host = machine("", "y")
    assert install(host, key(missing=steps, in_place="the key"))[1] == 0


def test_only_y_or_yes_confirms_and_yes_asks_nothing():
    """HT-R-010: nothing changes until the whole set is confirmed, or
    ``--yes`` is given."""
    for typed in ("y", " YES ", "Yes"):
        assert install(machine("a.b", typed), name())[1] == 0
    for typed in ("", "n", "yes please", "\uff59", "y\x00"):
        host = machine("a.b", typed)
        _, status, said = install(host, name())
        assert (status, unchanged(host)) == (1, True)
        assert "Not confirmed (only y or yes confirms). Nothing was changed." in said
    host = machine()
    _, status, said = install(host, name(), answers=form(public_name="a.b"), yes=True)
    assert (status, host.asked) == (0, [])
    assert "Not asked: --yes was given." in log(host)
    assert "a.b\n" in said


# Answers given without a terminal (HT-R-012).


def test_without_asking_every_missing_or_wrong_answer_is_named_at_once():
    """HT-R-012: an unattended run refuses once, naming them all."""
    host = machine()
    more = Question("port", "the port", "Port", check_name)
    _, status, said = install(
        host, name(), more, key(), answers=form(public_name="nodot"), yes=True
    )
    assert (status, host.asked, unchanged(host)) == (1, [], True)
    assert (
        "- The public name: it has no dot.\n"
        "- The port: no answer was given.\n"
        "- The key: no answer was given.\n"
        "Nothing was changed. Put the answers file right, then run this again.\n"
    ) in said
    # Without an answers file, it is what to give.
    _, _, said = install(machine(), name(), yes=True)
    assert "Nothing was changed. To answer without a terminal, give --ans" in said


@pytest.mark.parametrize(
    "text", ["", " ", " a.b", "a.b\n", "a.b\x1b[2J", "\ud800.", "é" * 127 + ".b"]
)
def test_a_supplied_text_is_held_to_what_a_typed_one_can_be(text):
    """HT-R-012: a line break in a value could add a setting to a file the
    product writes it in, however lenient its check is."""
    host = machine()
    asked = name(check=lambda given: Checked(given, "x"))
    _, status, said = install(host, asked, answers=form(public_name=text), yes=True)
    assert (status, unchanged(host)) == (1, True)
    assert f"it is not one printable line of 1 to {ANSWER_LIMIT} bytes" in said
    longest = "é" * 127 + "b"
    answers = form(public_name=longest)
    assert install(machine(), asked, answers=answers, yes=True)[1] == 0
    # So is a typed one, which can hold a control character.
    host = machine("a.b\x1b[2J", "a.b", "y")
    assert (install(host, asked)[1], len(host.asked)) == (0, 3)


def test_a_wrong_supplied_answer_is_said_then_asked_for():
    """HT-R-012: ``--answers`` alone supplies answers, and the terminal
    settles the rest."""
    host = machine("a.example", "y")
    _, status, said = install(host, name(), answers=form(public_name="nodot"))
    assert (status, saved(host)) == (0, form(public_name="a.example"))
    assert "cannot be used. The public name: it has no dot.\n" in said


@pytest.mark.parametrize(
    ("answers", "why"),
    [
        (form(other="x", key="y"), "it answers what is not asked: other"),
        (form(key="/root/key"), 'key must name a file, as {"file": "PATH"}'),
        (form(public_name={"file": "/a"}), "public_name must be text, not a file"),
        (form(public_name=["a"]), "the answer public_name is neither text nor"),
        (form(key={"file": "/a", "sha256": "A" * 64}), "key does not hold a sha256"),
        (form(key={"file": "/a", "sha256": None}), "key does not hold a sha256"),
        ({"format": 1}, "answers is not a JSON object"),
        ({"format": 2, "answers": {}}, "format is not 1"),
        ({"format": True, "answers": {}}, "format is not 1"),
        ([], "it is not a JSON object"),
        (b'{"format": 1, "answers": {"key": "a", "key": "b"}}', "more than once"),
        (b"\xff", "it is not UTF-8 text"),
        (b" " * (questions.LIMIT + 1), "the file holds more than 65536 bytes"),
    ],
)
def test_an_answers_file_with_an_unknown_question_or_wrong_kind_is_refused(
    answers, why
):
    """HT-R-012: before anything is asked."""
    host = machine()
    _, status, said = install(host, answers=answers)
    assert (status, host.asked, unchanged(host)) == (1, [], True)
    assert f"The answers file {GIVEN} cannot be used: " in said
    assert why in said


def test_an_answers_file_that_is_a_link_or_not_there_is_refused():
    """HT-R-012: a plain file, not a link."""
    host = machine()
    host.plant_link("/root/link", GIVEN)
    store = host.durable()
    for path, why in (("/root/link", "is a link"), ("/root/no", "does not exist")):
        with pytest.raises(Refused, match=why):
            questions.given(store, path, [name()])
    with pytest.raises(Refused, match="not the whole path"):
        questions.given(store, "answers.json", [name()])


def test_a_saved_file_is_accepted_as_an_answers_file():
    """HT-R-012: the two have the same form. The product's own file is kept
    in place, though what it holds is no longer what the product was given:
    it was tidied when it was placed, or replaced since."""
    first = machine("a.example", str(KEY_FILE), "y")
    assert install(first)[1] == 0
    content = first.read(FILES.answers)
    again = placed()
    again.plant_dir(FILES.directory, mode=0o700)
    again.plant(FILES.answers, content)
    asked = name(), key(in_place="the key placed in May")
    run, status, _ = install(again, *asked, answers=content, yes=True)
    assert (status, again.read(FILES.answers)) == (0, content)
    assert run.answers["key"] == questions.Answer(None, "the key placed in May")
    # With no file in place yet, there is nothing to keep.
    host = machine()
    _, status, said = install(host, answers=content, yes=True)
    assert (status, unchanged(host)) == (1, True)
    assert "- The key: that is the product's own file, which is not in" in said


def test_a_sha256_given_with_any_other_file_must_match():
    """HT-R-012: so an unattended run places the file that was meant."""
    entry = {"file": str(KEY_FILE), "sha256": DIGEST}
    host = machine()
    assert install(host, key(), answers=form(key=entry), yes=True)[1] == 0
    host = machine(key_file=SECRET + b" ")
    _, status, said = install(host, key(), answers=form(key=entry), yes=True)
    assert (status, unchanged(host)) == (1, True)
    assert "- The key: the file is not the one its sha256 names.\n" in said


# A re-run's fixed answers (HT-R-013).


def test_a_fixed_answer_is_shown_not_asked_and_a_changed_one_refused():
    """HT-R-013: only answers the product lists as changeable change."""
    fixed = {"fixed": "links were sent with it. See the guide"}
    asked = (
        name(default="old.example", **fixed),
        key(in_place="the key placed in May", **fixed),
    )
    host = machine("y")
    run, status, said = install(host, *asked)
    assert (status, len(host.asked)) == (0, 1)
    assert (
        "The public name: old.example. This is not asked again: links were sent "
        "with it. See the guide.\n"
    ) in said
    assert "The key: the key placed in May. This is not" in said
    # The same answers given again are no change.
    same = form(public_name="old.example", key={"file": str(KEPT_AT), "sha256": DIGEST})
    run, status, _ = install(placed(), *asked, answers=same, yes=True)
    assert (status, run.answers["key"].value) == (0, None)
    # Others are refused, all at once, before anything is asked, with no
    # advice to give the same file again.
    for yes in (False, True):
        host = machine()
        other = form(public_name="new.example", key={"file": str(KEY_FILE)})
        _, status, said = install(host, *asked, answers=other, yes=yes)
        assert (status, host.asked, unchanged(host)) == (1, [], True)
        assert "- The public name: links were sent with it. See the guide.\n" in said
        assert "- The key: links were sent with it. See the guide.\n" in said
        assert "Put the answers file right" in said
        assert "give --answers" not in said


def test_an_answer_that_the_question_calls_the_same_is_no_change():
    """HT-R-013: a text in other letters, or a file by its content. It is not
    saved again, and one that is not the same is still refused."""
    fixed = {"fixed": "links were sent with it"}
    asked = (
        name(default="old.example", same=lambda given: given == "OLD", **fixed),
        key(secret=False, in_place="it", same=lambda given: given == SECRET, **fixed),
    )
    given = {"file": str(KEY_FILE)}
    host = placed()
    run, status, _ = install(
        host, *asked, answers=form(public_name="OLD", key=given), yes=True
    )
    assert (status, saved(host)) == (0, form(public_name="old.example"))
    assert run.answers["key"].sha256 is None
    for other in ({"public_name": "Old"}, {"key": given}):
        host = machine(key_file=b"another password")
        _, status, said = install(host, *asked, answers=form(**other), yes=True)
        assert (status, unchanged(host)) == (1, True)
        assert "links were sent with it" in said


@pytest.mark.parametrize("answers", [None, form(public_name="old.example")])
def test_a_fixed_answer_is_not_checked_again(answers):
    """HT-R-013: a check that fails today, such as a name that does not
    resolve, must not stop a repair over an answer that cannot change."""

    def unresolved(given):
        raise Wrong("it does not resolve")

    host = machine()
    asked = name(default="old.example", fixed="links were sent", check=unresolved)
    run, status, said = install(host, asked, answers=answers, yes=True)
    assert (status, saved(host)) == (0, form(public_name="old.example"))
    assert "old.example\n" in said


# Files (HT-R-011).


@pytest.mark.parametrize(
    ("path", "why"),
    [
        ("/home/admin/link", "the file is a link, which is never followed"),
        ("/home/linked/key.json", "a directory on the file's path is a link"),
        ("/home/admin", "the file is not a regular file"),
        ("/home/admin/fifo", "the file is not a regular file"),
        ("/home/admin/large", "the file holds more than 65536 bytes"),
        ("/home/admin/none", "the file does not exist"),
        ("/home/none/key", "a directory on the file's path does not exist"),
        ("key.json", "it is not the whole path of a file"),
        ("/", "it is not the whole path of a file"),
        ("/home/admin/..", "it is not the whole path of a file"),
        ("/home/admin/key\x00.json", "it is not the whole path of a file"),
    ],
)
def test_a_link_a_directory_a_large_or_a_missing_file_is_refused(path, why):
    """HT-R-011: and what was typed is in no message and not in the log."""
    host = machine(path, str(KEY_FILE), "y")
    host.plant_link("/home/admin/link", KEY_FILE)
    host.plant_link("/home/linked", KEY_FILE.parent)
    host.plant_fifo("/home/admin/fifo")
    host.plant("/home/admin/large", b"x" * (questions.LIMIT + 1))
    _, status, said = install(host, key())
    assert (status, len(host.asked)) == (0, 3)
    assert f"That answer cannot be used: {why}" in said
    if path != "/":
        assert path not in said + log(host)
    assert not host._handles


def test_a_file_that_opens_but_cannot_be_read_says_so():
    """HT-R-011: in the system's words, and it is closed again."""

    def failing(fd, size):
        raise OSError(errno.EIO, "Input/output error")

    host = machine()
    store = host.durable()
    store.read_open = failing
    with pytest.raises(Wrong, match=r"^the file cannot be read \(Input/output error"):
        questions._content(store, {"file": str(KEY_FILE)})
    assert not host._handles


def test_a_file_at_the_limit_is_accepted():
    """HT-R-011: at most 64 KiB, the limit itself included."""
    content = SECRET + b" " * (questions.LIMIT - len(SECRET))
    host = machine(str(KEY_FILE), "y", key_file=content)
    assert install(host, key())[1] == 0


def test_the_bytes_checked_are_the_bytes_returned_when_the_file_changes():
    """HT-R-011: the file is read once."""

    def replaced(given):
        host.plant(KEY_FILE, b"another")
        return Checked(given, "a key", (PASSWORD,))

    host = machine(str(KEY_FILE), "y")
    run, status, _ = install(host, key(check=replaced))
    assert (status, run.answers["key"].value) == (0, SECRET)
    assert saved(host)["answers"]["key"]["sha256"] == DIGEST


def refuses(given):
    """A check that refuses the file."""
    raise Wrong("it is not a key")


def breaks(given):
    """A check whose unexpected error quotes the file."""
    raise ValueError(f"cannot use {given.decode()}")


def hides_nothing(given):
    """A check that forgets to say what to hide, and shows it."""
    return Checked(given, given.decode())


def shows_it(given):
    """A check that shows what it says to hide."""
    return Checked(given, f"the key {PASSWORD}", (PASSWORD,))


@pytest.mark.parametrize(
    ("check", "status", "told"),
    [
        (check_key, 0, "a key"),
        (shows_it, 1, "The check of the key failed unexpectedly (ValueError)"),
        (refuses, 1, "it is not a key"),
        (breaks, 1, "The check of the key failed unexpectedly (ValueError)"),
        (hides_nothing, 1, "The check of the key failed unexpectedly (TypeError)"),
    ],
)
def test_a_secret_is_in_no_message_log_line_saved_file_or_repr(check, status, told):
    """HT-R-011: nor in the error that ends the run, nor in a call."""
    host = machine(*[str(KEY_FILE)] * (1 if status == 0 else 3), "y")
    run, code, said = install(host, key(check=check))
    assert code == status
    assert told in said
    written = (host.read(FILES.answers) or b"").decode()
    places = [said, log(host), run.errors.getvalue(), written, repr(host.asked)]
    places += [repr(run.__dict__.get("answers")), repr(host.calls)]
    for text in places:
        assert PASSWORD not in text
    # The sha256 of a secret is in the saved file alone.
    assert [DIGEST in text for text in places].count(True) == (status == 0)
    assert (DIGEST in written) == (status == 0)


def test_what_a_check_hides_is_scrubbed_from_every_later_message():
    """HT-R-011: from the moment the check returns, whoever says it."""
    host = machine(str(KEY_FILE), "y")
    run, status, _ = install(host, key())
    assert status == 0
    assert run.out.scrub(f"told: {PASSWORD}") == "told: [example secret removed]"


PEM = "-----BEGIN KEY-----\nMIIBVgIBADANBgkq\nhkiG9w0BAQEFAA==\n-----END KEY-----\n"


@pytest.mark.parametrize(
    ("secret", "said"),
    [
        ("hunter2-pw\n", "bad password hunter2-pw"),
        ("\r\nhunter2-pw \r\n", "bad password hunter2-pw"),
        (PEM, f"no key: {shown(PEM)}"),
        (PEM, "bad line hkiG9w0BAQEFAA== in the key"),
        ("pa\\ss word", f"bad password {shown('pa' + chr(92) + 'ss word')}"),
        ("tab\there", "bad password " + shown("tab\there")),
        ("abc\n", "bad password abc"),
    ],
)
@pytest.mark.parametrize("hides", [True, False])
def test_a_secret_is_scrubbed_in_every_form_a_message_has_it(secret, said, hides):
    """HT-R-011: without its last newline, one line of it, or escaped;
    also when the check forgets to name the file's own text."""
    hide = (secret,) if hides else ("another",)
    host = machine(str(KEY_FILE), "y", key_file=secret.encode())
    asked = key(check=lambda given: Checked(None, "a key", hide))
    run, status, _ = install(host, asked)
    assert status == 0
    scrubbed = run.out.scrub(said)
    assert "[example secret removed]" in scrubbed
    for line in secret.split("\n"):
        assert not line.strip() or shown(line.strip()) not in scrubbed


def test_a_checked_answer_may_not_show_any_form_of_what_it_hides():
    """HT-R-011: nor may a secret's check hide only blanks."""
    for hide, words in (
        ("hunter2-pw\n", "key hunter2-pw"),
        (PEM, "key hkiG9w0BAQEFAA=="),
        ("pa\\ss", "key pa\\\\ss"),
    ):
        with pytest.raises(ValueError, match="shows what it hides"):
            Checked(None, words, (hide,))
    host = machine(str(KEY_FILE))
    blank = key(check=lambda given: Checked(None, "a key", ("\n", "")))
    _, status, said = install(host, blank)
    assert (status, unchanged(host)) == (1, True)
    assert "failed unexpectedly (TypeError)" in said


def test_short_lines_of_what_is_hidden_garble_no_message():
    """HT-R-011: a JSON file's brackets are no secret."""
    text = '{\n "web": {\n  "id": 1\n },\n}\n'
    host = machine(str(KEY_FILE), "y", key_file=text.encode())
    asked = key(check=lambda given: Checked(None, "a key", (text,)))
    run, status, _ = install(host, asked)
    assert status == 0
    assert run.out.scrub("{ } },") == "{ } },"


def test_a_reason_that_quotes_the_file_is_scrubbed_and_is_one_line():
    """HT-R-011: a check may forget that it must not quote it; and a reason
    never reaches the terminal with controls in it."""

    def quotes(given):
        raise Wrong(f"it is no key: {given.decode().strip()}")

    host = machine(str(KEY_FILE), key_file=b"hunter2-pw\n")
    run = install(host, name(), yes=True)[0]
    with pytest.raises(Wrong) as caught:
        questions._checked(run, key(check=quotes), b"hunter2-pw\n")
    assert str(caught.value) == "it is no key: [example secret removed]"

    for reason in ("", "two\nlines", "\x1b[2J"):

        def controls(given, reason=reason):
            raise Wrong(reason)

        host = machine("a.b")
        _, status, said = install(host, name(check=controls))
        assert (status, unchanged(host)) == (1, True)
        assert "(a reason that is not one printable line): this is a fault" in said


@pytest.mark.parametrize("check", [refuses, breaks])
def test_an_error_raised_for_a_secret_carries_no_other(check):
    """HT-R-011: nothing that prints a whole chain of errors could show the
    check's own."""
    host = machine()
    run = install(host, name(), yes=True)[0]
    asked = key(check=check)
    with pytest.raises((Refused, Wrong)) as caught:
        questions._checked(run, asked, SECRET)
    assert (caught.value.__context__, caught.value.__cause__) == (None, None)
    checked = Checked(PASSWORD, "a key", (PASSWORD,))
    assert PASSWORD not in repr(checked)


# The saved file (HT-R-012, HT-R-014).


def test_saved_answers_are_roots_alone_and_whole_after_a_power_cut():
    """HT-R-012: root's, 0600, and written atomically: the old file or the
    new one, never a part."""
    host = machine("a.example", str(KEY_FILE), "y")
    assert install(host)[1] == 0
    assert host.stat(FILES.answers) == ("file", 0o600, 0, 0)
    assert host.stat(FILES.directory) == ("dir", 0o700, 0, 0)

    def ready():
        """A host with older answers saved, and what to save over them."""
        fresh = machine()
        fresh.plant_dir(FILES.directory, mode=0o700)
        fresh.plant(FILES.answers, old)
        return fresh, {"public_name": questions.Answer("new.example", "new")}

    old = json.dumps(form(public_name="old.example")).encode() + b"\n"
    fresh, answers = ready()
    save(fresh, answers)
    new, steps = fresh.read(FILES.answers), len(fresh.operations)
    for reboot in fresh.reboots():
        assert reboot.read(FILES.answers) == new
    for cut in range(steps):
        fresh, answers = ready()
        fresh.cut_at = cut
        with pytest.raises(PowerCut):
            save(fresh, answers)
        for reboot in fresh.reboots():
            assert reboot.read(FILES.answers) in (old, new)


@pytest.mark.parametrize(
    "plant",
    [
        lambda host: host.plant(FILES.answers, b""),
        lambda host: host.plant(FILES.answers, b'{"format": 1, "answers": {}}'),
        lambda host: host.plant(FILES.answers, b"[]\n"),
        lambda host: host.plant(FILES.answers, b'{"format": 1}\n'),
        lambda host: host.plant(
            FILES.answers, b'{"format": 1, "answers": {"key": {"file": "/a"}}}\n'
        ),
        lambda host: host.plant(
            FILES.answers, b'{"format": 1, "answers": {}}\n', uid=1000
        ),
        lambda host: host.plant(
            FILES.answers, b'{"format": 1, "answers": {}}\n', mode=0o660
        ),
        lambda host: host.plant_link(FILES.answers, "/nowhere"),
    ],
)
def test_damaged_saved_answers_are_refused_never_read_as_none(plant):
    """HT-R-012: naming the file and what to do; the file stays."""
    host = machine()
    assert questions.load(host.durable(), FILES) is None
    host.plant_dir(FILES.directory, mode=0o700)
    plant(host)
    before = host.stat(FILES.answers)
    _, status, said = install(host)
    assert (status, host.asked, host.read(CHANGED)) == (1, [], None)
    assert f"The saved answers in {FILES.answers} cannot be used: " in said
    # answers.json says whether an installation was finished (HT-R-013), so
    # it is never to be moved aside.
    assert "Do not remove the file or move it aside" in said
    assert "Otherwise put it right, or put it back from a copy, then run" in said
    assert "ask for help; a site that is installed runs and is updated" in said
    assert host.stat(FILES.answers) == before


@pytest.mark.parametrize(
    ("directory", "meta", "value", "why"),
    [
        (FILES.directory, "mode", 0o777, "is writable by others than root (mode"),
        (FILES.directory, "uid", 1000, "belongs to user 1000, not root"),
        (FILES.directory.parent, "mode", 0o777, "is writable by others than root"),
    ],
)
def test_a_state_directory_others_may_change_is_refused(directory, meta, value, why):
    """HT-R-012: its owner could take the saved answers away, or put others
    there. Both to read them and to write them."""
    host = machine("a.example", "y")
    host.plant_dir(FILES.directory, mode=0o700)
    setattr(host.plant_dir(directory), meta, value)
    _, status, said = install(host, name())
    assert (status, host.asked, unchanged(host)) == (1, [], True)
    assert f"The state directory {FILES.directory} cannot be used: {directory} " in said
    assert why in said
    with pytest.raises(Refused, match="cannot be used"):
        save(host, {"public_name": questions.Answer("a.b", "a.b")})
    assert host.read(FILES.answers) is None
    assert not host._handles


def test_a_state_directory_that_is_a_link_or_a_file_is_refused():
    """HT-R-012: never followed, nor read as no saved answers."""
    for plant in (
        lambda host: host.plant_link(FILES.directory, "/srv/example"),
        lambda host: host.plant(FILES.directory, b""),
    ):
        host = machine()
        plant(host)
        with pytest.raises(Refused, match="The state directory .* cannot be used"):
            questions.load(host.durable(), FILES)


def test_a_save_that_fails_is_told_as_one():
    """HT-R-012: not as a failure of the question before it."""

    class Full(Install):
        """A run whose disk is full."""

        def start(self):
            super().start()

            def write(*arguments, **options):
                raise OSError(errno.ENOSPC, "No space left on device")

            self.store.write = write

    host = machine("a.b", "y")
    _, status, said = install(host, name(), kind=Full)
    assert (status, unchanged(host)) == (1, True)
    assert "Stopped: saving the answers failed ([Errno 28] No space left" in said


def test_unknown_fields_and_questions_are_kept_and_another_format_refused():
    """HT-R-012, HT-R-014: a newer release's file stays readable, and
    nothing in it is lost."""
    entry = {"file": str(KEPT_AT), "sha256": "a" * 64, "added": 1}
    fields = {**form(later="x", key=entry), "added": {"by": "a newer release"}}
    host = machine("a.example", str(KEY_FILE), "y")
    host.plant_dir(FILES.directory, mode=0o700)
    host.plant(FILES.answers, json.dumps(fields).encode() + b"\n")
    assert install(host)[1] == 0
    fields["answers"] |= {
        "public_name": "a.example",
        "key": {**entry, "sha256": DIGEST},
    }
    assert saved(host) == fields
    host.plant(FILES.answers, json.dumps({**fields, "format": 2}).encode() + b"\n")
    with pytest.raises(Refused, match="format is not 1.*use that release's tool"):
        questions.load(host.durable(), FILES)


def test_a_question_that_was_text_in_an_older_release_is_saved_as_a_file():
    """HT-R-012: the older entry gives way to the new one."""
    host = machine(str(KEY_FILE), "y")
    host.plant_dir(FILES.directory, mode=0o700)
    host.plant(FILES.answers, json.dumps(form(key="text")).encode() + b"\n")
    assert install(host, key())[1] == 0
    assert saved(host) == form(key={"file": str(KEPT_AT), "sha256": DIGEST})
    # Kept in place, the file has no entry: a text could not be given back.
    host = machine("", "y")
    host.plant_dir(FILES.directory, mode=0o700)
    host.plant(FILES.answers, json.dumps(form(key="text")).encode() + b"\n")
    assert install(host, key(in_place="the key"))[1] == 0
    assert saved(host) == form()


def test_a_file_the_product_keeps_nowhere_is_not_saved():
    """HT-R-011: there is no place to record."""
    host = machine(str(KEY_FILE), "y")
    assert install(host, key(destination=None))[1] == 0
    assert saved(host) == form()


def test_answers_too_large_to_read_again_are_refused_with_nothing_written():
    """HT-R-012: nothing is saved that a later run would refuse."""
    host = machine()
    answers = {"public_name": questions.Answer("x" * questions.LIMIT, "x")}
    with pytest.raises(Refused, match="Nothing was changed"):
        save(host, answers)
    assert host.stat(FILES.directory) is None


def test_an_answers_file_alone_is_not_an_installed_server():
    """HT-R-012: ``state.json`` still counts as missing."""
    host = machine("a.example", "y")
    assert install(host, name())[1] == 0
    assert host.names(FILES.directory) == ["answers.json"]
    with pytest.raises(FileNotFoundError):
        statefiles.read_state(host.durable(), FILES)
    assert FILES.answers in FILES.written


# Defects of a product's module.


@pytest.mark.parametrize(
    "make",
    [
        lambda: Question("Public-Name", "x", "x", check_name),
        lambda: Question("name\n", "x", "x", check_name),
        lambda: name(what=""),
        lambda: name(check=None),
        lambda: name(text="two\nlines"),
        lambda: name(text="\ud800"),
        lambda: name(text="é" * 151),
        lambda: name(default=1),
        lambda: name(secret=True),
        lambda: name(in_place="x"),
        lambda: name(destination=KEPT_AT),
        lambda: name(missing="make one"),
        lambda: key(missing="\n"),
        lambda: name(fixed="no default to keep"),
        lambda: name(default="a.b", fixed=""),
        lambda: key(default="x"),
        lambda: key(file="yes"),
        lambda: key(in_place="two\nlines"),
        lambda: key(destination="credentials/key"),
        lambda: key(fixed="nothing in place"),
        lambda: key(same=bool),
        lambda: name(same="x"),
        lambda: Checked("x", "two\nlines"),
        lambda: Checked("x", "x", "a bare string"),
        lambda: Checked("x", "x", (b"bytes",)),
    ],
)
def test_a_malformed_question_is_a_defect(make):
    """HT-R-010: so is what a check returns."""
    with pytest.raises(ValueError):
        make()


def test_two_questions_of_one_id_are_a_defect():
    """HT-R-012: an answers file could not tell them apart."""
    with pytest.raises(ValueError, match="the same id"):
        questions.given(machine().durable(), GIVEN, [name(), name()])


@pytest.mark.parametrize(
    "returned", [None, "a.b", Checked(b"bytes", "x"), Checked("two\nlines", "x")]
)
def test_a_check_that_returns_something_else_stops_the_run(returned):
    """HT-R-010: a text answer's value is text, which the file can hold and
    an answers file may give back."""
    host = machine("a.b")
    _, status, said = install(host, name(check=lambda given: returned))
    assert (status, unchanged(host)) == (1, True)
    assert "failed unexpectedly (TypeError): this is a fault of the tool" in said
