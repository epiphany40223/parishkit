"""The registry of Settings' sections (Sync UI spec, "Settings").

Each section is one page with its own address, declared in a module of its
own here (``base.Section``) and listed once in ``registered``, in the
order of the section links. ``core/settings_page.py`` serves whatever is
listed and ``core/urls.py`` gives each its address. Sections are named
elsewhere only where one is meant: the administrators' row actions
(``settings_page.py``, ``urls.py``), Email's test message (``urls.py``),
the two addresses that moved
(``urls.py``), and the links from the Logs and Credentials pages.

To add settings:

* a new section (such as notifications, #2468): a module here, its two templates
  (the page and its region) and its line in ``registered``. Its tests go
  with it: ``PAGES`` in ``tests/sync/test_settings_page.py``, and in
  ``tests/sync/browser/`` ``PAGES`` in ``test_axe.py`` and ``URLS`` in
  ``test_settings_browser.py``;
* a setting of an existing section (such as the parish name, #2437): that
  section's module and region template.

Either way, name each new setting in its section's ``keys``, and remove its
entry from ``later.LATER`` and its issue from the list in
``tests/sync/test_settings_sections.py``, which fails while a setting
declared by a section is still listed.
"""

from . import administrators, email, jobs, later, logs, parish, parishsoft, sign_in
from .base import Section, me

__all__ = ["SECTIONS", "Section", "me", "registered"]


def registered(coming: tuple[later.Later, ...] = later.LATER) -> tuple[Section, ...]:
    """Every section, in order. Coming later is last, and goes away once
    nothing is ``coming``."""
    sections = (
        administrators.SECTION,
        sign_in.SECTION,
        parish.SECTION,
        parishsoft.SECTION,
        email.SECTION,
        jobs.SECTION,
        logs.SECTION,
    )
    return (*sections, later.SECTION) if coming else sections


SECTIONS = registered()
