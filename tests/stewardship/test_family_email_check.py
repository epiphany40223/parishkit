"""The Family form's email check never refuses what the server accepts (#4292)."""

import re
from pathlib import Path

import pytest

import parishkit.stewardship.accounts as accounts
from parishkit.stewardship.responses.member_census import (
    MEMBER_FIELDS,
    InvalidMemberValue,
    validate_member_value,
)
from parishkit.stewardship.responses.merge import KnownValue

from .family_emails import REFUSED, TAKEN, UNSEEN

SCRIPT = (Path(accounts.__file__).parent / "static/stewardship/family-v1.js").read_text(
    encoding="utf-8"
)
[FIELD] = [field for field in MEMBER_FIELDS if field.name == "email"]


def page_takes(address):
    """The page's own pattern over a field split as its script does. The browser
    test types the same values into the real field."""
    [pattern] = re.findall(r"^  const EMAIL = /(.+)/i;$", SCRIPT, re.MULTILINE)
    parts = [part.strip() for part in re.split("[,;]", address) if part.strip()]
    rule = re.compile(pattern, re.ASCII | re.IGNORECASE)
    return bool(parts) and all(rule.fullmatch(part) for part in parts)


def server_takes(address, source=None):
    """What Submit does with the address, over ParishSoft's ``source``."""
    try:
        validate_member_value(FIELD, address, KnownValue(True, source), today=None)
    except InvalidMemberValue:
        return False
    return True


@pytest.mark.parametrize("address", TAKEN)
def test_what_the_server_takes_the_page_takes(address):
    assert server_takes(address)
    assert page_takes(address)


@pytest.mark.parametrize("address", REFUSED)
def test_the_page_refuses_these_before_submit(address):
    assert not server_takes(address)
    assert not page_takes(address)


@pytest.mark.parametrize("address", UNSEEN, ids=ascii)
def test_what_nobody_sees_is_left_out_of_an_address(address):
    """The browser test has the page's side, which phone-v1.js's ``clean`` does."""
    assert validate_member_value(FIELD, address, today=None) == "bob@example.org"


def test_parishsofts_own_address_is_checked_at_submit_like_any_other():
    """Left alone, a bad one of ParishSoft's is refused at Submit, as before. The
    page lets it by, so that Next stops no Family that it didn't before."""
    assert not server_takes("bob@gmail", "bob@gmail")
