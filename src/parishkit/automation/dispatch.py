"""The in-process dispatcher: run a product's real admin view without HTTP.

``get`` and ``post`` resolve a page by its route name within the product's
admin namespace, build a request in the process and hand it to Django's
request handler with the web's full middleware stack, so every gate the
page has, in middleware or in the view, runs as for a browser
(AUTO-R-003; the Sync review of #2781, M1).

- **Only the dispatcher builds automation requests.** They are instances
  of ``AutomationRequest``, a class no web server creates; a product
  recognizes one only by that class (``is_automation_request``), never by
  a header, cookie or body, so no web request can select this path.
- **CSRF.** No browser and no cross-site origin exist in the process, so
  each request the dispatcher builds, and only it, carries Django's own
  per-request exemption (``_dont_enforce_csrf_checks``, as Django's test
  client sets). The CSRF middleware still runs; every web request keeps
  its check.
- **Exceptions.** An exception a view leaves uncaught becomes Django's 500
  response; the dispatcher captures it (``got_request_exception``, as the
  test client does) and raises it, so the product classifies it rather
  than reading a generic error page.
- **Redirects** are followed only to pages within the namespace, at most
  ``MAX_REDIRECTS`` hops.
- **Query parameters.** No list of each page's parameters exists, so for a
  product that asks (``checks_parameters``) a ``get`` notes which of the
  caller's names the page looks at (``WatchedQuery``) and refuses one it
  never did, such as a mistyped filter, rather than print an answer that
  leaves it out.
"""

import sys
from dataclasses import dataclass
from functools import wraps
from urllib.parse import parse_qs, urlencode, urlsplit

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.handlers.base import BaseHandler
from django.core.signals import got_request_exception
from django.http import HttpResponse, QueryDict
from django.test.client import RequestFactory
from django.urls import NoReverseMatch, Resolver404, get_resolver, resolve, reverse

from .errors import OutcomeUnknown, Unavailable, UsageError
from .requests import AutomationRequest

MAX_REDIRECTS = 5
REDIRECTS = frozenset({301, 302, 303, 307, 308})


class _Factory(RequestFactory):
    """Django's request factory, building ``AutomationRequest`` objects."""

    def request(self, **request):
        """Build the request from the factory's WSGI environment."""
        return AutomationRequest(self._base_environ(**request))


class _Handler(BaseHandler):
    """Django's handler, noting on each request whether its view was called."""

    def make_view_atomic(self, view):
        """The view, wrapped to note its call and its answer on the request.

        Django calls this public hook just before the view, once every
        middleware's ``process_view`` (a product's access gate) has let the
        request through. The mark is set before the view's own code runs, so
        a view that fails part-way still counts as started. The products
        have no async view, which this would not await.
        """
        view = super().make_view_atomic(view)

        @wraps(view)
        def noted(request, *args, **kwargs):
            """Mark the request, call the view and keep what it answered."""
            request.view_started = True
            request.view_answer = view(request, *args, **kwargs)
            return request.view_answer

        return noted


class WatchedQuery(QueryDict):
    """A request's query parameters, noting which names the page looks at.

    ``asked`` holds each name looked up by itself, sent or not. Anything
    that meets the names together (a loop, a copy, a count, a comparison)
    sets ``whole``: the page may then judge every name itself, as most do
    and refuse one they do not know, so none counts as unread.

    Each public reader answers as ``QueryDict``'s does, with one
    difference: Python itself builds ``dict(query)``, ``{**query}``,
    ``f(**query)``, ``d.update(query)`` and ``d | query`` from this class's
    ``keys`` and ``[]``, so they hold each name's last value, where a
    plain ``QueryDict`` gives its list of values. A view uses ``dict()``,
    ``lists()`` or ``copy()`` instead, which are the same under both.
    """

    def __init__(self, query):
        """Copy ``query``, with nothing looked at yet."""
        super().__init__(mutable=True, encoding=query.encoding)
        for name, values in query.lists():
            self.setlist(name, values)
        self._mutable = False
        self.asked, self.whole = set(), False

    def __deepcopy__(self, memo):
        """A plain, changeable copy, which ``copy`` gives too."""
        self.whole = True
        copied = QueryDict(mutable=True, encoding=self.encoding)
        for name, values in super().lists():
            copied.setlist(name, values)
        return copied

    __copy__ = copy = lambda self: self.__deepcopy__({})

    def unread(self, names):
        """The ``names`` the page never looked at."""
        return set() if self.whole else set(names) - self.asked


def _noting(method, *, single):
    """``QueryDict``'s ``method``, noting the one name it is given, or all."""
    inherited = getattr(QueryDict, method)

    @wraps(inherited)
    def noted(self, *args, **kwargs):
        """Note what is looked at, then call ``QueryDict``'s own method."""
        # Django's own constructor may read before ``asked`` exists.
        if "asked" in vars(self):
            if single:
                self.asked.add(args[0] if args else kwargs["key"])
            else:
                self.whole = True
        return inherited(self, *args, **kwargs)

    return noted


for _name in ("__getitem__", "__contains__", "get", "getlist"):
    setattr(WatchedQuery, _name, _noting(_name, single=True))
for _name in (
    *("__iter__", "__len__", "__eq__", "__ne__", "__or__", "__ror__"),
    *("__repr__", "__reversed__", "dict", "items", "keys", "lists"),
    *("urlencode", "values"),
):
    setattr(WatchedQuery, _name, _noting(_name, single=False))


@dataclass
class Response:
    """What one dispatch produced: the final answer and where it came from.

    ``status`` is the first answer's status (the POST's own, for a post),
    ``landed`` the route the last answer belongs to (``name``, ``args``,
    ``query``), ``redirected`` whether a redirect was followed,
    ``response`` the final Django response and ``first`` the first one
    (the POST's own answer, whose attributes a product may read).
    """

    status: int
    landed: dict
    redirected: bool
    response: object
    first: object = None


def query_of(text):
    """A query string as a dict of a value, or a list of values when repeated."""
    values = parse_qs(text or "", keep_blank_values=True)
    return {
        key: items[0] if len(items) == 1 else items for key, items in values.items()
    }


def route_parameters(namespace, name):
    """The route arguments a page's URL takes, or None when no such page exists."""
    resolver = get_resolver()
    if namespace not in resolver.namespace_dict:
        return None
    _, inner = resolver.namespace_dict[namespace]
    entries = inner.reverse_dict.getlist(name)
    if not entries:
        return None
    possibilities = entries[0][0]
    return list(possibilities[0][1]) if possibilities else []


class Dispatcher:
    """Run requests through the web's handler for one product's namespace.

    ``host`` is the web's configured host name, so host checks pass as for
    the web; ``prepare(request)`` is the adapter's hook that attaches the
    session, caller and correlation to each request the dispatcher builds;
    ``passive_headers`` are the headers the product reads as a page's own
    automatic re-read. ``checks_parameters`` refuses a ``get`` whose page
    never looked at a query parameter the caller gave.

    ``posted`` is the last POST's request, or None before one is built. Its
    ``view_started`` and ``view_answer`` say whether the POST can have
    changed anything, even when ``dispatch`` raised.
    """

    posted = None

    def __init__(
        self, *, namespace, host, prepare, headers=None, checks_parameters=False
    ):
        """Load the web's middleware once for this process.

        ``headers`` go on every request, as the product's adapter declares
        (for example the headers a browser's form post sends, so a view
        answers with the page a person sees rather than a script's JSON).
        """
        self.namespace = namespace
        self.host = host
        self.prepare = prepare
        self.headers = dict(headers or {})
        self.checks_parameters = checks_parameters
        self.handler = _Handler()
        self.handler.load_middleware()
        self.factory = _Factory(HTTP_HOST=host, SERVER_NAME=host)

    # ------------------------------------------------------------ names

    def path(self, name, args=None):
        """The path and query for page ``name`` with ``args``.

        Route arguments go into the path; any other argument is a query
        parameter of the page. An unknown page is a usage error.
        """
        args = dict(args or {})
        parameters = route_parameters(self.namespace, name)
        if parameters is None:
            raise UsageError("Unknown page.")
        route = {key: args.pop(key) for key in parameters if key in args}
        if set(parameters) - set(route):
            raise UsageError("A route argument is missing.")
        try:
            path = reverse(f"{self.namespace}:{name}", kwargs=route)
        except NoReverseMatch:
            raise UsageError("A route argument is not valid.") from None
        return path, args

    def page_of(self, path):
        """The page a path names within the namespace, or None.

        Returns ``{"page", "args"}``; the query is the caller's.
        """
        try:
            match = resolve(path)
        except Resolver404:
            return None
        if match.namespace != self.namespace or not match.url_name:
            return None
        # Only the arguments the path captured: a route's fixed extra
        # arguments (``retry_report_email``'s ``report``) are its view's
        # own, and as page arguments a form's post would send them back as
        # a query the view refuses.
        return {
            "page": match.url_name,
            "args": {key: str(value) for key, value in match.captured_kwargs.items()},
        }

    def resolve_link(self, href, current):
        """A link or form action as a page reference, or as a plain URL.

        ``current`` is the page's own path and query: an empty ``href`` (a
        form without an action) is the page's full address, query
        included, as a browser posts it.
        """
        parts = urlsplit(href or current)
        if (parts.scheme or parts.netloc) and parts.netloc != self.host:
            return {"url": href}
        current_path = urlsplit(current).path
        path = parts.path or current_path
        if not path.startswith("/"):
            base = current_path.rsplit("/", 1)[0]
            path = f"{base}/{path}"
        found = self.page_of(path)
        if found is None:
            return {"url": href}
        return {**found, "query": query_of(parts.query)}

    # --------------------------------------------------------- requests

    def build(self, method, path, *, query=None, data=None, headers=None):
        """One automation request, exempt from the CSRF check, prepared."""
        query = query or {}
        headers = {**self.headers, **(headers or {})}
        if method == "get":
            request = self.factory.get(path, data=query, secure=True, headers=headers)
        else:
            target = f"{path}?{urlencode(query, doseq=True)}" if query else path
            # An upload is a (file name, bytes) pair; the factory encodes
            # it into the multipart body a browser would send.
            body = {
                name: [
                    SimpleUploadedFile(item[0], item[1])
                    if isinstance(item, tuple)
                    else item
                    for item in (values if isinstance(values, list) else [values])
                ]
                for name, values in (data or {}).items()
            }
            request = self.factory.post(target, data=body, secure=True, headers=headers)
        # Django's own per-request CSRF exemption, set only here (M1).
        request._dont_enforce_csrf_checks = True
        self.prepare(request)
        return request

    def send(self, request):
        """Run one request through the handler; raise what a view left uncaught."""
        captured = []

        def capture(sender, request=None, **kwargs):
            """Keep the exception the handler turned into a 500 for this request."""
            if request is current:
                captured.append(sys.exc_info()[1])

        current = request
        got_request_exception.connect(capture)
        try:
            response = self.handler.get_response(request)
        finally:
            got_request_exception.disconnect(capture)
        if captured and captured[0] is not None:
            raise captured[0]
        if response.streaming:
            response = self._buffered(request, response)
        return response

    @staticmethod
    def _buffered(request, response):
        """A streamed answer read in full and closed, as the web's server does.

        A product streams a page under a guard that holds its read open
        until the stream closes, so the stream is consumed and closed here,
        on the request's own thread, whether or not its page is printed.
        An answer that failed part-way, or whose transport the product
        aborted (its guard's deadline), may be cut short: it is never read
        as a whole page, but ``unavailable`` (exit 3), or
        ``outcome_unknown`` (exit 6) after a POST, whose view may already
        have committed. The buffered answer keeps the stream's status,
        headers, cookies and the public attributes a product set on it.
        """
        refusal = OutcomeUnknown if request.method == "POST" else Unavailable
        try:
            content = b"".join(response.streaming_content)
        except Exception as error:
            raise refusal("The page's stream failed part-way.") from error
        finally:
            response.close()
        if request.transport_aborted:
            raise refusal("The page's read was stopped at its deadline.")
        buffered = HttpResponse(content, status=response.status_code)
        for header, value in response.items():
            buffered[header] = value
        buffered.cookies = response.cookies
        for name, value in vars(response).items():
            if not name.startswith("_") and name not in vars(buffered):
                setattr(buffered, name, value)
        return buffered

    def dispatch(
        self,
        method,
        name,
        *,
        args=None,
        query=None,
        data=None,
        landing=None,
        headers=None,
    ):
        """Run ``method`` on page ``name`` and follow its redirects.

        ``headers`` go on this dispatch's requests, redirects included (a
        watch's passive-read marker).

        ``landing(page)`` checks each page a redirect reaches before it is
        read: it may raise (a redirect to the sign-in page means the session
        ended) or return False to stop there without reading the page (an
        excluded or personal-data page). A redirect that leaves the
        namespace stops with the redirect itself as the answer and
        ``landed`` naming no page; past ``MAX_REDIRECTS`` hops the last
        redirect is the answer.

        Once a POST's own answer has arrived, the view may have committed:
        any error while following its redirects is ``OutcomeUnknown``
        (exit 6), never a refusal or a retry that could repeat the action.

        With ``checks_parameters``, a ``get`` whose page opened but never
        looked at one of ``args``' query parameters is a usage error. A
        page that refused keeps its own answer, and so does a redirect made
        before the page's view ran, such as the access gate's during a
        restore review: the page it leads to says what is going on.
        """
        path, extra = self.path(name, args)
        query = {**extra, **(query or {})}
        request = self.build(method, path, query=query, data=data, headers=headers)
        if method == "post":
            self.posted = request
        watched = None
        if method == "get" and extra and self.checks_parameters:
            watched = request.GET = WatchedQuery(request.GET)
        response = first = self.send(request)
        status = response.status_code
        route = {key: value for key, value in (args or {}).items() if key not in extra}
        landed = {"name": name, "args": route, "query": query}
        redirected = False
        try:
            landed, redirected, response = self._follow(
                response, landed, landing, headers
            )
        except Exception as error:
            if method != "post":
                raise
            raise OutcomeUnknown("Following the POST failed.") from error
        # A view that never ran cannot have ignored a name.
        if watched is not None and request.view_started and response.status_code < 400:
            self._refuse_unread(watched, name, extra)
        return Response(status, landed, redirected, response, first)

    def _refuse_unread(self, watched, name, given):
        """Refuse a query parameter of ``given`` that page ``name`` never read.

        The detail names what the page looked for, its route's arguments and
        the parameters it looked up in this read, and never what the caller
        typed.
        """
        if not watched.unread(given):
            return
        sought = [*route_parameters(self.namespace, name), *sorted(watched.asked)]
        known = ", ".join(sought) or "none"
        raise UsageError(
            "The page did not use a parameter.",
            detail=(
                "The page did not use every argument given, so its answer is "
                f"not shown. It looked for: {known}."
            ),
        )

    def _follow(self, response, landed, landing, headers=None):
        """Follow ``response``'s redirects; returns (landed, redirected, response)."""
        redirected = False
        for _ in range(MAX_REDIRECTS):
            if response.status_code not in REDIRECTS:
                break
            parts = urlsplit(response["Location"])
            found = None
            if not parts.netloc or parts.netloc == self.host:
                found = self.page_of(parts.path)
            if found is None:
                landed = {"name": None, "args": {}, "query": {}}
                break
            landed = {
                "name": found["page"],
                "args": found["args"],
                "query": query_of(parts.query),
            }
            redirected = True
            if landing is not None and landing(landed) is False:
                break
            response = self.send(
                self.build("get", parts.path, query=landed["query"], headers=headers)
            )
        return landed, redirected, response
