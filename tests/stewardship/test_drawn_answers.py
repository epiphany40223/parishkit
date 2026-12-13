"""The answers a page was drawn with, checked on its in-place reads (#3151).

``web/drawn_answers.py`` names a page's scope for its head, and refuses an
in-place read whose page was drawn with other answers than count now; a
full page load, which sends no name, is always drawn.
"""

from uuid import UUID

import pytest
from django.test import RequestFactory

from parishkit.stewardship.reports.response_metrics import ResponseScope
from parishkit.stewardship.web import drawn_answers

CAMPAIGN = UUID(int=1)
LIVE = ResponseScope(CAMPAIGN)
FIRST = ResponseScope(CAMPAIGN, "testing", UUID(int=7))
SECOND = ResponseScope(CAMPAIGN, "testing", UUID(int=8))


def read(token=None):
    """A GET of the page, as an in-place read with ``token`` or a full load."""
    headers = {} if token is None else {drawn_answers.HEADER: token}
    return RequestFactory().get("/", headers=headers)


def test_each_scope_has_its_own_opaque_name():
    """Production, and each rehearsal: a new rehearsal is new answers. The
    name is stable and carries no record id."""
    names = {drawn_answers.token(scope) for scope in (LIVE, FIRST, SECOND)}
    assert len(names) == 3
    assert drawn_answers.token(FIRST) == drawn_answers.token(
        ResponseScope(CAMPAIGN, "testing", UUID(int=7))
    )
    assert all(str(UUID(int=7)) not in name and len(name) == 16 for name in names)


@pytest.mark.parametrize("now", [LIVE, FIRST, SECOND])
def test_only_a_read_drawn_with_other_answers_is_refused(now):
    """A full load is always drawn; an in-place read only in its own scope."""
    drawn_answers.check(read(), now)
    drawn_answers.check(read(drawn_answers.token(now)), now)
    for drawn in {LIVE, FIRST, SECOND} - {now}:
        with pytest.raises(drawn_answers.AnswersChanged):
            drawn_answers.check(read(drawn_answers.token(drawn)), now)


def test_the_refusal_is_final_and_says_to_reload():
    """410, which ui-v1.js treats as final: no retry, a reload instead. It
    carries the header that tells it from any other refusal, so the script
    loads the page again rather than show the line as the page."""
    response = drawn_answers.refusal()
    assert response[drawn_answers.HEADER] == "changed"
    assert response.status_code == 410
    assert b"Reload the page" in response.content
    assert response["Cache-Control"] == "no-store"
