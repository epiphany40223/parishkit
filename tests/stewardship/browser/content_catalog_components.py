"""Pages and emails (#446) and its email template action tables (#879).

Rendered from the real template, so the browser checks need no database:

- ``CATALOG``: a Reminder table with an email two schedules send and two
  unused ones (one sharing the used one's subject), and the confirmation
  email. Its Delete posts to ``DELETE``, which answers as the server does: a
  redirect to the change's status page, here already Applied, after which the
  dialog redraws the email tables from the page's refresh address, which
  shows the first unused reminder gone.
- ``COPIES``: three emails of one subject, whose refresh address shows the
  second gone and the third, now "(copy 2)" (#3421).
- ``BULK``: the same page whose refresh address shows both unused reminders
  gone, which also drops the table's selection column and bulk bar.
- ``REFUSED`` and ``FAILED``: pages whose Delete is refused with the server's
  explanation, or recorded but not applied.
- ``BARE``: a page whose Delete gets a bare 400, with no refusal of its own
  (an unexpected field the server refused, #1401); ``GONE`` pages whose
  Delete gets a bare 404 or 410 (``GONE.format(status)``, #1400).
- ``RESAVE``: a page that only needs saving again and an unused reminder that
  can't be sent until it is fixed (#3416).
- ``RUNNING``: a live campaign whose mail runs, so no test can be sent (#4451).

``POSTS`` lists the fixture server's answers to the pages' POSTs; it is
filled in by ``components``, before the server starts.

``HELP_PAGE`` is ``CATALOG`` with its Help control, which opens the
pages-and-emails topic (#3196: no About panel).
"""

import json
from datetime import UTC, datetime
from uuid import uuid4

from django.http import QueryDict
from django.template.loader import render_to_string

from parishkit.stewardship.accounts.admin_editing import summary_errors
from parishkit.stewardship.accounts.campaign_mail import NOT_OPEN
from parishkit.stewardship.accounts.content_forms import page_slots
from parishkit.stewardship.accounts.content_tabs import (
    OUTSIDE,
    content_tabs,
    outcome_id,
)
from parishkit.stewardship.accounts.page_boxes import attend_pages, box_changes
from parishkit.stewardship.accounts.page_order import (
    NAMES,
    NewPageForm,
    order_review,
    page_list,
    shown_order,
)
from parishkit.stewardship.accounts.page_questions import (
    QuestionsRefused,
    posted_questions,
    question_changes,
    question_list,
    refused_summary,
)
from parishkit.stewardship.accounts.schedule_forms import copy_name, copy_suffix
from parishkit.stewardship.campaigns.family_pages import (
    BOXES,
    BUILT_IN,
    KEY,
    QUESTIONS,
    own_pages,
    with_boxes,
    with_order,
    with_page,
    without_page,
)
from parishkit.stewardship.help import rendering

from ..family_pages_cases import asked, choice, tick, written

CATALOG = "/content-catalog"
COPIES = "/content-catalog-copies"
HELP_PAGE = "/page-help/content-catalog"
BULK = "/content-catalog-bulk"
REFUSED = "/content-catalog-refused"
FAILED = "/content-catalog-failed"
BARE = "/content-catalog-bare"
RESAVE = "/content-catalog-resave"
RUNNING = "/content-catalog-mail-runs"
GONE = "/content-catalog-gone-{}"
DELETE = "/content-catalog/deletion"
APPLIED = "/content-change-applied"
NOT_APPLIED = "/content-change-failed"
# The refusal's own explanation, which the dialog shows.
REFUSAL = "This email is used by a mail schedule, so it can't be removed."
# The Family pages list (#1063): in the usual order, whose refresh address shows
# another one applied; in that one; and once the campaign has ended; with its
# Save's address and review. Then with two pages of the parish's own, with the
# most there can be, and the reviews of one added and one deleted; and Add a page,
# empty and as it answers a title that is taken.
ORDER = "/content-catalog-order"
ORDER_OWN = "/content-catalog-own-order"
ORDER_LOCKED = "/content-catalog-locked-order"
ORDER_REVIEW = "/content-order-review"
ORDER_POST = "/content-order"
OWN_TWO = "/content-catalog-own-pages"
OWN_FULL = "/content-catalog-own-pages-full"
OWN_CLOSED = "/content-catalog-closing-removed"
OWN_LOCKED = "/content-catalog-settings-locked"
OWN_EVERY = "/content-catalog-every-page"
OWN_NEW = "/content-own-page-new"
OWN_ADDED = "/content-own-page-added"
OWN_DELETED = "/content-own-page-deleted"
OWN_CLOSING = "/content-closing-deleted"
OWN_REFUSED = "/content-own-page-refused"
# The "cannot" boxes under the list: OWN_TWO's campaign with "cannot contribute" off and
# "cannot attend Mass" on the first own page, before and after go-live; and the reviews
# of one switched off, and of "cannot attend Mass" taken out of Welcome's text.
BOX_MOVED = "/content-catalog-box-moved"
BOX_LOCKED = "/content-catalog-box-locked"
BOX_OFF_REVIEW = "/content-box-off-review"
BOX_MOVE_REVIEW = "/content-box-move-review"
# The parish's own questions under the boxes, on OWN_TWO's campaign: three and five
# of them, and five once the settings are locked; the review of the three as new ones
# and of them changed; the refusal of a new one whose choices are the same, and of a
# saved one left with a single choice.
ASK_THREE = "/content-catalog-questions"
ASK_FIVE = "/content-catalog-five-questions"
ASK_LOCKED = "/content-catalog-questions-locked"
ASK_NEW_REVIEW = "/content-questions-new-review"
ASK_REVIEW = "/content-questions-review"
ASK_REFUSED = "/content-questions-refused"
ASK_SHORT = "/content-questions-one-choice"
OWN_TITLES = (
    "Our new hall",
    "Thank you from the food pantry",
    "Parish picnic",
    "Choir",
    "Garden",
)
OWN = ("closing", "people", "financial", "additional")
ORDER_VALUES = {
    "modules": ["census", "ministry", "financial"],
    "additional_information": False,
}
# The tab of an address above that lists the emails, or the texts outside the form.
EMAILS = "?tab=emails"
OUTSIDE_TAB = "?tab=outside"
# The schedules that send the first reminder.
SENDS = [
    ("Reminder 1", datetime(2026, 10, 12, 13, tzinfo=UTC)),
    ("Reminder 2", datetime(2026, 10, 19, 13, tzinfo=UTC)),
]
POSTS = {}
# The rows' revision IDs, which the Delete controls post.
USED, SPARE, OTHER, THIRD = (str(uuid4()) for _ in range(4))


def _reminder(identifier, subject, number, *, used_by=(), state="edited"):
    """One Reminder table row, shaped as ``content_views.catalog_entries`` builds it."""
    return {
        "id": identifier,
        "row_id": f"content-email-{identifier}",
        "subject": subject,
        # A later email with the same subject reads "(copy N)" (#3421).
        "copy": copy_suffix(number) if number else None,
        "name": copy_name(subject, number),
        "sends": [{"name": name, "due": due} for name, due in used_by],
        "deletable": not used_by,
        "state": state,
        "resave": None,
        "test_url": "/campaign-mail",
        "url": f"/content-edit/{subject.split()[0].lower()}-{identifier[:4]}",
    }


def _email(label, slot, revisions, *, scheduled=True, singleton=False):
    """One mail type's table, shaped as ``catalog_entries`` builds it."""
    return {
        "label": label,
        "slot": slot,
        "form_id": f"email-{slot}-actions",
        "dialog_id": f"email-{slot}-delete",
        "heading_id": f"email-{slot}-title",
        "deletable": any(row["deletable"] for row in revisions),
        "singleton": singleton,
        "scheduled": scheduled,
        "url": "/content-edit",
        "revisions": revisions,
    }


# Closing has a text, so it is in the form.
CLOSING = [{"slot": "closing"}]


def own_values(count):
    """The campaign with ``count`` pages of the parish's own, the first of them
    before Financial stewardship."""
    values = ORDER_VALUES
    for title in OWN_TITLES[:count]:
        values = values | {KEY: with_page(values, title)[1]}
    order = [page for page in values[KEY]["order"] if page != "own_1"]
    order.insert(1, "own_1")
    return values | {KEY: values[KEY] | {"order": order}}


def own_review(change, after, left=CLOSING, **said):
    """The review of one page's change, from OWN_TWO's campaign; ``left`` are the
    texts that it leaves."""
    before = own_values(2)
    text = "<p>The hall opens in spring.</p><p>Come and see it.</p>"
    sample = {"html": text, "text": "The hall opens in spring.", "subject": None}
    return (
        "text/html",
        render_to_string(
            "stewardship/page-order-review.html",
            {
                "review": order_review(
                    shown_order(before, CLOSING),
                    shown_order(before | {KEY: after}, left),
                    own_pages(before),
                    own_pages({KEY: after}),
                )
                | {"change": change, "sample": sample, "live": True}
                | {"preview": "synthetic-signed-intent"}
                | said
            },
        ),
    )


def boxed_values(*off, page):
    """OWN_TWO's campaign with these boxes off and "cannot attend Mass" on ``page``."""
    return own_values(2) | {BOXES: with_boxes(off, page)}


def box_review(after, *, left_text=False):
    """The review of the boxes alone, from OWN_TWO's campaign."""
    before = own_values(2)
    lines = box_changes(before, after, NAMES | own_pages(before), left_text=left_text)
    review = {"change": "order", "boxes": lines, "reordered": False}
    return (
        "text/html",
        render_to_string(
            "stewardship/page-order-review.html",
            {"review": review | {"preview": "synthetic-signed-intent"}},
        ),
    )


HOW = choice(
    2,
    1,
    2,
    3,
    words="How do you usually come to Mass?",
    page="census",
    mandatory=True,
    choices=[
        {"id": number, "words": words}
        for number, words in enumerate(("By car", "On foot", "By bus"), start=1)
    ],
)
ASKED_THREE = asked(
    tick(1, words="I would like a visit from a priest"),
    HOW,
    written(3, "own_1", words="What would you like to see in our new hall?"),
)
ASKED_FIVE = asked(
    *ASKED_THREE["questions"],
    tick(4, "closing", words="Please send me the parish bulletin by email"),
    written(5, "closing", words="Is there anything else we should know?"),
)


def asking(questions):
    """OWN_TWO's campaign with these questions of the parish's own."""
    return own_values(2) | {QUESTIONS: questions}


def question_review(before, after, **options):
    """The review of the questions alone."""
    said = question_changes(before, after, NAMES | own_pages(before), **options)
    review = {"change": "order", "questions": said, "reordered": False}
    return (
        "text/html",
        render_to_string(
            "stewardship/page-order-review.html",
            {"review": review | {"preview": "synthetic-signed-intent"}},
        ),
    )


def questions_refused(fields, questions=None):
    """The answer to a Save of OWN_TWO's tab with these fields of a new question, or
    of these saved ``questions``."""
    values = asking(questions) if questions else own_values(2)
    posted = QueryDict(mutable=True)
    for name, value in fields.items():
        posted.setlist(name, value if isinstance(value, list) else [value])
    pages = [{"slot": slot, "unseen": False} for slot in page_slots(values)]
    slots = attend_pages(values, pages, shown_order(values, pages))
    try:
        posted_questions(posted, values, slots, locked=False)
    except QuestionsRefused as refused:
        rows = refused.rows
    drawn = question_list(
        values, slots, NAMES | own_pages(values), locked=False, rows=rows
    )
    context = {"errors": refused_summary(rows), "questions": drawn}
    return (
        "text/html",
        render_to_string("stewardship/page-questions-refused.html", context),
    )


def family_pages(
    order=BUILT_IN,
    *,
    movable=True,
    resave=None,
    kept=False,
    campaign=None,
    closing=True,
    locked=False,
):
    """The Family pages list as ``content_views`` builds it, from its real rows:
    a campaign whose Additional information is off, in ``order``, or ``campaign``.
    Closing is in the form while its text has words (``closing``)."""
    if campaign is None:
        value = with_order(ORDER_VALUES, order)
        campaign = ORDER_VALUES | ({KEY: value} if value else {})
    pages = [
        {
            "slot": slot,
            "label": label,
            "url": "/content-edit",
            "state": "edited"
            if slot == "welcome" or slot.startswith("own_")
            else "default",
            "row_id": f"content-page-{slot}",
            "resave": resave if slot == "welcome" else None,
            "kept": kept,
        }
        for slot, label in page_slots(campaign).items()
        if closing or slot != "closing"
    ]
    return page_list(campaign, pages, movable=movable, locked=locked)


def outside(resave=None):
    """The Outside the form tab's texts, as ``content_views`` builds them."""
    labels = page_slots(ORDER_VALUES)
    return [
        {
            "label": labels[slot],
            "url": "/content-edit",
            "state": "default",
            "row_id": f"content-page-{slot}",
            "resave": resave,
            "when": when,
        }
        for slot, when in OUTSIDE.items()
    ]


def _page(path, *arguments, **options):
    """The page at ``path``: its three tabs, by address; bare, it is the first."""
    tabs = {
        tab: _tab(path, tab, *arguments, **options)
        for tab in ("form", "outside", "emails")
    }
    return {path: tabs["form"]} | {
        f"{path}?tab={tab}": drawn for tab, drawn in tabs.items()
    }


def _tab(
    path,
    tab,
    values,
    reminders,
    *,
    refresh_url,
    delete_url=DELETE,
    resave=None,
    pages=None,
    digest="a" * 64,
    closed=None,
):
    """Pages and emails at ``path``, open at ``tab``, listing ``reminders`` and the
    confirmation email; ``resave`` is the welcome page's mark."""
    confirmation = {
        "subject": "Thank you",
        "copy": None,
        "name": "Thank you",
        "sends": [],
        "deletable": False,
        "state": "default",
        "resave": None,
        "test_url": None,
        "url": "/content-edit",
    }
    context = {
        "campaign": {
            "pk": uuid4(),
            "active_configuration": {"name": "Sample campaign"},
        },
        "tabs": content_tabs(path, {"tab": tab}),
        "outcome_id": outcome_id(tab),
        "outside": outside(),
        "page_list": pages or family_pages(resave=resave),
        "order_url": ORDER_POST,
        "add_url": OWN_NEW,
        "emails": [
            _email("Reminder", "reminder", reminders),
            _email(
                "Confirmation email",
                "confirmation",
                [confirmation],
                scheduled=False,
                singleton=True,
            ),
        ],
        "base_digest": digest,
        "delete_url": delete_url,
        "test_closed": closed,
        "refresh_url": f"{refresh_url}?tab={tab}",
    }
    return (
        "text/html",
        render_to_string("stewardship/content-catalog.html", values | context),
    )


def new_page_values(data=None):
    """What Add a page draws for a third page of the parish's own, empty or refusing
    ``data``."""
    form = NewPageForm(
        data and {"base_digest": "a" * 64} | data,
        slot="own_3",
        taken=OWN_TITLES[:2],
        initial={"base_digest": "a" * 64},
    )
    return {
        "campaign": {"active_configuration": {"name": "Sample campaign"}},
        "form": form,
        "visual": "",
        "post_url": ORDER_POST,
        "catalog_url": OWN_FULL,
        "outcome_id": outcome_id("form"),
        "errors": summary_errors(form) if data else [],
    }


def _add_page(values, data=None):
    """Add a page outside the campaign wizard (``stepper_components`` has it inside)."""
    page = render_to_string(
        "stewardship/own-page-add.html", values | new_page_values(data)
    )
    return "text/html", page


def _status(values, state, **receipt):
    """A configuration change's status page in ``state``."""
    return (
        "text/html",
        render_to_string(
            "stewardship/configuration-request.html",
            values | {"receipt": {"request_id": uuid4(), "state": state, **receipt}},
        ),
    )


def components(context, admin):
    """Every page above, and the POST answers (see the module docstring)."""
    values = context | {"admin_chrome": admin}
    used = _reminder(USED, "Please respond", None, used_by=SENDS)
    spare = _reminder(SPARE, "Please respond", 2, state="default")
    other = _reminder(OTHER, "Last call", None)

    def third(number):
        """The latest "Please respond", as copy ``number``."""
        return _reminder(THIRD, "Please respond", number)

    rows = [used, spare, other]
    POSTS.update(
        {
            DELETE: (303, APPLIED, ""),
            ORDER_POST: (303, APPLIED, ""),
            f"{BULK}/deletion": (303, APPLIED, ""),
            f"{REFUSED}/deletion": (
                400,
                None,
                json.dumps(
                    {
                        "errors": [{"code": "invalid"}],
                        "refusal": {
                            "message": REFUSAL,
                            "fix": "Nothing was deleted.",
                            "link": None,
                        },
                    }
                ),
            ),
            f"{FAILED}/deletion": (303, NOT_APPLIED, ""),
            f"{BARE}/deletion": (
                400,
                None,
                json.dumps({"errors": [{"code": "invalid", "field_id": None}]}),
            ),
            **{
                f"{GONE.format(status)}/deletion": (
                    status,
                    None,
                    json.dumps({"errors": [{"code": code, "field_id": None}]}),
                )
                for status, code in ((404, "invalid"), (410, "gone"))
            },
        }
    )
    helped = context | {
        "admin_chrome": admin | {"page_help": rendering.topic_url("pages-and-emails")}
    }
    return {
        **_page(CATALOG, values, rows, refresh_url=f"{CATALOG}-one-deleted"),
        **_page(HELP_PAGE, helped, rows, refresh_url=CATALOG),
        **_page(RUNNING, values, rows, refresh_url=RUNNING, closed=NOT_OPEN),
        **_page(
            f"{CATALOG}-one-deleted",
            values,
            [used, other],
            refresh_url=f"{CATALOG}-one-deleted",
        ),
        # Three emails of one subject: deleting the second renames the third.
        **_page(
            COPIES,
            values,
            [used, spare, third(3)],
            refresh_url=f"{COPIES}-deleted",
            delete_url=DELETE,
        ),
        **_page(
            f"{COPIES}-deleted",
            values,
            [used, third(2)],
            refresh_url=f"{COPIES}-deleted",
        ),
        **_page(
            BULK,
            values,
            rows,
            refresh_url=f"{BULK}-deleted",
            delete_url=f"{BULK}/deletion",
        ),
        **_page(f"{BULK}-deleted", values, [used], refresh_url=f"{BULK}-deleted"),
        **_page(
            REFUSED, values, rows, refresh_url=REFUSED, delete_url=f"{REFUSED}/deletion"
        ),
        **_page(
            FAILED, values, rows, refresh_url=FAILED, delete_url=f"{FAILED}/deletion"
        ),
        **_page(BARE, values, rows, refresh_url=BARE, delete_url=f"{BARE}/deletion"),
        **_page(
            RESAVE,
            values,
            [used, spare | {"resave": {"blocked": True}}],
            refresh_url=RESAVE,
            resave={"blocked": False},
        ),
        **_page(
            GONE.format(404),
            values,
            rows,
            refresh_url=GONE.format(404),
            delete_url=f"{GONE.format(404)}/deletion",
        ),
        **_page(
            GONE.format(410),
            values,
            rows,
            refresh_url=GONE.format(410),
            delete_url=f"{GONE.format(410)}/deletion",
        ),
        **_page(ORDER, values, rows, refresh_url=ORDER_OWN),
        **_page(
            ORDER_OWN,
            values,
            rows,
            refresh_url=ORDER_OWN,
            pages=family_pages(OWN),
            digest="b" * 64,
        ),
        **_page(
            ORDER_LOCKED,
            values,
            rows,
            refresh_url=ORDER_LOCKED,
            pages=family_pages(OWN, movable=False),
        ),
        ORDER_REVIEW: (
            "text/html",
            render_to_string(
                "stewardship/page-order-review.html",
                {
                    "review": order_review(BUILT_IN[:3], OWN[:3])
                    | {"preview": "synthetic-signed-intent"}
                    | {"change": "order", "reordered": True}
                },
            ),
        ),
        **_page(
            BOX_MOVED,
            values,
            rows,
            refresh_url=BOX_MOVED,
            pages=family_pages(campaign=boxed_values("cannot_give", page="own_1")),
            digest="b" * 64,
        ),
        **_page(
            BOX_LOCKED,
            values,
            rows,
            refresh_url=BOX_LOCKED,
            pages=family_pages(
                campaign=boxed_values("cannot_give", page="own_1"), locked=True
            ),
        ),
        **{
            address: drawn
            for path, questions, locked, digest in (
                (ASK_THREE, ASKED_THREE, False, "a"),
                (ASK_FIVE, ASKED_FIVE, False, "b"),
                (ASK_LOCKED, ASKED_FIVE, True, "a"),
            )
            for address, drawn in _page(
                path,
                values,
                rows,
                # Applying a change of three shows the five.
                refresh_url=ASK_LOCKED if locked else ASK_FIVE,
                pages=family_pages(campaign=asking(questions), locked=locked),
                digest=digest * 64,
            ).items()
        },
        ASK_NEW_REVIEW: question_review(own_values(2), asking(ASKED_THREE)),
        ASK_REVIEW: question_review(
            asking(ASKED_THREE),
            asking(
                asked(
                    HOW | {"page": "own_1", "mandatory": False},
                    tick(1, words="I would like a visit"),
                    last=3,
                )
            ),
            left={"question_2"},
        ),
        ASK_REFUSED: questions_refused(
            {
                "question": "1",
                "q1-kind": "choice",
                "q1-words": "",
                "q1-page": "welcome",
                "q1-choice": [str(number) for number in range(1, 11)],
                "q1-c1": "By car",
                "q1-c2": "by car",
            }
        ),
        ASK_SHORT: questions_refused(
            {
                "question": ["1", "2", "3"],
                **{
                    f"q{one['id']}-{name}": one[name]
                    for one in ASKED_THREE["questions"]
                    for name in ("words", "page")
                },
                "q2-choice": [str(number) for number in range(1, 11)],
                "q2-drop": ["2", "3"],
                "q2-c1": "By car",
            },
            ASKED_THREE,
        ),
        BOX_OFF_REVIEW: box_review(boxed_values("cannot_give", page="welcome")),
        BOX_MOVE_REVIEW: box_review(boxed_values(page="own_1"), left_text=True),
        **_page(
            OWN_TWO,
            values,
            rows,
            refresh_url=OWN_FULL,
            pages=family_pages(campaign=own_values(2)),
        ),
        **_page(
            OWN_FULL,
            values,
            rows,
            refresh_url=OWN_FULL,
            pages=family_pages(campaign=own_values(5)),
            digest="b" * 64,
        ),
        **_page(
            OWN_CLOSED,
            values,
            rows,
            refresh_url=OWN_CLOSED,
            pages=family_pages(campaign=own_values(2), closing=False),
        ),
        # The same once the settings are locked, and with every page switched on.
        **_page(
            OWN_LOCKED,
            values,
            rows,
            refresh_url=OWN_LOCKED,
            pages=family_pages(campaign=own_values(2), locked=True),
        ),
        **_page(
            OWN_EVERY,
            values,
            rows,
            refresh_url=OWN_EVERY,
            pages=family_pages(
                campaign=own_values(2) | {"additional_information": True}
            ),
        ),
        OWN_ADDED: own_review(
            "add",
            with_page(own_values(2), "Parish picnic")[1],
            title="Parish picnic",
            row="content-page-own_3",
        ),
        OWN_DELETED: own_review(
            "delete", without_page(own_values(2), "own_1"), title=OWN_TITLES[0]
        ),
        OWN_CLOSING: own_review(
            "delete", own_values(2)[KEY], left=[], title="Closing page", closing=True
        ),
        OWN_NEW: _add_page(values),
        OWN_REFUSED: _add_page(values, {"title": OWN_TITLES[0], "html": ""}),
        APPLIED: _status(values, "applied"),
        NOT_APPLIED: _status(values, "failed", failure_code="stale_base"),
    }
