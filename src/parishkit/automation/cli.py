"""The shared command line: ``pages``, ``get``, ``post`` and ``help``.

The shape is the automation spec's "The generic interface":

```text
<command> pages [--search TEXT]
<command> get PAGE [ARG=VALUE ...] [--watch SECONDS [--timeout SECONDS]]
              [--out -] [--html | --text]
<command> get --from FILE|- --form ID [FIELD=VALUE ...]      (a GET form)
<command> post PAGE --form ID [--arg ARG=VALUE ...] [FIELD=VALUE ...]
               [FIELD=@-] [--secret FIELD=-] [--yes] [--request-key UUID]
               [--submit NAME[=VALUE]] [--out -] [--html | --text]
<command> post --from FILE|- --form ID [FIELD=VALUE ...] [--yes] [...]
<command> help [TOPIC]
```

A product's own options (Stewardship: ``--config`` and
``--session-stdin``) come from its adapter. Nothing printed ever carries a
secret the adapter names, a CSRF token or exception text, and logs carry
only the route, form id, outcome and correlation id, never field values.

- **Output.** A command prints one JSON document to standard output; a
  watch prints one per read, newline-delimited, with ``final`` false on all
  but the last. ``--html`` and ``--text`` print the rendered page instead,
  masked (``render``); a failure still prints its JSON document.
- **Files.** The command runs where host paths cannot be read, so the host
  half sends every host file as a frame after the session preamble
  (``frames``): ``--from -`` a saved page document, ``--secret FIELD=-`` a
  secret field's value and ``FIELD=@-`` an upload. ``--from PATH`` still
  reads a file the command itself can read.
- **``--out -``.** The host half writes the file: the payload (the page
  document, the rendered page, or a download's bytes) goes to standard
  output and nothing else does, and one summary document with the
  payload's ``file`` size and SHA-256 goes to standard error last, naming
  only the page, the outcome's closed words and any error, so it carries
  no personal data. Only with ``--out`` may a personal-data page be read,
  and only from a full-scope session; a download (a ``file`` route) needs
  ``--out`` too, and a read-only session may not download (AUTO-R-012,
  AUTO-R-013).
"""

import argparse
import contextlib
import hashlib
import html
import json
import logging
import re
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode

from . import errors, frames
from .adapter import OUTCOME_EXITS
from .dispatch import Dispatcher
from .document import (
    HELP_SCHEMA,
    PAGE_SCHEMA,
    PAGES_SCHEMA,
    error_document,
    page_document,
)
from .extract import extract
from .forms import parse_assignments, split_uploads, submission
from .render import mask_html, page_text

LOG = logging.getLogger("parishkit.automation")
VERBS = ("pages", "get", "post", "help")
REDACTED = "[redacted]"
# A secret shorter than this is never searched for in output: it could
# match ordinary text by chance and say nothing about a leak.
SECRET_MINIMUM = 8
# --watch SECONDS, and its --timeout's default and maximum (three hours,
# the progress pages' own give-up limit).
WATCH_MINIMUM, WATCH_MAXIMUM = 2, 300
WATCH_TIMEOUT = 3 * 60 * 60
# The failures that end a watch with its last document, which --out keeps.
WATCH_ENDS = frozenset({"watch_timeout", "watch_interrupted"})
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


USAGE = """<command> pages [--search TEXT]
<command> get PAGE [ARG=VALUE ...] [--watch SECONDS [--timeout SECONDS]]
              [--out FILE] [--html | --text]
<command> get --from FILE --form ID [FIELD=VALUE ...] [--submit NAME[=VALUE]]
              [--out FILE] [--html | --text]
<command> post PAGE --form ID [--arg ARG=VALUE ...] [FIELD=VALUE ...]
               [FIELD=@PATH ...] [--secret FIELD=PATH|-] [--submit NAME[=VALUE]]
               [--yes] [--request-key UUID] [--out FILE] [--html | --text]
<command> post --from FILE --form ID [FIELD=VALUE ...] [--yes] [...]
<command> help [TOPIC]"""


class _Parser(argparse.ArgumentParser):
    """A parser that never prints argparse's message, which may echo input."""

    def __init__(self, *args, **kwargs):
        """Refuse abbreviated options, so a typo never selects another one."""
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)

    def error(self, message):
        """Raise a usage error instead of printing argparse's message."""
        raise errors.UsageError("The command line is not valid.")


def _request_key(value):
    """A request key: a canonical UUID4."""
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        raise argparse.ArgumentTypeError("not a UUID") from None
    if parsed.version != 4 or str(parsed) != value:
        raise argparse.ArgumentTypeError("not a UUID4")
    return value


def verb_parser(adapter, verb):
    """The parser of one verb, with the adapter's own options."""
    parser = _Parser(prog=f"{adapter.program} {verb}")
    if verb == "pages":
        parser.add_argument("--search")
    elif verb == "help":
        parser.add_argument("topic", nargs="?")
    else:
        parser.add_argument("items", nargs="*", metavar="PAGE|NAME=VALUE")
        parser.add_argument("--from", dest="source", type=Path)
        parser.add_argument("--form")
        parser.add_argument("--table")
        parser.add_argument("--row", type=int)
        parser.add_argument("--submit")
        parser.add_argument("--out")
        rendered = parser.add_mutually_exclusive_group()
        rendered.add_argument("--html", action="store_true")
        rendered.add_argument("--text", action="store_true")
        if verb == "get":
            parser.add_argument("--watch", type=int)
            parser.add_argument("--timeout", type=int)
        if verb == "post":
            parser.add_argument("--arg", action="append", default=[])
            parser.add_argument("--yes", action="store_true")
            parser.add_argument("--request-key", type=_request_key)
            parser.add_argument("--secret", action="append", default=[])
    adapter.add_arguments(parser)
    return parser


def parse(adapter, argv):
    """Parse a command line: the verb first, then its own arguments."""
    if not argv or argv[0] not in VERBS:
        raise errors.UsageError("A verb is required.")
    args = verb_parser(adapter, argv[0]).parse_intermixed_args(argv[1:])
    args.verb = argv[0]
    if args.verb in {"get", "post"}:
        if args.source is not None:
            if args.form is None:
                raise errors.UsageError("--from needs --form.")
            args.page, args.values = None, args.items
        else:
            if not args.items:
                raise errors.UsageError("A page is required.")
            args.page, args.values = args.items[0], args.items[1:]
            if args.verb == "post" and args.form is None:
                raise errors.UsageError("post needs --form.")
            if args.verb == "get" and (
                args.form is not None
                or args.submit is not None
                or args.row is not None
                or args.table is not None
            ):
                raise errors.UsageError("get --form, --submit and --row need --from.")
        if args.verb == "post" and args.source is not None and args.arg:
            # The saved form names its own target and arguments.
            raise errors.UsageError("--arg does not go with --from.")
        if args.table is not None and args.row is None:
            raise errors.UsageError("--table goes with --row.")
        if args.out is not None and args.out != "-":
            # The host half writes the file (AUTO-R-011); the command
            # only streams it.
            raise errors.UsageError("--out is written by the host half.")
        _check_watch(args)
    return args


def _check_watch(args):
    """``--watch`` and ``--timeout``: bounded, and only for reading a page."""
    watch = getattr(args, "watch", None)
    timeout = getattr(args, "timeout", None)
    if watch is None:
        if timeout is not None:
            raise errors.UsageError("--timeout goes with --watch.")
        return
    if args.source is not None:
        raise errors.UsageError("--watch reads a page, not a form.")
    if not WATCH_MINIMUM <= watch <= WATCH_MAXIMUM:
        raise errors.UsageError("--watch is 2 to 300 seconds.")
    if timeout is None:
        args.timeout = WATCH_TIMEOUT
    elif not 1 <= timeout <= WATCH_TIMEOUT:
        raise errors.UsageError("--timeout is at most three hours.")


def pairs(items):
    """``ARG=VALUE`` items as a dict (a route argument or a query parameter)."""
    values = {}
    for item in items:
        name, separator, value = item.partition("=")
        if not separator or not name or name in values:
            raise errors.UsageError("An argument is given once, as ARG=VALUE.")
        values[name] = value
    return values


class Output:
    """Where a command's documents go, in its output mode (AUTO-R-005, 011, 013).

    Without ``--out`` each document is one line on standard output. With
    ``--out -`` every payload (documents, rendered pages or a download's
    bytes) goes to standard output as bytes, counted and hashed, and
    ``finish`` writes the summary to standard error. Every text payload is
    redacted first (AUTO-R-019).
    """

    def __init__(self, stdout, stderr, *, mode="json", out=False, csrf_fields=()):
        """``mode`` is ``json``, ``html`` or ``text``."""
        self.stdout = stdout
        self.stderr = stderr
        self.mode = mode
        self.out = out
        self.csrf_fields = csrf_fields
        self.digest = hashlib.sha256()
        self.size = 0

    def text(self, document, body, secrets, secret_names):
        """One document's printed text: the JSON, or the masked page.

        A failure, or a page that drew no HTML that may be shown, prints
        its JSON document in every mode, so its error code is never lost.
        """
        if self.mode != "json" and body is not None and document.get("ok"):
            page = mask_html(
                body, csrf_fields=self.csrf_fields, secret_names=secret_names
            )
            text = page if self.mode == "html" else page_text(page)
            # Page text reaches a terminal raw, where JSON would escape it:
            # no control character but a newline or a tab.
            text = CONTROL.sub("", text)
        else:
            text = json.dumps(document, sort_keys=True)
        # redact() removes every written form secret_forms() names, so a
        # secret the page drew HTML-escaped is caught in --html too.
        return redact(text, secrets)

    def write(self, document, *, body=None, data=None, secrets=(), secret_names=()):
        """Print one document, or (``data``, with ``--out`` only) a download's bytes."""
        if data is None:
            payload = self.text(document, body, secrets, secret_names) + "\n"
            if not self.out:
                print(payload, end="", file=self.stdout, flush=True)
                return
            data = payload.encode("utf-8")
        stream = getattr(self.stdout, "buffer", self.stdout)
        stream.write(data)
        stream.flush()
        self.digest.update(data)
        self.size += len(data)

    def finish(self, document, secrets=()):
        """With ``--out``, the summary on standard error, last (AUTO-R-013).

        It names the page and the outcome's closed words, never the page's
        own text, and the payload's size and SHA-256 once anything was
        written, which the host half checks before naming the file.
        """
        if not self.out:
            return
        summary = {
            key: document[key]
            for key in ("schema", "ok", "correlation_id", "session", "status")
            if key in document
        }
        summary["page"] = {"name": (document.get("page") or {}).get("name")}
        outcome = document.get("outcome")
        if outcome:
            summary["outcome"] = {
                key: outcome.get(key) for key in ("result", "reason", "status")
            }
        error = document.get("error")
        if error:
            summary["error"] = {
                key: error[key]
                for key in ("code", "message", "reason", "request_key")
                if error.get(key) is not None
            }
        if document.get("request_key"):
            summary["request_key"] = document["request_key"]
        if self.size or document.get("ok"):
            # A success names its file even when it is empty (a download
            # of no bytes), so the host half writes it rather than nothing.
            summary["file"] = {"sha256": self.digest.hexdigest(), "size": self.size}
        text = json.dumps(summary, sort_keys=True)
        print(redact(text, secrets), file=self.stderr, flush=True)


class Command:
    """One invocation of ``get`` or ``post`` inside an admitted session."""

    def __init__(self, adapter, args, invocation, *, stdin, stderr, output=None):
        """Build the dispatcher on the web's own request handler."""
        self.adapter = adapter
        self.args = args
        self.invocation = invocation
        self.stdin = stdin
        self.stderr = stderr
        self.output = output or Output(None, stderr)
        self.out = getattr(args, "out", None) is not None
        # The rendered page of the last document, for --html and --text;
        # a download's bytes; the values --secret gave, redacted from all
        # output.
        self.body = None
        self.data = None
        self.secret_values = []
        self.declared = adapter.secret_fields()
        self.secret_names = {name for _, name in self.declared}
        self.routes = {route.name: route for route in adapter.routes()}
        self.dispatcher = Dispatcher(
            namespace=adapter.namespace,
            host=adapter.host(invocation),
            prepare=lambda request: adapter.prepare(invocation, request),
            headers=adapter.request_headers(invocation),
            checks_parameters=adapter.checks_parameters,
        )
        self.sent = False
        # What the invocation's log line names (AUTO-R-020): closed values only.
        self.logged = {"route": getattr(args, "page", None)}

    # ------------------------------------------------------------ routes

    def route(self, name, *, reading=True):
        """The route ``name`` may be read or posted to, or a usage refusal."""
        route = self.routes.get(name)
        if route is None:
            raise errors.UsageError("Unknown page.")
        if route.excluded or route.secret:
            raise errors.Excluded("Excluded page.")
        if reading and route.kind == "file":
            if not self.out:
                raise errors.UsageError("A download needs --out.")
            if self.invocation.read_only:
                raise errors.Denied("A read-only session cannot download.")
        if reading and route.personal_data is not False:
            # Undeclared counts as personal (AUTO-R-013: no default): only
            # to a file, and only from a full-scope session.
            if not self.out:
                raise errors.PersonalData("Personal data page.")
            if self.invocation.read_only:
                raise errors.Denied("A read-only session cannot read personal data.")
        return route

    def printable(self, route):
        """Whether a page's document may be printed in this invocation.

        A personal-data page's may, only to an ``--out`` file and from a
        full-scope session (AUTO-R-013).
        """
        return bool(
            route is not None
            and not route.excluded
            and not route.secret
            and route.kind != "file"
            and (
                route.personal_data is False
                or (self.out and not self.invocation.read_only)
            )
        )

    def landing(self, landed):
        """Follow a redirect only to a page whose document may be printed."""
        self.adapter.landing(self.invocation, landed)
        return self.printable(self.routes.get(landed["name"]))

    def mark_secrets(self, form, page):
        """Mark the adapter's declared secret fields of a form (AUTO-R-011).

        The declaration, not the input type, makes a field secret (a key
        pasted into a textarea is one): its value is dropped from the
        document and only ``--secret`` may give it. Applied to every form
        read and again to a form taken from a saved document, which may
        have been edited.
        """
        for item in form.get("fields", ()):
            if (page, item["name"]) in self.declared:
                item["secret"] = True
                item["value"] = None

    # --------------------------------------------------------- documents

    def document(self, method, result):
        """The page document of a dispatch's final answer."""
        landed = result.landed
        route = self.routes.get(landed["name"]) if landed["name"] else None
        page = {
            "name": landed["name"],
            "args": landed["args"],
            "query": landed["query"],
            "title": route.title if route else None,
            "group": route.group if route else None,
        }
        response = result.response
        printable = response.status_code not in {
            301,
            302,
            303,
            307,
            308,
        } and self.printable(route)
        extracted = {}
        self.body = None
        if printable:
            content_type = response.get("Content-Type", "")
            body = response.content.decode(response.charset or "utf-8", "replace")
            if content_type.startswith("application/json"):
                extracted = {"data": json.loads(body)} if route.kind == "status" else {}
            elif content_type.startswith("text/html"):
                current = self.dispatcher.path(landed["name"], landed["args"])[0]
                if landed["query"]:
                    current += "?" + urlencode(landed["query"], doseq=True)
                extracted = extract(
                    body,
                    markup=self.adapter.markup,
                    resolve_link=lambda href: self.dispatcher.resolve_link(
                        href, current
                    ),
                    menu=landed["name"] == self.adapter.home,
                )
                self.body = body
                for form in self._all_forms(extracted):
                    kind = self.adapter.confirm_kind(landed["name"], form)
                    if kind and not form.get("confirm"):
                        form["confirm"] = kind
                    target = form.get("target") or {}
                    self.mark_secrets(form, target.get("page") or landed["name"])
        outcome = self.adapter.read_outcome(method, result, extracted)
        if outcome is not None and method == "post":
            # The POST's own status; ``status`` is the printed page's.
            outcome = {**outcome, "status": result.status}
        document = page_document(
            correlation_id=self.invocation.correlation_id,
            session=self.invocation.session,
            extracted=extracted,
            page=page,
            status=response.status_code,
            outcome=outcome,
        )
        if outcome is None:
            # Unreadable: the caller reports outcome_unknown (exit 6).
            document["outcome"] = None
        if not printable:
            # A page whose document may not be printed (excluded, personal
            # data, or a redirect not followed): its name and outcome only.
            document = {
                key: document[key]
                for key in (
                    "schema",
                    "ok",
                    "correlation_id",
                    "session",
                    "page",
                    "status",
                    "outcome",
                )
            }
            document["page"] = {"name": landed["name"]}
        return document

    @staticmethod
    def _all_forms(extracted):
        """Every form of a page, its rows' included."""
        yield from extracted.get("forms", ())
        for table in extracted.get("tables", ()):
            for row in table["rows"]:
                yield from row.get("forms", ())

    # ------------------------------------------------------------- forms

    def saved_document(self):
        """The page document ``--from`` names: a successful pk-page/1.

        ``--from -`` takes it from the host half's document frame, the first
        after the preamble; any other value is a file this process reads.
        """
        try:
            if str(self.args.source) == "-":
                text = frames.read_document(self.stdin).decode("utf-8")
            else:
                text = self.args.source.read_text(encoding="utf-8")
            document = json.loads(text)
        except (OSError, UnicodeDecodeError, ValueError):
            raise errors.UsageError("The --from file is not a page document.") from None
        if not (
            isinstance(document, dict)
            and document.get("schema") == PAGE_SCHEMA
            and document.get("ok") is True
            and isinstance(document.get("page"), dict)
        ):
            raise errors.UsageError("The --from file is not a page document.")
        return document

    def find_form(self, document):
        """The form ``--form`` names, from the page or one table row."""
        forms = document.get("forms") or []
        if self.args.row is not None:
            tables = document.get("tables") or []
            if self.args.table is not None:
                tables = [
                    table for table in tables if table.get("id") == self.args.table
                ]
            if len(tables) != 1:
                raise errors.UsageError("Name the table with --table.")
            rows = tables[0].get("rows") or []
            if not 0 <= self.args.row < len(rows):
                raise errors.UsageError("No such row.")
            forms = rows[self.args.row].get("forms") or []
        found = [form for form in forms if form.get("id") == self.args.form]
        if len(found) != 1:
            raise errors.UsageError("No single form has that id.")
        return found[0]

    def target(self, form, document):
        """The page a form submits to: its target, else the page it is on."""
        target = form.get("target") or {}
        if target.get("page"):
            return (
                target["page"],
                dict(target.get("args") or {}),
                dict(target.get("query") or {}),
            )
        if target.get("url"):
            raise errors.UsageError("The form leaves the admin pages.")
        page = document["page"]
        return page["name"], dict(page.get("args") or {}), {}

    # ------------------------------------------------------------- verbs

    def get(self):
        """Read a page, or submit a GET form from a saved document."""
        if self.args.source is None:
            arguments = pairs(self.args.values)
            route = self.route(self.args.page)
            if route.kind == "file":
                if self.args.watch is not None:
                    raise errors.UsageError("A download is not watched.")
                return self.download(route, arguments)
            if self.args.watch is not None:
                return self.watch(arguments)
            result = self.dispatcher.dispatch(
                "get", self.args.page, args=arguments, landing=self.landing
            )
            return self.read(self.document("get", result), result)
        document = self.saved_document()
        form = self.find_form(document)
        if form.get("method") != "get":
            raise errors.UsageError("That form is posted; use post.")
        values = parse_assignments(self.args.values, stdin=self.stdin)
        data = submission(form, values, submitter=self.args.submit)
        name, arguments, query = self.target(form, document)
        if self.route(name).kind == "file":
            # Its bytes would be lost in a page document.
            raise errors.UsageError("A download is read with get PAGE --out.")
        for key, items in data.items():
            query[key] = items if len(items) > 1 else items[0]
        self.logged.update(route=name, form=form["id"])
        result = self.dispatcher.dispatch(
            "get", name, args=arguments, query=query, landing=self.landing
        )
        return self.read(self.document("get", result), result)

    def download(self, route, arguments):
        """Fetch a download's bytes for ``--out`` (a ``file`` route).

        Only the route's own 200 answer is a download; a redirect (an
        export not ready yet sends its status page) is not followed and is
        ``not_available``, and an error status is the page's refusal, so
        nothing but the file's bytes is ever written as the file.
        """

        def stop(landed):
            """Check the page a redirect reaches, but never read it."""
            self.adapter.landing(self.invocation, landed)
            return False

        result = self.dispatcher.dispatch(
            "get", route.name, args=arguments, landing=stop
        )
        document = self.document("get", result)
        response = result.response
        if response.status_code == 405:
            # A download its page's form posts (an export the view answers
            # with the file): read with that form's post --out, not get.
            raise errors.UsageError("That download is a form's answer; use post --out.")
        if response.status_code != 200 or result.redirected:
            if response.status_code >= 400:
                return self.read(document, result)
            return self.failed(document, "not_available")
        try:
            if response.streaming:
                self.data = b"".join(response.streaming_content)
            else:
                self.data = response.content
        finally:
            response.close()
        return document, errors.DONE

    @staticmethod
    def file_answer(route, result):
        """Whether a POST's answer is a file: the view's own 200 download.

        A 200 answer the view marks as an attachment (``Content-Disposition``),
        or a ``file`` route's 200 answer that is not a page (HTML), never one
        reached by a redirect, which is a page.
        """
        response = result.response
        if result.redirected or result.status != 200 or response.status_code != 200:
            return False
        disposition = response.get("Content-Disposition", "")
        if disposition.lower().startswith("attachment"):
            return True
        page = response.get("Content-Type", "").startswith("text/html")
        return route.kind == "file" and not page

    def watch(self, arguments):
        """Re-read a page that updates itself until it settles (AUTO-R-011).

        Every read but the first carries the adapter's passive-read marker,
        so it renews nothing and records no view the page's own re-read
        would not. Each document but the last is printed here with
        ``final`` false; the caller prints the last. A read the page
        refuses ends the watch with that refusal; past ``--timeout`` the
        watch logs what it waited for and exits 7 (``watch_timeout``) with
        the last document, and SIGINT does the same (``watch_interrupted``).
        """
        page = self.args.page
        started = time.monotonic()
        headers = None
        document = None
        try:
            while True:
                result = self.dispatcher.dispatch(
                    "get", page, args=arguments, landing=self.landing, headers=headers
                )
                document, code = self.read(self.document("get", result), result)
                if code != errors.DONE or not document.get("live"):
                    document["final"] = True
                    return document, code
                elapsed = time.monotonic() - started
                if elapsed >= self.args.timeout:
                    self.adapter.watch_timed_out(
                        self.invocation,
                        page,
                        arguments,
                        self.args.timeout,
                        int(elapsed),
                    )
                    document["final"] = True
                    return self.failed(document, "watch_timeout")
                document["final"] = False
                self.emit(document)
                headers = self.adapter.passive_headers(self.invocation)
                self.adapter.watch_wait(
                    self.invocation,
                    min(self.args.watch, max(0.0, self.args.timeout - elapsed)),
                )
        except KeyboardInterrupt:
            if document is None:
                raise errors.WatchInterrupted("Stopped before any read.") from None
            document["final"] = True
            return self.failed(document, "watch_interrupted")

    def secrets(self):
        """Every secret this invocation's output must never carry."""
        return [*self.adapter.secrets(self.invocation), *self.secret_values]

    def emit(self, document):
        """Print one document in the invocation's output mode."""
        self.output.write(
            document,
            body=self.body,
            data=self.data,
            secrets=self.secrets(),
            secret_names=self.secret_names,
        )

    def failed(self, document, code, *, reason=None, detail=None):
        """``document`` as a failure: ``ok`` false and its closed ``error``.

        The page's members stay, so the caller still sees what the page
        showed; ``reason`` is the page's own closed reason, when it gave one.
        """
        document["ok"] = False
        document["error"] = {"code": code, "message": self.adapter.message(code)}
        if reason:
            document["error"]["reason"] = reason
        if detail:
            document["error"]["detail"] = detail
        return document, self.adapter.exit_of(code)

    def read(self, document, result):
        """A read's document and exit: a page that refused to open exits 1.

        The view's 5xx answer is a temporary failure (exit 3); any other
        error status is the page's refusal (exit 1).
        """
        status = result.response.status_code
        if status >= 500:
            return self.failed(document, "unavailable")
        if status >= 400:
            message = next(
                (
                    notice["text"]
                    for notice in document.get("notices", ())
                    if notice["level"] == "error"
                ),
                None,
            )
            code = self.adapter.read_refusal(result.response)
            document["outcome"] = {
                "result": "refused",
                "reason": code,
                "message": message,
            }
            return self.failed(document, code, detail=message)
        return document, errors.DONE

    def refusal(self, document):
        """A POST the page refused or found invalid: a failure, exit 1."""
        outcome = document["outcome"]
        if outcome["result"] == "invalid":
            code = "invalid"
        else:
            code = self.adapter.refusal_code(outcome.get("reason"))
        return self.failed(
            document, code, reason=outcome.get("reason"), detail=outcome.get("message")
        )

    def may_have_changed(self):
        """Whether the POST just sent may have changed something (AUTO-R-018)."""
        return self.adapter.may_have_changed(getattr(self.dispatcher, "posted", None))

    def code_of(self, error):
        """The closed code of an error that stopped this command.

        An outage is ``unavailable`` ("nothing changed", exit 3) only while
        nothing was sent, or when the POST surely changed nothing; once a
        view may have committed it is ``outcome_unknown`` (#3754).
        """
        code = self.adapter.classify(error, sent=self.sent)
        if (
            self.sent
            and self.adapter.exit_of(code) == errors.UNAVAILABLE
            and self.may_have_changed()
        ):
            return "outcome_unknown"
        return code

    def read_secrets(self, page):
        """The value of the one ``--secret FIELD=-``, from its frame (AUTO-R-011).

        Only a field the adapter declares for ``page`` takes one, under its
        declared tag and limit; the value must be UTF-8 (``invalid``
        otherwise, naming no part of it) and is redacted from all output. An
        empty value, or only whitespace, is a usage error: to a page a blank
        secret field means "keep the current one", so sending it would read
        as success though the caller gave a file to use (#3754).
        """
        if not self.args.secret:
            return {}
        if len(self.args.secret) > 1:
            raise errors.UsageError("Give one --secret.")
        name, separator, source = self.args.secret[0].partition("=")
        if not separator or source != "-" or not frames.FIELD_NAME.fullmatch(name):
            raise errors.UsageError("--secret is FIELD=- in the command.")
        declared = self.declared.get((page, name))
        if declared is None:
            raise errors.UsageError("That field takes no --secret.")
        tag, limit = declared
        value = frames.read_frame(self.stdin, tag, limit)[1]
        try:
            text = value.decode("utf-8")
        except UnicodeDecodeError:
            raise errors.Invalid("The secret is not UTF-8 text.") from None
        if not text.strip():
            # Never how long it was, which would describe the file.
            raise errors.UsageError(
                "The secret is empty.",
                detail="The --secret value is empty; nothing was sent.",
            )
        self.secret_values.append(text)
        return {name: text}

    def post(self):
        """Submit a form exactly as offered and print the page it lands on."""
        if self.args.source is None:
            arguments = pairs(self.args.arg)
            self.route(self.args.page)
            read = self.dispatcher.dispatch(
                "get", self.args.page, args=arguments, landing=self.landing
            )
            document, code = self.read(self.document("get", read), read)
            if code != errors.DONE:
                # The page's own admission refused the read: nothing is sent.
                return document, code
        else:
            document = self.saved_document()
        form = self.find_form(document)
        if form.get("method") != "post":
            raise errors.UsageError("That form is a GET form; use get --from.")
        name, arguments, query = self.target(form, document)
        route = self.route(name, reading=False)
        if route.kind == "file":
            # A download a form's POST answers (a page's export): its bytes
            # go only to an --out file, from a full-scope session, as a
            # get's download does (AUTO-R-011, AUTO-R-013).
            if not self.out:
                raise errors.UsageError("A download needs --out.")
            if self.invocation.read_only:
                raise errors.Denied("A read-only session cannot download.")
        self.mark_secrets(form, name)
        # The frames come in the host half's order: the secret, then each
        # upload, then any NAME=- value as it is.
        secrets = self.read_secrets(name)
        items, upload_names = split_uploads(self.args.values)
        uploads = {}
        for field in upload_names:
            uploads.setdefault(field, []).append(frames.read_upload(self.stdin, field))
        values = parse_assignments(items, stdin=self.stdin)
        data = submission(
            form,
            values,
            yes=self.args.yes,
            request_key=self.args.request_key,
            key_field=self.adapter.request_key_field,
            submitter=self.args.submit,
            secrets=secrets,
            uploads=uploads,
        )
        if self.invocation.read_only and not self.adapter.passive_form(name, form):
            raise errors.Denied("A read-only session cannot post.")
        key_field = self.adapter.request_key_field
        request_key = (data.get(key_field) or [None])[0] if key_field else None
        if request_key and self.args.request_key is None:
            # Written before the form is sent, so it survives a crash.
            print(
                json.dumps({"request_key": request_key}), file=self.stderr, flush=True
            )
        self.invocation.yes = self.args.yes
        if form.get("confirm") and self.args.yes:
            # The structured log says --yes was given for this form.
            self.adapter.confirming(self.invocation)
        self.sent = True
        try:
            result = self.dispatcher.dispatch(
                "post",
                name,
                args=arguments,
                query=query,
                data=data,
                landing=self.landing,
            )
        except Exception as error:
            # The POST was sent and the view raised: its event still says
            # so, as refused when nothing changed (exit 1 or 4), else with
            # an unknown outcome. Recording must not replace the error.
            code = self.adapter.exit_of(self.code_of(error))
            outcome = {"result": "refused"} if code in {1, 4} else None
            with contextlib.suppress(Exception):
                self.adapter.record_post(
                    self.invocation, route.name, form["id"], outcome
                )
            raise
        landed = self.document("post", result)
        if self.out and self.file_answer(route, result):
            # The view answered with the file itself: its bytes, and nothing
            # else, are the --out payload; the document goes in the summary.
            self.data = result.response.content
        unavailable = result.status == 503 and not self.may_have_changed()
        if unavailable:
            # Refused for now, and surely before any change (an update,
            # maintenance or an outage the view never met); retry (exit 3).
            landed["outcome"] = {
                "result": "refused",
                "reason": "unavailable",
                "message": None,
                "status": 503,
            }
        elif result.status >= 500:
            # An error page, a 503 included, after the view may have acted:
            # never guessed.
            landed["outcome"] = None
        outcome = landed["outcome"]
        try:
            self.adapter.record_post(self.invocation, route.name, form["id"], outcome)
        except Exception:
            # The view already returned; its own records and the shared
            # correlation ID remain the link (the spec's accepted gap).
            LOG.warning("automation post event not recorded")
        self.logged.update(
            route=route.name,
            form=form["id"],
            submitter=(self.args.submit or "").partition("=")[0] or None,
            outcome=outcome["result"] if outcome else "unknown",
        )
        if outcome is None:
            # Never guessed (AUTO-R-018): read the page before retrying.
            return (
                error_document(
                    correlation_id=self.invocation.correlation_id,
                    session=self.invocation.session,
                    code="outcome_unknown",
                    message=self.adapter.message("outcome_unknown"),
                    request_key=request_key,
                    page=landed["page"],
                    status=landed["status"],
                ),
                errors.UNKNOWN,
            )
        if request_key:
            landed["request_key"] = request_key
        if unavailable:
            return self.failed(landed, "unavailable")
        if OUTCOME_EXITS[outcome["result"]] != errors.DONE:
            return self.refusal(landed)
        if route.kind == "file" and self.data is None:
            # A download route that answered with a page or a redirect sent
            # no file: nothing is written as one.
            return self.failed(landed, "not_available")
        return landed, errors.DONE


def pages_document(adapter, search=None):
    """The ``pk-pages/1`` document, optionally filtered by ``search``."""
    routes = sorted(adapter.routes(), key=lambda route: route.name)
    if search:
        needle = search.casefold()
        routes = [
            route
            for route in routes
            if any(
                needle in (value or "").casefold()
                for value in (route.name, route.title, route.purpose)
            )
        ]
    return {"schema": PAGES_SCHEMA, "pages": [route.listing() for route in routes]}


def help_document(adapter, topic=None):
    """The help topics, or one topic's text (AUTO-R-004).

    A product without help topics gets the verbs' usage instead.
    """
    topics = adapter.help_topics()
    if topic is None:
        document = {
            "schema": HELP_SCHEMA,
            "topics": [{"topic": key, "title": title} for key, title in topics.items()],
        }
        if not topics:
            document["usage"] = USAGE.replace("<command>", adapter.program)
        return document
    return {"schema": HELP_SCHEMA, "topic": topic, "text": adapter.help_text(topic)}


def secret_forms(secret):
    """The ways ``secret`` can be written in output (AUTO-R-019).

    Raw, HTML-escaped (with and without quotes escaped, as a page or an
    attribute draws it) and JSON-escaped, each of those. The guard tests
    search for the same forms, so redaction and its test cannot disagree.
    """
    written = {secret, html.escape(secret), html.escape(secret, quote=False)}
    return written | {json.dumps(value)[1:-1] for value in written}


def redact(text, secrets):
    """``text`` with every known secret replaced, in each of its written forms.

    Longest first, so a secret inside another is not left half replaced. A
    value shorter than ``SECRET_MINIMUM`` is skipped: it could match
    ordinary text by chance.
    """
    forms = set()
    for secret in secrets:
        if secret and len(secret) >= SECRET_MINIMUM:
            forms |= secret_forms(secret)
    for value in sorted(forms, key=len, reverse=True):
        text = text.replace(value, REDACTED)
    return text


def emit(stdout, document, secrets=()):
    """Print one document, with every known secret redacted (AUTO-R-019)."""
    text = json.dumps(document, sort_keys=True)
    print(redact(text, secrets), file=stdout, flush=True)


def log_invocation(adapter, args, command, code, correlation_id):
    """Log the invocation's closed facts, never a value (AUTO-R-020).

    The verb, route, form id, submitter name, outcome word and exit code
    go to the adapter's logger, which writes them in the product's own
    structured form. Logging never changes the command's result.
    """
    logged = (
        dict(command.logged)
        if command is not None
        else {"route": getattr(args, "page", None)}
    )
    facts = {
        "verb": getattr(args, "verb", None),
        "route": logged.get("route"),
        "form": logged.get("form"),
        "submitter": logged.get("submitter"),
        "outcome": logged.get("outcome"),
        "exit": code,
    }
    with contextlib.suppress(Exception):
        adapter.log_invocation(facts, correlation_id)


def main(adapter, argv, *, stdin, stdout, stderr):
    """Run one verb for ``adapter``; returns the exit code.

    With ``--out -`` a successful document goes to the payload and its
    summary to standard error; a failure (but a watch's end) prints only
    its summary, on standard error, so standard output holds nothing but a
    payload worth keeping. That holds even when the command line itself is
    refused, as long as it named ``--out``.
    """
    correlation_id = str(uuid.uuid4())
    invocation = command = args = None
    argv = list(argv)
    output = Output(
        stdout,
        stderr,
        out="--out" in argv,
        csrf_fields=adapter.markup.csrf_fields,
    )
    try:
        args = parse(adapter, argv)
        if args.verb in {"pages", "help"}:
            adapter.offline(args, stdin=stdin)
            if args.verb == "pages":
                emit(stdout, pages_document(adapter, args.search))
            else:
                emit(stdout, help_document(adapter, args.topic))
            return errors.DONE
        output.out = args.out is not None
        output.mode = "html" if args.html else "text" if args.text else "json"
        with adapter.invocation(
            args, stdin=stdin, stderr=stderr, correlation_id=correlation_id
        ) as invocation:
            command = Command(
                adapter, args, invocation, stdin=stdin, stderr=stderr, output=output
            )
            try:
                document, code = getattr(command, args.verb)()
            except Exception as error:
                verb = f"{args.verb} {args.page or ''}".strip()
                adapter.refused(invocation, error, command.code_of(error), verb)
                raise
            failure = (document.get("error") or {}).get("code")
            if not output.out or document.get("ok") or failure in WATCH_ENDS:
                # With --out a failure writes no file, only its summary
                # (a refused or not-ready download is never a file); a
                # watch that ended keeps its documents.
                command.emit(document)
            log_invocation(adapter, args, command, code, correlation_id)
            output.finish(document, command.secrets())
            return code
    except Exception as error:
        code = (
            command.code_of(error) if command else adapter.classify(error, sent=False)
        )
        document = error_document(
            correlation_id=correlation_id,
            session=invocation.session if invocation else None,
            code=code,
            message=adapter.message(code),
            reason=getattr(error, "reason", None),
            detail=getattr(error, "detail", None),
        )
        if getattr(args, "watch", None) is not None:
            # A watch's last line is final however it ended.
            document["final"] = True
        secrets = (
            command.secrets()
            if command
            else adapter.secrets(invocation)
            if invocation
            else ()
        )
        log_invocation(adapter, args, command, adapter.exit_of(code), correlation_id)
        if output.out:
            output.finish(document, secrets)
        else:
            emit(stdout, document, secrets)
        return adapter.exit_of(code)
