"""The shared command line: ``pages``, ``get``, ``post`` and ``help``.

The shape is the automation spec's "The generic interface":

```text
<command> pages [--search TEXT]
<command> get PAGE [ARG=VALUE ...]
<command> get --from FILE --form ID [FIELD=VALUE ...]      (a GET form)
<command> post PAGE --form ID [--arg ARG=VALUE ...] [FIELD=VALUE ...]
               [--yes] [--request-key UUID] [--submit NAME[=VALUE]]
<command> post --from FILE --form ID [FIELD=VALUE ...] [--yes] [...]
<command> help [TOPIC]
```

A product's own options (Stewardship: ``--config`` and
``--session-stdin``) come from its adapter. Every command prints exactly one
JSON document to standard output; nothing printed ever carries a secret
the adapter names, a CSRF token or exception text, and logs carry only the
route, form id, outcome and correlation id, never field values.

Not in this first slice of #2779 (see the automation spec): ``--watch``,
uploads (``FIELD=@PATH``), downloads and personal-data pages with
``--out``, ``--secret``, and ``--html``/``--text``. A command that needs
one is refused as a usage error before anything is read.
"""

import argparse
import contextlib
import html
import json
import logging
import uuid
from pathlib import Path
from urllib.parse import urlencode

from . import errors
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
from .forms import parse_assignments, submission

LOG = logging.getLogger("parishkit.automation")
VERBS = ("pages", "get", "post", "help")
REDACTED = "[redacted]"
# The shared refusal codes a page's closed reason maps to directly.
REFUSAL_CODES = frozenset({"denied", "invalid", "stale_version", "not_available"})
# A secret shorter than this is never searched for in output: it could
# match ordinary text by chance and say nothing about a leak.
SECRET_MINIMUM = 8


USAGE = """<command> pages [--search TEXT]
<command> get PAGE [ARG=VALUE ...]
<command> get --from FILE --form ID [FIELD=VALUE ...] [--submit NAME[=VALUE]]
<command> post PAGE --form ID [--arg ARG=VALUE ...] [FIELD=VALUE ...]
               [--submit NAME[=VALUE]] [--yes] [--request-key UUID]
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
        if verb == "post":
            parser.add_argument("--arg", action="append", default=[])
            parser.add_argument("--yes", action="store_true")
            parser.add_argument("--request-key", type=_request_key)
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
    return args


def pairs(items):
    """``ARG=VALUE`` items as a dict (a route argument or a query parameter)."""
    values = {}
    for item in items:
        name, separator, value = item.partition("=")
        if not separator or not name or name in values:
            raise errors.UsageError("An argument is given once, as ARG=VALUE.")
        values[name] = value
    return values


class Command:
    """One invocation of ``get`` or ``post`` inside an admitted session."""

    def __init__(self, adapter, args, invocation, *, stdin, stderr):
        """Build the dispatcher on the web's own request handler."""
        self.adapter = adapter
        self.args = args
        self.invocation = invocation
        self.stdin = stdin
        self.stderr = stderr
        self.routes = {route.name: route for route in adapter.routes()}
        self.dispatcher = Dispatcher(
            namespace=adapter.namespace,
            host=adapter.host(invocation),
            prepare=lambda request: adapter.prepare(invocation, request),
            headers=adapter.request_headers(invocation),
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
            raise errors.UsageError("Downloads need --out, which is not available yet.")
        if reading and route.personal_data is not False:
            # Undeclared counts as personal (AUTO-R-013: no default).
            raise errors.PersonalData("Personal data page.")
        return route

    def landing(self, landed):
        """Follow a redirect only to a page whose document may be printed."""
        self.adapter.landing(self.invocation, landed)
        route = self.routes.get(landed["name"])
        return bool(
            route is not None
            and not route.excluded
            and not route.secret
            and route.kind != "file"
            and route.personal_data is False
        )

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
        printable = (
            route is not None
            and response.status_code not in {301, 302, 303, 307, 308}
            and not route.excluded
            and not route.secret
            and route.personal_data is False
        )
        extracted = {}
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
                for form in self._all_forms(extracted):
                    kind = self.adapter.confirm_kind(landed["name"], form)
                    if kind and not form.get("confirm"):
                        form["confirm"] = kind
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
        """The page document ``--from`` names: a successful pk-page/1."""
        try:
            document = json.loads(self.args.source.read_text(encoding="utf-8"))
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
            self.route(self.args.page)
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
        self.route(name)
        for key, items in data.items():
            query[key] = items if len(items) > 1 else items[0]
        self.logged.update(route=name, form=form["id"])
        result = self.dispatcher.dispatch(
            "get", name, args=arguments, query=query, landing=self.landing
        )
        return self.read(self.document("get", result), result)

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
            code = "not_available" if status in {404, 410} else "denied"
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
            reason = outcome.get("reason")
            code = reason if reason in REFUSAL_CODES else "denied"
        return self.failed(
            document, code, reason=outcome.get("reason"), detail=outcome.get("message")
        )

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
        values = parse_assignments(self.args.values, stdin=self.stdin)
        data = submission(
            form,
            values,
            yes=self.args.yes,
            request_key=self.args.request_key,
            key_field=self.adapter.request_key_field,
            submitter=self.args.submit,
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
            code = self.adapter.exit_of(self.adapter.classify(error, sent=True))
            outcome = {"result": "refused"} if code in {1, 4} else None
            with contextlib.suppress(Exception):
                self.adapter.record_post(
                    self.invocation, route.name, form["id"], outcome
                )
            raise
        landed = self.document("post", result)
        if result.status == 503:
            # The view refused for now (an update, maintenance or an
            # outage); retry (exit 3).
            landed["outcome"] = {
                "result": "refused",
                "reason": "unavailable",
                "message": None,
                "status": 503,
            }
        elif result.status >= 500:
            # An error page after the view may have acted: never guessed.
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
        if result.status == 503:
            return self.failed(landed, "unavailable")
        if OUTCOME_EXITS[outcome["result"]] != errors.DONE:
            return self.refusal(landed)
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
    """Run one verb for ``adapter``; returns the exit code."""
    correlation_id = str(uuid.uuid4())
    invocation = command = args = None
    try:
        args = parse(adapter, list(argv))
        if args.verb in {"pages", "help"}:
            adapter.offline(args, stdin=stdin)
            if args.verb == "pages":
                emit(stdout, pages_document(adapter, args.search))
            else:
                emit(stdout, help_document(adapter, args.topic))
            return errors.DONE
        with adapter.invocation(
            args, stdin=stdin, stderr=stderr, correlation_id=correlation_id
        ) as invocation:
            command = Command(adapter, args, invocation, stdin=stdin, stderr=stderr)
            try:
                document, code = getattr(command, args.verb)()
            except Exception as error:
                verb = f"{args.verb} {args.page or ''}".strip()
                adapter.refused(
                    invocation, error, adapter.classify(error, sent=command.sent), verb
                )
                raise
            emit(stdout, document, adapter.secrets(invocation))
            log_invocation(adapter, args, command, code, correlation_id)
            return code
    except Exception as error:
        sent = bool(command and command.sent)
        code = adapter.classify(error, sent=sent)
        document = error_document(
            correlation_id=correlation_id,
            session=invocation.session if invocation else None,
            code=code,
            message=adapter.message(code),
            reason=getattr(error, "reason", None),
            detail=getattr(error, "detail", None),
        )
        emit(stdout, document, adapter.secrets(invocation) if invocation else ())
        log_invocation(adapter, args, command, adapter.exit_of(code), correlation_id)
        return adapter.exit_of(code)
