"""Browser and axe tests for Sync's shell, against the real Django app.

They run in the Sync browser job (#2458) with
``PARISHKIT_RUN_SYNC_BROWSER_TESTS=1``; without it, ``tests/sync/conftest.py``
leaves this directory out of collection, because the normal Sync run uses
``--require-no-skips``, which turns a skip into a failure. Once collected,
nothing here may skip: a missing browser, engine or scanner fails with a
clear message.

``PARISHKIT_SYNC_BROWSER_ENGINES`` (a comma-separated list, such as
``chromium,firefox,webkit``; Chromium when unset) picks the engines. The
``sync-browser-engine`` jobs run one engine each (#2490), in a pytest
process of its own; a local run that compares with CI does the same.
Each runs one part of the tests, which ``PARISHKIT_SYNC_BROWSER_SHARD``
picks (#2531, ``shards.py``); unset, a run has them all.

The pattern (a cached Playwright process per engine, a fresh context per
test, the pinned axe-core from ``npm ci``) is copied from
``tests/stewardship/browser`` rather than imported, because Sync never
imports Stewardship code. Unlike Stewardship, which serves rendered templates
from a plain HTTP server, these tests use pytest-django's ``live_server``:
the real middleware (CSP, sign-in, maintenance) answers the browser.

Install the scanner once with ``npm ci --ignore-scripts --prefix
tests/sync/browser`` (axe-core is a test-only dependency, never a shipped
asset).
"""

import contextlib
import inspect
import os
import time
from pathlib import Path

import pytest
from django.conf import settings as django_settings
from django.test import Client

from parishkit.sync.accounts import sessions
from sync.browser import shards
from sync.conftest import BACKEND

HERE = Path(__file__).parent
# Playwright's sync API runs an asyncio loop in the test thread, and Django
# refuses database calls while a loop is running. The calls here (the live
# server's thread, the test's own setup) are blocking on purpose; the guard
# protects an ASGI server, which this is not.
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "1")
KNOWN_ENGINES = ("chromium", "firefox", "webkit")
ENGINES = tuple(
    name.strip()
    for name in os.environ.get("PARISHKIT_SYNC_BROWSER_ENGINES", "chromium").split(",")
    if name.strip()
)

# The WCAG 2.2 AA rule set every page and state must pass (UI-A-002).
AXE_RUN = """async () => (await axe.run(document, {
    runOnly: {type: 'tag',
              values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']}
})).violations.map(({id, impact, nodes}) => ({
    id, impact, targets: nodes.map(n => n.target)
}))"""


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    """Keep this job's shard of the tests (``shards.select``).

    Last, so the other hooks' checks (no foreign test, no mixed run, every
    named path collected) see the whole selection, not one shard of it.
    """
    shards.select(config, items)


@pytest.fixture(scope="session")
def browser_processes():
    """One Playwright runner and one cached browser per engine.

    A missing Playwright fails here, never skips (the job requires it).
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        pytest.fail(
            "Playwright is not installed: "
            "pip install -r requirements/stewardship-browser.txt"
        )

    runner = sync_playwright().start()
    browsers = {}
    try:
        yield (runner, browsers)
    finally:
        for browser in browsers.values():
            browser.close()
        runner.stop()


# Firefox is told not to move pages to a new process for
# Cross-Origin-Opener-Policy, which Sync sends on every response (checked
# in test_csp.py). Playwright before 1.64 loses
# a new page's first navigation to such a page now and then
# (microsoft/playwright#42731): Firefox moves the page to a new process,
# and Playwright misses the commit, so goto waits out its 30 seconds on a
# page the server answered in milliseconds (page.url stays about:blank)
# and the context's color_scheme is lost with it. This changes only the
# test browser's process isolation, nothing Sync sends or users get.
# Remove it when the Playwright pin reaches 1.64 or later (#2473).
LAUNCH_OPTIONS = {
    "firefox": {
        "firefox_user_prefs": {"browser.tabs.remote.useCrossOriginOpenerPolicy": False}
    },
}


# The runtime trip-wire (tripwire.js): every context runs it before any
# page script, and it says on the console when a script other than
# sync.js writes a status line or makes a control unavailable.
TRIPWIRE = (HERE / "tripwire.js").read_text()


def watch(context, problems):
    """Watches every page ``context`` opens: the trip-wire runs first in
    each, and each "ParishKitSync: …" console message (sync.js's word that
    a page's markup breaks its rules, or the trip-wire's) is a problem,
    unless the test said it expects it (``expect_console``). Watching the
    context, not one page, covers pages a test opens itself."""
    context.add_init_script(TRIPWIRE)
    context.pk_expected = []

    def on_console(message):
        """Records a rule broken, unless expected or the context is closing
        (``settle_routes_at_close`` aborts what the test left unanswered,
        and the page may say so)."""
        if getattr(context, "pk_closing", False):
            return
        text = message.text
        if text.startswith("ParishKitSync:") and not any(
            text.startswith(expected) for expected in context.pk_expected
        ):
            problems.append(text)

    context.on("console", on_console)


def handler_arguments(handler, given):
    """How many of the ``given`` positional arguments Playwright passes to
    ``handler``: all of them when it takes ``*args``, else as many as its
    positional parameters (Playwright 1.62's own rule)."""
    parameters = inspect.signature(handler).parameters.values()
    if any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in parameters):
        return given
    positional = (
        inspect.Parameter.POSITIONAL_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
    )
    return sum(p.kind in positional for p in parameters)


def settle_routes_at_close(context):
    """Makes ``context`` answer, as it closes, every request its route
    handlers kept unanswered (#2618).

    A handler that keeps a route to answer later (``hold_posts`` and its
    kind) leaves Playwright waiting for that answer; if the test ends
    first, the waiting task is still pending when the page goes, the
    garbage collector destroys it during some later test, and asyncio logs
    that there as an error. So every route a handler of the context or of
    any of its pages (popups included) is given counts as unanswered until
    the route is continued, fulfilled, aborted or passed on. Closing the
    context takes it offline (so nothing the aborts set off reaches the
    server), aborts every route still unanswered while the handlers are
    still in place (once a handler is removed, the browser lets its kept
    request through itself and the abort is refused, so its task would stay
    pending), then removes the handlers without waiting (waiting would hang
    on a route nobody answers), aborts what arrived meanwhile, and closes
    the context in any case; a second close only closes. One limit: an
    abort the browser refuses leaves that route's task pending, as before
    this change."""
    unanswered = set()
    wrappers = {}

    def note(route):
        """Counts ``route`` unanswered until one of its answers succeeds."""
        unanswered.add(route)
        if getattr(route, "pk_noted", False):
            return
        route.pk_noted = True
        for name in ("continue_", "fulfill", "abort", "fallback"):
            answer = getattr(route, name)

            def answered(*args, _answer=answer, **kwargs):
                """The answer, then the route no longer counts."""
                result = _answer(*args, **kwargs)
                unanswered.discard(route)
                return result

            setattr(route, name, answered)

    def tracked(handler):
        """The one wrapper of ``handler``: it notes each route it is given,
        then calls the handler as Playwright would."""
        if handler not in wrappers:

            def noting(*args):
                """Notes the route, then hands it on."""
                note(args[0])
                return handler(*args[: handler_arguments(handler, len(args))])

            wrappers[handler] = noting
        return wrappers[handler]

    def track_routes(target):
        """Wraps ``target.route`` and ``unroute`` (a page's or the
        context's, once) so each handler is ``tracked`` and is removed by
        the handler it was registered with."""
        if getattr(target, "pk_tracked", False):
            return
        target.pk_tracked = True
        route, unroute = target.route, target.unroute

        def tracked_route(url, handler, *args, **kwargs):
            """Registers the handler's wrapper."""
            return route(url, tracked(handler), *args, **kwargs)

        def tracked_unroute(url, handler=None):
            """Removes the handler's wrapper (or every handler of ``url``)."""
            return unroute(url, wrappers.get(handler, handler))

        target.route, target.unroute = tracked_route, tracked_unroute

    track_routes(context)
    context.on("page", track_routes)
    new_page, close = context.new_page, context.close

    def tracked_page(*args, **kwargs):
        """A new page, tracked (the page event may come after new_page)."""
        page = new_page(*args, **kwargs)
        track_routes(page)
        return page

    def settled_close(*args, **kwargs):
        """Goes offline, aborts every route still unanswered, removes the
        handlers, and closes the context whatever happened before."""
        if getattr(context, "pk_closing", False):
            return close(*args, **kwargs)
        # Imported here: Playwright is installed only for browser runs.
        from playwright.sync_api import Error as PlaywrightError

        def abort_unanswered():
            """Aborts each route still unanswered; one the browser refuses
            (its page has gone) is let be."""
            for route in list(unanswered):
                with contextlib.suppress(PlaywrightError):
                    route.abort()
                unanswered.discard(route)

        try:
            # From here the pages may say what the aborts did (watch).
            context.pk_closing = True
            with contextlib.suppress(PlaywrightError):
                context.set_offline(True)
            # An abort may set off a request a handler keeps again: a few
            # rounds, while the handlers are still there to be aborted.
            for _ in range(3):
                if not unanswered:
                    break
                abort_unanswered()
            for target in (*context.pages, context):
                with contextlib.suppress(PlaywrightError):
                    target.unroute_all(behavior="ignoreErrors")
            abort_unanswered()
        finally:
            context.pk_closing = True
            close(*args, **kwargs)

    context.new_page, context.close = tracked_page, settled_close


def expect_console(context, prefix):
    """Lets a test that breaks a rule on purpose see its message: one that
    starts with ``prefix`` is not a problem in ``context``."""
    context.pk_expected.append(prefix)


@pytest.fixture
def browser_engine(request, browser_processes):
    """The engine a test is parametrized with (indirect), launched once.

    Every context made from it during the test, by a fixture or the test
    itself (``context.browser`` is the same object), is watched
    (``watch``); the test fails on any problem seen."""
    runner, browsers = browser_processes
    if request.param not in KNOWN_ENGINES:
        pytest.fail(f"Unsupported test browser: {request.param}")
    if request.param not in browsers:
        try:
            browsers[request.param] = getattr(runner, request.param).launch(
                **LAUNCH_OPTIONS.get(request.param, {})
            )
        except Exception as error:
            pytest.fail(
                f"The {request.param} engine could not start; run "
                f"python -m playwright install {request.param}: {error}"
            )
    browser = browsers[request.param]
    problems = []
    new_context = browser.new_context

    def watched_context(*args, **kwargs):
        """A new context, watched."""
        context = new_context(*args, **kwargs)
        watch(context, problems)
        settle_routes_at_close(context)
        return context

    browser.new_context = watched_context
    try:
        yield browser
    finally:
        del browser.new_context
    leaked = list(browser.contexts)
    for context in leaked:
        context.close()
    assert not leaked, "a test left a browser context open"
    assert not problems, problems


@pytest.fixture(scope="session")
def axe_source():
    """The pinned test-only scanner, installed by npm ci (never shipped)."""
    path = HERE / "node_modules/axe-core/axe.min.js"
    if not path.is_file():
        pytest.fail(
            f"{path} is missing: "
            "run npm ci --ignore-scripts --prefix tests/sync/browser"
        )
    return path.read_text()


def visit(page, url, status=200):
    """Open ``url`` and insist on its status before anything is checked.

    A scan or a check that passes on an error page proves nothing (axe is
    happy with a 500), so every navigation says what it expects.
    """
    response = page.goto(url)
    assert response is not None, url
    assert response.status == status, f"{url}: {response.status}, not {status}"
    return response


def axe_violations(page, axe_source):
    """Run axe against the page's current state; return its violations."""
    page.evaluate(axe_source)
    return page.evaluate(AXE_RUN)


class App:
    """The live Sync app: addresses, and a signed-in session for a browser."""

    def __init__(self, origin, user_model):
        self.origin = origin
        self.user_model = user_model

    def url(self, path):
        """The absolute address of ``path``."""
        return self.origin + path

    def configure_provider(self, kind="google"):
        """Configure the identity provider, so the sign-in page has a button.

        The browser never reaches the provider: the pages are what is
        tested. The secret is a test value and is never shown or logged.
        """
        from parishkit.sync import secrets as secret_store
        from parishkit.sync.accounts.models import IdentityProvider

        tenant = "11111111-2222-3333-4444-555555555555" if kind == "entra" else ""
        IdentityProvider(kind=kind, client_id="client-id", tenant_id=tenant).save()
        secret_store.put(IdentityProvider.CLIENT_SECRET, "client-secret-value")

    def expire_session(self, context):
        """Age the browser's session so its next request finds it ended.

        The cookies stay (the CSRF cookie and the page's token are still
        valid): only the session's clocks move 13 hours back on the server,
        as an idle or absolute expiry would find them.
        """
        from django.contrib.sessions.backends.db import SessionStore

        name = django_settings.SESSION_COOKIE_NAME
        key = next(c["value"] for c in context.cookies() if c["name"] == name)
        session = SessionStore(session_key=key)
        session[sessions.SIGNED_IN_AT] = session[sessions.ACTIVE_AT] = (
            time.time() - 13 * 3600
        )
        session.save()

    def sign_in(self, context, *, expired=False):
        """Give a browser context a signed-in administrator's session.

        Like the unit tests' ``signed_in`` fixture, this logs a bound
        allowlisted administrator in through Django's test client (no
        provider round trip) and copies the session cookie into the browser.
        With ``expired`` the session's clocks are 13 hours old, so the next
        request finds it ended (``accounts.sessions``).
        """
        from parishkit.sync.accounts.models import AllowlistEntry

        client = Client()
        user, _ = self.user_model.objects.get_or_create(username="sync-test")
        AllowlistEntry.objects.get_or_create(
            address="admin@example.org",
            defaults={
                "issuer": "https://accounts.google.com",
                "subject": "subject",
                "user": user,
            },
        )
        client.force_login(user, backend=BACKEND)
        # As sign-in does: start the session's idle and absolute clocks.
        session = client.session
        at = time.time() - (13 * 3600 if expired else 0)
        session[sessions.SIGNED_IN_AT] = session[sessions.ACTIVE_AT] = at
        session.save()
        cookie = client.cookies[django_settings.SESSION_COOKIE_NAME]
        context.add_cookies(
            [{"name": cookie.key, "value": cookie.value, "url": self.origin}]
        )
        return client


@pytest.fixture(scope="session")
def django_db_modify_db_settings(tmp_path_factory):
    """Give the browser tests a database FILE, not the unit tests' memory.

    Django's live server lets every request thread share an in-memory
    database's one connection, so two requests at once broke each other's
    transactions ("no such savepoint", a 500 now and then). With a file,
    each request thread opens its own connection with production's
    settings (WAL, IMMEDIATE transactions, the busy timeout), and the
    server handles requests concurrently as gunicorn's threads do.
    """
    from django.conf import settings

    path = tmp_path_factory.mktemp("sync-browser-db") / "sync.sqlite3"
    # Only the name: Django has already filled in the other TEST keys.
    settings.DATABASES["default"].setdefault("TEST", {})["NAME"] = str(path)


@pytest.fixture(scope="session")
def live_server(request, django_db_setup):
    """pytest-django's live server, started once the database file exists.

    pytest makes session fixtures first, so its own ``live_server`` starts
    while the connection still names the in-memory database, and then
    shares one connection among the request threads after all. Asking for
    ``django_db_setup`` first means the server sees the file, and each of
    its request threads opens a connection of its own.
    """
    from pytest_django.live_server_helper import LiveServer

    address = (
        request.config.getvalue("liveserver")
        or os.getenv("DJANGO_LIVE_TEST_SERVER_ADDRESS")
        or "localhost"
    )
    server = LiveServer(address)
    try:
        assert not server.thread.connections_override
        yield server
    finally:
        server.stop()


@pytest.fixture(autouse=True)
def _log_writer_without_thread(_fresh_log_writer):
    """Keep each test's log writer thread-less, as it is with the unit
    tests' in-memory database: on a file it would start a thread whose
    writes could land after a test's flush and leak into the next test."""
    from parishkit.sync.logbook import writer

    writer.without_thread()


@pytest.fixture
def app(request, live_server, settings, django_user_model, fixture_urls):
    """The live app with the test URLconf, reachable over plain HTTP.

    Like the unit tests (``tests/sync/conftest.py``), it starts on a
    finished first-run setup unless the test is marked
    ``setup_unfinished``: before setup every page says so.
    """
    if not request.node.get_closest_marker("setup_unfinished"):
        from ..conftest import finish_setup

        finish_setup(request)
    # The browser talks plain HTTP to the live server, so the cookies must
    # not be Secure here; production keeps them Secure behind Caddy.
    settings.SESSION_COOKIE_SECURE = False
    settings.CSRF_COOKIE_SECURE = False
    return App(live_server.url, django_user_model)


@pytest.fixture
def context(browser_engine):
    """A fresh browser context per test, with motion reduced (UI-A-007)."""
    context = browser_engine.new_context(reduced_motion="reduce")
    yield context
    context.close()


@pytest.fixture
def page(context, app):
    """A page in a signed-in context (watched as every context is, see
    ``watch``)."""
    app.sign_in(context)
    return context.new_page()


# What the browser fires when a page comes back from the back/forward
# cache, and the words sync.js then says on a request's line (``lose``).
PAGESHOW = (
    "window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))"
)
LOST = "This didn't finish while you were away."
# Resolves once the page's scroll position held for five frames running
# (WebKit and Firefox scroll after a focus or click asynchronously).
STILL = """() => new Promise((done) => {
  let last = window.scrollY, still = 0;
  const frame = () => {
    still = window.scrollY === last ? still + 1 : 0;
    last = window.scrollY;
    if (still >= 5) { done(); } else { requestAnimationFrame(frame); }
  };
  requestAnimationFrame(frame);
})"""
# Where each of ``selectors`` is on the page.
# A selector that matches nothing, or only something with no box (not
# drawn), fails: measuring it would check nothing.
WHERE = """(selectors) => selectors.map((selector) => {
  const el = document.querySelector(selector);
  if (!el || !el.getClientRects().length) {
    throw new Error("nothing drawn matches " + selector);
  }
  const box = el.getBoundingClientRect();
  return [selector, Math.round(box.left), Math.round(box.top + window.scrollY)];
})"""
FOCUSED = "document.activeElement"


def where(page, still):
    """Where each of ``still`` (selectors) is, once the page stopped
    scrolling."""
    page.evaluate(STILL)
    return page.evaluate(WHERE, still)


def back_from_cache(page, line, still, before):
    """The page comes back from the back/forward cache with a request out
    whose status line is ``line`` (a selector): once every pageshow
    listener ran (sync.js's, then the page's own), the line says the
    request didn't finish exactly once, focus is where it was, and each
    of ``still`` is where it was ``before`` the request was sent
    (``where``): the request ended, its busy state with it, and nothing
    moved. Returns the line's words."""
    page.evaluate(f"window.pkFocused = {FOCUSED}")
    page.evaluate(PAGESHOW)
    page.wait_for_timeout(200)
    words = page.locator(line).text_content()
    assert words.count(LOST) == 1, words
    assert page.evaluate(f"window.pkFocused === {FOCUSED}"), "focus moved"
    assert where(page, still) == before
    return words


def line_html(id_, tag="p", attrs=""):
    """A status line's markup in its one shape (sync.js's makeLine): its
    outcome part, the live region, and its reason part, not live; for the
    tests' own probes, as a JavaScript string literal's text."""
    return (
        f'<{tag} class="status-line" id="{id_}" data-line-parts{attrs}>'
        '<span class="status-words">'
        f'<span id="{id_}-outcome" data-line-part="outcome" role="status"></span>'
        f'<span id="{id_}-reason" data-line-part="reason"></span></span></{tag}>'
    )


# A control's accessible description as a screen reader builds it from
# aria-describedby (each id's element's text, in order; a missing element
# as null), so a description is tested as the words it gives, not the ids
# it names: an id naming an empty part shows as "".
DESCRIPTION = """(selector) => {
  const el = document.querySelector(selector);
  const ids = (el.getAttribute("aria-describedby") || "").split(/\\s+/).filter(Boolean);
  return ids.map((id) => {
    const target = document.getElementById(id);
    return target ? target.textContent.trim() : null;
  });
}"""


def description(page, selector):
    """The words each of a control's aria-describedby ids gives (see
    ``DESCRIPTION``): [] for a control with no description."""
    return page.evaluate(DESCRIPTION, selector)
