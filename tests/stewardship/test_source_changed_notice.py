"""Pages say a ParishSoft download failed because its data changed (#2911).

The Administrator decided on 2026-12-09 that a download that saw
ParishSoft's data change mid-read (``shifted_scan``) says so plainly, and
while it retries shows "attempt n of m", on the campaign wizard's Load
ParishSoft data, Finishing setup's final load, a refresh's Background task
and Refresh from ParishSoft, and the refresh health notice. Every other
failure keeps its wording. ``changed_notice``'s database read is covered by
test_source_failures_postgresql; here its log read is faked. Every other
retrying ParishSoft read numbers its attempt from the same log entry
(``counted_retry``, #2916), whose database read is covered by
test_source_attempt_budget_postgresql.
"""

import json
import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.jobs.task_wording import RETRY_REASONS
from parishkit.stewardship.source import failure_notice
from parishkit.stewardship.source.failure_notice import (
    ADVICE,
    CAUSE,
    FINAL_ADVICE,
    REFERENCE_ADVICE,
    REFERENCE_CAUSE,
    REFERENCE_FINAL_ADVICE,
    SAMPLES,
    ChangedNotice,
    CountedAttempt,
    changed_notice,
    counted_retry,
)
from parishkit.stewardship.source.outcomes import MAX_AUTOMATIC_ATTEMPTS

RUN = UUID(int=2911)
# The operational log's newest entry first, ties by id.
NEWEST_FIRST = ("-created_at", "-id")
ENDED = datetime(2026, 12, 9, 17, 30, tzinfo=UTC)
NEXT = ENDED + timedelta(minutes=2)
RETRYING = ChangedNotice(True, attempt=3, limit=5, at="2026-12-09T17:32:00+00:00")
FAILED = ChangedNotice(False, attempts=5)
CAUSE_TEXT = (
    "ParishSoft&#x27;s data changed while it was being downloaded, so this "
    "download was not used."
)
TRYING = (
    'Trying again (attempt 3 of 5) at <time datetime="2026-12-09T17:32:00+00:00" '
    "data-local-instant>2026-12-09T17:32:00+00:00</time>."
)
# A waiting run's notice: the family's warning notice with the warning icon,
# not a failure's (#3100, UI-R-022); its words follow.
WAITING = (
    '<div class="notice notice-warning" data-source-changed><svg class="icon" '
    'aria-hidden="true"><use href="/static/parishkit/icons.svg#i-warning"/></svg>'
    '<div class="notice-body"><p>'
)


class Log:
    """A stand-in for the operational log's query: one context, its filters."""

    def __init__(self, context):
        self.context, self.filters, self.order = context, None, None

    def filter(self, **filters):
        """Keep the filters the read asked for."""
        self.filters = filters
        return self

    def order_by(self, *fields):
        """Keep the order the read asked for."""
        self.order = fields
        return self

    def values_list(self, *_fields, **_options):
        """The context column."""
        return self

    def first(self):
        """The newest failure entry's context."""
        return self.context


@pytest.fixture
def log(monkeypatch):
    """Answer ``changed_notice``'s read with a given context."""

    def answer(context):
        rows = Log(context)
        monkeypatch.setattr(OperationalLog, "objects", rows)
        return rows

    return answer


def run(state="retry_wait", **values):
    """A run as the Background task read gives it, datetimes as ISO text."""
    return {
        "id": str(RUN),
        "state": state,
        "action": {"retry_wait": "retryable_failure"}.get(state, "permanent_failure"),
        "updated_at": ENDED.isoformat(),
        "not_before": NEXT.isoformat(),
    } | values


def entry(**values):
    """A shifted read's failure context as the worker logs it."""
    return {
        "failure": "shifted_scan",
        "shift": "total_changed",
        "collection": "contributions",
        "task_id": str(RUN),
        "attempt": 2,
        "attempt_limit": MAX_AUTOMATIC_ATTEMPTS,
        "retry_seconds": 60,
        "outcome": "retry",
    } | values


def test_a_retry_names_the_next_attempt_of_the_limit_and_its_time(log):
    """n is the logged attempt plus one, m the logged limit, never the task's
    own attempt counter; the read is bounded to the run's last change."""
    rows = log(entry())
    notice = changed_notice(run(attempt=9))
    assert notice == ChangedNotice(
        True, attempt=3, limit=5, at="2026-12-09T17:32:00+00:00"
    )
    assert rows.filters["context__task_id"] == str(RUN)
    assert rows.filters["created_at__gte"] < ENDED < rows.filters["created_at__lte"]
    # The newest entry is the one that settled the run (ties by id).
    assert rows.order == NEWEST_FIRST
    assert notice.trying == "Trying again (attempt 3 of 5)"
    assert notice.spoken == f"{CAUSE} Trying again (attempt 3 of 5)."


def test_a_failed_run_says_how_many_attempts_failed(log):
    """After the last attempt: the cause, all m attempts failed, what to do."""
    log(entry(attempt=5, outcome="failed"))
    notice = changed_notice(run("failed"))
    assert notice == ChangedNotice(False, attempts=5)
    assert notice.outcome == "All 5 attempts failed."
    assert notice.spoken == f"{CAUSE} All 5 attempts failed."
    assert str(notice.advice) == str(ADVICE)


def test_the_final_loads_failed_notice_points_to_load_again(log):
    """Finishing setup's final load has no scheduled refresh to wait for:
    its advice is Load again on that page; its count is the logged one."""
    log(entry(attempt=6, outcome="failed"))
    notice = changed_notice(run("failed", type="setup_finalize"))
    assert notice == ChangedNotice(False, attempts=6, final=True)
    assert notice.outcome == "All 6 attempts failed."
    assert str(notice.advice) == str(FINAL_ADVICE)
    assert "scheduled" not in str(notice.advice)


@pytest.mark.parametrize(
    "context",
    [
        entry(failure="provider_timeout", shift=None, collection=None),
        entry(failure="provider_status", status=503),
        # A contact list cut short can be a lasting change (#387 M4).
        entry(shift="contact_list_short", collection="member_contactinfos"),
        # The newest entry is not the one that set the run waiting.
        entry(outcome="failed"),
        None,
    ],
)
def test_other_failures_get_no_notice(log, context):
    """Every other cause keeps the page's current wording."""
    log(context)
    assert changed_notice(run()) is None


@pytest.mark.parametrize(
    "values",
    [
        {"state": "queued"},
        {"state": "running"},
        {"state": "cancelled"},
        {"state": "succeeded"},
        # Recovery retried or failed it after a lost worker: an older
        # shifted retry is not why it waits or failed now.
        {"action": "recovery_retry"},
        {"state": "failed", "action": "recovery_fail"},
        {"updated_at": None},
    ],
)
def test_runs_not_settled_by_a_failure_are_never_read(monkeypatch, values):
    """No query at all, so pages with such runs pay nothing."""
    monkeypatch.setattr(OperationalLog, "objects", None)
    assert changed_notice(run() | values) is None


def test_a_retry_without_counts_or_past_its_limit_says_only_trying_again(log):
    """A missing limit, or an attempt already at it, shows no n of m."""
    log(entry(attempt_limit=None))
    assert changed_notice(run()).trying == "Trying again"
    log(entry(attempt=5))
    notice = changed_notice(run())
    assert (notice.attempt, notice.limit) == (None, None)


def test_the_reserve_samples_are_the_longest_forms():
    """The invisible copies hold the most attempts a read gets."""
    assert SAMPLES["retrying"].limit == SAMPLES["retrying"].attempt
    assert SAMPLES["retrying"].limit == MAX_AUTOMATIC_ATTEMPTS
    assert SAMPLES["failed"].attempts == MAX_AUTOMATIC_ATTEMPTS
    assert failure_notice.NOT_CHANGED == "contact_list_short"


def test_the_shared_words_render_each_part():
    """Cause, what happens next, or both; the time is browser-local."""
    both = render_to_string(
        "stewardship/source-changed-notice.html", {"notice": RETRYING}
    )
    assert both == f"{CAUSE_TEXT} {TRYING}"
    assert (
        render_to_string(
            "stewardship/source-changed-notice.html",
            {"notice": RETRYING, "part": "next"},
        )
        == TRYING
    )
    failed = render_to_string(
        "stewardship/source-changed-notice.html", {"notice": FAILED}
    )
    assert failed == (
        f"{CAUSE_TEXT} All 5 attempts failed. Try again once nobody is editing "
        "ParishSoft, or wait for the next scheduled full refresh."
    )


# Background task status and Refresh from ParishSoft (#521).


def logs_pointer():
    """The failure notice's closing pointer to System logs."""
    from django.urls import reverse

    return (
        f'For details, look in <a href="{reverse("admin:logs")}">System logs</a> '
        "for entries from around the time it ended."
    )


def refresh_task(state):
    """A refresh run's row with the fields the status region reads."""
    from parishkit.stewardship.accounts.campaign_wizard import task_stages

    task = SimpleNamespace(
        id=RUN,
        name="ParishSoft data refresh",
        type="source_refresh",
        state=state,
        active=True,
        attempt=4,
        retry_sequence=0,
        initiator_id=None,
        created_at="2026-12-09T17:20:00+00:00",
        updated_at="2026-12-09T17:30:00+00:00",
        heartbeat_at=None,
        lease_expires_at=None,
        progress=SimpleNamespace(phase="fetching", total=0, current=0, display=None),
    )
    return task, task_stages({"state": state, "progress": {"phase": "fetching"}})


def status(state, notice, **context):
    """The background task status region for a refresh run."""
    task, stages = refresh_task(state)
    return render_to_string(
        "stewardship/background-task-status.html",
        {
            "task": task,
            "stages": stages,
            "is_refresh": True,
            "notice": notice,
            "retry_text": None
            if notice
            else "An earlier attempt ran into a temporary problem, so this work "
            "is trying again automatically.",
        }
        | context,
    )


def test_a_refresh_waiting_after_changed_data_says_why_and_attempt_n_of_m():
    """The notice line gives the cause and the line under the boxes the next
    attempt and time, instead of the general reason and the queued sentence;
    the announced sentence names both, without the time."""
    html = status("retry_wait", RETRYING)
    # A waiting run is the family's warning notice (#3100).
    assert f"{WAITING}{CAUSE_TEXT}</p></div></div>" in html
    assert f"<p data-refresh-queued>{TRYING}</p>" in html
    assert "Attempts so far" not in html and "temporary problem" not in html
    assert "Waiting for the background service" not in html
    announce = re.search(r'data-live-announce="([^"]*)"', html).group(1)
    assert announce.endswith(
        "ParishSoft&#x27;s data changed while it was being downloaded, so this "
        "download was not used. Trying again (attempt 3 of 5)."
    )


def test_a_refresh_waiting_after_another_failure_keeps_its_wording():
    """No notice: the general reason, Attempts so far and the queued sentence."""
    html = status("retry_wait", None)
    assert "temporary problem" in html and "Attempts so far: 4." in html
    assert "Waiting for the background service" in html
    assert "changed while it was being downloaded" not in html


def test_a_task_without_stage_boxes_says_both_on_its_notice_line():
    """Finishing setup's final load task has no stage boxes (#2911)."""
    task, _ = refresh_task("retry_wait")
    task.type = "setup_finalize"
    html = render_to_string(
        "stewardship/background-task-status.html",
        {"task": task, "notice": RETRYING},
    )
    assert f"{WAITING}{CAUSE_TEXT} {TRYING}</p></div></div>" in html


@pytest.mark.parametrize(
    ("context", "lead", "tail"),
    [
        ({"region_id": "refresh-run"}, "This refresh failed.", "Open this refresh"),
        ({}, "This task failed.", "Its history is below."),
    ],
)
def test_a_refresh_that_failed_after_changed_data_says_why(context, lead, tail):
    """The failure names the cause, how many attempts failed and what to do,
    on the refresh page and the task page alike."""
    html = status("failed", FAILED, **context)
    assert (
        f"{lead} {CAUSE_TEXT} All 5 attempts failed. Try again once nobody is "
        f"editing ParishSoft, or wait for the next scheduled full refresh. {tail}"
    ) in html
    # System logs still names the check that found the change.
    assert f" {logs_pointer()}</p>" in html
    assert "For the cause, look in" not in html


def test_a_final_load_that_failed_after_changed_data_points_to_load_again():
    """Its task page gives the final load's way back, Load again on
    Finishing setup, not the refresh advice, and ends there: no pointer to
    System logs, which setup keeps closed (#2911)."""
    task, _ = refresh_task("failed")
    task.type = "setup_finalize"
    html = render_to_string(
        "stewardship/background-task-status.html",
        {"task": task, "notice": ChangedNotice(False, attempts=6, final=True)},
    )
    assert (
        f"This task failed. {CAUSE_TEXT} All 6 attempts failed. Once nobody is "
        "editing ParishSoft, use Load again on the Finishing setup page. Its "
        "history is below.</p>"
    ) in html
    assert "scheduled full refresh" not in html
    assert "System logs" not in html


def test_a_refresh_that_failed_another_way_keeps_its_wording():
    html = status("failed", None, region_id="refresh-run")
    assert "For the cause, look in" in html
    assert "changed while it was being downloaded" not in html


# The campaign wizard's Load ParishSoft data (#1404 PR 5).


def load_region(load, notice, **values):
    """Load ParishSoft data's status region for a run in ``load``."""
    from parishkit.stewardship.accounts import campaign_wizard

    return render_to_string(
        "stewardship/campaign-load-status.html",
        {
            "load": load,
            "load_task": RUN,
            "stages": campaign_wizard.load_stages(load, "fetching"),
            "progress": ("fetching", 0, 0),
            "notice": notice,
            "polled": True,
        }
        | values,
    )


def shown(html, attribute):
    """The visible element carrying ``attribute``, without the ghosts."""
    return re.search(rf"<p [^>]*{attribute}[^>]*>(.*?)</p>", html, re.S).group(1)


def test_the_load_waiting_after_changed_data_says_why_and_attempt_n_of_m():
    """The summary adds the cause and the reserved count line says the next
    attempt and its time, which takes the focus; the announcement says both."""
    html = load_region("loading", RETRYING)
    assert shown(html, "data-campaign-load-summary") == (
        f"<strong>Loading the campaign's ParishSoft data…</strong> {CAUSE_TEXT}"
    )
    assert shown(html, "data-campaign-load-count") == (
        f"<span data-source-changed>{TRYING}</span>"
    )
    count = re.search(r'<p class="campaign-load-count"[^>]*>', html).group(0)
    assert "data-in-place-focus" in count
    summary = re.search(r'<p class="campaign-load-summary"[^>]*>', html).group(0)
    assert "data-in-place-focus" not in summary
    announce = re.search(r'data-live-announce="([^"]*)"', html).group(1)
    assert announce.endswith("Trying again (attempt 3 of 5).")


def test_the_load_failed_after_changed_data_says_why():
    """The summary names the cause, the attempts and what to do, then the
    link to the run."""
    html = load_region("failed", FAILED)
    summary = shown(html, "data-campaign-load-summary")
    assert summary.startswith(
        f"<strong>The campaign's ParishSoft data did not load.</strong> "
        f"{CAUSE_TEXT} All 5 attempts failed. Try again once nobody is editing "
        "ParishSoft, or wait for the next scheduled full refresh. <a href="
    )
    announce = re.search(r'data-live-announce="([^"]*)"', html).group(1)
    assert "All 5 attempts failed." in announce


@pytest.mark.parametrize("load", ["loading", "failed"])
def test_the_load_without_a_notice_keeps_its_wording(load):
    """Another failure's retry or failure shows no cause, only the reserve
    copies hold the changed-data words."""
    html = load_region(load, None)
    assert "changed while it was being downloaded" not in shown(
        html, "data-campaign-load-summary"
    )
    assert "Trying again" not in shown(html, "data-campaign-load-count")
    announce = re.search(r'data-live-announce="([^"]*)"', html).group(1)
    assert "changed while" not in announce


def test_every_state_reserves_the_changed_data_wordings():
    """Invisible copies of the longest forms sit in both slots in every state,
    so the line appearing never moves the boxes or the action row."""
    for load in ("offer", "loading", "failed", "empty", "loaded"):
        html = load_region(load, None)
        ghosts = re.findall(
            r'<span class="campaign-load-summary-ghost" aria-hidden="true">(.*?)'
            r"</span>(?=<span|</div>)",
            html,
            re.S,
        )
        assert any(
            CAUSE_TEXT in ghost and "All 5 attempts" in ghost for ghost in ghosts
        )
        assert any(
            ghost.startswith("Trying again (attempt 5 of 5) at") for ghost in ghosts
        )


def test_the_other_steps_failed_load_notice_says_why():
    """The stepper's notice on other steps names the cause instead of the
    generic line, and keeps it for another failure."""
    wizard = SimpleNamespace(load_task=RUN, load_notice=FAILED)
    html = render_to_string("stewardship/campaign-load-failed.html", {"wizard": wizard})
    assert CAUSE_TEXT in html and "All 5 attempts failed." in html
    assert "The last ParishSoft refresh did not finish." not in html
    wizard.load_notice = None
    html = render_to_string("stewardship/campaign-load-failed.html", {"wizard": wizard})
    assert "The last ParishSoft refresh did not finish." in html
    assert "changed while" not in html


# The ParishSoft refresh health notice (full-refresh-status.html).


def health(notice, **context):
    """The refresh health partial for a failed full refresh."""
    from parishkit.stewardship.source.refresh_status import FullRefreshStatus

    status_value = FullRefreshStatus(
        ENDED - timedelta(days=1),
        ENDED,
        False,
        failed_task_id=RUN,
        failed_notice=notice,
    )
    return render_to_string(
        "stewardship/full-refresh-status.html",
        {"status": status_value, "can_view_task": True} | context,
    )


def test_the_refresh_health_notice_names_the_cause():
    """After "did not finish", in the full notice and the shortened line."""
    html = health(FAILED)
    assert re.search(rf"did not finish\. {re.escape(CAUSE_TEXT)} <a href=", html)
    listed = health(FAILED, failed_listed=True)
    assert f"<p>{CAUSE_TEXT} Changes made in ParishSoft" in listed
    plain = health(None)
    assert "did not finish. <a href=" in plain and "changed while" not in plain


# A refresh refused because some counts fell too far (#4451).

REFUSED = "refused because some counts fell too far."
PANEL = (
    '<a href="/admin/system/health/#health-source">ParishSoft refresh on System '
    "health</a>."
)


@pytest.mark.parametrize(
    ("refused", "words"),
    [
        ("open", "The data loaded before stays in use."),
        ("newer", "A later full refresh was refused too,"),
        ("accepted", "The change has been accepted once,"),
        ("settled", "A full refresh has finished since,"),
    ],
)
@pytest.mark.parametrize(
    ("context", "tail"),
    [
        ({"region_id": "refresh-run"}, "Open this refresh"),
        ({}, "Its history is below."),
    ],
)
def test_a_refused_refresh_points_to_its_counts(context, tail, refused, words):
    """Its counts are on System health, not in System logs; once a full
    refresh has finished there is nothing to look up."""
    html = status("failed", None, refused=refused, **context)
    assert f"This refresh was {REFUSED} {words}" in html
    assert (PANEL in html) == (refused != "settled")
    assert tail in html
    assert "System logs" not in html


def test_the_health_notice_says_a_reload_was_refused():
    """In place of "did not finish"; a time for the changes is named only
    when the next full refresh can bring them."""
    from parishkit.stewardship.source.refresh_status import FullRefreshStatus

    def draw(refused, **context):
        """The notice of a refused reload with a next one scheduled."""
        value = FullRefreshStatus(
            ENDED - timedelta(days=1),
            ENDED,
            False,
            failed_task_id=RUN,
            next_full_at=ENDED + timedelta(days=1),
            failed_refused=refused,
        )
        return render_to_string(
            "stewardship/full-refresh-status.html",
            {"status": value, "can_view_task": True} | context,
        )

    html = draw("open")
    assert "The most recent full ParishSoft reload, at" in html
    assert f"was {REFUSED}" in html and PANEL in html
    assert "did not finish" not in html and "scheduled for" not in html
    accepted = draw("accepted")
    assert "accepted once" in accepted and "scheduled for" in accepted
    # System health shows the counts beside it, so it does not link itself.
    beside = draw("open", problems_listed=True)
    assert f"was {REFUSED}" in beside and PANEL not in beside
    listed = draw("open", problems_listed=True, failed_listed=True)
    assert "Changes made in ParishSoft" in listed and "scheduled for" not in listed


# Finishing setup's final load (#2201, #2506).


def test_the_final_load_waiting_after_changed_data_says_why_and_attempt_n_of_m():
    """Its step says the next attempt, not "Loading parish data." with the
    failed attempt's count, in a box reserved for it, and the line above the
    boxes the cause (#3420)."""
    from parishkit.stewardship.accounts.setup_finishing import finishing

    from .test_setup_finishing import status as finishing_status

    source = {
        "id": RUN,
        "state": "retry_wait",
        "phase": "fetching",
        "progress": None,
        "notice": RETRYING,
    }
    result = finishing(finishing_status(prepared=True, source=source))
    # The region's announcement names it (setup-finishing-status.html).
    assert result["load_notice"] == RETRYING
    rows = {row["key"]: row for row in result["steps"]}
    step = rows["source"]
    assert (step["state"], str(step["text"]), step["retry"]) == (
        "active",
        "",
        RETRYING,
    )
    assert [line["words"] for line in result["lines"] if line["shown"]] == [CAUSE]
    assert "progress" not in step
    assert any(form.get("retry") == SAMPLES["retrying"] for form in step["reserve"])
    html = render_to_string(
        "stewardship/setup-finishing-step.html", {"step": step, "ghost": False}
    )
    assert f"<p><span data-source-changed>{TRYING}</span></p>" in html


def final_failure(offered="limit", **facts):
    """What a final load that failed on a shifted read says happened, and what
    to do, with Load again ``offered``."""
    from parishkit.stewardship.accounts.setup_finishing import finishing

    from .test_setup_finishing import status as finishing_status
    from .test_setup_load_again import failed

    source = failed(offered, failure="shifted_scan", **facts)
    (step,) = finishing(finishing_status(prepared=True, source=source))["failures"]
    return str(step["explanation"]), str(step["advice"])


@pytest.mark.parametrize(
    ("shift", "first"),
    [
        ("total_changed", "ParishSoft's data changed while it was being downloaded"),
        (None, "ParishSoft's data changed while it was being downloaded"),
        # A contact list cut short keeps its own words.
        ("contact_list_short", "Many Members' contact details were missing"),
    ],
)
def test_a_final_load_that_failed_after_changed_data_says_so(shift, first):
    """No longer "incomplete or unreadable" for this cause (#2911)."""
    what, advice = final_failure(failure_shift=shift, failure_attempts=6)
    assert what.startswith(first) and "incomplete" not in what + advice
    assert ("All 6 attempts failed" in advice) == (shift != "contact_list_short")


@pytest.mark.parametrize(
    ("attempts", "words"),
    [
        (6, "All 6 attempts failed; this happens"),
        (5, "All 5 attempts failed; this happens"),
        (1, "This happens"),
        (None, "This happens"),
        ("5", "This happens"),
    ],
)
def test_a_final_load_says_the_logged_number_of_failed_attempts(attempts, words):
    """The count is the failed attempt its log entry recorded, as its
    Background task says, never a fixed limit: held claims count too."""
    what, advice = final_failure(failure_attempts=attempts)
    assert what == str(CAUSE) and advice.startswith(words)


def test_the_final_loads_failure_read_takes_the_logged_attempt(log):
    """``_last_failure`` hands the entry's attempt to the step's words."""
    from parishkit.stewardship.accounts.setup_finalization_status import (
        _last_failure,
    )

    rows = log(entry(attempt=6, outcome="failed", shift="repeated_identity"))
    source = {"id": RUN, "state": "failed", "created_at": ENDED}
    assert _last_failure(source) == {
        "failure": "shifted_scan",
        "failure_status": None,
        "failure_shift": "repeated_identity",
        "failure_attempts": 6,
    }
    assert rows.filters["context__task_id"] == str(RUN)


# The Background task read (jobs.views._task_read).


@pytest.mark.parametrize(
    ("task_type", "read"),
    [("source_refresh", True), ("setup_finalize", True), ("report_export", False)],
)
def test_the_task_read_asks_for_the_notice_only_for_parishsoft_reads(
    monkeypatch, task_type, read
):
    """A ParishSoft read's notice replaces the general retry explanation."""
    from parishkit.stewardship.jobs import views

    task = {
        "id": str(RUN),
        "root_id": str(RUN),
        "type": task_type,
        "state": "retry_wait",
        "action": "retryable_failure",
        "attempt": 2,
        "progress": {"phase": "fetching", "current": 0, "total": 0},
        "created_at": ENDED.isoformat(),
        "updated_at": ENDED.isoformat(),
        "not_before": NEXT.isoformat(),
    }
    monkeypatch.setattr(
        views,
        "_read",
        lambda *_args, **_kwargs: SimpleNamespace(
            status_code=200, content=json.dumps({"task": task, "events": []})
        ),
    )
    asked = []
    monkeypatch.setattr(
        views, "settled_entry", lambda value: asked.append(value) or entry()
    )
    monkeypatch.setattr(
        views,
        "notice_from",
        lambda _task, context: RETRYING if context == entry() else None,
    )
    monkeypatch.setattr(views, "last_restart", lambda _task: RESTART)
    _, context = views._task_read(SimpleNamespace(), str(RUN))
    assert bool(asked) is read
    assert context["notice"] == (RETRYING if read else None)
    assert context["retry_text"] == (None if read else RETRY_REASONS[RESTART["action"]])


# The counted attempt of any other retrying ParishSoft read (#2916).

# A refresh's retryable failure on raw attempt 4 (claim fence 4).
RESTART = {
    "action": "retryable_failure",
    "version": 7,
    "created_at": ENDED,
    "attempt": 4,
    "fence": 4,
}


@pytest.mark.parametrize(
    ("task_type", "read"),
    [("source_refresh", True), ("setup_finalize", True), ("report_export", False)],
)
def test_the_task_read_counts_the_attempt_only_for_parishsoft_reads(
    monkeypatch, task_type, read
):
    """Without a notice, a ParishSoft read's attempt is counted from its
    newest restart and the one settled entry the notice already read;
    every other task keeps the task row's count."""
    from parishkit.stewardship.jobs import views

    task = task_row(task_type)
    monkeypatch.setattr(
        views,
        "_read",
        lambda *_args, **_kwargs: SimpleNamespace(
            status_code=200, content=json.dumps({"task": task, "events": []})
        ),
    )
    reads = []
    monkeypatch.setattr(
        views, "settled_entry", lambda value: reads.append(value) or provider_entry()
    )
    monkeypatch.setattr(views, "notice_from", lambda _task, _context: None)
    monkeypatch.setattr(views, "last_restart", lambda _task: RESTART)
    asked = []
    monkeypatch.setattr(
        views,
        "counted_retry",
        lambda value, restart, context: (
            asked.append((value["id"], restart, context)) or COUNTED
        ),
    )
    _, context = views._task_read(SimpleNamespace(), str(RUN))
    assert context["retry_text"] == RETRY_REASONS["retryable_failure"]
    assert len(reads) == (1 if read else 0)
    assert asked == ([(str(RUN), RESTART, provider_entry())] if read else [])
    assert context["counted"] == (COUNTED if read else None)


COUNTED = CountedAttempt(2, 5)


def task_row(task_type="source_refresh", state="retry_wait"):
    """A run as the Background task read gives it to ``_task_read``."""
    return {
        "id": str(RUN),
        "root_id": str(RUN),
        "type": task_type,
        "state": state,
        "action": "retryable_failure",
        "attempt": 4,
        "progress": {"phase": "fetching", "current": 0, "total": 0},
        "created_at": ENDED.isoformat(),
        "updated_at": ENDED.isoformat(),
        "not_before": NEXT.isoformat(),
    }


def pending(state="retry_wait", attempt=4, task_type="source_refresh"):
    """A pending run as ``counted_retry`` reads it."""
    return run(state, attempt=attempt, type=task_type)


def provider_entry(**values):
    """A provider failure's context as the worker logs it."""
    return {
        "failure": "provider_unreachable",
        "task_id": str(RUN),
        "version": RESTART["version"],
        "attempt": 2,
        "attempt_limit": MAX_AUTOMATIC_ATTEMPTS,
        "retry_seconds": 60,
        "outcome": "retry",
    } | values


def held_entry(**values):
    """A hold's context as the worker logs it: the raw count, no limit."""
    context = provider_entry(failure="source_held", attempt=4) | values
    del context["attempt_limit"]
    return context


@pytest.fixture
def claims(monkeypatch):
    """Answer the attempt-row counts with given numbers, keeping each ask."""
    from parishkit.stewardship.source import outcomes

    asked = []

    def answer(reached=None, counted=None):
        monkeypatch.setattr(
            outcomes,
            "reached_claims",
            lambda *args: asked.append(("reached", *args)) or reached,
        )
        monkeypatch.setattr(
            outcomes,
            "counted_claim",
            lambda *args: asked.append(("counted", *args)) or counted,
        )
        return asked

    return answer


def test_a_waiting_read_counts_the_page_entrys_attempt_of_its_limit(
    monkeypatch, claims
):
    """Waiting to retry: the settled entry's attempt and limit, not the task
    row's raw claim count, with no second read of the log."""
    monkeypatch.setattr(OperationalLog, "objects", None)
    asked = claims()
    assert counted_retry(pending(), RESTART, provider_entry()) == CountedAttempt(2, 5)
    assert asked == []


def test_a_running_read_reads_its_restarts_entry_for_the_next_attempt(log):
    """Claimed again since the failure: one read of the entry written with
    the restart (its run and version, around its time, newest first), and
    the next counted attempt."""
    rows = log(provider_entry())
    assert counted_retry(pending("running", attempt=5), RESTART) == CountedAttempt(3, 5)
    assert rows.filters["context__task_id"] == str(RUN)
    assert rows.filters["context__version"] == RESTART["version"]
    assert rows.filters["created_at__gte"] < ENDED < rows.filters["created_at__lte"]
    assert rows.order == NEWEST_FIRST


@pytest.mark.parametrize(
    ("reached", "state", "attempt", "counted"),
    [
        # Hold, hold, a counted failure, a hold: one claim reached so far.
        (1, "retry_wait", 4, CountedAttempt(1, 5)),
        (1, "running", 5, CountedAttempt(2, 5)),
        # Held before any read: none of the allowance used yet.
        (0, "retry_wait", 2, CountedAttempt(0, 5)),
        (0, "running", 3, CountedAttempt(1, 5)),
    ],
)
def test_a_hold_counts_the_claims_that_reached_parishsoft(
    log, claims, reached, state, attempt, counted
):
    """A hold's entry records the raw count and no limit: the page counts
    the run's claims that had reached ParishSoft by the held claim's fence,
    out of the refresh's allowance."""
    log(held_entry())
    asked = claims(reached=reached)
    restart = RESTART | {"attempt": attempt if state == "retry_wait" else attempt - 1}
    waiting = held_entry() if state == "retry_wait" else None
    assert counted_retry(pending(state, attempt), restart, waiting) == counted
    assert asked == [("reached", str(RUN), RESTART["fence"])]


@pytest.mark.parametrize("action", ["lease_expired", "recovery_retry"])
@pytest.mark.parametrize(
    ("state", "attempt", "counted"),
    [
        ("abandoned", 2, CountedAttempt(1, 5)),
        ("retry_wait", 2, CountedAttempt(1, 5)),
        ("running", 3, CountedAttempt(2, 5)),
    ],
)
def test_a_lost_worker_counts_as_recovery_does(
    monkeypatch, claims, action, state, attempt, counted
):
    """A lost worker's claim (raw attempt 2) is counted as recovery counts
    it: the claim before the expiry's fence; no log read."""
    monkeypatch.setattr(OperationalLog, "objects", None)
    asked = claims(counted=1)
    restart = RESTART | {"action": action, "attempt": 2, "fence": 3}
    assert counted_retry(pending(state, attempt), restart) == counted
    assert asked == [("counted", str(RUN), 2, 2)]


@pytest.mark.parametrize(
    ("restart", "attempt", "counted"),
    [
        (RESTART, 4, CountedAttempt(4, 5)),
        (RESTART | {"action": "lease_expired", "fence": 5}, 4, CountedAttempt(4, 5)),
        # Holds never fail the final load, so its count can pass the limit.
        (RESTART | {"attempt": 6}, 7, CountedAttempt(7, None)),
    ],
)
def test_the_final_load_counts_every_claim(
    monkeypatch, claims, restart, attempt, counted
):
    """Finishing setup's final load counts every claim, holds included, in
    its failures and recovery alike: the task row's count, of the limit,
    with no read at all."""
    monkeypatch.setattr(OperationalLog, "objects", None)
    asked = claims()
    task = pending("running", attempt, task_type="setup_finalize")
    assert counted_retry(task, restart) == counted
    assert asked == []


@pytest.mark.parametrize(
    ("restart", "state", "context"),
    [
        # Never restarted: the task row's count stays.
        (None, "retry_wait", provider_entry()),
        # No entry, another outcome, or no recorded attempt.
        (RESTART, "retry_wait", None),
        (RESTART, "retry_wait", provider_entry(outcome="failed")),
        (RESTART, "retry_wait", provider_entry(attempt=None)),
        (RESTART, "retry_wait", provider_entry(attempt=0)),
        (RESTART, "retry_wait", provider_entry(attempt="2")),
        (RESTART, "running", None),
        (RESTART | {"created_at": None}, "running", provider_entry()),
    ],
)
def test_without_a_logged_retry_the_page_keeps_the_raw_count(
    log, restart, state, context
):
    """None, so the page falls back to the task row's own attempt count."""
    log(context)
    waiting = context if state == "retry_wait" else None
    task = pending(state, 4 if state == "retry_wait" else 5)
    assert counted_retry(task, restart, waiting) is None


def test_a_limit_below_the_attempt_is_not_shown(log):
    """A limit the next attempt would exceed is dropped, never "6 of 5"."""
    log(provider_entry(attempt=5))
    assert counted_retry(pending("running", 5), RESTART) == CountedAttempt(6, None)


# A dangling reference (#2911): a ParishSoft record pointing to a Family,
# Member or Ministry that ParishSoft's own lists don't include. Not data
# changing, so its own words in every place the changed-data ones appear.

REFERENCE_RETRYING = ChangedNotice(
    True, attempt=3, limit=5, at="2026-12-09T17:32:00+00:00", reference=True
)
REFERENCE_FAILED = ChangedNotice(False, attempts=5, reference=True)
REFERENCE_TEXT = (
    "A ParishSoft record points to a Family, Member or Ministry that "
    "ParishSoft&#x27;s own lists don&#x27;t include, so this download was not used."
)
REFERENCE_ADVICE_TEXT = (
    "This can happen briefly if someone adds a record during the download. If "
    "it keeps happening, a record in ParishSoft needs correcting (System logs "
    "names it), then try again."
)
REFERENCE_FINAL_TEXT = (
    "This can happen briefly if someone adds a record during the download. If "
    "it keeps happening, a record in ParishSoft needs correcting (ask the "
    "operator: the service logs name it), then use Load again on the Finishing "
    "setup page."
)


def dangling(**values):
    """A dangling reference's failure context as the worker logs it."""
    return (
        entry(shift="dangling_reference", record_kind="contribution", record=48213)
        | values
    )


def test_a_dangling_reference_retry_says_what_points_where(log):
    """Its retry names its own cause, not "data changed", and the same next
    attempt and time; the spoken sentence too."""
    log(dangling())
    notice = changed_notice(run())
    assert notice == REFERENCE_RETRYING
    assert str(notice.cause) == str(REFERENCE_CAUSE)
    assert notice.spoken == f"{REFERENCE_CAUSE} Trying again (attempt 3 of 5)."
    assert "changed" not in notice.spoken


@pytest.mark.parametrize(
    ("task_type", "advice"),
    [("source_refresh", REFERENCE_ADVICE), ("setup_finalize", REFERENCE_FINAL_ADVICE)],
)
def test_a_dangling_reference_failure_says_it_may_need_a_record_corrected(
    log, task_type, advice
):
    """Once every attempt failed: passing if someone was adding a record, but
    if it keeps happening a record needs correcting, which System logs names
    (the service logs for the final load, before System logs opens); then
    try again, or for the final load, Load again."""
    log(dangling(attempt=5, outcome="failed"))
    notice = changed_notice(run("failed", type=task_type))
    assert notice.reference and notice.attempts == 5
    assert notice.final is (task_type == "setup_finalize")
    assert str(notice.advice) == str(advice)
    assert "If it keeps happening, a record in ParishSoft needs correcting" in str(
        notice.advice
    )
    assert notice.spoken == f"{REFERENCE_CAUSE} All 5 attempts failed."


def test_the_shared_words_render_a_dangling_reference():
    """The shared partial draws its cause and advice like the changed ones."""
    assert render_to_string(
        "stewardship/source-changed-notice.html", {"notice": REFERENCE_RETRYING}
    ) == (f"{REFERENCE_TEXT} {TRYING}")
    assert render_to_string(
        "stewardship/source-changed-notice.html", {"notice": REFERENCE_FAILED}
    ) == (f"{REFERENCE_TEXT} All 5 attempts failed. {REFERENCE_ADVICE_TEXT}")
    final = ChangedNotice(False, attempts=6, final=True, reference=True)
    assert render_to_string(
        "stewardship/source-changed-notice.html", {"notice": final}
    ) == (f"{REFERENCE_TEXT} All 6 attempts failed. {REFERENCE_FINAL_TEXT}")


def test_a_refresh_waiting_after_a_dangling_reference_says_so():
    """Background task: its cause on the notice line, the next attempt under
    the boxes, and its cause in the announcement."""
    html = status("retry_wait", REFERENCE_RETRYING)
    assert f"{WAITING}{REFERENCE_TEXT}</p></div></div>" in html
    assert f"<p data-refresh-queued>{TRYING}</p>" in html
    announce = re.search(r'data-live-announce="([^"]*)"', html).group(1)
    assert announce.endswith(f"{REFERENCE_TEXT} Trying again (attempt 3 of 5).")
    assert "changed while" not in html


@pytest.mark.parametrize(
    ("context", "lead", "tail"),
    [
        ({"region_id": "refresh-run"}, "This refresh failed.", "Open this refresh"),
        ({}, "This task failed.", "Its history is below."),
    ],
)
def test_a_refresh_that_failed_on_a_dangling_reference_says_so(context, lead, tail):
    """The refresh page and the task page: cause, attempts, then the advice
    that names System logs, then the usual pointer to it."""
    html = status("failed", REFERENCE_FAILED, **context)
    assert (
        f"{lead} {REFERENCE_TEXT} All 5 attempts failed. {REFERENCE_ADVICE_TEXT} {tail}"
    ) in html
    assert f" {logs_pointer()}</p>" in html
    assert "changed while" not in html


def test_a_final_load_task_that_failed_on_a_dangling_reference_says_so():
    """Its task page gives the final load's advice: the service logs, then
    Load again. It ends there, with no pointer to System logs, which setup
    keeps closed, after the advice to ask the operator."""
    task, _ = refresh_task("failed")
    task.type = "setup_finalize"
    html = render_to_string(
        "stewardship/background-task-status.html",
        {
            "task": task,
            "notice": ChangedNotice(False, attempts=6, final=True, reference=True),
        },
    )
    assert (
        f"This task failed. {REFERENCE_TEXT} All 6 attempts failed. "
        f"{REFERENCE_FINAL_TEXT} Its history is below.</p>"
    ) in html
    assert "System logs" not in html and logs_pointer() not in html


def test_the_load_waiting_after_a_dangling_reference_says_so():
    """Load ParishSoft data: its cause on the summary, the next attempt on the
    reserved count line."""
    html = load_region("loading", REFERENCE_RETRYING)
    assert shown(html, "data-campaign-load-summary") == (
        f"<strong>Loading the campaign's ParishSoft data…</strong> {REFERENCE_TEXT}"
    )
    assert shown(html, "data-campaign-load-count") == (
        f"<span data-source-changed>{TRYING}</span>"
    )


def test_the_load_failed_on_a_dangling_reference_says_so():
    """Its failed summary: cause, attempts, the advice, then the run's link."""
    html = load_region("failed", REFERENCE_FAILED)
    assert shown(html, "data-campaign-load-summary").startswith(
        f"<strong>The campaign's ParishSoft data did not load.</strong> "
        f"{REFERENCE_TEXT} All 5 attempts failed. {REFERENCE_ADVICE_TEXT} <a href="
    )


def test_every_state_reserves_the_dangling_reference_wordings():
    """Its longest forms have their own invisible copies in the summary slot,
    so it moves nothing either (no layout shift)."""
    for load in ("offer", "loading", "failed", "empty", "loaded"):
        ghosts = re.findall(
            r'<span class="campaign-load-summary-ghost" aria-hidden="true">(.*?)'
            r"</span>(?=<span|</div>)",
            load_region(load, None),
            re.S,
        )
        assert any(ghost.endswith(f"</strong> {REFERENCE_TEXT}") for ghost in ghosts)
        assert any(
            f"{REFERENCE_TEXT} All 5 attempts failed. {REFERENCE_ADVICE_TEXT}" in ghost
            for ghost in ghosts
        )
    assert SAMPLES["retrying_reference"].reference
    assert SAMPLES["failed_reference"].attempts == MAX_AUTOMATIC_ATTEMPTS


def test_the_other_steps_and_the_health_notice_name_a_dangling_reference():
    """The other Campaign setup steps' notice and the refresh health partial
    say its cause, not "data changed"."""
    wizard = SimpleNamespace(load_task=RUN, load_notice=REFERENCE_FAILED)
    html = render_to_string("stewardship/campaign-load-failed.html", {"wizard": wizard})
    assert f"{REFERENCE_TEXT} All 5 attempts failed. {REFERENCE_ADVICE_TEXT}" in html
    html = health(REFERENCE_FAILED)
    assert re.search(rf"did not finish\. {re.escape(REFERENCE_TEXT)} <a href=", html)
    listed = health(REFERENCE_FAILED, failed_listed=True)
    assert f"<p>{REFERENCE_TEXT} Changes made in ParishSoft" in listed


def test_the_final_load_waiting_after_a_dangling_reference_says_so():
    """Finishing setup: its step says the next attempt, and the line above
    the boxes the reference cause."""
    from parishkit.stewardship.accounts.setup_finishing import finishing

    from .test_setup_finishing import status as finishing_status

    source = {
        "id": RUN,
        "state": "retry_wait",
        "phase": "fetching",
        "progress": None,
        "notice": REFERENCE_RETRYING,
    }
    result = finishing(finishing_status(prepared=True, source=source))
    step = {row["key"]: row for row in result["steps"]}["source"]
    assert (step["state"], step["text"]) == ("active", "")
    assert any(form.get("retry") for form in step["reserve"])
    shown = [line["words"] for line in result["lines"] if line["shown"]]
    assert shown == [REFERENCE_CAUSE]
    html = render_to_string(
        "stewardship/setup-finishing-step.html", {"step": step, "ghost": False}
    )
    assert f"<p><span data-source-changed>{TRYING}</span></p>" in html


@pytest.mark.parametrize(
    ("attempts", "offered", "words"),
    [
        (
            6,
            "ready",
            "All 6 attempts failed. This can happen briefly if someone "
            "adds a record during the download. If it keeps happening, a record "
            "in ParishSoft needs correcting (ask the operator: the service logs "
            "name it). Load again to run",
        ),
        (
            None,
            "limit",
            "This can happen briefly if someone adds a record during "
            "the download. If it keeps happening, a record in ParishSoft needs "
            "correcting (ask the operator: the service logs name it). Cancel "
            "this setup",
        ),
    ],
)
def test_a_final_load_that_failed_on_a_dangling_reference_says_so(
    attempts, offered, words
):
    """Its failed step: the reference cause, the count, the service logs
    (System logs is closed during setup), then Load again or Cancel."""
    what, advice = final_failure(
        offered, failure_shift="dangling_reference", failure_attempts=attempts
    )
    assert what == str(REFERENCE_CAUSE)
    assert advice.startswith(words)
    assert "editing ParishSoft" not in advice and "changed while" not in what
