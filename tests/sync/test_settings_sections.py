"""The registry of Settings' sections, and its Coming later list (#2517).

Sync UI spec, "Settings": each section declares the setting keys it holds,
and Coming later lists the settings not built yet. These checks need no
network.
"""

import pytest
from django.template.loader import get_template

from parishkit.sync.core import settings_sections, shell
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.core.settings_sections import SECTIONS, Section, later, registered

# CoreSettings fields that are not settings anyone changes.
NOT_SETTINGS = {"id", "setup_finished_at"}


def declared():
    """Every setting key a section declares, repeats included."""
    return [key for section in SECTIONS for key in section.keys]


def test_a_built_setting_is_not_still_coming_later():
    """The change that adds a setting removes its Coming later entry."""
    for entry in later.LATER:
        built = set(entry.keys) & set(declared())
        assert not built, f"{built}: remove {entry.title!r} from later.LATER"


def test_every_core_setting_is_declared_by_one_section():
    """A new CoreSettings field is declared (by its name) by the section
    that holds it, next to the key its Coming later entry promised, so the
    check above cannot be passed by forgetting to declare it."""
    keys = declared()
    assert len(keys) == len(set(keys))
    fields = {field.name for field in CoreSettings._meta.get_fields()}
    assert fields - NOT_SETTINGS <= set(keys)


def test_coming_later_names_each_setting_with_its_issue():
    """Each entry has keys of its own, words and its public issue."""
    keys = [key for entry in later.LATER for key in entry.keys]
    assert len(keys) == len(set(keys))
    assert all(entry.keys and entry.title for entry in later.LATER)
    assert [entry.issue for entry in later.LATER] == [2437, 2219, 2468, 2226, 2214]
    assert later.LATER[0].url == (
        "https://github.com/epiphany40223/parishkit/issues/2437"
    )


def test_coming_later_is_last_and_goes_away_when_empty():
    """Nothing left to build: no link and no page."""
    assert registered() == SECTIONS and SECTIONS[-1] is later.SECTION
    assert registered(()) == SECTIONS[:-1]


def test_each_section_is_whole():
    """Every section has its own address, region and templates that load;
    a field shown as submitted is one the summary can link to, and never
    the client secret (UI-R-017)."""
    assert len({section.slug for section in SECTIONS}) == len(SECTIONS)
    regions = [section.region for section in SECTIONS if section.region]
    assert len(regions) == len(set(regions)) == len(SECTIONS) - 1
    for section in SECTIONS:
        get_template(section.page)
        assert bool(section.region) == bool(section.template)
        if section.template:
            get_template(section.template)
        assert set(section.shown) <= set(section.field_ids)
        assert "client_secret" not in section.shown


@pytest.mark.parametrize(
    "saves", [{"save": lambda posted, who: ({}, "Saved.")}, {"region": "x-region"}]
)
def test_a_section_that_saves_has_a_version(saves):
    """UI-R-004: without one, a save that carries no version would match
    and overwrite another person's, so such a section cannot be declared."""
    parts = {"slug": "x", "title": "X", "page": "sync/x.html", **saves}
    with pytest.raises(TypeError, match="give it a version"):
        Section(**parts)
    assert Section(**parts, version=lambda: "1").version() == "1"


def test_the_sidebar_opens_the_first_section():
    """The Settings entry leads to the page, not through a redirect."""
    (entry,) = [
        entry
        for group in shell.NAV
        for entry in group.entries
        if entry.name == "settings"
    ]
    assert entry.url == settings_sections.SECTIONS[0].url
