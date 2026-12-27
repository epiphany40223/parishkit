"""Why a confirmed change is not applied yet, in Change status's words (#4055).

The panel and the content review as they are drawn; what holds a change is read
from PostgreSQL in ``test_change_waits_postgresql.py``.
"""

import re
from html import unescape
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts.change_waits import MailWait, mail_wait

USUAL = "This usually takes a few seconds."
SENDING = (
    "Emails this change affects are still being sent. The change is applied by "
    "itself once none is."
)
PAUSE = (
    "Emails this change affects are still being sent. The change is applied once "
    "none is. To apply it before the rest go out, "
    '<a href="/admin/mail/controls/">pause mail</a>.'
)
EARLIER = (
    "An earlier change is waiting to be applied. Once it is, this one can't be: "
    "make it again then."
)
ONE = (
    "An email this change affects is marked Not sure it arrived. Settle that "
    "email, and the change is applied by itself soon after."
)
SEVERAL = (
    "Some emails this change affects are marked Not sure it arrived. Settle them, "
    "and the change is applied by itself soon after."
)
ASK_ONE = (
    "An email this change affects is marked Not sure it arrived. Ask an "
    "Administrator to settle it; the change is then applied by itself."
)
ASK_SEVERAL = (
    "Some emails this change affects are marked Not sure it arrived. Ask an "
    "Administrator to settle them; the change is then applied by itself."
)


def panel(wait=None, *, state="staged", may_settle=True, author=None):
    """Change status's live region, without the copy that keeps its room."""
    html = render_to_string(
        "stewardship/configuration-request-status.html",
        {
            "receipt": SimpleNamespace(state=state, request_id=UUID(int=4055)),
            "mail_wait": wait,
            "may_settle": may_settle,
            "author": author,
        },
    )
    room = r'<p class="reserve-ghost" aria-hidden="true">.*?</p>'
    assert len(re.findall(room, html, re.S)) == (state != "applied")
    return unescape(re.sub(room, "", html, flags=re.S))


@pytest.mark.parametrize(
    ("wait", "may_settle", "words", "link"),
    [
        (MailWait(), True, SENDING, None),
        (MailWait(pausable=True), True, PAUSE, None),
        (MailWait(pausable=True), False, SENDING, None),
        (MailWait(1, "/there"), True, ONE, "Open the email"),
        (MailWait(3, "/there"), True, SEVERAL, "Open these emails"),
        (MailWait(1, "/there"), False, ASK_ONE, None),
        (MailWait(3, "/there"), False, ASK_SEVERAL, None),
        (MailWait(earlier=True), True, EARLIER, None),
        (MailWait(url="/there", earlier=True), True, EARLIER, "See the earlier change"),
    ],
)
def test_the_panel_says_what_the_change_waits_for(wait, may_settle, words, link):
    """One reason, in place of how long a change takes; a link to the emails or
    to pausing mail only for a reader who may do that, and one to the earlier
    change only when its status may be read."""
    html = panel(wait, may_settle=may_settle)
    assert re.findall(r"<span data-change-wait>(.*?)</span>", html) == [words]
    assert "Waiting to apply…" in html
    assert "Applying" not in html and USUAL not in html
    found = re.findall(r'<a href="/there">(.*?)</a>', html)
    assert found == ([link] if link else [])
    assert "data-live-pending" in html


def test_a_change_that_nothing_holds_keeps_the_usual_words():
    """No reason is guessed while the change is applied, nor kept after."""
    html = panel()
    assert "Applying your change…" in html and USUAL in html
    assert "data-change-wait" not in html
    applied = panel(state="applied")
    assert "data-change-wait" not in applied and "Applied" in applied


@pytest.mark.parametrize("state", ["applied", "failed", "cancelled"])
def test_a_finished_change_waits_for_nothing(state):
    """A settled change is answered without reading anything more."""
    assert mail_wait(SimpleNamespace(state=state), None) is None


def test_the_content_review_names_both_reasons():
    """The review warns of the wait before the change is applied."""
    html = render_to_string(
        "stewardship/content-review.html",
        {"label": "Initial invitation", "affected": [{"id": "a", "label": "One"}]},
    )
    assert (
        "If an email of one is still being sent or marked Not sure it arrived, the "
        "change waits until it is sent or settled."
    ) in html
