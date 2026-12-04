"""The test server itself: concurrent requests on the browser tests' database.

Django's live server lets every request thread share an in-memory database's
one connection, so two requests at once broke each other's transactions ("no
such savepoint") and a browser test failed now and then with a 500 from
``/session/state``. The browser conftest gives these tests a database file
(``django_db_modify_db_settings``), so each request thread has its own
connection, as in production.
"""

import logging
import threading
import urllib.error
import urllib.request
from datetime import timedelta

import pytest

from parishkit.sync.accounts import sessions

from .conftest import ENGINES

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)


def an_earlier_tests_route_task(record):
    """Whether ``record`` is asyncio's report of a task destroyed while
    pending, which is how an earlier test's leftover Playwright route task
    shows up in whichever test the garbage collector runs in (#2618; the
    leak itself is #2645): the message's second line names the task, a
    coroutine of Playwright's. Any other asyncio error is not this."""
    message = record.getMessage()
    return (
        record.name == "asyncio"
        and message.startswith("Task was destroyed but it is pending")
        and "playwright" in message
    )


def test_concurrent_requests_all_succeed(app, page, monkeypatch, caplog):
    """Four threads of signed-in requests, each renewing the session (a
    write in its own transaction), all answer 200 with nothing logged as
    an error (an earlier test's destroyed route task aside)."""
    monkeypatch.setattr(sessions, "RENEW_EVERY", timedelta(0))
    app.sign_in(page.context)
    cookie = next(
        c for c in page.context.cookies() if c["name"] == app_session_cookie()
    )
    header = f"{cookie['name']}={cookie['value']}"
    codes = []

    def requests() -> None:
        """Twenty Dashboard requests in a row."""
        for _ in range(20):
            asked = urllib.request.Request(app.url("/"), headers={"Cookie": header})
            try:
                with urllib.request.urlopen(asked, timeout=10) as answer:
                    codes.append(answer.status)
            except urllib.error.HTTPError as error:
                codes.append(error.code)
            except OSError as error:  # a timeout or a dropped connection
                codes.append(repr(error))

    with caplog.at_level(logging.ERROR):
        # Daemon threads with a timeout on every request: a server that
        # hangs fails the test and never keeps pytest from exiting.
        threads = [threading.Thread(target=requests, daemon=True) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
    assert not any(thread.is_alive() for thread in threads)
    assert codes == [200] * 80
    assert [
        r.getMessage()
        for r in caplog.records
        if r.levelno >= logging.ERROR and not an_earlier_tests_route_task(r)
    ] == []


def app_session_cookie() -> str:
    """The session cookie's name in these tests."""
    from django.conf import settings

    return settings.SESSION_COOKIE_NAME
