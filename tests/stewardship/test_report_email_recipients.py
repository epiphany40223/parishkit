"""A report email's outside addresses lose what nobody can see (#4367).

A zero-width space pasted with an address is taken out before the address is
checked, compared with the portal users and stored; an address that the saved
report holds already stands as it is (report-emails spec, "Recipients field").
"""

import pytest
from django.core.exceptions import ValidationError

from parishkit.stewardship.reports import report_email_editor as editor

STAFF = {"id": "s", "name": "Pat", "email": "pat@example.org", "role": "staff"}
LEADER = {
    "id": "l",
    "name": "Lee",
    "email": "lee@example.org",
    "role": "ministry_leader",
}
USERS = [STAFF, LEADER]


@pytest.mark.parametrize(
    "pasted",
    [
        "\u200bCouncil@example.org",
        "coun\u200bcil@exam\u200bple.org",
        "council@example.org\u200b",
        "\u200b council@example.org",
    ],
)
def test_an_outside_address_is_stored_clean(pasted):
    """At the start, in the middle or at the end, for a new or a saved report."""
    clean = [{"address": "council@example.org"}]
    for saved in (None, {"recipients": [{"address": "other@example.org"}]}):
        found = editor.parse_recipients([f"address:{pasted}"], USERS, saved)
        assert found == clean


def test_a_users_address_is_recognized_with_an_invisible_character():
    """A Staff user's is that user, a Ministry leader's is refused, and a clean
    address beside the same one with such a character is chosen twice."""
    assert editor.parse_recipients(["address:p\u200bat@example.org"], USERS) == [
        {"user": "s"}
    ]
    for posted, code in (
        (["address:lee@example.org\u200b"], "recipient_leader"),
        (["address:a@example.org", "address:a@example\u200b.org"], "recipient_twice"),
        (["address:\u200b"], "recipient_address"),
    ):
        with pytest.raises(ValidationError) as refused:
            editor.parse_recipients(posted, USERS)
        assert refused.value.code == code


def test_a_saved_address_stands_as_it_is():
    """An untouched list is no change, also where the address was stored with
    an invisible character before this rule."""
    saved = {"recipients": [{"address": "council@exam\u200bple.org"}]}
    posted = [editor.entry_value(entry) for entry in saved["recipients"]]
    assert editor.parse_recipients(posted, USERS, saved) == saved["recipients"]
    added = editor.parse_recipients([*posted, "group:staff"], USERS, saved)
    assert added == [*saved["recipients"], {"group": "staff"}]
