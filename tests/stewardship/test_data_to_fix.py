"""Data to fix in ParishSoft (#1011): sections, roles, states and wording.

Pure tests: which sections each role sees and that this matches each detail
page's own admission, what a section says when it cannot count, the page's
template for zero, counted and unavailable sections. Real reads, in a
browser and through ``pk-admin get`` (#2780 retired ``report
data-to-fix``), are in database/test_data_to_fix_postgresql.py.
"""

import json
import logging
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import admin_navigation, data_to_fix_views
from parishkit.stewardship.accounts.policy import Principal, allows

ADMIN = Principal(uuid4(), frozenset({"administrator", "staff", "ministry_leader"}))
STAFF = Principal(uuid4(), frozenset({"staff"}))
LEADER = Principal(uuid4(), frozenset({"ministry_leader"}), frozenset({4}))
ROLES = {"administrator": ADMIN, "staff": STAFF, "ministry_leader": LEADER}
ALL = [section.key for section in data_to_fix_views.SECTIONS]
CAMPAIGN = UUID("00000000-0000-4000-8000-000000001011")


def campaign(modules=("financial", "ministry", "census"), state="active"):
    """A current campaign as the menu reason checks read it."""
    return SimpleNamespace(
        pk=CAMPAIGN,
        state=state,
        active_configuration=SimpleNamespace(
            values={"modules": list(modules)}, name="Stewardship 2027"
        ),
    )


CONFIGURATION = SimpleNamespace(mode="production")


@pytest.fixture(autouse=True)
def _downloaded(monkeypatch):
    """ParishSoft data has been downloaded, unless a test says otherwise.

    The menu reads it from the database (``admin_context.menu_state``);
    these tests run without one.
    """
    from parishkit.stewardship.accounts import admin_context

    monkeypatch.setattr(admin_context, "parishsoft_downloaded", lambda: True)


def test_the_sections_run_in_the_decided_order():
    """Form cannot open, refused addresses, no mail can reach, census, roster."""
    assert ALL == [
        "form_cannot_open",
        "refused_addresses",
        "unreachable_families",
        "census_changes",
        "roster_changes",
    ]


@pytest.mark.parametrize(
    ("role", "keys"),
    [
        ("administrator", ALL),
        ("staff", ["unreachable_families", "census_changes", "roster_changes"]),
        ("ministry_leader", []),
    ],
)
def test_each_role_sees_the_sections_it_may_open(role, keys):
    """Staff see sections 3 to 5; a Ministry leader sees none."""
    principal = ROLES[role]
    shown = [section.key for section in data_to_fix_views.visible_sections(principal)]
    assert shown == keys
    # The menu entry is offered exactly when a section is.
    entry = next(e for e in admin_navigation.MENU if e.name == "parishsoft_fixes")
    assert allows(principal, entry.capability) == bool(keys)


def _detail_admissions():
    """Each section's detail page admission, as ``(key, module, call)``."""
    from parishkit.stewardship.accounts import source_form_views
    from parishkit.stewardship.jobs import delivery_views, task_retries
    from parishkit.stewardship.reports import census_change_views, directory_views

    return [
        ("form_cannot_open", source_form_views, source_form_views._principal),
        ("refused_addresses", task_retries, delivery_views._principal),
        ("unreachable_families", directory_views, directory_views._principal),
        ("census_changes", census_change_views, census_change_views._principal),
    ]


@pytest.mark.parametrize("role", sorted(ROLES))
def test_a_section_shows_exactly_when_its_page_admits(role, monkeypatch):
    """The capability each section checks is its detail page's own decision."""
    principal = ROLES[role]
    shown = {s.key for s in data_to_fix_views.visible_sections(principal)}
    for key, module, admission in _detail_admissions():
        monkeypatch.setattr(
            module, "authenticated_admin", lambda *args, **kwargs: principal
        )
        try:
            # A plain page load: no automatic re-read (#2174).
            admission(SimpleNamespace(method="GET", headers={}), None)
            admitted = True
        except PermissionError:
            admitted = False
        assert admitted == (key in shown), (role, key)


def test_the_page_admits_staff_and_refuses_a_ministry_leader(monkeypatch):
    """The page's admission is "may open at least one section"."""
    for principal, admitted in ((ADMIN, True), (STAFF, True), (LEADER, False)):
        monkeypatch.setattr(
            data_to_fix_views,
            "authenticated_admin",
            lambda *args, principal=principal, **kwargs: principal,
        )
        if admitted:
            assert data_to_fix_views._principal(object(), None) is principal
        else:
            with pytest.raises(PermissionError):
                data_to_fix_views._principal(object(), None)


def _counted(monkeypatch, **counts):
    """Replace each section's read with a fixed answer (or an exception)."""
    reads = {}
    for key in ALL:
        answer = counts.get(key, {"count": 0})

        def read(principal, campaign_id, answer=answer):
            """The fixed answer, or the exception it holds."""
            if isinstance(answer, Exception):
                raise answer
            return dict(answer)

        reads[key] = read
    monkeypatch.setattr(data_to_fix_views, "READS", reads)


def _rows(principal=ADMIN, current=None, configuration=CONFIGURATION):
    """``read_sections`` for ``principal`` with ``current`` as the campaign."""
    return {
        row["key"]: row
        for row in data_to_fix_views.read_sections(principal, configuration, current)
    }


def test_counted_sections_link_their_pages(monkeypatch):
    """Each count links its detail page; the directory with its preset."""
    _counted(
        monkeypatch,
        refused_addresses={"count": 2, "families": 1},
        census_changes={"count": 7},
    )
    rows = _rows(current=campaign())
    assert rows["form_cannot_open"]["url"] == "/admin/system/source-form/"
    assert rows["refused_addresses"] == {
        "key": "refused_addresses",
        "label": "Refused addresses",
        "url": "/admin/mail/refusals/",
        "count": 2,
        "families": 1,
    }
    assert rows["unreachable_families"]["url"] == (
        "/admin/reports/families/?reach=neither"
    )
    assert rows["census_changes"]["count"] == 7
    assert data_to_fix_views.total(rows.values()) == 9


def test_without_a_campaign_sections_say_why(monkeypatch):
    """The campaign sections say there is none; the directory and census
    links are greyed out as their menu entries are; refusals still count."""
    _counted(monkeypatch, refused_addresses={"count": 1, "families": 1})
    rows = _rows(current=None)
    assert rows["refused_addresses"]["count"] == 1
    assert rows["form_cannot_open"]["reason"] == "No current campaign."
    # The source-form list opens without a campaign and says so itself.
    assert rows["form_cannot_open"]["url"]
    for key in ("unreachable_families", "census_changes"):
        assert rows[key]["reason"] == "No current campaign."
        assert rows[key]["url"] is None and "count" not in rows[key]


def test_a_campaign_without_the_census_greys_that_section(monkeypatch):
    """The menu's own reason, and the census is never read."""
    _counted(monkeypatch, census_changes=AssertionError("must not be read"))
    rows = _rows(current=campaign(modules=("financial",)))
    assert rows["census_changes"]["reason"] == (
        "This campaign does not include the census."
    )
    assert rows["census_changes"]["url"] is None


def test_a_failed_read_says_so_and_is_logged(monkeypatch, caplog):
    """The failing section says it could not count; the others still count;
    a WARNING names the section through its shaping step."""
    _counted(
        monkeypatch,
        census_changes=RuntimeError("private detail"),
        form_cannot_open={"count": 3},
    )
    with caplog.at_level(logging.WARNING, logger="parishkit.stewardship"):
        rows = _rows(current=campaign())
    assert rows["census_changes"]["reason"] == data_to_fix_views.FAILED
    assert rows["census_changes"]["url"] == "/admin/reports/census/"
    assert rows["form_cannot_open"]["count"] == 3
    (record,) = [r for r in caplog.records if r.msg == "report_shaping_failed"]
    assert record.levelno == logging.WARNING
    assert "private detail" not in caplog.text


def test_the_roster_section_links_ministry_requests_at_its_stage(monkeypatch):
    """Ministry requests filtered to To enter by hand, counted; greyed out
    with the menu's reason for a campaign without Ministries (never read)."""
    _counted(monkeypatch, roster_changes={"count": 4})
    row = _rows(principal=STAFF, current=campaign())["roster_changes"]
    assert row == {
        "key": "roster_changes",
        "label": "Ministry requests",
        "url": "/admin/reports/ministries/?stage=to_enter_by_hand",
        "count": 4,
    }
    _counted(monkeypatch, roster_changes=AssertionError("must not be read"))
    row = _rows(current=campaign(modules=("census",)))["roster_changes"]
    assert row["url"] is None and "count" not in row


class _Campaigns:
    """``Campaign.objects`` returning one campaign in ``state``."""

    def __init__(self, state):
        """Remember the state the stand-in campaign has."""
        self.state = state

    def only(self, *fields):
        """Any column choice reads the same stand-in."""
        return self

    def get(self, pk):
        """The stand-in campaign."""
        return SimpleNamespace(pk=pk, state=self.state)


@pytest.mark.parametrize(
    ("state", "mode", "count", "expected"),
    [
        ("active", "production", 3, {"count": 3, "testing": False}),
        ("closed", "production", 0, {"count": 0, "testing": False}),
        (
            "active",
            "production",
            None,
            {"reason": data_to_fix_views.ROSTER_UNCOUNTED},
        ),
        # Before go-live nothing is resolved: zero, and the read is skipped.
        (
            "draft",
            "production",
            AssertionError("must not be read"),
            {"count": 0, "testing": False},
        ),
        # Unless a Testing rehearsal's requests count (#3151).
        ("draft", "testing", 2, {"count": 2, "testing": True}),
    ],
)
def test_the_roster_count_is_the_menus_own_read(
    monkeypatch, state, mode, count, expected
):
    """The section answers ``admin_context.roster_entry_count``'s number, of
    the answers that count now."""
    from parishkit.stewardship.accounts import admin_context
    from parishkit.stewardship.campaigns.models import Campaign
    from parishkit.stewardship.reports import response_dashboard

    def entry_count(principal, current, asked):
        """The menu's count, or the failure it stands for."""
        assert principal is STAFF and current.pk == CAMPAIGN and asked == mode
        if isinstance(count, Exception):
            raise count
        return count

    monkeypatch.setattr(
        data_to_fix_views, "_guarded", lambda campaign_id, read, **k: read()
    )
    monkeypatch.setattr(Campaign, "objects", _Campaigns(state))
    monkeypatch.setattr(admin_context, "roster_entry_count", entry_count)
    monkeypatch.setattr(
        response_dashboard, "counted_now", lambda pk: SimpleNamespace(mode=mode)
    )
    assert data_to_fix_views._roster_changes(STAFF, CAMPAIGN) == expected


def test_no_promoted_source_is_said_for_the_unreachable_count(monkeypatch):
    """Home's read answers None before any ParishSoft data: say so."""
    from parishkit.stewardship.accounts import admin_dashboard

    monkeypatch.setattr(
        data_to_fix_views, "_guarded", lambda campaign_id, read, **k: read()
    )
    monkeypatch.setattr(admin_dashboard, "unreachable_families", lambda pk: None)
    assert data_to_fix_views._unreachable_families(ADMIN, CAMPAIGN) == {
        "reason": data_to_fix_views.NO_SOURCE
    }


def render(rows, **extra):
    """The page's template with ``rows``, outside the Admin chrome."""
    return render_to_string(
        "stewardship/data-to-fix.html",
        {
            "campaign": campaign(),
            "refreshed_at": None,
            "sections": rows,
            "keys": [row["key"] for row in rows],
            "nothing_to_fix": all(row.get("count") == 0 for row in rows),
            "total": data_to_fix_views.total(rows),
            "uncounted": data_to_fix_views.uncounted(rows),
        }
        | extra,
    )


def _row(key, **values):
    """One section row as ``read_sections`` returns it."""
    section = next(s for s in data_to_fix_views.SECTIONS if s.key == key)
    return {"key": key, "label": section.label, "url": "/x/"} | values


def test_zero_sections_keep_their_blocks_and_say_what_zero_means():
    """Every block stays at zero, with its link; the data line says so."""
    html = render([_row(key, count=0) for key in ALL])
    assert html.count('class="panel data-to-fix-section"') == 5
    assert "None: every campaign Family can open the form." in html
    assert "No refused addresses: campaign email reaches every address" in html
    assert "None: every campaign Family can be reached by email or postal mail." in html
    # Only undecided census changes are counted, so zero never says that the
    # accepted ones are entered.
    assert (
        "None to decide: every census change Families reported has been reviewed. "
        "Accepted ones may still wait at To enter by hand in Census changes." in html
    )
    assert "has been handled" not in html and "this rehearsal" not in html
    assert "None: every accepted Ministry request has been entered in ParishSoft." in (
        html
    )
    assert "Nothing counted here right now." in html
    assert html.count('<a href="/x/">Open ') == 5
    assert "Stewardship 2027." in html and "ParishSoft data: not yet loaded." in html


def test_counts_and_unavailable_sections_are_worded():
    """Plural counts in plain words; a reason replaces the count and greys
    out the link with that reason as its tip; no "Nothing counted" line."""
    html = render(
        [
            _row("form_cannot_open", count=1),
            _row("refused_addresses", count=3, families=2),
            _row("unreachable_families", url=None, reason="No current campaign"),
            _row("census_changes", count=12),
            _row("roster_changes", count=1),
        ]
    )
    assert "1 Family cannot open the Family form" in html
    assert "3 refused email addresses are not cleared yet, from 2 Families." in html
    assert "12 census changes that Families reported are still to be decided." in html
    assert (
        "1 accepted Ministry request is still to be entered in its ParishSoft "
        "roster by hand." in html
    )
    assert "Open Ministry requests" in html
    assert 'aria-disabled="true"' in html and "Open Campaign Family directory" in html
    assert 'id="data-to-fix-open-unreachable_families-tip"' in html
    assert "Nothing counted here right now." not in html


def test_the_fix_for_an_unreachable_family_names_the_record_that_counts():
    """An address on the Family's own record, or an inactive head's, does
    nothing (#4070)."""
    text = " ".join(render([_row("unreachable_families", count=2)]).split())
    assert "the record of an active Member who is Head, Husband or Wife" in text
    assert "complete the Family's Home address" in text.replace("&#x27;", "'")
    assert "mailing address" not in text


def test_testing_answers_are_not_to_be_entered_in_parishsoft():
    """While a section counts a Testing rehearsal's answers (#3151), its Fix
    line says instead that they are not to be entered in ParishSoft."""
    keys = ("census_changes", "roster_changes")
    html = render([_row(key, count=2, testing=True) for key in keys])
    assert html.count("Testing answers are counted here:") == 2
    assert html.count("enter them in ParishSoft.") == 2
    assert "Fix:" not in html
    live = render([_row(key, count=2, testing=False) for key in keys])
    # A census change is decided first (its Accept), then entered (#3751).
    assert (
        "Fix: accept or ignore each change in Census changes first. Then, for "
        "each one at the To enter by hand stage, make the change in ParishSoft "
        "and mark it Entered by hand."
    ) in live
    assert live.count("Fix: enter each change in the Ministry") == 1
    assert "Testing answers" not in live


def test_a_rehearsal_with_no_census_change_to_decide_sends_nobody_to_enter():
    """The census count is of undecided changes; at zero in Testing its words
    say only that the rehearsal's are reviewed."""
    one = render([_row("census_changes", count=1, testing=True)])
    assert "1 census change that Families reported is still to be decided." in one
    none = render([_row("census_changes", count=0, testing=True)])
    assert (
        "None to decide: every census change in this rehearsal has been reviewed."
        in none
    )
    assert "To enter by hand" not in none


def test_staff_never_read_about_refused_addresses():
    """The About panel's refusal sentence is only for those who see them."""
    html = render([_row(key, count=0) for key in ALL[2:]])
    assert "refused" not in html.lower()


def test_no_parishsoft_data_yet_is_not_a_failure(monkeypatch, caplog):
    """Before any promoted snapshot the scan refuses; the section says there
    is nothing to count yet, and no warning is logged."""
    from parishkit.stewardship.load_check import LoadCheckRefused
    from parishkit.stewardship.reports import source_form

    def refused(campaign_id):
        """No promoted source snapshot."""
        raise LoadCheckRefused("The load check requires a promoted source snapshot.")

    monkeypatch.setattr(
        data_to_fix_views, "_guarded", lambda campaign_id, read, **k: read()
    )
    monkeypatch.setattr(source_form, "blocked_families", refused)
    # Only this section's real read runs; the others answer at once.
    _counted(monkeypatch)
    data_to_fix_views.READS["form_cannot_open"] = data_to_fix_views._form_cannot_open
    with caplog.at_level(logging.WARNING, logger="parishkit.stewardship"):
        rows = _rows(current=campaign())
    assert rows["form_cannot_open"]["reason"] == str(data_to_fix_views.NO_SOURCE)
    assert rows["form_cannot_open"]["url"] == "/admin/system/source-form/"
    assert not [r for r in caplog.records if r.msg == "report_shaping_failed"]


def _view(monkeypatch, principal, *, query="", current=None):
    """Call the page's view as ``principal``, with ``current`` standing in
    for the configuration read (a value, or an exception to raise)."""
    from django.test import RequestFactory

    def read(store):
        """The configuration read's stand-in."""
        if isinstance(current, Exception):
            raise current
        return current

    monkeypatch.setattr(
        data_to_fix_views, "runtime", lambda: SimpleNamespace(store=None)
    )
    monkeypatch.setattr(
        data_to_fix_views, "authenticated_admin", lambda *args, **kwargs: principal
    )
    monkeypatch.setattr(data_to_fix_views, "current", read)
    return data_to_fix_views.data_to_fix(
        RequestFactory().get("/admin/parish/data-to-fix/" + query)
    )


def test_a_ministry_leader_gets_the_role_refusal(monkeypatch):
    """403 naming the page's roles (#1924), never Sent mail's error page."""
    response = _view(monkeypatch, LEADER)
    assert response.status_code == 403
    assert json.loads(response.content)["refusal"]["message"] == (
        "This page is for Administrators and Staff. Your access doesn't include it."
    )
    assert b"Delivery" not in response.content


def test_no_current_session_gets_the_signed_out_refusal(monkeypatch):
    """Without a current session: the shared signed-out refusal (#2058).

    A browser's page load with it goes to the sign-in page (the middleware,
    not run here); this is the typed 403 scripts get.
    """
    response = _view(monkeypatch, None)
    assert response.status_code == 403
    assert response.stewardship_refusal.signed_out is True
    assert json.loads(response.content)["refusal"]["link"] == {
        "url": "/admin/login",
        "label": "Sign in",
    }


@pytest.mark.parametrize("principal", [STAFF, ADMIN], ids=["staff", "administrator"])
@pytest.mark.parametrize(
    "current", [None, RuntimeError], ids=["restore review", "database outage"]
)
def test_an_outage_is_the_report_error_page(monkeypatch, principal, current):
    """A restore under review or a database outage is the report pages' 503,
    whose words and links every Admin role may follow."""
    from django.db import DatabaseError

    from parishkit.stewardship.web.report_errors import REPORT_UNAVAILABLE

    failure = DatabaseError("down") if current is RuntimeError else None
    response = _view(monkeypatch, principal, current=failure)
    assert response.status_code == 503
    assert response.stewardship_refusal is REPORT_UNAVAILABLE
    assert b"Delivery" not in response.content


def test_an_unknown_parameter_is_a_typed_400(monkeypatch):
    """Anything but a plain GET is refused with the closed invalid code."""
    from parishkit.stewardship.web.contracts import ErrorCode

    response = _view(monkeypatch, STAFF, query="?other=1")
    assert response.status_code == 400
    assert [error.code for error in response.stewardship_errors] == [ErrorCode.INVALID]


def test_the_counts_region_polls_the_passive_fragment():
    """The data line and the blocks are one live status region, polled every
    60 seconds from the status fragment and never told to reload (#1859)."""
    from django.urls import reverse

    html = render([_row(key, count=0) for key in ALL])
    status = reverse("admin:parishsoft_fixes_status")
    assert status == "/admin/parish/data-to-fix/status/"
    assert (
        f'<div data-live-status="data-to-fix" data-live-url="{status}" '
        'data-live-interval="60000" data-live-pending '
        'data-live-announce="Nothing counted here right now.">'
    ) in html
    region = html[html.index('data-live-status="data-to-fix"') :]
    assert 'id="data-to-fix-data"' in region
    assert region.count('class="panel data-to-fix-section"') == 5
    # The page's own content, without the Admin layout's JavaScript-off
    # notice (which must ask for a reload once JavaScript is on).
    content = html[html.index("<h1>") : html.rindex("</section>")]
    assert "reload" not in content.lower()
    assert "reload" not in str(data_to_fix_views.FAILED).lower()


def test_a_section_without_its_own_words_keeps_the_region_whole():
    """Each section's panel header and body open and close in one place,
    outside the per-section branches (#3072), so a section key with no
    branch of its own (one added later) still draws a whole panel, its
    label as its heading, inside the counts region, and the region still
    holds every section after it."""
    from html.parser import HTMLParser

    class Region(HTMLParser):
        """Each section's data-section and how deep the live region's
        ``<div>`` nesting is at its start; and that depth after the last."""

        def __init__(self):
            super().__init__()
            self.depth, self.sections, self.region = 0, [], None

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == "div" and attrs.get("data-live-status") == "data-to-fix":
                self.region = self.depth
            if tag == "div":
                self.depth += 1
            if tag == "section" and "data-section" in attrs:
                self.sections.append((attrs["data-section"], self.depth))

        def handle_endtag(self, tag):
            if tag == "div":
                self.depth -= 1

    rows = [_row("form_cannot_open", count=0)]
    rows += [{"key": "later", "label": "Later work", "url": "/y/", "count": 0}]
    rows += [_row("roster_changes", count=0)]
    region = render(rows)
    region = region[region.index("<div data-live-status") :]
    parser = Region()
    parser.feed(region[: region.rindex("</section>") + len("</section>")])
    # Every section, the unknown one included, sits one level inside the
    # region's <div>, and the region is still open after the last section.
    assert parser.sections == [
        ("form_cannot_open", 1),
        ("later", 1),
        ("roster_changes", 1),
    ]
    assert parser.depth == 1
    assert '<h2 id="data-to-fix-later">Later work</h2>' in region
    assert '<a href="/y/">Open Later work</a>' in region


def test_the_announced_sentence_is_the_total():
    """One short sentence, read out only when it changes: the total."""
    html = render([_row("refused_addresses", count=2, families=1)])
    assert 'data-live-announce="2 problems to fix in ParishSoft."' in html
    html = render([_row("census_changes", count=1)])
    assert 'data-live-announce="1 problem to fix in ParishSoft."' in html


def test_the_fragment_is_a_non_page():
    """The fragment has no menu entry or page of its own."""
    assert "parishsoft_fixes_status" in admin_navigation.NON_PAGES


@pytest.mark.parametrize(
    ("view", "activity"),
    [("data_to_fix", True), ("data_to_fix_status", False)],
    ids=["page", "fragment"],
)
def test_only_the_page_records_activity(monkeypatch, view, activity):
    """Opening the page renews the sign-in; a poll of the fragment never
    does. A Ministry leader is refused either way."""
    from django.test import RequestFactory

    seen = []

    def admit(*args, **kwargs):
        """Record the admission's options; admit a Ministry leader."""
        seen.append(kwargs)
        return LEADER

    monkeypatch.setattr(
        data_to_fix_views, "runtime", lambda: SimpleNamespace(store=None)
    )
    monkeypatch.setattr(data_to_fix_views, "authenticated_admin", admit)
    response = getattr(data_to_fix_views, view)(RequestFactory().get("/x/"))
    assert response.status_code == 403
    # The role refusal (#1924), not the generic sign-in denial.
    assert b"for Administrators and Staff" in response.content
    assert seen == [{"store": None, "activity": activity, "read_only": False}]


def test_the_fragment_refuses_a_query_key(monkeypatch):
    """Anything but a plain GET of the fragment is the closed invalid 400."""
    from django.test import RequestFactory

    from parishkit.stewardship.web.contracts import ErrorCode

    monkeypatch.setattr(
        data_to_fix_views, "authenticated_admin", lambda *args, **kwargs: STAFF
    )
    response = data_to_fix_views.data_to_fix_status(
        RequestFactory().get("/admin/parish/data-to-fix/status/?other=1")
    )
    assert response.status_code == 400
    assert [error.code for error in response.stewardship_errors] == [ErrorCode.INVALID]


def test_an_uncounted_section_is_never_announced_as_fewer_problems():
    """A section that could not count is said, not heard as a smaller total."""
    failed = data_to_fix_views.FAILED
    html = render([_row(key, reason=failed) for key in ALL])
    assert 'data-live-announce="Some problems could not be counted right now."' in html
    html = render(
        [
            _row("refused_addresses", count=3, families=2),
            _row("census_changes", reason=failed),
        ]
    )
    assert (
        'data-live-announce="3 problems to fix in ParishSoft; '
        'some could not be counted."' in html
    )
    # A section ruled out by the campaign's state is not a failure.
    html = render([_row(key, reason="No current campaign.") for key in ALL])
    assert 'data-live-announce="No problems counted right now."' in html


@pytest.mark.parametrize(
    "current", [None, RuntimeError], ids=["restore review", "database outage"]
)
def test_the_fragment_answers_an_outage_with_the_report_503(monkeypatch, current):
    """A restore under review or a database outage is the report pages' 503
    for a poll too, so the region keeps its counts and tries again."""
    from django.db import DatabaseError
    from django.test import RequestFactory

    from parishkit.stewardship.web.report_errors import REPORT_UNAVAILABLE

    failure = DatabaseError("down") if current is RuntimeError else None

    def read(store):
        """The configuration read's stand-in."""
        if failure:
            raise failure
        return None

    monkeypatch.setattr(
        data_to_fix_views, "runtime", lambda: SimpleNamespace(store=None)
    )
    monkeypatch.setattr(
        data_to_fix_views, "authenticated_admin", lambda *args, **kwargs: STAFF
    )
    monkeypatch.setattr(data_to_fix_views, "current", read)
    response = data_to_fix_views.data_to_fix_status(
        RequestFactory().get("/admin/parish/data-to-fix/status/")
    )
    assert response.status_code == 503
    assert response.stewardship_refusal is REPORT_UNAVAILABLE
