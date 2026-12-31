"""Synthetic mail metadata for actual-template browser acceptance, never sends.

A refused address's page is also served at its real address (``REFUSAL``),
with a "cleared" view (``CLEARED``), and the fixture server answers its
clearance POST with a real Post/Redirect/Get redirect (``POSTS``), for the
in-place clearance test (#935). A delivered Production email's page is
served at its real address too (``DELIVERED``), with a "reported" view
(``REPORTED``), for the in-place bounce report (#806 slice 4).
"""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

from django.urls import reverse

from parishkit.stewardship.accounts.change_waits import EarlierChange, MailWait
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.jobs.delivery_bulk import BulkResult
from parishkit.stewardship.jobs.delivery_metadata import (
    DELIVERY_SORTING,
    NOTICE_ACTIONS,
    PURPOSE_CHOICES,
    RECIPIENT_PATTERN,
    RECIPIENT_REFUSAL,
    STATES,
)
from parishkit.stewardship.jobs.delivery_reads import (
    _wait_context,
    email_outcome,
    question_choices,
    with_user_links,
)
from parishkit.stewardship.jobs.delivery_views import (
    FIELD_IDS,
    FIELD_LINES,
    REFUSAL_SORTING,
    outcome_context,
)
from parishkit.stewardship.jobs.mail_holds import WORDS, Hold
from parishkit.stewardship.jobs.stuck_mail import STUCK, is_stuck
from parishkit.stewardship.web.contracts import PageWindow
from parishkit.stewardship.web.filter_errors import FilterError, error_context
from parishkit.stewardship.web.tables import window_table

REFUSAL_ID = UUID(int=935)
REFUSAL = reverse("admin:delivery_refusal", args=[REFUSAL_ID])
CLEAR = reverse("admin:delivery_refusal_clear", args=[REFUSAL_ID])
CLEARED = REFUSAL + "?cleared=1"
# The fixture server's answer to Clear verified refusal (status, Location,
# body), as the view answers it.
# A delivered Production email whose bounce an Administrator reports in
# place (#806 slice 4), and the page the report's redirect answers with.
DELIVERED_ID = UUID(int=806)
DELIVERED = reverse("admin:delivery", args=[DELIVERED_ID])
BOUNCE = reverse("admin:delivery_bounce_report", args=[DELIVERED_ID])
REPORTED = DELIVERED + "?reported=1"
POSTS = {CLEAR: (303, CLEARED, ""), BOUNCE: (303, REPORTED, "")}
# Where Sent mail's POST controls post (#1562): the list fixture the
# filter tests open, whose in-place requests they route.
LIST_ACTION = "/deliveries-names"
# A report email a later send of its report waits on (#1872), and Sent
# mail with its waiting note.
REPORT_EMAIL_ID = UUID(int=1872)
REPORT_EMAIL = reverse("admin:delivery", args=[REPORT_EMAIL_ID])
REPORT_WAITING_LIST = "/deliveries-report-waiting"
# #3196: pages drawn again with their Help control, by the fixture they
# copy, each with its address and the topic (and section) Help opens.
HELP_PAGES = {
    "/deliveries": ("/page-help/deliveries", "sent-mail"),
    "/delivery": ("/page-help/delivery", "sent-mail", "one"),
    "/delivery-refusals": ("/page-help/delivery-refusals", "refused-addresses"),
    "/delivery-refusal": ("/page-help/delivery-refusal", "refused-addresses", "clear"),
}


# A Sent mail page that posts to, and draws, its own address (#1571).
OWN_ACTION = "/deliveries-own"
# Sent mail with its bulk actions (#2296), whose selection and review
# dialog post to this address, which a test routes.
BULK_ACTION = "/deliveries-bulk"
# The pages' viewer, an Administrator, who may open a user's Timeline
# (#1885), and the users whose addresses the fixtures link to it.
ADMIN = SimpleNamespace(
    principal=Principal(UUID(int=1885), frozenset({"administrator"}))
)
MORGAN_USER = UUID(int=18851)
SPOUSE_USER = UUID(int=18852)
MORGAN_TIMELINE = reverse("admin:user_timeline", args=[MORGAN_USER])
SPOUSE_TIMELINE = reverse("admin:user_timeline", args=[SPOUSE_USER])


def at_own_address(context):
    """``context`` with its table posting to, and its view drawn at,
    OWN_ACTION instead of LIST_ACTION."""
    return context | dict(
        table=replace(context["table"], action=OWN_ACTION),
        page_address=OWN_ACTION + "?size=25&sort=-changed",
    )


def mode_fields(*kept):
    """The fields each Production / Testing segment posts besides its mode,
    as the view draws them (#1575): the applied filters, size and sort."""
    return dict([*kept, ("size", "25"), ("sort", "-changed")])


def sent_table(*args, **kwargs):
    """A Sent mail table: its filters are private POST state (#1562)."""
    return replace(window_table(*args, **kwargs), method="post", action=LIST_ACTION)


# Sent mail's filter bar as the view draws it with no filter applied
# (#1562): every Delivery and Purpose choice, Production shown, the
# Production / Testing choices and the view's linkable address.
LIST_FILTERS = dict(
    purposes=PURPOSE_CHOICES,
    selected_purpose="all",
    recipient="",
    # The Recipient's browser check and its words, as the view passes them.
    recipient_pattern=RECIPIENT_PATTERN,
    recipient_hint=RECIPIENT_REFUSAL,
    start="",
    end="",
    zone="",
    mode="production",
    mode_fields=mode_fields(),
    page_address=LIST_ACTION + "?size=25&sort=-changed",
)


# Every action an uncertain email's page offers when nothing holds it.
UNKNOWN_ACTIONS = ("note", "accept", "confirm_unsent", "resend")


def panel(
    state,
    actions,
    *,
    task="failed",
    blocked=None,
    refusal=None,
    countable=False,
    notice=False,
    **extra,
):
    """The outcome panel's context as the view draws it (#1563): the email
    in ``state`` offering ``actions``, its latest task ``task``, with
    ``blocked`` or a send's ``refusal`` naming why an answer is unavailable;
    ``extra`` overrides read_detail's other fields (refused, paused,
    last_attempt_at, report_waiting); ``countable`` is a report email's
    pending coverage decision (#1872); ``notice`` an operational or security
    notice's or a Ministry leader email's question (#2295, #2300)."""
    data = dict(refused=[], paused=False, last_attempt_at=None) | extra
    return outcome_context(
        data
        | dict(
            outcome=email_outcome(
                STUCK if is_stuck(state, task) else state, bool(data["refused"])
            ),
            actions=list(actions),
            notice=notice,
            choices=question_choices(
                state,
                task,
                actions,
                blocked=blocked,
                refusal=refusal,
                countable=countable,
                notice=notice,
            ),
        )
    )


def refused_recipient(context, typed):
    """``context`` drawn again for a Recipient ``typed`` that the server
    refuses at its field (#1562), as the view draws it: the field shows what
    was typed, marked, with the message in the hint row and the summary."""
    error = FilterError("recipient", RECIPIENT_REFUSAL, {"recipient": typed})
    return (
        context
        | dict(recipient=typed)
        | error_context(error, FIELD_IDS, FIELD_LINES)
        | {"filter_sizes": {FIELD_LINES["recipient"]: RECIPIENT_REFUSAL}}
    )


def wait(message, reason):
    """What the pages say of a waiting email's ``reason``, as the reads give
    it (#3734); the other email is the delivered one, whose page is served."""
    other = dict(id=DELIVERED_ID, purpose="initial")
    return _wait_context(message, reason, other if reason == Hold.UNSETTLED else None)


def with_shown_state(row, outcome=None):
    """An email row as the reads give it: with the state it reads as (#3734),
    its own unless the row, or its page's ``outcome``, says it is stuck."""
    return {"shown_state": STUCK if outcome == STUCK else row["state"]} | row


def components(now):
    """Every Sent mail fixture, its emails with the state they read as."""
    for path, template, context in email_components(now):
        if template == "deliveries":
            table = context["table"]
            rows = [with_shown_state(row) for row in table.rows]
            context = context | dict(table=replace(table, rows=rows))
        elif template == "delivery":
            shown = with_shown_state(context["delivery"], context["outcome"])
            context = context | dict(delivery=shown)
        yield path, template, context


def email_components(now):
    """Keep each operational state visible without browser provider credentials."""
    message = dict(
        id=uuid4(),
        family_id=uuid4(),
        family__family_duid=12345,
        # Recipient lists everything sent to this Family (#1562). With no
        # timeline_family_id this models a Production Family the current
        # campaign has no record of, so it keeps the in-place filter; the
        # Timeline link is checked in test_sent_mail_postgresql.
        recipient_fields=[("recipient", "12345"), ("mode", "production")],
        # The Family's name beside its DUID (#931), long enough to wrap.
        family_name="Castellanos, Maximiliana and Bartholomew",
        state="delivery_unknown",
        purpose="initial",
        mode="production",
        version=4,
        attempt=1,
        updated_at=now,
        # Sent mail shows only the last change (#931), never this.
        created_at=now - timedelta(hours=3),
    )
    refusal = dict(
        id=REFUSAL_ID,
        family_duid=12345,
        address="head@example.org",
        created_at=now,
        # The Family's name and the email that recorded it (#935).
        family_name="Castellanos, Maximiliana and Bartholomew",
        message_id=message["id"],
    )
    # An email's own page has a Help control beside its heading, which
    # must fit on one line, so its Family's name is shorter than the list's.
    page_message = message | dict(family_name="Castellanos, Maximiliana")
    task = dict(id=uuid4(), state="failed")
    yield (
        "/deliveries",
        "deliveries",
        dict(
            table=sent_table(
                PageWindow(1, 25),
                [message],
                True,
                carry=[("state", "delivery_unknown")],
                total=(26, False),
                sorting=DELIVERY_SORTING,
                sort=DELIVERY_SORTING.default,
            ),
            states=["all", "delivery_unknown"],
            selected_state="delivery_unknown",
            **LIST_FILTERS,
        ),
    )
    # Each kind of recipient (#931): a named Family, a Family the latest
    # ParishSoft data no longer has, and an Administrator report. The first
    # two emails have unresolved refused addresses (#935), counted in the
    # link line.
    names = dict(
        refusal_count=3,
        table=sent_table(
            PageWindow(1, 25),
            [
                message | dict(refused=2),
                message
                | dict(
                    id=uuid4(),
                    family__family_duid=4021,
                    family_name=None,
                    refused=1,
                ),
                # An Administrator's report, named by the Users page
                # (#1562), and a notice to an address with no Name.
                message
                | dict(
                    id=uuid4(),
                    family_id=None,
                    family__family_duid=None,
                    family_name=None,
                    purpose="daily_digest",
                    state="delivered",
                    recipient_name="Morgan Administrator",
                    recipient_address="morgan@example.org",
                    # A current user: the name links their Timeline (#1885).
                    recipient_user_id=MORGAN_USER,
                    recipient_fields=[
                        ("recipient", "morgan@example.org"),
                        ("mode", "production"),
                    ],
                ),
                message
                | dict(
                    id=uuid4(),
                    family_id=None,
                    family__family_duid=None,
                    family_name=None,
                    purpose="security_event",
                    state="permanent_failure",
                    recipient_name=None,
                    recipient_address="pat@example.org",
                    recipient_fields=[
                        ("recipient", "pat@example.org"),
                        ("mode", "production"),
                    ],
                ),
            ],
            False,
            total=(4, False),
            sorting=DELIVERY_SORTING,
            sort=DELIVERY_SORTING.default,
        ),
        states=STATES,
        selected_state="all",
        request=ADMIN,
        **LIST_FILTERS,
    )
    yield ("/deliveries-names", "deliveries", names)
    # The same page drawn again for a Recipient the server refuses at its
    # field (#1562): a DUID out of range, which the field's pattern lets
    # through.
    yield ("/deliveries-refused", "deliveries", refused_recipient(names, "0"))
    # Sent mail's filters and its Production / Testing links acting in
    # place (#1562): the answers a test routes the Testing link and an
    # applied filter to.
    yield (
        "/deliveries-testing",
        "deliveries",
        dict(
            table=sent_table(
                PageWindow(1, 25),
                [
                    message
                    | dict(
                        mode="testing",
                        recipient_fields=[("recipient", "12345"), ("mode", "testing")],
                    )
                ],
                False,
                total=(1, False),
                sorting=DELIVERY_SORTING,
                sort=DELIVERY_SORTING.default,
            ),
            states=STATES,
            selected_state="all",
            **LIST_FILTERS
            | dict(
                mode="testing",
                mode_fields=mode_fields(),
                page_address=LIST_ACTION + "?mode=testing&size=25&sort=-changed",
            ),
        ),
    )
    yield (
        "/deliveries-applied",
        "deliveries",
        dict(
            table=sent_table(
                PageWindow(1, 25),
                [message | dict(state="permanent_failure")],
                False,
                carry=[("recipient", "12345"), ("state", "needs_attention")],
                total=(1, False),
                sorting=DELIVERY_SORTING,
                sort=DELIVERY_SORTING.default,
            ),
            states=STATES,
            selected_state="needs_attention",
            **LIST_FILTERS
            | dict(
                recipient="12345",
                mode_fields=mode_fields(
                    ("recipient", "12345"),
                    ("state", "needs_attention"),
                ),
                page_address=LIST_ACTION
                + "?state=needs_attention&size=25&sort=-changed",
            ),
        ),
    )
    # Emails that failed before they were sent (#3734): a Family's, with
    # what to do, and a notice, which is never sent again.
    yield (
        "/deliveries-stuck",
        "deliveries",
        dict(
            table=sent_table(
                PageWindow(1, 25),
                [
                    message
                    | dict(state="pending", shown_state=STUCK, campaign_id=uuid4()),
                    message
                    | dict(
                        id=uuid4(),
                        state="pending",
                        shown_state=STUCK,
                        campaign_id=None,
                        purpose="operational",
                        family_id=None,
                        family__family_duid=None,
                        family_name=None,
                        recipient_name="Morgan Administrator",
                        recipient_address="admin@example.org",
                        recipient_fields=[("recipient", "admin@example.org")],
                    ),
                ],
                False,
                total=(2, False),
                sorting=DELIVERY_SORTING,
                sort=DELIVERY_SORTING.default,
            ),
            states=STATES,
            selected_state="all",
            **LIST_FILTERS,
        ),
    )
    # A waiting email for each reason that Sent mail names (#3734).
    yield (
        "/deliveries-waits",
        "deliveries",
        dict(
            table=sent_table(
                PageWindow(1, 25),
                [
                    message
                    | dict(id=uuid4(), state="pending", wait=wait(message, reason))
                    for reason in WORDS
                ],
                False,
                total=(len(WORDS), False),
                sorting=DELIVERY_SORTING,
                sort=DELIVERY_SORTING.default,
            ),
            states=STATES,
            selected_state="all",
            **LIST_FILTERS,
        ),
    )
    # Family email waiting on the mail sender or a sending limit (#382 M3a,
    # #3734): the note above the list with every reason it can name, an
    # outage pause's and a Gmail hold's end and the next throttled retry.
    yield (
        "/deliveries-holds",
        "deliveries",
        dict(
            table=sent_table(
                PageWindow(1, 25),
                [message | dict(state="retry_wait")],
                False,
                total=(1, False),
                sorting=DELIVERY_SORTING,
                sort=DELIVERY_SORTING.default,
            ),
            states=["all", "retry_wait"],
            selected_state="all",
            **LIST_FILTERS,
            holds=dict(
                halted=True,
                outage=True,
                outage_until=now + timedelta(minutes=5),
                daily_limit=True,
                gmail_held=True,
                gmail_until=now + timedelta(minutes=40),
                throttled=2,
                throttled_due=now + timedelta(minutes=15),
            ),
        ),
    )
    # Sent mail's bulk actions (#2296): a selection table whose boxes are
    # the rows a bulk action covers, of their kind, and the answers its
    # review dialog gets (a test routes each POST to one). The view's
    # fields every bulk step posts again (bulk_view) are the table's own.
    failed = message | dict(id=UUID(int=22961), state="permanent_failure")
    uncertain = message | dict(id=UUID(int=22962), bulk_kind="confirm_unsent")
    delivered = message | dict(id=UUID(int=22963), state="delivered")
    bulk_table = replace(
        sent_table(
            PageWindow(1, 25),
            [failed | dict(bulk_kind="retry_failed"), uncertain, delivered],
            False,
            total=(3, False),
            sorting=DELIVERY_SORTING,
            sort=DELIVERY_SORTING.default,
        ),
        action=BULK_ACTION,
    )
    bulk = dict(
        table=bulk_table,
        states=["all", "permanent_failure"],
        selected_state="all",
        **LIST_FILTERS,
        bulk_view=bulk_table.page_fields(1),
        # Select all N matching: more failed emails than the page shows.
        matching=dict(count=1250, kind="retry_failed"),
        bulk_shown=True,
    )
    view = bulk_table.page_fields(1)
    review = dict(
        review=dict(
            kind="retry_failed",
            count=3,
            purposes=[("initial", 2), ("receipt", 1)],
            token="signed-preview",
        ),
        view=view,
    )
    unsent_review = dict(
        review=dict(
            kind="confirm_unsent",
            count=1,
            purposes=[("initial", 1)],
            token="signed-unsent",
        ),
        view=view,
    )
    continuing = dict(
        review=dict(
            kind="retry_failed",
            count=148,
            token="signed-continue",
            note="Gmail was down from 2 to 3 PM.",
            continuing=True,
        ),
        view=view,
    )
    result = bulk | dict(
        table=replace(
            bulk_table, rows=[failed | dict(state="pending"), uncertain, delivered]
        ),
        bulk_result=BulkResult(
            kind="retry_failed",
            total=250,
            resolved=100,
            newly=100,
            skipped=2,
            remaining=148,
            token="signed-continue",
            reasons=(("changed", 2),),
        ),
        bulk_note="Gmail was down from 2 to 3 PM.",
    )
    yield BULK_ACTION, "deliveries", bulk
    # Try again now for emails that failed before they were sent (#3916), as
    # Delivery lists only them: page one of 34, every row with a box. Then
    # its result: 31 went, so left are the two whose Families have answered,
    # which have no box, and the page draws no bulk bar.
    surnames = ("Abernathy", "Brightwater", "Castellanos", "Delacroix", "Eastwick")
    given = ("Rosalind", "Tobias", "Maximiliana", "Quentin", "Beatrix")
    stuck = [
        message
        | dict(
            id=UUID(int=39160 + index),
            campaign_id=UUID(int=3916),
            state="pending",
            shown_state=STUCK,
            family_name=f"{surnames[index // 5]}, {given[index % 5]}",
            family__family_duid=39160 + index,
            bulk_kind="retry_unsent",
        )
        for index in range(25)
    ]

    def stuck_page(rows, total):
        """Sent mail with Delivery set to Failed (before it was sent)."""
        table = sent_table(
            PageWindow(1, 25),
            rows,
            total > len(rows),
            total=(total, False),
            sorting=DELIVERY_SORTING,
            sort=DELIVERY_SORTING.default,
        )
        return bulk | dict(
            table=replace(table, action=BULK_ACTION),
            states=STATES,
            selected_state=STUCK,
        )

    yield (
        BULK_ACTION + "-stuck",
        "deliveries",
        stuck_page(stuck, 34) | dict(matching=dict(count=34, kind="retry_unsent")),
    )
    yield (
        BULK_ACTION + "-stuck-review",
        "delivery-bulk-review",
        dict(
            review=dict(
                kind="retry_unsent",
                count=34,
                purposes=[("initial", 34)],
                token="signed-stuck",
            ),
            view=view,
        ),
    )
    yield (
        BULK_ACTION + "-stuck-result",
        "deliveries",
        stuck_page([row | dict(bulk_kind=None) for row in stuck[:2]], 2)
        | dict(
            matching=None,
            bulk_shown=False,
            bulk_result=BulkResult(
                kind="retry_unsent",
                total=34,
                resolved=31,
                newly=31,
                skipped=3,
                remaining=0,
                reasons=(("family_responded", 2), ("changed", 1)),
            ),
            bulk_note="",
        ),
    )
    # The same page served at an address that is also where it posts and
    # the address it draws (OWN_ACTION), as the real Sent mail page is, for
    # the history test (#1571).
    yield OWN_ACTION, "deliveries", at_own_address(bulk)
    yield BULK_ACTION + "-review", "delivery-bulk-review", review
    yield BULK_ACTION + "-review-unsent", "delivery-bulk-review", unsent_review
    yield BULK_ACTION + "-continue", "delivery-bulk-review", continuing
    yield BULK_ACTION + "-result", "deliveries", result
    yield (
        BULK_ACTION + "-refused",
        "delivery-bulk-review",
        dict(
            refused="changed",
            text="Some of the selected emails changed, or this review expired, "
            "so nothing was changed. Close this, then select the emails again "
            "to see what qualifies now.",
        ),
    )
    delivery = dict(
        delivery=page_message,
        task=task,
        # The refused address its delivery recorded, linking its own page
        # (#1015).
        refused=[dict(id=REFUSAL_ID, address="head@example.org")],
        # Whom it is for, read through the definer function (#1024): a
        # Testing-mode email, routed to the Testing recipient instead, whose
        # latest attempt's outcome follows it (#806).
        # The second address is a current user's, so it links that user's
        # Timeline (#1885); the page's viewer may open it.
        recipients=with_user_links(
            dict(
                intended=["head@example.org", "spouse@example.org"],
                routed=["testing@example.org"],
                intended_rows=[
                    ("head@example.org", None),
                    ("spouse@example.org", None),
                ],
                routed_rows=[("testing@example.org", "not sure it arrived")],
                reached=None,
                refused_for_now=False,
            ),
            {"spouse@example.org": (SPOUSE_USER, "Spouse")},
        ),
        request=ADMIN,
        # Not sure it arrived, with every answer allowed (#1563).
        **panel("delivery_unknown", UNKNOWN_ACTIONS, last_attempt_at=now),
        notes=[
            dict(
                action="note",
                created_at=now,
                evidence_note="Confirmed <private> evidence",
            )
        ],
        events=[
            dict(
                attempt=1,
                action="mark_unknown",
                state="delivery_unknown",
                created_at=now,
            )
        ],
    )
    yield "/delivery", "delivery", delivery
    # An operational notice to an Administrator (#2295): it is never sent
    # again, so It was not sent records it at once (/delivery-notice). One
    # whose answers can't be given yet shows only why: its task is still
    # running (its note waits in the closed form) or its answers are not
    # admitted. A Failed one says a notice is never sent again, and so does
    # one that failed before it was sent (#3734). A Ministry
    # leader email (#2300) asks the same question and says what it is and
    # how a new one is sent (/delivery-leader, /delivery-leader-failed).
    for path, state, actions, extra, purpose, address in (
        (
            "/delivery-notice",
            "delivery_unknown",
            NOTICE_ACTIONS,
            {},
            "operational",
            "admin@example.org",
        ),
        (
            "/delivery-notice-task",
            "delivery_unknown",
            ("note",),
            dict(task="running"),
            "operational",
            "admin@example.org",
        ),
        (
            "/delivery-notice-held",
            "delivery_unknown",
            (),
            dict(blocked="notice_held"),
            "operational",
            "admin@example.org",
        ),
        (
            "/delivery-notice-failed",
            "permanent_failure",
            ("note",),
            {},
            "operational",
            "admin@example.org",
        ),
        (
            "/delivery-notice-stuck",
            "pending",
            ("note",),
            {},
            "operational",
            "admin@example.org",
        ),
        (
            "/delivery-leader-stuck",
            "pending",
            ("note",),
            {},
            "leader_email",
            "leader@example.org",
        ),
        (
            "/delivery-leader",
            "delivery_unknown",
            NOTICE_ACTIONS,
            {},
            "leader_email",
            "leader@example.org",
        ),
        (
            "/delivery-leader-failed",
            "permanent_failure",
            ("note",),
            {},
            "leader_email",
            "leader@example.org",
        ),
    ):
        yield (
            path,
            "delivery",
            delivery
            | dict(
                delivery=page_message
                | dict(
                    state=state,
                    purpose=purpose,
                    family_id=None,
                    family__family_duid=None,
                    family_name=None,
                ),
                refused=[],
                recipients=dict(
                    intended=[address],
                    routed=[address],
                    intended_links=[(address, "not sure it arrived", None)],
                    routed_rows=[(address, "not sure it arrived")],
                    reached=None,
                    refused_for_now=False,
                ),
                **panel(state, actions, notice=True, last_attempt_at=now, **extra),
            ),
        )
    # No Admin evidence saved yet (#227 empty state).
    yield "/delivery-no-evidence", "delivery", delivery | dict(notes=[])
    # Other campaign work holds the email: its decisions stay in view,
    # unavailable, named by the notice that says why (#1331).
    yield (
        "/delivery-held",
        "delivery",
        delivery | panel("delivery_unknown", (), blocked="held"),
    )
    # A delivered email offers only the evidence note: no decision, so the
    # note form waits closed in a disclosure (#1015).
    yield (
        "/delivery-note-only",
        "delivery",
        delivery
        | dict(
            delivery=page_message | dict(state="delivered", finished_at=now),
            refused=[],
            **panel("delivered", ("note",)),
        ),
    )
    # A Production email accepted for one address and refused for now by
    # the other: each To: address is followed by its outcome, and a line
    # says how many it reached (#806).
    production = ["head@example.org", "spouse@example.org"]
    yield (
        "/delivery-partial",
        "delivery",
        delivery
        | dict(
            delivery=page_message
            | dict(state="delivered", mode="production", finished_at=now),
            refused=[],
            **panel("delivered", ("note",)),
            recipients=with_user_links(
                dict(
                    intended=production,
                    routed=production,
                    intended_rows=[
                        ("head@example.org", "delivered"),
                        ("spouse@example.org", "refused for now"),
                    ],
                    routed_rows=[
                        ("head@example.org", "delivered"),
                        ("spouse@example.org", "refused for now"),
                    ],
                    reached=(1, 2),
                    refused_for_now=True,
                ),
                {},
            ),
        ),
    )
    # A delivered Production email: Report a bounced address offers both
    # addresses (#806 slice 4), at its real address so the form posts in
    # place; after the report, the panel lists it and offers the other.
    bounce_page = delivery | dict(
        delivery=page_message
        | dict(id=DELIVERED_ID, state="delivered", finished_at=now),
        refused=[],
        **panel("delivered", ("note",)),
        recipients=with_user_links(
            dict(
                intended=production,
                routed=production,
                intended_rows=[(address, "delivered") for address in production],
                routed_rows=[(address, "delivered") for address in production],
                reached=None,
                refused_for_now=False,
            ),
            {},
        ),
        # Long enough history that the panel sits below the fold.
        events=[dict(attempt=1, action="accept", state="delivered", created_at=now)]
        * 12,
    )
    bounce = dict(
        addresses=production,
        unavailable=None,
        reported=[],
        command_id=uuid4(),
        last=None,
    )
    # The Family's only address left is one of those offered, so a notice
    # names it before the button.
    yield (
        DELIVERED,
        "delivery",
        bounce_page | dict(bounce=bounce | dict(last="head@example.org")),
    )
    yield (
        REPORTED,
        "delivery",
        bounce_page
        | dict(
            bounce=bounce
            | dict(
                addresses=["spouse@example.org"],
                reported=[
                    dict(
                        id=REFUSAL_ID,
                        address="head@example.org",
                        created_at=now,
                        cleared=False,
                    )
                ],
            )
        ),
    )
    # Every address bounced (#3743): the outcome panel says that no address
    # has the email and which reminder comes next, and the reports' list says
    # so again below the button, for a report just made.
    nobody = dict(
        has="none",
        doubted=False,
        next=dict(
            state="reminder",
            at=now + timedelta(days=5),
            earlier=None,
            unsettled=None,
            deliverable=False,
            eligible=True,
            paused=False,
            needs_code=True,
        ),
    )
    both = [
        dict(id=REFUSAL_ID, address=address, kind="reported_bounce")
        for address in production
    ]
    yield (
        "/delivery-bounced-all",
        "delivery",
        bounce_page
        | panel("delivered", ("note",), refused=both)
        | dict(
            refused=both,
            unreached=nobody,
            bounce=bounce
            | dict(
                addresses=[],
                unavailable="Every address of this email is already set aside.",
                reported=[row | dict(created_at=now, cleared=False) for row in both],
            ),
        ),
    )
    # The address was reported on another email, and a third email is not sure
    # it arrived, so no reminder is promised.
    yield (
        "/delivery-in-doubt",
        "delivery",
        bounce_page
        | panel("delivered", ("note",))
        | dict(
            outcome="needs_resolution",
            unreached=dict(
                has="doubt",
                doubted=False,
                next=nobody["next"]
                | dict(state="unsure", at=None, unsettled=DELIVERED_ID),
            ),
            bounce=bounce
            | dict(
                addresses=[],
                unavailable="Every address of this email is already set aside.",
            ),
        ),
    )
    # A bounced reminder after an invitation that arrived: no code to give.
    yield (
        "/delivery-bounced-reminder",
        "delivery",
        bounce_page
        | panel("delivered", ("note",), refused=both)
        | dict(
            refused=both,
            unreached=nobody
            | dict(
                next=nobody["next"]
                | dict(earlier=now - timedelta(days=9), needs_code=False)
            ),
        ),
    )
    # A reminder cancelled while its Family was missing, which is still missing
    # (#4056): why, and what comes next.
    yield (
        "/delivery-cancelled-missing",
        "delivery",
        delivery
        | dict(
            delivery=page_message
            | dict(state="cancelled", purpose="reminder", finished_at=now),
            refused=[],
            cancelled=nobody["next"]
            | dict(
                reason="family_ineligible",
                state="reminder",
                at=now + timedelta(days=7),
                message=None,
                active=False,
                eligible=False,
                paused=False,
                needs_code=False,
                earlier=now - timedelta(days=9),
            ),
            **panel("cancelled", ("note",), task="cancelled"),
        ),
    )
    # A reminder cancelled since a later one had reached the Family (#4145).
    yield (
        "/delivery-cancelled-overtaken",
        "delivery",
        delivery
        | dict(
            delivery=page_message
            | dict(state="cancelled", purpose="reminder", finished_at=now),
            refused=[],
            cancelled=dict(reason="later_reminder"),
            **panel("cancelled", ("note",), task="cancelled"),
        ),
    )
    # Not delivered yet: the panel says why Report bounce is unavailable.
    yield (
        "/delivery-bounce-unavailable",
        "delivery",
        delivery
        | dict(
            bounce=bounce
            | dict(
                unavailable="Available once this email is delivered: only a "
                "delivered email can bounce."
            )
        ),
    )
    # A message retried after a failure: each recorded change is one short
    # row of the attempt history table, newest first (#934).
    yield (
        "/delivery-attempts",
        "delivery",
        delivery
        | dict(
            events=[
                dict(
                    attempt=attempt,
                    action=action,
                    state=state,
                    created_at=now - timedelta(minutes=minutes),
                )
                for attempt, action, state, minutes in (
                    (2, "mark_unknown", "delivery_unknown", 0),
                    (2, "submit", "submitting", 5),
                    (1, "retry_unaccepted", "retry_wait", 30),
                    (1, "submit", "submitting", 35),
                )
            ]
        ),
    )
    # The evidence and attempt history over two pages, as Next page and
    # Previous page fetch them in place (#519 PR 6).
    first = delivery | dict(next_query="page=2")
    yield "/delivery-paged", "delivery", first
    yield "/delivery-paged?page=1", "delivery", first
    yield (
        "/delivery-paged?page=2",
        "delivery",
        delivery
        | dict(
            # As long as the first page, so the reader's place can be kept.
            notes=[
                dict(action="note", created_at=now, evidence_note="Earlier evidence")
            ],
            events=[dict(attempt=1, action="created", state="pending", created_at=now)],
            previous_query="page=1",
        ),
    )
    # The outcome panel's other states (#1563), each a Production email.
    production_email = page_message | dict(mode="production")
    head = [dict(id=REFUSAL_ID, address="head@example.org", kind="provider")]
    made = EarlierChange(now, url="/configuration/requests/1/")
    for path, state, actions, extra in (
        # Failed, with a refused address; Send it again offered.
        ("/delivery-failed", "permanent_failure", ("note", "retry_failed"), {}),
        # Failed while a change to the email waits, held by another email, and
        # once that change is overdue (#4122).
        (
            "/delivery-failed-change",
            "permanent_failure",
            ("note",),
            dict(
                refusal="change_waiting",
                change=MailWait(1, "/mail/sent/1/", earlier=made),
            ),
        ),
        (
            "/delivery-failed-change-late",
            "permanent_failure",
            ("note", "retry_failed"),
            dict(change=MailWait(known=False, earlier=made, overdue=True)),
        ),
        # A failed report email whose recipient a waiting change takes away (#4137).
        (
            "/delivery-failed-leaving",
            "permanent_failure",
            ("note",),
            dict(refusal="recipient_leaving"),
        ),
        # The same for one that is Not sure it arrived, for one that the mail
        # sender would try again, and once the removal cancelled it (#4144).
        (
            "/delivery-unknown-leaving",
            "delivery_unknown",
            ("note", "accept", "confirm_unsent"),
            dict(refusal="recipient_leaving"),
        ),
        (
            "/delivery-waiting-leaving",
            "retry_wait",
            ("note",),
            dict(task="running", wait=wait(page_message, Hold.LEAVING)),
        ),
        (
            "/delivery-cancelled-leaving",
            "cancelled",
            ("note",),
            dict(cancel_reason="recipient_revoked"),
        ),
        # Failed, and the Family has responded, so it is not sent again.
        (
            "/delivery-failed-responded",
            "permanent_failure",
            ("note",),
            dict(refusal="family_responded"),
        ),
        # Not sure it arrived after the campaign ended: no resend.
        (
            "/delivery-unknown-ended",
            "delivery_unknown",
            ("note", "accept", "confirm_unsent"),
            dict(refusal="campaign_ended"),
        ),
        # Not sure it arrived while mail is paused: a resend waits.
        ("/delivery-unknown-paused", "delivery_unknown", UNKNOWN_ACTIONS, {}),
        # Waiting to retry after its task failed (#3734): it reads as Failed,
        # with Try again now.
        ("/delivery-sending", "retry_wait", ("note", "retry_unsent"), {}),
        # The same while the Family has responded: Try again now, unavailable.
        (
            "/delivery-stuck-responded",
            "pending",
            ("note",),
            dict(refusal="family_responded"),
        ),
        # Held by another email of the Family whose outcome is uncertain.
        (
            "/delivery-awaiting",
            "pending",
            ("note",),
            dict(task="running", wait=wait(page_message, Hold.UNSETTLED)),
        ),
        # Waiting for something that ends by itself, and prepared early.
        (
            "/delivery-updating",
            "pending",
            ("note",),
            dict(task="running", wait=wait(page_message, Hold.SOURCE)),
        ),
        (
            "/delivery-early",
            "pending",
            ("note",),
            dict(task="running", wait=wait(page_message, Hold.NOT_DUE)),
        ),
        # Waiting to retry on its own: the next attempt's time.
        ("/delivery-waiting", "retry_wait", ("note",), dict(task="running")),
        # Queued while its task still runs: nothing to answer.
        ("/delivery-queued", "pending", ("note",), dict(task="running")),
        ("/delivery-cancelled", "cancelled", ("note",), {}),
        # Delivered, but one address was refused: check and clear it.
        ("/delivery-delivered-refused", "delivered", ("note",), {}),
    ):
        refused = head if state in {"permanent_failure", "delivered"} else []
        if path == "/delivery-failed-responded":
            refused = []
        paused = path in {"/delivery-unknown-paused", "/delivery-queued"}
        # The emails to a recipient whom a change takes away are a report's.
        no_family = dict(family_id=None, family__family_duid=None, family_name=None)
        kind = (
            dict(purpose="admin_report") | no_family
            if path.endswith("-leaving")
            else {}
        )
        yield (
            path,
            "delivery",
            delivery
            | dict(
                delivery=production_email
                | kind
                | dict(
                    state=state,
                    finished_at=now,
                    not_before=now + timedelta(minutes=10),
                ),
                refused=refused,
                recipients=with_user_links(
                    dict(
                        intended=production,
                        routed=production,
                        intended_rows=[(address, None) for address in production],
                        routed_rows=[(address, None) for address in production],
                        reached=None,
                        refused_for_now=False,
                    ),
                    {},
                ),
            )
            | panel(
                state,
                actions,
                refused=refused,
                paused=paused,
                last_attempt_at=now,
                **extra,
            ),
        )
    # A failed invitation while its Family can't be emailed (#4451): a new one
    # follows by itself once it can.
    yield (
        "/delivery-failed-unreachable",
        "delivery",
        delivery
        | dict(
            delivery=production_email
            | dict(state="permanent_failure", finished_at=now),
            refused=head,
            failed=nobody["next"]
            | dict(
                state="invitation",
                at=None,
                message=None,
                active=True,
                eligible=True,
                deliverable=False,
                paused=False,
                needs_code=True,
            ),
        )
        | panel(
            "permanent_failure",
            ("note",),
            refused=head,
            refusal="family_unreachable",
        ),
    )
    yield (
        "/delivery-refusals",
        "delivery-refusals",
        dict(
            table=window_table(
                PageWindow(1, 25),
                [refusal],
                False,
                total=(1, False),
                sorting=REFUSAL_SORTING,
                sort=REFUSAL_SORTING.default,
            )
        ),
    )
    # A refused address's page, under a Family the latest data no longer
    # has (#935); at its real address, before and after clearance.
    detail = dict(
        refusal=refusal,
        message_id=message["id"],
        can_clear=True,
        source=dict(snapshot_id=uuid4(), generation=2),
        command_id=uuid4(),
    )
    yield "/delivery-refusal", "delivery-refusal", detail
    # Other campaign work holds the clearance: Clear is unavailable, named by
    # that reason (#1331).
    yield (
        "/delivery-refusal-busy",
        "delivery-refusal",
        detail | dict(can_clear=False, clear_blocked="busy"),
    )
    # A long unbroken address and a pasted link in the note break inside the
    # page column at 320 px rather than push the page sideways (#2770).
    long_address = "maximiliana.bartholomew.castellanos.family@example.org"
    yield (
        "/delivery-refusal-long",
        "delivery-refusal",
        detail
        | dict(
            refusal=refusal
            | dict(
                address=long_address,
                kind="reported_bounce",
                evidence_note="https://mail.example.org/bounces/2054/10/01/"
                "0f8fad5bd9cb469fa16570867728950e",
            )
        ),
    )
    # A reported bounce (#806 slice 4): marked in the list, and its page
    # names the report, its time and the Administrator's note.
    reported = refusal | dict(
        kind="reported_bounce",
        evidence_note="Bounce arrived 10/12: mailbox not found.",
    )
    yield (
        "/delivery-refusals-bounce",
        "delivery-refusals",
        dict(
            table=window_table(
                PageWindow(1, 25),
                [reported],
                False,
                total=(1, False),
                sorting=REFUSAL_SORTING,
                sort=REFUSAL_SORTING.default,
            )
        ),
    )
    yield (
        "/delivery-refusal-bounce",
        "delivery-refusal",
        detail | dict(refusal=reported, family_name=refusal["family_name"]),
    )
    # No address of the Family has the email that recorded it (#3743).
    yield (
        "/delivery-refusal-nobody",
        "delivery-refusal",
        detail
        | dict(
            refusal=reported,
            family_name=refusal["family_name"],
            unreached=nobody,
        ),
    )
    named = detail | dict(family_name=refusal["family_name"])
    yield REFUSAL, "delivery-refusal", named
    yield (
        CLEARED,
        "delivery-refusal",
        named
        | dict(
            resolved=dict(
                reason="verified_admin",
                evidence_note="Called the Family; the mailbox works again.",
                created_at=now,
            )
        ),
    )
    yield (
        "/delivery-error",
        "delivery-error",
        dict(message="This information changed. Reload before trying again."),
    )
    # A report send waiting on an earlier report email (#1872): Sent mail's
    # note links each such email, and the email's own page, once unknown
    # and then cancelled, says a later send waits on it and offers the two
    # coverage decisions.
    yield (
        REPORT_WAITING_LIST,
        "deliveries",
        dict(
            table=sent_table(
                PageWindow(1, 25),
                [message],
                False,
                total=(1, False),
                sorting=DELIVERY_SORTING,
                sort=DELIVERY_SORTING.default,
            ),
            states=STATES,
            selected_state="all",
            report_waiting=[
                dict(id=REPORT_EMAIL_ID, created_at=now - timedelta(days=1), sends=2)
            ],
            **LIST_FILTERS,
        ),
    )
    yield (
        REPORT_EMAIL,
        "delivery",
        delivery
        | dict(
            delivery=page_message
            | dict(
                id=REPORT_EMAIL_ID,
                state="cancelled",
                purpose="admin_report",
                family_id=None,
                family__family_duid=None,
                family_name=None,
            ),
            refused=[],
            **panel(
                "cancelled",
                ("note", "count_delivered", "count_unsent"),
                task="cancelled",
                countable=True,
                report_waiting=[
                    dict(send=uuid4(), due_at=now, message_id=REPORT_EMAIL_ID)
                ],
            ),
        ),
    )
