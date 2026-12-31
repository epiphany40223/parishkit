"""The shared review worklist (#1681), served on a fixture page only.

No stream uses the component yet (#1683 and #1684 move Census changes and
Ministry requests to it), so these pages host
``components/review-worklist.html`` in a minimal Admin page, built by the
real ``web/review_worklist.build`` from rows at every stage a Staff reader
and a Ministry leader can meet. Each test answers the page's POST with the
fixture page after the decision (``fulfil_post_with``), as the stream's
view will answer with its page redrawn.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

from django.template import engines

from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.pipeline import Decision, Placement, Stage
from parishkit.stewardship.web import review_live
from parishkit.stewardship.web.review_worklist import (
    ANSWERED_AGAIN,
    STALE,
    TYPED_TWICE,
    Column,
    Recorded,
    StaleDecision,
    build,
    not_recorded,
    page_address,
)
from parishkit.stewardship.web.tables import paginate

PATH = "/review-worklist"
LEADER = "/review-worklist-leader"
# The page after each decision the tests take, at an address of its own.
ACCEPTED = "/review-worklist-accepted"
BULKED = "/review-worklist-bulked"
REOPENED = "/review-worklist-reopened"
# The page after row 6's pressed Entered by hand was chosen again (#2131).
UNDONE = "/review-worklist-undone"
# The Staff rows and a change ParishSoft already held (Confirmed, no
# decision behind it), and the page after its pressed Accept sends that one
# back to review (#2131).
CONFIRMED = "/review-worklist-confirmed"
CONFIRMED_UNDONE = "/review-worklist-confirmed-undone"
# A decision another reader overtook, with a long item name: the longest
# notice the line must hold (R38 finding 10).
STALED = "/review-worklist-staled"
# A bulk decision on rows 3 and 5 that recorded neither, since someone else
# changed row 5 (#4299); and the same notice on 50 rows, by the kind of name
# in it: a pledge's Family, a census change, and a request that gives its own
# reason.
BULK_STALED = "/review-worklist-bulk-staled"
BULK_STALE_NOTICE = not_recorded(StaleDecision("Mobile phone for Member 05"), 2)
FIFTY = {
    "/review-worklist-fifty-family": not_recorded(StaleDecision("Smith"), 50),
    "/review-worklist-fifty-census": not_recorded(
        StaleDecision("Mobile phone for Member DUID 100123 in Family DUID 100045"), 50
    ),
    "/review-worklist-fifty-reason": not_recorded(
        StaleDecision(
            "Montgomery-Featherstonehaugh, Alexandrina — Extraordinary Ministers "
            "of Holy Communion",
            because="this New Member is Ignored",
        ),
        50,
    ),
}
# The answer to Apply with Stage Ignored, and the address it names, which a
# reload then loads (R38 finding 6).
FILTERED = "/review-worklist-filtered"
FILTERED_ADDRESS = PATH + "?stage=ignored"
# Entered by hand refused where ParishSoft may hold a wrong entry (#4358), each
# with the longest name a request has: one row, one of 50 and all 50, by reason.
LONG_NAME = (
    "Montgomery-Featherstonehaugh, Alexandrina — Extraordinary Ministers of Holy "
    "Communion"
)
WRONG_ENTRY = {
    f"/review-worklist-{name}-{count}-{among}": (
        reason.act if count == 1 else reason.acts,
        not_recorded(StaleDecision(LONG_NAME, because=reason, count=count), among),
    )
    for name, reason in (("twice", TYPED_TWICE), ("answered", ANSWERED_AGAIN))
    for count, among in ((1, 1), (1, 50), (50, 50))
}
# A check's answers about rows 3 and 6: row 3 marked by someone else since, then
# both confirmed by a refresh (row 6 was marked when the page was drawn).
MARKED_ELSEWHERE = "/review-worklist-marked-elsewhere"
MARKS_CONFIRMED = "/review-worklist-marks-confirmed"
# A check's answer once the campaign was held since the page was drawn
# (#2174): the stream view passes no roles, so no row offers an action and
# bulk is gone; row 0 was also accepted. The answer is narrowed to rows 0
# and 2 alone, with the page's columns (``review_live.narrow``).
HELD = "/review-worklist-held"
# The same answer drawn without the page's selection column, as one that
# misfits its table: the page must keep its table, never swap it for this.
MISFIT = "/review-worklist-misfit"
# The list at To review, which a decided row leaves (#4348), and its page after a
# decision, by the rows listed then: the first, a middle, the last (once with
# nothing after it, once with the next page's row in its place) or three ticked
# rows gone; none left; the next page's rows alone; and a decision that was not
# recorded on a row that is gone too.
QUEUE = "/review-worklist-queue"
QUEUE_ROWS = range(12)
LEFT = {
    "first": [*range(1, 12)],
    "middle": [*range(6), *range(7, 12)],
    "last": [*range(11)],
    "last-paged": [*range(11), 12],
    "ticked": [*range(4), *range(7, 12)],
    "none": [],
    "next-page": [12, 13],
    "refused": [*range(6), *range(7, 12)],
    "link": [*range(6), *range(7, 12)],
    "page-before": [*range(25)],
}
# The queue's second page, whose one row is the last of 26.
QUEUE_LAST_PAGE = "/review-worklist-queue-page-2"
# The same decision where every stage is listed, and row 1 is gone.
MIXED_LEFT = "/review-worklist-mixed-left"
LEFT_NOTICE = Recorded("The change was accepted.")
LEFT_REFUSED = not_recorded(StaleDecision("Mobile phone for Member 06"))


def left(name):
    """The address of the queue's page once the rows ``name`` says are gone."""
    return f"{QUEUE}-{name}"


ACCEPTED_NOTICE = "Mobile phone for Member 00 accepted."
BULK_NOTICE = Recorded("2 changes accepted.")
REOPENED_NOTICE = "Mobile phone for Member 04 sent back to review."
UNDONE_NOTICE = "Mobile phone for Member 06 sent back to To enter by hand."
CONFIRMED_NOTICE = "Mobile phone for Member 08 sent back to review."
STALE_NOTICE = STALE.format(name="Home address for Martin, Luke and Emily")

# The host page, converted (admin-page.html), as every stream page that
# includes the component is since #2768: the stream's heading, then the
# shared component.
HOST = engines["django"].from_string(
    "{% extends 'stewardship/admin-page.html' %}{% load static %}"
    "{% block title %}Review worklist{% endblock %}"
    '{% block head %}<link rel="stylesheet" href="'
    "{% static 'stewardship/stewardship-review.css' %}\">{% endblock %}"
    "{% block heading %}Review worklist{% endblock %}"
    '{% block content %}{% include "stewardship/components/review-worklist.html"'
    " %}{% endblock %}"
)
# A stream's own filter after Stage, and its Add editor, as each stream
# will give them.
FILTERS = engines["django"].from_string(
    '<div class="worklist-search"><label for="worklist-search">Search name</label>'
    '<input id="worklist-search" name="search" maxlength="200" value=""></div>'
)
ADD = engines["django"].from_string(
    '<div class="dialog-fields" data-missing-hint="Name the change to add.">'
    '<label for="{{ dialog_id }}-value">Change to add</label>'
    '<input id="{{ dialog_id }}-value" name="value" maxlength="200" value=""'
    " required></div>"
    '{% include "stewardship/components/review-worklist-note.html" %}'
)
# Who is a Member's name, opening the Family hub for viewers who may open
# it; What changed opens the item's own page for every viewer (R38 finding
# 13).
COLUMNS = (
    Column("who", "Who", family=True),
    Column("what", "What changed", link="what_url"),
)
FAMILY = UUID(int=81)
HUB = f"/admin/reports/families/{FAMILY}/"
ITEM = "/review-item/{index}"

WHEN = datetime(2054, 10, 5, 12, tzinfo=UTC)

# (stage, decision, by_hand, not_seen, held decision) of each Staff row: every
# stage a census change shows a Staff reader.
STAFF_ROWS = (
    (Stage.TO_REVIEW, None, False, False, None),
    (Stage.TO_REVIEW, None, True, False, None),
    (Stage.READY_TO_UPDATE, Decision.ACCEPTED, False, False, None),
    (Stage.TO_ENTER_BY_HAND, Decision.ACCEPTED_EDITED, True, False, None),
    (Stage.IGNORED, Decision.IGNORED, False, False, None),
    (Stage.ENTERED_INCORRECTLY, Decision.ACCEPTED, True, False, None),
    (Stage.ENTERED_BY_HAND, Decision.ACCEPTED, True, True, None),
    (Stage.CONFLICT, None, False, False, Decision.ACCEPTED),
)


def _row(index, stage, decision=None, by_hand=False, not_seen=False, held=None):
    """One census change for Member ``index`` at ``stage``."""
    edited = decision is Decision.ACCEPTED_EDITED
    return {
        "id": str(index),
        "version": 1,
        "name": f"Mobile phone for Member {index:02d}",
        "placement": Placement(stage, decision, held_decision=held),
        "by_hand": by_hand,
        "marked": by_hand
        and stage
        in (Stage.ENTERED_BY_HAND, Stage.ENTERED_INCORRECTLY, Stage.CONFIRMED),
        "not_seen": not_seen,
        "who": f"Member {index:02d}",
        "family_id": FAMILY,
        "what": "Mobile phone",
        "what_url": ITEM.format(index=index),
        "baseline": "555-0100",
        "family_answer": f"555-{index:04d}",
        "reviewer_value": "555-0199" if edited else "",
        "parishsoft_now": "555-0177",
        "submitted_at": WHEN + timedelta(minutes=index),
        "decided_by": "staff@example.org" if decision else "",
        "decided_at": WHEN + timedelta(hours=1) if decision else None,
        "note": "Checked with the Family" if decision else "",
    }


def _page(
    context,
    admin,
    rows,
    roles,
    stream="census",
    notice=None,
    path=PATH,
    stage="all",
    live=None,
    number="1",
):
    """Render the host page with ``rows`` for a reader holding ``roles``,
    at Stage ``stage``, naming its own address as a stream's view does;
    with ``live`` (a check's ``review_live.Drawn``), its narrowed answer;
    ``number`` is the page of 25 rows."""
    table = paginate(rows, {"size": "25", "page": number}, carry=[("stage", stage)])
    table = replace(table, method="post", action=path)
    counts = {}
    for row in rows:
        at = row["placement"].stage.value
        counts[at] = counts.get(at, 0) + 1
    counts.setdefault("not_seen", sum(row.get("not_seen", False) for row in rows))
    worklist = build(
        stream,
        table.rows,
        roles,
        prefix="worklist",
        action=path,
        columns=COLUMNS,
        stage=stage,
        counts=counts,
        stages=[Stage.TO_REVIEW, Stage.CONFLICT, Stage.IGNORED, Stage.ENTERED_BY_HAND],
        items="changes",
        caption="Changes to review",
        filters_template=FILTERS,
        add_template=ADD,
        address=page_address(path, [("stage", "" if stage == "all" else stage)]),
    )
    if live is not None:
        worklist, table, _count = review_live.narrow(worklist, table, live)
    return (
        "text/html",
        HOST.render(
            context
            | {"admin_chrome": admin, "worklist": worklist, "table": table}
            # The page's viewer, whose role decides the Family hub link.
            | {
                "request": SimpleNamespace(
                    principal=Principal(UUID(int=1), frozenset(roles))
                )
            }
            | {"notice": notice}
        ),
    )


def staff_rows(changed=None):
    """The Staff rows, with ``changed`` (index → stage, decision) applied."""
    changed = changed or {}
    rows = []
    for index, (stage, decision, by_hand, not_seen, held) in enumerate(STAFF_ROWS):
        if index in changed:
            stage, decision = changed[index]
            held = None
        rows.append(_row(index, stage, decision, by_hand, not_seen, held))
    return rows


def leader_rows():
    """A leader's Ministry requests: two on a Ministry they lead, one not."""
    rows = [
        _row(0, Stage.TO_REVIEW),
        _row(1, Stage.TO_REVIEW),
        _row(2, Stage.TO_ENTER_BY_HAND, Decision.ACCEPTED),
    ]
    for row, leads in zip(rows, (True, False, True), strict=True):
        row["leads"] = leads
        row["what"] = "Join Food pantry"
    return rows


def components(context, admin):
    """The Staff and leader pages, and the Staff page after each decision."""
    accepted = {0: (Stage.READY_TO_UPDATE, Decision.ACCEPTED)}
    both = accepted | {1: (Stage.TO_ENTER_BY_HAND, Decision.ACCEPTED)}
    reopened = {4: (Stage.TO_REVIEW, None)}
    undone = {6: (Stage.TO_ENTER_BY_HAND, Decision.ACCEPTED)}
    staff = {"staff"}
    ignored = [row for row in staff_rows() if row["placement"].stage is Stage.IGNORED]
    # The staff page's check of rows 0 and 2, with its table's columns.
    held = review_live.Drawn(
        {review_live.item_key(str(index)): "aaaaaa" for index in (0, 2)}
    )
    held.columns = frozenset({"now", "select"})
    # Someone else changed row 5 (#4299): the same rows, at its next version.
    overtaken = [
        row | {"version": 2} if row["id"] == "5" else row for row in staff_rows()
    ]
    misfit = review_live.Drawn(held)
    misfit.columns = frozenset({"now"})

    def queue(rows, notice=None, link=None, number="1"):
        """The queue's page listing ``rows``, all To review; row ``link`` is
        decided on another page (as Limitations' Open in Pledges)."""
        listed = [_row(index, Stage.TO_REVIEW) for index in rows]
        for row in listed:
            if row["id"] == link:
                words = {"label": "Open in Pledges", "aria_label": "Open in Pledges"}
                row["elsewhere"] = words | {"url": "/pledges"}
        return _page(
            context,
            admin,
            listed,
            staff,
            notice=notice,
            path=QUEUE,
            stage="to_review",
            number=number,
        )

    return {
        QUEUE: queue(QUEUE_ROWS),
        QUEUE_LAST_PAGE: queue(range(26), number="2"),
        **{
            left(name): queue(
                rows,
                LEFT_REFUSED if name == "refused" else LEFT_NOTICE,
                link="7" if name == "link" else None,
                number="2" if name == "page-before" else "1",
            )
            for name, rows in LEFT.items()
        },
        MIXED_LEFT: _page(
            context,
            admin,
            [row for row in staff_rows() if row["id"] != "1"],
            staff,
            notice=LEFT_NOTICE,
        ),
        PATH: _page(context, admin, staff_rows(), staff),
        ACCEPTED: _page(
            context, admin, staff_rows(accepted), staff, notice=ACCEPTED_NOTICE
        ),
        BULKED: _page(context, admin, staff_rows(both), staff, notice=BULK_NOTICE),
        REOPENED: _page(
            context, admin, staff_rows(reopened), staff, notice=REOPENED_NOTICE
        ),
        UNDONE: _page(context, admin, staff_rows(undone), staff, notice=UNDONE_NOTICE),
        CONFIRMED: _page(
            context, admin, [*staff_rows(), _row(8, Stage.CONFIRMED)], staff
        ),
        CONFIRMED_UNDONE: _page(
            context,
            admin,
            [*staff_rows(), _row(8, Stage.TO_REVIEW)],
            staff,
            notice=CONFIRMED_NOTICE,
        ),
        STALED: _page(context, admin, staff_rows(), staff, notice=STALE_NOTICE),
        BULK_STALED: _page(context, admin, overtaken, staff, notice=BULK_STALE_NOTICE),
        **{
            path: _page(context, admin, staff_rows(), staff, notice=notice)
            for path, notice in FIFTY.items()
        },
        **{
            path: _page(context, admin, staff_rows(), staff, notice=notice)
            for path, (_act, notice) in WRONG_ENTRY.items()
        },
        MARKED_ELSEWHERE: _page(
            context,
            admin,
            staff_rows({3: (Stage.ENTERED_BY_HAND, Decision.ACCEPTED_EDITED)}),
            staff,
        ),
        MARKS_CONFIRMED: _page(
            context,
            admin,
            staff_rows(
                {
                    3: (Stage.CONFIRMED, Decision.ACCEPTED_EDITED),
                    6: (Stage.CONFIRMED, Decision.ACCEPTED),
                }
            ),
            staff,
        ),
        HELD: _page(context, admin, staff_rows(accepted), set(), live=held),
        MISFIT: _page(context, admin, staff_rows(accepted), set(), live=misfit),
        FILTERED: _page(context, admin, ignored, staff, stage="ignored"),
        FILTERED_ADDRESS: _page(context, admin, ignored, staff, stage="ignored"),
        LEADER: _page(
            context,
            admin,
            leader_rows(),
            {"ministry_leader"},
            stream="ministry",
            path=LEADER,
        ),
    }
