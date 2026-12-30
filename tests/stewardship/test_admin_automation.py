"""Stewardship's session adapter for the generic interface, without a database (#2779).

The middleware review (AUTO-R-014), the request class that alone selects
the automation caller (AUTO-R-003, AUTO-R-021), the route registry and its
hand-named lists (AUTO-R-002, AUTO-R-004, AUTO-R-013), and the hand-off from
``pk-stewardship admin``.
"""

import io
import json
from datetime import UTC, datetime

import pytest
from django.conf import settings
from django.test import RequestFactory

from parishkit.automation.dispatch import _Factory
from parishkit.stewardship import admin_automation, admin_cli, urls
from parishkit.stewardship.accounts import admin_caller
from parishkit.stewardship.accounts.admin_caller import (
    AUTOMATION,
    READ_ONLY,
    REQUEST_CALLER,
    AdminCaller,
)
from parishkit.stewardship.web.refusals import AccessDenied


def automation_caller():
    """An automation caller as ``from_automation`` builds one, unadmitted."""
    from uuid import uuid4

    return AdminCaller(
        session={}, channel=AUTOMATION, automation_session_id=uuid4(), scope=READ_ONLY
    )


def test_every_web_middleware_is_reviewed_for_dispatched_requests():
    """A middleware added to the web fails here until its review is recorded."""
    assert list(settings.MIDDLEWARE) == list(admin_automation.MIDDLEWARE_REVIEWED)
    assert admin_automation.CSRF in settings.MIDDLEWARE


def test_only_a_dispatcher_request_carries_the_automation_caller():
    """A web request with the attribute set is still a web request."""
    caller = automation_caller()
    web = RequestFactory().get("/admin/")
    setattr(web, REQUEST_CALLER, caller)
    assert AdminCaller.from_request(web).channel == "web"
    built = _Factory().get("/admin/")
    setattr(built, REQUEST_CALLER, caller)
    assert AdminCaller.from_request(built) is caller
    assert admin_caller.as_caller(built, state_changing=True) is caller
    with pytest.raises(AccessDenied):
        AdminCaller.from_request(_Factory().get("/admin/"))


def test_the_route_set_is_the_admin_namespace_with_its_marks():
    """Every admin: route is listed once; hand-named lists name real routes."""
    adapter = admin_automation.StewardshipAdapter()
    routes = {route.name: route for route in adapter.routes()}
    assert set(routes) == {
        pattern.name for pattern in urls.admin_patterns if pattern.name
    }
    assert set(admin_automation.EXCLUDED) <= set(routes)
    assert set(admin_automation.PERSONAL_DATA) <= set(routes)
    assert {page for page, _ in admin_automation.CONFIRM} <= set(routes)
    for name in ("login", "setup", "automation_approval", "session_status"):
        assert routes[name].excluded, name
    assert routes["delivery_control"].kind == "page"
    assert routes["delivery_control"].title == "Pause and resume mail"
    assert routes["delivery_control"].group == "Mail and Family portal"
    assert routes["delivery_control"].personal_data is False
    assert any(
        route.excluded == admin_automation.SLASHLESS for route in routes.values()
    )


def test_a_routes_fixed_arguments_are_not_page_arguments():
    """A page reference holds only the arguments its path captured: the
    report email retry route's fixed ``kind`` argument stays the view's,
    or its form's post would carry it as a query the view refuses."""
    from types import SimpleNamespace
    from uuid import uuid4

    from django.urls import reverse

    from parishkit.automation.dispatch import Dispatcher

    task = uuid4()
    path = reverse("admin:retry_report_email", kwargs={"task_id": task})
    found = Dispatcher.page_of(SimpleNamespace(namespace="admin"), path)
    assert found == {"page": "retry_report_email", "args": {"task_id": str(task)}}


def test_every_route_in_the_admin_route_set_declares_personal_data():
    """No default (AUTO-R-013): each reachable route is declared once, as
    personal or not, and an excluded route needs no declaration."""
    assert not admin_automation.PERSONAL & admin_automation.NOT_PERSONAL
    routes = admin_automation.StewardshipAdapter().routes()
    reachable = {route.name for route in routes if not route.excluded}
    declared = admin_automation.PERSONAL | admin_automation.NOT_PERSONAL
    assert sorted(reachable - declared) == []
    assert sorted(declared - reachable) == []
    marked = {route.name: route.personal_data for route in routes}
    assert marked["family_directory"] is True and marked["index"] is False


def test_the_generic_verbs_go_to_the_shared_command_line(monkeypatch):
    """``pk-stewardship admin get`` is the generic interface, not a twin."""
    monkeypatch.setattr(
        "parishkit.stewardship.observability.configure_logging", lambda: None
    )
    out = io.StringIO()
    code = admin_cli.main(
        ["get", "--config", "web.yaml", "--session-stdin"],
        stdin=io.BytesIO(),
        stdout=out,
        stderr=io.StringIO(),
    )
    document = json.loads(out.getvalue())
    assert code == 2 and document["schema"] == "pk-page/1"
    assert document["error"]["code"] == "usage"
    assert admin_cli.GENERIC_VERBS.isdisjoint(
        spec.name.split()[0] for spec in admin_cli.COMMANDS
    )


def landing_adapter(monkeypatch, admits):
    """An adapter with an admitted invocation whose admission recheck answers
    ``admits``; returns the adapter, the invocation and the recheck's calls."""
    from types import SimpleNamespace

    from parishkit.automation.adapter import Invocation

    calls = []

    def recheck(caller, *, store, read_only=False, **options):
        """Stand-in for ``authenticated_admin``: records how it was called."""
        calls.append((caller, store, read_only))
        return object() if admits else None

    monkeypatch.setattr(
        "parishkit.stewardship.accounts.sessions.authenticated_admin", recheck
    )
    invocation = Invocation(
        correlation_id="0" * 32,
        session=None,
        read_only=False,
        state={
            "caller": automation_caller(),
            "runtime": SimpleNamespace(store="the store"),
        },
    )
    return admin_automation.StewardshipAdapter(), invocation, calls


def test_a_redirect_to_sign_in_ends_only_a_refused_session(monkeypatch):
    """Landing on ``login`` reruns the admission check, read-only: a refused
    session is ``session_ended`` (exit 5), else the redirect is ``denied``
    (exit 1); any other landing is not checked (the spec's exit table)."""
    from parishkit.automation import errors
    from parishkit.stewardship.accounts.automation_tokens import SessionUnusable

    adapter, invocation, calls = landing_adapter(monkeypatch, admits=False)
    with pytest.raises(SessionUnusable) as ended:
        adapter.landing(invocation, {"name": "login", "args": {}, "query": {}})
    assert ended.value.code == "session_ended"
    assert adapter.classify(ended.value, sent=False) == "session_ended"
    assert adapter.exit_of("session_ended") == errors.NO_SESSION
    assert calls == [(invocation.state["caller"], "the store", True)]

    adapter, invocation, calls = landing_adapter(monkeypatch, admits=True)
    with pytest.raises(errors.Denied) as denied:
        adapter.landing(invocation, {"name": "login", "args": {}, "query": {}})
    assert adapter.classify(denied.value, sent=True) == "denied"
    assert adapter.exit_of("denied") == errors.REFUSED
    assert len(calls) == 1

    adapter.landing(invocation, {"name": "index", "args": {}, "query": {}})
    assert len(calls) == 1


@pytest.mark.parametrize("admits", [False, True])
def test_a_post_redirected_to_sign_in_is_an_unknown_outcome(monkeypatch, admits):
    """Once a POST is sent, a redirect to ``login`` is ``outcome_unknown``
    (exit 6) whether or not the session still admits: the view may have
    acted before its session ended (the spec's exit table)."""
    from django.http import HttpResponseRedirect
    from django.urls import reverse

    from parishkit.automation import errors
    from parishkit.automation.dispatch import Dispatcher

    adapter, invocation, _ = landing_adapter(monkeypatch, admits=admits)
    dispatcher = object.__new__(Dispatcher)
    dispatcher.namespace, dispatcher.host = "admin", "campaign.example.org"
    dispatcher.build = lambda method, path, **options: (method, path)
    sent = []

    def send(request):
        """The POST's answer: a redirect to sign-in; nothing else is sent."""
        sent.append(request)
        return HttpResponseRedirect(reverse("admin:login"))

    dispatcher.send = send
    with pytest.raises(errors.OutcomeUnknown) as unknown:
        dispatcher.dispatch(
            "post",
            "delivery_control",
            data={"action": "confirm"},
            landing=lambda landed: adapter.landing(invocation, landed),
        )
    assert adapter.classify(unknown.value, sent=True) == "outcome_unknown"
    assert adapter.exit_of("outcome_unknown") == errors.UNKNOWN
    assert [method for method, _ in sent] == ["post"]


def test_help_prints_the_help_centres_topics_as_an_administrator_reads_them():
    """#3805: every topic an Administrator sees is listed and prints as plain
    text, with no database; an unknown name is a usage error."""
    from parishkit.automation import errors
    from parishkit.stewardship.help import access
    from parishkit.stewardship.help.topics import load_topics

    adapter = admin_automation.StewardshipAdapter()
    seen = access.visible(access.reader("administrator"), load_topics().values())
    assert adapter.help_topics() == {topic.slug: topic.title for topic in seen}
    for topic in seen:
        title, summary, *body = adapter.help_text(topic.slug).split("\n")
        assert (title, summary) == (topic.title, topic.summary)
        assert body and "<" not in "".join(body), topic.slug
    with pytest.raises(errors.UsageError) as unknown:
        adapter.help_text("no-such-topic")
    assert "no-such-topic" not in unknown.value.detail


def reading(view, checks=True, started=True):
    """A dispatcher whose every request ``view`` answers, middleware aside.

    With ``started`` false, ``view`` stands for a middleware that answers
    before the page's own view is called.
    """
    from parishkit.automation.dispatch import Dispatcher

    def send(request):
        """Mark the request as the handler does, then answer it."""
        request.view_started = started
        return view(request)

    dispatcher = object.__new__(Dispatcher)
    dispatcher.namespace, dispatcher.host = "admin", "campaign.example.org"
    dispatcher.headers, dispatcher.factory = {}, _Factory()
    dispatcher.prepare = lambda request: None
    dispatcher.checks_parameters = checks
    dispatcher.send = send
    return dispatcher


def test_a_get_refuses_a_parameter_its_page_never_looked_at():
    """#3805: a page that ignores a mistyped name would answer without the
    filter, so the command refuses it, naming what the page sought and never
    what was typed; a product that does not ask keeps the page's answer."""
    from django.http import HttpResponse

    from parishkit.automation import errors

    task = "11111111-1111-4111-8111-111111111111"

    def view(request):
        """Look one name up, as a task's status region does."""
        return HttpResponse(request.GET.get("view", "none"))

    def get(checks=True, **args):
        """Read the task's status with ``args``."""
        return reading(view, checks).dispatch(
            "get", "background_task_status", args={"task_id": task, **args}
        )

    assert get().response.content == b"none"
    assert get(view="refresh").response.content == b"refresh"
    assert get(checks=False, veiw="refresh").response.content == b"none"
    with pytest.raises(errors.UsageError) as refused:
        get(veiw="refresh")
    assert refused.value.detail.endswith("It looked for: task_id, view.")
    assert "veiw" not in refused.value.detail
    with pytest.raises(errors.UsageError):
        get(view="refresh", size="5")


@pytest.mark.parametrize(
    "look",
    [
        set,
        list,
        bool,
        len,
        lambda query: query.dict(),
        lambda query: query.copy(),
        lambda query: list(query.items()),
        lambda query: list(query.lists()),
        lambda query: query.urlencode(),
        lambda query: query == {},
        lambda query: query.keys() - {"page"},
        lambda query: query.getlist("odd"),
        lambda query: query.getlist(key="odd"),
        lambda query: "odd" in query,
        lambda query: query["odd"],
    ],
)
def test_a_page_that_meets_the_name_judges_it_itself(look):
    """However a view reads its parameters, a name it met is never refused
    by the command, and it reads what it would without the watch (#3805)."""
    from django.http import HttpResponse, QueryDict

    def view(request):
        """Read as ``look`` does, once checked against a plain query."""
        plain = QueryDict("odd=1&odd=2")
        assert look(request.GET) == look(plain)
        return HttpResponse("read")

    read = reading(view).dispatch("get", "background", args={"odd": ["1", "2"]})
    assert read.response.content == b"read"


@pytest.mark.parametrize(
    "build", [dict, lambda query: {**query}, lambda query: {} | query]
)
def test_a_dict_python_builds_holds_last_values_under_the_watch(build):
    """The one known difference from a plain query, which ``WatchedQuery``
    records: such a dict gives a name's last value, not its list. The names
    still all count as looked at (#3805)."""
    from django.http import QueryDict

    from parishkit.automation.dispatch import WatchedQuery

    plain = QueryDict("odd=1&odd=2")
    watched = WatchedQuery(plain)
    assert build(plain) == {"odd": ["1", "2"]}
    assert build(watched) == {"odd": "2"}
    assert not watched.unread({"odd"})


def test_a_redirect_made_before_the_page_ran_is_followed():
    """#3805: during a restore review the access gate sends every page to
    the review's own. The page asked for never ran, so it cannot have
    ignored a valid name, and the command prints where the gate led; a
    view that itself redirects without looking is still refused."""
    from django.http import HttpResponse, HttpResponseRedirect
    from django.urls import reverse

    from parishkit.automation import errors

    maintenance = reverse("admin:maintenance")

    def gate(request):
        """Send every page but the review's own there."""
        if request.path == maintenance:
            return HttpResponse("Restore review")
        return HttpResponseRedirect(maintenance)

    def get(started):
        """Read Sent mail with a filter it has."""
        return reading(gate, started=started).dispatch(
            "get", "deliveries", args={"state": "needs_review"}
        )

    read = get(started=False)
    assert read.landed["name"] == "maintenance" and read.redirected
    assert read.response.content == b"Restore review"
    with pytest.raises(errors.UsageError):
        get(started=True)


def test_a_pages_own_refusal_or_sign_in_redirect_is_kept():
    """A page that refused before it read its parameters keeps its answer,
    and a redirect to sign-in still ends the session (#3805)."""
    from django.http import HttpResponse, HttpResponseRedirect
    from django.urls import reverse

    from parishkit.automation import errors

    refused = reading(lambda request: HttpResponse(status=403))
    assert refused.dispatch("get", "background", args={"odd": "1"}).status == 403

    def landing(landed):
        """As the adapter's: a landing on sign-in stops the command."""
        raise errors.Denied(landed["name"])

    moved = reading(lambda request: HttpResponseRedirect(reverse("admin:login")))
    with pytest.raises(errors.Denied):
        moved.dispatch("get", "background", args={"odd": "1"}, landing=landing)


def test_only_a_product_that_asks_has_its_parameters_checked():
    """The shared default leaves a page's answer as it is (#3805)."""
    from parishkit.automation.adapter import SessionAdapter

    assert SessionAdapter.checks_parameters is False
    assert admin_automation.StewardshipAdapter.checks_parameters is True


def test_the_handler_notes_the_view_it_calls_and_its_own_answer():
    """``view_started`` is set before the view's code runs, so a view that
    fails part-way counts; ``view_answer`` is what the view returned, which
    a middleware's error page replaces later (#3754)."""
    from django.http import HttpResponse

    from parishkit.automation.dispatch import _Handler

    handler, answer = _Handler(), HttpResponse(status=503)

    def view(request, name):
        """Answer, or fail once called."""
        assert request.view_started
        if name == "fails":
            raise RuntimeError("part-way")
        return answer

    wrapped = handler.make_view_atomic(view)
    request = _Factory().post("/admin/")
    assert request.view_started is False and request.view_answer is None
    assert wrapped(request, name="answers") is answer
    assert request.view_started and request.view_answer is answer
    request = _Factory().post("/admin/")
    with pytest.raises(RuntimeError):
        wrapped(request, "fails")
    assert request.view_started and request.view_answer is None


def test_only_a_marked_503_or_a_view_never_called_surely_changed_nothing():
    """The mark comes from the view (``web.refusals.nothing_changed``), on
    its answer or on the exception it answers; anything else may have
    committed before the outage (#3754)."""
    from django.db import OperationalError

    from parishkit.config import ConfigError
    from parishkit.stewardship.accounts.admin_editing import error_response
    from parishkit.stewardship.web.refusals import nothing_changed

    adapter = admin_automation.StewardshipAdapter()
    request = _Factory().post("/admin/")
    assert not adapter.may_have_changed(request)
    request.view_started = True
    assert adapter.may_have_changed(request)
    for answer, changed in (
        (error_response(OperationalError("lost")), True),
        (error_response(ConfigError("no organization")), True),
        (error_response(nothing_changed(ConfigError("no organization"))), False),
        (nothing_changed(error_response(OperationalError("lost"))), False),
    ):
        assert answer.status_code == 503
        request.view_answer = answer
        assert adapter.may_have_changed(request) is changed


# The routes whose posts only read (``web.refusals.only_reads``), with a field
# by which each one's view knows a post that does change something. The
# command reads the mark on the view; this list only makes a new mark a
# reviewed one, since a wrong mark would say "nothing changed" falsely.
WORKLIST = "decide"
ONLY_READING = {
    "logs": None,
    "user_name_suggestions": None,
    "family_directory": None,
    "find_family": None,
    "financial_report": None,
    "report_email_render": None,
    "deliveries": "action",
    "limitations_report": WORKLIST,
    "census_changes": WORKLIST,
    "information_queue": WORKLIST,
    "ministry_report": WORKLIST,
    "pledges_to_enter": WORKLIST,
}


def test_the_views_that_only_read_say_so_on_their_routes():
    """Every page download is marked with its registration, and each other
    marked view is listed above; no other route is."""
    from parishkit.stewardship.web.refusals import ONLY_READS

    routes = {pattern.name: pattern.callback for pattern in urls.admin_patterns}
    marked = {
        name: getattr(view, ONLY_READS)
        for name, view in routes.items()
        if name and hasattr(view, ONLY_READS)
    }
    downloads = {
        name for name, view in routes.items() if getattr(view, "page_download", None)
    }
    assert "limitations_export" in downloads and downloads <= set(marked)
    assert all(marked[name] == frozenset() for name in downloads)
    assert sorted(set(marked) - downloads) == sorted(ONLY_READING)
    for name, field in ONLY_READING.items():
        assert (field in marked[name]) if field else not marked[name], name


@pytest.mark.parametrize(
    ("name", "data", "changes"),
    [
        ("limitations_export", {"format": "csv"}, False),
        ("family_directory", {"search": "a"}, False),
        ("deliveries", {"state": "all"}, False),
        ("deliveries", {"action": "confirm"}, True),
        ("limitations_report", {"stage": "to_review"}, False),
        ("limitations_report", {"decide": "handled", "item": "1"}, True),
        ("limitations_report", {"bulk": "handled", "item": "1:1"}, True),
        ("delivery_control", {}, True),
    ],
)
def test_a_post_that_only_reads_changed_nothing_however_it_ends(name, data, changes):
    """An outage answered or raised in it is exit 3, though a database error
    is never marked by itself; the same page's post with a decision, and any
    unmarked view, may have changed something (S1 of #3754's review)."""
    from types import SimpleNamespace

    from django.http import HttpResponse

    callback = {pattern.name: pattern.callback for pattern in urls.admin_patterns}[name]
    adapter = admin_automation.StewardshipAdapter()
    request = _Factory().post("/admin/", data=data)
    request.resolver_match = SimpleNamespace(func=callback)
    request.view_started = True
    for answer in (None, HttpResponse(status=503)):
        request.view_answer = answer
        assert adapter.may_have_changed(request) is changes


def test_every_field_of_a_worklist_decision_is_one_the_mark_names():
    """``read_decision`` finds no decision, and so records nothing, exactly
    when a post has none of ``DECISION_FIELDS``."""
    from django.http import QueryDict

    from parishkit.stewardship.web.review_worklist import (
        DECISION_FIELDS,
        read_decision,
    )

    assert read_decision(QueryDict("stage=all&search=a", mutable=True)) is None
    for field in DECISION_FIELDS:
        with pytest.raises(ValueError):
            read_decision(QueryDict(f"{field}=", mutable=True))


def raising(error):
    """A stand-in for any function, which raises ``error``."""

    def fail(*args, **options):
        """Raise it, whatever was passed."""
        raise error

    return fail


def test_a_refresh_without_its_organization_changed_nothing(monkeypatch):
    """Each way the request's own transaction refuses for want of it is
    marked; a database error in the same place is not (#3754)."""
    from types import SimpleNamespace

    from django.db import OperationalError

    from parishkit.stewardship.accounts import refresh_views
    from parishkit.stewardship.source.errors import (
        SourceOrganizationChanged,
        SourceScopeChanged,
    )

    adapter = admin_automation.StewardshipAdapter()
    actor = SimpleNamespace(identity="a")
    monkeypatch.setattr(refresh_views, "runtime", lambda: SimpleNamespace(store=None))
    monkeypatch.setattr(refresh_views, "principal", lambda *_, **__: actor)
    monkeypatch.setattr(
        refresh_views,
        "_request",
        lambda request, service, actor: refresh_views.request_manual_refresh(
            request, service, actor, "the key"
        ),
    )
    for error, unchanged in (
        (PermissionError(), True),
        (SourceOrganizationChanged(), True),
        (SourceScopeChanged(), True),
        (OperationalError("lost"), False),
    ):
        monkeypatch.setattr(refresh_views, "request_refresh", raising(error))
        response = refresh_views.source_refresh(RequestFactory().post("/admin/"))
        assert response.status_code == 503, error
        assert adapter.nothing_changed(response) is unchanged, error


def test_an_archive_review_refused_as_busy_changed_nothing(monkeypatch):
    """It is refused at the lock; an outage after it is not marked."""
    from django.db import OperationalError
    from django.http import HttpResponse

    from parishkit.stewardship.reports import past_campaign_views as views

    adapter = admin_automation.StewardshipAdapter()
    monkeypatch.setattr(views, "_administrator", lambda request: None)
    monkeypatch.setattr(
        views, "_answer", lambda request, *, status, **_: HttpResponse(status=status)
    )
    for error, unchanged in (
        (views.imports.ReviewBusy(), True),
        (OperationalError("lost"), False),
    ):
        monkeypatch.setattr(views.imports, "ReviewLock", raising(error))
        response = views.review(RequestFactory().post("/admin/", {"a": "b"}))
        assert response.status_code == 503, error
        assert adapter.nothing_changed(response) is unchanged, error


def test_a_resend_is_unchanged_only_when_its_transaction_rolled_back(monkeypatch):
    """A key rotation, say, refuses inside the one transaction; a database
    error may be the commit's own, so it is never marked (#3754)."""
    from types import SimpleNamespace
    from uuid import uuid4

    from django.db import OperationalError

    from parishkit.config import ConfigError
    from parishkit.stewardship.jobs import delivery_views as views

    adapter = admin_automation.StewardshipAdapter()
    monkeypatch.setattr(views, "runtime", lambda: SimpleNamespace(store=None))
    monkeypatch.setattr(views, "_principal", lambda *_, **__: None)
    data = {
        "command_id": str(uuid4()),
        "expected_version": "1",
        "action": "resend",
        "note": "a",
    }
    for error, unchanged in (
        (ConfigError("rotating"), True),
        (OperationalError("lost"), False),
    ):
        monkeypatch.setattr(views, "_command_scope", raising(error))
        request = RequestFactory().post("/admin/", data)
        response = views.resolution_command(request, uuid4())
        assert response.status_code == 503, error
        assert adapter.nothing_changed(response) is unchanged, error


@pytest.mark.parametrize(
    ("page", "started", "entries"),
    [
        # The view ran and may have committed: the unknown outcome.
        ("delivery_control", True, ["admin_command_outcome_unknown"]),
        # Never called, or it only reads: an outage alone leaves no entry.
        ("delivery_control", False, []),
        ("family_directory", True, []),
    ],
)
def test_an_outage_a_view_raises_leaves_the_failure_entry_its_document_says(
    monkeypatch, page, started, entries
):
    """System logs' failure entry follows the same rule as the exit (S3 of
    #3754's review)."""
    import contextlib
    from types import SimpleNamespace
    from uuid import uuid4

    from django.db import OperationalError

    from parishkit.stewardship.accounts import automation_sessions

    adapter = admin_automation.StewardshipAdapter()
    caller = SimpleNamespace(
        automation_session=None, read_only=False, portal_session=None
    )
    runtime = SimpleNamespace(store=None, pairing=None)
    preamble = SimpleNamespace(secret="", host_digest="")
    written = []
    monkeypatch.setattr(admin_cli, "read_preamble", lambda stdin: preamble)
    monkeypatch.setattr(
        admin_cli, "ADMISSION", lambda _: contextlib.nullcontext(runtime)
    )
    monkeypatch.setattr(admin_cli, "warn_if_expiring", lambda *_: None)
    monkeypatch.setattr(admin_cli, "write_failure", written.append)
    monkeypatch.setattr(
        "parishkit.stewardship.deployment.load_deployment", lambda path: None
    )
    monkeypatch.setattr(AdminCaller, "from_automation", lambda *_, **__: caller)
    monkeypatch.setattr(automation_sessions, "close_command_session", lambda _: None)
    monkeypatch.setattr(automation_sessions, "database_now", lambda: None)
    monkeypatch.setattr(adapter, "_install_web_runtime", lambda _: None)
    monkeypatch.setattr(adapter, "_keep_view_state", lambda *_: None)

    callback = {pattern.name: pattern.callback for pattern in urls.admin_patterns}[page]
    posted = _Factory().post("/admin/")
    posted.resolver_match = SimpleNamespace(func=callback)
    posted.view_started = started
    args = SimpleNamespace(verb="post", page=page, config=None, yes=False)
    with (
        pytest.raises(OperationalError),
        adapter.invocation(
            args, stdin=None, stderr=io.StringIO(), correlation_id=str(uuid4())
        ) as invocation,
    ):
        invocation.state |= {"sent": True, "posted": posted}
        raise OperationalError("lost")
    assert [context["failure"] for context in written] == entries
    assert all(context["page"] == page for context in written)


def test_an_out_of_date_page_drawn_in_place_is_stale_version():
    """A refusal drawn in place gives its own reason; ``stale_page`` is
    ``stale_version``, as the same refusal's error page is from its 409,
    and the others stay ``denied`` (#3754)."""
    from django.http import HttpResponse

    from parishkit.automation import errors
    from parishkit.automation.dispatch import Response
    from parishkit.stewardship.web.refusals import refused_step

    adapter = admin_automation.StewardshipAdapter()
    drawn = refused_step(HttpResponse(status=409), "changed")
    landed = {"name": "held_emails", "args": {}, "query": {}}
    outcome = adapter.read_outcome(
        "post", Response(409, landed, False, drawn, drawn), {}
    )
    assert (outcome["result"], outcome["reason"]) == ("refused", "stale_page")
    assert adapter.refusal_code("stale_page") == "stale_version"
    # Pause and resume mail drawn again for a preview that no longer holds (#4296).
    assert adapter.refusal_code("expired_preview") == "stale_version"
    assert adapter.exit_of("stale_version") == errors.REFUSED
    for reason in ("release_refused", "resend_refused", "production_only", None):
        assert adapter.refusal_code(reason) == "denied"
    for code in ("denied", "not_available", "stale_version"):
        assert adapter.refusal_code(code) == code


@pytest.mark.parametrize("drawn", [False, True])
def test_a_post_that_met_another_change_is_not_available(drawn):
    """Not ``stale_version``, "read it again" (#4099): as the page itself drawn
    again (Pause and resume mail), and as the typed answer's error page."""
    from django.http import HttpResponse

    from parishkit.automation import errors
    from parishkit.automation.dispatch import Response
    from parishkit.stewardship.accounts.admin_editing import error_response
    from parishkit.stewardship.accounts.delivery_control_commands import ResumeRefused
    from parishkit.stewardship.web.error_pages import _page_response
    from parishkit.stewardship.web.refusals import (
        SiteBusy,
        UserFacingStale,
        annotate,
    )

    def outcome(error):
        """The adapter's reading of the answer that ``error`` gives."""
        answer = (
            annotate(HttpResponse(status=409), error)
            if drawn
            else _page_response(error_response(error), "page")
        )
        landed = {"name": "delivery_control", "args": {}, "query": {}}
        return adapter.read_outcome(
            "post", Response(409, landed, False, answer, answer), {}
        )

    from uuid import UUID

    from parishkit.stewardship.accounts.campaign_mail import (
        go_live_refusal,
        sample_refusal,
    )
    from parishkit.stewardship.jobs.delivery_resolution import (
        ChangePending,
        RecipientLeaving,
        SendAgainUnavailable,
    )

    adapter = admin_automation.StewardshipAdapter()
    busy = outcome(SiteBusy())
    assert (busy["result"], busy["reason"]) == ("refused", "site_busy")
    assert adapter.refusal_code(busy["reason"]) == "not_available"
    assert adapter.exit_of("not_available") == errors.REFUSED
    waits = outcome(ResumeRefused([]))
    assert (waits["result"], waits["reason"]) == ("refused", "resume_refused")
    assert adapter.refusal_code(waits["reason"]) == "not_available"
    sample = outcome(sample_refusal(UUID(int=1)))
    assert (sample["result"], sample["reason"]) == ("refused", "sample_in_testing")
    assert adapter.refusal_code(sample["reason"]) == "not_available"
    going = outcome(go_live_refusal())
    assert (going["result"], going["reason"]) == ("refused", "go_live_running")
    assert adapter.refusal_code(going["reason"]) == "not_available"
    held = outcome(ChangePending())
    assert (held["result"], held["reason"]) == ("refused", "change_waiting")
    assert adapter.refusal_code(held["reason"]) == "not_available"
    leaving = outcome(RecipientLeaving())
    assert (leaving["result"], leaving["reason"]) == ("refused", "recipient_leaving")
    assert adapter.refusal_code(leaving["reason"]) == "not_available"
    if drawn:
        # Any other email that can't be sent again now: no missing permission
        # (#4296). Sent mail always answers it with a page of its own.
        again = outcome(SendAgainUnavailable())
        assert (again["result"], again["reason"]) == (
            "refused",
            "send_again_unavailable",
        )
        assert adapter.refusal_code(again["reason"]) == "not_available"
    # A page that is out of date stays so.
    stale = outcome(UserFacingStale("Changed", reason="stale_page"))
    assert adapter.refusal_code(stale["reason"]) == "stale_version"


def test_an_unknown_campaign_a_view_leaves_uncaught_is_not_available(monkeypatch):
    """``admin_changes.NotAvailable`` (an unknown campaign, which Send to the
    rest's review can raise) reaches the adapter because the dispatcher
    re-raises what a view leaves uncaught; even from a POST it is
    ``not_available`` (exit 1), not ``outcome_unknown``."""
    from parishkit.automation import errors
    from parishkit.automation.dispatch import Dispatcher
    from parishkit.stewardship.admin_changes import NotAvailable

    adapter, _, _ = landing_adapter(monkeypatch, admits=True)
    dispatcher = object.__new__(Dispatcher)
    dispatcher.namespace, dispatcher.host = "admin", "campaign.example.org"
    dispatcher.build = lambda method, path, **options: (method, path)

    def send(request):
        """The view's uncaught refusal, as ``Dispatcher.send`` re-raises it."""
        raise NotAvailable("No such campaign.")

    dispatcher.send = send
    for method, sent in (("get", False), ("post", True)):
        with pytest.raises(NotAvailable) as missing:
            dispatcher.dispatch(
                method, "delivery_control", data={"action": "rest_preview"}
            )
        assert adapter.classify(missing.value, sent=sent) == "not_available"
    assert adapter.exit_of("not_available") == errors.REFUSED


def test_notice_levels_and_the_error_summary_come_from_the_shared_components():
    """``notice-error`` and ``notice-info`` give the levels, a plain
    ``notice`` is a warning (the portal's default kind), and the summary
    ``base.html`` draws from ``components/errors.html`` carries the marker,
    so its links give field errors and no other error notice's do (the
    spec's "Markers")."""
    from django.template.loader import render_to_string

    from parishkit.automation.extract import extract

    summary = render_to_string(
        "stewardship/components/errors.html",
        {"errors": [{"field_id": "reason", "message": "Enter a reason."}]},
    )
    assert "data-error-summary" in summary
    html = f"""<main>{summary}
<p class="notice notice-info">Mail is paused.</p>
<p class="notice notice-error">Not saved. <a href="#note">See the note</a></p>
<p class="notice" role="status">Mail is held until the campaign starts.</p>
<form method="post"><input type="hidden" name="action" value="save">
<label for="reason">Reason</label><input id="reason" name="reason">
<label for="note">Note</label><input id="note" name="note">
<button type="submit">Save</button></form></main>"""
    document = extract(
        html,
        markup=admin_automation.MARKUP,
        resolve_link=lambda href: {"page": "index", "args": {}, "query": {}},
    )
    assert [notice["level"] for notice in document["notices"]] == [
        "error",
        "info",
        "error",
        "warning",
    ]
    assert document["notices"][0]["text"].endswith("Enter a reason.")
    [form] = document["forms"]
    errors = {field["name"]: field.get("errors") for field in form["fields"]}
    assert errors["reason"] == ["Enter a reason."]
    assert not errors["note"]


def test_the_family_notices_give_their_levels():
    """The shell's page-wide notices (#2663) and converted pages draw the
    family's notices, whose level classes are ``notice-danger``,
    ``notice-warning``, ``notice-info`` and ``notice-success``; their title,
    body and action parts are not notices of their own."""
    from parishkit.automation.extract import extract

    html = """<main>
<aside class="notice notice-danger page-notice"><div class="notice-body">
<p class="notice-title">Debug logging is on in Production</p></div></aside>
<aside class="notice notice-warning notice-slim page-notice">
<div class="notice-body"><p class="notice-title">Testing mode</p></div>
<a class="notice-action" href="/admin/">Open</a></aside>
<p class="notice notice-info">Updating.</p>
<p class="notice notice-success">Saved.</p></main>"""
    document = extract(
        html,
        markup=admin_automation.MARKUP,
        resolve_link=lambda href: {"page": "index", "args": {}, "query": {}},
    )
    assert [notice["level"] for notice in document["notices"]] == [
        "error",
        "warning",
        "info",
        "success",
    ]


def test_a_route_that_reveals_a_secret_is_always_excluded(monkeypatch):
    """A route named as returning a secret is refused for reads and posts
    and listed as excluded, even when declared free of personal data: no
    override exists (AUTO-R-019; the Administrator's 2026-12-06 decision)."""
    from parishkit.automation import cli as shared
    from parishkit.automation import errors

    monkeypatch.setattr(admin_automation, "REVEALS_SECRETS", frozenset({"index"}))
    adapter = admin_automation.StewardshipAdapter()
    routes = {route.name: route for route in adapter.routes()}
    assert routes["index"].secret and routes["index"].personal_data is False
    assert routes["index"].listing()["excluded"] == "returns a secret or token"
    command = object.__new__(shared.Command)
    command.routes = routes
    for reading in (True, False):
        with pytest.raises(errors.Excluded):
            command.route("index", reading=reading)


def test_open_forms_hand_off_is_excluded_as_returning_a_secret():
    """Open form's hand-off answers with a one-use secret a browser redeems,
    so it is never read or posted to and ``pages`` lists why (AUTO-R-019;
    the spec's "Excluded pages")."""
    from parishkit.automation import cli as shared
    from parishkit.automation import errors

    adapter = admin_automation.StewardshipAdapter()
    routes = {route.name: route for route in adapter.routes()}
    route = routes["family_open_form"]
    assert route.secret
    assert route.listing()["excluded"] == "returns a secret or token"
    command = object.__new__(shared.Command)
    command.routes = routes
    for reading in (True, False):
        with pytest.raises(errors.Excluded):
            command.route("family_open_form", reading=reading)


def test_secret_fields_are_declared_on_real_routes_with_the_pages_limits():
    """The key and the backup key's public key and code take only --secret,
    under the tags and limits the host wrapper's secret_field_row names (AUTO-R-011;
    the spec's "Secret replacement")."""
    from parishkit.stewardship.accounts import backup_key, key_files

    adapter = admin_automation.StewardshipAdapter()
    declared = adapter.secret_fields()
    routes = {route.name for route in adapter.routes()}
    assert {page for page, _ in declared} <= routes
    assert declared == {
        ("integration_settings", "candidate"): (
            "pk-admin-secret/1",
            key_files.MAX_FILE_BYTES,
        ),
        ("integration_settings", "public_key"): (
            "pk-admin-public-key/1",
            backup_key.MAX_KEY_TEXT,
        ),
        ("integration_settings", "code"): ("pk-admin-proof/1", backup_key.MAX_FIELD),
    }


def test_a_watchs_later_reads_are_the_pages_own_passive_reads():
    """The marker is the one the session policy reads (UI-S-003)."""
    from parishkit.stewardship.accounts.sessions import passive_read

    adapter = admin_automation.StewardshipAdapter()
    request = RequestFactory().get(
        "/admin/", headers=adapter.passive_headers(invocation=None)
    )
    assert passive_read(request)


def test_between_reads_the_watch_beats_and_rechecks_its_session(monkeypatch):
    """The connection is released, the command session beats at most once a
    minute, and an ended automation session stops the watch (exit 5)."""
    from parishkit.stewardship.accounts.automation_tokens import SessionUnusable

    beats, closed = [], []
    clock = iter([0.0, 100.0])
    monkeypatch.setattr("time.monotonic", lambda: next(clock))
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    monkeypatch.setattr(
        "parishkit.stewardship.accounts.automation_sessions.heartbeat",
        lambda session: beats.append(session),
    )
    monkeypatch.setattr("django.db.connection.close", lambda: closed.append(1))
    adapter, invocation, calls = landing_adapter(monkeypatch, admits=True)
    adapter.watch_wait(invocation, 5)
    assert beats == [] and closed == [1] and len(calls) == 1
    adapter.watch_wait(invocation, 5)
    assert len(beats) == 1 and calls[-1][2] is True
    adapter, invocation, calls = landing_adapter(monkeypatch, admits=False)
    clock = iter([200.0])
    with pytest.raises(SessionUnusable) as ended:
        adapter.watch_wait(invocation, 5)
    assert ended.value.code == "session_ended"


def test_a_watch_timeout_names_the_page_and_its_record(monkeypatch):
    """``task_timed_out`` carries the route and the record's UUID (#807)."""
    from uuid import uuid4

    logged = []
    monkeypatch.setattr(
        "parishkit.stewardship.observability.emit",
        lambda event, **fields: logged.append((event, fields)),
    )
    adapter = admin_automation.StewardshipAdapter()
    record = uuid4()
    invocation = type("I", (), {"correlation_id": str(uuid4())})()
    adapter.watch_timed_out(
        invocation, "configuration_request", {"request_id": str(record)}, 60, 61
    )
    [(event, fields)] = logged
    assert event.value == "task_timed_out"
    assert fields["watched_page"] == "configuration_request"
    assert fields["subject_id"] == record
    assert fields["timeout"] == "automation_watch"
    assert (fields["limit_seconds"], fields["elapsed_seconds"]) == (60, 61)


def test_the_command_process_limiter_refuses_every_use_as_an_outage():
    """No sign-in limiter is assembled for dispatched views: an Admin action
    that consults one gets ``LimiterUnavailable`` (its 503), never a crash."""
    from parishkit.stewardship.accounts.limiting import LimiterUnavailable

    limiter = admin_automation._NoLimiter()
    for use in (lambda: limiter.client, lambda: limiter.counters([])):
        with pytest.raises(LimiterUnavailable):
            use()
    # Python's protocol lookups are not uses: they find nothing, as usual.
    assert not hasattr(limiter, "__deepcopy__")


def test_marked_forms_and_page_downloads_reach_the_page_document():
    """The chosen-Family test's Send carries the privileged confirm mark the
    extractor reads, so post asks for --yes before sending (AUTO-R-010); the
    page downloads its pages' forms post are listed as file routes; and Check
    ParishSoft's form has a stable id (AUTO-R-008)."""
    import re
    from pathlib import Path

    from parishkit.automation.extract import extract

    templates = (
        Path(admin_automation.__file__).parent / "accounts/templates/stewardship"
    )
    source = (templates / "campaign-mail-families.html").read_text()
    [send] = re.findall(r'<form [^>]*data-in-place="family-test-send"[^>]*>', source)
    found = extract(
        f'<main>{send}<input type="hidden" name="action" value="confirm">'
        '<button type="submit">Send</button></form></main>',
        markup=admin_automation.MARKUP,
        resolve_link=lambda href: {"url": href},
    )
    assert found["forms"][0]["confirm"] == "privileged"
    kinds = {
        route.name: route.kind
        for route in admin_automation.StewardshipAdapter().routes()
    }
    for name in (
        "logs_export",
        "ministry_leaders_export",
        "ministry_followup_export",
        "limitations_export",
        "memberships_to_renew_export",
        "question_answers_export",
        "census_changes_export",
        "pledges_to_enter_export",
    ):
        assert kinds[name] == "file", name
    update = (templates / "update-parishsoft.html").read_text()
    assert '<form id="publication-check-form" method="post"' in update


def test_report_emails_row_actions_are_submitters_of_their_forms():
    """Each available row action on Report emails is a real submitter of its
    form, its report's id drawn on the server, so ``pk-admin post`` submits
    what the row's dialog confirms (#2779 slice 2g): Pause, Resume, Delete
    and Send a test to me share one form each; Send now has one form per
    report, holding the revision the page drew and marked to need --yes, and
    a busy report's Send now form reads as unavailable with the row's
    reason. Unavailable rows offer no submitter."""
    from datetime import UTC, datetime

    from parishkit.automation import errors, forms
    from parishkit.automation.extract import extract

    from .browser import report_emails_components as listing

    now = datetime(2054, 10, 20, 12, tzinfo=UTC)
    admin = {
        "admin": True,
        "parish_name": "Sample Parish",
        "home_url": "/home",
        "home_current": False,
        "sections": [],
        "breadcrumbs": [],
        "testing": False,
        "background": {"total": 0, "running": 0},
        "server_now": now,
        "idle_deadline": now,
        "absolute_deadline": now,
    }
    context = {"server_now": now, "csrf_token": "a" * 64}
    html = listing.components(context, admin)[listing.PAGE][1]
    document = extract(
        html,
        markup=admin_automation.MARKUP,
        resolve_link=lambda href: {"url": href},
    )
    found = {form["id"]: form for form in document["forms"]}
    weekly, daily, busy = (
        str(key) for key in (listing.WEEKLY, listing.DAILY, listing.BUSY)
    )

    def offered(form_id):
        """The report ids the form's submitters post."""
        return [(item["name"], item["value"]) for item in found[form_id]["submitters"]]

    assert offered("report-pause") == [("report", weekly)]
    assert offered("report-resume") == [("report", daily)]
    assert offered("report-delete") == [("report", weekly), ("report", daily)]
    assert found["report-delete"]["confirm"] == "destructive"
    assert found["report-pause"]["confirm"] is None
    assert offered("report-test") == [
        ("report", weekly),
        ("report", busy),
        ("report", daily),
    ]
    pause = forms.submission(found["report-pause"], {}, submitter=f"report={weekly}")
    assert pause == {
        "base_digest": ["0" * 64],
        "operation": ["pause"],
        "report": [weekly],
    }
    send = found[f"report-send-now-{weekly}"]
    assert send["confirm"] == "destructive" and offered(send["id"]) == [
        ("report", weekly)
    ]
    assert forms.submission(send, {}, yes=True) == {
        "command_id": [str(listing.UUID(int=9))],
        "configuration_id": [str(listing.UUID(int=8))],
        "revision": [str(listing.UUID(int=7))],
        "report": [weekly],
    }
    held = found[f"report-send-now-{busy}"]
    assert not held["available"]
    assert held["reason"] == listing.IN_PROGRESS_REASON
    # Two forms of one id would make a form ambiguous (AUTO-R-008).
    assert len(found) == len(document["forms"])
    # A Resume that itself sends an email is on its own, marked form, with
    # its own dialog; the usual one asks for nothing (#3779).
    assert found["report-resume"]["confirm"] is None
    assert offered("report-resume-send") == []
    drawn = listing.rows()
    drawn[-1]["resume_sends"] = True
    html = listing._page(context, admin, administrator=True, shown=drawn)
    document = extract(
        html,
        markup=admin_automation.MARKUP,
        resolve_link=lambda href: {"url": href},
    )
    found = {form["id"]: form for form in document["forms"]}
    assert offered("report-resume") == []
    assert offered("report-resume-send") == [("report", daily)]
    resume = found["report-resume-send"]
    assert resume["confirm"] == "destructive"
    with pytest.raises(errors.ConfirmationRequired):
        forms.submission(resume, {})
    assert forms.submission(resume, {}, yes=True) == {
        "base_digest": ["0" * 64],
        "operation": ["resume"],
        "report": [daily],
        # What the dialog said, which the server checks: the mode is drawn
        # with the dialog, outside the region that the re-read redraws.
        "mode": ["production"],
        "sends": ["now"],
    }
    region = html.split('<section id="report-emails-table"')[1]
    region, _, rest = region.partition("</section>")
    attached = '<input type="hidden" name="mode" value="production" form="{}">'
    assert attached.format("report-resume-send") in rest
    assert 'name="sends" value="now"' in region and 'name="sends"' not in rest
    assert 'data-confirm-open="report-resume-send-dialog"' in html
    dialog = html.split('<dialog id="report-resume-send-dialog"')[1]
    dialog = dialog.split("</dialog>")[0]
    assert "Resume {name} and send email now?" in dialog
    assert "Resume and send" in dialog and "data-irreversible-caution" in dialog
    # The usual Resume posts its mode only. An email that waits and then goes
    # out by itself needs no --yes; its button marks the dialog's caution.
    drawn = listing.rows()
    assert "data-confirm-caution" not in html.replace("data-confirm-caution-marked", "")
    drawn[-1]["resume_waits_caution"] = True
    html = listing._page(context, admin, administrator=True, shown=drawn)
    document = extract(
        html,
        markup=admin_automation.MARKUP,
        resolve_link=lambda href: {"url": href},
    )
    found = {form["id"]: form for form in document["forms"]}
    assert forms.submission(found["report-resume"], {}) == {
        "base_digest": ["0" * 64],
        "operation": ["resume"],
        "report": [daily],
        "mode": ["production"],
    }
    buttons = html.replace("data-confirm-caution-marked", "")
    assert buttons.count(" data-confirm-caution") == 1
    dialog = html.split('<dialog id="report-resume-dialog"')[1].split("</dialog>")[0]
    assert "data-confirm-caution-marked hidden" in dialog
    assert "Once that email goes out, it cannot be recalled." in dialog


# ------------------------------------------------- failure and refusal logs


def test_a_generic_entry_records_the_verb_and_a_registered_page():
    """#2892: the verb is ``command`` and the page its own ``page``; a name
    that is not a registered Admin page is left out, never recorded."""
    spec = admin_automation.StewardshipAdapter._spec("post", "delivery_control")
    assert (spec.name, spec.page) == ("post", "delivery_control")
    for page in ("no_such_page", "Delivery_Control", "jane@example.org", None):
        spec = admin_automation.StewardshipAdapter._spec("get", page)
        assert (spec.name, spec.page) == ("get", None)


def test_a_generic_entry_never_raises_for_its_page(monkeypatch):
    """A registry that cannot load leaves the page out; the failure's own
    outcome stays the contract."""

    def unavailable():
        """The URL configuration fails to load."""
        raise RuntimeError("no registry")

    monkeypatch.setattr("parishkit.stewardship.audit.schemas.admin_pages", unavailable)
    spec = admin_automation.StewardshipAdapter._spec("get", "delivery_control")
    assert (spec.name, spec.page) == ("get", None)


def test_a_generic_failure_context_passes_the_python_allow_list():
    """The failure entry's context: closed values, the page on its own key."""
    for verb in ("get", "post"):
        spec = admin_automation.StewardshipAdapter._spec(verb, "delivery_control")
        context = admin_cli.failure_context(
            spec, RuntimeError("jane@example.org"), changed=False, committed=False
        )
        assert context == {
            "failure": "admin_command",
            "failure_kind": "unexpected_failure",
            "command": verb,
            "page": "delivery_control",
        }
    # Without a known page the verb alone is recorded.
    spec = admin_automation.StewardshipAdapter._spec("post", None)
    assert admin_cli.failure_context(
        spec, RuntimeError(), changed=True, committed=False
    ) == {
        "failure": "admin_command_outcome_unknown",
        "failure_kind": "unexpected_failure",
        "command": "post",
    }


@pytest.mark.parametrize(
    "values",
    [
        # The old combined value, which the word shape refuses.
        {"command": "post delivery_control"},
        # A page only with a generic verb, and only a registered one.
        {"command": "whoami", "page": "delivery_control"},
        {"page": "delivery_control"},
        {"command": "post", "page": "no_such_page"},
        {"command": "post", "page": 2},
        {"command": ["post"], "page": "delivery_control"},
        {"command": "export"},
    ],
)
def test_the_failure_schema_refuses_other_commands_and_pages(values):
    """``sanitize`` admits only a catalog command or a generic verb, and a
    page only with the verb (#2892)."""
    from parishkit.stewardship.audit.schemas import ContextKind, sanitize

    with pytest.raises(ValueError):
        sanitize(ContextKind.FAILURE, {"failure": "admin_command", **values})


def test_an_actions_page_is_still_a_page_number():
    """``page`` in an action's context keeps its integer meaning."""
    from parishkit.stewardship.audit.schemas import ContextKind, sanitize

    assert sanitize(ContextKind.ACTION, {"page": 2}) == {"page": 2}
    with pytest.raises(ValueError):
        sanitize(ContextKind.ACTION, {"page": "delivery_control"})


def test_the_registered_pages_are_the_admin_route_names():
    """Every admin route's URL name, in the shape SQL checks."""
    from parishkit.automation.cli import VERBS
    from parishkit.stewardship.audit.refusal_context import GENERIC_VERBS, PAGE
    from parishkit.stewardship.audit.schemas import admin_pages

    pages = admin_pages()
    assert {"index", "delivery_control", "mail_queue"} <= pages
    assert all(PAGE.fullmatch(name) for name in pages)
    assert pages == {pattern.name for pattern in urls.admin_patterns if pattern.name}
    assert set(VERBS) == GENERIC_VERBS and admin_cli.GENERIC_VERBS is GENERIC_VERBS


def test_a_refused_generic_command_records_its_verb_and_page(monkeypatch):
    """The shared code's "verb page" text becomes the verb and the page; the
    refusal context keeps both (#2892)."""
    from types import SimpleNamespace
    from uuid import uuid4

    from parishkit.automation.adapter import Invocation

    recorded = []
    monkeypatch.setattr(
        admin_cli,
        "record_command_refusal",
        lambda spec, error, context, **options: recorded.append(spec),
    )
    # The session's Administrator, as an admitted caller names it.
    caller = SimpleNamespace(principal=SimpleNamespace(identity=uuid4()))
    invocation = Invocation(
        correlation_id="0" * 32,
        session=None,
        read_only=True,
        state={"caller": caller},
    )
    adapter = admin_automation.StewardshipAdapter()
    for command in ("post delivery_control", "get no_such_page", "post"):
        adapter.refused(invocation, AccessDenied(), "denied", command)
    assert [(spec.name, spec.page) for spec in recorded] == [
        ("post", "delivery_control"),
        ("get", None),
        ("post", None),
    ]
    record = admin_cli.refusal_record(
        recorded[0], AccessDenied(), "denied", actor_id=uuid4(), admitted=False
    )
    assert record.context() == {
        "command": "post",
        "page": "delivery_control",
        "reason": "denied",
        "codes": ["denied"],
    }
    usage = admin_cli.refusal_record(recorded[0], None, "usage")
    assert usage.context() == {
        "command": "post",
        "page": "delivery_control",
        "reason": "usage",
    }


# ------------------------------------------------------------ boxes to tick


def acknowledgement_boxes(source, names):
    """Each box ``source``, a template, makes a person tick before sending: its
    match, a checkbox the page's gate holds or one of Django's ``names``."""
    import re

    for box in re.finditer(
        r'<input[^>]*type="checkbox"[^>]*>|\{\{ form\.(\w+) \}\}', source
    ):
        if box[1] in names or re.search(
            r" (required|data-acknowledgment|data-review-require)\b", box[0]
        ):
            yield box


def test_every_form_with_an_acknowledgement_box_needs_yes():
    """#3762: a form whose template draws a required box to tick carries the
    confirm mark, on its own tag, on its review's Apply or by the adapter's
    name, so ``post`` asks for --yes (AUTO-R-010). The setup wizard is excluded
    from automation. It does not see a box that is not marked required, nor a
    form with none (``test_a_review_that_deletes_or_sends_needs_yes``)."""
    import re
    from pathlib import Path

    package = Path(admin_automation.__file__).parent
    names = set()
    for path in package.rglob("*.py"):
        if not path.name.startswith("setup_"):
            names |= set(
                re.findall(
                    r"(\w+) = forms\.BooleanField\(\s*widget=ACKNOWLEDGMENT",
                    path.read_text(),
                )
            )
    assert names == {"acknowledge_unknown"}
    # The one box whose form the adapter names instead, by template and
    # action: "confirm" is the commonest action, so a name alone would excuse
    # an unmarked form on any other page.
    adapter_named = {("system-health-accept.html", "accept_confirm")}
    assert ("system_health", "accept_confirm") in admin_automation.CONFIRM
    marked, unmarked = set(), set()
    for path in (package / "accounts/templates/stewardship").rglob("*.html"):
        source = path.read_text()
        if path.name.startswith("setup-"):
            continue
        for box in acknowledgement_boxes(source, names):
            if ' form="' in box[0]:
                # A review's box, which posts with the answer's Apply form.
                applies = re.findall(r"\{% reviewapply [^%]*%\}", source)
                found = applies and all(" confirm=" in tag for tag in applies)
            else:
                form = source[source.rindex("<form", 0, box.start()) : box.start()]
                action = re.search(r'name="action" value="(\w+)"', form)
                found = " data-pk-confirm=" in form[: form.index(">")] or (
                    action and (path.name, action[1]) in adapter_named
                )
            (marked if found else unmarked).add(path.name)
    assert not unmarked
    assert marked == {
        "campaign-mail-sample.html",
        "delivery-answer.html",
        "delivery-bulk-review.html",
        "delivery-refusal.html",
        "delivery.html",
        "past-campaigns-review.html",
        "report-email-review.html",
        "system-health-accept.html",
    }


def test_a_ticked_box_without_yes_is_refused_before_anything_is_sent():
    """#3762: the pages' own forms, as drawn: a sample test after an unknown
    one, a resend that may be a second copy, a refused address's clearance
    and a bounce report need --yes beside the tick; --yes never ticks the
    box, and the same pages' forms without a box need neither."""
    from parishkit.automation import errors
    from parishkit.automation.extract import extract
    from parishkit.automation.forms import submission
    from parishkit.stewardship.accounts.campaign_mail_views import CampaignMailForm

    from .browser.delivery_components import DELIVERED
    from .test_acknowledgment_hints import delivery_page
    from .test_prerequisite_gates import mail_page

    def forms(html):
        """The page's forms, as its page document offers them."""
        return extract(
            html,
            markup=admin_automation.MARKUP,
            resolve_link=lambda href: {"url": href},
        )["forms"]

    def sample(unknown):
        """Preview and test email's Send, after an unknown test or not."""
        form = CampaignMailForm(initial={"preview_token": "signed"})
        [send] = [
            item
            for item in forms(mail_page(False, form=form, unknown=unknown))
            if "preview_token" in item["hidden"]
        ]
        return send

    def boxed(html, name):
        """The page's one form with the box ``name``."""
        [found] = [
            item
            for item in forms(html)
            if name in {field["name"] for field in item["fields"]}
        ]
        return found

    note = {"note": ["Seen."]}
    address = {"address": ["head@example.org"]}
    for form, name, ticked, values in (
        (sample(True), "acknowledge_unknown", "on", {}),
        (
            boxed(delivery_page("/delivery"), "duplicate_acknowledged"),
            "duplicate_acknowledged",
            "yes",
            note,
        ),
        (
            boxed(delivery_page("/delivery-refusal"), "verified"),
            "verified",
            "yes",
            note,
        ),
        (
            boxed(delivery_page(DELIVERED), "observed"),
            "observed",
            "yes",
            note | address,
        ),
    ):
        assert form["confirm"] == "acknowledgement", name
        with pytest.raises(errors.ConfirmationRequired) as refused:
            submission(form, values | {name: [ticked]})
        assert refused.value.exit == 4
        sent = submission(form, values | {name: [ticked]}, yes=True)
        assert sent[name] == [ticked]
        assert name not in submission(form, values, yes=True)
    message = admin_automation.StewardshipAdapter().message("confirmation_required")
    assert "--yes" in message and "ticked box" in message
    plain = sample(False)
    assert plain["confirm"] is None and submission(plain, {})
    [accept] = [
        item
        for item in forms(delivery_page("/delivery"))
        if item["hidden"].get("action") == "accept"
    ]
    assert accept["confirm"] is None and submission(accept, note)


def test_a_review_that_deletes_or_sends_needs_yes():
    """#3762: the reviews that delete or remove something, and Sent mail's bulk
    Send again, have no box to tick but need --yes too; the same templates'
    other reviews, which only change or add, do not."""
    from django.template.loader import render_to_string

    from parishkit.automation import errors
    from parishkit.automation.extract import extract
    from parishkit.automation.forms import submission

    from .test_review_dialog import artwork_fragment, schedule_fragment, scheduled
    from .test_send_review_labels import bulk_review

    def apply(html):
        """The review answer's one form, its Apply."""
        [found] = extract(
            f"<main>{html}</main>",
            markup=admin_automation.MARKUP,
            resolve_link=lambda href: {"url": href},
        )["forms"]
        return found

    def schedule(deleting):
        """Edit's Delete review of this schedule or its series."""
        return render_to_string(
            "stewardship/schedule-review.html",
            {
                "changes": [scheduled("remove")],
                "window_changes": {},
                "blocking": 0,
                "preview": "signed",
                "deleting": deleting,
            },
        )

    def content(email):
        """Delete this email's review, or Remove this page's text's."""
        return render_to_string(
            "stewardship/content-remove-review.html",
            {"label": "Welcome", "email": email, "preview": "signed"},
        )

    def report(kind, **context):
        """A report email's Delete review, or its change's."""
        side = {"name": "Weekly", "recipients": [], "blocks": [], "schedule": []}
        change = {"change": {"name": "Weekly", "sends": []}, "kind": kind}
        return render_to_string(
            "stewardship/report-email-review.html",
            {"before": side, "after": side, "preview": "signed"} | change | context,
        )

    note = {"note": ["Seen."]}
    for html, form_id, values in (
        (bulk_review(), "delivery-bulk-review-apply", note),
        (bulk_review(continuing=True), "delivery-bulk-review-apply", {}),
        (schedule("this"), "schedule-delete-review-apply", {}),
        (schedule("series"), "schedule-delete-review-apply", {}),
        (content(True), "content-remove-apply", {}),
        (content(False), "content-remove-apply", {}),
        (report("delete"), "report-delete-review-apply", {}),
        (artwork_fragment(True), "artwork-review-apply", {}),
    ):
        form = apply(html)
        assert (form["id"], form["confirm"]) == (form_id, "destructive")
        with pytest.raises(errors.ConfirmationRequired):
            submission(form, values)
        assert submission(form, values, yes=True)["action"] == ["confirm"]
    for html in (
        schedule_fragment([scheduled("update")], new=False),
        report("edit"),
        report("skip"),
        artwork_fragment(False),
    ):
        form = apply(html)
        assert form["confirm"] is None and submission(form, {}), form["id"]
    unsent = apply(bulk_review(kind="confirm_unsent"))
    late = apply(report("edit", after_campaign=datetime(2054, 11, 1, tzinfo=UTC)))
    assert unsent["confirm"] == late["confirm"] == "acknowledgement"


def test_an_apply_that_sends_at_once_needs_yes():
    """#3772: a schedule's, a reminder series' or a report email's review that
    says an email goes out at once needs --yes; one whose email waits, or that
    sends nothing, does not."""
    from django.template.loader import render_to_string

    from parishkit.automation import errors
    from parishkit.automation.extract import extract
    from parishkit.automation.forms import submission

    from .test_review_dialog import scheduled

    def apply(name, **context):
        """The Apply form of the review ``name`` draws for ``context``."""
        html = render_to_string(f"stewardship/{name}", {"preview": "signed"} | context)
        [found] = extract(
            f"<main>{html}</main>",
            markup=admin_automation.MARKUP,
            resolve_link=lambda href: {"url": href},
        )["forms"]
        return found

    def schedule(sends, **context):
        """A schedule review whose passed email goes out ``sends``, or None."""
        given = {"changes": [scheduled()], "window_changes": {}, "past": past(sends)}
        return apply("schedule-review.html", **given | context)

    def past(sends):
        """What a review says of an email whose time has passed, or None."""
        text = "Its send time has passed."
        return sends and {"sends": sends, "notices": [{"text": text, "caution": True}]}

    def content(sends):
        """A new text's review (#3776)."""
        given = {"label": "Invitation", "before": None, "after": None}
        return apply("content-review.html", **given, past=past(sends))

    def settings(sends):
        """A live campaign's new end date's review (#3776)."""
        given = {"preview": "signed", "changes": [], "past": past(sends)}
        return apply("campaign-settings-review.html", review=given)

    def report(before=None, *, sends=None, **context):
        """A New report email's review, or with ``before`` a change's."""
        side = {"name": "Weekly", "recipients": [], "blocks": [], "schedule": []}
        given = {"kind": "write", "change": {"name": "Weekly"}, "after": side}
        given["past"] = past(sends)
        return apply(
            "report-email-review.html", before=before and side, **given | context
        )

    series = {"changes": [scheduled("remove"), scheduled()], "series_notes": ["x"]}
    schedules = ({}, {"new": True, "confirmation": True}, {"dates": True}, series)
    for form in (
        *(schedule("now", **kind) for kind in schedules),
        content("now"),
        settings("now"),
        report(sends="now"),
        report(True, sends="now"),
        report(True, sends="now", releases=True),
        report(True, kind="skip", sends="now"),
    ):
        assert form["confirm"] == "destructive", form["id"]
        with pytest.raises(errors.ConfirmationRequired) as refused:
            submission(form, {})
        assert refused.value.exit == 4
        assert submission(form, {}, yes=True)["preview"] == ["signed"]
    for form in (
        *(
            schedule(sends, **k)
            for k in schedules
            for sends in ("later", "never", None)
        ),
        *(draw(sends) for draw in (content, settings) for sends in ("later", None)),
        report(),
        report(sends="later"),
        report(True),
        report(True, sends="later", releases=True),
        # A failed email cancelled and not made again: nothing goes out.
        report(True, releases=True),
    ):
        assert form["confirm"] is None and submission(form, {}), form["id"]
    # The tick the review also asks for names the mark.
    late = datetime(2054, 11, 1, tzinfo=UTC)
    assert report(sends="now", after_campaign=late)["confirm"] == "acknowledgement"


def test_an_unavailable_page_is_not_available_to_a_get():
    """#3762: a page that is unavailable (its menu greys it out, no first
    campaign can be created, an export's rehearsal ended) and an out-of-date
    one both answer 409; the typed error the browser's page keeps, or the mark
    on a view's own page, tells them apart."""
    from parishkit.stewardship.accounts.admin_editing import error_response
    from parishkit.stewardship.campaigns.single_campaign import first_campaign_refused
    from parishkit.stewardship.reports import directory_views, export_ui
    from parishkit.stewardship.web.error_pages import _page_response
    from parishkit.stewardship.web.refusals import UserFacingUnavailable, stale_page

    adapter = admin_automation.StewardshipAdapter()
    for error, code in (
        (UserFacingUnavailable("Not during Testing."), "not_available"),
        (first_campaign_refused(), "not_available"),
        (stale_page(), "stale_version"),
        (ValueError("sort"), "invalid"),
        (AccessDenied(), "denied"),
        (LookupError("no such task"), "not_available"),
    ):
        drawn = _page_response(error_response(error), "<main></main>")
        assert adapter.read_refusal(drawn) == code
    ended = export_ui._error(None, status=409, ended=True)
    assert adapter.read_refusal(ended) == "not_available"
    # Untyped, so the middleware does not draw another page in its place.
    assert not hasattr(ended, "stewardship_errors")
    bound = export_ui._error(None, status=409, bound=True)
    assert adapter.read_refusal(bound) == "stale_version"
    # The directory's is a race with go-live: reading it again is right.
    race = directory_views._error(None, status=409, no_rehearsal=True)
    assert adapter.read_refusal(race) == "stale_version"
