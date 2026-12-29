"""An email whose helper ended before ``DATA`` is unsent, never uncertain (#4267).

Each test runs the real helper programs as processes and really kills them
through the parent's own code. The name lookup and the relay are fakes
(``outage_mail_helper.py``), so there is no network. What must never happen is
the reverse: an email the relay may have, counted as unsent.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from parishkit.stewardship import (
    family_delivery_process,
    provider_checks,
    readiness_delivery_process,
)
from parishkit.stewardship.data_report import (
    HELPERS,
    SLACK_HELPERS,
    DataReportFailed,
    report_data,
)
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryResult,
    ProviderHealth,
)
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryStatus as Status,
)
from parishkit.stewardship.family_delivery_process import (
    FamilyMailSession,
    submit_digest,
    submit_family,
    submit_weekly,
)
from parishkit.stewardship.operational_delivery_process import (
    submit_operational_mail,
    submit_security_mail,
)
from parishkit.stewardship.readiness_delivery import DeliveryOutcome
from parishkit.stewardship.readiness_delivery_process import (
    _submit_private,
    submit_sample,
)

from . import (
    test_digest_delivery,
    test_family_delivery,
    test_operational_delivery,
    test_readiness_delivery,
    test_security_delivery,
    test_weekly_delivery,
)
from .family_mail_session_fakes import CHILD_PATH

SCRIPT = Path(__file__).with_name("outage_mail_helper.py")
KEY = b"synthetic-key"
# Every program that sends an email: how its parent submits, and an email.
SENDERS = {
    "readiness_delivery_worker": (submit_sample, test_readiness_delivery.sample),
    "family_delivery_worker": (submit_family, test_family_delivery.sample),
    "digest_delivery_worker": (submit_digest, test_digest_delivery.sample),
    "weekly_delivery_worker": (submit_weekly, test_weekly_delivery.sample),
    "operational_mail_worker": (
        submit_operational_mail,
        test_operational_delivery.mail,
    ),
    "security_mail_worker": (submit_security_mail, test_security_delivery.mail),
}
# Where a helper ends, and whether the email is then certainly unsent.
BEFORE = ("lookup", "mail", "rcpt", "refused")
AFTER = ("half", "reported", "data", "content")


class Outage:
    """Scripted helpers, and a clock that passes the limit once one hangs."""

    def __init__(self, directory):
        self.directory = directory
        self.script("never")

    def script(self, stage, how="hang"):
        """Let the helpers end at ``stage``; forget the events so far."""
        (self.directory / "stage").write_text(stage)
        (self.directory / "how").write_text(how)
        (self.directory / "events.jsonl").write_text("")

    def events(self):
        """What the helpers did since ``script``."""
        text = (self.directory / "events.jsonl").read_text()
        return [json.loads(line) for line in text.splitlines()]

    def monotonic(self):
        """The real clock, far past any limit once a helper hangs, so no test
        waits for a limit or depends on how fast a helper starts. A helper that
        ends by itself keeps the real clock, so the parent doesn't kill it."""
        hangs = (self.directory / "how").read_text() == "hang" and any(
            str(event).startswith("end ") for event in self.events()
        )
        return time.monotonic() + (100 if hangs else 0)

    def spawn(self, helper, *options, **pipes):
        """Start the stand-in for ``helper``."""
        return subprocess.Popen(
            [sys.executable, str(SCRIPT), str(self.directory), helper, *options],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            env={"PYTHONPATH": CHILD_PATH},
        )

    def session(self, helper="family_delivery_worker"):
        """A batched session of stand-ins."""
        return FamilyMailSession(
            spawn=lambda: self.spawn(helper, "--session"), helper=helper
        )


@pytest.fixture
def outage(tmp_path, monkeypatch):
    """The stand-ins in the place of every one-email helper."""
    value = Outage(tmp_path)
    clock = SimpleNamespace(monotonic=value.monotonic, sleep=time.sleep)
    for module in (
        provider_checks,
        readiness_delivery_process,
        family_delivery_process,
    ):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(
        readiness_delivery_process,
        "start_child",
        lambda args, **pipes: value.spawn(args[-1].rsplit(".", 1)[-1]),
    )
    return value


def send(helper, **options):
    """Submit one email as ``helper``'s own parent does; its outcome's word."""
    submit, sample = SENDERS[helper]
    settings = (
        test_readiness_delivery.SETTINGS
        if helper == "readiness_delivery_worker"
        else test_family_delivery.SETTINGS
    )
    result = submit(
        KEY,
        settings,
        sample(),
        **({"seconds": 30, "check": lambda: None} | options),
    )
    return result if helper == "readiness_delivery_worker" else result.status


def words(helper):
    """The two outcomes, unsent and uncertain, in ``helper``'s own words."""
    if helper == "readiness_delivery_worker":
        return DeliveryOutcome.NOT_SENT, DeliveryOutcome.UNKNOWN
    return Status.UNAVAILABLE, Status.UNKNOWN


def test_every_mail_helper_is_covered():
    """A new mail helper must report, and be tested here. The Slack helpers
    are tested in ``test_slack_in_outage.py``."""
    assert set(SENDERS) == HELPERS - SLACK_HELPERS


@pytest.mark.parametrize("helper", sorted(SENDERS))
@pytest.mark.parametrize("stage", ["lookup", "data"])
def test_each_helper_that_hangs(outage, helper, stage):
    """Killed in the name lookup, the email is unsent; killed once the relay
    has DATA, it is uncertain. For every kind of email."""
    outage.script(stage)
    unsent, uncertain = words(helper)
    assert send(helper) is (unsent if stage == "lookup" else uncertain)
    assert f"end {stage}" in outage.events()
    assert ("DATA" in outage.events()) is (stage == "data")


@pytest.mark.parametrize("helper", sorted(SENDERS))
def test_each_helper_reports_before_data(outage, helper):
    """The report comes first, once, and the email is then accepted."""
    assert str(send(helper)) == "accepted"
    assert outage.events() == ["start", "report", "DATA", "content"]


@pytest.mark.parametrize("how", ["hang", "exit"])
@pytest.mark.parametrize("stage", [*BEFORE, *AFTER])
@pytest.mark.parametrize(
    "helper", ["family_delivery_worker", "readiness_delivery_worker"]
)
def test_one_email_at_every_stage(outage, helper, stage, how):
    """``reported`` is the race: the helper is killed between its report and
    DATA. Nothing was sent, but only the report counts, so it is uncertain."""
    outage.script(stage, how)
    unsent, uncertain = words(helper)
    assert send(helper) is (unsent if stage in BEFORE else uncertain)
    assert ("DATA" in outage.events()) is (stage in ("data", "content"))


@pytest.mark.parametrize("how", ["hang", "exit"])
@pytest.mark.parametrize("stage", [*BEFORE, *AFTER])
@pytest.mark.parametrize("kept", [False, True])
def test_the_batched_helper_at_every_stage(outage, stage, how, kept):
    """The same on a new connection and on a kept one. The helper is reaped
    each time, and the next email goes out over a new one."""
    session = outage.session()
    if kept and stage != "lookup":
        assert send("family_delivery_worker", session=session) is Status.ACCEPTED
    outage.script(stage, how)
    status = send("family_delivery_worker", session=session)
    assert status is (Status.UNAVAILABLE if stage in BEFORE else Status.UNKNOWN)
    assert ("DATA" in outage.events()) is (stage in ("data", "content"))
    assert session.process is None and not session.retiring
    outage.script("never")
    assert send("family_delivery_worker", session=session) is Status.ACCEPTED
    assert outage.events() == ["start", "report", "DATA", "content"]
    session.close()


def test_leader_emails_have_the_same_batched_report(outage):
    """The weekly helper's session reports as the Family helper's does."""
    session = outage.session("weekly_delivery_worker")
    outage.script("lookup")
    assert send("weekly_delivery_worker", session=session) is Status.UNAVAILABLE
    outage.script("data")
    assert send("weekly_delivery_worker", session=session) is Status.UNKNOWN
    session.close()


def test_the_real_limit_ends_a_hanging_lookup(tmp_path, monkeypatch):
    """With the real clock, where communicate() itself gives up first."""
    outage = Outage(tmp_path)
    outage.script("lookup")
    monkeypatch.setattr(
        readiness_delivery_process,
        "start_child",
        lambda args, **pipes: outage.spawn(args[-1].rsplit(".", 1)[-1]),
    )
    assert send("family_delivery_worker", seconds=2) is Status.UNAVAILABLE
    session = outage.session()
    status = send("family_delivery_worker", seconds=2, session=session)
    assert status is Status.UNAVAILABLE and "DATA" not in outage.events()
    session.close()


class Killed:
    """A one-email helper that the limit ends. Its pipe holds what it wrote
    before the kill, which only a read after the kill returns."""

    def __init__(self, rest):
        self.rest, self.returncode, self.killed = rest, None, False
        self.stdin = self.stdout = None
        self.calls = 0

    def communicate(self, input=None, timeout=None):
        self.calls += 1
        if self.calls == 1:
            raise subprocess.TimeoutExpired("synthetic", timeout)
        assert self.killed and self.returncode == -9 and input is None
        if isinstance(self.rest, Exception):
            raise self.rest
        return self.rest, None

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        self.returncode = -9


@pytest.mark.parametrize(
    "rest,unsent",
    [
        (b"", True),
        (b"data\n", False),
        (b"dat", False),
        (b"\n", False),
        (b"unknown line\n", False),
        (subprocess.TimeoutExpired("synthetic", 5), False),
        (OSError("the pipe could not be read"), False),
    ],
)
def test_what_a_killed_helper_wrote_is_read_after_the_kill(monkeypatch, rest, unsent):
    """The report may lie in the pipe when the kill comes. Only a pipe that
    was read to its end and held nothing proves that nothing was sent."""
    process = Killed(rest)
    monkeypatch.setattr(
        readiness_delivery_process, "start_child", lambda *args, **pipes: process
    )
    result = send("family_delivery_worker")
    assert result is (Status.UNAVAILABLE if unsent else Status.UNKNOWN)
    assert process.calls == 2


@pytest.mark.parametrize("rest,unsent", [(b"", True), (b"data\n", False)])
def test_a_killed_slack_helper_is_read_the_same_way(monkeypatch, rest, unsent):
    """It reports before its request, so its silence proves the same (#4274)."""
    monkeypatch.setattr(
        readiness_delivery_process, "start_child", lambda *args, **pipes: Killed(rest)
    )
    outcome = _submit_private(
        b"{}", helper="operational_slack_worker", seconds=5, check=lambda: None
    )
    assert outcome is (DeliveryOutcome.NOT_SENT if unsent else DeliveryOutcome.UNKNOWN)


class Scripted:
    """A batched helper that writes ``output`` for its first email, then ends
    its output. What it writes ``late`` lands as the kill does."""

    def __init__(self, output, late=None):
        self.read, stdin = os.pipe()
        stdout, self.write = os.pipe()
        self.stdin, self.stdout = os.fdopen(stdin, "wb"), os.fdopen(stdout, "rb")
        self.returncode, self.late = None, late
        os.write(self.write, output)
        if late is None:
            os.close(self.write)

    def poll(self):
        return self.returncode

    def kill(self):
        if self.late is not None:
            os.write(self.write, self.late)
            os.close(self.write)
        os.close(self.read)
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


RESULT = (
    json.dumps(
        {"seq": 1, "result": FamilyDeliveryResult(Status.ACCEPTED, 2).wire_payload()}
    ).encode()
    + b"\n"
)


@pytest.mark.parametrize(
    "output,status",
    [
        (b"started 1\n", Status.UNAVAILABLE),
        (b"started 1\ndata 1\n", Status.UNKNOWN),
        (b"started 1\ndata 1", Status.UNKNOWN),
        (b"started 1\nd", Status.UNKNOWN),
        (b"started 1\ndata 2\n", Status.UNKNOWN),
        (b"started 1\ndata\n", Status.UNKNOWN),
        (b"started 1\nsomething else\n", Status.UNKNOWN),
        (b"started 1\ndata 1\ndata 1\n", Status.UNKNOWN),
        (b"started 1\ndata 1\n" + RESULT, Status.ACCEPTED),
        (b"started 1\ndata 1\n" + RESULT[:-1], Status.UNKNOWN),
    ],
)
@pytest.mark.parametrize("late", [False, True])
def test_every_line_of_a_batched_helper(output, status, late):
    """Whole, half, foreign and unknown lines, whether they were read before
    the helper ended or land in the pipe at the very moment of the kill."""
    first = len(b"started 1\n")
    helper = Scripted(output[:first], output[first:]) if late else Scripted(output)
    session = FamilyMailSession(spawn=lambda: helper)
    seconds = 0.3 if late else 30
    result = send("family_delivery_worker", session=session, seconds=seconds)
    assert result is status
    if status is Status.ACCEPTED:
        # The session keeps a helper that answered; here it now ends by itself.
        helper.returncode = 0
    else:
        assert helper.returncode == -9 and session.process is None


def test_an_unread_answer_is_uncertain():
    """A pipe that fails before its end was not read to the end."""
    helper = Scripted(b"started 1\n")
    stdout = helper.stdout

    class Broken:
        """The first line arrives; then reading fails."""

        def readline(self, limit):
            line = stdout.readline(limit)
            if not line:
                raise OSError("synthetic")
            return line

        def close(self):
            stdout.close()

    helper.stdout = Broken()
    session = FamilyMailSession(spawn=lambda: helper)
    assert send("family_delivery_worker", session=session) is Status.UNKNOWN


def test_an_unsent_email_is_an_outage(outage):
    """The word and health of any outage, by which the pause, its alert and
    the free retry work; a helper ended this way is a kill in the statistics."""
    outage.script("lookup")
    session = outage.session()
    result = submit_family(
        KEY,
        test_family_delivery.SETTINGS,
        test_family_delivery.sample(),
        seconds=30,
        check=lambda: None,
        session=session,
    )
    assert result == FamilyDeliveryResult(Status.UNAVAILABLE, 2)
    assert result.health is ProviderHealth.UNAVAILABLE
    assert session.take_stats()["helper_end"] == "kill"
    session.close()


def test_a_failing_report_raises():
    """Whatever is wrong with the pipe, the caller must not send."""

    class Broken:
        def write(self, value):
            pass

        def flush(self):
            raise BrokenPipeError("private")

    with pytest.raises(DataReportFailed):
        report_data(Broken())
    with pytest.raises(DataReportFailed):
        report_data(object())
