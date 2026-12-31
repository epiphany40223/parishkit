"""A Family's Timeline: summary, lines, filters and page, without a database.

#477 built the page as the Family timeline; #1570 renamed it Timeline, made it
Production only and added sign-outs, session ends and the Kind and day filters.

The view's admission, read guard, Staff reduction and audit are covered
against PostgreSQL in ``database/test_timelines_postgresql.py``.
"""

import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from html import unescape
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from django.http import QueryDict
from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.accounts.assisted_entry import REASONS, Refusal
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.accounts.user_rows import PLEDGES_LABEL
from parishkit.stewardship.campaigns.configuration import REMINDER_WORKGROUP_NAME
from parishkit.stewardship.help import rendering
from parishkit.stewardship.reports.response_metrics import ResponseScope
from parishkit.stewardship.reports.timeline_views import (
    Identity,
    TimelineQuery,
    _full,
    lines_digest,
    open_form,
    page_context,
    parse_query,
    timeline_url,
)
from parishkit.stewardship.reports.timelines import (
    KINDS,
    TIMELINE_SORTING,
    Email,
    Engagement,
    Submitted,
    Timeline,
    email_name,
    events,
    mode_at,
    narrow,
    scope_sign_ins,
    scope_values,
    summary,
)
from parishkit.stewardship.web.dates import using

from .response_samples import START
from .timeline_samples import (
    CAMPAIGN,
    ENGAGEMENT,
    FAMILY,
    FIRST,
    IDENTITY,
    INVITATION,
    MINUTE,
    RECEIPT,
    REMINDER,
    SECOND,
    TIMELINE,
)


def test_emails_have_plain_names_and_outcomes():
    """Invitation, numbered reminders, receipt and test; outcomes in words."""
    assert email_name("initial") == "Invitation"
    assert email_name("reminder", 2) == "Reminder 2"
    assert email_name("reminder") == "Reminder"
    assert email_name("receipt") == "Submission receipt"
    assert email_name("family_test") == "Test email with real Families"
    assert INVITATION.outcome == "Delivered"
    assert REMINDER.outcome == "Not sure it arrived"
    assert replace_state(REMINDER, "retry_wait").outcome == "Still sending"
    assert replace_state(REMINDER, "permanent_failure").outcome == "Failed"
    assert replace_state(REMINDER, "mystery").outcome == "Unknown status"
    # Still on its way: dated by when it was planned.
    assert REMINDER.at == REMINDER.created_at
    assert RECEIPT.at == RECEIPT.finished_at


def replace_state(email, state):
    """``email`` in another outbox state."""
    return Email(email.id, email.purpose, email.name, state, email.created_at)


def test_summary_counts_submissions_and_names_the_last_email():
    """Submitted or not and when, and the email sent last."""
    shown = summary([RECEIPT, INVITATION, REMINDER], [FIRST, SECOND])
    assert (shown.count, shown.first_at, shown.last_at) == (2, FIRST.at, SECOND.at)
    assert shown.last_email == RECEIPT
    # A cancelled email was never sent, so the one before it is the last.
    cancelled = replace_state(RECEIPT, "cancelled")
    assert summary([INVITATION, cancelled], []).last_email == INVITATION
    assert summary([cancelled], []).last_email is None
    empty = summary([], [])
    assert (empty.count, empty.first_at, empty.last_email) == (0, None, None)


def test_sign_ins_are_attributed_to_the_mode_in_force():
    """A sign-in counts in the mode the system was in when it happened."""
    live = START + 10 * MINUTE
    transitions = [(live, "testing", "production")]
    before, at, after = live - MINUTE, live, live + MINUTE
    assert mode_at(transitions, before, "production") == "testing"
    # A transition at the very instant counts as made.
    assert mode_at(transitions, at, "production") == "production"
    assert mode_at([], before, "testing") == "testing"
    instants = [before, at, after]
    assert scope_sign_ins(
        instants, transitions, "production", "production", (None, None)
    ) == [at, after]
    # Testing keeps only the rehearsal epoch's lifetime.
    assert (
        scope_sign_ins(
            instants, transitions, "production", "testing", (before + MINUTE / 2, None)
        )
        == []
    )
    assert scope_sign_ins(
        instants, transitions, "production", "testing", (before, live)
    ) == [before]
    # A return to Testing and a second activation.
    again = [*transitions, (after, "production", "testing")]
    assert mode_at(again, after + MINUTE, "testing") == "testing"


def test_events_read_oldest_first_with_email_links():
    """Every line in time order; equal instants keep the Family's own order."""
    lines = events(
        [INVITATION, REMINDER, RECEIPT],
        [FIRST, SECOND],
        skips=[(START + 5 * MINUTE, UUID(int=99))],
        sign_ins=[START + 20 * MINUTE],
        forms=[START + 20 * MINUTE],
        engagement=ENGAGEMENT,
    )
    assert [(str(line.what), str(line.detail)) for line in lines] == [
        ("Invitation", "Delivered"),
        ("Invitation not sent", "already responded"),
        ("Signed in", "or a mail scanner checked the link"),
        ("Opened the form", ""),
        ("Got past the first step", ""),
        ("Reached the furthest step so far", "Ministry stewardship"),
        ("Submitted a response", "No receipt: no email address"),
        ("Reminder 1", "Not sure it arrived"),
        ("Submitted a response", ""),
        ("Submission receipt", "Delivered"),
    ]
    assert [line.at for line in lines] == sorted(line.at for line in lines)
    assert [line.message_id for line in lines if line.message_id] == [
        INVITATION.id,
        REMINDER.id,
        RECEIPT.id,
    ]
    # A skip replaces its own occurrence's cancelled email, and only that one.
    planned = Email(
        UUID(int=4), "initial", "Invitation", "cancelled", START, START, UUID(int=40)
    )
    other = Email(
        UUID(int=5), "reminder", "Reminder 1", "cancelled", START, START, UUID(int=50)
    )
    shown = events([planned, other], [], skips=[(START + MINUTE, UUID(int=40))])
    assert [(str(line.what), line.message_id) for line in shown] == [
        ("Reminder 1", other.id),
        ("Invitation not sent", None),
    ]
    # A Reminder WorkGroup skip (#861) replaces its reminder's cancelled email.
    shown = events(
        [planned, other], [], workgroup_skips=[(START + MINUTE, UUID(int=50))]
    )
    assert [(str(line.what), str(line.detail)) for line in shown] == [
        ("Invitation", planned.outcome),
        ("Reminder not sent", f"in the ParishSoft {REMINDER_WORKGROUP_NAME}"),
    ]
    # Nothing recorded: no lines; no engagement record: no step lines.
    assert events([], []) == ()
    assert len(events([], [FIRST], engagement=Engagement())) == 1


def test_scope_values_name_one_family_in_one_mode():
    """Production reads live and production; Testing names its epoch."""
    production = scope_values(ResponseScope(CAMPAIGN.pk), FAMILY)
    assert production == {
        "campaign": CAMPAIGN.pk,
        "family": FAMILY,
        "target": f"family:{FAMILY}",
        "epoch": None,
        "response_mode": "live",
        "mail_mode": "production",
    }
    epoch = uuid4()
    testing = scope_values(ResponseScope(CAMPAIGN.pk, "testing", epoch), FAMILY)
    assert (testing["epoch"], testing["response_mode"], testing["mail_mode"]) == (
        epoch,
        "test",
        "testing",
    )


def test_the_url_carries_only_closed_choices():
    """No name, DUID or code: the opaque record id, the filters and the sort."""
    path = reverse("admin:timeline", args=[FAMILY])
    assert path == f"/admin/reports/families/{FAMILY}/"
    assert timeline_url(FAMILY) == path
    # The default order (newest first) is left out; the other one is kept.
    assert timeline_url(FAMILY, sort="-when") == path
    assert timeline_url(FAMILY, "when") == path + "?sort=when"
    assert parse_query(QueryDict("")) == (TimelineQuery(), {})
    assert parse_query(
        QueryDict(
            "kind=emails&start=2054-10-01&end=2054-10-02&zone=America/New_York"
            "&sort=when&size=all"
        )
    ) == (
        TimelineQuery("emails", "2054-10-01", "2054-10-02", "America/New_York"),
        {"sort": "when", "size": "all"},
    )
    # The hub's tab is the tab component's own (#1678): any key is accepted
    # here, and an unknown one shows the first tab.
    assert parse_query(QueryDict("tab=family&kind=emails"))[0] == TimelineQuery(
        "emails"
    )
    assert parse_query(QueryDict("tab=nonsense")) == (TimelineQuery(), {})
    # Without a day the zone is dropped, so it never stays in the links.
    assert parse_query(QueryDict("zone=America/New_York"))[0] == TimelineQuery()
    for invalid in (
        # Production only since #1570: any mode is an unknown filter.
        "mode=production",
        "mode=testing",
        "kind=everything",
        "kind=all&kind=emails",
        "start=2054-10-1&zone=UTC",
        "start=20541001&zone=UTC",
        "start=2054-W40-1&zone=UTC",
        "start=1999-12-31&zone=UTC",
        "start=2054-10-02&end=2054-10-01&zone=UTC",
        # A day needs the browser's zone from the IANA catalog.
        "start=2054-10-01",
        "start=2054-10-01&zone=Mars/Olympus",
        "name=Adams",
        "sort=what",
        "size=25",
        "page=2",
        "tab=timeline&tab=family",
    ):
        with pytest.raises(ValueError):
            parse_query(QueryDict(invalid))


def test_days_are_browser_local_and_through_is_inclusive():
    """From and Through are whole days in the browser's zone, as UTC bounds.

    The day clocks fall back (November 1, 2054 in New York) is 25 hours long,
    so its Through bound is the next local midnight, not 24 hours later.
    """
    query = TimelineQuery("all", "2054-11-01", "2054-11-01", "America/New_York")
    assert query.bounds == (
        datetime(2054, 11, 1, 4, 0, tzinfo=UTC),
        datetime(2054, 11, 2, 5, 0, tzinfo=UTC),
    )
    assert TimelineQuery().bounds == (None, None)
    only_from = TimelineQuery("all", "2054-11-07", "", "UTC")
    assert only_from.bounds == (datetime(2054, 11, 7, tzinfo=UTC), None)
    assert TimelineQuery().carry == [] and not TimelineQuery().applied
    assert query.carry == [
        ("start", "2054-11-01"),
        ("end", "2054-11-01"),
        ("zone", "America/New_York"),
    ]
    assert TimelineQuery("sessions").carry == [("kind", "sessions")]


def test_open_form_needs_a_code():
    """Open form is offered only when the Family has a code, in either mode
    (the hand-off works in Testing too, #205)."""
    assert open_form(IDENTITY) == (True, None)
    assert open_form(Identity(1234)) == (False, Refusal("no_code"))


def test_open_form_needs_the_current_campaign_and_an_eligible_family():
    """The hand-off's other refusals are known on the page too (#1331)."""
    assert open_form(IDENTITY, current=False) == (False, Refusal("not_current"))
    assert open_form(IDENTITY, eligible=False) == (False, Refusal("not_eligible"))
    assert Identity(1, reach="provider_suppressed").reach_label.startswith("No:")
    assert Identity(1, email_deliverable=True, reach="?").reach_label == "Yes"


NOT_STARTED = Refusal("not_started", date(2027, 1, 5))


def test_open_form_gives_the_familys_reason_before_the_campaigns():
    """The campaign's refusal shows only when the Family has none of its own:
    the start date would not cure those (#3142)."""
    assert open_form(IDENTITY, campaign=NOT_STARTED) == (False, NOT_STARTED)
    for options, reason in (
        ({"identity": Identity(1234)}, "no_code"),
        ({"current": False}, "not_current"),
        ({"eligible": False}, "not_eligible"),
    ):
        given = {"identity": IDENTITY, "campaign": NOT_STARTED} | options
        assert open_form(**given) == (False, Refusal(reason)), reason


@pytest.mark.parametrize(
    "style, shown", [("us_long", "January 5, 2027"), ("eu_long", "5 January 2027")]
)
def test_the_start_date_reads_as_the_parish_writes_dates(style, shown):
    """The campaign's calendar date, in the parish's format, never an instant."""
    with using(style):
        assert NOT_STARTED.sentence == (
            f"Not available until the campaign starts on {shown}."
        )


def test_every_open_form_reason_has_words():
    """Each campaign reason has its sentence, and only the start names a date."""
    from parishkit.stewardship.campaigns.lifecycle import StaffEntryRefusal

    # The Testing rehearsal's wait is the campaign's too (#3154).
    assert set(REASONS) == {
        "no_code",
        "not_eligible",
        "no_rehearsal",
        *StaffEntryRefusal,
    }
    for reason, words in REASONS.items():
        assert str(words).startswith("Not available") and str(words).endswith(".")
        assert ("%(" in str(words)) == (reason == "not_started")


def render(timeline, *, full=True, identity=IDENTITY, **options):
    """The page as the view renders it; codes and Mail message links are
    shown unless told otherwise (the Administrator's page)."""
    options.setdefault("show_codes", True)
    options.setdefault("mail_links", True)
    with using("us_long"):
        context = page_context(
            CAMPAIGN,
            FAMILY,
            identity,
            timeline,
            START + timedelta(days=1),
            full=full,
            **options,
        )
        return render_to_string("stewardship/timeline.html", context)


def test_administrator_page_shows_summary_and_timeline():
    """Data first; the timeline links each email to its Mail message page."""
    page = render(TIMELINE)
    assert "<title>" not in page or "Adams" not in page.split("</title>")[0]
    # The heading names the Family alone, above the hub's tabs (#1678); the
    # old page name is gone (#1570).
    assert '<h1><span translate="no">Adams, Ann</span></h1>' in page
    assert "Family timeline" not in page
    # The header strip's Last portal action: the newest submission. On the
    # converted page (#2761) the strip's two lines are the heading's data
    # line, the campaign's name and Counted at on the second.
    assert (
        '<p class="data-line">Family DUID 1234 · Envelope number 101 · Last '
        f'portal action: Submitted a response, <time datetime="{SECOND.at.isoformat()}"'
    ) in page
    # With a Registration date (#3306), after the envelope number.
    assert "Registration date" not in page
    dated = render(TIMELINE, identity=replace(IDENTITY, registered=date(2001, 5, 6)))
    assert "Envelope number 101 · Registration date May 6, 2001 · Last portal" in dated
    # The street leads the line, so the page with the code tells two Families of
    # one name apart (#4378).
    housed = render(TIMELINE, identity=replace(IDENTITY, street="9 <Elm> St"))
    assert (
        '<p class="data-line"><span class="family-street" translate="no">'
        "9 &lt;Elm&gt; St</span> · Family DUID 1234 · "
    ) in housed
    assert "family-street" not in page
    strip = page.split('<p class="data-line">')[1].split("</p>")[0]
    assert "</time><br>" in strip and " · Counted at <time " in strip.split("<br>")[1]
    # One shared table region: the filter bar and the When heading both
    # refresh it in place. No Production / Testing control is drawn.
    assert '<div id="table" data-table-region data-reread-seen="' in page
    assert "mode-testing" not in page and "Testing rehearsal</a>" not in page
    assert (
        '<form id="table-filters" data-table-sync method="get" '
        f'action="/admin/reports/families/{FAMILY}/#table" '
        'class="filter-bar timeline-filters"'
    ) in page
    assert '<input type="hidden" name="size" value="all">' in page
    assert '<input type="hidden" name="sort" value="-when">' in page
    for kind in ("all", "form", "emails", "sessions", "reviews"):
        assert f'<option value="{kind}"' in page
    assert '<option value="all" selected>All</option>' in page
    assert 'name="mode"' not in page
    # When is a sort heading, newest first by default; choosing it reverses.
    assert 'aria-sort="descending" data-sort-column="when"' in page
    assert 'href="?size=all&amp;sort=when#table"' in page
    assert "oldest first" not in page
    assert "Yes, <time" in page and "2 times; most recently" in page
    assert "Submission receipt, <time" in page and "<strong>Delivered</strong>" in page
    assert "<code>ABCD-EFGH</code>" in page
    # Open form posts its hand-off (#529); the code is in no URL.
    assert (
        f'action="/admin/reports/families/{FAMILY}/open-form/"'
        ' autocomplete="off" target="_blank" rel="noopener"'
        " data-open-form data-submit-repeatable>"
    ) in page
    assert "#code=" not in page
    # The directory's notice is not repeated here (Administrator, #590).
    assert "signs this browser in" not in page and "data-open-form-notice" not in page
    assert "Campaign email can reach this Family" in page
    assert "Ministry stewardship, <time" in page
    assert f'<a href="/admin/mail/sent/{INVITATION.id}/">Invitation</a>' in page
    assert page.count("<tbody>") == 1 and page.count("<tr>") == 1 + len(TIMELINE.events)
    # Newest first: the receipt (the latest event) leads, the invitation ends.
    rows = re.findall(r'<tr><td(?: class="nowrap")?><time datetime="([^"]+)"', page)
    assert rows == sorted(rows, reverse=True) and len(rows) == len(TIMELINE.events)
    assert page.index("Submission receipt</a>") < page.index(">Invitation</a>")
    # Every time is a browser-local instant, never labelled UTC.
    assert page.count("<time ") == page.count("data-local-instant")
    assert " UTC" not in page
    # No inline script or style under the CSP.
    assert not re.search(r"<script(?![^>]*\bsrc=)", page)
    assert " style=" not in page and "<style" not in page


def test_the_when_heading_reverses_the_order():
    """sort=when shows the oldest first, and the heading offers newest first."""
    page = render(TIMELINE, values={"sort": "when", "size": "all"})
    rows = re.findall(r'<tr><td(?: class="nowrap")?><time datetime="([^"]+)"', page)
    assert rows == sorted(rows)
    assert 'aria-sort="ascending" data-sort-column="when"' in page
    assert 'href="?size=all&amp;sort=-when#table"' in page
    # The filter bar keeps the chosen order.
    assert '<input type="hidden" name="sort" value="when">' in page


def test_the_filters_narrow_the_lines_and_the_heading_keeps_them():
    """Kind and days narrow the table only; the summary covers everything."""
    query = TimelineQuery("emails", "2026-10-03", "2026-10-03", "UTC")
    page = render(TIMELINE, query=query)
    rows = re.findall(r"<th scope=\"row\">(?:<a [^>]*>)?([^<]+)", page)
    assert rows == ["Submission receipt", "Reminder 1", "Invitation"]
    assert "2 times; most recently" in page
    assert '<option value="emails" selected>Emails</option>' in page
    assert 'name="start" value="2026-10-03"' in page
    # The When heading carries the filters back.
    assert (
        'href="?kind=emails&amp;start=2026-10-03&amp;end=2026-10-03&amp;zone=UTC'
        '&amp;size=all&amp;sort=when#table"'
    ) in page
    # Filtered out: the empty table says so and names the way back.
    page = render(TIMELINE, query=TimelineQuery("sessions"))
    assert "No lines match these filters." in page
    assert "Nothing recorded for this Family yet." not in page
    # A chosen kind keeps the days too: no email on a later day.
    page = render(TIMELINE, query=TimelineQuery("emails", "2099-01-01", "", "UTC"))
    assert "No lines match these filters." in page
    assert "Invitation" not in re.findall(r'<th scope="row">(.*?)</th>', page)


def test_the_reduced_view_keeps_the_summary_only():
    """Submitted, last email and code with Open form; nothing else.

    No role gets it since Staff see the full timeline (#1774); it stays for
    a role that may open the page without being Staff (``_full``).
    """
    reduced = Timeline(TIMELINE.summary)
    page = render(reduced, full=False)
    assert "Yes, <time" in page and "Submission receipt, <time" in page
    assert "<code>ABCD-EFGH</code>" in page and "data-open-form" in page
    for absent in (
        "data-table-region",
        "table-filters",
        "/admin/mail/sent/",
        "Timeline</h2>",
        "Campaign email can reach",
        "Furthest step",
        "Last seen",
    ):
        assert absent not in page, absent
    # The Last portal action, and the help that explains it, are for Staff
    # too (Administrator decision, 2026-10-18); since its About panel went
    # (#3196) the explanation is the timeline topic's.
    assert "Last portal action: None recorded" in page
    staff = Principal(uuid4(), frozenset({"staff"}))
    topic = " ".join(unescape(rendering.topic_html("timeline", staff)).split())
    assert "Last portal action is the Family's newest submission" in topic
    assert "Sign-ins and form opens don't count" in topic


# The export form's values as ``export_context`` gives them, without the
# database read that decides whether exports may be made now.
EXPORT = {
    "url": "/admin/reports/families/x/exports/",
    "request_key": UUID(int=5),
    "timezones": ["UTC"],
    "mutable": True,
}


def test_staff_see_the_full_timeline_and_export_without_mail_links():
    """Staff's view (#1774): every line, the filters and the engagement
    values, and the export form (#1799), but email lines unlinked (Staff
    cannot open Mail message pages)."""
    page = render(TIMELINE, mail_links=False, export=EXPORT)
    assert 'id="table-filters"' in page and "data-table-region" in page
    assert page.count("<tr>") == 1 + len(TIMELINE.events)
    assert '<th scope="row">Invitation</th>' in page
    assert "/admin/mail/sent/" not in page
    assert "Campaign email can reach this Family" in page
    assert "Export this timeline" in page
    assert 'action="/admin/reports/families/x/exports/"' in page
    assert '<option value="reviews">Reviews</option>' in page
    # The Administrator's page links each email; the timeline topic explains
    # the link, and the review lines, to both roles (#3196).
    page = render(TIMELINE)
    assert "/admin/mail/sent/" in page
    for roles in ({"staff"}, {"administrator"}):
        reader = Principal(uuid4(), frozenset(roles))
        topic = " ".join(unescape(rendering.topic_html("timeline", reader)).split())
        assert "An Administrator can open an email to see its delivery" in topic
        assert "A review line names the action" in topic


def test_full_view_and_export_follow_the_role():
    """Administrators and Staff see the full timeline and export it (#1799);
    any other role would get the reduced view and no export."""
    identity = UUID(int=1)
    administrator = Principal(identity, frozenset({"administrator", "staff"}))
    staff = Principal(identity, frozenset({"staff"}))
    leader = Principal(identity, frozenset({"ministry_leader"}), frozenset({9}))
    assert (_full(administrator), _full(staff), _full(leader)) == (True, True, False)


def test_review_lines_join_the_timeline_after_same_instant_steps():
    """Review lines (#1774) are Kind Reviews, sort with When, and a review
    at a Family step's instant is built after it."""
    at = SECOND.at
    lines = events(
        [],
        [SECOND],
        reviews=[
            (at, "Accepted", "Email address for Smith, Anne; by a@example.org"),
            (at - MINUTE, "Handled", "Additional information; by a@example.org"),
        ],
    )
    assert [(str(line.what), line.kind) for line in lines] == [
        ("Handled", "reviews"),
        ("Submitted a response", "form"),
        ("Accepted", "reviews"),
    ]
    assert [line.rank for line in lines] == [0, 1, 2]
    assert not any(line.portal for line in lines if line.kind == "reviews")
    assert [str(line.what) for line in narrow(lines, "reviews")] == [
        "Handled",
        "Accepted",
    ]
    page = render(Timeline(TIMELINE.summary, lines))
    assert '<th scope="row">Accepted</th><td>Email address for Smith, Anne; ' in page


def test_request_lines_follow_their_response_and_have_their_own_kind():
    """A request line (#2023) is Kind Census and Ministry requests, under
    All by default, built right after the response that asked for it (so
    before a session end at the same instant) and never a portal action."""
    at = SECOND.at
    asked = "Email address for Smith, Anne"
    lines = events(
        [],
        [SECOND],
        session_ends=[(at, "family_session_ended")],
        reviews=[(at, "Accepted", "Email address for Smith, Anne; by a@example.org")],
        requests=[(at, "Asked for a census change", asked)],
    )
    assert [(str(line.what), line.kind) for line in lines] == [
        ("Submitted a response", "form"),
        ("Asked for a census change", "requests"),
        ("Session ended", "sessions"),
        ("Accepted", "reviews"),
    ]
    assert KINDS["requests"] == "Census and Ministry requests"
    assert not any(line.portal for line in lines if line.kind == "requests")
    assert len(narrow(lines)) == 4
    assert [str(line.what) for line in narrow(lines, "requests")] == [
        "Asked for a census change"
    ]
    page = render(Timeline(TIMELINE.summary, lines))
    assert f'<th scope="row">Asked for a census change</th><td>{asked}</td>' in page
    assert '<option value="requests">Census and Ministry requests</option>' in page


def test_a_responses_request_lines_read_alike_in_both_directions():
    """One response's request lines happened together, so heads of household
    stay first newest first too (#3259); the response itself still reverses."""
    asked = [(SECOND.at, "Asked", name) for name in ("Head", "Wife", "Child")]
    later = SECOND.at + timedelta(days=1)
    lines = events([], [SECOND], requests=[*asked, (later, "Asked", "Again")])
    assert [line.rank for line in lines] == [0, 1, 1, 1, 4]

    def shown(token):
        """The lines' details in one sort direction."""
        return [line.detail for line in TIMELINE_SORTING.sort_rows(lines, token)]

    first = lines[0].detail
    assert shown("when") == [first, "Head", "Wife", "Child", "Again"]
    assert shown("-when") == ["Again", "Head", "Wife", "Child", first]


def test_open_form_is_unavailable_with_its_reason():
    """Without a code the button is disabled and says why, and so on."""
    page = render(TIMELINE, identity=Identity(1234, "Adams, Ann"))
    assert (
        '<button type="button" disabled aria-describedby="open-form-reason" '
        'class="btn btn-primary">Open form</button>'
    ) in page
    assert "data-open-form" not in page
    assert "Unavailable for this campaign" in page
    assert "this Family has no code for this campaign" in page
    page = render(TIMELINE, eligible=False)
    assert "data-open-form" not in page
    assert "this Family is no longer in this campaign" in page
    page = render(TIMELINE, current=False)
    assert "this is not the current campaign" in page
    page = render(TIMELINE, campaign_refusal=NOT_STARTED)
    assert (
        '<span id="open-form-reason" class="help">Not available until the campaign '
        "starts on January 5, 2027.</span>"
    ) in page
    assert "data-open-form" not in page and "<code>ABCD-EFGH</code>" in page


def test_the_refusal_page_names_a_reason_only_when_given_one():
    """The Admin side's Open form refusal (#3142): the Timeline's words, or
    the general ones, whose advice holds whatever the reason."""
    with using("us_long"):
        named = render_to_string(
            "stewardship/open-form-refused.html", {"refusal": NOT_STARTED}
        )
        plain = render_to_string(
            "stewardship/open-form-refused.html", {"refusal": None}
        )
    assert (
        "Not available until the campaign starts on January 5, 2027. Close this tab "
        "and reload the Admin portal."
    ) in named
    assert "cannot be opened now" not in named
    assert "cannot be opened now. Close this tab and reload the Admin portal." in plain
    assert "Not available" not in plain


def test_codes_are_left_out_for_roles_without_them():
    """No Family code permission: no code, no Open form, no reason, and one
    line that says who gets them and which box gives them (#4046)."""
    page = render(
        TIMELINE,
        show_codes=False,
        identity=Identity(1234, "Adams, Ann"),
        campaign_refusal=NOT_STARTED,
    )
    for absent in (
        "data-open-form",
        "/open-form/",
        "ABCD",
        "open-form-reason",
        "campaign starts",
        "Unavailable for this campaign",
    ):
        assert absent not in page, absent
    assert page.count("Open form") == 1
    assert (
        "<dt>Family code and Open form</dt>\n"
        '<dd class="help" data-codes-withheld>Offered only to people designated '
        "to see individual Family pledges. An Administrator gives this on Users, "
        f"with the box “{PLEDGES_LABEL}”.</dd>"
    ) in page
    # Those who have them, and a view without the full summary, read none.
    assert "data-codes-withheld" not in render(TIMELINE)
    assert "data-codes-withheld" not in render(TIMELINE, full=False, show_codes=False)
    assert "Yes, <time" in page


def test_empty_states_say_what_to_do():
    """No records yet; no Testing rehearsal; no name in ParishSoft."""
    page = render(Timeline(summary([], [])), identity=Identity(1234))
    assert "Not yet" in page and "None sent yet" in page
    assert "Nothing recorded for this Family yet." in page
    assert "No lines match" not in page
    # No name: the heading is the page's name alone, the badge leads the line.
    assert "<h1>Timeline</h1>" in page
    assert (
        'data-source-status="missing">Not in ParishSoft</span> · Family DUID 1234 ·'
        in page
    )
    assert "None recorded" in page and "Never" in page


def test_staff_entered_responses_are_marked_without_a_name():
    """Entered by Staff shows on the event, combined with no receipt (#529).

    The summary counts how many of the Family's responses Staff entered:
    "Entered by Staff" when all were, a count when only some
    were, and nothing when none was.
    """
    staffed = Submitted(FIRST.id, FIRST.at, no_receipt=True, by_staff=True)
    lines = events([], [staffed, SECOND])
    assert [str(line.detail) for line in lines] == [
        "Entered by Staff; No receipt: no email address",
        "",
    ]
    partial = summary([], [staffed, SECOND])
    assert (partial.count, partial.by_staff) == (2, 1)
    page = render(Timeline(partial, lines))
    assert "1 entered by Staff" in page
    whole = summary([], [staffed])
    page = render(Timeline(whole, events([], [staffed])))
    assert "· Entered by Staff" in page
    assert "1 entered by Staff" not in page
    assert "entered by Staff" not in render(TIMELINE).replace(
        "marked as entered by Staff", ""
    )


def test_a_late_response_is_marked_late():
    """#2294: a response at or after the campaign's end (only Open form can
    submit then) says so in its line's detail, after Entered by Staff."""
    late = Submitted(FIRST.id, FIRST.at, by_staff=True, late=True)
    lines = events([], [late, SECOND])
    assert [str(line.detail) for line in lines] == [
        "Entered by Staff; Late: after the campaign closed",
        "",
    ]


def test_a_staff_sign_in_reads_staff_opened_the_form():
    """An Open form sign-in is not a link the Family followed (#795)."""
    # Decided per sign-in, so two at the same instant are never confused.
    same = START + 20 * MINUTE
    lines = events([], [], sign_ins=[(same, True), (same, False)])
    assert [(str(line.what), str(line.detail)) for line in lines] == [
        ("Staff opened the form", "through Open form, signed in as the Family"),
        ("Signed in", "or a mail scanner checked the link"),
    ]
    # Never names who: the line carries no actor.
    page = render(Timeline(summary([], []), lines))
    assert "Staff opened the form" in page and "admin@" not in page


def test_sign_outs_and_session_ends_are_session_lines():
    """Signed out and Session ended follow the Family's steps at one instant."""
    same = START + 20 * MINUTE
    lines = events(
        [INVITATION],
        [],
        sign_ins=[same],
        forms=[same],
        session_ends=[(same, "family_logout"), (same + MINUTE, "family_session_ended")],
    )
    assert [(str(line.what), line.kind) for line in lines] == [
        ("Invitation", "emails"),
        ("Signed in", "sessions"),
        ("Opened the form", "form"),
        ("Signed out", "sessions"),
        ("Session ended", "sessions"),
    ]
    assert "ended by the system" in str(lines[-1].detail)


def test_a_session_replaced_by_a_new_sign_in_ends_before_it():
    """A new sign-in's revocation of the earlier session sorts before it."""
    # The login path revokes the earlier session in its own transaction, so
    # the end has the new sign-in's instant; it must not read as the new
    # session ending. An end at another instant keeps the generic wording.
    first, again = START + 20 * MINUTE, START + 30 * MINUTE
    lines = events(
        [],
        [],
        sign_ins=[first, again],
        session_ends=[(again, "family_session_ended"), (again, "family_logout")],
    )
    assert [(str(line.what), str(line.detail)) for line in lines] == [
        ("Signed in", "or a mail scanner checked the link"),
        ("Earlier session ended", "replaced by a new sign-in"),
        ("Signed in", "or a mail scanner checked the link"),
        ("Signed out", ""),
    ]
    assert {line.kind for line in lines} == {"sessions"}


def test_the_page_shows_a_replaced_session_ending_first_both_ways():
    """In both sort directions the replaced end reads as before the sign-in."""
    # Newest first lists the later line above, so the earlier session's end
    # must sit below the new sign-in there and above it oldest first. The
    # newest-first view is exactly the oldest-first one reversed, so the
    # sign-out at the same instant is listed above its sign-in too.
    first, again = START + 20 * MINUTE, START + 30 * MINUTE
    lines = events(
        [],
        [],
        sign_ins=[first, again],
        session_ends=[(again, "family_session_ended"), (again, "family_logout")],
    )
    timeline = Timeline(summary([], []), lines, None)

    def shown(sort):
        """The rendered "What happened" cells for one sort, in row order."""
        page = render(timeline, values={"sort": sort, "size": "all"})
        return re.findall(r'<th scope="row">(.*?)</th>', page)

    assert shown("when") == [
        "Signed in",
        "Earlier session ended",
        "Signed in",
        "Signed out",
    ]
    assert shown("-when") == [
        "Signed out",
        "Signed in",
        "Earlier session ended",
        "Signed in",
    ]


def test_narrow_keeps_one_kind_within_half_open_bounds():
    """``narrow`` keeps the kind and the [start, end) interval, in order."""
    lines = TIMELINE.events
    assert narrow(lines) == lines
    assert {line.kind for line in narrow(lines, "form")} == {"form"}
    assert [str(line.what) for line in narrow(lines, "emails")] == [
        "Invitation",
        "Reminder 1",
        "Submission receipt",
    ]
    assert narrow(lines, "sessions") == ()
    # The receipt finished at START + 91 minutes: an end bound there leaves
    # it out, a start bound there keeps only it.
    at = START + 91 * MINUTE
    assert RECEIPT.id not in {
        line.message_id for line in narrow(lines, "all", (None, at))
    }
    assert [line.message_id for line in narrow(lines, "all", (at, None))] == [
        RECEIPT.id
    ]
    # The bounds hold for a chosen kind too, not only for All.
    assert [line.message_id for line in narrow(lines, "emails", (at, None))] == [
        RECEIPT.id
    ]
    assert RECEIPT.id not in {
        line.message_id for line in narrow(lines, "emails", (None, at))
    }


def test_last_portal_action_ignores_what_an_email_reader_makes():
    """Only the Family's own steps count, never a sign-in or form open (#1678).

    A mail scanner fetching the personal link signs in and opens the form
    exactly as the Family would, so those lines (and the system's session
    end, every email and a response Staff entered) are never the Family's
    Last portal action, however late they are.
    """
    staffed = Submitted(UUID(int=12), START + 50 * MINUTE, by_staff=True)
    out = START + 40 * MINUTE
    later = START + 60 * MINUTE
    lines = events(
        [replace_state(REMINDER, "delivered")],
        [FIRST, staffed],
        sign_ins=[later, (later, True)],
        forms=[later],
        engagement=Engagement(START + 25 * MINUTE, "ministry", START + 28 * MINUTE),
        session_ends=[(out, "family_logout"), (later, "family_session_ended")],
    )
    action = Timeline(summary([], [FIRST, staffed]), lines).last_action
    assert (str(action.what), action.at) == ("Signed out", out)
    # Without the sign-out, the newest is the Family's own submission, then
    # its furthest step (built after the first step at a shared instant).
    lines = events([], [FIRST], sign_ins=[later], forms=[later])
    assert str(Timeline(summary([], [FIRST]), lines).last_action.what) == (
        "Submitted a response"
    )
    same = START + 25 * MINUTE
    lines = events([], [], engagement=Engagement(same, "census", same))
    assert str(Timeline(summary([], []), lines).last_action.what) == (
        "Reached the furthest step so far"
    )
    # The first step is reported as the form page loads, with nothing
    # chosen (a script-running mail scanner too): never an action.
    lines = events([], [], engagement=Engagement(None, "welcome", same))
    assert Timeline(summary([], []), lines).last_action is None
    # A Sign out in a session Staff opened through Open form is Staff's.
    lines = events(
        [],
        [FIRST],
        sign_ins=[(later, True)],
        session_ends=[(later + MINUTE, "family_logout", True)],
    )
    assert [str(line.what) for line in lines][-1] == "Signed out"
    assert str(Timeline(summary([], [FIRST]), lines).last_action.what) == (
        "Submitted a response"
    )
    # Nothing but a link fetch: none recorded.
    lines = events([INVITATION], [], sign_ins=[later], forms=[later])
    assert Timeline(summary([INVITATION], []), lines).last_action is None
    page = render(Timeline(summary([INVITATION], []), lines))
    assert "Last portal action: None recorded<br>" in page
    # The reduced view (no role today) reads none of these lines and
    # shows no value.
    assert Timeline(TIMELINE.summary).last_action is None


def test_hub_tabs_follow_the_campaign_modules():
    """Timeline, Family, the Members, Financial, then the last tab (#1678)."""
    from parishkit.stewardship.reports.hub_census import HubCensus, Subject
    from parishkit.stewardship.reports.timeline_views import hub_sections, hub_tabs

    assert hub_sections({"modules": ["census", "financial", "ministry"]}) == (
        "family",
        "members",
        "financial",
        "other",
    )
    # Every form asks whether the Family cannot attend Mass (#3895).
    assert hub_sections({"modules": ["financial"]}) == ("financial", "other")
    assert hub_sections({"modules": ["census"]}) == ("family", "members", "other")
    assert hub_sections({"modules": ["census"], "additional_information": True}) == (
        "family",
        "members",
        "other",
    )
    assert hub_sections({"modules": ["ministry"]}) == ("members", "other")
    # The Financial tab needs the Family pledges designation (#3018).
    assert hub_sections(
        {"modules": ["census", "financial", "ministry"]}, pledges=False
    ) == ("family", "members", "other")
    assert hub_sections({"modules": ["financial"]}, pledges=False) == ("other",)
    path = reverse("admin:timeline", args=[FAMILY])
    members = (Subject("member-1", "Adams, Ann"), Subject("member-2", "Adams, Bo"))
    census = HubCensus(Subject("family", "Family"), members)
    tabs = hub_tabs(path, {}, ("family", "members", "other"), census)
    assert [(tab.key, str(tab.label), str(tab.unavailable)) for tab in tabs.tabs] == [
        ("timeline", "Timeline", ""),
        ("family", "Family", ""),
        ("member-1", "Adams, Ann", ""),
        ("member-2", "Adams, Bo", ""),
        ("other", "Additional", ""),
    ]
    assert tabs.selected == "timeline" and tabs.tabs[0].href == path + "?tab=timeline"
    assert hub_tabs(path, {"tab": "member-2"}, ("members",), census).selected == (
        "member-2"
    )
    # Before any response the Family tab is still drawn, with no Member tabs.
    tabs = hub_tabs(path, {"tab": "family"}, ("family", "members"))
    assert [tab.key for tab in tabs.tabs] == ["timeline", "family"]
    assert tabs.selected == "family"
    # Without census, Member tabs are available too: their panels show
    # Ministry joins and leaves (slice 4). No hub tab is "Coming soon".
    ministry = HubCensus(members=members, census=False)
    tabs = hub_tabs(path, {"tab": "member-1"}, ("members", "financial"), ministry)
    assert [tab.unavailable for tab in tabs.tabs] == [""] * 4
    assert tabs.selected == "member-1" and tabs.tabs[3].key == "financial"
    # A tab that is not drawn, or an unknown one, opens the Timeline tab.
    for asked in ("member-1", "family", "nonsense"):
        assert hub_tabs(path, {"tab": asked}, ("other",)).selected == "timeline"


def test_the_page_is_a_hub_with_the_timeline_tab():
    """The header strip sits above the tabs; the Timeline panel holds the rest."""
    page = render(TIMELINE, sections=("financial", "other"))
    strip = page.index("Last portal action:")
    row = page.index('role="tablist" aria-label="Family information"')
    assert page.index("<h1>") < strip < row
    # The strip has no directory link: the Admin menu has it (2026-10-19).
    assert "Campaign Family directory</a>" not in page[strip:row]
    # The summary, the filter bar, the table region and the export are all
    # inside the Timeline's panel, which is the one drawn.
    panel = page.index('id="family-tabs-panel-timeline"')
    for part in ('id="summary-heading"', 'id="table-filters"', 'id="table"'):
        assert row < panel < page.index(part), part
    assert page.count("data-tab-loaded") == 1
    assert (
        f'href="/admin/reports/families/{FAMILY}/?tab=timeline'
        '#family-tabs-panel-timeline"'
    ) in page
    # Every tab is built: none is unavailable, and only the chosen one's
    # panel is drawn.
    assert 'aria-disabled="true"' not in page and "Coming soon" not in page
    for key in ("financial", "other"):
        assert f'id="family-tabs-panel-{key}"' in page, key
    for label in ("Financial stewardship", "Additional"):
        assert f">{label}</a>" in page, label
    # A campaign without any content tab: Timeline alone.
    page = render(TIMELINE)
    assert page.count('role="tab"') == 1
    # The reduced view (no role today) gets the tabs, the summary and the
    # Last portal action, from the portal lines alone.
    portal = tuple(line for line in TIMELINE.events if line.portal)
    page = render(
        Timeline(TIMELINE.summary, portal), full=False, sections=("financial",)
    )
    assert 'id="family-tabs-panel-timeline"' in page
    assert 'id="family-tabs-tab-financial"' in page
    assert (
        "Last portal action: "
        f'Submitted a response, <time datetime="{SECOND.at.isoformat()}"'
    ) in page
    assert 'id="table-filters"' not in page
    page = render(Timeline(TIMELINE.summary), full=False, sections=("financial",))
    assert "Last portal action: None recorded<br>" in page


def test_the_familys_users_link_their_timelines_when_given():
    """Administrators get People in this Family who are users (#1867);
    without any (or for Staff, who are given none) the field is left out."""
    users = [
        {"id": UUID(int=21), "display": "Adams, Ann", "role": "Staff"},
        {"id": UUID(int=22), "display": "bob@example.org", "role": "Administrator"},
    ]
    page = render(TIMELINE, family_users=users)
    assert "People in this Family who are users" in page
    assert (
        f'<a href="/admin/users/{UUID(int=21)}/timeline/">Adams, Ann</a> (Staff)'
        in (page)
    )
    assert f'href="/admin/users/{UUID(int=22)}/timeline/"' in page
    for absent in (render(TIMELINE), render(Timeline(TIMELINE.summary), full=False)):
        assert "People in this Family who are users" not in absent
        assert "/admin/users/" not in absent.split("<main")[1]


def test_the_table_updates_itself_with_a_digest_of_its_lines():
    """The Timeline panel carries the table's quiet 60-second re-read
    (#2197), held while the reader works in the panel, outside the table's
    region; the region names a digest of the lines it draws, which changes
    with any line, its words or its link, and with the empty sentence."""
    page = render(TIMELINE)
    reread = re.search(r"<a hidden [^>]*data-reread-every=[^>]*>", page).group(0)
    assert 'data-reread-every="60000"' in reread
    assert 'data-reread-hold="timeline-events"' in reread
    assert 'data-reread-hold-pointer="timeline-summary"' in reread
    assert '<section class="panel" id="timeline-summary"' in page
    assert f'href="{timeline_url(FAMILY)}#table"' in reread
    assert '<section class="panel" id="timeline-events"' in page
    region = page.split('<div id="table"')[1]
    assert reread not in region
    digest = re.search(r'data-reread-seen="([0-9a-f]{32})"', region).group(1)
    table = page_context(
        CAMPAIGN,
        FAMILY,
        IDENTITY,
        TIMELINE,
        START,
        full=True,
        mail_links=True,
    )
    assert table["table_digest"] == digest
    rows = table["table"]
    same = SimpleNamespace(rows=list(rows.rows))
    assert lines_digest(same, mail_links=True) == digest
    assert lines_digest(same, mail_links=False) != digest
    assert lines_digest(SimpleNamespace(rows=same.rows[1:]), mail_links=True) != digest
    worded = [replace(same.rows[0], detail="other"), *same.rows[1:]]
    assert lines_digest(SimpleNamespace(rows=worded), mail_links=True) != digest
    empty = SimpleNamespace(rows=[])
    assert lines_digest(empty) != lines_digest(empty, filtered_out=True)
    # The summary's fields a submission changes follow the read (#4447).
    for field in ("submitted", "last-email", "furthest", "last-seen"):
        assert page.count(f'<dd id="timeline-{field}" data-table-sync>') == 1, field
    # Only the full view has the table, its re-read and its digest.
    reduced = render(Timeline(TIMELINE.summary), full=False)
    assert "data-reread-every" not in reduced and "data-reread-seen" not in reduced
    assert lines_digest(None) == ""


def test_what_happened_keeps_its_words_whole_on_both_timelines():
    """The Family and user Timelines' tables are marked for the What
    happened column's minimum width (#2197; stewardship-reports.css, #2761,
    in the family's table; the classic sheet's .timeline-table went with
    the classic Admin base, #3076)."""
    page = render(TIMELINE)
    assert '<table class="table timeline-table">' in page
    assert '<th scope="col" class="timeline-what">What happened</th>' in page


def test_the_street_comes_from_the_loads_own_address_record(monkeypatch):
    """A load keeps a Family's address in a record of its own (#4378); without
    ``address`` it isn't read at all."""
    from parishkit.stewardship.reports import timeline_views
    from parishkit.stewardship.responses.source_inputs import primary_addresses
    from parishkit.stewardship.source.corpus import normalize_core

    from .source_samples import source

    corpus = normalize_core(source(), as_of=date(2026, 9, 1))
    reads = []

    def addresses(snapshot, duids):
        reads.append((snapshot, duids))
        return primary_addresses(snapshot, duids, corpus)

    monkeypatch.setattr(
        timeline_views.SourceCurrent,
        "objects",
        SimpleNamespace(
            values_list=lambda *names, **options: SimpleNamespace(first=lambda: "snap")
        ),
    )
    monkeypatch.setattr(timeline_views, "snapshot_family_facts", lambda *given: {})
    monkeypatch.setattr(timeline_views, "primary_addresses", addresses)

    def street(duid, **options):
        family = SimpleNamespace(
            family_duid=duid, email_deliverable=True, deliverability_reason=""
        )
        return timeline_views.read_identity(family, codes=False, **options).street

    assert street(1) == "" and reads == []
    assert street(1, address=True) == "1 Example Street"
    assert reads == [("snap", [1])]
    # A Family without an address record.
    assert street(999, address=True) == ""
