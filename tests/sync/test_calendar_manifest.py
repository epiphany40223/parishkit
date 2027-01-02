"""The calendar reservations module's settings and their forms (#2223)."""

import html as markup

import pytest
from pydantic import ValidationError

from parishkit.sync.calendar_reservations import trial
from parishkit.sync.calendar_reservations.manifest import MANIFEST, Calendar, Config
from parishkit.sync.modules import manifest, registry, schema, storage
from parishkit.sync.modules.models import ModuleState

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


def test_a_calendar_is_checked_for_conflicts_unless_it_is_turned_off():
    """A room would be booked twice, and nobody would notice."""
    assert Calendar(calendar="room@example.org").conflicts is True


def test_a_domain_is_stored_as_it_was_typed():
    """But for capitals and blanks."""
    found = Config(domains=[" Example.ORG ", "my-school.example.org", "Bücher.example"])
    assert found.domains == ["example.org", "my-school.example.org", "bücher.example"]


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
        "a" * 64 + ".org",
        "ü" * 60 + ".org",  # too long as mail servers write it
        "\uff45xample.org",  # a full-width e
        "example\u3002org",  # a full stop of another script
        "192.0.2.1",
        "192.0.2.1.",
        "[192.0.2.1]",
        "2001:db8::1",
    ],
)
def test_only_a_domain_is_one(typed):
    assert refused(domains=[typed]) == {
        "domains.0": "Enter a domain, such as example.org."
    }


def test_a_domain_is_listed_once():
    words = {"domains": "The same domain is listed twice."}
    assert refused(domains=["example.org", "Example.org"]) == words
    assert refused(domains=["bücher.example", "xn--bcher-kva.example"]) == words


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
    assert "such as staff.example.org, by itself. Anyone else is declined." in page
    assert "Without a domain, Sync answers nothing." in page
    page = body(signed_in.get(f"{PAGE}calendars/new/"))
    assert "Check for conflicts" in page
    assert "bookings may overlap" in page


@pytest.mark.django_db
def test_the_page_says_that_a_run_is_held_while_it_is(signed_in, listed):
    """To the very constant that the job goes by (``trial``), as it stands."""
    for page in (PAGE, "/modules/"):
        words = markup.unescape(body(signed_in.get(page)))
        assert (trial.WORDS in words) is trial.TRIAL
    assert bool(trial.too_much(2)) is bool(trial.too_much(1, 2)) is trial.TRIAL
    assert trial.too_much(1, 1) == ""


@pytest.mark.django_db
@pytest.mark.parametrize("enabled", [False, True])
def test_it_runs_every_15_minutes_and_its_schedule_says_so(signed_in, listed, enabled):
    """As today's tool does (the Administrator, 2027-01-02). The tab once said
    that nothing here runs, even while the module is on."""
    (job,) = MANIFEST.jobs
    assert (job.name, job.schedule) == ("answer", "every 15m")
    ModuleState.objects.create(module=NAME, enabled=enabled)
    page = markup.unescape(body(signed_in.get(f"{PAGE}?tab=schedule")))
    assert "Default: every 15 minutes" in page
    assert "nothing here runs" not in page.lower()


@pytest.mark.django_db
def test_a_calendar_is_listed_once(listed):
    """Two entries for one room could answer the same invitation twice."""
    room = {"calendar": "room@example.org", "conflicts": True}
    storage.add_record(NAME, "calendars", room, actor="b@example.org")
    with pytest.raises(storage.Invalid):
        storage.add_record(NAME, "calendars", room, actor="b@example.org")
