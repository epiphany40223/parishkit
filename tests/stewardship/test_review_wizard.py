"""The review wizard's pure rules (#2123; review pipeline spec, "Review wizard")."""

from datetime import UTC, datetime, timedelta

import pytest

from parishkit.stewardship.reports import review_wizard
from parishkit.stewardship.reports.review_run_models import MAX_SUBJECTS
from parishkit.stewardship.reports.review_wizard import (
    Item,
    TooManyPages,
    progress,
    sequence,
    waiting,
)
from parishkit.stewardship.source.household import FAMILY_PLACE, entity_order

T0 = datetime(2054, 10, 1, 12, tzinfo=UTC)


def item(item_id, family, name, duid, *, kind="family", key="", at=None, **extra):
    """One matching item; a Member's ``key`` is its DUID or local id."""
    return Item(
        id=item_id,
        family=family,
        kind=kind,
        key=key,
        name=name,
        duid=duid,
        stage="to_review",
        submitted_at=at,
        **extra,
    )


def keys(subjects):
    """Each page as ``(family, kind, key)``."""
    return [(s.family, s.kind, s.key) for s in subjects]


def test_name_order_breaks_ties_by_duid_then_record_id():
    """Last name (A–Z) folds accents and case; equal names keep one order by
    DUID, id."""
    items = [
        item("1", "f-b", "Smith, Ann", 20),
        item("2", "f-a", "smith, ann", 10),
        item("3", "f-c", "Étienne, Paul", 5),
        item("4", "f-d", "Smith, Ann", 10),
        item("5", "f-e", None, 1),
    ]
    found = sequence(items, grouped=False, sort="name")
    assert [s.family for s in found] == ["f-c", "f-a", "f-d", "f-b", "f-e"]
    # The same items in another order give the same sequence.
    assert keys(sequence(items[::-1], grouped=False, sort="name")) == keys(found)


def test_submitted_sorts_use_the_newest_item_and_fall_back_to_names():
    """A subject's time is its newest item's; equal times keep name order."""
    items = [
        item("1", "f-a", "Adams", 1, at=T0),
        item("2", "f-a", "Adams", 1, at=T0 + timedelta(days=3)),
        item("3", "f-b", "Baker", 2, at=T0 + timedelta(days=1)),
        item("4", "f-c", "Clark", 3, at=T0 + timedelta(days=1)),
        item("5", "f-d", "Dunn", 4),
    ]
    oldest = sequence(items, grouped=False, sort="oldest")
    assert [s.family for s in oldest] == ["f-b", "f-c", "f-a", "f-d"]
    newest = sequence(items, grouped=False, sort="newest")
    assert [s.family for s in newest] == ["f-a", "f-b", "f-c", "f-d"]
    # A Family stream's page keeps every matched item of its Family.
    assert oldest[2].items == ["1", "2"]


def test_grouped_streams_put_the_family_page_first_then_members_in_tab_order():
    """Census changes: Family page first, Members in household order, then New
    Members in the order added (#3259), never by name or DUID."""

    def subject(item_id, kind, key, *facts, family="f-a", duid=1):
        """One Member's item, placed as its stream's read places it."""
        place = entity_order(kind, key, *facts)
        name = "Adams" if duid == 1 else "Baker"
        return item(item_id, family, name, duid, kind=kind, key=key, place=place)

    items = [
        subject("m1", "member", "8", "Child", "2012-01-01"),
        subject("p1", "proposed_member", "y"),
        item("h1", "f-a", "Adams", 1, place=FAMILY_PLACE),
        subject("m2", "member", "10", "Wife"),
        subject("p2", "proposed_member", "x"),
        subject("m9", "member", "9", "Wife"),
        subject("o1", "member", "3", "Child", family="f-b", duid=2),
    ]
    found = sequence(items, grouped=True, sort="name")
    assert keys(found) == [
        ("f-a", "family", ""),
        ("f-a", "member", "9"),
        ("f-a", "member", "10"),
        ("f-a", "member", "8"),
        ("f-a", "proposed_member", "x"),
        ("f-a", "proposed_member", "y"),
        # A Family with Member items only has no Family page.
        ("f-b", "member", "3"),
    ]
    assert [s.stored()["items"] for s in found][:2] == [["h1"], ["m9"]]


def test_grouped_families_sort_by_their_newest_item():
    """In a grouped stream the sort orders Families, their pages adjacent."""
    items = [
        item("a1", "f-a", "Adams", 1, kind="member", key="1", at=T0, place=(1,)),
        item("b1", "f-b", "Baker", 2, at=T0 + timedelta(days=1)),
        item("a2", "f-a", "Adams", 1, at=T0 + timedelta(days=2), place=FAMILY_PLACE),
    ]
    found = sequence(items, grouped=True, sort="oldest")
    assert keys(found) == [
        ("f-b", "family", ""),
        ("f-a", "family", ""),
        ("f-a", "member", "1"),
    ]


def test_a_member_stream_has_one_page_per_member():
    """Ministry requests: one Member per page, each with its requests."""
    items = [
        item("r1", "f-a", "Lee, Kim", 7, kind="member", key="7"),
        item("r2", "f-a", "Lee, Kim", 7, kind="member", key="7"),
        item("r3", "f-a", "Lee, Al", 8, kind="member", key="8"),
    ]
    found = sequence(items, grouped=False, sort="name")
    assert keys(found) == [("f-a", "member", "8"), ("f-a", "member", "7")]
    assert found[1].items == ["r1", "r2"]


def test_more_than_the_limit_is_refused(monkeypatch):
    """A selection beyond the run's page limit raises; nothing is cut short."""
    monkeypatch.setattr(review_wizard, "MAX_SUBJECTS", 3)
    items = [item(str(n), f"f-{n}", f"Name {n}", n) for n in range(4)]
    with pytest.raises(TooManyPages):
        sequence(items, grouped=False, sort="name")
    assert len(sequence(items[:3], grouped=False, sort="name")) == 3
    assert MAX_SUBJECTS == 5000


def test_progress_words():
    """Family, Member, and a grouped stream's Family place alone (R52 Part W)."""
    flat = [{"family": f, "kind": "family", "key": ""} for f in "abc"]
    assert progress(flat, 2, grouped=False, member_stream=False) == "Family 2 of 3"
    assert progress(flat, 3, grouped=False, member_stream=True) == "Member 3 of 3"
    grouped = [
        {"family": "a", "kind": "family", "key": ""},
        {"family": "a", "kind": "member", "key": "1"},
        {"family": "a", "kind": "member", "key": "2"},
        {"family": "b", "kind": "member", "key": "3"},
    ]
    words = [progress(grouped, n, grouped=True, member_stream=False) for n in (1, 3, 4)]
    assert words == ["Family 1 of 2", "Family 1 of 2", "Family 2 of 2"]


def test_waiting_is_every_stage_a_person_still_acts_on():
    """Basic's set; a Ministry leader's is To review alone."""
    for stage in ("to_review", "conflict", "to_enter_by_hand", "to_handle"):
        assert waiting(stage)
    assert waiting("entered_incorrectly")
    for stage in ("ready_to_update", "updating", "ignored", "confirmed", "handled"):
        assert not waiting(stage)
    assert waiting("to_review", leader=True)
    assert not waiting("to_enter_by_hand", leader=True)


def test_the_card_follows_the_menu_entry():
    """No entry, no card; greyed with the menu's reason; never a Continue."""
    from types import SimpleNamespace

    from parishkit.stewardship.accounts.review_work import wizard_cards

    review = {"campaign": object()}
    assert wizard_cards({"entries": {}}, review) == []
    item = SimpleNamespace(label="Review one at a time", url="/start/", reason=None)
    chrome = {"entries": {"review_wizard": item}}
    [card] = wizard_cards(chrome, review)
    assert (card.label, card.url) == ("Review one at a time", "/start/")
    greyed = SimpleNamespace(label="Review one at a time", url=None, reason="No")
    [card] = wizard_cards({"entries": {"review_wizard": greyed}}, review)
    assert (card.url, card.reason) == (None, "No")
    assert wizard_cards(chrome, {"campaign": None}) == []


@pytest.mark.parametrize(
    ("roles", "says"),
    [
        (("ministry_leader",), "You don't lead any Ministry"),
        (("staff",), None),
    ],
)
def test_start_with_nothing_offered_is_the_plain_refusal(monkeypatch, roles, says):
    """No offered stream: a Ministry leader gets the #939 sentence (#2165).

    Any other reader keeps the generic denial. Both are 403s.
    """
    from types import SimpleNamespace

    from django.test import RequestFactory

    from parishkit.stewardship.reports import review_wizard_views as views

    principal = SimpleNamespace(roles=roles, identity=1)
    monkeypatch.setattr(views, "runtime", lambda: SimpleNamespace(store=None))
    monkeypatch.setattr(views, "_reader", lambda *args, **kwargs: principal)
    monkeypatch.setattr(views, "admit_report_read", lambda campaign_id: None)
    monkeypatch.setattr(views, "_offered", lambda principal: [])
    response = views.start(RequestFactory().get("/admin/reports/review/"), 1)
    body = response.content.decode()
    assert response.status_code == 403
    assert ("You don't lead any Ministry" in body.replace("&#x27;", "'")) is bool(says)
    assert "Try signing in again" not in body or not says


def test_the_header_shows_an_envelope_only_when_set_and_not_zero():
    """ "envelope e" is in the header only for a set, non-zero number."""
    from parishkit.stewardship.reports.review_wizard_views import envelope_shown
    from parishkit.stewardship.source.snapshot_names import FamilyFacts

    assert envelope_shown(FamilyFacts("A", 312, "")) == 312
    assert envelope_shown(FamilyFacts("A", 0, "")) is None
    assert envelope_shown(FamilyFacts("A", None, "")) is None
    assert envelope_shown(None) is None


def test_the_wizard_offers_no_history():
    """No stream's Stage list offers History (the tables' filters still do),
    and an Every stage read keeps no History item, so a History item is
    never a page (R52 Part W)."""
    from uuid import UUID

    from parishkit.stewardship.accounts.policy import Principal
    from parishkit.stewardship.reports import review_streams
    from parishkit.stewardship.reports.review_wizard import Item

    staff = Principal(UUID(int=1), frozenset({"staff"}))
    for stream in review_streams.STREAMS:
        assert "history" not in dict(stream.stages(staff)), stream.key
    items = [
        Item(str(n), "f", "family", "", "A", 1, stage)
        for n, stage in enumerate(("history", "to_review", "confirmed"))
    ]
    kept = review_streams._keep(items, review_streams.EVERY)
    assert [item.stage for item in kept] == ["to_review", "confirmed"]
    assert [i.stage for i in review_streams._keep(items, "waiting")] == ["to_review"]


def test_the_wizard_orders_its_streams_with_additional_information_last():
    """The wizard's own order (R52 Part W2): Additional information last,
    while the Review work menu keeps its own order."""
    from parishkit.stewardship.accounts import review_work
    from parishkit.stewardship.reports import review_streams

    assert [stream.key for stream in review_streams.STREAMS] == [
        "census",
        "ministry",
        "pledges",
        "limitations",
        "information",
    ]
    menu = [view.entry for view in review_work.STREAMS]
    assert menu.index("information_queue") < menu.index("limitations_report")


def test_a_pledges_run_leaves_out_cannot_contribute(monkeypatch):
    """While Limitations is offered, a Pledges run skips the rows whose
    Family answered Cannot contribute financially (reviewed there); the
    others are kept (R52 Part W2)."""
    from types import SimpleNamespace

    from parishkit.stewardship.reports import pledge_review_views, review_streams

    def row(number, cannot_give):
        """One ``pledge_rows`` row, To review."""
        return {
            "id": f"pledge-{number}",
            "item": SimpleNamespace(family_id=f"f{number}"),
            "family_name": f"Family {number}",
            "family_duid": number,
            "stage": "to_review",
            "cannot_give": cannot_give,
        }

    rows = [row(1, False), row(2, True), row(3, False)]
    monkeypatch.setattr(
        pledge_review_views, "pledge_rows", lambda *args, **kwargs: (rows, None)
    )
    for stage in ("waiting", "all"):
        items = review_streams._pledges("c", {"stage": stage}, None)
        assert [item.id for item in items] == ["pledge-1", "pledge-3"], stage
    # Without Limitations (no Ministry stewardship) nothing else offers them.
    kept = review_streams._pledges("c", {"stage": "waiting"}, None, defer=False)
    assert [item.id for item in kept] == ["pledge-1", "pledge-2", "pledge-3"]
    assert review_streams.BY_KEY["pledges"].defers_to == "limitations"
    assert review_streams.BY_KEY["pledges"].basic_note == (
        "Families who answered Cannot contribute are in Limitations."
    )
    assert not any(
        stream.basic_note
        for stream in review_streams.STREAMS
        if stream.key != "pledges"
    )


LIVE_ITEM = '<tr data-live-item="abcdefgh" data-live-token="{}">'


@pytest.fixture
def open_page(monkeypatch):
    """``ask(query, token=..., open=..., allowed=...)`` answers a GET of a
    run's page 1 whose one item is drawn with ``token``; ``ask.audits``
    holds each audited view's count and whether it was automatic."""
    from types import SimpleNamespace
    from uuid import UUID

    from django.http import HttpResponse
    from django.test import RequestFactory

    from parishkit.stewardship.reports import review_wizard_views as views

    audits, run_id = [], UUID(int=3803)
    reader = SimpleNamespace(roles=("staff",), identity=1)

    def ask(query, *, token="AAAAAA", open=True, allowed=True, method="get"):
        """The page's answer to one request."""

        def principal(request, store, *, read_only=False):
            """The stream page's own check."""
            if not allowed:
                raise PermissionError("Refused.")
            return reader

        def audit(principal, campaign, outcome, count, values, *, automatic=False):
            """Record what the stream's view event would hold."""
            audits.append((count, automatic))

        def render(request, campaign, check, context, *, on_close, answer, **_):
            """The guarded render, over one drawn item."""
            check()
            context()
            html = LIVE_ITEM.format(token)
            response = HttpResponse(answer(html) if answer else html)
            on_close(True)
            return response

        stream = SimpleNamespace(principal=principal, audit=audit)
        run = SimpleNamespace(pk=run_id, stream="s", size=1, filters={})
        real = views._run
        monkeypatch.setattr(views, "BY_KEY", {"s": stream})
        monkeypatch.setattr(views, "_render", render)
        with monkeypatch.context() as patch:
            patch.setattr(
                views.ReviewRun,
                "objects",
                SimpleNamespace(
                    filter=lambda **_: SimpleNamespace(
                        first=lambda: run if open else None
                    )
                ),
            )
            assert views._run is real
            request = getattr(RequestFactory(), method)(f"/x/?run={run_id}{query}")
            return views.page(request, 1, 1)

    section = SimpleNamespace(count=1)
    monkeypatch.setattr(views, "runtime", lambda: SimpleNamespace(store=None))
    monkeypatch.setattr(views, "_reader", lambda *args, **kwargs: reader)
    monkeypatch.setattr(views, "admit_report_read", lambda campaign_id: None)
    monkeypatch.setattr(
        views, "_page_context", lambda *args: {"section": section, "listed": True}
    )
    ask.audits = audits
    return ask


def test_an_open_page_is_answered_only_when_an_item_changed(open_page):
    """A check of an unchanged item is answered with nothing and is not
    audited; of a changed one with the page, audited as automatic. A page
    the reader opens is audited as ever (#3803)."""
    assert b"data-live-item" in open_page("").content
    assert open_page.audits == [(1, False)]
    same = open_page("&live=abcdefgh.AAAAAA")
    assert (same.status_code, same.content) == (200, b"")
    assert open_page.audits == [(1, False)]
    changed = open_page("&live=abcdefgh.AAAAAA", token="BBBBBB")
    assert b'data-live-token="BBBBBB"' in changed.content
    assert open_page.audits == [(1, False), (1, True)]


@pytest.mark.parametrize(
    ("query", "options", "status"),
    [
        # The run was finished or replaced: the page stops and says reload.
        ("&live=abcdefgh.AAAAAA", {"open": False}, 410),
        # The reader may no longer open the stream's page.
        ("&live=abcdefgh.AAAAAA", {"allowed": False}, 403),
        ("&live=short.x", {}, 400),
        ("&live=abcdefgh.AAAAAA&stage=all", {}, 400),
        ("&live=abcdefgh.AAAAAA", {"method": "post"}, 400),
    ],
)
def test_a_check_is_refused_as_the_page_is(open_page, query, options, status):
    """A check passes the page's own checks, and records nothing refused."""
    response = open_page(query, **options)
    assert response.status_code == status
    assert b"data-live-item" not in response.content
    assert open_page.audits == []


@pytest.mark.parametrize(
    ("query", "activity"), [("?run=1", True), ("?run=1&live=", False)]
)
def test_a_check_never_extends_the_sign_in(monkeypatch, query, activity):
    """The page's first look at the reader is passive for a check, whatever
    its headers say; every stream's own check is so already."""
    from django.test import RequestFactory

    from parishkit.stewardship.reports import review_wizard_views as views

    asked = []

    def admin(request, *, store, activity, read_only):
        """Record how the sign-in was read."""
        asked.append(activity)
        return object()

    monkeypatch.setattr(views, "authenticated_admin", admin)
    views._reader(RequestFactory().get(f"/x/{query}"), None)
    assert asked == [activity]


def test_every_stream_marks_a_checks_audit_automatic(monkeypatch):
    """Each stream's view event carries ``automatic`` for a check alone."""
    from types import SimpleNamespace

    from parishkit.stewardship.audit.schemas import Outcome
    from parishkit.stewardship.reports import (
        census_change_views,
        information_views,
        limitation_views,
        ministry_followup_views,
        pledge_review_views,
    )
    from parishkit.stewardship.reports.review_streams import STREAMS

    marks = []

    def audit(*args, automatic=False, **_):
        """A stream page's own audit; Limitations' takes it in its choices."""
        choices = args[-1] if isinstance(args[-1], dict) else {}
        marks.append(automatic or choices.get("automatic", False))

    for module in (
        census_change_views,
        information_views,
        limitation_views,
        ministry_followup_views,
        pledge_review_views,
    ):
        monkeypatch.setattr(module, "_audit", audit)
    for stream in STREAMS:
        for automatic in (False, True):
            stream.audit(
                SimpleNamespace(), 1, Outcome.SUCCEEDED, 1, {}, automatic=automatic
            )
    assert marks == [False, True] * len(STREAMS)
