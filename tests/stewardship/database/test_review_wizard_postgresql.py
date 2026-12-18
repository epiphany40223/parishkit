"""Review one at a time over HTTP under the real web login (#2123).

The start page starts a run from a stream's own read, fixed as its
sequence; a run's pages move with Previous, Next and Finish posts; a new
start replaces the reader's earlier open runs, which nothing lists or
offers (R52 Part W); My review work's card leads to the wizard. The run
table's guard keeps a started run's sequence fixed.
"""

import re
from urllib.parse import parse_qs, urlsplit

import pytest
from django.db import IntegrityError, connection, transaction

from parishkit.stewardship.audit.models import AuditContext
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports import review_wizard
from parishkit.stewardship.reports.review_run_models import ReviewRun

from .task_logins import task_login
from .test_census_pipeline_review_postgresql import prepared
from .test_census_worklist_page_postgresql import staff_browser
from .test_information_followup_postgresql import search
from .test_report_workspace_postgresql import read

pytestmark = pytest.mark.django_db(transaction=True)

START = "/admin/reports/review/"
# The header's label and the start of its name (#3422): "Member:" or
# "Family:" in a span of its own, then the name's span.
MEMBER_LABEL = '<span class="review-wizard-label">Member:</span> '
FAMILY_LABEL = '<span class="review-wizard-label">Family:</span> '
NAME = '<span class="review-wizard-name">'


def start(browser, **fields):
    """Post the start page's Start with ``fields`` (Census changes, Basic)."""
    values = {"stream": "census", "mode": "basic", "sort": "name", "start": "1"}
    return search(browser, START, values | fields)


def location(response):
    """A redirect's address and its query."""
    parts = urlsplit(response["Location"])
    return parts.path, {key: value[0] for key, value in parse_qs(parts.query).items()}


def move(browser, url, came_from):
    """Previous or Next: post to the page it opens, naming the control used."""
    return search(browser, url, {"from": came_from})


def test_a_census_run_starts_moves_and_finishes(response_service, google):
    """Start fixes the Family page, then the Member's; Next and Previous move
    and keep focus on the control used; Finish opens My review work and the
    run is no longer open."""
    prepared(response_service)
    browser = staff_browser(google)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read(browser, START)
        assert response.status_code == 200
        page = body.decode()
        assert "<h1>Review one at a time</h1>" in page
        assert 'id="review-stream-census"' in page and "Unfinished reviews" not in page
        # Basic's help says what the stream's search matches.
        assert (
            '<p class="help" id="census-basic-search-help" data-review-search-help>'
            "Family name, a Member&#x27;s name, or the Family DUID. Leave blank "
            "for every waiting change.</p>"
        ) in page
        assert 'aria-describedby="census-basic-search-help"' in page
        response, _ = start(browser)
        assert response.status_code == 303
        path, query = location(response)
        assert path == f"{START}1/"
        run = ReviewRun.objects.get(pk=query["run"])
        assert run.stream == "census" and run.position == 1
        assert run.filters == {
            "mode": "basic",
            "stage": "waiting",
            "search_used": False,
        }
        # The Family page (its household changes) first, then Member 3's.
        assert [(s["kind"], s["key"]) for s in run.subjects] == [
            ("family", ""),
            ("member", "3"),
        ]
        assert len(run.subjects[0]["items"]) == 2 == len(run.subjects[1]["items"])
        # The start is audited as a view of Census changes, with its count.
        viewed = AuditContext.objects.filter(
            event__event_type="census_changes_viewed"
        ).values_list("context", flat=True)
        assert [context["count"] for context in viewed] == [4]
        response, body = read(browser, response["Location"])
        assert response.status_code == 200
        page = body.decode()
        assert "<title>Review one at a time: Census changes, Family 1 of 1" in page
        assert page.count("Family 1 of 1</p>") == 2
        # The trail names the stream and progress once, not the parent twice.
        # A converted page draws the family's breadcrumbs (#2756).
        crumbs = page.split('class="breadcrumb"')[1].split("</nav>")[0]
        assert crumbs.count("Review one at a time") == 1
        assert re.search(r'aria-current="page">Census changes, Family 1 of 1', page)
        # Page 1 has no Previous; Finish is in the middle; Next at the right.
        assert 'data-review-move="previous"' not in page
        assert page.count('data-review-move="next"') == 2
        assert page.count('data-review-move="finish"') == 2
        # No footer links (R52 Part W): the header's Family name opens the hub.
        assert "data-review-links" not in page and "Open Census changes" not in page
        assert "Open this Family" not in page
        # The header: the Family's line, and an empty second line.
        heading = re.search(r"data-review-heading>(.*?)</h1>", page, re.S)[1]
        assert heading.startswith(FAMILY_LABEL + NAME + "<a href=")
        assert "(DUID " in heading
        assert re.search(r"<p [^>]*data-review-family></p>", page)
        response, _ = move(browser, f"{START}2/?run={run.pk}", "next-bottom")
        assert response.status_code == 303
        assert response["Location"] == f"{START}2/?run={run.pk}&from=next-bottom"
        run.refresh_from_db()
        assert run.position == 2
        _, body = read(browser, response["Location"])
        page = body.decode()
        # A grouped stream's Member page names only the Family's place.
        assert page.count("Family 1 of 1</p>") == 2 and "Member 1 of" not in page
        # A Member page's heading is the Member, its Family the line under
        # it (#2397).
        heading = re.search(r"data-review-heading>(.*?)</h1>", page, re.S)[1]
        assert heading.startswith(MEMBER_LABEL + NAME + "<a href=")
        assert "?tab=" in heading
        assert "(DUID 3)" in heading
        family = re.search(r"data-review-family>(.*?)</p>", page, re.S)[1]
        assert family.startswith(FAMILY_LABEL + NAME + "<a href=")
        assert "(DUID " in family
        # The last page: Finish stays in the middle slot, Next's slot is
        # empty; focus is on Finish in the bottom row, where the move's Next
        # was.
        assert 'data-review-move="next"' not in page
        bottom = page.split('data-review-nav="bottom"')[1]
        assert re.search(
            r'data-nav-slot="action">.{0,400}?data-review-move="finish"[^>]*'
            r"data-review-focus",
            bottom,
            re.S,
        )
        assert '<span data-nav-slot="next"></span>' in bottom
        assert "data-review-focus" not in page.split('data-review-nav="bottom"')[0]
        response, _ = move(browser, f"{START}1/?run={run.pk}", "previous-top")
        _, body = read(browser, response["Location"])
        # Page 1 has no Previous to take focus.
        assert "data-review-focus" not in body.decode()
        # Back to page 2 in the browser (a GET records nothing), then Finish
        # there: it finishes from any page, last write wins.
        run.refresh_from_db()
        assert run.position == 1
        response, _ = search(browser, f"{START}2/?run={run.pk}", {"finish": "1"})
        assert response.status_code == 303 and response["Location"] == "/admin/"
        run.refresh_from_db()
        assert run.finished_at is not None and run.position == 2
        # A move on the finished run answers as a move does; its page then
        # says the run is not open.
        response, _ = move(browser, f"{START}1/?run={run.pk}", "next-top")
        assert response.status_code == 303
        assert response["Location"] == f"{START}1/?run={run.pk}"
        response, body = read(browser, f"{START}1/?run={run.pk}")
        assert response.status_code == 200
        assert b"This review is no longer open." in body
        # A finished run is not offered again.
        _, body = read(browser, START)
        assert b"Unfinished reviews" not in body


def test_a_new_start_replaces_the_earlier_open_runs(response_service, google):
    """Starting a run deletes the reader's earlier unfinished runs, whose
    pages then say they are no longer open; a refused start leaves them; a
    finished run keeps its row; the start page never lists runs (R52 Part W)."""
    prepared(response_service)
    browser = staff_browser(google)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        first = location(start(browser)[0])[1]["run"]
        second = location(start(browser, sort="newest")[0])[1]["run"]
        assert [str(pk) for pk in ReviewRun.objects.values_list("pk", flat=True)] == [
            second
        ]
        response, body = read(browser, f"{START}1/?run={first}")
        assert response.status_code == 200
        assert b"This review is no longer open." in body
        assert f'<a href="{START}">Start a review</a>'.encode() in body
        _, body = read(browser, START)
        assert b"Unfinished reviews" not in body and b"Discard" not in body
        # A refused start (nothing matches) starts nothing and keeps the run.
        assert b"Nothing matches" in start(browser, search="no such family")[1]
        assert ReviewRun.objects.filter(pk=second).exists()
        response, _ = search(browser, f"{START}1/?run={second}", {"finish": "1"})
        assert response.status_code == 303
        third = location(start(browser)[0])[1]["run"]
        assert set(map(str, ReviewRun.objects.values_list("pk", flat=True))) == {
            second,
            third,
        }
        # The old Discard post is no longer a start page field.
        assert search(browser, START, {"discard": third})[0].status_code == 400


def test_a_reader_never_sees_another_readers_run(response_service, google):
    """Another reader's run reads as no longer open, and their own start
    leaves it."""
    prepared(response_service)
    admin = staff_browser(google)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        run = location(start(admin)[0])[1]["run"]
    from .auth_builders import signed_in

    google[0].update(email="admin@example.org", sub="another-google-subject")
    other, _ = signed_in()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        _, body = read(other, f"{START}1/?run={run}")
        assert b"This review is no longer open." in body
        response, _ = search(other, f"{START}2/?run={run}", {"from": "next-top"})
        assert response.status_code == 303
        assert start(other)[0].status_code == 303
    assert ReviewRun.objects.get(pk=run).position == 1
    assert ReviewRun.objects.count() == 2


def test_start_refusals(response_service, google, monkeypatch):
    """Nothing to review says so; a malformed start is a 400; too many pages
    is refused in plain words; nothing is stored for any of them."""
    prepared(response_service)
    browser = staff_browser(google)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = start(browser, search="no such family")
        assert response.status_code == 200
        assert b"Nothing matches these filters." in body
        for fields in (
            {"mode": "expert"},
            {"sort": "random"},
            {"stream": "nope"},
            {"stage": "to_review"},
            {"mode": "advanced", "stage": "nope"},
            # The wizard offers no History (R52 Part W).
            {"mode": "advanced", "stage": "history"},
            {"route": "any"},
            # The review tables' retired start field (#2413).
            {"mode": "advanced", "table": "1"},
        ):
            assert start(browser, **fields)[0].status_code == 400, fields
        monkeypatch.setattr(review_wizard, "MAX_SUBJECTS", 1)
        response, body = start(browser)
        assert response.status_code == 400
        assert b"This selection has more than 5,000 pages." in body
        # Advanced at a Stage the table offers starts as the table reads.
        monkeypatch.setattr(review_wizard, "MAX_SUBJECTS", 5000)
        response, _ = start(browser, mode="advanced", stage="all", kind="contact")
        assert response.status_code == 303
        run = ReviewRun.objects.get()
        assert run.filters["stage"] == "all" and run.filters["kind"] == "contact"
        # A position outside the run is a 400; a GET of one too.
        assert search(browser, f"{START}9/?run={run.pk}", {})[0].status_code == 400
        assert read(browser, f"{START}9/?run={run.pk}")[0].status_code == 400
        assert read(browser, f"{START}1/?run=nope")[0].status_code == 400
        assert read(browser, f"{START}?stream=census")[0].status_code == 400


def test_the_run_guard_keeps_the_sequence_fixed(response_service, google):
    """Only the position (inside the run), finish and use time may change."""
    prepared(response_service)
    browser = staff_browser(google)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        run = ReviewRun.objects.get(pk=location(start(browser)[0])[1]["run"])
        for statement in (
            "UPDATE stewardship_review_run SET subjects='[]'::jsonb WHERE id=%s",
            "UPDATE stewardship_review_run SET stream='pledges' WHERE id=%s",
            "UPDATE stewardship_review_run SET position=9 WHERE id=%s",
            "UPDATE stewardship_review_run SET filters='{}'::jsonb WHERE id=%s",
        ):
            with (
                pytest.raises(IntegrityError),
                transaction.atomic(),
                connection.cursor() as cursor,
            ):
                cursor.execute(statement, [run.pk])
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE stewardship_review_run SET position=2, finished_at=now() "
                "WHERE id=%s",
                [run.pk],
            )
        with (
            pytest.raises(IntegrityError),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "UPDATE stewardship_review_run SET position=1 WHERE id=%s", [run.pk]
            )


def test_my_review_work_card_leads_to_the_wizard(response_service, google):
    """The pane's button opens the start page, with an unfinished run too
    (never a Continue, R52 Part W)."""
    prepared(response_service)
    browser = staff_browser(google)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response = browser.get("/admin/")
        page = response.content.decode()
        card = page.split("data-review-wizard-card")[1].split("</section>")[0]
        assert f'<a class="button btn btn-primary" href="{START}"' in card
        assert ">Review one at a time</a>" in card
        assert page.index("data-review-wizard-card") < page.index("data-review-stream=")
        assert start(browser)[0].status_code == 303
        page = browser.get("/admin/").content.decode()
        card = page.split("data-review-wizard-card")[1].split("</section>")[0]
        assert f'<a class="button btn btn-primary" href="{START}"' in card
        assert ">Review one at a time</a>" in card and "Continue" not in card
        # For Staff the menu lists My review work, then Review one at a
        # time, first in Review work (#2391).
        group = re.search(r'id="nav-review".*?</ul>', page, re.S).group(0)
        assert re.findall(r"<li><a [^>]*>([^<]*)</a>", group)[:2] == [
            "My review work",
            "Review one at a time",
        ]


def test_a_leader_reviews_only_the_ministries_they_lead(response_service, google):
    """A Ministry leader is offered Ministry requests alone, with no stream
    choice or stream line and the Sort under Advanced (#2397); a run lists
    only their Ministry's requests, one Member a page, and their pages draw
    no Timeline link. Staff get every request."""
    from parishkit.stewardship.workflows.models import MinistryRequest

    from .test_ministry_exports_postgresql import leader
    from .test_ministry_reports_postgresql import setup

    harness = setup(response_service)  # A join for Ministry 9, a leave for 4.
    browser, *_ = leader(harness, google)
    mine = MinistryRequest.objects.get(ministry_duid=9)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        _, body = read(browser, START)
        page = body.decode()
        assert '<input type="hidden" name="stream" value="ministry">' in page
        assert 'id="review-stream-census"' not in page
        assert page.count("data-review-filters=") == 1
        # One stream, so no "Stream:" line; the Sort is part of Advanced
        # (#2397). Its help is the topic's leader section, which the Help
        # control opens (#3196, batch 1), not an About panel.
        assert "Stream:" not in page
        assert (
            '<div class="field" data-show-when="mode=advanced">'
            '<label class="label" for="review-sort">'
        ) in page
        assert 'data-help-toggle="/admin/help/review-one-at-a-time/"' in page
        assert "about-page" not in page
        # A stream the leader's menu does not offer is refused.
        assert start(browser)[0].status_code == 400
        response, _ = start(browser, stream="ministry")
        assert response.status_code == 303
        run = ReviewRun.objects.get()
        assert [s["items"] for s in run.subjects] == [[str(mine.pk)]]
        assert run.subjects[0]["kind"] == mine.entity_kind
        _, body = read(browser, response["Location"])
        page = body.decode()
        assert "Ministry requests, Member 1 of 1" in page
        # A leader's header names the Family in plain text: no hub link.
        assert "/admin/reports/families/" not in page
        assert "Open Ministry requests" not in page
        # An Advanced start at Every stage stays within the Ministry they
        # lead too, and replaces the Basic run.
        response, _ = start(browser, stream="ministry", mode="advanced", stage="all")
        assert response.status_code == 303
        run = ReviewRun.objects.get()
        assert run.filters["stage"] == "all"
        assert [s["items"] for s in run.subjects] == [[str(mine.pk)]]


def test_a_search_is_never_stored(response_service, google):
    """A start with a search that matches stores only that a search was
    used, never its text."""
    prepared(response_service)
    browser = staff_browser(google)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, _ = start(browser, mode="advanced", stage="all", search="a")
        assert response.status_code == 303
    run = ReviewRun.objects.get()
    assert run.subjects
    assert run.filters["search_used"] is True and "search" not in run.filters
    assert "a" not in run.filters.values()


# The review tables besides Pledges, which needs pledges to draw and is
# checked in test_a_pledges_run.
REVIEW_TABLES = (
    "/admin/reports/census/",
    "/admin/reports/ministries/",
    "/admin/reports/information/",
    "/admin/reports/limitations/",
)


def no_wizard_entry(browser, table):
    """Assert ``table`` draws, with no way into the wizard (#2413)."""
    response, body = read(browser, table)
    assert response.status_code == 200, table
    assert b"one at a time</button>" not in body, table
    assert f'action="{START}"'.encode() not in body, table


def test_staff_review_every_ministry_request(response_service, google):
    """Staff's Ministry requests run lists every Ministry's requests. No
    review table draws a way into the wizard (#2413)."""
    from parishkit.stewardship.workflows.models import MinistryRequest

    from .test_ministry_exports_postgresql import leader
    from .test_ministry_reports_postgresql import setup

    harness = setup(response_service)
    staff, *_ = leader(harness, google, roles=("staff",))
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        _, body = read(staff, START)
        assert b'id="review-stream-ministry"' in body
        # Staff's Sort is below the filters in either mode (#2397).
        assert b'<div class="field"><label class="label" for="review-sort">' in body
        assert start(staff, stream="ministry")[0].status_code == 303
        for table in REVIEW_TABLES:
            no_wizard_entry(staff, table)
    found = ReviewRun.objects.get()
    assert sorted(item for s in found.subjects for item in s["items"]) == sorted(
        str(pk) for pk in MinistryRequest.objects.values_list("pk", flat=True)
    )


def test_information_and_limitations_runs(response_service, google):
    """Additional information has one Family page; Limitations has the
    Family page for the Family's own answer (Cannot attend Mass), then the
    Member's page for theirs."""
    from parishkit.stewardship.responses.models import AdditionalInformationItem

    from .response_builders import activate_response_service
    from .response_builders import start as started
    from .test_ministry_exports_postgresql import leader
    from .test_review_work_postgresql import submit

    harness = response_service
    started(harness)
    harness = activate_response_service(harness)
    submission = submit(harness)
    browser, *_ = leader(harness, google, roles=("staff",))
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        assert start(browser, stream="information")[0].status_code == 303
        information = ReviewRun.objects.get(stream="information")
        item = AdditionalInformationItem.objects.get(submission_id=submission.pk)
        assert information.subjects == [
            {
                "family": str(submission.family_id),
                "kind": "family",
                "key": "",
                "items": [str(item.pk)],
            }
        ]
        assert start(browser, stream="limitations")[0].status_code == 303
        limitations = ReviewRun.objects.get(stream="limitations")
        assert [(s["kind"], s["key"]) for s in limitations.subjects] == [
            ("family", ""),
            ("member", "3"),
        ]
        response, body = read(browser, f"{START}1/?run={limitations.pk}")
        assert response.status_code == 200
        assert b"Limitations, Family 1 of 1" in body


def test_a_pledges_run(response_service, google):
    """Pledges: one Family page per pledge waiting. Its table, like the
    others, has no way into the wizard (#2413)."""
    from .test_pledge_review_postgresql import pledged
    from .test_pledge_review_postgresql import staff_browser as pledge_staff

    harness, submission = pledged(response_service)
    browser, _ = pledge_staff(harness, google)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        no_wizard_entry(browser, "/admin/reports/financial/pledges/")
        assert start(browser, stream="pledges")[0].status_code == 303
    run = ReviewRun.objects.get()
    assert [(s["family"], s["kind"]) for s in run.subjects] == [
        (str(submission.family_id), "family")
    ]
    assert len(run.subjects[0]["items"]) == 1
