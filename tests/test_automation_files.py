"""Watching, files, ``--out``, ``--html``/``--text`` and ``--secret`` (#2779).

Product-neutral: a fake adapter and a fake dispatcher stand in for a
product and its views, so these check the shared command line's own rules
(AUTO-R-005, 011, 012, 013, 019).
"""

import base64
import contextlib
import hashlib
import io
import json
from types import SimpleNamespace

import pytest
from django.http import HttpResponse, StreamingHttpResponse

from parishkit.automation import cli, errors, frames
from parishkit.automation.adapter import Invocation, Route, SessionAdapter
from parishkit.automation.dispatch import Response
from parishkit.automation.extract import Markup
from parishkit.automation.render import MASK, mask_html, page_text

SECRET = "SECRET-KEY-VALUE-0123456789"
CSRF = "CSRF-TOKEN-VALUE-0123456789"


def page(body="", live=False):
    """An admin page with a CSRF field, optionally marked live."""
    marker = ' data-live=""' if live else ""
    return (
        f"<html><head><title>T</title></head><body><main{marker}>"
        f"<h1>Status</h1><p>Line one</p>{body}"
        f'<form id="f" method="post"><input type="hidden" '
        f'name="csrfmiddlewaretoken" value="{CSRF}">'
        '<label for="r">Reason</label><input id="r" name="reason">'
        '<label for="k">Key</label><textarea id="k" name="key"></textarea>'
        '<label for="u">File</label><input id="u" name="upload" type="file">'
        '<button type="submit">Save</button></form></main></body></html>'
    )


class FakeDispatcher:
    """Answers each dispatch with the next scripted response."""

    def __init__(self, answers):
        """``answers``: (route name, Django response, redirected) triples."""
        self.answers = list(answers)
        self.calls = []

    def path(self, name, args=None):
        """Every page lives at /admin/NAME/."""
        return f"/admin/{name}/", {}

    def resolve_link(self, href, current):
        """Links are left as plain URLs."""
        return {"url": href}

    def dispatch(self, method, name, **options):
        """The next answer, recording what was asked."""
        self.calls.append((method, name, options))
        landed, response, redirected = self.answers.pop(0)
        return Response(
            status=response.status_code,
            landed={"name": landed, "args": {}, "query": {}},
            redirected=redirected,
            response=response,
            first=response,
        )


class FakeAdapter(SessionAdapter):
    """A product with a status page, a personal page, a download and a secret."""

    program = "pk-fake"
    markup = Markup(live_attributes=frozenset({"data-live"}))

    def __init__(self, read_only=False):
        """Count waits; never really sleep."""
        self.read_only = read_only
        self.waits = []
        self.timed_out = []

    def routes(self):
        """The fake product's routes."""
        return [
            Route("status", "page", personal_data=False),
            Route("people", "page", personal_data=True),
            Route("export", "file", personal_data=False),
            Route("settings", "page", personal_data=False),
        ]

    @contextlib.contextmanager
    def invocation(self, args, *, stdin, stderr, correlation_id):
        """Admit nothing real."""
        yield Invocation(correlation_id, {"id": "s"}, read_only=self.read_only)

    def host(self, invocation):
        """The fake dispatcher needs no host."""
        return "example.org"

    def read_outcome(self, method, result, extracted):
        """A redirect after a POST is saved; a 200 answer in place, none."""
        if method == "post" and result.redirected:
            return {"result": "saved", "reason": None, "message": None}
        if method == "post" and result.status == 200:
            return {"result": "none", "reason": None, "message": None}
        return super().read_outcome(method, result, extracted)

    def secret_fields(self):
        """``key`` on Settings is a secret, though it is a textarea."""
        return {("settings", "key"): ("pk-fake-secret/1", 64)}

    def passive_headers(self, invocation):
        """The passive-read marker."""
        return {"X-Read": "passive"}

    def watch_wait(self, invocation, seconds):
        """Record the wait instead of sleeping."""
        self.waits.append(seconds)

    def watch_timed_out(self, invocation, page, args, limit, elapsed):
        """Record the timeout."""
        self.timed_out.append((page, limit))

    def secrets(self, invocation):
        """The CSRF secret is known."""
        return [CSRF]


def run(monkeypatch, argv, answers, adapter=None, stdin=b""):
    """Run with scripted answers; returns (exit, stdout bytes, stderr, dispatcher)."""
    dispatcher = FakeDispatcher(answers)
    monkeypatch.setattr(cli, "Dispatcher", lambda **options: dispatcher)
    raw = io.BytesIO()
    out = io.TextIOWrapper(raw, encoding="utf-8")
    err = io.StringIO()
    code = cli.main(
        adapter or FakeAdapter(),
        argv,
        stdin=io.BytesIO(stdin),
        stdout=out,
        stderr=err,
    )
    out.flush()
    return code, raw.getvalue(), err.getvalue(), dispatcher


def lines(data):
    """Newline-delimited JSON documents."""
    return [json.loads(line) for line in data.decode().splitlines()]


def html(body="", live=False, status=200):
    """An HTML response."""
    return HttpResponse(page(body, live), status=status, content_type="text/html")


# ------------------------------------------------------------------ frames


def frame(tag, value, *names):
    """One frame line as a host half writes it."""
    encoded = base64.b64encode(value).decode()
    return " ".join([tag, *names, encoded]).encode() + b"\n"


def test_frames_are_tagged_bounded_base64_lines():
    """A frame must carry its tag, its field and valid base64 within its limit."""
    assert frames.read_frame(io.BytesIO(frame("t/1", b"abc")), "t/1", 8) == (
        [],
        b"abc",
    )
    # One byte over the limit reaches the page, which refuses it itself.
    assert frames.read_frame(io.BytesIO(frame("t/1", b"x" * 9)), "t/1", 8)[1]
    for stream in (
        frame("other/1", b"abc"),
        b"t/1 not*base64\n",
        b"t/1 YWJj",
        frame("t/1", b"x" * 40),
        b"",
    ):
        with pytest.raises(errors.UsageError):
            frames.read_frame(io.BytesIO(stream), "t/1", 8)
    upload = frame(frames.FILE_TAG, b"\x00bytes", "logo", "a_b.png")
    assert frames.read_upload(io.BytesIO(upload), "logo") == ("a_b.png", b"\x00bytes")
    with pytest.raises(errors.UsageError):
        frames.read_upload(io.BytesIO(upload), "other")


# ------------------------------------------------------------------ render


def test_html_and_text_mask_tokens_and_secret_fields():
    """CSRF, password and declared secret values never reach --html or --text."""
    source = (
        f'<!DOCTYPE html><main><input name="csrfmiddlewaretoken" value="{CSRF}">'
        f'<input type="password" name="p" value="{SECRET}">'
        f'<textarea name="key">{SECRET}</textarea>'
        "<p>Kept &amp; shown</p><script>var x = 1;</script>"
        '<time datetime="2026-12-06T00:00:00Z">Dec 6</time></main>'
    )
    masked = mask_html(
        source, csrf_fields={"csrfmiddlewaretoken"}, secret_names={"key"}
    )
    assert SECRET not in masked and CSRF not in masked
    assert masked.count(MASK) == 3
    assert "<p>Kept &amp; shown</p>" in masked and masked.startswith("<!DOCTYPE html>")
    text = page_text(masked)
    assert "Kept & shown" in text and "2026-12-06T00:00:00Z" in text
    assert "var x" not in text


# ------------------------------------------------------------------- watch


def test_a_watch_prints_each_read_until_the_page_settles(monkeypatch):
    """Later reads are passive; every document but the last has final false."""
    adapter = FakeAdapter()
    code, data, _, dispatcher = run(
        monkeypatch,
        ["get", "status", "--watch", "5"],
        [
            ("status", html(live=True), False),
            ("status", html(live=True), False),
            ("status", html(), False),
        ],
        adapter,
    )
    documents = lines(data)
    assert code == 0
    assert [d["final"] for d in documents] == [False, False, True]
    assert [d["live"] for d in documents] == [True, True, False]
    headers = [options.get("headers") for _, _, options in dispatcher.calls]
    assert headers == [None, {"X-Read": "passive"}, {"X-Read": "passive"}]
    assert adapter.waits == [5, 5]


def test_a_watch_times_out_with_its_last_document(monkeypatch):
    """Past --timeout: exit 7, watch_timeout, the last page and a log."""
    adapter = FakeAdapter()
    clock = iter([0.0, 30.0, 61.0])
    monkeypatch.setattr(cli.time, "monotonic", lambda: next(clock))
    code, data, _, _ = run(
        monkeypatch,
        ["get", "status", "--watch", "30", "--timeout", "60"],
        [("status", html(live=True), False), ("status", html(live=True), False)],
        adapter,
    )
    first, last = lines(data)
    assert code == 7 and first["final"] is False
    assert last["final"] is True and last["error"]["code"] == "watch_timeout"
    assert last["page"]["name"] == "status" and last["live"] is True
    assert adapter.timed_out == [("status", 60)]


def test_an_interrupted_watch_exits_7_with_its_last_document(monkeypatch):
    """SIGINT between reads ends the watch its own way, without a traceback."""
    adapter = FakeAdapter()

    def interrupt(invocation, seconds):
        """Ctrl-C while waiting."""
        raise KeyboardInterrupt

    adapter.watch_wait = interrupt
    code, data, _, _ = run(
        monkeypatch,
        ["get", "status", "--watch", "5"],
        [("status", html(live=True), False)],
        adapter,
    )
    first, last = lines(data)
    assert code == 7 and first["final"] is False and "error" not in first
    assert last["final"] is True and last["error"]["code"] == "watch_interrupted"


@pytest.mark.parametrize(
    "argv",
    [
        ["get", "status", "--timeout", "60"],
        ["get", "status", "--watch", "1"],
        ["get", "status", "--watch", "301"],
        ["get", "status", "--watch", "5", "--timeout", "10801"],
        ["get", "--from", "x.json", "--form", "f", "--watch", "5"],
        ["post", "status", "--form", "f", "--watch", "5"],
        ["get", "status", "--out", "file.json"],
        ["get", "status", "--html", "--text"],
    ],
)
def test_misused_watch_out_and_render_options_are_usage_errors(monkeypatch, argv):
    """Each is refused before anything is read (exit 2)."""
    code, data, err, dispatcher = run(monkeypatch, argv, [])
    document = json.loads((data.decode() or err).splitlines()[-1])
    assert code == 2 and document["error"]["code"] == "usage"
    assert dispatcher.calls == []


# -------------------------------------------------------------------- --out


def summary_of(err):
    """The --out summary: the last line of standard error."""
    return json.loads(err.splitlines()[-1])


def test_a_personal_data_page_is_printed_only_to_out(monkeypatch):
    """Without --out it is refused unread; with it, only the summary is printed."""
    code, data, _, dispatcher = run(monkeypatch, ["get", "people"], [])
    assert code == 2 and lines(data)[0]["error"]["code"] == "personal_data"
    assert dispatcher.calls == []
    code, data, err, _ = run(
        monkeypatch,
        ["get", "people", "--out", "-"],
        [("people", html('<p role="status">Jane Family</p>'), False)],
    )
    summary = summary_of(err)
    assert code == 0 and b"Jane Family" in data
    assert "Jane Family" not in err
    assert summary["file"] == {
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
    }
    assert summary["page"] == {"name": "people"} and summary["ok"] is True


def test_a_read_only_session_reads_no_personal_data_and_downloads_nothing(
    monkeypatch,
):
    """Both are refused before anything is read (AUTO-R-012, AUTO-R-013)."""
    for page_name in ("people", "export"):
        code, data, err, dispatcher = run(
            monkeypatch,
            ["get", page_name, "--out", "-"],
            [],
            FakeAdapter(read_only=True),
        )
        assert code == 1 and summary_of(err)["error"]["code"] == "denied"
        assert data == b"" and dispatcher.calls == []
        assert "file" not in summary_of(err)


def test_a_download_streams_its_bytes_and_only_them(monkeypatch):
    """The payload is the response's bytes; the summary has their digest."""
    body = b"\x00binary,export\n"
    code, data, err, _ = run(monkeypatch, ["get", "export"], [], FakeAdapter())
    assert code == 2
    code, data, err, _ = run(
        monkeypatch,
        ["get", "export", "--out", "-"],
        [("export", StreamingHttpResponse([body]), False)],
    )
    assert code == 0 and data == body
    assert summary_of(err)["file"]["sha256"] == hashlib.sha256(body).hexdigest()


def test_a_download_that_redirects_writes_nothing(monkeypatch):
    """An export not ready sends its status page: not a file (exit 1)."""
    redirect = HttpResponse(status=302)
    code, data, err, _ = run(
        monkeypatch,
        ["get", "export", "--out", "-"],
        [("status", redirect, True)],
    )
    assert code == 1 and data == b""
    summary = summary_of(err)
    assert summary["error"]["code"] == "not_available" and "file" not in summary


def test_a_failed_out_read_writes_no_file_and_an_empty_download_does(monkeypatch):
    """A refused page under --out is a summary only; a download of no bytes
    still names its (empty) file; a download is never watched."""
    code, data, err, _ = run(
        monkeypatch,
        ["get", "people", "--out", "-"],
        [("people", html(status=403), False)],
    )
    assert code == 1 and data == b"" and "file" not in summary_of(err)
    code, data, err, _ = run(
        monkeypatch,
        ["get", "export", "--out", "-"],
        [("export", HttpResponse(b"", content_type="text/csv"), False)],
    )
    assert code == 0 and data == b""
    assert summary_of(err)["file"] == {
        "sha256": hashlib.sha256(b"").hexdigest(),
        "size": 0,
    }
    code, data, err, dispatcher = run(
        monkeypatch, ["get", "export", "--out", "-", "--watch", "5"], []
    )
    assert code == 2 and dispatcher.calls == []


class ExportDispatcher(FakeDispatcher):
    """A fake dispatcher that resolves the export form's target to its route."""

    def resolve_link(self, href, current):
        """/admin/NAME/ is the page NAME; anything else stays a URL."""
        name = href.strip("/").removeprefix("admin/")
        if href.startswith("/admin/") and "/" not in name:
            return {"page": name, "args": {}, "query": {}}
        return {"url": href}


# A page whose export form posts to the ``export`` download route, which
# the view answers with the file itself (a page download).
EXPORT_FORM = (
    '<form id="table-export" method="post" action="/admin/export/">'
    '<input type="hidden" name="action" value="export">'
    '<label for="fmt">Format</label><select id="fmt" name="format">'
    '<option value="csv" selected>CSV</option></select>'
    '<button type="submit">Export</button></form>'
)


def export_post(monkeypatch, argv, answer, adapter=None):
    """Read Status, then post its export form; returns run's result."""
    dispatcher = ExportDispatcher(
        [("status", html(EXPORT_FORM), False), *([answer] if answer else [])]
    )
    monkeypatch.setattr(cli, "Dispatcher", lambda **options: dispatcher)
    raw = io.BytesIO()
    out = io.TextIOWrapper(raw, encoding="utf-8")
    err = io.StringIO()
    code = cli.main(
        adapter or FakeAdapter(),
        ["post", "status", "--form", "table-export", *argv],
        stdin=io.BytesIO(b""),
        stdout=out,
        stderr=err,
    )
    out.flush()
    return code, raw.getvalue(), err.getvalue(), dispatcher


def attachment(body, name="export.csv"):
    """A view's file answer, as a page download sends it."""
    response = HttpResponse(body, content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    return response


def test_post_out_saves_a_download_the_view_answers_with(monkeypatch):
    """A form that posts to a file route writes the answer's bytes, and only
    them, to the --out payload, with their size and digest in the summary;
    without --out, or from a read-only session, nothing is posted."""
    body = b"when,what\n2026-12-06,saved\n"
    code, data, err, dispatcher = export_post(
        monkeypatch, ["--out", "-"], ("export", attachment(body), False)
    )
    assert code == 0, err
    assert data == body
    summary = summary_of(err)
    assert summary["file"] == {
        "sha256": hashlib.sha256(body).hexdigest(),
        "size": len(body),
    }
    assert summary["outcome"]["result"] == "none"
    method, name, options = dispatcher.calls[1]
    assert (method, name) == ("post", "export")
    assert options["data"] == {"action": ["export"], "format": ["csv"]}

    # Without --out the bytes would be lost: refused before posting.
    code, data, _, dispatcher = export_post(monkeypatch, [], None)
    assert code == 2 and lines(data)[0]["error"]["code"] == "usage"
    assert [call[0] for call in dispatcher.calls] == ["get"]
    # A read-only session downloads nothing.
    code, data, err, dispatcher = export_post(
        monkeypatch, ["--out", "-"], None, FakeAdapter(read_only=True)
    )
    assert code == 1 and data == b"" and "file" not in summary_of(err)
    assert [call[0] for call in dispatcher.calls] == ["get"]


def test_post_out_saves_any_attachment_and_never_a_refusal(monkeypatch):
    """An attachment answered by an action route is the file too; a refusal
    under --out writes no file (AUTO-R-011)."""
    adapter = FakeAdapter()
    routes = adapter.routes()
    adapter.routes = lambda: [*routes, Route("action", "action", personal_data=False)]
    body = b"%PDF-1.7 fake"
    dispatcher = ExportDispatcher(
        [
            ("settings", html(), False),
            ("settings", attachment(body, "report.pdf"), False),
        ]
    )
    monkeypatch.setattr(cli, "Dispatcher", lambda **options: dispatcher)
    raw, err = io.BytesIO(), io.StringIO()
    out = io.TextIOWrapper(raw, encoding="utf-8")
    code = cli.main(
        adapter,
        ["post", "settings", "--form", "f", "--out", "-"],
        stdin=io.BytesIO(b""),
        stdout=out,
        stderr=err,
    )
    out.flush()
    assert code == 0 and raw.getvalue() == body
    code, data, err, _ = export_post(
        monkeypatch, ["--out", "-"], ("export", html(status=400), False)
    )
    assert code == 1 and data == b"" and "file" not in summary_of(err)
    # A download route that answers with a page sent no file: none is written.
    code, data, err, _ = export_post(
        monkeypatch, ["--out", "-"], ("export", html(), False)
    )
    assert code == 1 and data == b""
    assert summary_of(err)["error"]["code"] == "not_available"


def test_get_of_a_download_a_form_posts_is_a_usage_error(monkeypatch):
    """Such a view refuses GET (405): the caller is told to post its form."""
    code, data, err, _ = run(
        monkeypatch,
        ["get", "export", "--out", "-"],
        [("export", HttpResponse(status=405), False)],
    )
    assert code == 2 and data == b""
    assert summary_of(err)["error"]["code"] == "usage"


def test_rendered_text_carries_no_control_characters(monkeypatch):
    """Page text reaches a terminal raw, so escapes are dropped."""
    code, data, _, _ = run(
        monkeypatch,
        ["get", "status", "--text"],
        [("status", html("<p>bell\x07 esc\x1b[31m</p>"), False)],
    )
    assert code == 0 and b"\x07" not in data and b"\x1b" not in data
    assert b"bell esc[31m" in data


# ------------------------------------------------------------ --html --text


def test_html_and_text_print_the_masked_page(monkeypatch):
    """The page as rendered, the CSRF token masked and known secrets redacted."""
    code, data, _, _ = run(
        monkeypatch, ["get", "status", "--html"], [("status", html(), False)]
    )
    assert code == 0 and b"<h1>Status</h1>" in data and CSRF.encode() not in data
    code, data, _, _ = run(
        monkeypatch, ["get", "status", "--text"], [("status", html(), False)]
    )
    assert code == 0 and data.decode().splitlines()[:2] == ["Status", "Line one"]
    # A failure keeps its JSON document, so its code is never lost.
    code, data, _, _ = run(
        monkeypatch,
        ["get", "status", "--html"],
        [("status", html(status=403), False)],
    )
    assert code == 1 and lines(data)[0]["error"]["code"] == "denied"


# ---------------------------------------------------- --secret and uploads


def settings_post(monkeypatch, argv, stdin=b"", echo=""):
    """Read Settings, then post its form; returns run's result."""
    return run(
        monkeypatch,
        ["post", "settings", "--form", "f", *argv],
        [
            ("settings", html(), False),
            ("settings", html(echo), True),
        ],
        stdin=stdin,
    )


def test_a_secret_comes_only_from_its_frame_and_is_never_printed(monkeypatch):
    """--secret key=- reads its tagged frame; the value is sent and redacted."""
    code, data, _, dispatcher = settings_post(
        monkeypatch,
        ["--secret", "key=-"],
        stdin=frame("pk-fake-secret/1", SECRET.encode()),
        echo=f"<p>{SECRET}</p>",
    )
    assert code == 0, data
    sent = dispatcher.calls[1][2]["data"]
    assert sent["key"] == [SECRET]
    assert SECRET.encode() not in data
    [document] = lines(data)
    [field] = [f for f in document["forms"][0]["fields"] if f["name"] == "key"]
    assert field["secret"] is True and field["value"] is None


@pytest.mark.parametrize(
    "argv",
    [
        # A declared secret field as a plain argument, even a textarea.
        ["key=plain-value"],
        # --secret for a field that is not declared.
        ["--secret", "reason=-"],
        # A path, which only the host half may read.
        ["--secret", "key=/tmp/key"],
        ["--secret", "key=-", "--secret", "key=-"],
    ],
)
def test_a_secret_is_refused_any_other_way(monkeypatch, argv):
    """Each is a usage error before anything is posted."""
    code, data, _, dispatcher = settings_post(
        monkeypatch, argv, stdin=frame("pk-fake-secret/1", b"value")
    )
    assert code == 2 and lines(data)[0]["error"]["code"] == "usage"
    assert len(dispatcher.calls) == 1


def test_a_secret_that_is_not_utf8_is_invalid(monkeypatch):
    """Refused with exit 1, naming no part of it, before anything is posted."""
    code, data, _, dispatcher = settings_post(
        monkeypatch, ["--secret", "key=-"], stdin=frame("pk-fake-secret/1", b"\xff")
    )
    assert code == 1 and lines(data)[0]["error"]["code"] == "invalid"
    assert len(dispatcher.calls) == 1


@pytest.mark.parametrize("value", [b"", b"\n", b" \t\r\n" * 7])
def test_an_empty_secret_is_refused_before_anything_is_sent(monkeypatch, value):
    """An empty or blank file would read to the page as "keep the current
    key" and so as success; it is a usage error (exit 2) that says neither
    what the file held nor how long it was (#3754)."""
    code, data, err, dispatcher = settings_post(
        monkeypatch, ["--secret", "key=-"], stdin=frame("pk-fake-secret/1", value)
    )
    [document] = lines(data)
    assert code == 2 and document["error"]["code"] == "usage"
    # The page was read for its form; no POST followed.
    assert [method for method, _, _ in dispatcher.calls] == ["get"]
    detail = document["error"]["detail"]
    assert detail == "The --secret value is empty; nothing was sent."
    assert not any(character.isdigit() for character in detail + err)


# ---------------------------------------------------- what an outage changed


class Outage(Exception):
    """A lost connection, which the fake product calls ``unavailable``."""


class OutageAdapter(FakeAdapter):
    """Names an outage, marks some 503s as changing nothing, maps a reason."""

    def classify(self, error, *, sent):
        """An ``Outage`` is temporary, as each product's outages are."""
        if isinstance(error, Outage):
            return "unavailable"
        return super().classify(error, sent=sent)

    def nothing_changed(self, answer):
        """The fake product's own mark."""
        return getattr(answer, "marked", False)


def post_met(monkeypatch, answer, *, started, marked=False):
    """Post Settings' form to a page that answers, or raises, ``answer``.

    ``started`` says whether the POST reached the view; returns the exit and
    the document.
    """
    posted = SimpleNamespace(
        view_started=started, view_answer=SimpleNamespace(marked=marked)
    )

    class Meeting(FakeDispatcher):
        """Keeps the POST's request as the real dispatcher does."""

        def dispatch(self, method, name, **options):
            """The page for the read, then ``answer`` for the POST."""
            if method == "post":
                self.posted = posted
                if isinstance(answer, Exception):
                    raise answer
            return super().dispatch(method, name, **options)

    monkeypatch.setattr(
        cli,
        "Dispatcher",
        lambda **options: Meeting(
            [("settings", html(), False), ("settings", answer, False)]
        ),
    )
    out = io.StringIO()
    code = cli.main(
        OutageAdapter(),
        ["post", "settings", "--form", "f"],
        stdin=io.BytesIO(),
        stdout=out,
        stderr=io.StringIO(),
    )
    return code, json.loads(out.getvalue())


@pytest.mark.parametrize("raised", [False, True])
@pytest.mark.parametrize(
    ("started", "marked", "expected"),
    [
        # Maintenance, or an outage while admitting: the view never ran.
        (False, False, (3, "unavailable")),
        # The view ran and says that it changed nothing.
        (True, True, (3, "unavailable")),
        # It ran and may have committed before the outage: never "nothing
        # changed" (#3754).
        (True, False, (6, "outcome_unknown")),
    ],
)
def test_an_outage_is_unavailable_only_when_nothing_can_have_changed(
    monkeypatch, raised, started, marked, expected
):
    """A 503 and an outage a view leaves uncaught both follow the rule."""
    answer = Outage("lost") if raised else html(status=503)
    code, document = post_met(monkeypatch, answer, started=started, marked=marked)
    assert (code, document["error"]["code"]) == expected
    nothing_changed = "nothing changed" in document["error"]["message"]
    assert nothing_changed is (code == 3)


def test_an_outage_whose_request_is_not_known_is_an_unknown_outcome(monkeypatch):
    """Without the POST's request to ask, the answer is the careful one."""
    code, data, _, _ = run(
        monkeypatch,
        ["post", "settings", "--form", "f"],
        [("settings", html(), False), ("settings", html(status=503), False)],
    )
    assert code == 6 and lines(data)[0]["error"]["code"] == "outcome_unknown"


def test_a_read_that_meets_an_outage_is_still_unavailable(monkeypatch):
    """A ``get`` changes nothing, so its 503 stays exit 3."""
    code, data, _, _ = run(
        monkeypatch, ["get", "settings"], [("settings", html(status=503), False)]
    )
    assert code == 3 and lines(data)[0]["error"]["code"] == "unavailable"


def test_an_upload_comes_from_its_frame_after_the_secret(monkeypatch):
    """Frames follow the host half's order; a path upload is refused."""
    code, data, _, dispatcher = settings_post(
        monkeypatch,
        ["--secret", "key=-", "upload=@-", "reason=-"],
        stdin=frame("pk-fake-secret/1", SECRET.encode())
        + frame(frames.FILE_TAG, b"PNG", "upload", "logo.png")
        + b"typed reason\n",
    )
    assert code == 0, data
    sent = dispatcher.calls[1][2]["data"]
    assert sent["upload"] == [("logo.png", b"PNG")]
    assert sent["reason"] == ["typed reason"]
    code, data, _, _ = settings_post(monkeypatch, ["upload=@/etc/passwd"])
    assert code == 2


def test_from_dash_reads_the_saved_document_frame(monkeypatch, tmp_path):
    """--from - takes the page document from its frame, before any other."""
    code, data, _, _ = run(
        monkeypatch, ["get", "settings"], [("settings", html(), False)]
    )
    saved = data
    code, data, _, dispatcher = run(
        monkeypatch,
        ["post", "--from", "-", "--form", "f", "reason=why"],
        [("settings", html(), True)],
        stdin=frame(frames.DOCUMENT_TAG, saved),
    )
    assert code == 0, data
    assert dispatcher.calls[0][1] == "settings"
    assert dispatcher.calls[0][2]["data"]["reason"] == ["why"]


@pytest.mark.parametrize(
    "status, expected",
    [
        (400, "invalid"),
        (403, "denied"),
        (404, "not_available"),
        (409, "stale_version"),
        (410, "not_available"),
        (422, "denied"),
    ],
)
def test_a_refused_read_says_what_happened(monkeypatch, status, expected):
    """A ``get``'s refusal has its status's code, as a ``post``'s has (#3762)."""
    code, data, _, _ = run(
        monkeypatch, ["get", "settings"], [("settings", html(status=status), False)]
    )
    [document] = lines(data)
    assert code == 1 and document["error"]["code"] == expected
    assert document["outcome"]["reason"] == expected
