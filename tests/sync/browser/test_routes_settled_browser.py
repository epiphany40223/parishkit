"""The browser conftest's route settling (``settle_routes_at_close``, #2618).

A route handler that keeps a request unanswered leaves Playwright waiting;
if its context closed with that wait still pending, the waiting task was
destroyed during a later test and asyncio logged it there as an error.
Every context the tests make now answers such a request as it closes.
These tests use contexts of their own, so they can close one and look at
what is left.
"""

import gc
import logging
import time

import pytest

from .conftest import ENGINES, visit

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)

# Starts a request the page does not wait for (its outcome is kept).
FETCH = """(url) => {
  window.pkFetch = fetch(url).then((r) => r.status, () => "failed");
}"""


def until(page, condition, limit=10):
    """Lets the page run until ``condition()`` holds, or fails at ``limit``
    seconds, saying so."""
    started = time.monotonic()
    while not condition():
        assert time.monotonic() - started < limit, f"not within {limit}s"
        page.wait_for_timeout(50)


def destroyed_tasks(caplog):
    """asyncio's records of a task destroyed while pending."""
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "asyncio" and "Task was destroyed" in r.getMessage()
    ]


def test_a_request_kept_unanswered_is_settled_when_its_context_closes(
    browser_engine, app, caplog
):
    """A request a handler keeps and never answers is answered (aborted) as
    its context closes: the close does not wait for it, and no pending task
    is left for the garbage collector."""
    context = browser_engine.new_context()
    app.sign_in(context)
    try:
        page = context.new_page()
        kept = []

        def keep(route):
            """Keeps the request unanswered."""
            kept.append(route)

        page.route("**/fixture/held/**", keep)
        visit(page, app.url("/fixture/"))
        page.evaluate(FETCH, app.url("/fixture/held/1"))
        until(page, lambda: kept)
        with caplog.at_level(logging.ERROR, logger="asyncio"):
            started = time.monotonic()
            context.close()
            closed_in = time.monotonic() - started
            gc.collect()
    finally:
        context.close()
    assert closed_in < 10
    assert destroyed_tasks(caplog) == []


def test_unroute_with_its_handler_still_removes_that_handler(browser_engine, app):
    """One handler on two addresses: removing it from one, by the handler
    it was registered with, leaves the other kept, and the first answered
    by the server."""
    context = browser_engine.new_context()
    app.sign_in(context)
    try:
        page = context.new_page()
        kept = []

        def keep(route):
            """Keeps the request unanswered."""
            kept.append(route.request.url)

        page.route("**/fixture/held/a", keep)
        page.route("**/fixture/held/b", keep)
        page.unroute("**/fixture/held/a", keep)
        visit(page, app.url("/fixture/"))
        page.evaluate(FETCH, app.url("/fixture/held/a"))
        assert page.evaluate("window.pkFetch") == 404
        page.evaluate(FETCH, app.url("/fixture/held/b"))
        until(page, lambda: kept)
        assert kept == [app.url("/fixture/held/b")]
    finally:
        context.close()


def test_handlers_get_the_arguments_playwright_gives_them(browser_engine, app):
    """A handler taking the route alone, the route and its request, or any
    number of arguments, is called as Playwright calls it."""
    context = browser_engine.new_context()
    app.sign_in(context)
    try:
        page = context.new_page()
        seen = {}

        def one(route):
            """The route alone."""
            seen["one"] = 1
            route.fallback()

        def two(route, request):
            """The route and its request."""
            seen["two"] = request.url == route.request.url
            route.fallback()

        def any_number(*args):
            """Whatever Playwright passes."""
            seen["any"] = len(args)
            args[0].continue_()

        page.route("**/fixture/args", any_number)
        page.route("**/fixture/args", two)
        page.route("**/fixture/args", one)
        visit(page, app.url("/fixture/"))
        page.evaluate(FETCH, app.url("/fixture/args"))
        until(page, lambda: len(seen) == 3)
        assert seen == {"one": 1, "two": True, "any": 2}
    finally:
        context.close()
