"""Pins for the CLI tools' Slack notifications, end to end through logging.

These drive ``setup_logging`` with a fake ``slack_sdk`` module and assert
exactly what reaches Slack. They hold no reference to how the sending code is
organised, so they must pass unchanged when that code moves behind the
shared ``parishkit.notify`` interface (#2218).
"""

import logging
import sys
import types

import pytest

from parishkit.config import ConfigError
from parishkit.logging import setup_logging


class FakeWebClient:
    """Records every WebClient built and every message posted."""

    built: list[dict] = []
    posts: list[dict] = []
    attempts: list[str] = []
    fail_with: Exception | None = None

    def __init__(self, **kwargs):
        FakeWebClient.built.append(kwargs)

    def chat_postMessage(self, **kwargs):
        """Record the post, or fail as configured."""
        FakeWebClient.attempts.append(kwargs["text"])
        if FakeWebClient.fail_with is not None:
            raise FakeWebClient.fail_with
        FakeWebClient.posts.append(kwargs)


def logger_state():
    """Snapshot the handlers, level and propagation of every logger in play."""
    names = [""] + [
        name
        for name in logging.Logger.manager.loggerDict
        if name.startswith(("parishkit", "pin."))
    ]
    return {
        name: (list(log.handlers), log.level, log.propagate)
        for name in names
        for log in [logging.getLogger(name)]
    }


@pytest.fixture
def slack(monkeypatch, tmp_path):
    """Install a fake slack_sdk; return the token file to configure.

    Afterwards every logger touched is put back as it was, and handlers the
    test added are closed, so no fake Slack handler outlives its test.
    """
    FakeWebClient.built, FakeWebClient.posts, FakeWebClient.attempts = [], [], []
    FakeWebClient.fail_with = None
    module = types.ModuleType("slack_sdk")
    module.WebClient = FakeWebClient
    monkeypatch.setitem(sys.modules, "slack_sdk", module)
    token_file = tmp_path / "slack-token.txt"
    token_file.write_text("  xoxb-pinned-token \n", encoding="utf-8")
    before = logger_state()
    yield token_file
    for name, log in [(n, logging.getLogger(n)) for n in logger_state()]:
        handlers, level, propagate = before.get(name, ([], logging.NOTSET, True))
        for handler in log.handlers:
            if handler not in handlers:
                handler.close()
        log.handlers[:] = handlers
        log.setLevel(level)
        log.propagate = propagate
    FakeWebClient.fail_with = None


def configure(token_file, name, **kwargs):
    """Set up logging with Slack for logger ``name``."""
    return setup_logging(
        logger_name=name, slack_token_file=token_file, slack_channel="#alerts", **kwargs
    )


def test_client_gets_the_stripped_token(slack):
    """One WebClient is built, with the token file's trimmed contents only."""
    configure(slack, "pin.token")
    assert FakeWebClient.built == [{"token": "xoxb-pinned-token"}]


def test_message_is_the_text_line_posted_to_the_channel(slack):
    """Exactly channel and text are posted; the text is the console format."""
    logger = configure(slack, "pin.format", slack_level="ERROR")
    logger.error("disk %s is full", "/data")
    assert len(FakeWebClient.posts) == 1
    post = FakeWebClient.posts[0]
    assert set(post) == {"channel", "text"}
    assert post["channel"] == "#alerts"
    # "<asctime> ERROR pin.format: disk /data is full", never JSON.
    head, _, tail = post["text"].partition(" ERROR ")
    assert head and tail == "pin.format: disk /data is full"


def test_default_level_is_critical(slack):
    """Without a level only CRITICAL records reach Slack."""
    logger = configure(slack, "pin.default")
    logger.error("not sent")
    logger.critical("sent")
    assert [p["text"].endswith("sent") for p in FakeWebClient.posts] == [True]
    assert "not sent" not in FakeWebClient.posts[0]["text"]


def test_package_logger_names_are_compacted(slack):
    """parishkit.* loggers appear as pk.* in the Slack text, as on the console."""
    logger = configure(slack, "parishkit.pin_compact", slack_level="WARNING")
    logger.warning("hello")
    assert FakeWebClient.posts[-1]["text"].endswith("WARNING pk.pin_compact: hello")


def test_delivery_failure_warns_once_and_never_raises(slack):
    """A Slack failure is one warning on parishkit.api, not an exception."""
    logger = configure(slack, "pin.failure", slack_level="ERROR")
    FakeWebClient.fail_with = RuntimeError("slack down")
    # Record on parishkit.api itself: the parishkit logger may not propagate.
    records = []
    recorder = logging.Handler(logging.WARNING)
    recorder.emit = records.append
    api = logging.getLogger("parishkit.api")
    api.addHandler(recorder)
    try:
        logger.error("problem")  # must not raise
    finally:
        api.removeHandler(recorder)
    assert [r.getMessage() for r in records] == [
        "Slack API request failed for channel #alerts: slack down"
    ]


def test_failure_warning_does_not_loop_through_slack(slack):
    """When the failure warning itself goes to Slack, it is tried once.

    The record is attempted, then the "request failed" warning (which, for
    a parishkit.* logger at WARNING, is routed to Slack too) is attempted
    once and its own failure is not reported again.
    """
    logger = configure(slack, "parishkit.pin_loop", slack_level="WARNING")
    FakeWebClient.fail_with = RuntimeError("slack down")
    logger.error("problem")
    assert len(FakeWebClient.attempts) == 2
    assert FakeWebClient.attempts[0].endswith("ERROR pk.pin_loop: problem")
    assert FakeWebClient.attempts[1].endswith(
        "WARNING pk.api: Slack API request failed for channel #alerts: slack down"
    )


def test_missing_slack_sdk_is_a_config_error(monkeypatch, tmp_path):
    """Without slack_sdk, enabling Slack fails clearly at setup."""
    monkeypatch.setitem(sys.modules, "slack_sdk", None)
    token_file = tmp_path / "slack-token.txt"
    token_file.write_text("x", encoding="utf-8")
    with pytest.raises(ConfigError, match="slack_sdk is required for Slack logging"):
        configure(token_file, "pin.missing")


def test_no_slack_without_options(slack):
    """Without a token file and channel nothing is built or sent."""
    logger = setup_logging(logger_name="pin.none")
    logger.critical("local only")
    assert FakeWebClient.built == [] and FakeWebClient.posts == []
