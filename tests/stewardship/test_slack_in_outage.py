"""A Slack message that never left is "not sent"; any other doubt stays (#4274).

Each test runs a real Slack helper as a process, with the real HTTP library
and TLS, and really kills it through the parent's own code. Its Slack is a
thread on this machine (``outage_slack_helper.py``). What must never happen is
the reverse: a request that Slack may have, counted as not sent, since that one
is posted again.
"""

import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from parishkit.stewardship import provider_checks, readiness_delivery_process
from parishkit.stewardship.data_report import SLACK_HELPERS
from parishkit.stewardship.operational_delivery_process import (
    slack_answers,
    submit_operational_slack,
)
from parishkit.stewardship.readiness_delivery import DeliveryOutcome
from parishkit.stewardship.readiness_notification_process import submit_notification

from . import test_operational_delivery, test_readiness_notification
from .family_mail_session_fakes import CHILD_PATH
from .test_unsent_in_outage import Outage

SCRIPT = Path(__file__).with_name("outage_slack_helper.py")
# Every program that posts to Slack: how its parent submits, and a message.
SENDERS = {
    "operational_slack_worker": (
        submit_operational_slack,
        test_operational_delivery.slack,
    ),
    "readiness_notification_worker": (
        submit_notification,
        test_readiness_notification.notification,
    ),
}
# Where a helper ends, and how, with nothing of the request sent.
BEFORE = [
    ("lookup", "hang"),
    ("lookup", "exit"),
    ("lookup", "fail"),
    ("connect", "fail"),
    ("tls", "hang"),
    ("tls", "exit"),
    ("tls", "fail"),
    ("authority", "fail"),
]
# From the report on, whether or not Slack got the request.
AFTER = [
    ("half", "hang"),
    ("half", "exit"),
    ("reported", "hang"),
    ("reported", "exit"),
    ("request", "hang"),
    ("request", "exit"),
    ("request", "fail"),
]


@pytest.fixture(scope="module")
def certificate():
    """A certificate for Slack's name that signs itself, and its key."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic")])
    now = datetime.now(UTC)
    signed = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("slack.com")]), critical=False
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    return signed.public_bytes(pem) + key.private_bytes(
        pem,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


@pytest.fixture
def outage(tmp_path, monkeypatch, certificate):
    """The stand-ins in the place of both Slack helpers."""
    value = Outage(tmp_path)
    (tmp_path / "slack.pem").write_bytes(certificate)

    def spawn(args, **pipes):
        """Start the stand-in for the helper that ``args`` name."""
        return subprocess.Popen(
            [sys.executable, str(SCRIPT), str(tmp_path), args[-1].rsplit(".", 1)[-1]],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            env={"PYTHONPATH": CHILD_PATH},
        )

    clock = SimpleNamespace(monotonic=value.monotonic, sleep=time.sleep)
    for module in (provider_checks, readiness_delivery_process):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(readiness_delivery_process, "start_child", spawn)
    return value


def post(helper):
    """Post one message as ``helper``'s own parent does."""
    submit, sample = SENDERS[helper]
    return submit(b"synthetic-token", sample(), seconds=30, check=lambda: None)


def test_every_slack_helper_is_covered():
    """A new Slack helper must report, and be tested here."""
    assert set(SENDERS) == SLACK_HELPERS


@pytest.mark.parametrize("helper", sorted(SENDERS))
def test_the_report_comes_before_the_request(outage, helper):
    """Once, on the one connection there is, and Slack then accepts."""
    assert post(helper) is DeliveryOutcome.ACCEPTED
    assert outage.events() == ["start", "lookup", "report", "request"]


@pytest.mark.parametrize("helper", sorted(SENDERS))
@pytest.mark.parametrize("stage,how", BEFORE)
def test_before_the_request_nothing_was_sent(outage, helper, stage, how):
    """The name, the connection, TLS and the certificate come first."""
    outage.script(stage, how)
    assert post(helper) is DeliveryOutcome.NOT_SENT
    assert f"{'fail' if how == 'fail' else 'end'} {stage}" in outage.events()
    assert not {"report", "request"} & set(outage.events())


@pytest.mark.parametrize("helper", sorted(SENDERS))
@pytest.mark.parametrize("stage,how", AFTER)
def test_from_the_report_on_it_stays_unknown(outage, helper, stage, how):
    """Also when the connection breaks before an answer. ``reported`` is the
    race: nothing was sent yet, but only the report counts."""
    outage.script(stage, how)
    assert post(helper) is DeliveryOutcome.UNKNOWN
    assert "report" in outage.events()
    assert ("request" in outage.events()) is (stage == "request")


@pytest.mark.parametrize("helper", sorted(SENDERS))
def test_a_helper_that_cannot_report_sends_nothing(outage, helper):
    """Its parent is gone, or the pipe is broken."""
    outage.script("refused")
    assert post(helper) is DeliveryOutcome.NOT_SENT
    assert outage.events() == ["start", "lookup", "report"]


@pytest.mark.parametrize("stage,how", [("never", "hang"), *BEFORE])
def test_the_look_before_a_waiting_alert_never_posts(outage, stage, how):
    """It makes the same connection and sends no request."""
    outage.script(stage, how)
    answers = slack_answers(seconds=15)
    assert answers is (stage == "never")
    assert not {"report", "request"} & set(outage.events())
