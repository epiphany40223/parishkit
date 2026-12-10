"""The installer's questions at the terminal and the portal's DNS name
(tier L, task 7.1e1).

``Installer.ask`` is the one place the installer asks anything (B-13,
B-14): the install log records that the question was asked, never the
answer, and a question that cannot be asked or is not answered refuses
before any change (R-REF-12, R-REF-15), each through ``refused``.

The name (B-12, B-20): ``--host``'s, else the installed one, else asked
for once; then resolved with ``getent ahosts``, whose answer is read
strictly (R-REF-10) and never shown.
"""

import re
import signal

import pytest

from parishkit.sync.host import installer as tool
from parishkit.sync.host import state
from parishkit.sync.host.supervise import (
    BadAnswer,
    Interrupted,
    NoTerminal,
    Unanswered,
)

from .fakepodman import Outcome
from .test_command import FIELDS, failing_log
from .test_installer import free, installer_run, log_of
from .test_installer_state import HELD_NOTE, RESOLVES, host_with, passes, refused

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


def test_a_questions_tries_are_logged_and_never_said(got):
    # The host notes how many tries a question took through the log
    # alone: standard output may be the very terminal that took none.
    host = host_with()
    tried = "The question for the confirmation was tried 3 times."

    def answer(what, text, limit=600.0, record=None):
        """Note the tries as the real host does, then answer."""
        record(tried)
        return "yes"

    host.answer = answer
    assert refused(host) == "Nothing was changed.\n" and got == ["yes"]
    logged = [line.partition(" ")[2] for line in log_of(host).splitlines()]
    assert logged == [ASKING, tried, "Nothing was changed."]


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


# The portal's name (B-12).

OTHER = (*RESOLVES[:2], "portal.example.net")
QUESTION = (
    "the portal's DNS name",
    "The portal's public DNS name (it must already point at this machine): ",
    600.0,
)
# The confirmation's question, after a name's (test_installer_confirm):
# it ends pointing at the changes the summary lists, and the log's copy.
LISTED = (
    ", making the changes listed above (they are also in "
    "/var/log/parishkit-sync/install.log)? [y/N] "
)
AGAIN, FIRST = (
    (
        "the confirmation",
        f"Install Sync sync-v1.2.3 {kind}, {where}{LISTED}",
        600.0,
    )
    for kind, where in (
        ("again", "for the portal at sync.example.org"),
        ("for the first time", "for the portal at portal.example.net"),
    )
)


def resolved(host):
    """The names the run asked getent to resolve, each by its whole
    call, which must be bounded as every lookup."""
    calls = [call for call in host.calls if call.argv[1] == "ahosts"]
    assert all((call.limit, call.grace) == (60.0, 10.0) for call in calls)
    return [call.argv for call in calls]


@pytest.mark.parametrize("installed", [FIELDS, None])
def test_the_name_is_hosts_else_the_installed_one_else_asked_for_once(installed):
    # --host wins, lowercased, over the installed name and any question.
    host = host_with(installed)
    host.answers = []
    passes(host, "--host", "Portal.Example.NET", "--yes")
    assert (resolved(host), host.asked) == ([OTHER], [])
    host = host_with(installed)
    if installed:
        # A run again keeps the installed name, unasked: only the
        # confirmation is asked, and with --yes nothing is.
        host.answers = []
        passes(host)
        passes(host, "--yes")
        assert (resolved(host), host.asked) == ([RESOLVES, RESOLVES], [AGAIN])
    else:
        host.answers = [" Portal.Example.NET  "]
        passes(host)
        assert (resolved(host), host.asked) == ([OTHER], [QUESTION, FIRST])
        # A typed name is said and logged only as it was normalised.
        assert not re.search(r"Portal|NET|net  ", log_of(host))
    # Last but for systemd's jobs once more, after the confirmation,
    # dpkg's look and release.json's download.
    assert host.calls[-4].argv == resolved(host)[-1]


def test_yes_on_a_first_install_needs_host_and_asks_nothing():
    host = host_with(None)
    assert refused(host, "--yes") == (
        "--yes asks nothing, and on a first install the portal's DNS name "
        "would be asked for. Nothing was changed. Give it: --host NAME.\n"
    )
    assert (resolved(host), host.asked) == ([], [])


# The rule, as every refusal of a name states it.
RULE = (
    "two labels or more, the last starting with a letter, and not a "
    "special-use name such as .local, .internal or .arpa"
)
KEPT = (
    "The installed portal's name, {}, is not a public DNS name (" + RULE + "), "
    "so this installer does not keep it. Nothing was changed. Give the "
    "portal's name: --host NAME.\n"
)


@pytest.mark.parametrize(
    "kept", ["localhost", "10.0.0.1", "sync.example.0rg", "sync.local"]
)
def test_an_installed_name_host_would_not_take_refuses_saying_to_give_host(kept):
    # state.json's own rule takes these; --host's does not (Q7).
    host = host_with({**FIELDS, "host": kept})
    assert state.HOSTNAME.fullmatch(kept) and not tool.public(kept)
    assert refused(host) == KEPT.format(kept)
    assert (resolved(host), host.asked) == ([], [])
    passes(host, "--host", "portal.example.net")


NO_NAME = (
    "The portal's DNS name must be a public DNS name (" + RULE + "), such as "
    "sync.example.org. {}. Nothing was changed. Run the installer again, or "
    "give --host NAME.\n"
)
# Special-use names (N-1), judged by the last label alone: RFC 6761,
# RFC 6762, RFC 7686, RFC 9476, ICANN's .internal, and RFC 3172's arpa.
SPECIAL = [
    *("sync.localhost", "sync.local", "portal.internal", "sync.test"),
    *("sync.example", "sync.invalid", "sync.onion", "sync.alt"),
    *("home.arpa", "sync.home.arpa", "myhome.arpa", "10.0.0.10.in-addr.arpa"),
]


@pytest.mark.parametrize("name", SPECIAL)
def test_a_special_use_name_refuses_given_typed_or_installed(name):
    with pytest.raises(tool.Usage) as usage:
        tool.parse(["--host", name.upper()])
    assert str(usage.value) == (
        f"--host takes the portal's public DNS name ({RULE}), such as "
        f"sync.example.org, not {name.upper()}."
    )
    host = host_with(None)
    host.answers = [name]
    assert refused(host) == NO_NAME.format("What was typed is not one")
    host = host_with({**FIELDS, "host": name})
    assert refused(host) == KEPT.format(name)
    assert resolved(host) == []


@pytest.mark.parametrize(
    "name",
    [
        *("test.example.org", "sync.internal.example.org", "arpa.example.org"),
        *("local.example.net", "home.arpa.example.org", "sync.localhost.org"),
    ],
)
def test_a_name_only_near_a_special_use_one_is_taken(name):
    assert tool.public(name) and tool.typed_name(name.upper()) == name
    assert tool.parse(["--host", name]) == {"host": name}


@pytest.mark.parametrize(
    ("typed", "wrong"),
    [
        (None, "None was given"),
        ("", "None was given"),
        ("   ", "None was given"),
        ("localhost", "What was typed is not one"),
        ("203.0.113.7", "What was typed is not one"),
        ("portal.example.net\r", "What was typed is not one"),
        ("\tportal.example.net", "What was typed is not one"),
        ("portal.example.net;reboot", "What was typed is not one"),
        ("\x1b[2Jportal.example.net", "What was typed is not one"),
        # Lowercasing must not be what makes a name pass: the Kelvin sign.
        ("portal.example.\u212aom", "What was typed is not one"),
        ("portal .example.net", "What was typed is not one"),
        ("a" * 250 + ".net", "What was typed is not one"),
    ],
)
def test_a_typed_name_that_is_not_one_refuses_unechoed_and_is_not_asked_again(
    typed, wrong
):
    host = host_with(None)
    host.answers = [typed]
    assert refused(host) == NO_NAME.format(wrong)
    assert (resolved(host), host.asked) == ([], [QUESTION])
    # Nothing of the answer is said or logged (the refusal is all).
    for part in ("reboot", "[2J", "aaaa", "203.0.113.7", "localhost"):
        assert part not in log_of(host)


def test_a_typed_name_that_does_not_resolve_is_named_only_as_normalised():
    host = host_with(None)
    host.answers = ["  Other.Example.ORG "]
    out = refused(host)
    assert out == UNKNOWN.replace("portal.example.net", "other.example.org") + "\n"
    assert not re.search(r"Other|ORG|  other|org \n", out + log_of(host))
    assert resolved(host) == [(*RESOLVES[:2], "other.example.org")]


def test_a_name_that_cannot_be_asked_for_refuses_saying_to_give_host():
    host = host_with(None)
    host.answers = [NoTerminal("the portal's DNS name needs the terminal")]
    assert refused(host) == (
        "The portal's DNS name needs the terminal. Nothing was changed. To "
        "install without being asked, give --host NAME.\n"
    )
    assert (resolved(host), host.asked) == ([], [QUESTION])


def test_the_name_is_asked_for_last_of_a_host_no_other_check_refuses():
    host = host_with(None)
    host.answers = []
    host.space[0] = (536870912, 1)
    assert "MiB free, and this run needs" in refused(host)
    assert host.asked == []


# Its resolution (B-12, B-20, R-REF-10).

UNKNOWN = (
    "portal.example.net does not resolve from this host (getent ahosts ended "
    "with status 2, which it gives for a name that does not exist and for a "
    "resolver that failed alike). Nothing was changed. Check the name for a "
    "typo, point its DNS record at this machine, or check this machine's DNS "
    "settings (an entry for the name in /etc/hosts also passes this check); then "
    "run the installer again."
)
UNTOLD = (
    "Could not tell whether portal.example.net resolves from this host "
    "(getent ahosts: {}). Nothing was changed."
)
EMPTY = "its answer is empty or does not end with a line's end"
LINE_2 = "line 2 of its answer is not an address's"
GOOD = b"203.0.113.8     STREAM evil\x1b[2J\n"


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize(
    ("outcome", "said"),
    [
        (None, UNKNOWN),
        (Outcome(2, b"evil\x1b[2J\n"), UNKNOWN),
        (Outcome(2, GOOD), UNKNOWN),
        (Outcome(1, GOOD), UNTOLD.format("getent exited with status 1")),
        (Outcome(3, b"evil\n"), UNTOLD.format("getent exited with status 3")),
        (Outcome(-9), UNTOLD.format("getent exited with status -9")),
        (
            Outcome(timed_out=True, output=GOOD),
            UNTOLD.format("it did not finish within its limit"),
        ),
        (
            Outcome(overflowed=True),
            UNTOLD.format("it wrote more output than its limit, so it was stopped"),
        ),
        (Outcome(0), UNTOLD.format(EMPTY)),
        (Outcome(0, b"\n"), UNTOLD.format("line 1 of its answer is not an address's")),
        (Outcome(0, GOOD[:-1]), UNTOLD.format(EMPTY)),
        (Outcome(0, GOOD + b"203.0.113.8"), UNTOLD.format(EMPTY)),
        *(
            (Outcome(0, GOOD + line), UNTOLD.format(LINE_2))
            for line in (
                b"\n",
                b"203.0.113.8\n",
                b"203.0.113.8 TCP\n",
                b"203.0.113.8 STREAMS\n",
                b"203.0.113.8\tSTREAM\n",
                b" 203.0.113.8 STREAM\n",
                b"203.0.113.8 STREAM evil 2\n",
                b"203.0.113.256 STREAM\n",
                b"evil STREAM\n",
                b"2001:db8::g DGRAM\n",
                b"203.0.113.8%2 RAW\n",
                b"fe80::1% STREAM\n",
                b"fe80::1%eth0%2 STREAM\n",
                b"203.0.113.8/32 STREAM\n",
                b"portal.example.net has address 203.0.113.8\n",
            )
        ),
    ],
)
def test_a_name_that_does_not_resolve_or_cannot_be_told_refuses(outcome, said, held):
    host = host_with(held=held)
    if outcome is None:
        del host.getent.names["portal.example.net"]
    else:
        host.getent.scripted["ahosts"] = [outcome]
    out = refused(host, "--host", "portal.example.net")
    assert out.startswith(said) and (held or out == f"{said}\n")
    # Nothing getent wrote is said: its words are the resolver's.
    assert "evil" not in out and "203.0.113" not in out
    assert resolved(host) == [OTHER]


@pytest.mark.parametrize(
    "answer",
    [
        # Any well-formed address passes, and none is judged (B-20):
        # the host's own name by /etc/hosts, a link-local address with
        # its scope, the unspecified one; with or without a name.
        b"127.0.1.1       STREAM portal.example.net\n127.0.1.1       DGRAM  \n",
        b"::1             RAW    \n",
        b"fe80::1%2       STREAM x\n0.0.0.0 DGRAM\n",
        b"fe80::1%eth0 STREAM portal.example.net\n",
        b"2001:DB8::7 STREAM\n::ffff:203.0.113.8 RAW \n",
    ],
)
def test_any_well_formed_address_resolves_whatever_it_is(answer):
    host = host_with()
    host.getent.scripted["ahosts"] = [Outcome(0, answer)]
    passes(host, "--host", "portal.example.net")
    assert resolved(host) == [OTHER]
