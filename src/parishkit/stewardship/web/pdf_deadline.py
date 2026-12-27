"""How long a PDF drawn on request may take, and what happens after that (#3977).

Such a PDF is drawn inside the read guard's 60 seconds, at about a tenth of a second a
page. At its deadline the guard cancels a database read, but can't stop drawing: the
reader would get no reason, and a web thread would stay busy until the drawing ends. So
``responses.campaign_response`` lends each on-request file an earlier deadline, counted
from the guard's start, and ``PdfFrame.write`` checks it before each page. A background
worker's PDF has none.

A web process draws one PDF at a time, so a PDF can also lose its time waiting for
another's. That says nothing about its list, so ``drawing_turn`` then answers "please
retry" instead.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic

from django.urls import reverse
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _

from .contracts import ErrorCode, FieldError, validation_response
from .refusals import Refusal

# What is left of the guard's time for the last page, closing the file and sending it.
SPARE_SECONDS = 15
# The pages and the seconds of drawing before the pace is trusted, so that one short
# stall doesn't decide.
SAMPLE_PAGES, SAMPLE_SECONDS = 10, 5
# A longer wait for another PDF makes "too long" an unfair answer.
FAIR_WAIT_SECONDS = 2
# Pages differ, so the pages left are hopeless only when, at the pace so far, they need
# a quarter more than the time left. The check is repeated before each page.
HOPELESS = 1.25

TOO_LONG = _("This list is too long for a PDF.")
WAY_OUT = _("Choose XLSX or CSV, or narrow the filters.")

_deadline = ContextVar("pdf_deadline", default=None)


class PdfTooLong(Exception):
    """A PDF's pages can't all be drawn in the time its request has."""


@contextmanager
def drawing_within(guard):
    """Lend what is drawn here the entered read ``guard``'s deadline, less the spare."""
    token = _deadline.set(guard.deadline - SPARE_SECONDS)
    try:
        yield
    finally:
        _deadline.reset(token)


@contextmanager
def drawing_turn(lock):
    """Hold ``lock``, the process's one drawing lock.

    With a lent deadline the wait ends there. ``ReadUnavailable``, the "please retry"
    answer, is raised when the lock didn't come, and in place of ``PdfTooLong`` when it
    came late.
    """
    from parishkit.stewardship.campaigns.read_guards import ReadUnavailable

    deadline = _deadline.get()
    if deadline is None:
        with lock:
            yield
        return
    asked = monotonic()
    if not lock.acquire(timeout=max(deadline - asked, 0)):
        raise ReadUnavailable("Another file is being drawn.")
    try:
        waited = monotonic() - asked
        yield
    except PdfTooLong:
        if waited > FAIR_WAIT_SECONDS:
            raise ReadUnavailable("Another file took this one's time.") from None
        raise
    finally:
        lock.release()


def in_time(pages, count):
    """``pages``, ``count`` in all, for a caller that draws each before taking the next.

    Raises ``PdfTooLong`` instead of giving the next page once the lent deadline has
    passed, or once the pages left plainly can't be drawn before it. Without a lent
    deadline the pages are given as they are.
    """
    deadline = _deadline.get()
    return pages if deadline is None else _checked(pages, count, deadline)


def _checked(pages, count, deadline):
    """Give each page while there is time.

    The pace is measured from the second page: the first also loads the fonts.
    """
    for drawn, page in enumerate(pages):
        now = monotonic()
        left = deadline - now
        if drawn == 1:
            began = now
        if left <= 0:
            raise PdfTooLong
        if drawn >= SAMPLE_PAGES and now - began >= SAMPLE_SECONDS:
            needed = (now - began) / (drawn - 1) * (count - drawn)
            if needed > HOPELESS * left:
                raise PdfTooLong
        yield page


def refusal(page):
    """The answer to a PDF that takes too long: what to do instead, and the way back
    to the Admin page named ``page``."""
    from parishkit.stewardship.accounts.admin_navigation import page_label

    return validation_response(
        [FieldError(ErrorCode.INVALID, "format")],
        refusal=Refusal(
            TOO_LONG,
            fix=WAY_OUT,
            link=reverse(f"admin:{page}"),
            link_label=format_lazy(_("Return to {page}"), page=page_label(page)),
        ),
    )
