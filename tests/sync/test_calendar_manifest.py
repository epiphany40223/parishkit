"""The calendar reservations module's settings and their forms (#2223).

``SYNC_MODULES`` doesn't list the module yet, so the tests do.
"""

import pytest
from pydantic import ValidationError

from parishkit.sync.calendar_reservations.manifest import MANIFEST, Config
from parishkit.sync.modules import manifest, registry, schema, storage

from .test_modules_table import body

PATH = "parishkit.sync.calendar_reservations.manifest.MANIFEST"
NAME = "calendar-reservations"
PAGE = f"/modules/{NAME}/"


@pytest.fixture
def listed(settings):
    """Install the module."""
    settings.SYNC_MODULES = [PATH]


def refused(**fields):
    """The words beside each refused field."""
    with pytest.raises(ValidationError) as caught:
        Config(**fields)
    return schema.plain_errors(caught.value, schema.read(Config))


def test_sync_takes_the_manifest(listed):
    """The module starts with nothing set: no domain and no calendar."""
    tree = manifest.check(MANIFEST)
    assert registry.get(NAME) is MANIFEST
    assert schema.reference_kinds(tree) == {"calendar"}
    assert Config().model_dump() == {
        "domains": [],
        "most_declines": 25,
        "calendars": [],
    }


def test_a_domain_is_stored_as_it_is_compared():
    found = Config(domains=[" Example.ORG ", "my-school.example.org", "é.example"])
    assert found.domains == ["example.org", "my-school.example.org", "é.example"]


@pytest.mark.parametrize("typed", ["pat@example.org", "@example.org"])
def test_an_address_isnt_a_domain(typed):
    assert refused(domains=["example.org", typed]) == {
        "domains.1": "Enter only the part after the @, such as example.org."
    }


@pytest.mark.parametrize(
    "typed",
    [
        "",
        "example",
        "example.",
        ".org",
        "a..org",
        "-a.org",
        "a-.org",
        "a_b.org",
        "a b.org",
        "a.org, b.org",
        "https://example.org",
        "*.example.org",
        "a." * 126 + "org",
    ],
)
def test_only_a_domain_is_one(typed):
    assert refused(domains=[typed]) == {
        "domains.0": "Enter a domain, such as example.org."
    }


def test_a_domain_is_listed_once():
    words = {"domains": "The same domain is listed twice."}
    assert refused(domains=["example.org", "Example.org"]) == words


def test_the_limit_of_declined_reservations():
    """It can't be taken away, only raised."""
    assert refused(most_declines=0) == {"most_declines": "Enter 1 or more."}
    assert refused(most_declines=1001) == {"most_declines": "Enter 1000 or less."}


@pytest.mark.django_db
def test_the_forms_are_generated(signed_in, listed):
    """Both forms, with the words that the Administrator is shown."""
    page = body(signed_in.get(PAGE))
    for words in ("Who may book", "Most reservations to decline in one run"):
        assert words in page
    assert "Anyone else is declined." in page
    page = body(signed_in.get(f"{PAGE}calendars/new/"))
    assert "Check for conflicts" in page
    assert "bookings may overlap" in page


@pytest.mark.django_db
def test_a_calendar_is_listed_once(listed):
    """Two entries for one room could answer the same invitation twice."""
    room = {"calendar": "room@example.org", "conflicts": True}
    storage.add_record(NAME, "calendars", room, actor="b@example.org")
    with pytest.raises(storage.Invalid):
        storage.add_record(NAME, "calendars", room, actor="b@example.org")
