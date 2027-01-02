"""The shared notification interface and its Slack back-end."""

import inspect
import logging
import sys
import types

import pytest

from parishkit.logging import NotifierLogHandler
from parishkit.notify.base import Notifier
from parishkit.notify.slack import SlackNotifier


class Recorder(Notifier):
    """A notifier that records messages, or fails when told to."""

    service = "Test service"
    destination = "inbox test"

    def __init__(self, fail=None):
        self.sent = []
        self.fail = fail

    def send(self, text):
        """Record ``text`` or raise the configured failure."""
        if self.fail:
            raise self.fail
        self.sent.append(text)


@pytest.fixture
def api_warnings():
    """Messages logged on parishkit.api, recorded on that logger itself.

    Recording there, not through caplog's root handler, keeps these tests
    independent of whether earlier tests left the parishkit logger
    propagating.
    """
    records = []
    recorder = logging.Handler(logging.WARNING)
    recorder.emit = records.append
    api = logging.getLogger("parishkit.api")
    api.addHandler(recorder)
    yield lambda: [r.getMessage() for r in records]
    api.removeHandler(recorder)


@pytest.fixture
def fake_slack(monkeypatch):
    """A fake slack_sdk whose WebClient records posts."""
    posts = []

    class WebClient:
        def __init__(self, token):
            self.token = token

        def chat_postMessage(self, **kwargs):
            posts.append(kwargs)

    module = types.ModuleType("slack_sdk")
    module.WebClient = WebClient
    monkeypatch.setitem(sys.modules, "slack_sdk", module)
    return posts


def test_notifier_is_abstract():
    """A back-end must implement send."""
    with pytest.raises(TypeError):
        Notifier()


def test_slack_notifier_posts_to_its_channel(fake_slack):
    """Slack sends the text to the channel and names it for diagnostics."""
    notifier = SlackNotifier(token="xoxb-t", channel="#ops")
    notifier.send("hello")
    assert fake_slack == [{"channel": "#ops", "text": "hello"}]
    assert (notifier.service, notifier.destination) == ("Slack API", "channel #ops")
    assert "xoxb-t" not in notifier.destination


def test_slack_notifier_waits_as_long_as_ever_unless_told(monkeypatch):
    """Only a caller that gives a time limit changes anything for Slack's
    client: the CLI tools' one is built with the token alone. It is given by
    name, so that no older call can set it by accident."""
    built = []
    module = types.ModuleType("slack_sdk")
    module.WebClient = lambda **kwargs: built.append(kwargs)
    monkeypatch.setitem(sys.modules, "slack_sdk", module)
    SlackNotifier(token="t", channel="#ops")
    SlackNotifier(token="t", channel="#ops", timeout=10)
    assert built == [{"token": "t"}, {"token": "t", "timeout": 10}]
    kind = inspect.signature(SlackNotifier.__init__).parameters["timeout"]
    assert (kind.kind, kind.default) == (inspect.Parameter.KEYWORD_ONLY, None)


def test_slacks_own_client_takes_the_time_limit():
    """The same with the real ``slack_sdk``, which asks nobody until it posts."""
    assert SlackNotifier(token="t", channel="#ops").client.timeout == 30
    assert SlackNotifier(token="t", channel="#ops", timeout=10).client.timeout == 10


def test_slack_notifier_failure_propagates(monkeypatch):
    """The notifier raises; reporting is the caller's job."""
    module = types.ModuleType("slack_sdk")

    class WebClient:
        def __init__(self, token):
            pass

        def chat_postMessage(self, **kwargs):
            raise RuntimeError("down")

    module.WebClient = WebClient
    monkeypatch.setitem(sys.modules, "slack_sdk", module)
    with pytest.raises(RuntimeError, match="down"):
        SlackNotifier(token="t", channel="#ops").send("x")


def test_log_handler_works_with_any_notifier():
    """The logging handler sends formatted records through the interface."""
    notifier = Recorder()
    handler = NotifierLogHandler(notifier)
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    logger = logging.getLogger("test.notify.any")
    logger.addHandler(handler)
    try:
        logger.error("boom")
    finally:
        logger.removeHandler(handler)
    assert notifier.sent == ["ERROR boom"]


def test_log_handler_reports_failures_by_service(api_warnings):
    """A failing notifier is reported with its service and destination."""
    handler = NotifierLogHandler(Recorder(fail=RuntimeError("nope")))
    record = logging.LogRecord("t", logging.ERROR, __file__, 1, "m", (), None)
    handler.emit(record)
    assert api_warnings() == ["Test service request failed for inbox test: nope"]


def test_failure_report_survives_a_notifier_without_names(api_warnings):
    """A back-end that forgot service/destination still cannot break logging."""

    class Bare(Notifier):
        def send(self, text):
            raise RuntimeError("down")

    handler = NotifierLogHandler(Bare())
    record = logging.LogRecord("t", logging.ERROR, __file__, 1, "m", (), None)
    handler.emit(record)  # must not raise
    assert api_warnings() == ["Bare request failed for its destination: down"]
