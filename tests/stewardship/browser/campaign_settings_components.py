"""Campaign settings as one editor (#1119), rendered from the real templates.

The browser checks need no database. Every page is the real
``campaign-settings.html`` with a form built and locked as the view builds
and locks it (``campaign_views.lock_settings``):

- ``DRAFT``: the current Testing draft, every setting open. Its Review
  posts to ``DRAFT`` (a test answers it with ``DRAFT_REVIEW``, the real
  review fragment of a renamed campaign, or ``DRAFT_REFUSED``, the page
  drawn again with the name's error); Apply posts to ``DRAFT``, which the
  fixture server redirects to ``APPLIED``, the change's status page,
  Applied. The form's region is then redrawn from ``DRAFT_SETTLED``, the
  renamed campaign at version ``"b" * 64``.
- ``LIVE``: a live campaign that asks about Ministries. Its end date (#912),
  Ministry leader roles (#922), the roles that count as active (#3369) and
  Ministry list (#342) are open; every
  other setting is disabled where it stands, with the reason in its tip.
  The end date is checked as it is
  typed (#944; ``settings_components.END_CHECKS`` answer). Its Review is
  answered with ``LIVE_REVIEW`` (an end date and a leader-role change in one
  review), ``LIVE_MINISTRIES_REVIEW`` (a Ministry removed, with its impact),
  ``LIVE_ROLES_REVIEW`` (a role that no longer counts, with what it touches),
  ``LIVE_LEADERS_REVIEW`` (a leader role dropped, with whom it touches),
  ``LIVE_MIXED`` (a Ministry change made with another, refused as JSON
  for the dialog) or ``LIVE_REFUSED`` (the page with the end date's own error);
  Apply posts to ``LIVE``, which the fixture server redirects to
  ``APPLIED``; ``LIVE_REFUSING`` is the same page whose Apply is answered
  with ``NOT_APPLIED``, the status of a change the installer refused.
- ``DRAFT_MODULES_REFUSED``: the draft drawn again refused for no module
  ticked, said at the module group (#3065), as Review's 400 draws it.
- ``DRAFT_SCHEDULED``: the same draft with mail schedules, whose dates and
  time zone change on their own (#1330): Save waits while one of them and
  another setting both changed.
- ``DRAFT_LEFT_OUT``: the same draft whose Family form leaves out a page's saved
  text (#4191), which its Save puts back with nothing else changed; its Review
  is answered with ``DRAFT_LEFT_OUT_REVIEW``. ``DRAFT_LEFT_OUT_SCHEDULED`` is
  that draft with mail schedules.
- ``LOCKED``: an archived campaign: nothing can change, so Save
  stays unavailable with its reason. It also asked about Financial
  stewardship (``CLOSED_VALUES``), so its locked list boxes show chosen
  Ministries and a chosen fund.

Every page with a setting open shows the Make changes, Review, Apply step
indicator at Make changes, as the view places it (``EDIT_STEPS``); the
locked page shows none.

``POSTS`` lists the fixture server's answers to the pages' Apply POSTs.

``HELP_PAGE`` is ``DRAFT`` with its Help control, which opens the
campaign-settings topic (#3196: no About panel).
"""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

from django import forms
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import admin_navigation, setup_help
from parishkit.stewardship.accounts.admin_editing import summary_errors
from parishkit.stewardship.accounts.campaign_end_date import (
    CAMPAIGN_END_TEXT,
    FAMILY_ACCESS,
)
from parishkit.stewardship.accounts.campaign_forms import CampaignSettingsForm
from parishkit.stewardship.accounts.campaign_views import (
    DATES_ALONE,
    LOCKED_CLOSED,
    LOCKED_LIVE,
    MINISTRIES_ALONE,
    MINISTRIES_ALONE_FIX,
    end_check_words,
    lock_settings,
    offer_mending,
)
from parishkit.stewardship.accounts.left_out_texts import (
    left_out_words,
    shown_again_words,
)
from parishkit.stewardship.campaigns.active_roles import OPEN_ANSWERS, RosterRole
from parishkit.stewardship.campaigns.leader_roles import role_choices
from parishkit.stewardship.help import rendering

DRAFT = "/campaign-settings-editor"
DRAFT_REVIEW = "/campaign-settings-editor-review"
DRAFT_REFUSED = "/campaign-settings-editor-refused"
DRAFT_SETTLED = "/campaign-settings-editor-settled"
DRAFT_SCHEDULED = "/campaign-settings-editor-scheduled"
DRAFT_MODULES_REFUSED = "/campaign-settings-editor-modules-refused"
DRAFT_LEFT_OUT = "/campaign-settings-editor-left-out"
DRAFT_LEFT_OUT_REVIEW = "/campaign-settings-editor-left-out-review"
DRAFT_LEFT_OUT_SCHEDULED = "/campaign-settings-editor-left-out-scheduled"
LIVE = "/campaign-settings-live"
LIVE_REVIEW = "/campaign-settings-live-review"
LIVE_MINISTRIES_REVIEW = "/campaign-settings-live-ministries-review"
LIVE_MIXED = "/campaign-settings-live-mixed"
LIVE_ROLES_REVIEW = "/campaign-settings-live-roles-review"
LIVE_LEADERS_REVIEW = "/campaign-settings-live-leaders-review"
LIVE_REFUSED = "/campaign-settings-live-refused"
LIVE_REFUSING = "/campaign-settings-live-refusing"
LOCKED = "/campaign-settings-locked"
APPLIED = "/campaign-settings-change-applied"
NOT_APPLIED = "/campaign-settings-change-not-applied"
ELSEWHERE = "/campaign-settings-elsewhere"
HELP_PAGE = "/page-help/campaign-settings"
REQUEST = UUID("11190000-0000-4000-8000-000000001119")
# Why the installer refused the live change, as Change status says it.
END_REFUSAL = (
    "The campaign closed, or its previous end date passed, before the end "
    "date could change, so it was not applied."
)
DEFAULT_ROLES = ["Chairperson", "Staff"]
# The roles in the latest data, a membership with none last (#3369).
ROSTER_ROLES = [
    RosterRole("Chairperson", 42, 38),
    RosterRole("Inactive", 12, 12),
    RosterRole("Interested", 356, 290),
    RosterRole("Member", 1184, 902),
    RosterRole("Staff", 31, 1),
    RosterRole(None, 7, 7),
]
COUNTING = ["Chairperson", "Inactive", "Interested", "Member", "Staff", " "]
MINISTRY_CHOICES = [("4", "Community outreach"), ("9", "Food pantry")]
VALUES = {
    "name": "Sample campaign",
    "timezone": "America/New_York",
    "start_date": "2054-10-01",
    "end_date": "2054-10-31",
    "census": True,
    "base_digest": "a" * 64,
}
LIVE_VALUES = VALUES | {"ministry": True, "ministry_duids": ["4", "9"]}
# The closed campaign's: Financial stewardship too, with its fund chosen.
CLOSED_VALUES = LIVE_VALUES | {
    "financial_enabled": True,
    "financial_start": "2055-01-01",
    "financial_end": "2055-12-31",
    "comparison_start": "2054-01-01",
    "comparison_end": "2054-12-31",
    "fund_duids": ["12"],
    "comparison_fund_duids": ["12"],
}
# The live campaign's open settings.
LIVE_OPEN = frozenset(
    {"end_date", "ministry_leader_roles", "ministry_active_roles", "ministry_duids"}
)
# The step indicator the view places on a page with a setting open.
EDIT_STEPS = admin_navigation.steps(SimpleNamespace(flow="change", step="edit"))
POSTS = {}


def _form(values, *, data=None, open_fields=None, reason=None, reasons=None):
    """The settings form as the view builds it, locked as the view locks it."""
    form = setup_help.apply(
        CampaignSettingsForm(
            data,
            initial=values | {"ministry_leader_roles": DEFAULT_ROLES},
            # A saved campaign, whose Ministry list may not be emptied (#3787).
            previous={"ministry_duids": values.get("ministry_duids", [])},
            ministries=MINISTRY_CHOICES,
            funds=[("12", "Offertory")],
            leader_choices=role_choices(DEFAULT_ROLES, ROSTER_ROLES),
            leader_roles=DEFAULT_ROLES,
            roster_roles=ROSTER_ROLES,
            whole=open_fields is None,
        ),
        setup_help.ADMIN_CAMPAIGN,
        replace=True,
    )
    if open_fields is not None:
        lock_settings(
            form,
            open_fields=open_fields,
            reason=reason,
            reasons=reasons,
            live_end="end_date" in open_fields,
        )
    return form


def components(context, admin):
    """Every page above, keyed by its path (see the module docstring)."""

    def page(
        form,
        *,
        state,
        path,
        refresh=None,
        live=False,
        opened=True,
        scheduled=False,
        chrome=admin,
        left_out=(),
    ):
        """Campaign settings around ``form``, posting to ``path``, in the
        Admin ``chrome``; ``scheduled`` is a draft with mail schedules, and
        ``left_out`` the pages whose saved text the form leaves out."""
        if left_out:
            offer_mending(form)
        return (
            "text/html",
            render_to_string(
                "stewardship/campaign-settings.html",
                context
                | {
                    "admin_chrome": chrome
                    | {"flow_steps": EDIT_STEPS if opened else []},
                    "campaign": {
                        "pk": REQUEST,
                        "state": state,
                        "active_configuration": {"name": "Sample campaign"},
                    },
                    "form": form,
                    "left_out": left_out_words(left_out) if left_out else None,
                    "editable": not live and opened,
                    "open": opened,
                    "end_saved": "2054-10-31" if live else None,
                    "end_check": end_check_words() if live else None,
                    "live_ministries": live,
                    "ministries_alone": MINISTRIES_ALONE,
                    "dates_alone": scheduled,
                    "dates_alone_hint": DATES_ALONE,
                    "page_url": path,
                    "refresh_url": refresh or path,
                    "errors": summary_errors(form) if form.is_bound else [],
                },
            ),
        )

    def live_form(data=None):
        """The live campaign's form: end date and leader roles open."""
        return _form(
            LIVE_VALUES,
            data=data,
            open_fields=LIVE_OPEN,
            reason=LOCKED_LIVE,
        )

    def review(changes, notes=(), ministries=None, compact=False, leaders=None):
        """The review dialog's fragment for ``changes``; ``compact`` as
        ``campaign_views._compact`` decides it (#1356)."""
        return (
            "text/html",
            render_to_string(
                "stewardship/campaign-settings-review.html",
                {
                    "review": {
                        "changes": changes,
                        "ministries": ministries,
                        "notes": list(notes),
                        "leaders": leaders,
                        "compact": compact,
                        "preview": "synthetic-signed-intent",
                    }
                },
            ),
        )

    def status(receipt):
        """The change's status page, which the dialog follows."""
        return (
            "text/html",
            render_to_string(
                "stewardship/configuration-request.html",
                context | {"admin_chrome": admin, "receipt": receipt},
            ),
        )

    refused = _form(VALUES, data=VALUES | {"name": ""})
    refused.is_valid()
    no_module = _form(
        VALUES, data={name: value for name, value in VALUES.items() if name != "census"}
    )
    no_module.is_valid()
    late = live_form(
        {
            "end_date": "2054-11-15",
            "ministry_duids": LIVE_VALUES["ministry_duids"],
            "ministry_leader_roles": DEFAULT_ROLES,
            "ministry_active_roles": COUNTING,
            "ministry_roles_offered": json.dumps(COUNTING),
            "base_digest": "a" * 64,
        }
    )
    late.is_valid()
    late.add_error(
        "end_date",
        forms.ValidationError(
            "Some scheduled emails would no longer fit the campaign, such as "
            "invitations or Reminders after the new end date. Change the end date "
            "together with those mailings on Dates and mail schedules: reschedule "
            "or delete each one there.",
            code="end_date_refused",
        ),
    )
    POSTS.update(
        {
            DRAFT: (303, APPLIED, ""),
            DRAFT_LEFT_OUT: (303, APPLIED, ""),
            LIVE: (303, APPLIED, ""),
            LIVE_REFUSING: (303, NOT_APPLIED, ""),
            # A draft Review the server answers with another page (a change
            # of its dates alone leads to Dates and mail schedules).
            ELSEWHERE: (303, "/in-place-other", ""),
        }
    )
    helped = admin | {"page_help": rendering.topic_url("campaign-settings")}
    return {
        DRAFT: page(_form(VALUES), state="draft", path=DRAFT, refresh=DRAFT_SETTLED),
        HELP_PAGE: page(_form(VALUES), state="draft", path=DRAFT, chrome=helped),
        DRAFT_SCHEDULED: page(
            _form(VALUES), state="draft", path=DRAFT_SCHEDULED, scheduled=True
        ),
        DRAFT_LEFT_OUT: page(
            _form(VALUES),
            state="draft",
            path=DRAFT_LEFT_OUT,
            refresh=DRAFT_SETTLED,
            left_out=("additional",),
        ),
        DRAFT_LEFT_OUT_SCHEDULED: page(
            _form(VALUES),
            state="draft",
            path=DRAFT_LEFT_OUT_SCHEDULED,
            scheduled=True,
            left_out=("additional",),
        ),
        DRAFT_LEFT_OUT_REVIEW: review(
            [
                {
                    "label": "Included content blocks",
                    "before": "Welcome",
                    "after": "Welcome, Additional information",
                }
            ],
            [shown_again_words(("additional",))],
            compact=True,
        ),
        DRAFT_SETTLED: page(
            _form(VALUES | {"name": "Renamed campaign", "base_digest": "b" * 64}),
            state="draft",
            path=DRAFT,
            refresh=DRAFT_SETTLED,
        ),
        DRAFT_REVIEW: review(
            [
                {
                    "label": "Campaign name",
                    "before": "Sample campaign",
                    "after": "Renamed campaign",
                }
            ],
            compact=True,
        ),
        DRAFT_REFUSED: page(refused, state="draft", path=DRAFT),
        DRAFT_MODULES_REFUSED: page(no_module, state="draft", path=DRAFT),
        LIVE: page(live_form(), state="active", path=LIVE, live=True),
        LIVE_REFUSING: page(live_form(), state="active", path=LIVE_REFUSING, live=True),
        LIVE_REVIEW: review(
            [
                {
                    "label": "Campaign end date",
                    "before": "October 31, 2054",
                    "after": "November 15, 2054",
                },
                {
                    "label": "Ministry leader roles",
                    "before": "Chairperson, Staff",
                    "after": "Chairperson",
                },
            ],
            [FAMILY_ACCESS, CAMPAIGN_END_TEXT],
        ),
        LIVE_REFUSED: page(late, state="active", path=LIVE, live=True),
        LIVE_ROLES_REVIEW: review(
            [
                {
                    "label": "Roles that count as active",
                    "before": "All roles",
                    "after": "All except Inactive",
                }
            ],
            [
                "No longer counts as active: Inactive (12 memberships of 11 Members).",
                OPEN_ANSWERS,
            ],
            compact=True,
        ),
        LIVE_LEADERS_REVIEW: review(
            [
                {
                    "label": "Ministry leader roles",
                    "before": "Chairperson, Staff",
                    "after": "Chairperson",
                }
            ],
            compact=True,
            leaders={
                "words": "3 people will lose at least one Ministry. 1 of them will "
                "no longer lead any. 3 of this campaign's Ministries will have no "
                "leader (now 1).",
                "as_of": datetime(2054, 10, 3, 7, tzinfo=UTC),
            },
        ),
        LIVE_MINISTRIES_REVIEW: review(
            [],
            ministries={
                "added": [],
                "removed": [
                    {"name": "Food pantry", "duid": 9, "answers": 1, "open": 1}
                ],
                "open_forms": 3,
            },
        ),
        LIVE_MIXED: (
            "application/json",
            json.dumps(
                {
                    "errors": [{"code": "invalid"}],
                    "refusal": {
                        "message": str(MINISTRIES_ALONE),
                        "fix": str(MINISTRIES_ALONE_FIX),
                    },
                }
            ),
        ),
        LOCKED: page(
            _form(
                CLOSED_VALUES,
                open_fields=frozenset(),
                reason=LOCKED_CLOSED,
            ),
            state="archived",
            path=LOCKED,
            opened=False,
        ),
        APPLIED: status({"request_id": REQUEST, "state": "applied"}),
        NOT_APPLIED: status(
            SimpleNamespace(
                state="failed",
                request_id=REQUEST,
                failure_code="invalid_candidate",
                refusal=END_REFUSAL,
            )
        ),
    }
