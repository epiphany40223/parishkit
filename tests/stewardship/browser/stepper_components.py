"""The Campaign setup stepper on a campaign page (#142 slice 4).

``PATH`` is Share options for a Financial stewardship Testing draft, drawn
with the stepper the chrome gives it: Campaign settings completed (by
creating the campaign), Share options current. Its Apply follows the real
review dialog flow (``settings_components``' Share options pages, #750):
``REVIEW`` is the Review's dialog fragment, ``POSTS`` answers Apply with
``APPLIED`` (Change status, applied, offering Continue), and the dialog then
redraws the page's regions from ``SETTLED``: the page again, with Share
options completed, so the stepper's Next reads Continue to the next step.

Continue (#1404) posts to its real address, answered with a redirect to
``CONTENT``, Pages and emails with that step current;
``EDITOR`` is its editor, a sub-page whose action row is Return to Pages and
emails.

``DIRECT`` is the same Share options as the campaign wizard draws it
(#1404 PR 4): no Save of its own, the action row's Save and continue saving
the form directly. Its save posts to ``DIRECT`` itself, answered with
``APPLIED``; its next step is ``CONTENT``, where the saved status line shows.
``DIRECT_RETRY`` is the same page whose save is answered with
``campaign_settings_components.NOT_APPLIED`` (a change the installer
refused), so the page stays. ``DIRECT_SETTINGS`` is Campaign settings as the
wizard draws it, Financial stewardship on, with the Make changes, Review,
Apply step indicator the view places (which the template leaves out inside
the wizard, #2976), saving to itself (answered with
``APPLIED``) and going on to ``CONTENT``; ``DIRECT_SETTINGS_REFUSED`` is that
page drawn again with the campaign name's error, which a test answers a save
with (status 400). ``DIRECT_SETTINGS_EMPTY`` is that page for a draft saved
with Ministry stewardship on and no Ministry (#3787), and
``DIRECT_SETTINGS_LEFT_OUT`` for one whose Family form leaves out a page's
saved text (#4191).
``DIRECT_MINISTRIES`` is that page whose save changed the Included Ministries:
``APPLIED_MINISTRIES`` names them (``MINISTRIES_LINE``, #4054).

The sub-pages that save directly (#1404 PR 4b): ``EDITOR_DIRECT`` is the
editor as the wizard draws it, saving to itself (answered with ``APPLIED``)
and going back to ``CONTENT``; ``EDITOR_DIRECT_REFUSED`` is that editor drawn
again with its HTML refused for an unknown placeholder, and its summary (a
test answers a save with it, status 400). ``NEW_DIRECT`` and ``EDIT_DIRECT``
are New and Edit scheduled email as the wizard draws them, saving to
themselves (``APPLIED``) and going back to ``SCHEDULES``, Dates and mail
schedules with its stepper.

``LOAD`` is step 2, Load ParishSoft data (#1404 PR 5): Refresh from
ParishSoft with the stepper current on it and no load started yet;
``LOAD_FAILED`` is the same after a failed load (Try again), ``LOADING``
is either one's in-place answer once a load is requested (no button, no
Continue), and ``LOADED`` the page once the load has brought the
campaign's Families, whose action row offers Continue to Share options.
Its Refresh now (#4192) is answered with ``REFRESHING``; ``REFRESHED`` is
the page once that run ended well (newer data, more Families) and
``REFRESH_FAILED`` once it did not, polled as ``LATER_RUNNING``,
``LATER_DONE`` and ``LATER_FAILED``; ``REFRESH_FAILED_CHANGED`` failed
with the longest cause and advice. ``LOADED_LOSS`` warns of many fewer
Families, and ``REREAD`` is ``REFRESHED`` as the page's own re-read
gets it, with that warning's region empty.
While loading, the step polls ``LOAD_RUN``'s passive status
(``LOAD_STATUS`` with ?view=load), answered by ``LOAD_STATUS_RUNNING`` and
then ``LOAD_STATUS_DONE``; ``LOAD_STATUS_QUEUED`` is that status while the
run still waits for a worker, and ``LOAD_STATUS_STARTED`` once a worker
has begun the download (#1916). ``LOAD_AWAITED`` is the step just after
Create the campaign, before the load the system starts for it is requested
(#1951): loading with no run, polling the step's own passive status
(``AWAITED_STATUS``), answered by ``LOAD_AWAITED_STATUS`` while still
waiting and ``LOAD_OFFER_STATUS`` once the wait ended with no load. Its
form posts to the real refresh address, which another component already
answers, so the test answers that POST (and the in-place re-read once the
run ends) itself.

``EDITOR_KEEP`` is that editor opened on a listed item (#1404 PR 6b): its
action row also holds Keep as is and go back, posting to the step
Continue's real address (answered with ``CONTENT``), and its Save and go
back saves to itself (``APPLIED``). ``CONTENT_FROM_FILE`` is Pages and emails of
a campaign from last year's file (#527). ``CONTENT`` lists the welcome page as
kept as is, with the row id both return to.

``SUGGESTED`` is Dates and mail schedules as the wizard draws it for a
campaign with no schedule saved (#1404 PR 6a): the suggested schedules,
"Not saved yet", whose Add these schedules and continue posts the page's
version and request key to ``SUGGESTED`` itself (answered with ``APPLIED``)
and goes on to ``CONTENT``. ``SUGGESTED_PASSED`` is the same page once the
Initial invitation's send time has passed: nothing is suggested, so the
panel and Add are left out and only Continue without schedules for now
remains. ``SUGGESTED`` also lists the suggested report emails (#2038),
ticked with no time; ``SUGGESTED_LAST`` has last
year's of both (#527); ``SUGGESTED_REFUSED`` is the page a refused save
draws again (status 400 in the real view), the Daily report's time
missing and the Weekly's typed, which the browser test answers a save
with.

Each page whose real view places the change flow (Share options, Campaign
settings, the editor, New and Edit scheduled email, and Dates and mail
schedules' date-change page) carries its Make changes, Review, Apply steps
(``CHANGE_FLOW``) as that view does, so the template alone decides that a
page inside the wizard draws only the stepper (#2976). ``DATES_STEP`` is
the date-change page with a later end date proposed, as the wizard draws
it on the Dates and mail schedules step; ``DATES_STEP_REFUSED`` is that
page as a refused Review draws it again. ``SHARE_OUTSIDE``,
``SETTINGS_OUTSIDE``, ``EDITOR_OUTSIDE``, ``NEW_OUTSIDE`` and
``DATES_OUTSIDE`` are the same Share options, Campaign settings, editor,
New scheduled email and date-change page drawn outside the wizard (no
stepper), where the flow's steps stay.
"""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

from django.http import QueryDict
from django.template.loader import render_to_string
from django.urls import reverse

from parishkit.stewardship.accounts import (
    admin_navigation,
    campaign_setup_mailings,
    campaign_wizard,
    schedule_suggestions,
    suggested_reports,
)
from parishkit.stewardship.accounts.admin_editing import summary_errors
from parishkit.stewardship.accounts.campaign_preview import ministries_words
from parishkit.stewardship.accounts.campaign_setup_reader import mailings
from parishkit.stewardship.accounts.campaign_views import offer_mending
from parishkit.stewardship.accounts.content_forms import (
    PLAIN_TEXT_LEFT,
    ContentForm,
)
from parishkit.stewardship.accounts.content_tabs import content_tabs, outcome_id
from parishkit.stewardship.accounts.left_out_texts import left_out_words
from parishkit.stewardship.accounts.option_editing import option_changes
from parishkit.stewardship.accounts.page_order import page_list
from parishkit.stewardship.accounts.schedule_forms import email_names
from parishkit.stewardship.accounts.schedule_table import SORTING
from parishkit.stewardship.accounts.share_forms import (
    ShareOptions,
    default_share_options,
)
from parishkit.stewardship.source.data_age import Connection
from parishkit.stewardship.source.failure_notice import ChangedNotice
from parishkit.stewardship.source.families_lost import FamiliesLost
from parishkit.stewardship.source.refresh_status import FullRefreshStatus
from parishkit.stewardship.web.tables import whole_table

from ..campaign_setup_example import SAMPLE
from . import schedule_list_components as schedule_pages
from .campaign_settings_components import NOT_APPLIED, VALUES, _form
from .content_catalog_components import ORDER_VALUES, new_page_values
from .settings_components import share_preview_words

PATH = "/campaign-stepper"
REVIEW = "/campaign-stepper-review"
APPLIED = "/campaign-stepper-applied"
SETTLED = "/campaign-stepper-settled"
REQUEST = UUID("14200000-0000-4000-8000-000000000142")
TEST_URL = "/admin/campaign/content/test/00000000-0000-0000-0000-000000001522/"
# Not Pages and emails' real address, which other component tests follow
# from the menu to a page of their own.
CONTENT = "/campaign-stepper-content"
CONTENT_FROM_FILE = "/campaign-stepper-content-from-file"
# Add a page (#1063) in that step.
ADD_PAGE = "/campaign-stepper-page-add"
EDITOR = "/campaign-stepper-editor"
DIRECT = "/campaign-stepper-direct"
DIRECT_RETRY = "/campaign-stepper-direct-retry"
DIRECT_SETTINGS = "/campaign-stepper-direct-settings"
DIRECT_SETTINGS_REFUSED = "/campaign-stepper-direct-settings-refused"
DIRECT_SETTINGS_EMPTY = "/campaign-stepper-direct-settings-empty"
DIRECT_SETTINGS_LEFT_OUT = "/campaign-stepper-direct-settings-left-out"
DIRECT_MINISTRIES = "/campaign-stepper-direct-ministries"
APPLIED_MINISTRIES = "/campaign-stepper-applied-ministries"
# Seven names left and one came: the longest usual line, with a name to escape.
MINISTRIES_LINE = ministries_words(
    [
        "Altar servers",
        "Bereavement & <b>meals</b>",
        "Children's Liturgy of the Word",
        "Eucharistic ministers",
        "Food pantry",
        "Greeters",
        "Hospitality",
    ],
    ["Prayer shawl ministry"],
)
EDITOR_DIRECT = "/campaign-stepper-editor-direct"
EDITOR_DIRECT_REFUSED = "/campaign-stepper-editor-direct-refused"
# The editor whose save leaves an email's hand-written plain text (#4400).
EDITOR_DIRECT_PLAIN = "/campaign-stepper-editor-direct-plain"
APPLIED_PLAIN = "/campaign-stepper-applied-plain"
EDITOR_KEEP = "/campaign-stepper-editor-keep"
SCHEDULES = "/campaign-stepper-schedules"
NEW_DIRECT = "/campaign-stepper-new-direct"
EDIT_DIRECT = "/campaign-stepper-edit-direct"
SUGGESTED = "/campaign-stepper-suggested"
SUGGESTED_LAST = "/campaign-stepper-suggested-last-year"
SUGGESTED_PASSED = "/campaign-stepper-suggested-passed"
SUGGESTED_REFUSED = "/campaign-stepper-suggested-refused"
SHARE_OUTSIDE = "/campaign-stepper-share-outside"
SETTINGS_OUTSIDE = "/campaign-stepper-settings-outside"
EDITOR_OUTSIDE = "/campaign-stepper-editor-outside"
NEW_OUTSIDE = "/campaign-stepper-new-outside"
DATES_STEP = "/campaign-stepper-dates"
DATES_STEP_REFUSED = "/campaign-stepper-dates-refused"
DATES_OUTSIDE = "/campaign-stepper-dates-outside"
# The change flow's steps at Make changes, as the views that place it draw them.
CHANGE_FLOW = admin_navigation.steps(SimpleNamespace(flow="change", step="edit"))
# Campaign settings with Financial stewardship on, complete.
FINANCIAL_VALUES = VALUES | {
    "financial_enabled": True,
    "financial_start": "2055-01-01",
    "financial_end": "2055-12-31",
    "comparison_start": "2054-01-01",
    "comparison_end": "2054-12-31",
    "fund_duids": ["12"],
    "comparison_fund_duids": ["12"],
}
LOAD = "/campaign-stepper-load"
LOAD_FAILED = "/campaign-stepper-load-failed"
LOADING = "/campaign-stepper-loading"
LOADED = "/campaign-stepper-loaded"
LOAD_EMPTY = "/campaign-stepper-load-empty"
REFRESHING = "/campaign-stepper-refreshing"
REFRESHED = "/campaign-stepper-refreshed"
LOADED_LOSS = "/campaign-stepper-loaded-loss"
REREAD = "/campaign-stepper-reread"
REFRESH_FAILED = "/campaign-stepper-refresh-failed"
REFRESH_FAILED_CHANGED = "/campaign-stepper-refresh-failed-changed"
LATER_RUNNING = "/campaign-stepper-later-running"
LATER_DONE = "/campaign-stepper-later-done"
LATER_FAILED = "/campaign-stepper-later-failed"
LOAD_RUN = UUID(int=1405)
LOAD_STATUS = reverse("admin:background_task_status", args=[LOAD_RUN])
LOAD_STATUS_QUEUED = "/campaign-stepper-load-status-queued"
LOAD_STATUS_STARTED = "/campaign-stepper-load-status-started"
LOAD_STATUS_RUNNING = "/campaign-stepper-load-status-running"
LOAD_STATUS_DONE = "/campaign-stepper-load-status-done"
LOAD_STATUS_EMPTY = "/campaign-stepper-load-status-empty"
LOAD_AWAITED = "/campaign-stepper-load-awaited"
AWAITED_STATUS = reverse("admin:campaign_load_status")
LOAD_AWAITED_STATUS = "/campaign-stepper-load-awaited-status"
LOAD_OFFER_STATUS = "/campaign-stepper-load-offer-status"
# The run waiting to retry, then failed for good, because ParishSoft's data
# changed while it was downloaded (#2911), and the page re-read after that.
LOAD_STATUS_RETRY = "/campaign-stepper-load-status-retry"
LOAD_STATUS_FAILED_CHANGED = "/campaign-stepper-load-status-failed-changed"
LOAD_FAILED_CHANGED = "/campaign-stepper-load-failed-changed"
# The retry's next attempt, as the notice gives it (a UTC instant the page
# shows in the browser's time zone).
RETRY_AT = "2026-12-09T17:32:00+00:00"
POSTS = {
    PATH: (303, APPLIED, ""),
    DIRECT: (303, APPLIED, ""),
    DIRECT_RETRY: (303, NOT_APPLIED, ""),
    DIRECT_SETTINGS: (303, APPLIED, ""),
    DIRECT_MINISTRIES: (303, APPLIED_MINISTRIES, ""),
    EDITOR_DIRECT: (303, APPLIED, ""),
    EDITOR_DIRECT_PLAIN: (303, APPLIED_PLAIN, ""),
    EDITOR_KEEP: (303, APPLIED, ""),
    NEW_DIRECT: (303, APPLIED, ""),
    EDIT_DIRECT: (303, APPLIED, ""),
    SUGGESTED: (303, APPLIED, ""),
    SUGGESTED_LAST: (303, APPLIED, ""),
    SUGGESTED_PASSED: (303, APPLIED, ""),
    reverse("admin:campaign_step_continue"): (303, CONTENT, ""),
}


def last_year(emails):
    """The example file's mailings, sent by the page's own ``emails``."""
    value = json.loads(SAMPLE.read_bytes())
    # After this campaign's end, and a block that no release has.
    value["campaign"]["end_date"] = "2054-11-30"
    value["schedules"][2]["date"] = "2054-11-20"
    value["reports"][1]["blocks"].append(
        {"block": "horoscope", "version": 1, "options": {}}
    )
    value["reports"][1]["schedule"]["until"] = "first_send_after_campaign_end"
    keys = ("email.initial.1", "email.reminder.1", "email.reminder.2")
    ids = {key: row["id"] for key, row in zip(keys, emails, strict=True)}
    return campaign_setup_mailings.LastYear(mailings(json.dumps(value).encode()), ids)


def components(context, admin):
    """Share options with the Campaign setup stepper, through Apply."""
    options = default_share_options()
    renamed = [dict(options[0], label="Renamed option"), *options[1:]]

    def stepper(done, current="share_options", sub=False, direct=False, back=None):
        """The stepper on ``current`` with ``done`` completed.

        A ``direct`` one goes on to ``CONTENT``, the component Pages and
        emails, rather than the real address; a direct sub-page goes back to
        ``back``, its step's component page.
        """
        wizard = campaign_wizard.build(
            True, current, done=done, mail_test_url=TEST_URL, sub=sub, direct=direct
        )
        if direct and sub:
            steps = tuple(
                replace(step, url=back) if step.current else step
                for step in wizard.steps
            )
            wizard = replace(wizard, steps=steps)
        elif direct:
            wizard = replace(wizard, upcoming=replace(wizard.upcoming, url=CONTENT))
        return wizard

    def content(template, values, sub=False, direct=False, wizard=True):
        """A Pages and emails page (``sub``: its editor), Share options kept.

        A ``direct`` editor saves directly and goes back to ``CONTENT``. The
        editor carries the change flow its view places; without ``wizard``
        it is drawn outside the Campaign setup wizard.
        """
        chrome = admin | {
            "campaign_wizard": stepper(
                {"settings", "share_options"}, "content", sub, direct, back=CONTENT
            )
            if wizard
            else None,
            "flow_steps": CHANGE_FLOW if sub else [],
        }
        return (
            "text/html",
            render_to_string(
                f"stewardship/{template}",
                context
                | values
                | {
                    "admin_chrome": chrome,
                    "campaign": {
                        "pk": uuid4(),
                        "active_configuration": {"name": "Sample campaign"},
                    },
                },
            ),
        )

    def share(
        done, previous=options, digest="a" * 64, direct=False, page=None, wizard=True
    ):
        """Share options with its stepper, saved as ``previous``.

        ``page`` is where the form posts (``DIRECT`` or ``PATH`` by default).
        It carries the change flow its view places; without ``wizard`` it is
        drawn outside the Campaign setup wizard.
        """
        page = page or (DIRECT if direct else PATH)
        return (
            "text/html",
            render_to_string(
                "stewardship/share-settings.html",
                context
                | {
                    "admin_chrome": admin
                    | {
                        "campaign_wizard": stepper(done, direct=direct)
                        if wizard
                        else None,
                        "flow_steps": CHANGE_FLOW,
                    },
                    "campaign": {
                        "pk": uuid4(),
                        "active_configuration": {"name": "Sample campaign"},
                    },
                    "base_digest": digest,
                    "formset": ShareOptions(prefix="options", previous=previous),
                    "preview_words": share_preview_words(),
                    "page_url": page,
                    "refresh_url": page if direct else SETTLED,
                },
            ),
        )

    def settings(form, wizard=True, page=DIRECT_SETTINGS, left_out=()):
        """Campaign settings as the wizard draws it, saving to itself (or,
        without ``wizard``, drawn outside it); ``left_out`` as in
        ``campaign_settings_components``."""
        if left_out:
            offer_mending(form)
        return (
            "text/html",
            render_to_string(
                "stewardship/campaign-settings.html",
                context
                | {
                    "admin_chrome": admin
                    | {
                        "campaign_wizard": stepper(set(), "settings", direct=True)
                        if wizard
                        else None,
                        "flow_steps": CHANGE_FLOW,
                    },
                    "campaign": {
                        "pk": uuid4(),
                        "state": "draft",
                        "active_configuration": {"name": "Sample campaign"},
                    },
                    "form": form,
                    "left_out": left_out_words(left_out) if left_out else None,
                    "editable": True,
                    "open": True,
                    "page_url": page,
                    "refresh_url": page,
                    "errors": summary_errors(form) if form.is_bound else [],
                },
            ),
        )

    def editor(form, post_url):
        """The editor's values: its saved welcome page, or ``form``.

        Its change gate holds Save and go back while the saved page is shown
        (``content_views._page``'s ``change_gate``); a refused save drawn
        with its posts is saved as it is, so it is not gated.
        """
        return {
            "label": "Welcome page",
            "visual": "<p>Welcome</p>",
            "placeholders": ["family_name"],
            "form": form,
            "post_url": post_url,
            "change_gate": not form.is_bound,
            "errors": summary_errors(form) if form.is_bound else [],
        }

    welcome = {"base_digest": "a" * 64, "html": "<p>Welcome</p>"}
    # A placeholder the editor does not support: refused at its field.
    unknown = ContentForm(
        welcome
        | {"html": "<p>Welcome {{ unknown }}</p>", "generate_text": "on", "text": ""},
        kind="page",
        slot="welcome",
    )
    assert not unknown.is_valid()

    def schedule(values, path, schedule_row=None, current="schedules", wizard=True):
        """New or Edit scheduled email inside the wizard, going back to
        ``SCHEDULES``; or (``current`` None) that list with its stepper.
        New and Edit carry the change flow their view places; without
        ``wizard`` they are drawn outside the Campaign setup wizard."""
        done = {"settings", "share_options", "content"}
        chrome = admin | {
            "campaign_wizard": stepper(
                done, "schedules", sub=current is not None, direct=True, back=SCHEDULES
            )
            if current
            else stepper(done, "schedules"),
            "flow_steps": CHANGE_FLOW if current else [],
        }
        if not wizard:
            chrome["campaign_wizard"] = None
        owner, emails, rows = schedule_pages._data()
        if current is None:
            return schedule_pages._list(
                values | {"admin_chrome": chrome}, owner, emails, rows
            )
        return schedule_pages._entry(
            values | {"admin_chrome": chrome},
            owner,
            emails,
            rows,
            schedule_row=rows[1] if schedule_row else None,
            post_url=path,
        )

    def dates(wizard=True, refused=False):
        """Dates and mail schedules' date-change page, carrying the change
        flow its view places: on the wizard's step, or without ``wizard``
        outside it; ``refused`` draws it as a refused Review answers."""
        chrome = admin | {
            "campaign_wizard": stepper(
                {"settings", "share_options", "content"}, "schedules"
            )
            if wizard
            else None,
            "flow_steps": CHANGE_FLOW,
        }
        owner, emails, rows = schedule_pages._data()
        values = context | {"admin_chrome": chrome}
        return (
            "text/html",
            schedule_pages._dates_refused(values, owner, emails, rows)
            if refused
            else schedule_pages._dates(
                values, owner, emails, rows, post_url=DATES_STEP
            ),
        )

    def suggested(
        path=SUGGESTED,
        now=datetime(2054, 9, 1, tzinfo=UTC),
        posted=None,
        from_file=False,
    ):
        """Dates and mail schedules proposing its suggested schedules.

        No schedule is saved, so the wizard suggests (#1404 PR 6a); its Add
        these schedules and continue posts to ``SUGGESTED`` and goes on to
        ``CONTENT``. With ``now`` past the Initial invitation's send time
        nothing is suggested, as the wizard decides from the same rule.
        The suggested report emails (#2038) are drawn from ``posted``, a
        refused save's fields, or unbound. ``from_file`` gives last year's of both
        (#527), one reminder and one block of which don't come along.
        """
        owner, emails, _rows = schedule_pages._data()
        last = last_year(emails) if from_file else None
        rows = schedule_suggestions.rows(
            owner["values"], emails, owner["id"], now, email_names(emails), last
        )
        theirs = None
        if last:
            theirs, _left = campaign_setup_mailings.reports(
                last, owner["values"], owner["id"], now
            )
        reports = suggested_reports.SuggestedReports(
            posted,
            last=theirs,
            keys=suggested_reports.offered([], owner["id"], theirs),
            campaign=owner["values"],
            campaign_id=owner["id"],
            now=now,
        )
        if posted is not None:
            assert not reports.is_valid()
        wizard = campaign_wizard.build(
            True,
            "schedules",
            done={"settings", "share_options", "content"},
            mail_test_url=TEST_URL,
            no_schedules=True,
            suggest=bool(rows),
        )
        wizard = replace(wizard, upcoming=replace(wizard.upcoming, url=CONTENT))
        return (
            "text/html",
            render_to_string(
                "stewardship/schedule-settings.html",
                context
                | {
                    "admin_chrome": admin | {"campaign_wizard": wizard},
                    "campaign": {
                        "pk": owner["id"],
                        "active_configuration": owner["values"],
                    },
                    "values": owner["values"],
                    "editable": True,
                    "base_digest": "a" * 64,
                    "table": whole_table([], sorting=SORTING, sort="when"),
                    "refresh_url": path,
                    "new_url": schedule_pages.NEW,
                    "delete_url": schedule_pages.DELETE,
                    "suggested": rows,
                    "suggested_reports": suggested_reports.rows(reports)
                    if rows
                    else [],
                    "timed_reports": not from_file,
                    "last_year": from_file,
                    "from_file": from_file,
                    "not_offered": campaign_setup_mailings.not_offered(
                        last, owner["values"], owner["id"], now
                    )
                    if last
                    else (),
                    "suggested_url": path,
                },
            ),
        )

    def catalog(*, from_file=False):
        """Pages and emails, for a campaign made by hand or from last year's file."""
        return content(
            "content-catalog.html",
            {
                "tabs": content_tabs(CONTENT, {}),
                "outcome_id": outcome_id("form"),
                "from_file": from_file,
                "page_list": page_list(
                    ORDER_VALUES,
                    [
                        {
                            "slot": "welcome",
                            "label": "Welcome page",
                            "url": EDITOR_KEEP,
                            "state": "default",
                            "kept": True,
                            "row_id": "content-page-welcome",
                        }
                    ],
                    movable=True,
                ),
                "order_url": CONTENT,
                "add_url": CONTENT,
                "emails": [],
                "base_digest": "a" * 64,
                "refresh_url": CONTENT,
            },
        )

    refused = _form(FINANCIAL_VALUES, data=FINANCIAL_VALUES | {"name": ""})
    refused.is_valid()
    now = context["server_now"]

    def load(state, notice=None, *, later=None, families=1234, age=1, **values):
        """Load ParishSoft data with the campaign's data ``state`` (PR 5):
        offer, loading (the run just queued), awaited (loading, before the
        system's own load is requested, #1951), failed (in Save the
        downloaded records), empty (loaded, no Families matched) or None,
        loaded with ``families`` Families, its data ``age`` minutes old;
        ``notice`` the run's changed-data notice (#2911); ``later`` how a
        refresh after the load stands (#4192); ``values`` more of the
        page's own values."""
        task = {"failed": UUID(int=1404), "loading": LOAD_RUN, "empty": LOAD_RUN}.get(
            state
        )
        if later:
            task = LOAD_RUN
        progress = {"failed": ("staging", 10, 40), "loading": ("unspecified", 0, 0)}
        progress |= {"kept": progress["failed"], "refreshing": progress["loading"]}
        if state == "awaited":
            state = "loading"
        chrome = admin | {
            "campaign_wizard": campaign_wizard.build(
                True,
                "load",
                done={"settings"} | (set() if state else {"load"}),
                mail_test_url=TEST_URL,
                load=state,
                load_task=task,
                load_progress=progress.get(state or later),
                load_notice=notice,
                families=None if state else families,
                later=later,
            )
        }
        return (
            "text/html",
            render_to_string(
                "stewardship/source-refresh.html",
                context
                | {
                    "admin_chrome": chrome,
                    "pending": {"running": False, "waiting": False},
                    "request_key": uuid4(),
                    "full_refresh": FullRefreshStatus(
                        now,
                        None,
                        False,
                        full_started_at=now - timedelta(minutes=age),
                        data_as_of=now - timedelta(minutes=age),
                        connection=Connection("working", now),
                    ),
                }
                | values,
            ),
        )

    def load_status(state, phase, families=True, notice=None, later=False):
        """The step's polled status for its run in ``state`` at ``phase``,
        with its changed-data ``notice`` (#2911)."""
        task = {
            "id": str(LOAD_RUN),
            "state": state,
            "progress": {"phase": phase, "current": 1000, "total": 4000},
        }
        return (
            "text/html",
            render_to_string(
                "stewardship/campaign-load-status.html",
                campaign_wizard.load_status(
                    task, families=families, notice=notice, later=later
                ),
            ),
        )

    def awaited_status(state):
        """The step's own passive status with no run yet, in ``state`` (#1951)."""
        return (
            "text/html",
            render_to_string(
                "stewardship/campaign-load-status.html",
                {
                    "load": state,
                    "stages": campaign_wizard.load_stages(state, None),
                    "polled": True,
                },
            ),
        )

    applied = SimpleNamespace(state="applied", request_id=REQUEST, failure_code="")
    return {
        LOAD: load("offer"),
        LOAD_FAILED: load("failed"),
        LOADING: load("loading"),
        LOADED: load(None),
        LOAD_EMPTY: load("empty"),
        REFRESHING: load(None, later="refreshing"),
        REFRESHED: load(None, families=1240, age=0),
        REREAD: load(None, families=1240, age=0, reread=True),
        LOADED_LOSS: load(
            None, families=1240, families_lost=FamiliesLost(1360, 1240, now)
        ),
        REFRESH_FAILED: load(None, later="kept"),
        REFRESH_FAILED_CHANGED: load(
            None,
            ChangedNotice(False, attempts=5, reference=True),
            later="kept",
        ),
        LATER_RUNNING: load_status("running", "staging", later=True),
        LATER_DONE: load_status("succeeded", "promoting", later=True),
        LATER_FAILED: load_status("failed", "staging", later=True),
        LOAD_AWAITED: load("awaited"),
        LOAD_AWAITED_STATUS: awaited_status("loading"),
        LOAD_OFFER_STATUS: awaited_status("offer"),
        LOAD_STATUS_QUEUED: load_status("queued", "unspecified"),
        LOAD_STATUS_STARTED: load_status("running", "fetching"),
        LOAD_STATUS_RUNNING: load_status("running", "staging"),
        LOAD_STATUS_DONE: load_status("succeeded", "promoting"),
        LOAD_STATUS_EMPTY: load_status("succeeded", "promoting", families=False),
        LOAD_STATUS_RETRY: load_status(
            "retry_wait",
            "fetching",
            notice=ChangedNotice(True, attempt=3, limit=5, at=RETRY_AT),
        ),
        LOAD_STATUS_FAILED_CHANGED: load_status(
            "failed", "fetching", notice=ChangedNotice(False, attempts=5)
        ),
        LOAD_FAILED_CHANGED: load("failed", ChangedNotice(False, attempts=5)),
        PATH: share({"settings"}),
        DIRECT: share({"settings"}, direct=True),
        DIRECT_RETRY: share({"settings"}, direct=True, page=DIRECT_RETRY),
        DIRECT_SETTINGS: settings(_form(FINANCIAL_VALUES)),
        DIRECT_MINISTRIES: settings(_form(FINANCIAL_VALUES), page=DIRECT_MINISTRIES),
        APPLIED_MINISTRIES: (
            "text/html",
            render_to_string(
                "stewardship/configuration-request.html",
                context
                | {
                    "admin_chrome": admin,
                    "receipt": applied,
                    "ministries": MINISTRIES_LINE,
                },
            ),
        ),
        DIRECT_SETTINGS_REFUSED: settings(refused),
        DIRECT_SETTINGS_EMPTY: settings(_form(FINANCIAL_VALUES | {"ministry": True})),
        DIRECT_SETTINGS_LEFT_OUT: settings(
            _form(FINANCIAL_VALUES),
            page=DIRECT_SETTINGS_LEFT_OUT,
            left_out=("additional",),
        ),
        CONTENT: catalog(),
        CONTENT_FROM_FILE: catalog(from_file=True),
        EDITOR: content(
            "content-settings.html",
            {
                "label": "Welcome page",
                "visual": "<p>Welcome</p>",
                "placeholders": ["family_name"],
                "form": ContentForm(
                    kind="page",
                    slot="welcome",
                    initial={"base_digest": "a" * 64, "html": "<p>Welcome</p>"},
                ),
                "post_url": EDITOR,
            },
            sub=True,
        ),
        EDITOR_DIRECT: content(
            "content-settings.html",
            editor(
                ContentForm(kind="page", slot="welcome", initial=welcome),
                EDITOR_DIRECT,
            ),
            sub=True,
            direct=True,
        ),
        EDITOR_DIRECT_PLAIN: content(
            "content-settings.html",
            editor(
                ContentForm(kind="page", slot="welcome", initial=welcome),
                EDITOR_DIRECT_PLAIN,
            ),
            sub=True,
            direct=True,
        ),
        APPLIED_PLAIN: (
            "text/html",
            render_to_string(
                "stewardship/configuration-request.html",
                context
                | {
                    "admin_chrome": admin,
                    "receipt": applied,
                    "plain_text": PLAIN_TEXT_LEFT,
                },
            ),
        ),
        ADD_PAGE: content("own-page-add.html", new_page_values(), sub=True),
        EDITOR_KEEP: content(
            "content-settings.html",
            editor(
                ContentForm(kind="page", slot="welcome", initial=welcome),
                EDITOR_KEEP,
            )
            | {
                "keep_item": {"item": "page:welcome", "focus": "content-page-welcome"},
                "save_focus": "content-page-welcome",
            },
            sub=True,
            direct=True,
        ),
        EDITOR_OUTSIDE: content(
            "content-settings.html",
            editor(
                ContentForm(kind="page", slot="welcome", initial=welcome),
                EDITOR_OUTSIDE,
            ),
            sub=True,
            wizard=False,
        ),
        EDITOR_DIRECT_REFUSED: content(
            "content-settings.html",
            editor(unknown, EDITOR_DIRECT),
            sub=True,
            direct=True,
        ),
        SCHEDULES: schedule(context, SCHEDULES, current=None),
        NEW_OUTSIDE: schedule(context, NEW_OUTSIDE, wizard=False),
        SHARE_OUTSIDE: share({"settings"}, page=SHARE_OUTSIDE, wizard=False),
        SETTINGS_OUTSIDE: settings(_form(FINANCIAL_VALUES), wizard=False),
        DATES_STEP: dates(),
        DATES_STEP_REFUSED: dates(refused=True),
        DATES_OUTSIDE: dates(wizard=False),
        NEW_DIRECT: schedule(context, NEW_DIRECT),
        EDIT_DIRECT: schedule(context, EDIT_DIRECT, schedule_row=True),
        SUGGESTED: suggested(),
        SUGGESTED_LAST: suggested(SUGGESTED_LAST, from_file=True),
        SUGGESTED_PASSED: suggested(SUGGESTED_PASSED, schedule_pages.NOW),
        SUGGESTED_REFUSED: suggested(
            SUGGESTED,
            posted=QueryDict(
                "zone=America/New_York&report_daily=yes&report_daily_time="
                "&report_weekly=yes&report_weekly_time=8%3A30+AM"
            ),
        ),
        REVIEW: (
            "text/html",
            render_to_string(
                "stewardship/share-options-review.html",
                {
                    "review": {
                        "changes": option_changes(options, renamed),
                        "preview": "synthetic-signed-intent",
                    }
                },
            ),
        ),
        APPLIED: (
            "text/html",
            render_to_string(
                "stewardship/configuration-request.html",
                context
                | {
                    "admin_chrome": admin,
                    "receipt": applied,
                    "continue_step": stepper({"settings", "share_options"}).next,
                },
            ),
        ),
        SETTLED: share(
            {"settings", "share_options"}, previous=renamed, digest="b" * 64
        ),
    }
