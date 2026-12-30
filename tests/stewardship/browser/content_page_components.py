"""The Pages and emails pages' states the other components leave out (#2773).

Rendered from the real templates, so the converted-page checks
(``test_content_pages.py``) need no database:

- ``HISTORY``: Content history with three entries, one of them changed twice,
  and a removed one; ``HISTORY_EMPTY`` a campaign whose saved settings hold no
  content; ``HISTORY_EMAIL`` Saved versions (#4402) with an earlier email
  opened, its sample with a subject, a button and a long plain-text line,
  which must wrap at 320 px; ``HISTORY_CURRENT`` a page that never changed;
  and ``HISTORY_GONE`` a removed email whose sample can't be drawn.
- ``EDITOR_DEFAULT``: the editor with the default text filled in over a
  saved text (Reset to the default text, and its information notice).
- ``EDITOR_STALE``: a saved email whose text is cleaned whenever it is sent
  (the Re-save recommended information notice, with a placeholder only inside
  the removed markup); ``EDITOR_BLOCKED`` one that can't be sent until fixed,
  its code only inside that markup (a warning notice), with a refused
  Preview's own explanation too (a danger notice).
- ``EDITOR_INITIAL``: the Initial invitation's editor, whose Placeholder
  list offers ``families_responded``; nothing in its text uses it yet.
- ``EDITOR_HELP``: the Reminder's editor with its Help control, which opens
  the pages-and-emails topic (#3196: no About panel).
- ``FAMILY_NOTICES``: Send to chosen Families before the Testing rehearsal
  starts, while campaign work holds the tests and just after a send, so
  every notice it can show is drawn; ``FAMILY_LINKS`` the same before the
  Family links are made.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from django.template.loader import render_to_string

from parishkit.stewardship.accounts.actor_names import Actor
from parishkit.stewardship.accounts.campaign_family_test_views import FamilyTestForm
from parishkit.stewardship.accounts.content_forms import ContentForm
from parishkit.stewardship.help import rendering
from parishkit.stewardship.web.content import sanitize_html

from .family_test_components import family_tests_page

HISTORY = "/content-history-list"
HISTORY_EMPTY = "/content-history-empty"
HISTORY_EMAIL = "/content-history-email"
HISTORY_CURRENT = "/content-history-current"
HISTORY_GONE = "/content-history-gone"
EDITOR_DEFAULT = "/content-editor-default"
EDITOR_STALE = "/content-editor-stale"
EDITOR_BLOCKED = "/content-editor-blocked"
EDITOR_INITIAL = "/content-editor-initial"
EDITOR_HELP = "/page-help/content-editor"
FAMILY_NOTICES = "/family-tests-notices"
FAMILY_LINKS = "/family-tests-links"
# One unbroken plain-text line longer than a phone is wide.
LONG_LINE = "https://example.org/" + "stewardship-" * 12 + "end"
SAVED = "<p>Please respond by Friday.</p>"


def version(day, *, by="Example, Ann", replaced=None, operator=False):
    """One applied version for a page's list; ``by`` None names nobody."""
    return {
        "version": SimpleNamespace(
            id=uuid4(),
            applied_at=datetime(2054, 9, day, 14, 5, tzinfo=UTC),
            replaced_at=replaced and datetime(2054, 9, replaced, 9, 30, tzinfo=UTC),
            by_operator=operator,
        ),
        "current": False,
        "actor": by and Actor(by),
    }


def chosen(entry, listed, at=0, *, current=False, more=0):
    """What the page says around the version at ``at`` of ``listed``."""
    return {
        "entry": entry,
        "version": listed[at]["version"],
        "current": current,
        "listed": listed,
        "more": more,
        "change_url": "/content-catalog",
    }


def history(context, admin, *, entries=(), removed=(), shown=None, **values):
    """Content history for an archived campaign, or the version ``shown``."""
    return render_to_string(
        "stewardship/content-history.html",
        context
        | {
            "admin_chrome": admin,
            "campaign": {
                "pk": uuid4(),
                "state": "archived",
                "active_configuration": {"name": "Prior campaign"},
            },
            "entries": entries,
            "removed": removed,
            "selected": shown
            and {"id": shown["version"].id, "values": values.pop("values", {})},
            "chosen": shown,
        }
        | values,
    )


def _editor(context, admin, slot="reminder", **values):
    """A saved email's editor (a Reminder's by default), ``values`` over it."""
    form = ContentForm(
        kind="email",
        slot=slot,
        initial={
            "base_digest": "a" * 64,
            "subject": "Please respond",
            "html": SAVED,
            "generate_text": True,
        },
    )
    return render_to_string(
        "stewardship/content-settings.html",
        context
        | {
            "admin_chrome": admin,
            "campaign": {
                "pk": uuid4(),
                "active_configuration": {"name": "Sample campaign"},
            },
            "label": "Reminder",
            "visual": sanitize_html(SAVED),
            "form": form,
            "change_gate": True,
            "post_url": "/content-editor-post",
            "catalog_url": "/content-catalog",
            "default_url": "/content-editor-default",
            "saved": True,
        }
        | values,
    )


def components(context, admin):
    """Every page above, keyed by the path it is fetched at."""
    applied = datetime(2054, 9, 20, 14, 5, tzinfo=UTC)
    welcome = {"id": uuid4(), "label": "Family welcome", "subject": None}
    entries = [
        welcome,
        {
            "id": uuid4(),
            "label": "Initial invitation",
            "subject": "Please respond",
            "earlier": 2,
            "applied_at": applied,
        },
        {"id": uuid4(), "label": "Confirmation email", "subject": "Thank you"},
    ]
    gone = {
        "id": uuid4(),
        "label": "Reminder",
        "subject": "Last call",
        "removed": True,
        "applied_at": applied,
    }
    versions = [
        version(20) | {"current": True},
        version(12, by="ben@example.org", replaced=20),
        version(3, by=None, replaced=12, operator=True),
    ]
    saved = {
        "kind": "email",
        "subject": "Please respond",
        "html": "<p>Hello {{ family_name }}. Please respond by Friday.</p>"
        '<p><strong><a href="{{ family_url }}">Open the form</a></strong></p>',
        "text": f"Hello {{{{ family_name }}}}.\n\n{LONG_LINE}",
    }
    email = {
        "subject": "Please respond",
        # With a button, its words partly a marked sample value (#3357).
        "html": "<p>Hello Sample Family. Please respond by Friday.</p>"
        '<p><strong><a href="https://example.org/" rel="noopener noreferrer">Open the '
        'form of <mark title="The Family\'s own name">Sample Family</mark></a>'
        "</strong></p>",
        "text": f"Hello Sample Family.\n\n{LONG_LINE}",
    }
    families = {
        "form": FamilyTestForm(),
        "families": [],
        "confirm": None,
        "sendable": False,
        "unavailable": "Campaign work is in progress.",
        "items": [],
        "refresh": False,
        "refresh_url": FAMILY_NOTICES,
        "held": True,
        "sent": {"count": 2, "key": "sent", "revision": "sent"},
    }
    pages = {
        HISTORY: history(context, admin, entries=entries, removed=[gone]),
        HISTORY_EMPTY: history(context, admin),
        HISTORY_EMAIL: history(
            context,
            admin,
            shown=chosen(entries[1], versions, 1),
            sample=email,
            values=saved,
        ),
        HISTORY_CURRENT: history(
            context,
            admin,
            shown=chosen(welcome, [version(3) | {"current": True}], current=True),
            sample={"html": "<p>Hello</p>", "text": "Hello", "subject": None},
            values={"kind": "page", "subject": None, "html": "<p>Hello</p>"},
        ),
        HISTORY_GONE: history(
            context, admin, shown=chosen(gone, versions[1:2]), values=saved
        ),
        EDITOR_DEFAULT: _editor(context, admin, started_from_default=True),
        EDITOR_STALE: _editor(
            context,
            admin,
            stale=SimpleNamespace(
                blocked=False, removed=["<style>"], lost=["{{ family_name }}"]
            ),
        ),
        EDITOR_BLOCKED: _editor(
            context,
            admin,
            stale=SimpleNamespace(
                blocked=True, removed=["<style>"], lost=["{{ family_code }}"]
            ),
            refusal={
                "message": "This email is used by a mail schedule.",
                "fix": "Choose another email for that schedule first.",
                "link": "/schedules",
                "link_label": "Open Dates and mail schedules",
            },
        ),
        EDITOR_INITIAL: _editor(
            context,
            admin,
            slot="initial",
            label="Initial invitation",
        ),
        EDITOR_HELP: _editor(
            context,
            admin | {"page_help": rendering.topic_url("pages-and-emails")},
        ),
        FAMILY_NOTICES: family_tests_page(
            context, admin, epoch_ready=False, **families
        ),
        FAMILY_LINKS: family_tests_page(
            context,
            admin,
            links_ready=False,
            **families | {"refresh_url": FAMILY_LINKS},
        ),
    }
    return {path: ("text/html", body) for path, body in pages.items()}
