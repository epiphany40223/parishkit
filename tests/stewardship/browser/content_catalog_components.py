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

``POSTS`` lists the fixture server's answers to the pages' POSTs; it is
filled in by ``components``, before the server starts.

``HELP_PAGE`` is ``CATALOG`` with its Help control, which opens the
pages-and-emails topic (#3196: no About panel).
"""

import json
from uuid import uuid4

from django.template.loader import render_to_string

from parishkit.stewardship.accounts.content_forms import page_slots
from parishkit.stewardship.accounts.page_order import (
    order_review,
    page_list,
    shown_parts,
)
from parishkit.stewardship.accounts.schedule_forms import copy_name, copy_suffix
from parishkit.stewardship.campaigns.family_pages import BUILT_IN, KEY, with_order
from parishkit.stewardship.help import rendering

CATALOG = "/content-catalog"
COPIES = "/content-catalog-copies"
HELP_PAGE = "/page-help/content-catalog"
BULK = "/content-catalog-bulk"
REFUSED = "/content-catalog-refused"
FAILED = "/content-catalog-failed"
BARE = "/content-catalog-bare"
RESAVE = "/content-catalog-resave"
GONE = "/content-catalog-gone-{}"
DELETE = "/content-catalog/deletion"
APPLIED = "/content-change-applied"
NOT_APPLIED = "/content-change-failed"
# The refusal's own explanation, which the dialog shows.
REFUSAL = "This email is used by a mail schedule, so it can't be removed."
# The Family pages list (#1063): in the usual order, whose refresh address shows
# another one applied; in that one; and on a locked campaign; with its Save's
# address and review.
ORDER = "/content-catalog-order"
ORDER_OWN = "/content-catalog-own-order"
ORDER_LOCKED = "/content-catalog-locked-order"
ORDER_REVIEW = "/content-order-review"
ORDER_POST = "/content-order"
OWN = ("closing", "people", "financial", "additional")
ORDER_VALUES = {
    "modules": ["census", "ministry", "financial"],
    "additional_information": False,
}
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
        "excerpt": "Welcome to {{ parish_name }}.",
        "used_by": list(used_by),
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
        "form_id": f"email-{slot}-actions",
        "dialog_id": f"email-{slot}-delete",
        "heading_id": f"email-{slot}-title",
        "deletable": any(row["deletable"] for row in revisions),
        "singleton": singleton,
        "scheduled": scheduled,
        "url": "/content-edit",
        "revisions": revisions,
    }


def family_pages(order=BUILT_IN, *, movable=True, resave=None, kept=False):
    """The Family pages list as ``content_views`` builds it, from its real rows:
    a campaign whose Additional information is off, in ``order``."""
    value = with_order(ORDER_VALUES, order)
    campaign = ORDER_VALUES | ({KEY: value} if value else {})
    pages = [
        {
            "slot": slot,
            "label": label,
            "url": "/content-edit",
            "state": "edited" if slot == "welcome" else "default",
            "has_text": True,
            "row_id": f"content-page-{slot}",
            "resave": resave if slot == "welcome" else None,
            "kept": kept,
        }
        for slot, label in page_slots(campaign).items()
    ]
    return page_list(campaign, pages, movable=movable)


def _page(
    values,
    reminders,
    *,
    refresh_url,
    delete_url=DELETE,
    resave=None,
    pages=None,
    digest="a" * 64,
):
    """Pages and emails listing ``reminders`` and the confirmation email;
    ``resave`` is the welcome page's mark."""
    confirmation = {
        "subject": "Thank you",
        "copy": None,
        "name": "Thank you",
        "excerpt": "Thank you for responding.",
        "used_by": [],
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
        "page_list": pages or family_pages(resave=resave),
        "order_url": ORDER_POST,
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
        "refresh_url": refresh_url,
    }
    return (
        "text/html",
        render_to_string("stewardship/content-catalog.html", values | context),
    )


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
    used = _reminder(USED, "Please respond", None, used_by=["Reminder 1", "Reminder 2"])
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
        CATALOG: _page(values, rows, refresh_url=f"{CATALOG}-one-deleted"),
        HELP_PAGE: _page(helped, rows, refresh_url=CATALOG),
        f"{CATALOG}-one-deleted": _page(
            values, [used, other], refresh_url=f"{CATALOG}-one-deleted"
        ),
        # Three emails of one subject: deleting the second renames the third.
        COPIES: _page(
            values,
            [used, spare, third(3)],
            refresh_url=f"{COPIES}-deleted",
            delete_url=DELETE,
        ),
        f"{COPIES}-deleted": _page(
            values, [used, third(2)], refresh_url=f"{COPIES}-deleted"
        ),
        BULK: _page(
            values, rows, refresh_url=f"{BULK}-deleted", delete_url=f"{BULK}/deletion"
        ),
        f"{BULK}-deleted": _page(values, [used], refresh_url=f"{BULK}-deleted"),
        REFUSED: _page(
            values, rows, refresh_url=REFUSED, delete_url=f"{REFUSED}/deletion"
        ),
        FAILED: _page(
            values, rows, refresh_url=FAILED, delete_url=f"{FAILED}/deletion"
        ),
        BARE: _page(values, rows, refresh_url=BARE, delete_url=f"{BARE}/deletion"),
        RESAVE: _page(
            values,
            [used, spare | {"resave": {"blocked": True}}],
            refresh_url=RESAVE,
            resave={"blocked": False},
        ),
        **{
            GONE.format(status): _page(
                values,
                rows,
                refresh_url=GONE.format(status),
                delete_url=f"{GONE.format(status)}/deletion",
            )
            for status in (404, 410)
        },
        ORDER: _page(values, rows, refresh_url=ORDER_OWN),
        ORDER_OWN: _page(
            values,
            rows,
            refresh_url=ORDER_OWN,
            pages=family_pages(OWN),
            digest="b" * 64,
        ),
        ORDER_LOCKED: _page(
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
                    "review": order_review(
                        BUILT_IN,
                        OWN,
                        shown_parts(
                            ORDER_VALUES, [{"slot": "closing", "has_text": True}]
                        ),
                    )
                    | {"preview": "synthetic-signed-intent"}
                },
            ),
        ),
        APPLIED: _status(values, "applied"),
        NOT_APPLIED: _status(values, "failed", failure_code="stale_base"),
    }
