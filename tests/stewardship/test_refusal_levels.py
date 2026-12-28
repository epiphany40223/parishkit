"""Refusal levels: one mapping for every Admin error page (#3100; UI-R-025).

A refusal only waiting clears (an outage, 503, or too many attempts, 429)
is the family's warning notice with the warning icon and ``role="status"``;
every other refusal is the family's error notice with the error icon and
``role="alert"`` (``web.refusal_levels``; UI-R-025 in the ParishKit UI
conventions, UI-R-022 for the word, shape and colour; Stewardship's pages
that stand apart are in its UX conventions' "Accessibility and client
behavior"). These tests pin the mapping, the
shared notice that draws it (``components/refusal-notice.html``), every
Admin error page's answer at each status it can give, and the failed and
waiting notices of a task's status panel and of a ParishSoft refresh,
which take the same levels: a failure is an error, waiting is not.
"""

import ast
import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.test import RequestFactory

from parishkit.stewardship.accounts import access_gate, source_form_views
from parishkit.stewardship.audit import log_views
from parishkit.stewardship.jobs import delivery_views
from parishkit.stewardship.reports import (
    census_change_views,
    comparison_export_views,
    directory_views,
    export_ui,
    financial_views,
    information_views,
    limitation_views,
    ministry_followup_views,
    pledge_review_views,
    question_views,
    renewal_views,
)
from parishkit.stewardship.runtime_budget import RuntimeBudget
from parishkit.stewardship.source.refresh_status import FullRefreshStatus
from parishkit.stewardship.web import error_pages, refusal_levels
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    validation_response,
)
from parishkit.stewardship.web.refusal_levels import ERROR, WARNING, refusal_level
from parishkit.stewardship.web.security import (
    SecurityBoundaryMiddleware,
    login_denial,
)

from .test_button_guard import TEMPLATES
from .test_converted_pages import source

CAMPAIGN = uuid4()
PAGE = {"HTTP_ACCEPT": "text/html", "HTTP_SEC_FETCH_MODE": "navigate"}
# Every status an Admin error page answers with, and one it never does.
STATUSES = (400, 403, 404, 409, 410, 429, 503)
# A drawn notice: its tone, its role and its icon, in the shared markup's
# order (the class, the role, then the icon first inside).
NOTICE = re.compile(
    r'<div class="notice notice-(\w+)[^"]*"(?: role="(\w+)")?[^>]*>'
    r'<svg class="icon" aria-hidden="true"><use href="[^"]*#i-([\w-]+)"/></svg>'
)


def drawn(html):
    """The one family notice ``html`` draws, as ``(tone, role, icon)``."""
    found = NOTICE.findall(html)
    assert len(found) == 1, found
    assert len(re.findall(r'class="notice[ "]', html)) == 1, html
    return found[0]


def at(level):
    """What a notice at ``level`` draws, as :func:`drawn` reads it."""
    return (level.tone, level.role, level.icon)


def test_only_waiting_makes_a_refusal_a_warning():
    """503 and 429 are warnings, with role="status"; everything else,
    a missing status included, is an error with role="alert"."""
    assert {429, 503} == refusal_levels.TEMPORARY_STATUSES
    assert at(WARNING) == ("warning", "status", "warning") and WARNING.temporary
    assert at(ERROR) == ("danger", "alert", "error") and not ERROR.temporary
    for status in (429, 503):
        assert refusal_level(status) is WARNING
    for status in (None, 400, 401, 403, 404, 409, 410, 413, 422, 500):
        assert refusal_level(status) is ERROR


@pytest.mark.parametrize("status", STATUSES)
def test_the_shared_notice_draws_the_level_its_status_gives(status):
    """The refusal notice reads its level from the mapping alone."""
    html = render_to_string(
        "stewardship/components/refusal-notice.html",
        {"status": status, "message": "Nothing was done."},
    )
    assert drawn(html) == at(refusal_level(status))
    assert "<p>Nothing was done.</p>" in html


def test_the_shared_notice_draws_its_other_bodies():
    """A list of sentences, the reused export form's sentence and a second
    paragraph; a page's own class beside the family's."""
    listed = render_to_string(
        "stewardship/components/refusal-notice.html",
        {"status": 400, "sentences": ["One.", "Two."], "notice_class": "mine"},
    )
    assert '<div class="notice notice-danger mine" role="alert">' in listed
    assert "<ul><li>One.</li><li>Two.</li></ul>" in listed
    bound = render_to_string(
        "stewardship/components/refusal-notice.html",
        {"status": 409, "bound": True, "detail": "Then this."},
    )
    assert "<p>This export form was already used" in bound
    assert "<p>Then this.</p>" in bound


def body(response):
    """A response's page text, checked to carry its own status."""
    return response.content.decode()


def comparison(status):
    """Campaign comparison download's refusal."""
    return comparison_export_views._error(status=status)


def census(status):
    """Census changes' refusal (a classic page)."""
    return census_change_views._error(CAMPAIGN, status=status)


def limitations(status):
    """Limitations' refusal (a classic page)."""
    return limitation_views._error(CAMPAIGN, status=status)


def renewals(status):
    """Memberships to renew's refusal (#3361)."""
    return renewal_views._error(status)


def question_answers(status):
    """Answers to your questions' refusal (#1063)."""
    return question_views._error(status)


def pledges(status):
    """Pledges' refusal (a classic page)."""
    return pledge_review_views._error(status=status)


def information(status, **flags):
    """Additional information's refusal (a classic page)."""
    return information_views._error(CAMPAIGN, status=status, **flags)


def followup(status, **flags):
    """Ministry follow-up's refusal (a classic page)."""
    request = RequestFactory().get("/admin/reports/ministries/", **PAGE)
    return ministry_followup_views._error(request, CAMPAIGN, status=status, **flags)


def financial(status, **flags):
    """Financial stewardship's refusal."""
    return financial_views._error(CAMPAIGN, status=status, **flags)


def directory(status, **flags):
    """Campaign Family directory's refusal."""
    return directory_views._error(CAMPAIGN, status=status, **flags)


def source_form(status):
    """Families the form cannot open's refusal."""
    return source_form_views._error(status)


def logs(status):
    """System logs' refusal."""
    code = ErrorCode.UNAVAILABLE if status == 503 else ErrorCode.INVALID
    return log_views._error(code, status)


def delivery(status):
    """A delivery command's refusal."""
    code = ErrorCode.UNAVAILABLE if status == 503 else ErrorCode.STALE
    return delivery_views._error(code, status)


def export(status, **flags):
    """An export action's refusal."""
    request = RequestFactory().post("/admin/reports/exports/", **PAGE)
    return export_ui._error(request, request_id=uuid4(), status=status, **flags)


def page_template(name, status, **context):
    """A page a view renders through Django's shortcut, drawn the same way
    from its template (the view needs the request's context processors)."""
    return SimpleNamespace(
        status_code=status,
        content=render_to_string(
            f"stewardship/{name}", {"status": status} | context
        ).encode(),
    )


def cleanup(status):
    """The export cleanup retry's refusal (export_views._cleanup_error)."""
    return page_template(
        "export-cleanup-error.html", status, task_id=uuid4(), conflict=status == 409
    )


def admin_error(status):
    """The Admin portal's typed error page (error.html), through the
    middleware, as a person opening an Admin address gets it."""
    code = {
        503: ErrorCode.UNAVAILABLE,
        429: ErrorCode.UNAVAILABLE,
        409: ErrorCode.STALE,
        410: ErrorCode.GONE,
        404: ErrorCode.UNAVAILABLE,
        403: ErrorCode.NOT_AVAILABLE,
    }.get(status, ErrorCode.INVALID)
    request = RequestFactory().get("/admin/files", **PAGE)
    original = validation_response([FieldError(code)], status=status)
    return error_pages.BrowserErrorMiddleware(lambda _: original)(request)


def availability(status, *, kind):
    """The portal's answer while it is not configured yet or a restore is
    reviewed (access_gate.status_page, always a 503), on the Admin layout."""
    assert status == 503
    request = RequestFactory().get("/admin/", **PAGE)
    return access_gate.status_page(request, kind=kind, admin=True)


# Every Admin error page: its answer at a status, and the flags a view
# passes beside one. A refusal's level comes from its status alone.
PAGES = {
    "campaign-comparison-error.html": (comparison, [{}]),
    "census-changes-error.html": (census, [{}]),
    "limitations-report-error.html": (limitations, [{}]),
    "memberships-to-renew-error.html": (renewals, [{}]),
    "question-answers-error.html": (question_answers, [{}]),
    "pledges-error.html": (pledges, [{}]),
    "information-error.html": (information, [{}, {"bound": True}]),
    "ministry-followup-error.html": (followup, [{}, {"link": True}]),
    "financial-report-error.html": (financial, [{}, {"zone": True}]),
    "directory-error.html": (directory, [{}, {"no_rehearsal": True}]),
    "source-form-error.html": (source_form, [{}]),
    "logs-error.html": (logs, [{}]),
    "delivery-error.html": (delivery, [{}]),
    "report-export-error.html": (
        export,
        [{}, {"busy": True}, {"bound": True}, {"ended": True}],
    ),
    "export-cleanup-error.html": (cleanup, [{}]),
    "error.html": (admin_error, [{}]),
    "availability.html": (availability, [{"kind": "setup"}, {"kind": "maintenance"}]),
}
# The statuses a page answers with, where they are not STATUSES: the typed
# errors error.html draws carry only those validation_response allows, and
# the availability page is always a 503.
PAGE_STATUSES = {
    "error.html": (400, 403, 404, 409, 410, 422, 503),
    "availability.html": (503,),
}
CASES = [
    (name, status, flags)
    for name, (_answer, variants) in PAGES.items()
    for flags in variants
    for status in PAGE_STATUSES.get(name, STATUSES)
]


@pytest.mark.parametrize(("name", "status", "flags"), CASES)
def test_every_admin_error_page_draws_its_status_level(name, status, flags):
    """Each Admin error page answers with one family notice at its status's
    level: a 503 (Financial stewardship's too, once an error) or a 429 is a
    warning, anything else an error."""
    answer, _variants = PAGES[name]
    response = answer(status, **flags)
    assert response.status_code == status
    assert drawn(body(response)) == at(refusal_level(status)), name


# Admin refusal pages that draw their notice themselves: the sign-in
# refusals (denied.html), whose kind follows its status, and Open form's
# refusal, which is one page for every reason, so it is always the error
# and its level reveals none (Stewardship UI spec, "Which pages this
# governs"). Pages outside the mapping on purpose: a finished export's
# page (410), which is information, since nothing failed, and the setup
# wizard's step that is not available yet, a prerequisite gate's warning
# (UX conventions, "Prerequisite gates").
OWN_NOTICES = {"denied.html", "open-form-refused.html"}
OUTSIDE = {"report-export-gone.html", "setup-unavailable.html"}
# Admin pages a view draws again at a refusal's status, with the reason in
# place, rather than refusal pages: Mail delivery's controls, when a sender
# check is missing (409, #1288), say why Resume is unavailable beside it, and
# last year's starting file, when one is refused (400, #527), at its field.
# The spec exempts such redraws, like a form's inline errors.
REDRAWS = {"campaign-setup-check.html", "delivery-control.html", "updates.html"}

PACKAGE = TEMPLATES.parents[2]
TEMPLATE_NAME = re.compile(r"^stewardship/([\w/-]+\.html)$")
ADMIN = re.compile(r"{%\s*extends[^%]*admin-(base|page)\.html")


def _assigned(function, name):
    """Every value ``function`` assigns to the local ``name``, a tuple's
    element included (``step, status = {}, 200``)."""
    found = []
    for node in ast.walk(function):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == name:
                found.append(node.value)
            elif isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple):
                found += [
                    value
                    for element, value in zip(
                        target.elts, node.value.elts, strict=False
                    )
                    if isinstance(element, ast.Name) and element.id == name
                ]
    return found


def _default(function, name):
    """The default of ``function``'s parameter ``name``, or None."""
    args = function.args
    positional = args.posonlyargs + args.args
    pairs = list(
        zip(
            positional[len(positional) - len(args.defaults) :],
            args.defaults,
            strict=True,
        )
    )
    pairs += [
        (a, d) for a, d in zip(args.kwonlyargs, args.kw_defaults, strict=True) if d
    ]
    return next((value for arg, value in pairs if arg.arg == name), None)


def refuses_only(value, function, seen=()):
    """Whether the ``status=`` expression ``value`` in ``function`` is always
    a 4xx or 5xx status. A page drawn at 200 on some path (a default of
    200, ``400 if refused else 200``, ``REFUSALS.get(reason, 200)``) is a
    page redrawing itself, not a refusal page. An expression it cannot
    follow counts as a refusal, so the guard errs towards a page too many.
    """
    if isinstance(value, ast.Constant):
        return not isinstance(value.value, int) or value.value >= 400
    if isinstance(value, ast.IfExp):
        return refuses_only(value.body, function, seen) and refuses_only(
            value.orelse, function, seen
        )
    if isinstance(value, ast.Name) and value.id not in seen:
        values = _assigned(function, value.id)
        default = _default(function, value.id)
        values += [default] if default else []
        return all(refuses_only(v, function, (*seen, value.id)) for v in values)
    if (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Attribute)
        and value.func.attr == "get"
        and len(value.args) == 2
    ):
        return refuses_only(value.args[1], function, seen)
    return True


def _template_names(value, function):
    """The portal templates ``value`` names, directly or through a local."""
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        name = TEMPLATE_NAME.match(value.value)
        return {name.group(1)} if name else set()
    if isinstance(value, ast.Name):
        return set().union(
            *(_template_names(v, function) for v in _assigned(function, value.id))
        )
    if isinstance(value, ast.IfExp):
        return _template_names(value.body, function) | _template_names(
            value.orelse, function
        )
    return set()


def refused_templates():
    """Every portal template a view or middleware draws only at a 4xx or 5xx
    status: a call with such a ``status=`` that names the template in its
    arguments (``render(…, "stewardship/x.html", …, status=503)``, or
    ``HttpResponse(render_to_string("stewardship/x.html", …), status=…)``).
    This finds a refusal page by what it is, whatever its file is called.
    """
    found = set()
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for call in ast.walk(function):
                if not isinstance(call, ast.Call):
                    continue
                status = next(
                    (k.value for k in call.keywords if k.arg == "status"), None
                )
                if status is None or not refuses_only(status, function):
                    continue
                for argument in call.args:
                    for node in ast.walk(argument):
                        found |= _template_names(node, function)
    return found


def admin_error_pages():
    """Every Admin template that answers a refused request with a page of
    its own: the error and refusal pages and the Admin sign-in refusal,
    found both by what the code draws at a refusal's status and by name
    (error.html is drawn through a helper the scan does not follow)."""
    named = {
        path.name
        for path in TEMPLATES.glob("*.html")
        if re.search(r"(error|refused|denied|gone|unavailable)\.html$", path.name)
    }
    return {
        name
        for name in refused_templates() | named
        if (TEMPLATES / name).exists() and ADMIN.search(source(name))
    }


def test_every_admin_error_page_is_pinned():
    """A new Admin error page joins PAGES (or, with a reason, the pages
    that draw their own notice, stand outside the mapping or redraw
    themselves), whatever its file is called."""
    assert admin_error_pages() == PAGES.keys() | OWN_NOTICES | OUTSIDE | REDRAWS


def test_the_refusal_scan_finds_pages_by_what_is_drawn():
    """The scan itself finds refusal pages no name rule would: the
    availability page (a 503 the access gate draws) and a redraw."""
    found = refused_templates()
    assert {"availability.html", "delivery-control.html", "logs-error.html"} <= found
    # A page drawn at 200 on some path is not a refusal page.
    assert "held-emails.html" not in found and "user-entry.html" not in found


@pytest.mark.parametrize("name", sorted(PAGES))
def test_every_admin_error_page_draws_its_refusal_with_the_shared_notice(name):
    """No page writes a refusal notice, its level or its role by hand.
    error.html's ungated base (an address outside both portals, which no
    view reports a typed error on today) loads no family layer, so it draws
    the classic notice at the same level."""
    text = source(name)
    assert "stewardship/components/refusal-notice.html" in text
    if name == "error.html":
        text = text.split("{% else %}")[0]
    assert "notice-danger" not in text and "notice-warning" not in text
    assert 'role="alert"' not in text and 'role="status"' not in text
    assert "icons.svg" not in text


def test_the_ungated_error_page_keeps_the_level_in_the_classic_notice():
    """Outside both portals error.html is the classic notice: a warning
    (the plain notice) with role="status" for an outage, else the error."""
    for status, classes, role in (
        (503, "notice", "status"),
        (400, "notice notice-error", "alert"),
    ):
        html = render_to_string(
            "stewardship/error.html",
            {
                "admin": False,
                "status": status,
                "title": "T",
                "error_messages": ["M"],
                "guidance": "G",
            },
        )
        assert f'<div class="{classes}" role="{role}"><ul><li>M</li></ul></div>' in html


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (503, "unavailable"),
        (429, "busy"),
        (429, "rate_limited"),
        (403, "unfinished"),
        (403, "clock"),
        (403, ""),
    ],
)
def test_the_admin_sign_in_refusal_follows_the_mapping(status, kind):
    """denied.html chooses its notice by kind, and each kind's status gives
    the same level (authentication.denied picks the kind from it)."""
    response = login_denial(admin=True, status=status, kind=kind, branding={})
    assert drawn(body(response)) == at(refusal_level(status))


@pytest.mark.parametrize("status", (403, 503))
def test_open_forms_refusal_is_always_the_error(status):
    """One page for every reason, so its level reveals none."""
    html = render_to_string("stewardship/open-form-refused.html", {"status": status})
    assert drawn(html) == at(ERROR)


def test_a_setup_step_not_available_is_the_warning_notice():
    """The setup wizard's step that is not available yet stands outside the
    mapping as a prerequisite's warning, drawn as the family's warning
    notice with the warning icon (UI-R-022), whatever status refused it."""
    request = RequestFactory().get("/admin/setup/mail", **PAGE)
    html = render_to_string(
        "stewardship/setup-unavailable.html",
        {"message": "Not yet.", "status": 409},
        request=request,
    )
    assert drawn(html) == ("warning", "status", "warning")
    assert "<p>Not yet.</p>" in html


# ---- A task's status panel and a failed ParishSoft reload --------------------

TASK_AT = datetime(2026, 12, 9, 17, 0, tzinfo=UTC)


def task(state, *, active=True):
    """A task row in ``state``, as background-task-status.html reads it."""
    return SimpleNamespace(
        id=uuid4(),
        state=state,
        active=active,
        created_at=TASK_AT,
        updated_at=TASK_AT,
        initiator_id=None,
        attempt=2,
        limit=3,
        progress=SimpleNamespace(total=0, current=0, phase=None, display=""),
    )


def panel(state, **context):
    """The task's status panel for a task in ``state``."""
    return render_to_string(
        "stewardship/background-task-status.html", {"task": task(state)} | context
    )


RETRY = "An earlier attempt ran into a temporary problem, so this work is trying again."


@pytest.mark.parametrize(
    "context",
    [
        {},
        {"region_id": "refresh-run"},
        {"update_run": True},
        {"publication_check": True},
    ],
)
def test_a_failed_task_is_the_error_notice(context):
    """A failure shows a failure's word, shape and colour (UI-R-022)."""
    html = panel("failed", **context)
    assert drawn(html) == at(ERROR)


@pytest.mark.parametrize(
    ("state", "context"),
    [
        ("retry_wait", {"retry_text": RETRY}),
        ("running", {"retry_text": RETRY}),
    ],
)
def test_a_task_waiting_or_trying_again_is_the_warning_notice(state, context):
    """Waiting to try again, or trying again, is not a failure: the warning
    notice, the level its state's badge has. The panel is a polite live
    region, so the notice needs no role of its own."""
    html = panel(state, **context)
    assert drawn(html) == ("warning", "", "warning")
    assert RETRY in html


def test_a_task_whose_worker_stopped_responding_is_the_warning_notice():
    """The system recovers such a task on its own: waiting, not a failure."""
    html = render_to_string(
        "stewardship/background-task-status.html",
        {"task": task("running", active=False)},
    )
    assert drawn(html) == ("warning", "", "warning")
    assert "stopped responding" in html


@pytest.mark.parametrize("state", ["queued", "running", "succeeded", "cancelled"])
def test_a_task_neither_failed_nor_waiting_draws_no_notice(state):
    """Only a failure or a wait is a notice."""
    assert 'class="notice' not in panel(state)


def test_a_failed_reload_is_the_error_notice():
    """A failed full ParishSoft reload is the family's error notice with the
    error icon, a standing state with role="status" (#3100)."""
    early = datetime(2026, 12, 9, 6, 0, tzinfo=UTC)
    html = render_to_string(
        "stewardship/full-refresh-status.html",
        {"status": FullRefreshStatus(early, TASK_AT, False, uuid4())},
    )
    assert drawn(html) == ("danger", "status", "error")
    assert "did not finish." in html


def refresh(**facts):
    """The refresh block for a full refresh past its due time, with
    ``facts`` (catching up, held for a send) set on its status."""
    due = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)
    status = SimpleNamespace(
        data_as_of=TASK_AT,
        connection=None,
        out_of_date=True,
        catching_up=False,
        held_for_send=False,
        overdue_at=due,
        resume_at=TASK_AT,
        late_minutes=120,
        offers_late_run=False,
        running=False,
        next_full_at=None,
        failed_at=None,
    )
    for name, value in facts.items():
        setattr(status, name, value)
    return render_to_string("stewardship/full-refresh-status.html", {"status": status})


def test_a_late_refresh_is_the_warning_notice():
    """A full refresh past its margin is the warning notice with the warning
    icon, as System health's source_late is a warning: late is waiting,
    not a failure. A standing state, so role="status"."""
    html = refresh()
    assert drawn(html) == ("warning", "status", "warning")
    assert "is 120 minutes late." in html


@pytest.mark.parametrize(
    ("facts", "words"),
    [
        ({"held_for_send": True, "catching_up": True}, "is catching up after"),
        ({"held_for_send": True}, "is held while Family emails are being sent"),
    ],
)
def test_a_refresh_held_for_a_send_is_the_information_notice(facts, words):
    """A refresh held during a Family send, or catching up after one, is
    deliberate and nothing to beware of: the information notice with the
    information icon, the look of System health's Working summaries for the
    same facts (UI-R-022)."""
    html = refresh(**facts)
    assert drawn(html) == ("info", "status", "info")
    assert words in html


# ------------------------------------- refusals in place and in a region (#3186)

UI_SCRIPT = TEMPLATES.parents[1] / "static/stewardship/ui-v1.js"


def script_constant(name):
    """The literal ui-v1.js assigns to ``const name``, as its source text."""
    found = re.findall(
        rf"^  const {name} = (\[[^\]]*\]|\{{[^}}]*\}});$",
        UI_SCRIPT.read_text(encoding="utf-8"),
        re.M,
    )
    assert len(found) == 1, (name, found)
    return found[0]


def script_level(name):
    """A level object ui-v1.js defines, as ``(tone, role, icon)``."""
    fields = dict(re.findall(r'(\w+): "([\w-]+)"', script_constant(name)))
    assert fields.keys() == {"tone", "icon", "role"}, fields
    return (fields["tone"], fields["role"], fields["icon"])


def test_the_in_place_script_keeps_the_python_mapping():
    """ui-v1.js draws an in-place refusal at its status's level from its own
    copy of the mapping (no JSON answer carries the level): the same
    temporary statuses and the same two levels as web.refusal_levels, so
    the two cannot drift apart."""
    listed = script_constant("TEMPORARY_STATUSES")
    statuses = {int(number) for number in re.findall(r"\d+", listed)}
    assert statuses == refusal_levels.TEMPORARY_STATUSES
    assert script_level("REFUSAL_WARNING") == at(WARNING)
    assert script_level("REFUSAL_ERROR") == at(ERROR)
    script = UI_SCRIPT.read_text(encoding="utf-8")
    # The level is chosen from the status alone, and showRefusal draws the
    # family notice through it, never the classic error line it drew before.
    assert (
        "const refusalLevel = (status) => (TEMPORARY_STATUSES.includes(status)"
        " ? REFUSAL_WARNING : REFUSAL_ERROR);" in script
    )
    show = script[script.index("const showRefusal = ") :]
    show = show[: show.index("\n  };\n")]
    assert "const level = refusalLevel(status);" in show
    assert "drawRefusal(note, level, [line]);" in show
    assert '"notice notice-error"' not in show
    assert 'setAttribute("role", "alert")' not in show
    # A warning's words are said in the page's live region, so its notice
    # has no role: a second live region would say them again. A page script
    # that says the reason itself claims the refusal by cancelling
    # parishkit:refused, sent before the notice is in the page; the notice
    # then has no role at either level and nothing else is said (#3360).
    claim = show.index("const claimed = !key.dispatchEvent(")
    assert "cancelable: true" in show[claim : show.index("}));", claim)]
    assert claim < show.index("refusalNotes.set(key, note);")
    assert (
        'if (claimed || level === REFUSAL_WARNING) note.removeAttribute("role");'
        in show
    )
    assert (
        "if (!claimed && level === REFUSAL_WARNING) announce(line.textContent);" in show
    )
    assert show.count("announce(") == 1


def test_a_save_without_an_answer_is_a_warning_after_its_buttons():
    """Whether it was saved is not known, so it is a warning (#3780): after
    the outermost row that holds the pressed control, never above it
    (UI-R-011), without a role and said once, by the page's polite live
    region unless the notice stands in one (UI-R-025)."""
    show = script_function("showUnreachable")
    assert "drawRefusal(note, REFUSAL_WARNING, [line]);" in show
    assert 'note.removeAttribute("role");' in show
    assert "const place = afterButtons(control);" in show
    after = script_function("afterButtons")
    assert "row = row.parentElement?.closest(BUTTON_ROWS)) place = row;" in after
    assert "place.after(note);" in show
    assert "prepend" not in show
    assert show.count("announce(words);") == 1
    # A form whose repeat is recorded once is never told to reload (#4081).
    assert "recordsOnce(form) ? SAVE_UNREACHABLE : UNREACHABLE;" in show
    assert 'closest("[aria-live=polite], [role=status]")) announce(' in show
    # The boxes that lay a form out beside something are rows too.
    rows = UI_SCRIPT.read_text(encoding="utf-8").split("const BUTTON_ROWS = ")[1]
    rows = rows[: rows.index(";")]
    for row in (".panel-footer", ".notice:has(> .notice-action)", ".campaign-load-ac"):
        assert row in rows


def test_an_exports_refusal_takes_its_level():
    """The export line has its level's icon and class (#3780): a warning for
    the texts only waiting clears, else the refused answer's status's."""
    script = UI_SCRIPT.read_text(encoding="utf-8")
    passing = re.search(r"const EXPORT_PASSING = \[([^\]]*)\];", script)
    assert re.findall(r"EXPORT_TEXT\.(\w+)", passing[1]) == [
        "slow",
        "noAnswer",
        "unreachable",
    ]
    assert "(EXPORT_PASSING.includes(text) ? REFUSAL_WARNING" in script
    say = script_function("sayExport")
    assert "levelIcon(level)" in say and "colourLine(line, level);" in say
    colour = script_function("colourLine")
    assert 'classList.toggle("error", level === REFUSAL_ERROR);' in colour
    assert 'classList.toggle("warning", level === REFUSAL_WARNING);' in colour


def test_a_campaign_wizard_steps_refusal_takes_its_level():
    """The action row's status line has its level's icon and colour (#3806),
    filled in one change, so the live region says it once. A save or a mark
    with no answer is a warning; a change not applied is an error."""
    say = script_function("sayStep")
    assert "levelIcon(level)" in say and "colourLine(line, level);" in say
    assert say.count("line.replaceChildren(") == 1 and "line.append(" not in say
    script = UI_SCRIPT.read_text(encoding="utf-8")
    assert "refusalLink(text), refusalLevel(response.status)];" in script
    for name, count in (("stageUploads", 1), ("saveStep", 1), ("keepItem", 1)):
        assert script_function(name).count("finish(...stepRefusal(answer));") == count
    for name in ("SAVE_UNREACHABLE", "UPLOAD_UNREACHABLE", "KEEP_UNREACHABLE"):
        assert f"finish({name}, null, REFUSAL_WARNING);" in script
    # Either starts with a plain working line, which clears an old refusal.
    for name in ("saveStep", "keepItem"):
        assert script_function(name).count('sayStep("Saving…");') == 1
    save = script_function("saveStep")
    assert 'not applied yet.", status), statusLink, REFUSAL_WARNING);' in save
    assert 'Nothing was changed.", statusLink, REFUSAL_ERROR);' in save
    assert "hold = (text, link = null, level = REFUSAL_ERROR)" in save


def test_a_dialogs_warning_words_are_filled_beside_its_icon():
    """The script fills the words' own element, so the icon stays."""
    dialog = (TEMPLATES / "components/confirm-dialog.html").read_text(encoding="utf-8")
    assert '<span class="notice-body" data-confirm-warning-text></span>' in dialog
    script = UI_SCRIPT.read_text(encoding="utf-8")
    assert 'querySelector("[data-confirm-warning-text]").textContent = words;' in script
    assert "warning.textContent" not in script


# What a dialog says when no refused answer gives a status (#3198), and the
# level each takes. An unreachable server and a saved change still waiting to
# apply are what only waiting clears; a status that can no longer be read and
# a change that did not apply are not.
STATUSLESS = {
    "CONFIRM_UNREACHABLE": (WARNING, "The server could not be reached. Reload"),
    "CONFIRM_SLOW": (WARNING, "This is taking longer than usual, and it is not"),
    "CONFIRM_SLOW_RECORDED": (WARNING, "The server has recorded this, but it is"),
    "CONFIRM_UNREAD": (WARNING, "The change is saved, but it is not known yet"),
    "REVIEW_UNREACHABLE": (WARNING, "The server could not be reached, so nothing"),
    "CONFIRM_WAITING": (WARNING, "The change is saved but not applied yet, so"),
    "CONFIRM_STATUS_LOST": (ERROR, "The change was saved, but its status can no"),
    "CONFIRM_NOT_APPLIED": (ERROR, "The change was not applied."),
}


def script_function(name):
    """The source of ui-v1.js's ``const name = (…) => {…};``."""
    script = UI_SCRIPT.read_text(encoding="utf-8")
    assert script.count(f"  const {name} = ") == 1
    text = script[script.index(f"  const {name} = ") :]
    return text[: re.search(r"^  \}\)?;$", text, re.M).end()]


def test_a_dialogs_refusal_takes_its_status_level():
    """A dialog's refusal line (refuseConfirm) is drawn by the same code as a
    refusal in place, at the level the refused answer's status gives, never
    the classic error line it always was."""
    answer = script_function("answerRefusal")
    assert "level: refusalLevel(response.status)," in answer
    refuse = script_function("refuseConfirm")
    assert "drawRefusal(error, level, nodes);" in refuse
    # A drawn refusal's sentences and a warning's spoken copy follow the
    # level too. A warning is said in the dialog's own live region only, so
    # neither its notice nor its lines has a role (UI-R-025, #3360).
    assert 'line.setAttribute("role", level.role);' in refuse
    assert "const warning = level === REFUSAL_WARNING;" in refuse
    assert 'if (drawn || warning) error.removeAttribute("role");' in refuse
    assert "if (drawn && !warning) {" in refuse
    assert "if (warning) sayInDialog(state, words);" in refuse
    assert "notice-error" not in refuse
    assert '"alert"' not in refuse


def test_a_dialogs_message_without_a_status_names_its_level():
    """Each message a dialog says without a refused answer is one constant
    with its level, and the script holds no other."""
    script = UI_SCRIPT.read_text(encoding="utf-8")
    found = re.findall(
        r'^  const (\w+) = \{\n    level: (\w+),\n    text: "([^"]+)",\n  \};$',
        script,
        re.M,
    )
    levels = {
        name: (script_level(level), text.startswith(STATUSLESS[name][1]))
        for name, level, text in found
    }
    assert levels == {
        name: (at(level), True) for name, (level, _) in STATUSLESS.items()
    }


def test_every_dialog_refusal_comes_with_a_level():
    """Each caller hands the dialog a refused answer's refusal or one of the
    messages above, never bare words."""
    script = UI_SCRIPT.read_text(encoding="utf-8")
    calls = re.findall(r"\brefuseConfirm\(\w+,\s*(\{level: \w+|\w+)", script)
    assert sorted(set(calls)) == [
        "CONFIRM_SLOW",
        "CONFIRM_SLOW_RECORDED",
        "CONFIRM_STATUS_LOST",
        "CONFIRM_UNREACHABLE",
        "CONFIRM_UNREAD",
        "REVIEW_UNREACHABLE",
        "answerRefusal",
        "refusal",  # openReview's, below, or followChange's answerRefusal
        "{level: CONFIRM_NOT_APPLIED",
        "{level: CONFIRM_WAITING",
    ]
    assert len(calls) == len(re.findall(r"\brefuseConfirm\(", script))
    reviews = re.findall(
        r"\bopenReview\([\w.]+, [\w.]+, \w+, null,\s*([^;]+?)\);", script
    )
    assert sorted(reviews) == [
        "REVIEW_UNREACHABLE",
        "answer ? answerRefusal(answer) : REVIEW_UNREACHABLE, step",
        "answerRefusal(answer)",
    ]


def test_a_dialogs_answer_is_waited_for_past_the_proxys_limit():
    """The dialog gives up on an answer only once none can come (#3785):
    after the proxy's own limit. The proxy's answers for a silent server are
    no refusal, and the change is posted from one place, once."""
    script = UI_SCRIPT.read_text(encoding="utf-8")
    [seconds] = re.findall(r"const CONFIRM_ANSWER_MS = (\d+) \* 1000;", script)
    assert int(seconds) > RuntimeBudget().proxy_timeout_seconds
    lost = script_function("answerLost")
    assert "if (response.status !== 503) return response.status === 504;" in lost
    assert "JSON.parse(text);" in lost and "return !refusalMarkup(text);" in lost
    post = script_function("postChange")
    assert post.count('method: "POST"') == 1
    assert "!answerLost(answer)" in post
    for name in ("followChange", "acceptKey"):
        assert script_function(name).count("await postChange(state, ") == 1
        assert '"POST"' not in script_function(name)


def test_a_save_outside_a_dialog_knows_the_proxys_own_answer():
    """The maintenance page and a 504 are no answer to a save either (#4081).
    A 503 of the application's keeps its own words: the header that tells the
    two apart is one the application always sends and the proxy never does."""
    known = script_function("proxyAnswered")
    assert '!answer.response.headers.has("X-Frame-Options")' in known
    assert "&& answerLost(answer);" in known
    refresh = script_function("refreshRegions")
    assert "if (form && proxyAnswered({response, text})) {" in refresh
    for name in ("stageUploads", "saveStep", "keepItem"):
        assert "if (!answer || proxyAnswered(answer)) {" in script_function(name)
    sent = SecurityBoundaryMiddleware(lambda request: HttpResponse(status=503))(
        RequestFactory().get("/admin/")
    )
    assert sent.has_header("X-Frame-Options")
    # Nowhere in the Caddyfile: a header for the whole site counts too.
    for name in ("production", "local"):
        golden = Path(__file__).parent / f"fixtures/{name}-Caddyfile.golden"
        text = golden.read_text(encoding="utf-8")
        assert "MAINTENANCE 503" in text and "X-Frame-Options" not in text


def test_a_slow_answers_words_claim_no_outcome():
    """Neither the dialog's words nor the page's say that the change was or
    was not done, and both say where to look."""
    script = UI_SCRIPT.read_text(encoding="utf-8")
    slow = re.search(r'const CONFIRM_SLOW = \{[^}]*?text: "([^"]+)"', script)[1]
    left = "".join(
        re.search(r'const CONFIRM_LEFT = "([^"]+)"\s*\+ "([^"]+)";', script).groups()
    )
    for words in (slow, left):
        assert "not known" in words and "eload the page" in words
        assert "was not done" not in words and "Nothing was" not in words
    assert "Closing does not stop or undo anything." in slow


@pytest.mark.parametrize("review", [False, True], ids=["confirm", "review"])
def test_a_dialog_draws_its_refusal_line_at_the_error_level(review):
    """Both dialogs' markup: the line empty and hidden at the error level
    until the script fills it, after a live region of the dialog's own (the
    page's is inert behind it)."""
    html = render_to_string(
        "stewardship/components/confirm-dialog.html",
        {"dialog_id": "ask", "title": "Do it?", "review": review},
    )
    tone, role, _icon = at(ERROR)
    said = '<p class="visually-hidden" role="status" data-confirm-said></p>'
    line = (
        f'<div class="notice notice-{tone}" role="{role}" data-confirm-error '
        "hidden></div>"
    )
    assert f"{said}\n{line}\n" in html
    assert html.count("data-confirm-error") == html.count("data-confirm-said") == 1


def test_every_admin_page_names_the_icon_sprite_to_the_script():
    """ui-v1.js reads the sprite's static address from its own script tag,
    so the in-place notice's icon has the server's address. (base.html's
    error and availability pages have no in-place control.)"""
    text = (TEMPLATES / "admin-page.html").read_text(encoding="utf-8")
    assert (
        "<script src=\"{% static 'stewardship/ui-v1.js' %}\" "
        "data-icons=\"{% static 'parishkit/icons.svg' %}\" defer></script>"
    ) in text


# A region's refusal: the shared notice with the region's hook after its
# role, as ``(tone, role, hook value, icon)``. The role is empty when the
# notice takes focus instead: focus reads it, and a live region would say it
# a second time (#3119).
REGION_NOTICE = (
    r'<div class="notice notice-(\w+)"'
    r'(?: role="(\w+)"| tabindex="-1" data-in-place-refusal-focus)'
    r' data-{hook}="(\w+)">'
    r'<svg class="icon" aria-hidden="true"><use href="[^"]*#i-([\w-]+)"/></svg>'
)


def region_refusal(html, hook):
    """The one refusal notice ``html`` draws with ``data-<hook>``."""
    found = re.findall(REGION_NOTICE.format(hook=hook), html)
    assert len(found) == 1, found
    assert html.count(f"data-{hook}=") == 1
    return found[0]


def region_role(hook, level):
    """The role a region's refusal has: none on Held emails and the restore
    review, where it takes focus (#3119), else its level's."""
    return "" if hook == "restore-refused" else level.role


def region_cases():
    """Each region refusal drawn through the shared notice: its template,
    the context name of its step's result, its hook, the refused step
    keys with the hook values they draw, and the view's status map."""
    from parishkit.stewardship.accounts import (
        restore_review_views,
        system_health_views,
    )
    from parishkit.stewardship.jobs import mail_queue_views

    health = system_health_views._REFUSALS
    stops = mail_queue_views._STOP_REFUSALS
    restore = restore_review_views._REFUSALS
    shared = {"busy": "changed", "denied": "denied", "invalid": "invalid"}
    cases = [
        ("system-health-accept.html", "accept", {}, "accept-refused", shared, health),
        ("system-health-clear-halt.html", "clear", {}, "clear-refused", shared, health),
        ("mail-queue-stop.html", "stop", {}, "stop-refused", shared, stops),
        (
            "mail-queue-stop.html",
            "stop",
            {"flow": "rest"},
            "rest-refused",
            shared,
            stops,
        ),
        (
            "components/restore-review-outcome.html",
            "step",
            {},
            "restore-refused",
            {key: key for key in restore if key != "signed_out"},
            restore,
        ),
    ]
    return [
        pytest.param(
            template,
            name,
            extra | {"refused": step},
            hook,
            value,
            statuses[step],
            id=f"{hook}-{step}",
        )
        for template, name, extra, hook, steps, statuses in cases
        for step, value in steps.items()
    ]


@pytest.mark.parametrize(
    ("template", "name", "result", "hook", "value", "status"), region_cases()
)
def test_each_region_refusal_is_drawn_at_its_answers_level(
    template, name, result, hook, value, status
):
    """A region the server redraws with its refusal in it (System health,
    Mail queue, the restore review and Held emails) draws it through the
    shared notice at the level its view's answer status gives: their
    "changed since you looked" 409s are the error notice, as the same
    refusal as a page is, no longer the warning or a plain box."""
    context = {name: result | {"status": status}, "review": SimpleNamespace(needed=3)}
    html = render_to_string(f"stewardship/{template}", context)
    level = refusal_level(status)
    role = region_role(hook, level)
    assert region_refusal(html, hook) == (level.tone, role, value, level.icon)
    assert status >= 400
    # Drawn without its status (a template rendered on its own), the
    # refusal still says something failed.
    bare = render_to_string(
        f"stewardship/{template}", context | {name: result, "review": context["review"]}
    )
    role = region_role(hook, ERROR)
    assert region_refusal(bare, hook) == (ERROR.tone, role, value, ERROR.icon)


@pytest.mark.parametrize(
    ("template", "name", "result", "hook", "words"),
    [
        (
            "system-health-clear-halt.html",
            "clear",
            {"refused": "busy", "refusal_text": "The halt changed."},
            "clear-refused",
            "<p>The halt changed. Nothing was cleared.</p>",
        ),
        (
            "mail-queue-stop.html",
            "stop",
            {"refused": "busy"},
            "stop-refused",
            "<p>This changed since you looked; review it again."
            " Nothing was stopped.</p>",
        ),
        (
            "mail-queue-stop.html",
            "stop",
            {"refused": "invalid", "flow": "rest", "refusal_text": "Unread & odd."},
            "rest-refused",
            "<p>Unread &amp; odd.</p>",
        ),
        (
            "components/restore-review-outcome.html",
            "step",
            {"refused": "needs_holds"},
            "restore-refused",
            "<p>The site cannot be released yet: 3 emails still need a hold.",
        ),
    ],
)
def test_a_region_refusal_keeps_its_words(template, name, result, hook, words):
    """The service's own reason, or the region's default, with the outcome
    run on in the same paragraph, escaped as before."""
    html = render_to_string(
        f"stewardship/{template}",
        {name: result | {"status": 409}, "review": SimpleNamespace(needed=3)},
    )
    region_refusal(html, hook)
    assert words in html


def signed_out_cases():
    """Each region that can be refused because the sign-in ended: its
    template, its step's result name and extra context, its hook and its
    view's status map."""
    from parishkit.stewardship.accounts import (
        restore_review_views,
        system_health_views,
    )
    from parishkit.stewardship.jobs import mail_queue_views

    health = system_health_views._REFUSALS
    stops = mail_queue_views._STOP_REFUSALS
    restore = restore_review_views._REFUSALS
    outcome = "components/restore-review-outcome.html"
    return [
        ("system-health-accept.html", "accept", {}, "accept-refused", health),
        ("mail-queue-stop.html", "stop", {}, "stop-refused", stops),
        ("mail-queue-stop.html", "stop", {"flow": "rest"}, "rest-refused", stops),
        (outcome, "step", {}, "restore-refused", restore),
    ]


@pytest.mark.parametrize(
    ("template", "name", "extra", "hook", "statuses"),
    signed_out_cases(),
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_a_signed_out_refusal_in_a_region_is_the_error_notice(
    template, name, extra, hook, statuses
):
    """A step refused because the sign-in ended (#3198): the shared notice,
    its error icon included, at the level its view's status gives, with its
    words and the way back in."""
    result = {"refused": "signed_out", "status": statuses["signed_out"]}
    html = render_to_string(
        f"stewardship/{template}",
        {name: result | extra, "review": SimpleNamespace(needed=0)},
    )
    level = refusal_level(statuses["signed_out"])
    assert level is ERROR
    role = region_role(hook, level)
    expected = (level.tone, role, "signed_out", level.icon)
    assert region_refusal(html, hook) == expected
    assert re.search(
        r'<div class="notice-body"><p>Your sign-in has ended, [^<]* Nothing was '
        r'\w+\. <a href="[^"]+">Sign in again</a>, then try again\.</p></div>',
        html,
    ), html


@pytest.mark.parametrize(
    ("template", "name", "hook"),
    [
        ("system-health-backup-review.html", "backup_now", "backup-refused"),
        ("system-health-debug-off-review.html", "debug_off", "debug-off-refused"),
        ("system-health-debug-allow-review.html", "debug_off", "debug-allow-refused"),
    ],
)
def test_a_signed_out_refusal_in_a_dialog_is_one_notice(template, name, hook):
    """A review dialog draws what the server answers in its own refusal line,
    which is the notice and has the icon, so the fragment holds a paragraph
    only, never a notice inside the notice."""
    html = render_to_string(
        f"stewardship/{template}", {name: {"refused": "signed_out"}}
    )
    assert html.strip().startswith(
        f'<div data-review-refusal><p data-{hook}="signed_out" role="alert">'
        "Your sign-in has ended"
    )
    assert 'class="notice' not in html and "<svg" not in html
    assert ">Sign in again</a>, then try again.</p>" in html


@pytest.mark.parametrize(
    ("path", "views"),
    [
        ("accounts/system_health_views.py", 1),
        ("jobs/mail_queue_views.py", 1),
        # The restore review and Held emails: two views, each sets it.
        ("accounts/restore_review_views.py", 2),
    ],
)
def test_each_region_view_hands_its_refusal_its_status(path, views):
    """Each view puts the status it answers a refused step with into the
    step's result, so its region draws the level that status gives."""
    from parishkit import stewardship

    text = (Path(stewardship.__file__).parent / path).read_text(encoding="utf-8")
    found = re.findall(r'(result|step)\["status"\] = status', text)
    assert len(found) >= views, path
