"""Every Admin export downloads in place (#1778).

ui-conventions "Downloads happen in place": an export button posts its format
with fetch and the page never leaves. A queued export's answer is a redirect
to its status address, which the page reads passively until it says ready,
then posts its Download and saves the file; an in-memory export's answer is
the file itself. The clicked button is busy until then, and a refusal is said
in the row's reserved status line, which keeps its height. The server is
stubbed here (page.route). A queued export's POST is passed on to the
fixture server's EXPORT_QUEUED, a real redirect (Playwright cannot fulfil
one from a route on every engine) to the shared status page's pending
fixture (``live_status_components``); each read of that address the route
sees is answered in the state the test names, such as ready.
"""

import re
from unicodedata import normalize

import pytest
from django.urls import reverse

from . import admin_error_components as admin_errors
from .comparison_components import PAGE as COMPARISON
from .live_status_components import (
    EXPORT,
    EXPORT_PENDING,
    EXPORT_QUEUED,
    EXPORT_WAITING,
)
from .ministry_leaders_components import PAGE as MINISTRIES
from .past_campaign_components import PAGE as PAST_CAMPAIGNS
from .pledges_components import PATH as PLEDGES
from .review_work_components import LEADER_PATH
from .sign_in_components import DENIED
from .test_charts import assert_clean, watch
from .timeline_components import ADMIN as TIMELINE
from .waits import eventually, has_count, has_text, recorded, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)

# Each export on its page: (page, the button's group or form, the button,
# whether the server queues it). The group is the export row's label; the
# campaign archive's single button sits in its own form.
EXPORTS = [
    ("/response-dashboard", "Export", "Export XLSX", True),
    ("/campaign-comparison", "Download", "Export PDF", True),
    ("/financial-report", "Export complete results", "Export CSV", True),
    ("/information", "Export complete results", "Export XLSX", True),
    ("/family-directory", "Export complete results", "Export XLSX", True),
    (TIMELINE, "Export this timeline", "Export XLSX", True),
    (PAST_CAMPAIGNS, None, "Download campaign archive", True),
    ("/limitations-report", "Export both tables", "Export XLSX", False),
    ("/census-changes", "Export these changes", "Export CSV", False),
    ("/followup-queue", "Export these requests", "Export XLSX", False),
    # A Ministry leader's My review work, Step 1 (#2405).
    (LEADER_PATH, "Download the requests", "Download PDF", False),
    (PLEDGES, "Export this list", "Export XLSX", False),
    ("/logs", "Export these log entries", "Export CSV", False),
    # The Ministries page's leaders tabs (#2523).
    (MINISTRIES + "?tab=leaders", "Export these leaders", "Export XLSX", False),
    (MINISTRIES + "?tab=by-ministry", "Export these Ministries", "Export CSV", False),
]
# The status address a queued export's answer redirects to: pending when
# first read, then as _serve_status says. The shared status page's Download
# posts to its own address.
STATUS = EXPORT_PENDING
DOWNLOAD = reverse("admin:report_export_download", args=[EXPORT.split("/")[-2]])
FILE = b"PK fake export"
NAME = "stewardship-export-été.xlsx"
DISPOSITION = (
    'attachment; filename="stewardship-export-_t_.xlsx"; '
    "filename*=UTF-8''stewardship-export-%C3%A9t%C3%A9.xlsx"
)


def _button(page, group, name):
    """The export's button: in its row's group, or the page's own button."""
    scope = page.get_by_role("group", name=group, exact=True) if group else page
    return scope.get_by_role("button", name=name, exact=True)


def _said_at_level(line, level):
    """The export line has the class and the icon of ``level`` (UI-R-022)."""
    assert level in line.get_attribute("class").split()
    icon = line.locator("svg.icon use")
    has_count(icon, 1)
    assert icon.get_attribute("href").endswith(f"#i-{level}")


def _serve_status(page, component_origin, states, busy_downloads=0):
    """Serve STATUS as the status page in each of ``states`` in turn (the
    last one repeats; "unavailable" is a 503 and "gone" a 410), and
    Download as the file after ``busy_downloads`` busy (503) answers.
    Returns the requests seen."""
    seen = []
    pages = {
        "pending": component_origin + EXPORT_PENDING,
        "ready": component_origin + "/live-export-ready",
        "failed": component_origin + EXPORT,
        "waiting": component_origin + EXPORT_WAITING,
    }

    def status(route):
        """One passive status read: the next state's page."""
        seen.append(("status", route.request.method))
        reads = sum(1 for kind, _ in seen if kind == "status")
        state = states[min(reads, len(states)) - 1]
        if state in ("gone", "unavailable"):
            code = 410 if state == "gone" else 503
            route.fulfill(status=code, content_type="text/html", body="<p>No</p>")
            return
        route.fulfill(response=route.fetch(url=pages[state], method="GET"))

    def download(route):
        """The ready file's Download, answered with the file."""
        seen.append(("download", route.request.method))
        if sum(1 for kind, _ in seen if kind == "download") <= busy_downloads:
            route.fulfill(status=503, content_type="text/html", body="<p>Busy</p>")
            return
        route.fulfill(
            status=200,
            body=FILE,
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Disposition": DISPOSITION,
            },
        )

    page.route("**" + STATUS, status)
    page.route("**" + DOWNLOAD, download)
    return seen


def _answer_export(
    page, origin, action, *, queued, status=None, body="", kind="text/html"
):
    """Answer the export form's POST at ``action``: a redirect to STATUS for
    a queued export, the file for an in-memory one, or ``status``/``body``
    (of media type ``kind``) for a refusal. Returns the posted bodies."""
    posted = []

    def answer(route):
        """The export's own answer."""
        posted.append(route.request.post_data or "")
        if status:
            route.fulfill(status=status, content_type=kind, body=body)
        elif queued:
            route.continue_(url=origin + EXPORT_QUEUED)
        else:
            route.fulfill(
                status=200,
                body=FILE,
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Disposition": DISPOSITION,
                },
            )

    page.route("**" + action, answer)
    return posted


def _action(button):
    """The address the button's form posts to."""
    return button.evaluate(
        "b => new URL(b.form.getAttribute('action'), location.href).pathname"
    )


@pytest.mark.parametrize(("path", "group", "name", "queued"), EXPORTS)
def test_each_export_downloads_without_leaving_the_page(
    page, component_origin, path, group, name, queued
):
    """Click the export: the file arrives and the page is the same page."""
    errors = watch(page)
    page.goto(component_origin + path)
    button = _button(page, group, name)
    visible(button)
    seen = _serve_status(page, component_origin, ["pending", "ready"])
    posted = _answer_export(page, component_origin, _action(button), queued=queued)
    page.evaluate("window.__stayed = true")
    where = page.url
    with page.expect_download(timeout=20_000) as download:
        button.click()
    # macOS WebKit hands the name back decomposed (NFD).
    assert normalize("NFC", download.value.suggested_filename) == NAME
    assert download.value.path().read_bytes() == FILE
    assert len(posted) == 1
    if group:
        value = button.get_attribute("value")
        assert f"format={value}" in posted[0]
    if queued:
        # Read passively (the redirect's own read too, where an engine
        # routes it), pending and then ready, then the one Download post.
        assert seen[-1] == ("download", "POST")
        assert set(seen[:-1]) == {("status", "GET")} and len(seen) >= 3
    else:
        assert seen == []
    assert page.url == where
    assert page.evaluate("window.__stayed === true")
    # Released, with nothing said: the line keeps its place, empty.
    assert button.get_attribute("aria-disabled") is None
    assert "is-busy" not in (button.get_attribute("class") or "")
    line = button.locator("xpath=ancestor::form[1]//*[@data-export-status]")
    assert line.inner_text() == ""
    assert_clean(page, errors)


def test_a_queued_export_is_busy_and_says_its_status(page, component_origin):
    """While the file is prepared the button shows its spinner, the row's
    other buttons wait, and after five seconds the reserved line says the
    server's status, without moving what follows it."""
    from playwright.sync_api import expect

    page.goto(component_origin + "/financial-report")
    button = _button(page, "Export complete results", "Export CSV")
    visible(button)
    _serve_status(page, component_origin, ["pending"])
    _answer_export(page, component_origin, _action(button), queued=True)
    line = page.locator("#financial-export-status")
    after = line.evaluate("node => node.getBoundingClientRect().height")
    button.click()
    # The page's five seconds, and time for the export's first two answers.
    expect(line).to_contain_text("Preparing your file", timeout=15_000)
    assert "is-busy" in button.get_attribute("class")
    assert button.get_attribute("aria-disabled") == "true"
    for other in ("Export XLSX", "Export PDF"):
        assert (
            _button(page, "Export complete results", other).get_attribute(
                "aria-disabled"
            )
            == "true"
        )
    assert line.evaluate("node => node.getBoundingClientRect().height") == after


# Answers the page's first status read with headers and a body that never
# comes (a route can only leave the whole answer out), as fetch() would:
# ending the read ends its body. Counted in __hung.
HANG_FIRST_READ = """(address) => {
    const real = window.fetch;
    window.__hung = 0;
    window.fetch = (input, init) => {
        const read = String(input).includes(address) && !init.method;
        if (!read || window.__hung) return real(input, init);
        window.__hung = 1;
        const body = new ReadableStream({start(controller) {
            init.signal.addEventListener("abort", () =>
                controller.error(new DOMException("Ended", "AbortError")));
        }});
        return Promise.resolve(
            new Response(body, {headers: {"Content-Type": "text/html"}}));
    };
}"""


def test_a_status_read_whose_answer_never_ends_is_read_again(page, component_origin):
    """A queued export's status read that stops halfway is ended after 30
    seconds and read again, so the file still arrives (#3785)."""
    page.clock.install()
    page.goto(component_origin + "/family-directory")
    button = _button(page, "Export complete results", "Export XLSX")
    visible(button)
    seen = _serve_status(page, component_origin, ["pending", "ready"])
    _answer_export(page, component_origin, _action(button), queued=True)
    page.evaluate(HANG_FIRST_READ, STATUS)
    with page.expect_download(timeout=20_000) as download:
        button.click()
        # The jump is made only once the hung read, and so its limit, started.
        eventually(page, "window.__hung", 1)
        page.clock.fast_forward(31_000)
    assert download.value.path().read_bytes() == FILE
    assert seen[-1] == ("download", "POST")


# Answers the ready file's Download with its headers, then loses the
# connection partway through the file, which a route cannot do.
CUT_DOWNLOAD = """([address, disposition]) => {
    const real = window.fetch;
    window.fetch = (input, init) => {
        if (!String(input).includes(address)) return real(input, init);
        const body = new ReadableStream({
            start(controller) { controller.enqueue(new Uint8Array([80, 75])); },
            pull(controller) { controller.error(new TypeError("Lost")); },
        });
        return Promise.resolve(new Response(
            body, {headers: {"Content-Disposition": disposition}}));
    };
}"""


def test_a_finished_export_cut_off_is_not_said_to_be_starting(page, component_origin):
    """The connection lost while a finished export's file arrives is said as
    that: the export is known to have started (#3849)."""
    from playwright.sync_api import expect

    page.goto(component_origin + "/family-directory")
    button = _button(page, "Export complete results", "Export XLSX")
    visible(button)
    _serve_status(page, component_origin, ["pending", "ready"])
    _answer_export(page, component_origin, _action(button), queued=True)
    page.evaluate(CUT_DOWNLOAD, [DOWNLOAD, 'attachment; filename="export.xlsx"'])
    button.click()
    line = page.locator("#directory-export-status")
    expect(line).to_have_text(
        "The server could not be reached. Check your connection, then try again.",
        timeout=15_000,
    )
    _said_at_level(line, "warning")
    assert button.get_attribute("aria-disabled") is None


@pytest.mark.parametrize(
    ("states", "said"),
    [
        (["pending", "failed"], "The file could not be created."),
        (["pending", "gone"], "This export ended before it was downloaded."),
    ],
)
def test_a_queued_export_that_cannot_finish_says_so_in_place(
    page, component_origin, states, said
):
    """A failed or ended export is said in the row's line, with the error
    icon and colour, and the buttons are released for another try, on the
    same page."""
    page.goto(component_origin + "/family-directory")
    button = _button(page, "Export complete results", "Export XLSX")
    visible(button)
    seen = _serve_status(page, component_origin, states)
    _answer_export(page, component_origin, _action(button), queued=True)
    where = page.url
    button.click()
    line = page.locator("#directory-export-status")
    from playwright.sync_api import expect

    expect(line).to_contain_text(said, timeout=15_000)
    _said_at_level(line, "error")
    assert ("download", "POST") not in seen
    assert button.get_attribute("aria-disabled") is None
    assert page.url == where


def test_a_refused_export_is_said_in_place_and_a_new_key_is_sent(
    page, component_origin
):
    """The server's refusal page (other work holds exports) is said in the
    line, not shown as the page, as a warning with its icon since waiting
    clears it (UI-R-025, #3780), and the line keeps its height; the next
    click sends a fresh one-time request key."""
    page.goto(component_origin + "/financial-report")
    button = _button(page, "Export complete results", "Export XLSX")
    visible(button)
    refusal = (
        "<main><h1>Export action unavailable</h1><p role=status>Export "
        "processing is temporarily unavailable. Your access has not been "
        "denied. Try again in a few seconds.</p></main>"
    )
    posted = _answer_export(
        page, component_origin, _action(button), queued=True, status=503, body=refusal
    )
    where = page.url
    line = page.locator("#financial-export-status")
    height = line.bounding_box()["height"]
    button.click()
    from playwright.sync_api import expect

    expect(line).to_contain_text("Export processing is temporarily unavailable.")
    _said_at_level(line, "warning")
    assert line.bounding_box()["height"] == height
    assert page.url == where
    button.click()
    expect(line).to_contain_text("Export processing is temporarily unavailable.")
    assert len(posted) == 2
    keys = [
        dict(part.split("=", 1) for part in body.split("&"))["request_key"]
        for body in posted
    ]
    assert keys[0] != keys[1]


@pytest.mark.parametrize(
    ("path", "group", "name"),
    [
        ("/financial-report", "Export complete results", "Export XLSX"),
        ("/logs", "Export these log entries", "Export CSV"),
    ],
)
def test_an_export_with_no_connection_says_it_may_have_started(
    page, component_origin, path, group, name
):
    """A start that gets no answer, queued or in-memory, is said as one that
    ran out of time is: a warning that the export may have started (#3849).
    The line keeps its height and the button is released."""
    from playwright.sync_api import expect

    page.goto(component_origin + path)
    button = _button(page, group, name)
    visible(button)
    page.route("**" + _action(button), lambda route: route.abort())
    where = page.url
    line = button.locator("xpath=ancestor::form").locator("[data-export-status]")
    height = line.bounding_box()["height"]
    button.click()
    expect(line).to_have_text(
        "No response from the server yet. Your export may still have been "
        "started; try again in a few minutes."
    )
    _said_at_level(line, "warning")
    assert line.bounding_box()["height"] == height
    assert button.get_attribute("aria-disabled") is None
    assert page.url == where


def test_an_admin_error_page_says_its_own_reason(page, component_origin):
    """The refusal is the real error page as an Administrator gets it
    (report-export-error.html in the Admin shell, #2662), whose counts at
    the top and session dialog hold a role="status" and a hidden
    role="alert" ahead of the page's own notice: the line says the page's
    notice, never the chrome's."""
    from playwright.sync_api import expect

    page.goto(component_origin + "/financial-report")
    button = _button(page, "Export complete results", "Export XLSX")
    visible(button)
    refusal = page.request.get(component_origin + "/report-export-busy").text()
    # The chrome's own status and alert really come first on the page.
    counts = refusal.index('class="page-notices"')
    assert refusal.index('role="status"', counts) < refusal.index("<h1>")
    assert refusal.index('role="alert"', counts) < refusal.index("<h1>")
    _answer_export(
        page, component_origin, _action(button), queued=True, status=503, body=refusal
    )
    button.click()
    expect(page.locator("#financial-export-status")).to_have_text(
        "Downloads are temporarily busy. Your generated export has not been discarded."
    )


def test_an_admin_banner_is_not_the_refusal(page, component_origin):
    """The real error page with the critical-problems banner showing ahead
    of its content (admin-banners.html, P3-A): the banner is marked
    data-admin-chrome, so the line still says the page's own reason."""
    from playwright.sync_api import expect

    page.goto(component_origin + "/financial-report")
    button = _button(page, "Export complete results", "Export XLSX")
    visible(button)
    refusal = page.request.get(component_origin + "/report-export-busy-critical").text()
    # The banner really is a notice-error ahead of the page's own notice.
    assert refusal.index("Mail delivery failed") < refusal.index("<h1>")
    _answer_export(
        page, component_origin, _action(button), queued=True, status=503, body=refusal
    )
    button.click()
    expect(page.locator("#financial-export-status")).to_have_text(
        "Downloads are temporarily busy. Your generated export has not been discarded."
    )


@pytest.mark.parametrize(
    ("status", "body", "said"),
    [
        (
            500,
            "The request could not be completed.\n",
            "The file could not be created. Try again; if it keeps happening, an "
            "Administrator can check System logs.",
        ),
        (409, "This export was already used.\n", "This export was already used."),
    ],
)
def test_a_plain_text_failure_says_what_to_do(
    page, component_origin, status, body, said
):
    """The server's plain answer to an error of its own names no way on (#4296);
    a refusal's plain text still speaks for itself."""
    from playwright.sync_api import expect

    page.goto(component_origin + "/financial-report")
    button = _button(page, "Export complete results", "Export XLSX")
    visible(button)
    _answer_export(
        page,
        component_origin,
        _action(button),
        queued=True,
        status=status,
        body=body,
        kind="text/plain",
    )
    button.click()
    expect(page.locator("#financial-export-status")).to_have_text(said)


# What the line says when a sign-in refusal answers an export: the status's
# own default, never the page's words to someone signing in (#3076).
ENDED = (
    "This was not done: you are not allowed to do this now, or your sign-in "
    "has ended. Reload the page."
)
OUTAGE = "This was not done: the server can't do it right now. Try again in a moment."


@pytest.mark.parametrize(
    ("kind", "status", "said"), [("", 403, ENDED), ("unavailable", 503, OUTAGE)]
)
def test_a_sign_in_refusal_is_not_the_exports_reason(
    page, component_origin, kind, status, said
):
    """The sign-in ended (403), or the limiter or configuration store is out
    (the access gate's 503): the answer is the real denied.html, whose notice
    is about signing in. The line keeps the status's own words."""
    from playwright.sync_api import expect

    page.goto(component_origin + "/financial-report")
    button = _button(page, "Export complete results", "Export XLSX")
    visible(button)
    refusal = page.request.get(component_origin + DENIED[kind][0]).text()
    # The page really has a notice of its own, about signing in.
    assert 'role="alert"' in refusal or 'role="status"' in refusal
    assert "Sign-in is " in refusal
    _answer_export(
        page,
        component_origin,
        _action(button),
        queued=True,
        status=status,
        body=refusal,
    )
    button.click()
    expect(page.locator("#financial-export-status")).to_have_text(said)
    assert button.get_attribute("aria-disabled") is None


@pytest.mark.parametrize(
    ("path", "said"),
    [
        (
            admin_errors.UNAVAILABLE,
            "This information is temporarily unavailable. Retry later.",
        ),
        (
            admin_errors.RESTORING_SIGNED_IN,
            "The portal opens again when the restore finishes.",
        ),
        (
            admin_errors.REVIEW_FIRST,
            "Nothing was changed. The site stays closed until you finish the "
            "Restore review and release the site.",
        ),
    ],
)
def test_an_admin_error_page_is_the_exports_reason(page, component_origin, path, said):
    """The Admin error page (the browser-error middleware's 503) and the
    portal's page during a restore review (the access gate's 503, which a
    signed-in person sees with the menu) answer an export. On the
    converted base (#3076) their content is .error-page, not a sign-in
    refusal's .sign-in-page, so the line still says the page's own notice,
    as it did on the classic base."""
    from playwright.sync_api import expect

    page.goto(component_origin + "/financial-report")
    button = _button(page, "Export complete results", "Export XLSX")
    visible(button)
    refusal = page.request.get(component_origin + path).text()
    assert 'class="error-page"' in refusal
    _answer_export(
        page, component_origin, _action(button), queued=True, status=503, body=refusal
    )
    button.click()
    expect(page.locator("#financial-export-status")).to_have_text(said)


@pytest.mark.parametrize("address", [STATUS, DOWNLOAD])
def test_a_sign_in_that_ends_while_an_export_is_followed_says_so(
    page, component_origin, address
):
    """The same denied.html (403) answers the status read, or the ready
    file's Download, of an export already under way."""
    from playwright.sync_api import expect

    page.goto(component_origin + "/financial-report")
    button = _button(page, "Export complete results", "Export XLSX")
    visible(button)
    refusal = page.request.get(component_origin + DENIED[""][0]).text()
    # Pending first, so the refused read is the page's own, not the one the
    # export's redirect makes, which some engines never route.
    _serve_status(page, component_origin, ["pending" if address == STATUS else "ready"])
    reads = []

    def refuse(route):
        """The refusal, after the first status read."""
        reads.append(route.request.method)
        if address == STATUS and len(reads) == 1:
            route.fallback()
            return
        route.fulfill(status=403, content_type="text/html", body=refusal)

    page.route("**" + address, refuse)
    _answer_export(page, component_origin, _action(button), queued=True)
    button.click()
    expect(page.locator("#financial-export-status")).to_have_text(ENDED, timeout=15_000)


@pytest.mark.parametrize(
    ("states", "busy"), [(["unavailable", "unavailable", "ready"], 0), (["ready"], 2)]
)
def test_a_passing_failure_is_tried_again(page, component_origin, states, busy):
    """A status read answered 503 is read again, and a busy Download is
    posted again, rather than ending the export: the file still arrives."""
    page.goto(component_origin + "/financial-report")
    button = _button(page, "Export complete results", "Export XLSX")
    visible(button)
    seen = _serve_status(page, component_origin, states, busy_downloads=busy)
    posted = _answer_export(page, component_origin, _action(button), queued=True)
    with page.expect_download(timeout=30_000) as download:
        button.click()
    assert download.value.path().read_bytes() == FILE
    assert len(posted) == 1
    assert seen.count(("download", "POST")) == busy + 1


def test_a_typed_refusal_is_said_in_place(page, component_origin):
    """A script's typed JSON refusal (a bad selection, a denial) is said
    with its message and fix, in the row's line."""
    page.goto(component_origin + "/financial-report")
    button = _button(page, "Export complete results", "Export CSV")
    visible(button)
    refusal = (
        '{"errors": [{"code": "invalid", "field_id": "amount"}], '
        '"refusal": {"message": "That amount filter is not offered.", '
        '"fix": "Choose another amount."}}'
    )
    _answer_export(
        page,
        component_origin,
        _action(button),
        queued=True,
        status=400,
        body=refusal,
        kind="application/json",
    )
    button.click()
    line = page.locator("#financial-export-status")
    from playwright.sync_api import expect

    expect(line).to_have_text(
        "That amount filter is not offered. Choose another amount."
    )
    assert button.get_attribute("aria-disabled") is None


def test_an_export_names_the_answers_its_page_shows(page, component_origin):
    """A page of Family answers sends the answers it was drawn with, so the
    server never makes it a file of others (#3151); its refusal is said in
    the row. A page with none sends no such name."""
    sent = []

    def refuse(route):
        """The server's answer once Testing answers no longer count."""
        sent.append(route.request.headers.get("x-parishkit-answers"))
        route.fulfill(
            status=409,
            content_type="text/plain; charset=utf-8",
            headers={"X-ParishKit-Answers": "changed"},
            body="The answers shown on this page changed (Testing or Production), "
            "so nothing was exported. Reload the page.\n",
        )

    page.goto(component_origin + PLEDGES)
    form = page.locator("#table-export")
    page.route("**" + form.get_attribute("action"), refuse)
    button = _button(page, "Export this list", "Export CSV")
    line = form.locator("[data-export-status]")
    said = re.compile("so nothing was exported. Reload the page.")
    page.evaluate("document.querySelector('meta[name=parishkit-answers]')?.remove()")
    button.click()
    has_text(line, said)
    page.evaluate(
        "document.head.insertAdjacentHTML('beforeend', "
        '\'<meta name="parishkit-answers" content="drawn-with">\')'
    )
    has_count(page.locator("#table-export [aria-disabled=true]"), 0)
    button.click()
    has_count(page.locator("#table-export [aria-disabled=true]"), 0)
    has_text(line, said)
    assert sent == [None, "drawn-with"]
    assert page.url.endswith(PLEDGES)


def test_a_double_click_sends_one_export(page, component_origin):
    """A second click while the export runs is ignored: one POST."""
    page.goto(component_origin + "/limitations-report")
    button = _button(page, "Export both tables", "Export XLSX")
    visible(button)
    held = []
    page.route("**" + _action(button), lambda route: held.append(route))
    button.evaluate("b => { b.click(); b.click(); }")
    recorded(page, held, 1)
    page.wait_for_timeout(1000)  # no second one follows
    button.evaluate("b => b.click()")
    page.wait_for_timeout(500)
    assert len(held) == 1
    held[0].fulfill(status=204)


@pytest.mark.parametrize("width", [390, 1280])
def test_a_long_refusal_never_moves_the_page(page, component_origin, width):
    """The line keeps room for two sentences (three lines on a phone); an
    error page's long notice is cut to its first two sentences."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + "/financial-report")
    button = _button(page, "Export complete results", "Export XLSX")
    visible(button)
    # The export error page's own notice (report-export-error.html), with
    # more after it than the line shows.
    long = (
        "<main><p role=alert>Export processing is temporarily unavailable. "
        "Your access has not been denied. Try again in a few seconds. A "
        "fourth sentence that is never shown in the row's line.</p></main>"
    )
    _answer_export(
        page, component_origin, _action(button), queued=True, status=409, body=long
    )
    line = page.locator("#financial-export-status")
    before = line.evaluate("node => node.getBoundingClientRect().height")
    tall = "document.documentElement.scrollHeight"
    height = page.evaluate(tall)
    button.click()
    from playwright.sync_api import expect

    expect(line).to_have_text(
        "Export processing is temporarily unavailable. Your access has not been denied."
    )
    assert line.evaluate("node => node.getBoundingClientRect().height") == before
    assert page.evaluate(tall) == height


def test_a_waiting_export_says_why_in_browser_time(page, component_origin):
    """An export queued behind other work says why in the line (#340), with
    the time in the browser's zone and without the ticking "queued" time,
    which would make every read a new announcement."""
    page.goto(component_origin + "/financial-report")
    button = _button(page, "Export complete results", "Export CSV")
    visible(button)
    _serve_status(page, component_origin, ["waiting"])
    _answer_export(page, component_origin, _action(button), queued=True)
    button.click()
    line = page.locator("#financial-export-status")
    from playwright.sync_api import expect

    expect(line).to_contain_text(
        "Waiting for a ParishSoft refresh to finish", timeout=15_000
    )
    text = line.inner_text()
    assert "started" in text and "queued" not in text
    # A clock time, never the server's ISO text.
    assert not re.search(r"\d{4}-\d{2}-\d{2}T", text)


def _hold_export(page, action):
    """Hold the export's POST at ``action`` unanswered; returns the held
    routes, answered later with ``_answer_file``."""
    held = []
    page.route("**" + action, lambda route: held.append(route))
    return held


def _answer_file(route):
    """Answer a held export with the file."""
    route.fulfill(
        status=200,
        body=FILE,
        headers={
            "Content-Type": "application/octet-stream",
            "Content-Disposition": DISPOSITION,
        },
    )


def _assert_busy_after_redraw(page, group, clicked, other, held):
    """The redrawn row shows the running export: the clicked button busy,
    every button waiting, and a click on another sends no second export."""
    from playwright.sync_api import expect

    fresh = _button(page, group, clicked)
    expect(fresh).to_have_class(re.compile(r"\bis-busy\b"))
    expect(fresh).to_have_attribute("aria-disabled", "true")
    second = _button(page, group, other)
    expect(second).to_have_attribute("aria-disabled", "true")
    assert "is-busy" not in (second.get_attribute("class") or "")
    second.evaluate("b => b.click()")
    page.wait_for_timeout(500)
    assert len(held) == 1


def _assert_released_with_file(page, group, clicked, held):
    """Once the file arrives the redrawn row is released."""
    from playwright.sync_api import expect

    with page.expect_download() as download:
        _answer_file(held[0])
    assert download.value.path().read_bytes() == FILE
    button = _button(page, group, clicked)
    expect(button).not_to_have_attribute("aria-disabled", "true")
    assert "is-busy" not in (button.get_attribute("class") or "")


def test_a_redrawn_comparison_keeps_its_running_export(page, component_origin):
    """Compare on day redraws the report, export form and all, while an
    export runs: the fresh form shows it busy, sends no second export, and
    is released when the file arrives."""
    # Its own address, which the in-place refresh keeps.
    page.goto(component_origin + COMPARISON)
    button = _button(page, "Download", "Export XLSX")
    visible(button)
    held = _hold_export(page, _action(button))
    button.click()
    recorded(page, held, 1)
    page.get_by_label("Compare on day").fill("5")
    page.get_by_role("button", name="Compare", exact=True).click()
    from playwright.sync_api import expect

    expect(page.locator("#comparison-report p").first).to_contain_text("Day 5 of")
    _assert_busy_after_redraw(page, "Download", "Export XLSX", "Export CSV", held)
    _assert_released_with_file(page, "Download", "Export XLSX", held)


def test_a_synced_row_keeps_its_running_export(page, component_origin):
    """An in-place Apply redraws Ministry requests' synced export buttons
    while an export runs: they show it busy, send no second export, and are
    released when the file arrives."""
    from .test_table_sorting import fulfil_post_with
    from .waits import eventually

    group = "Export these requests"
    page.goto(component_origin + "/followup-queue")
    button = _button(page, group, "Export XLSX")
    visible(button)
    held = _hold_export(page, _action(button))
    button.click()
    recorded(page, held, 1)
    fulfil_post_with(
        page,
        "**" + reverse("admin:ministry_report"),
        component_origin,
        lambda request: "/followup-all",
    )
    page.get_by_label("Search Member or Ministry name").fill("")
    page.get_by_role("button", name="Apply filters").click()
    eventually(
        page, "document.querySelector('#table-export input[name=search]').value", ""
    )
    _assert_busy_after_redraw(page, group, "Export XLSX", "Export CSV", held)
    _assert_released_with_file(page, group, "Export XLSX", held)
