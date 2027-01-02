"""The Past runs page and a run's own page (#2214 task 10.1)."""

import re
from html import unescape

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from parishkit.sync.jobs import history
from parishkit.sync.jobs.models import Kind, Run, Step

from .planned_jobs import CALENDARS, CONTACTS, DOWNLOAD, GROUPS, ROSTERS
from .runs_states import COUNTS, MIB, PAT, REFUSED, ended, run_of
from .test_runs_page import loop, page, words  # noqa: F401

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("planned", "maintenance_flag"),
]
PAST = "/runs/past/"


@pytest.fixture
def past(signed_in):
    """The page, or its region, with these parameters, as text."""

    def read(region="", **asked):
        """Its markup, without the escapes."""
        headers = {"X-ParishKit-Inplace": "1", "X-ParishKit-Region": region}
        answer = signed_in.get(PAST, asked, headers=headers if region else {})
        assert answer.status_code == 200
        assert answer.get("X-ParishKit-Region", "") == region
        return unescape(answer.content.decode())

    return read


def numbers(html):
    """The runs that a page lists, by their numbers, in its order."""
    return [int(found) for found in re.findall(r'id="runs-past-(\d+)"', html)]


def rows(html):
    """What each row of a page says."""
    found = re.findall(r'<tr role="row">\s*<th class.*?</tr>', html, re.DOTALL)
    return [words(each) for each in found]


def address(html):
    """The address that runs.js writes: what it is a page of."""
    return re.search(r'data-runs-query="(.*?)"', html)[1]


def many(count, *steps):
    """This many runs that ended, each of ``steps``."""
    return [ended(*(steps or [(GROUPS, "succeeded", 9, {})])).pk for _ in range(count)]


def test_a_run_in_one_row(past):
    """When, which jobs were asked for, who asked, how it went, how long it
    took, what it changed in all its steps and the most memory of any."""
    ended(
        (DOWNLOAD, "succeeded", 74, {"peak_memory": 212 * MIB}),
        (GROUPS, "succeeded", 20, {"peak_memory": 90 * MIB, "counts": COUNTS}),
        (ROSTERS, "succeeded", 3, {"counts": {"added": 2, "updated": 1}}),
        actor=PAT,
    )
    (row,) = rows(past())
    assert "Google Groups sync, Ministry rosters" in row
    assert "ParishSoft download" not in row
    assert f"Run now by {PAT}" in row
    assert row.endswith("Succeeded 1 min 37 s 16 added, 3 removed, 1 updated 212 MB")


def test_the_words_above_the_list(signed_in):
    """A space stands between the sentence and the link behind it."""
    html = signed_in.get(PAST).content.decode()
    line = re.search(r'<p class="data-line">(.*?)</p>', html).group(1)
    words = re.sub(r"<[^>]*>", "", line)
    assert words.endswith("each job's last ones longer. Runs under way")


def test_what_went_wrong_first_is_said(past, page):  # noqa: F811
    """The download's failure, and not those skipped for it; the reason is
    escaped. One that never started says that."""
    ended((GROUPS, "failed", 4, {"reason": "<b>No</b> answer."}))
    page.enter("failed")
    ended((GROUPS, "cancelled", None, {"reason": "Pat did."}), started=False)
    shown = rows(past())
    assert "Cancelled Pat did. Did not start" in shown[0]
    assert f"Failed {REFUSED} 22 s" in shown[1]
    assert "&lt;b&gt;No&lt;/b&gt;" in page.raw(address=PAST)


def test_a_run_that_did_only_part_of_its_work_says_so(past):
    """It succeeded, and the jobs that it skipped are named, with the reason
    if it is one and the same."""
    no = {"reason": "Ministry rosters sync is paused."}
    other = {"reason": "It was due at 7:00 AM."}
    ended((GROUPS, "succeeded", 9, {}), (ROSTERS, "skipped", None, no))
    ended(
        (GROUPS, "succeeded", 9, {}),
        (ROSTERS, "skipped", None, no),
        (CONTACTS, "skipped", None, other),
    )
    # The download wasn't asked for: that it had nothing to do is no news.
    ended((DOWNLOAD, "skipped", None, no), (CALENDARS, "succeeded", 9, {}))
    ended(
        (CALENDARS, "succeeded", 9, {}),
        *((key, "skipped", None, no) for key in (GROUPS, ROSTERS, CONTACTS)),
    )
    three, none, two, one = rows(past())
    assert "Google Groups sync, Ministry rosters sync and Constant" in three
    assert f"Succeeded Ministry rosters sync was skipped: {no['reason']} 9 s" in one
    names = "Ministry rosters sync and Constant Contact sync"
    assert f"Succeeded {names} were skipped. 9 s" in two
    assert "skipped" not in none


def test_with_a_job_chosen_the_result_is_its_own(past):
    """In the filter and in the rows, which say how the run went if that is
    something else. The figures are its own too."""
    done = {"counts": COUNTS, "peak_memory": 212 * MIB}
    bad = (ROSTERS, "failed", 5, {"reason": "No.", "peak_memory": 90 * MIB})
    mixed = ended((GROUPS, "succeeded", 9, done), bad)
    lost = ended(
        (DOWNLOAD, "failed", 22, {"reason": REFUSED}),
        (GROUPS, "skipped", None, {"reason": "ParishSoft download failed."}),
    )
    (well,) = many(1)

    def found(**asked):
        """The runs of Google Groups with this result."""
        return numbers(past(job="google-groups.sync", **asked))

    assert found() == [well, lost.pk, mixed.pk]
    assert found(result="well") == [well, mixed.pk]
    assert found(result="skipped") == [lost.pk]
    assert found(result="badly") == []
    assert numbers(past(result="badly")) == [lost.pk, mixed.pk]
    shown = rows(past(job="google-groups.sync"))
    assert "Succeeded 9 s" in shown[0]
    said = (
        "Skipped ParishSoft download failed. The run as a whole: failed Did not start"
    )
    assert said in shown[1]
    figures = "9 s 14 added, 3 removed 212 MB"
    assert f"Succeeded The run as a whole: failed {figures}" in shown[2]
    (theirs,) = rows(past(job="rosters.sync"))
    assert theirs.endswith("Failed No. 5 s 90 MB")
    assert "as a whole" not in past()


def test_only_runs_that_have_ended(past):
    """The others are on the Runs page, where they can be cancelled. Previews
    are listed as such."""
    done = many(1)
    run_of((GROUPS, "running", 0, {}))
    run = ended((GROUPS, "succeeded", 2, {}), actor=PAT)
    Run.objects.filter(pk=run.pk).update(kind=Kind.PREVIEW)
    html = past()
    assert numbers(html) == [run.pk, *done]
    assert f"Preview by {PAT}" in rows(html)[0]


def test_pages_hold_still_while_runs_end(past):
    """Older and Newer go on from a run's number. The address of a page shows
    the same runs later; the first page has none."""
    made = many(2 * history.PAGE + 10)[::-1]
    pages = [made[:50], made[50:100], made[100:]]
    first = past()
    assert numbers(first) == pages[0] and address(first) == ""
    assert 'id="history-newer" data-inplace-status="history-line" aria-dis' in first
    second = past("history", before=pages[0][-1])
    assert numbers(second) == pages[1]
    again = address(second)
    last = past("history", before=pages[1][-1])
    assert numbers(last) == pages[2]
    assert 'id="history-older" data-inplace-status="history-line" aria-dis' in last
    newer = past("history", after=pages[2][0])
    assert numbers(newer) == pages[1] and address(newer) == again
    many(3)
    assert numbers(past(**dict([again.split("=")]))) == pages[1]
    # Fewer than a page are newer: it is the first page, filled.
    assert len(numbers(past("history", after=pages[0][10]))) == history.PAGE


def test_the_filters(past):
    """By a job, asked for or not, and by how it went; both together stay as
    the pages are turned. What makes no sense is passed over."""
    failed = (GROUPS, "failed", 4, {"reason": "No."})
    groups = many(51, (DOWNLOAD, "succeeded", 3, {}), failed)
    rosters = many(1, (DOWNLOAD, "succeeded", 3, {}), (ROSTERS, "succeeded", 3, {}))
    stalled = many(1, (ROSTERS, "stalled", 3, {"reason": "No."}))
    assert numbers(past(job="rosters.sync")) == stalled + rosters
    assert numbers(past(result="well")) == rosters
    assert numbers(past(job="rosters.sync", result="badly")) == stalled
    assert len(numbers(past(job="parishsoft.sync"))) == history.PAGE
    html = past("history", job="google-groups.sync", result="badly")
    assert numbers(html) == groups[:0:-1]
    assert address(html) == "job=google-groups.sync&result=badly"
    assert html.count('name="job" value="google-groups.sync"') == 2
    older = past("history", job="google-groups.sync", before=groups[1])
    assert numbers(older) == groups[:1]
    whole = past(job="google-groups.sync", result="badly")
    assert '<option value="google-groups.sync" selected>Google Groups sync' in whole
    assert '<option value="badly" selected>Went badly' in whole
    for odd in ({"job": "no.job"}, {"result": "x"}, {"before": "x"}, {"after": "-1"}):
        found = past(**odd)
        assert len(numbers(found)) == history.PAGE and address(found) == ""


@pytest.mark.parametrize("asked", [{}, {"before": "9" * 30}, {"before": "1"}])
def test_none_to_show(past, asked):
    """Before any run, and when none matches."""
    assert "No runs yet" in past(**asked)
    many(1)
    assert "No run matches" in past(job=f"{CALENDARS.module}.{CALENDARS.job}")
    assert len(numbers(past(**asked))) == 1


def test_one_run(page):  # noqa: F811
    """Each step with its reason, and links to its part of the log."""
    run = page.enter("failed")
    html = page.read(address=f"/runs/{run.pk}/")
    shown = words(html)
    assert f"<h1>Run {run.pk}</h1>" in html
    titles = "Google Groups sync, Ministry rosters sync, Constant Contact sync"
    assert titles in shown
    assert f"ParishSoft download Failed Took 22 s {REFUSED}" in shown
    assert f"Google Groups sync Skipped ParishSoft download failed: {REFUSED}" in shown
    step = run.steps.get(position=1)
    assert f'href="/logs/?run={run.pk}&step={step.pk}&range=all"' in html
    # A step that never started logged nothing.
    assert html.count(f"?run={run.pk}&step=") == 1
    assert "Cancel run" not in shown


def test_who_cancelled_it(page):  # noqa: F811
    """A run that had not started says so."""
    run = ended((CONTACTS, "cancelled", None, {}), started=False, cancel_actor=PAT)
    shown = words(page.read(address=f"/runs/{run.pk}/"))
    assert "Did not start" in shown and f"Cancelled by {PAT}" in shown


def test_a_run_that_has_not_ended_is_on_the_runs_page(signed_in):
    """And one that doesn't exist is not found."""
    run = run_of((GROUPS, "running", 0, {}))
    answer = signed_in.get(f"/runs/{run.pk}/")
    assert (answer.status_code, answer["Location"]) == (302, "/runs/")
    assert signed_in.get(f"/runs/{run.pk + 1}/").status_code == 404


def test_a_year_of_runs_costs_no_more(signed_in):
    """As many queries, and none that reads every run or sorts them. Only the
    runs of one page, and of the filter's, are looked at."""

    def asked(**filters):
        """The queries of a page on runs and steps."""
        with CaptureQueriesContext(
            connection,
        ) as found:
            assert signed_in.get(PAST, filters).status_code == 200
        return [each["sql"] for each in found if "sync_jobs_" in each["sql"]]

    many(60)
    one = asked(before=40, job="google-groups.sync", result="well")
    now = timezone.now()
    runs = Run.objects.bulk_create(
        Run(
            kind="schedule",
            queued_at=now,
            started_at=now,
            ended_at=now,
            outcome="succeeded",
        )
        for _ in range(9000)
    )
    Step.objects.bulk_create(
        Step(
            run=run,
            position=1,
            module=GROUPS.module,
            job=GROUPS.job,
            asked=True,
            preview=False,
            state="succeeded",
            started_at=now,
            ended_at=now,
        )
        for run in runs
    )
    for filters in ({}, {"job": "google-groups.sync", "result": "well"}):
        year = asked(before=Run.objects.latest("pk").pk - 40, **filters)
        assert len(year) <= len(one) + 1
        for sql in year:
            if "LIMIT" in sql and "sync_jobs_run" in sql:
                with connection.cursor() as cursor:
                    cursor.execute("EXPLAIN QUERY PLAN " + sql)
                    plan = " / ".join(row[3] for row in cursor.fetchall())
                assert "TEMP B-TREE" not in plan, (sql, plan)
